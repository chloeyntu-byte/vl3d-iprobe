"""Currents of one net by superposition.

The conductor of a net (device interiors removed) is meshed by ``mesh.Mesh``. Every device that
exchanges current with it becomes one *source node*, tied to all of its contacts by conductances
proportional to the contact area and large in resistance compared with the route: the current of a device
with several contacts, fingers or drawn copies splits by contact area, and pieces of routing that meet only
inside a device stay connected through it. Pins of the design are source nodes of the same kind.

The network is linear, so the current of every cut through the metal is a fixed linear combination of the
source currents: ``I_cut(t) = A . I_source(t)``. The waveforms of the sources are first reduced to their few
independent shapes (principal components, relative error 1e-3), one solve per shape gives ``A`` in that
basis, and avg / rms / peak follow without a solve per time step.

Current balance: a DC network needs source currents that sum to zero in every connected piece. What is
missing (a device without a place in the layout, numerical noise) is spread over the sources of the piece in
proportion to their rms, reported as ``imbalance``; with balanced sources the result does not depend on
which node is the reference.
"""
from __future__ import division

import collections
import time

import numpy as np

from probecore import rnet
from probecore.errors import ProbeError
from probecore.solver import DENSE_LIMIT, _Csr, _band_solve, _pcg, _sp, _spla
from probecore.spatial import GridIndex, components

from .mesh import Mesh
from .runs import KIND_NAMES, KIND_WIRE, Runs

CONTACT_OHM = 100.0          # total resistance from a source node to its contacts (splits by area)
MODE_TOL = 1e-3              # relative rms error of the waveform reduction, per source
CHUNK = 4 * 1024 * 1024


def modes_of(currents, tol=MODE_TOL):
    """``currents (sources x samples) ~ basis (sources x r) . shapes (r x samples)``."""
    ns, nt = currents.shape
    if not ns or not nt:
        return np.zeros((ns, 0)), np.zeros((0, nt))
    rms = np.sqrt((currents ** 2).mean(axis=1))
    top = float(rms.max())
    if top <= 0:
        return np.zeros((ns, 0)), np.zeros((0, nt))
    scale = np.maximum(rms, 1e-5 * top)
    X = currents / scale[:, None]
    if ns <= nt:
        lam, Q = np.linalg.eigh(X.dot(X.T) / nt)
        order = np.argsort(-lam)
        lam, Q = np.maximum(lam[order], 0.0), Q[:, order]
    else:
        lam, P = np.linalg.eigh(X.T.dot(X) / nt)
        order = np.argsort(-lam)
        lam, P = np.maximum(lam[order], 0.0), P[:, order]
        good = lam > 1e-12 * lam[0]
        lam, P = lam[good], P[:, good]
        Q = X.dot(P) / np.sqrt(lam * nt)[None, :]
    tail = lam.sum() - np.cumsum(lam)
    r = int(np.searchsorted(-tail, -(tol * tol))) + 1
    r = min(r, len(lam))
    Q = Q[:, :r]
    return scale[:, None] * Q, Q.T.dot(X)


class NetMesh(object):
    """Geometry of one solve unit: mesh, source nodes, runs, factorisation. Independent of waveforms."""

    def __init__(self, session, imap, comps, cancelled=None, extra_terminals=None):
        t0 = time.time()
        ix = session.ix
        self.session, self.imap, self.ix = session, imap, ix
        self.comps = sorted(int(c) for c in comps)
        ids = np.nonzero(np.isin(imap.rect_solve, np.asarray(self.comps, dtype=np.int64)))[0]
        region = imap.rect_region[ids]
        wire = imap.wire
        keep = ((region < 0) | wire[region]) & ~ix.r_gate[ids]
        self.target = np.sort(ids[keep])
        if not any(ix.layers[int(l)].is_conductor for l in np.unique(ix.r_layer[self.target])):
            raise ProbeError('RCP-E2001', 'the net has no wiring outside its devices')
        self.sources = []                               # {'kind', 'region' | 'port', ...}
        self._contacts(wire)
        boxes = self._breaks()
        located = []
        for t in extra_terminals or []:
            term = rnet.resolve_terminal(ix, self.target, t)
            located.append(term)
            boxes += rnet._terminal_breaks(ix, self.target, term, rnet.ACCURACY['coarse'])
        self.net = Mesh(ix, self.target, boxes=boxes, cancelled=cancelled)
        self.runs = Runs(self.net)
        self.t_mesh = time.time() - t0
        self._assemble(located)
        self.t_build = time.time() - t0

    # ------------------------------------------------------------- sources
    def _contacts(self, wire):
        """Contacts by (device, circuit net); pieces of a device without a net get a node of their own, which
        carries no current but keeps routing connected that meets inside the device."""
        im = self.imap
        solve = im.solve_of[im.c_comp] if len(im.c_comp) else im.c_comp
        sel = np.nonzero(np.isin(solve, np.asarray(self.comps, dtype=np.int64)))[0]
        sel = sel[~wire[im.c_region[sel]]]
        self.c_groups = collections.OrderedDict()
        if not len(sel):
            return
        code = (im.c_region[sel] * (im.n_fine + 1) + im.c_comp[sel]) * (len(im.net_list) + 1) + im.c_net[sel] + 1
        order = np.argsort(code, kind='mergesort')
        sel, code = sel[order], code[order]
        parts = collections.OrderedDict()
        for part in np.split(sel, np.nonzero(np.diff(code))[0] + 1):
            r, c = int(im.c_region[part[0]]), int(im.c_comp[part[0]])
            told = int(im.c_net[part[0]])
            net = im.net_list[told] if told >= 0 else im.net_of_piece.get((r, c), c)
            parts.setdefault((r, net), []).append(part)
        for key, chunks in parts.items():
            self.c_groups[key] = np.concatenate(chunks)

    def _breaks(self):
        """One box per device and layer, so that the mesh has lines where devices attach."""
        im, ix = self.imap, self.ix
        out = []
        for part in self.c_groups.values():
            part = part[im.c_kind[part] != 2]
            lids = ix.r_layer[im.c_rect[part]]
            for lid in np.unique(lids):
                b = im.c_box[part[lids == lid]]
                box = [b[:, 0].min(), b[:, 1].min(), b[:, 2].max(), b[:, 3].max()]
                if box[2] - box[0] > 1e-3 and box[3] - box[1] > 1e-3:
                    out.append((int(lid), [float(v) for v in box]))
        return out

    def _assemble(self, located):
        net, im, ix = self.net, self.imap, self.ix
        n = net.n_nodes
        group_of_rect = {}
        for gi, grp in enumerate(net.groups):
            for r in grp['rects']:
                group_of_rect[int(r)] = gi
        grids = {}

        def cells(lid, boxes, weights):
            """Cells under contact boxes with the box weight shared by overlap area."""
            if lid not in grids:
                m = np.nonzero(net.clayer == lid)[0]
                grids[lid] = (m, GridIndex(np.stack([net.cx0[m], net.cy0[m], net.cx1[m], net.cy1[m]], axis=1)))
            m, grid = grids[lid]
            b = np.array(boxes, dtype=float).reshape(-1, 4)
            for a, c in ((0, 2), (1, 3)):
                thin = b[:, c] - b[:, a] < 1e-3
                b[thin, a] -= 5e-4
                b[thin, c] += 5e-4
            q, k = grid.query_pairs(b, pad=0.0)
            if not len(q):
                return np.zeros(0, dtype=np.int64), np.zeros(0)
            c = m[k]
            ov = np.clip(np.minimum(b[q, 2], net.cx1[c]) - np.maximum(b[q, 0], net.cx0[c]), 0, None) \
                * np.clip(np.minimum(b[q, 3], net.cy1[c]) - np.maximum(b[q, 1], net.cy0[c]), 0, None)
            tot = np.bincount(q, weights=ov, minlength=len(b))
            ok = ov > 0
            return c[ok], (np.asarray(weights)[q] * ov / np.maximum(tot[q], 1e-30))[ok]
        ei, ej, eg = [net.ei], [net.ej], [net.eg]

        def attach(nodes, w, record):
            if not len(nodes):
                record['node'] = -1
                self.sources.append(record)
                return
            uniq, inv = np.unique(nodes, return_inverse=True)
            share = np.bincount(inv, weights=w)
            share = share / share.sum()
            keep = share > 1e-9
            node = n + sum(1 for s in self.sources if s['node'] >= 0)
            record['node'] = node
            record['contacts'] = int(keep.sum())
            ei.append(uniq[keep]); ej.append(np.full(int(keep.sum()), node, dtype=np.int64))
            eg.append(share[keep] / CONTACT_OHM)
            self.sources.append(record)
        for (rid, net_name), part in self.c_groups.items():
            nodes, w = [], []
            kinds = im.c_kind[part]
            metal = part[kinds != 2]
            lids = ix.r_layer[im.c_rect[metal]]
            for lid in np.unique(lids):
                p = metal[lids == lid]
                c, cw = cells(int(lid), im.c_box[p], im.c_weight[p])
                nodes.append(c); w.append(cw)
            for p in part[kinds == 2]:
                gi = group_of_rect.get(int(im.c_rect[p]))
                if gi is not None and net.group_node[gi] >= 0:
                    nodes.append(np.array([net.group_node[gi]])); w.append(np.array([im.c_weight[p]]))
            cat = lambda v, dt: np.concatenate(v) if v else np.zeros(0, dtype=dt)
            attach(cat(nodes, np.int64), cat(w, float), {'kind': 'device', 'region': rid, 'net': net_name})
        # pins of the design
        comps = set(self.comps)
        seen = set()
        for s, plist in im.ports.items():
            for port in plist:
                boxes, how = self._port_boxes(port, s, comps)
                if boxes is None:
                    continue
                key = str(port['name'])
                if key in seen:
                    continue
                seen.add(key)
                nodes, w = [], []
                for lid, box in boxes:
                    area = max(box[2] - box[0], 0.01) * max(box[3] - box[1], 0.01)
                    c, cw = cells(lid, [box], [area])
                    if not len(c):
                        near, _ = net.nearest_cell(lid, 0.5 * (box[0] + box[2]), 0.5 * (box[1] + box[3]))
                        if near is not None:
                            c, cw = np.array([near]), np.array([area])
                    nodes.append(c); w.append(cw)
                cat = lambda v, dt: np.concatenate(v) if v else np.zeros(0, dtype=dt)
                attach(cat(nodes, np.int64), cat(w, float),
                       {'kind': 'port', 'name': key, 'row': int(port['index']), 'how': how})
        for k, term in enumerate(located):
            nodes = rnet._terminal_nodes(net, term)
            attach(nodes, np.ones(len(nodes)), {'kind': 'terminal', 'terminal': k, 'label': term['label']})
        self.n_nodes = n + sum(1 for s in self.sources if s['node'] >= 0)
        self.ei, self.ej, self.eg = np.concatenate(ei), np.concatenate(ej), np.concatenate(eg)
        self.piece = components(self.n_nodes, self.ei, self.ej)
        self._factor = None

    def _port_boxes(self, port, net_name, comps):
        """Where a pin of the design enters: its pin shapes, else its label, else (assumed) the top metal."""
        im, ix = self.imap, self.ix
        from . import names
        want = set((names.segment(port['name']), names.segment(net_name)))
        target_comps = set(int(im.solve_of[c]) for c in im.net_comps.get(net_name) or ()) & comps
        by_name = [set(), set()]
        for k, w in enumerate((names.segment(port['name']), names.segment(net_name))):
            by_name[k] = set(c for c in im.top_pins.get(w, ()) if int(im.solve_of[c]) in comps)
        found = []
        for c in by_name[0] | by_name[1]:
            for p in im.pins_of.get(c, []):
                if im._depth(p.get('hierPath')) > 0:
                    continue
                if names.segment(p['name']) not in want and names.segment(p.get('net') or '') not in want:
                    continue
                lid = ix.layer_id.get(p['layer'])
                if lid is not None and (lid, tuple(p['bbox'])) not in found:
                    found.append((lid, tuple(p['bbox'])))
        if found:
            return found, 'pin'
        if not target_comps:
            return None, None
        rects = self.target
        cond = rects[[ix.layers[int(l)].is_conductor for l in ix.r_layer[rects]]]
        top = max(set(ix.r_layer[cond].tolist()), key=lambda l: ix.layers[l].zt or 0.0)
        pick = cond[ix.r_layer[cond] == top]
        return [(int(top), tuple(ix.R[r])) for r in pick], 'assumed: spread over the top metal of the net'

    # ------------------------------------------------------------- linear algebra
    def solve(self, rhs, cancelled=None):
        """Node potentials for injected currents ``rhs`` (nodes x k), each piece balanced by the caller."""
        n = self.n_nodes
        rhs = np.asarray(rhs, dtype=float).reshape(n, -1)
        V = np.zeros_like(rhs)
        if not rhs.shape[1]:
            return V
        if self._factor is None:
            keep = (self.ei != self.ej) & (self.eg > 0)
            i, j, g = self.ei[keep], self.ej[keep], self.eg[keep]
            deg = np.bincount(i, minlength=n) + np.bincount(j, minlength=n)
            _, first = np.unique(self.piece, return_index=True)
            ref = np.zeros(n, dtype=bool)
            ref[first] = True                            # one reference per piece
            unk = np.nonzero(~ref & (deg > 0))[0]
            pos = np.full(n, -1, dtype=np.int64)
            pos[unk] = np.arange(len(unk))
            pi, pj = pos[i], pos[j]
            diag = np.bincount(pi[pi >= 0], weights=g[pi >= 0], minlength=len(unk)) \
                + np.bincount(pj[pj >= 0], weights=g[pj >= 0], minlength=len(unk))
            both = (pi >= 0) & (pj >= 0)
            rows = np.concatenate([pi[both], pj[both], np.arange(len(unk))])
            cols = np.concatenate([pj[both], pi[both], np.arange(len(unk))])
            vals = np.concatenate([-g[both], -g[both], diag])
            lu = None
            if _sp is not None and len(unk):
                lu = _spla.splu(_sp.csc_matrix((vals, (rows, cols)), shape=(len(unk), len(unk))),
                                permc_spec='MMD_AT_PLUS_A', diag_pivot_thresh=0.0, options={'SymmetricMode': True})
            self._factor = (unk, rows, cols, vals, diag, lu)
        unk, rows, cols, vals, diag, lu = self._factor
        if not len(unk):
            return V
        b = rhs[unk]
        if lu is not None:
            sol = lu.solve(b).reshape(len(unk), -1)
        elif len(unk) <= DENSE_LIMIT:
            A = np.zeros((len(unk), len(unk)))
            np.add.at(A, (rows, cols), vals)
            sol = np.linalg.solve(A, b)
        else:
            sol = _eliminate(len(unk), rows, cols, vals, diag, b, cancelled)
        V[unk] = sol
        return V


def _eliminate(n, rows, cols, vals, diag, b, cancelled):
    """Solve without scipy: banded factorisation, else conjugate gradients per right-hand side."""
    sol = _band_solve(n, rows, cols, vals, b, cancelled=cancelled)
    if sol is None:
        A = _Csr(rows, cols, vals, n)
        sol = np.stack([_pcg(A, diag, b[:, k], tol=1e-7, cancelled=cancelled)[0] for k in range(b.shape[1])], axis=1)
    return sol


class NetSolution(object):
    """Section, run and via currents of one unit for one waveform record."""

    def __init__(self, mesh, currents, shapes_of=None, cancelled=None):
        t0 = time.time()
        self.mesh = mesh
        src = mesh.sources
        live = [k for k, s in enumerate(src) if s['node'] >= 0]
        if not len(src):
            raise ProbeError('RCP-E2001', 'no device and no pin connects to this metal')
        cur = np.array(currents, dtype=float).reshape(len(src), -1)
        self.lost = [k for k, s in enumerate(src) if s['node'] < 0 and np.abs(cur[k]).max() > 0]
        cur = cur[live]
        nodes = np.array([src[k]['node'] for k in live], dtype=np.int64)
        self.live = live
        self.source_rms = np.sqrt((cur ** 2).mean(axis=1)) if len(live) else np.zeros(0)
        self.imbalance = self._balance(cur, mesh.piece[nodes] if len(nodes) else nodes)
        self.currents = cur
        basis, self.shapes = modes_of(cur)
        # truncation must not unbalance a piece
        if basis.shape[1]:
            self._balance(basis, mesh.piece[nodes], quiet=True)
        self.t_modes = time.time() - t0
        rhs = np.zeros((mesh.n_nodes, basis.shape[1]))
        if len(nodes):
            np.add.at(rhs, nodes, basis)
        V = mesh.solve(rhs, cancelled=cancelled)
        net, runs = mesh.net, mesh.runs
        E = len(net.ei)
        F = net.eg[:, None] * (V[net.ei] - V[net.ej])    # current per mesh edge, i -> j
        self.F = F
        self.E = E
        ns = runs.n_sections
        r = F.shape[1]
        S = np.zeros((ns, r))
        fe = F[runs.sec_edge] * runs.sec_sign[:, None]
        for k in range(r):
            S[:, k] = np.bincount(runs.sec_of, weights=fe[:, k], minlength=ns)
        self.sections = S                                # net current through each cut, never a scaled one
        self._vias(F)
        self.t_solve = time.time() - t0

    def _balance(self, cur, piece, quiet=False):
        rows = []
        for p in np.unique(piece):
            m = np.nonzero(piece == p)[0]
            resid = cur[m].sum(axis=0)
            weight = np.sqrt((cur[m] ** 2).mean(axis=1))
            tot = float(weight.sum())
            if tot <= 0:
                continue
            cur[m] -= np.outer(weight / tot, resid)
            if not quiet:
                rr = float(np.sqrt((resid ** 2).mean()))
                rows.append({'sources': int(len(m)), 'residualRmsA': rr, 'fraction': 2.0 * rr / tot})
        rows.sort(key=lambda x: -x['residualRmsA'])
        return rows

    def _vias(self, F):
        net = self.mesh.net
        ng = len(net.groups)
        self.via = np.zeros((ng, F.shape[1]))
        self.via_cuts = np.array([g['n'] for g in net.groups], dtype=float) if ng else np.zeros(0)
        m = net.ekind < 0
        if not m.any():
            return
        gi = -1 - net.ekind[m]
        low = net.via_side == 0
        up_i = np.zeros((ng, F.shape[1]))
        dn_i = np.zeros((ng, F.shape[1]))
        fe = F[m]
        for k in range(F.shape[1]):
            up_i[:, k] = np.bincount(gi[low], weights=fe[low, k], minlength=ng)
            dn_i[:, k] = np.bincount(gi[~low], weights=fe[~low, k], minlength=ng)
        has_l = np.bincount(gi[low], minlength=ng) > 0
        has_u = np.bincount(gi[~low], minlength=ng) > 0
        both = has_l & has_u
        # upward current: into the node from below, out of it to above
        self.via = np.where(both[:, None], 0.5 * (up_i - dn_i), np.where(has_l[:, None], up_i, -dn_i))

    # ------------------------------------------------------------- statistics
    def stats(self, amps):
        """avg (signed), rms and peak over the window of ``amps . shapes(t)``."""
        W = self.shapes
        n = amps.shape[0]
        if not W.shape[0] or not n:
            z = np.zeros(n)
            return z, z.copy(), z.copy()
        avg = amps.dot(W.mean(axis=1))
        cov = W.dot(W.T) / W.shape[1]
        rms = np.sqrt(np.maximum((amps.dot(cov) * amps).sum(axis=1), 0.0))
        peak = np.zeros(n)
        step = max(1, CHUNK // W.shape[1])
        for a in range(0, n, step):
            peak[a:a + step] = np.abs(amps[a:a + step].dot(W)).max(axis=1)
        return avg, rms, peak

    def at(self, amps, k):
        return amps.dot(self.shapes[:, k]) if self.shapes.shape[0] else np.zeros(amps.shape[0])

    def reference_shape(self):
        """Coefficients of the dominant in-phase component: the sign reference for rms / peak arrows."""
        S = self.sections
        if not S.shape[1] or not S.shape[0]:
            return np.zeros(S.shape[1])
        W = self.shapes
        w0 = W - W.mean(axis=1)[:, None]
        cov = w0.dot(w0.T) / W.shape[1]
        if np.trace(cov) <= 0:
            return W.mean(axis=1)
        G = S.T.dot(S)
        lam, U = np.linalg.eig(cov.dot(G))
        u = np.real(U[:, int(np.argmax(np.real(lam)))])
        return u


class RunTable(object):
    """Worst value of every run and via group for avg / rms / peak: all the reliability view needs."""

    def __init__(self, solution):
        runs = solution.mesh.runs
        self.runs = runs
        a, r, p = solution.stats(solution.sections)
        self.sec = {'avg': a, 'rms': r, 'peak': p}
        self.value, self.where = {}, {}
        n = runs.n
        for key, v in self.sec.items():
            mag = np.abs(v)
            best = np.zeros(n)
            np.maximum.at(best, runs.sec_run, mag)
            idx = np.full(n, -1, dtype=np.int64)
            order = np.argsort(mag, kind='mergesort')
            idx[runs.sec_run[order]] = order            # the last writer is the largest
            self.value[key], self.where[key] = best, idx
        self.signed_avg = np.where(self.where['avg'] >= 0, a[self.where['avg']] if len(a) else 0.0, 0.0)
        va, vr, vp = solution.stats(solution.via)
        self.via = {'avg': va, 'rms': vr, 'peak': vp}
        self.cuts = solution.via_cuts


def run_kind(k):
    return KIND_NAMES[int(k)]


__all__ = ['NetMesh', 'NetSolution', 'RunTable', 'modes_of', 'KIND_WIRE', 'run_kind']
