"""Straight runs of a routed conductor: which piece of metal has which width.

The mesh (``mesh.Mesh``) works on a union of rectangles that never touch along a vertical edge, so the
horizontal chord through any point is the x-extent of its rectangle; the vertical chord is followed through
the rectangles stacked above and below. The shorter chord is the width of the run, the longer one its
direction. A stack of slabs that shifts sideways by a constant step is a slanted strip: its width is the
horizontal chord times the sine of its angle. Runs are cut where the width changes, so corners, junctions
and landing pads become pieces of their own.

For every run the module lists *sections*: cuts across the full width, each a signed sum of mesh edges.
The current of a run is the net current through its sections. A section is a cut of the mesh in the graph sense:
it lists every edge between the cells on one side and the cells on the other, including the edges between
stacked slabs whose mesh lines are not at the same place. Without those, current that changes slab between two
such lines would be counted twice. A plate is listed twice, once per direction, each with its own width.
"""
from __future__ import division

import math

import numpy as np

from probecore.spatial import GridIndex, components

KIND_WIRE, KIND_JUNCTION, KIND_PLATE = 0, 1, 2
KIND_NAMES = ('wire', 'junction', 'plate')
Q = 1e-4


class Runs(object):
    """Arrays over runs (layer, width, length, box, direction, kind) and over sections."""

    def __init__(self, net):
        self.net = net
        self.layer, self.width, self.box, self.dir, self.kind = [], [], [], [], []
        self.length = []
        self.cell_run = np.full(net.n_cells, -1, dtype=np.int64)
        self.twin = {}                                   # plate -> the same metal cut in the other direction
        self._sec_run, self._sec_xy = [], []
        self._e_sec, self._e_edge, self._e_sign = [], [], []
        self.n_sections = 0
        self.n = 0
        self.x_edges, self.y_edges, self.stack_edges = net.x_edges, net.y_edges, net.stack_edges
        for lid in net.cond_layers:
            self._layer(lid)
        cat = lambda v, dt: np.concatenate(v) if len(v) else np.zeros(0, dtype=dt)
        self.layer = np.asarray(self.layer, dtype=np.int64)
        self.width = np.asarray(self.width, dtype=float)
        self.length = np.asarray(self.length, dtype=float)
        self.box = np.asarray(self.box, dtype=float).reshape(-1, 4)
        self.dir = np.asarray(self.dir, dtype=float).reshape(-1, 2)
        self.kind = np.asarray(self.kind, dtype=np.int64)
        self.sec_run = cat(self._sec_run, np.int64)
        self.sec_xy = np.concatenate(self._sec_xy) if self._sec_xy else np.zeros((0, 2))
        self.sec_of = cat(self._e_sec, np.int64)
        self.sec_edge = cat(self._e_edge, np.int64)
        self.sec_sign = cat(self._e_sign, float)

    # ------------------------------------------------------------- geometry of one layer
    def _layer(self, lid):
        net = self.net
        u = net.unions[lid]
        n = len(u)
        if not n:
            return
        lo_e, hi_e = self.stack_edges[lid]
        self._pair_edges((lo_e, hi_e))
        ea, eb = net.ei[lo_e:hi_e], net.ej[lo_e:hi_e]           # lower cell, upper cell
        ra, rb = net.crect[ea], net.crect[eb]
        width = u[:, 2] - u[:, 0]
        # neighbours of each rectangle across its top and bottom sides
        pairs = np.unique(np.stack([ra, rb], axis=1), axis=0) if len(ra) else np.zeros((0, 2), dtype=np.int64)
        n_up = np.bincount(pairs[:, 0], minlength=n) if len(pairs) else np.zeros(n, dtype=np.int64)
        n_dn = np.bincount(pairs[:, 1], minlength=n) if len(pairs) else np.zeros(n, dtype=np.int64)
        # slanted strips: single neighbour, both sides shifted by the same amount
        slope = np.full(n, np.nan)                              # dx/dy of the centre line
        link = np.zeros(len(pairs), dtype=bool)
        if len(pairs):
            a, b = pairs[:, 0], pairs[:, 1]
            s0, s1 = u[b, 0] - u[a, 0], u[b, 2] - u[a, 2]
            w = np.minimum(width[a], width[b])
            ok = (n_up[a] == 1) & (n_dn[b] == 1) & (np.abs(s0) > 1e-3) & \
                 (np.abs(s0 - s1) <= 0.1 * np.maximum(np.abs(s0), np.abs(s1)) + 2e-3) & (np.abs(s0) < w)
            dy = 0.5 * (u[b, 3] - u[a, 1])
            sl = 0.5 * (s0 + s1) / np.maximum(dy, 1e-9)
            for p in np.nonzero(ok)[0]:
                for r in (a[p], b[p]):
                    if np.isnan(slope[r]):
                        slope[r] = sl[p]
                same = abs(slope[a[p]] - sl[p]) < 0.25 * (abs(sl[p]) + 0.1) and \
                    abs(slope[b[p]] - sl[p]) < 0.25 * (abs(sl[p]) + 0.1)
                link[p] = bool(same)
        slanted = ~np.isnan(slope)
        self._undo_growth(lid, u, slanted)
        # columns of every other rectangle, with their vertical chord
        ck, c0, c1, xc = [], [], [], []
        for k in np.nonzero(~slanted)[0]:
            xs = net.rect_cells[(lid, k)][1]
            m = len(xs) - 1
            ck.append(np.full(m, k)); c0.append(np.arange(m)); xc.append(0.5 * (xs[:-1] + xs[1:])); c1.append(np.diff(xs))
        if ck:
            ck, c0, xc, cw = np.concatenate(ck), np.concatenate(c0), np.concatenate(xc), np.concatenate(c1)
        else:
            ck = c0 = np.zeros(0, dtype=np.int64)
            xc = cw = np.zeros(0)
        lo, hi = u[ck, 1].copy(), u[ck, 3].copy()
        if len(pairs) and len(ck):
            grid = GridIndex(u)
            limit = width[ck] * 1.0000001
            for up in (True, False):
                act = np.arange(len(ck))
                for _ in range(400):
                    act = act[hi[act] - lo[act] < limit[act]]
                    if not len(act):
                        break
                    y = hi[act] + 2e-5 if up else lo[act] - 2e-5
                    q, r = grid.query_pairs(np.stack([xc[act], y, xc[act], y], axis=1), pad=0.0)
                    if not len(q):
                        break
                    if up:
                        hi[act[q]] = u[r, 3]
                    else:
                        lo[act[q]] = u[r, 1]
                    act = act[np.unique(q)]
        chord = hi - lo
        # rectangles whose own width is the shorter chord over most of their length: vertical runs
        vert = slanted.copy()
        if len(ck):
            tall = np.bincount(ck, weights=cw * (chord >= width[ck] * 0.999999), minlength=n)
            vert |= tall > 0.5 * width
        self._vertical(lid, u, vert, slope, pairs, link, ra, rb, ea, eb, lo_e)
        if len(ck):
            m = ~vert[ck]
            self._horizontal(lid, u, ck[m], c0[m], xc[m], cw[m], lo[m], hi[m])

    def _undo_growth(self, lid, u, slanted):
        """The resistance mesh widens the steps of slanted edges (``Index.r_grow``); widths are drawn widths."""
        net, ix = self.net, self.net.ix
        self.grown = np.zeros(len(u))
        ks = np.nonzero(slanted)[0]
        ids = net.target[ix.r_layer[net.target] == lid]
        ids = ids[ix.r_grow[ids].sum(axis=1) > 0]
        if not len(ks) or not len(ids):
            return
        x, y = 0.5 * (u[ks, 0] + u[ks, 2]), 0.5 * (u[ks, 1] + u[ks, 3])
        q, k = GridIndex(ix.R[ids]).query_pairs(np.stack([x, y, x, y], axis=1), pad=0.0)
        g = np.zeros(len(ks))
        np.maximum.at(g, q, ix.r_grow[ids[k]].sum(axis=1))
        self.grown[ks] = g

    # ------------------------------------------------------------- vertical and slanted runs
    def _vertical(self, lid, u, vert, slope, pairs, link, ra, rb, ea, eb, lo_e):
        net = self.net
        ks = np.nonzero(vert)[0]
        if not len(ks):
            return
        n = len(u)
        join = np.zeros((0, 2), dtype=np.int64)
        if len(pairs):
            a, b = pairs[:, 0], pairs[:, 1]
            aligned = (np.abs(u[a, 0] - u[b, 0]) < 2e-3) & (np.abs(u[a, 2] - u[b, 2]) < 2e-3)
            join = pairs[vert[a] & vert[b] & (link | aligned)]
        lab = components(n, join[:, 0], join[:, 1])
        run_of = np.full(n, -1, dtype=np.int64)
        order = ks[np.argsort(lab[ks], kind='mergesort')]
        bounds = np.nonzero(np.diff(lab[order]))[0] + 1
        for members in np.split(order, bounds):
            rid = self.n
            self.n += 1
            run_of[members] = rid
            y0, y1 = float(u[members, 1].min()), float(u[members, 3].max())
            w = float(np.median(u[members, 2] - u[members, 0] - self.grown[members]))
            s = slope[members]
            s = float(np.median(s[~np.isnan(s)])) if (~np.isnan(s)).any() else 0.0
            sine = 1.0 / math.hypot(1.0, s)
            first, last = members[np.argmin(u[members, 1])], members[np.argmax(u[members, 3])]
            xa, xb = 0.5 * (u[first, 0] + u[first, 2]), 0.5 * (u[last, 0] + u[last, 2])
            self.layer.append(lid)
            self.width.append(w * sine)
            length = (y1 - y0) / sine
            self.length.append(length)
            self.box.append([xa, y0, xb, y1])
            self.dir.append([s * sine, sine])
            self.kind.append(KIND_JUNCTION if length < w * sine * 0.5 else KIND_WIRE)
        m = np.nonzero(net.clayer == lid)[0]
        self.cell_run[m] = run_of[net.crect[m]]
        # sections: the row interfaces of each rectangle, and the interfaces between stacked ones
        for k in ks:
            got = self.y_edges.get((lid, k))
            if got is None:
                continue
            pos, rows, nx = got
            ids, xs, ys, _ = net.rect_cells[(lid, k)]
            self._rows(run_of[k], pos, nx, np.arange(rows), np.arange(nx), 0.5 * (xs[0] + xs[-1]), ys)
        if len(ra):
            # a full side of a vertical rectangle, whatever lies across it
            for side, own in ((0, ra), (1, rb)):
                sel = np.nonzero(run_of[own] >= 0)[0]
                if not len(sel):
                    continue
                other = rb if side == 0 else ra
                both = run_of[other[sel]] == run_of[own[sel]]
                if side == 1:
                    sel = sel[~both]                     # counted from the lower rectangle already
                    if not len(sel):
                        continue
                uniq, inv = np.unique(own[sel], return_inverse=True)
                self._e_sec.append(self.n_sections + inv)
                self._e_edge.append(lo_e + sel)
                self._e_sign.append(np.ones(len(sel)))
                self._sec_run.append(run_of[uniq])
                y = u[uniq, 3] if side == 0 else u[uniq, 1]
                self._sec_xy.append(np.stack([0.5 * (u[uniq, 0] + u[uniq, 2]), y], axis=1))
                self.n_sections += len(uniq)

    # ------------------------------------------------------------- horizontal runs
    def _horizontal(self, lid, u, ck, ci, xc, cw, lo, hi):
        """Columns grouped by equal vertical extent; stacked slabs of one wire share it."""
        if not len(ck):
            return
        net = self.net
        ql, qh = np.round(lo / Q).astype(np.int64), np.round(hi / Q).astype(np.int64)
        x0, x1 = xc - 0.5 * cw, xc + 0.5 * cw
        order = np.lexsort((x0, qh, ql))
        reach = x1[order]
        new = np.ones(len(order), dtype=bool)
        far = -np.inf
        ol, oh, ox = ql[order], qh[order], x0[order]
        for i in range(len(order)):
            if i and ol[i] == ol[i - 1] and oh[i] == oh[i - 1] and ox[i] <= far + 1e-6:
                new[i] = False
                far = max(far, reach[i])
            else:
                far = reach[i]
        gid = np.cumsum(new) - 1
        starts = np.append(np.nonzero(new)[0], len(order))
        for g in range(int(gid[-1]) + 1):
            m = order[starts[g]:starts[g + 1]]
            rid = self.n
            self.n += 1
            a, b = float(x0[m].min()), float(x1[m].max())
            y0, y1 = float(lo[m[0]]), float(hi[m[0]])
            w, length = y1 - y0, b - a
            rects = np.unique(ck[m])
            wide = float((u[rects, 2] - u[rects, 0]).max())
            kind = KIND_WIRE
            if length < 0.5 * w:
                kind = KIND_JUNCTION
            elif w > 0.5 * wide and length > 0.8 * wide:
                kind = KIND_PLATE
            self.layer.append(lid)
            self.width.append(w)
            self.length.append(length)
            self.box.append([a, 0.5 * (y0 + y1), b, 0.5 * (y0 + y1)])
            self.dir.append([1.0, 0.0])
            self.kind.append(kind)
            for k in rects:
                cols = np.sort(ci[m[ck[m] == k]])
                self.cell_run[net.rect_cells[(lid, k)][0][:, cols].ravel()] = rid
            self._stack_sections(lid, rid, rects, a, b, w, 0.5 * (y0 + y1))
            if kind == KIND_PLATE:
                self._cross(lid, rid, rects, ck[m], ci[m], a, b, y0, y1)

    # ------------------------------------------------------------- sections
    def _pair_edges(self, span):
        """Edges between stacked rectangles, by the pair they join."""
        net = self.net
        idx = np.arange(span[0], span[1])
        self._pairs = {}
        if not len(idx):
            return
        lower, upper = net.crect[net.ei[idx]], net.crect[net.ej[idx]]
        order = np.lexsort((upper, lower))
        lo, up = lower[order], upper[order]
        cut = np.nonzero((np.diff(lo) != 0) | (np.diff(up) != 0))[0] + 1
        for part in np.split(order, cut):
            self._pairs.setdefault(int(lower[part[0]]), []).append((int(upper[part[0]]), idx[part]))

    def _rows(self, rid, pos, nx, rows, cols, x, ys):
        """Sections along the row interfaces ``rows`` of one rectangle, over its columns ``cols``."""
        if not len(rows) or not len(cols):
            return
        e = pos + (rows[:, None] * nx + cols[None, :])
        self._e_edge.append(e.ravel())
        self._e_sec.append(self.n_sections + np.repeat(np.arange(len(rows)), len(cols)))
        self._e_sign.append(np.ones(e.size))
        self._sec_run.append(np.full(len(rows), rid))
        self._sec_xy.append(np.stack([np.full(len(rows), x), ys[rows + 1]], axis=1))
        self.n_sections += len(rows)

    def _stack_sections(self, lid, rid, rects, a, b, w, y):
        """Cuts across a stack of slabs between ``x = a`` and ``x = b``: cells whose centre is left of the cut
        against the others, through the faces inside the slabs and through the interfaces between them."""
        net = self.net
        centre, faces = {}, []
        for k in rects:
            xs = net.rect_cells[(lid, k)][1]
            centre[int(k)] = 0.5 * (xs[:-1] + xs[1:])
            inner = xs[1:-1]
            faces.append(inner[(inner >= a - 1e-9) & (inner <= b + 1e-9)])
        at = np.unique(np.round(np.concatenate(faces), 6))
        if not len(at) and len(rects) > 1:               # slabs of one cell each: the interfaces alone
            at = np.array([0.5 * (a + b)])
        if not len(at):
            return
        if len(rects) > 1 and len(at) > 1:               # lines meshed a hair apart need one cut only
            keep = np.ones(len(at), dtype=bool)
            keep[1:] = np.diff(at) > 0.02 * w
            keep[-1] = True
            at = at[keep]
        ns = len(at)
        first = self.n_sections
        for k, c in centre.items():
            got = self.x_edges.get((lid, k))
            if got is not None:
                pos, ny, nf = got
                f = np.searchsorted(c, at) - 1            # last cell on the left; its right face is the cut
                s = np.nonzero((f >= 0) & (f < nf))[0]
                if len(s):
                    e = pos + (np.arange(ny)[:, None] * nf + f[s][None, :])
                    self._e_edge.append(e.ravel())
                    self._e_sec.append(first + np.tile(s, ny))
                    self._e_sign.append(np.ones(e.size))
            for other, idx in self._pairs.get(k, ()):
                if other not in centre:
                    continue
                ci = 0.5 * (net.cx0[net.ei[idx]] + net.cx1[net.ei[idx]])
                cj = 0.5 * (net.cx0[net.ej[idx]] + net.cx1[net.ej[idx]])
                lo = np.searchsorted(at, np.minimum(ci, cj), side='right')
                hi = np.searchsorted(at, np.maximum(ci, cj), side='right')
                n = hi - lo                               # a cell centred on the cut counts as right of it ...
                if not n.sum():
                    continue
                rep = np.repeat(np.arange(len(idx)), n)
                step = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
                self._e_edge.append(idx[rep])
                self._e_sec.append(first + lo[rep] + step)
                self._e_sign.append(np.where(ci <= cj, 1.0, -1.0)[rep])
        self._sec_run.append(np.full(ns, rid))
        self._sec_xy.append(np.stack([at, np.full(ns, y)], axis=1))
        self.n_sections += ns

    def _cross(self, lid, rid, rects, ck, ci, a, b, y0, y1):
        """The other direction of a plate: a run of its own, as wide as the plate is long."""
        net = self.net
        full, parts = b - a, []
        for k in rects:
            got = self.y_edges.get((lid, k))
            if got is None:
                continue
            pos, rows, nx = got
            cols = np.sort(ci[ck == k])
            ids, xs, ys, _ = net.rect_cells[(lid, k)]
            span = float((xs[cols + 1] - xs[cols]).sum())
            if span > 0.98 * full:
                parts.append((pos, nx, np.arange(rows), cols, ys))
        if not parts:
            return
        other = self.n
        self.n += 1
        self.twin[rid] = other
        self.layer.append(lid)
        self.width.append(full)
        self.length.append(y1 - y0)
        x = 0.5 * (a + b)
        self.box.append([x, y0, x, y1])
        self.dir.append([0.0, 1.0])
        self.kind.append(KIND_PLATE)
        for pos, nx, rows, cols, ys in parts:
            self._rows(other, pos, nx, rows, cols, x, ys)
