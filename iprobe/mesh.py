"""Current-distribution mesh of a net: finite volumes on a union of rectangles.

The same discretisation as ``probecore.rnet`` (two-point fluxes between rectangular cells, cut arrays as
nodes between two layers), built for a different purpose: every net of a layout in seconds, and currents per
straight run instead of a precise end-to-end resistance. The differences:

* cuts are grouped by the pair of rectangles they join and by a tile whose size follows the narrower of the
  two, so a strap is stitched all along its length instead of at one node;
* mesh lines closer than a quarter of the conductor's width are merged; a uniform stretch of wire is one
  or two cells however long it is, because the current in it is uniform;
* narrow wires are one cell wide.
"""
from __future__ import division

import math

import numpy as np

from probecore import geom
from probecore.errors import Cancelled, ProbeError
from probecore.spatial import GridIndex

WIDE_UM = 1.0          # wires at least this wide get two cells across (local crowding)
THIN = 0.25            # merge mesh lines closer than this fraction of the smaller side
MAX_LINES = 40         # mesh lines per side of a plate
MAX_ALONG = 400        # mesh lines along a wire


def _snap(rects, tol):
    out = np.array(rects, dtype=float, copy=True)
    for cols in ((0, 2), (1, 3)):
        vals = out[:, cols].ravel()
        if not len(vals):
            continue
        order = np.argsort(vals, kind='mergesort')
        sv = vals[order]
        start = np.concatenate([[True], np.diff(sv) > tol])
        rep = sv[start][np.cumsum(start) - 1]
        snapped = np.empty_like(vals)
        snapped[order] = rep
        out[:, cols] = snapped.reshape(-1, 2)
    return out


def _lines(points, lo, hi, across, least, solid=()):
    """Sorted mesh lines from candidate points: ends kept, near-duplicates merged, graded, at least ``least``
    intervals. ``solid``: spans of cut arrays, one node each; a line inside would cut current that passes through
    the node."""
    size = hi - lo
    dmin = max(THIN * min(across, size), size / (MAX_ALONG if size > 3.0 * across else MAX_LINES), 1e-4)
    pts = sorted(p for p in points if lo + 0.5 * dmin < p < hi - 0.5 * dmin)
    kept = [lo]
    for p in pts:
        if p - kept[-1] >= dmin:
            kept.append(p)
    kept.append(hi)
    if len(kept) > 2 and kept[-1] - kept[-2] < dmin:
        del kept[-2]
    out = [kept[0]]
    for a, b in zip(kept, kept[1:]):
        gap = b - a
        if gap > 3.0 * across and not any(s <= a + dmin and b - dmin <= e for s, e in solid):
            # uniform stretch between two disturbed ends
            out.append(a + across)
            out.append(b - across)
        out.append(b)
    if len(out) - 1 < least:
        k = int(math.ceil(least / float(len(out) - 1)))
        fine = [out[0]]
        for a, b in zip(out, out[1:]):
            fine.extend(a + (b - a) * i / k for i in range(1, k + 1))
        out = fine
    return np.array(out)


class Mesh(object):
    def __init__(self, ix, target, boxes=None, cancelled=None):
        self.ix = ix
        self.target = target = np.asarray(target, dtype=np.int64)
        R, rl, layers = ix.R, ix.r_layer, ix.layers
        tl = rl[target]
        self.cond_layers = sorted(set(int(l) for l in tl if layers[l].is_conductor))
        cut_layers = sorted(set(int(l) for l in tl if layers[l].is_cut))
        self.unions, grids = {}, {}
        for lid in self.cond_layers:
            ids = target[tl == lid]
            rr = R[ids].copy()
            rr[:, 0] -= ix.r_grow[ids, 0]
            rr[:, 2] += ix.r_grow[ids, 1]
            u = geom.union(_snap(rr, 1e-4))
            u = u[(u[:, 2] - u[:, 0] > 1e-5) & (u[:, 3] - u[:, 1] > 1e-5)]
            self.unions[lid] = u
            grids[lid] = GridIndex(u)
        self._groups(target, tl, cut_layers, grids)
        self._cells(boxes or [], cancelled)
        self._via_edges()

    # ------------------------------------------------------------- cut groups
    def _groups(self, target, tl, cut_layers, grids):
        ix, layers = self.ix, self.ix.layers
        self.groups = []
        self.rect_boxes = {}                             # (layer, union rect) -> [box of a group landing on it]
        for lid in cut_layers:
            layer = layers[lid]
            ids = target[tl == lid]
            r = ix.R[ids]
            land = np.full((len(ids), 2, 2), -1, dtype=np.int64)       # (cut, side, [conductor layer, rect])
            width = np.full((len(ids), 2), np.inf)
            for side, ends in enumerate((layer.lower, layer.upper)):
                cand = [ix.layer_id[e] for e in ends if e in ix.layer_id and ix.layer_id[e] in self.unions]
                # the nearest conductor wins, as in the connectivity
                cand.sort(key=lambda l: -(layers[l].zt or 0.0) if side == 0 else (layers[l].zb or 0.0))
                for eid in cand:
                    open_ = np.nonzero(land[:, side, 0] < 0)[0]
                    if not len(open_):
                        break
                    q, k = grids[eid].query_pairs(r[open_], pad=0.0)
                    if not len(q):
                        continue
                    u = self.unions[eid][k]
                    b = r[open_[q]]
                    ov = np.clip(np.minimum(b[:, 2], u[:, 2]) - np.maximum(b[:, 0], u[:, 0]), 0, None) \
                        * np.clip(np.minimum(b[:, 3], u[:, 3]) - np.maximum(b[:, 1], u[:, 1]), 0, None)
                    order = np.lexsort((-ov, q))
                    q, k, ov = q[order], k[order], ov[order]
                    first = np.ones(len(q), dtype=bool)
                    first[1:] = q[1:] != q[:-1]
                    first &= ov > 0
                    c = open_[q[first]]
                    land[c, side, 0] = eid
                    land[c, side, 1] = k[first]
                    un = self.unions[eid][k[first]]
                    width[c, side] = np.minimum(un[:, 2] - un[:, 0], un[:, 3] - un[:, 1])
            size = np.maximum(r[:, 2] - r[:, 0], r[:, 3] - r[:, 1])
            base = max(8.0 * float(np.median(size)), 0.5)
            narrow = width.min(axis=1)
            narrow = np.where(np.isfinite(narrow), narrow, base)
            level = np.floor(np.log2(np.maximum(2.0 * narrow / base, 1.0))).astype(np.int64)
            tile = base * 2.0 ** level
            tx = np.floor(0.5 * (r[:, 0] + r[:, 2]) / tile).astype(np.int64)
            ty = np.floor(0.5 * (r[:, 1] + r[:, 3]) / tile).astype(np.int64)
            key = np.stack([land[:, 0, 0], land[:, 0, 1], land[:, 1, 0], land[:, 1, 1], level, tx, ty], axis=1)
            order = np.lexsort(key.T[::-1])
            ks = key[order]
            new = np.ones(len(ks), dtype=bool)
            new[1:] = (ks[1:] != ks[:-1]).any(axis=1)
            starts = np.append(np.nonzero(new)[0], len(ks))
            rs = r[order]
            lo = np.minimum.reduceat(rs[:, :2], starts[:-1], axis=0) if len(ks) else rs[:, :2]
            hi = np.maximum.reduceat(rs[:, 2:], starts[:-1], axis=0) if len(ks) else rs[:, 2:]
            for g in range(len(starts) - 1):
                m = order[starts[g]:starts[g + 1]]
                box = [float(lo[g, 0]), float(lo[g, 1]), float(hi[g, 0]), float(hi[g, 1])]
                k = ks[starts[g]]
                grp = {'layer': lid, 'rects': ids[m], 'n': int(len(m)), 'bbox': box, 'cutBoxes': r[m],
                       'rCut': float(layer.r_cut or 0.0), 'land': [(int(k[0]), int(k[1])), (int(k[2]), int(k[3]))]}
                grp['dangling'] = bool(k[0] < 0 or k[2] < 0)
                c = grp['cutBoxes']
                grp['cutArea'] = float(((c[:, 2] - c[:, 0]) * (c[:, 3] - c[:, 1])).mean())
                self.groups.append(grp)
                for eid, u in grp['land']:
                    if eid >= 0:
                        self.rect_boxes.setdefault((eid, u), []).append(box)

    # ------------------------------------------------------------- cells
    def _cells(self, boxes, cancelled):
        ix, layers = self.ix, self.ix.layers
        node = 0
        X0, X1, Y0, Y1, LY, GS, RC = [], [], [], [], [], [], []
        EI, EJ, EG, EK = [], [], [], []
        self.rect_cells, self.x_edges, self.y_edges, self.stack_edges = {}, {}, {}, {}
        n_edge = 0
        for lid in self.cond_layers:
            if cancelled is not None and cancelled():
                raise Cancelled()
            u = self.unions[lid]
            layer = layers[lid]
            by_bot, by_top = {}, {}
            kb, kt = np.round(u[:, 1], 6).tolist(), np.round(u[:, 3], 6).tolist()
            for k in range(len(u)):
                by_bot.setdefault(kb[k], []).append(k)
                by_top.setdefault(kt[k], []).append(k)
            pairs = []
            for y, lows in by_top.items():
                highs = by_bot.get(y)
                if not highs:
                    continue
                a, b = np.array(lows), np.array(highs)
                ov = np.minimum(u[a, 2][:, None], u[b, 2][None, :]) - np.maximum(u[a, 0][:, None], u[b, 0][None, :])
                i, j = np.nonzero(ov > 1e-9)
                pairs.extend(zip(a[i].tolist(), b[j].tolist()))
            near = {}
            for a, b in pairs:
                near.setdefault(a, []).append(b)
                near.setdefault(b, []).append(a)
            extra = np.array([b for l, b in boxes if l == lid or l is None]).reshape(-1, 4)
            tb = {}
            if len(extra):
                q, k = GridIndex(u).query_pairs(extra, pad=0.0)
                for i, j in zip(q.tolist(), k.tolist()):
                    tb.setdefault(j, []).append(extra[i])
            ul = u.tolist()
            xl, yl = [None] * len(u), [None] * len(u)
            for k in range(len(u)):
                x0, y0, x1, y1 = ul[k]
                w, h = x1 - x0, y1 - y0
                xb, yb = [], []
                for o in near.get(k, ()):
                    xb.append(ul[o][0])
                    xb.append(ul[o][2])
                for b in self.rect_boxes.get((lid, k), []) + tb.get(k, []):
                    xb.append(b[0]); xb.append(b[2])
                    yb.append(b[1]); yb.append(b[3])
                small, big = (h, w) if w >= h else (w, h)
                if big < 3.0 * small:
                    least = (3, 3) if small >= WIDE_UM else (2, 2)
                else:
                    across = 2 if small >= WIDE_UM else 1
                    least = (2, across) if w >= h else (across, 2)
                    if across == 1:                      # narrow wire: no lines along it
                        if w >= h:
                            yb = []
                        else:
                            xb = []
                arr = self.rect_boxes.get((lid, k), ())
                xl[k] = _lines(xb, x0, x1, h, least[0], [(b[0], b[2]) for b in arr] if w > 3.0 * h else ())
                yl[k] = _lines(yb, y0, y1, w, least[1], [(b[1], b[3]) for b in arr] if h > 3.0 * w else ())
            # matching x lines across an interface, so that no cell shorts a finer neighbour
            for a, b in pairs + [(b, a) for a, b in pairs]:
                add = xl[b][1:-1]
                xa = xl[a]
                if not len(add) or (len(xa) == 2 and ul[a][2] - ul[a][0] < WIDE_UM and
                                    ul[a][3] - ul[a][1] > 3.0 * (ul[a][2] - ul[a][0])):
                    continue
                add = add[(add > xa[0]) & (add < xa[-1])]
                if not len(add):
                    continue
                dmin = THIN * min(ul[a][3] - ul[a][1], ul[b][3] - ul[b][1], ul[a][2] - ul[a][0])
                pos = np.searchsorted(xa, add)
                gap = np.minimum(add - xa[pos - 1], xa[np.minimum(pos, len(xa) - 1)] - add)
                add = add[gap > max(dmin, 1e-4)]
                if len(add) and len(xa) + len(add) <= MAX_ALONG:
                    xl[a] = np.union1d(xa, add)
            for k in range(len(u)):
                x0, y0, x1, y1 = ul[k]
                xs, ys = xl[k], yl[k]
                nx, ny = len(xs) - 1, len(ys) - 1
                ids = node + np.arange(nx * ny).reshape(ny, nx)
                node += nx * ny
                rs = layer.sheet_resistance(min(x1 - x0, y1 - y0))
                if rs is None or rs <= 0:
                    raise ProbeError('RCP-E1101', 'layer %s has no sheet resistance' % layer.name)
                gs = 1.0 / rs
                X0.append(np.tile(xs[:-1], ny)); X1.append(np.tile(xs[1:], ny))
                Y0.append(np.repeat(ys[:-1], nx)); Y1.append(np.repeat(ys[1:], nx))
                LY.append(np.full(nx * ny, lid, dtype=np.int64)); GS.append(np.full(nx * ny, gs))
                RC.append(np.full(nx * ny, k, dtype=np.int64))
                self.rect_cells[(lid, k)] = (ids, xs, ys, gs)
                dx, dy = np.diff(xs), np.diff(ys)
                if nx > 1:
                    g = gs * dy[:, None] / (0.5 * (dx[:-1] + dx[1:]))[None, :]
                    EI.append(ids[:, :-1].ravel()); EJ.append(ids[:, 1:].ravel()); EG.append(g.ravel())
                    self.x_edges[(lid, k)] = (n_edge, ny, nx - 1)
                    n_edge += g.size
                if ny > 1:
                    g = gs * dx[None, :] / (0.5 * (dy[:-1] + dy[1:]))[:, None]
                    EI.append(ids[:-1, :].ravel()); EJ.append(ids[1:, :].ravel()); EG.append(g.ravel())
                    self.y_edges[(lid, k)] = (n_edge, ny - 1, nx)
                    n_edge += g.size
            start = n_edge
            for a, b in pairs:
                ida, xa, ya, ga = self.rect_cells[(lid, a)]
                idb, xb_, yb_, gb = self.rect_cells[(lid, b)]
                ov = np.minimum(xa[1:, None], xb_[None, 1:]) - np.maximum(xa[:-1, None], xb_[None, :-1])
                i, j = np.nonzero(ov > 1e-9)
                EI.append(ida[-1, i]); EJ.append(idb[0, j])
                EG.append(ov[i, j] / (0.5 * (ya[-1] - ya[-2]) / ga + 0.5 * (yb_[1] - yb_[0]) / gb))
                n_edge += len(i)
            self.stack_edges[lid] = (start, n_edge)
            EK.append(np.full(n_edge - sum(len(k) for k in EK), lid, dtype=np.int64))
        cat = lambda v, dt=float: np.concatenate(v) if v else np.zeros(0, dtype=dt)
        self.n_cells = node
        self.cx0, self.cx1, self.cy0, self.cy1 = cat(X0), cat(X1), cat(Y0), cat(Y1)
        self.clayer, self.cg, self.crect = cat(LY, np.int64), cat(GS), cat(RC, np.int64)
        self._ei, self._ej, self._eg, self._ek = [cat(EI, np.int64)], [cat(EJ, np.int64)], [cat(EG)], [cat(EK, np.int64)]

    # ------------------------------------------------------------- cuts between layers
    def _via_edges(self):
        ng = len(self.groups)
        self.group_node = np.full(ng, -1, dtype=np.int64)
        node = self.n_cells
        sides = []                                       # (group, layer, rect, side) of every landing
        for gi, grp in enumerate(self.groups):
            if grp['rCut'] <= 0 or (grp['land'][0][0] < 0 and grp['land'][1][0] < 0):
                continue
            self.group_node[gi] = node
            node += 1
            for side, (lid, k) in enumerate(grp['land']):
                if lid >= 0:
                    sides.append((gi, lid, k, side))
        EI, EJ, EG, EK, UP = [], [], [], [], []
        for gi, lid, k, side in sides:
            grp = self.groups[gi]
            ids, xs, ys, _ = self.rect_cells[(lid, k)]
            b = grp['cutBoxes']
            # overlap of the cuts with the tensor cells of the rectangle they land on
            ox = np.clip(np.minimum(b[:, 2][:, None], xs[None, 1:]) - np.maximum(b[:, 0][:, None], xs[None, :-1]), 0, None)
            oy = np.clip(np.minimum(b[:, 3][:, None], ys[None, 1:]) - np.maximum(b[:, 1][:, None], ys[None, :-1]), 0, None)
            area = oy.T.dot(ox)
            j, i = np.nonzero(area > 1e-12)
            if not len(j):
                continue
            a = area[j, i]
            g = (1.0 if grp['dangling'] else 2.0) * grp['n'] / grp['rCut']
            EI.append(ids[j, i]); EJ.append(np.full(len(j), self.group_node[gi], dtype=np.int64))
            EG.append(g * a / a.sum()); EK.append(np.full(len(j), -1 - gi, dtype=np.int64))
            UP.append(np.full(len(j), side, dtype=np.int64))
        self.n_nodes = node
        cat = lambda v, dt=float: np.concatenate(v) if v else np.zeros(0, dtype=dt)
        self.ei = np.concatenate(self._ei + [cat(EI, np.int64)])
        self.ej = np.concatenate(self._ej + [cat(EJ, np.int64)])
        self.eg = np.concatenate(self._eg + [cat(EG)])
        self.ekind = np.concatenate(self._ek + [cat(EK, np.int64)])
        self.via_side = cat(UP, np.int64)                # per via edge: 0 from the lower layer, 1 from the upper
        del self._ei, self._ej, self._eg, self._ek

    # ------------------------------------------------------------- lookups (also used by probecore.rnet helpers)
    def cells_in_box(self, lid, box):
        m = self.clayer == lid if lid is not None else np.ones(self.n_cells, dtype=bool)
        x0, y0, x1, y1 = box
        if x1 - x0 < 1e-9 and y1 - y0 < 1e-9:
            inside = m & (self.cx0 <= x0 + 1e-9) & (self.cx1 >= x0 - 1e-9) & (self.cy0 <= y0 + 1e-9) \
                & (self.cy1 >= y0 - 1e-9)
            return np.nonzero(inside)[0]
        ov = (np.minimum(self.cx1, x1) - np.maximum(self.cx0, x0) > 1e-9) & \
             (np.minimum(self.cy1, y1) - np.maximum(self.cy0, y0) > 1e-9)
        return np.nonzero(m & ov)[0]

    def nearest_cell(self, lid, x, y):
        m = np.nonzero(self.clayer == lid)[0] if lid is not None else np.arange(self.n_cells)
        if not len(m):
            return None, None
        dx = np.maximum(np.maximum(self.cx0[m] - x, x - self.cx1[m]), 0)
        dy = np.maximum(np.maximum(self.cy0[m] - y, y - self.cy1[m]), 0)
        d = np.hypot(dx, dy)
        k = int(np.argmin(d))
        return int(m[k]), float(d[k])
