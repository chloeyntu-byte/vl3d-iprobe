"""Connected pieces of a layout net when conductors that join two circuit nodes are taken out.

A coil is one piece of metal, and a film resistor one piece of poly: geometrically their ends belong to one
net, in the circuit they do not. ``split`` re-labels the affected nets twice:

* *fine* pieces leave out the metal of wire devices (coils) and the bodies of resistors: the circuit nodes;
* *solve* pieces leave out only the resistor bodies: metal that carries current as one network.

Connectivity follows ``probecore.index``: touching rectangles of a layer, and cuts to the nearest conductor
below and above.
"""
from __future__ import division

import numpy as np

from probecore.spatial import GridIndex, components

TOL = 1e-6


def edges(ix, ids):
    """Connections among the rectangles ``ids``: pairs of positions in ``ids``."""
    R, layer_of = ix.R[ids], ix.r_layer[ids]
    pos = {}
    grids = {}
    out_a, out_b = [], []
    for lid in np.unique(layer_of):
        pos[int(lid)] = np.nonzero(layer_of == lid)[0]
        grids[int(lid)] = GridIndex(R[pos[int(lid)]])
    for lid, p in pos.items():
        layer = ix.layers[lid]
        if layer.is_conductor:
            a, b = grids[lid].self_pairs(pad=TOL)
            if len(a):
                a, b = p[a], p[b]
                dx = np.minimum(R[a, 2], R[b, 2]) - np.maximum(R[a, 0], R[b, 0])
                dy = np.minimum(R[a, 3], R[b, 3]) - np.maximum(R[a, 1], R[b, 1])
                ok = (dx >= -TOL) & (dy >= -TOL) & ((dx > TOL) | (dy > TOL))
                out_a.append(a[ok])
                out_b.append(b[ok])
            continue
        for side, upward in ((layer.lower, False), (layer.upper, True)):
            hit_a, hit_b, hit_z = [], [], []
            for end in side:
                eid = ix.layer_id.get(end)
                if eid not in grids or not ix.layers[eid].is_conductor:
                    continue
                q, k = grids[eid].query_pairs(R[p], pad=TOL)
                if not len(q):
                    continue
                a, b = p[q], pos[eid][k]
                dx = np.minimum(R[a, 2], R[b, 2]) - np.maximum(R[a, 0], R[b, 0])
                dy = np.minimum(R[a, 3], R[b, 3]) - np.maximum(R[a, 1], R[b, 1])
                ok = (dx > TOL) & (dy > TOL)
                z = ix.layers[eid].zb if upward else ix.layers[eid].zt
                hit_a.append(a[ok])
                hit_b.append(b[ok])
                hit_z.append(np.full(int(ok.sum()), (z if upward else -z) if z is not None else 0.0))
            if not hit_a:
                continue
            a, b, z = np.concatenate(hit_a), np.concatenate(hit_b), np.concatenate(hit_z)
            best = np.full(len(ids), np.inf)
            np.minimum.at(best, a, z)
            ok = z <= best[a] + 1e-9
            out_a.append(a[ok])
            out_b.append(b[ok])
    cat = lambda v: np.concatenate(v) if v else np.zeros(0, dtype=np.int64)
    return cat(out_a), cat(out_b)


def split(ix, wire_rect, body_rect):
    """``(fine, solve, parent_fine, parent_solve)``: a label per rectangle (-1 = taken out) and, per label,
    the geometric component it came from. Nets without coils or resistors keep their component number."""
    out = wire_rect | body_rect
    whole = np.arange(ix.n_comp, dtype=np.int64)
    if not out.any():
        return ix.comp.copy(), ix.comp.copy(), whole, whole.copy()
    hit = np.zeros(ix.n_comp, dtype=bool)
    hit[ix.comp[out]] = True
    ids = np.nonzero(hit[ix.comp])[0]
    a, b = ix.edges
    m = hit[ix.comp[a]]
    place = np.zeros(len(ix.comp), dtype=np.int64)
    place[ids] = np.arange(len(ids))
    a, b = place[a[m]], place[b[m]]

    def relabel(gone):
        keep = ~(gone[a] | gone[b])
        piece = components(len(ids), a[keep], b[keep])
        live = np.nonzero(~gone)[0]
        # numbered by component, then by the first rectangle
        code, first = np.unique(piece[live], return_index=True)
        order = np.lexsort((first, ix.comp[ids[live[first]]]))
        rank = np.empty(len(code), dtype=np.int64)
        rank[order] = np.arange(len(code))
        label = ix.comp.copy()
        label[ids[gone]] = -1
        label[ids[live]] = ix.n_comp + rank[np.searchsorted(code, piece[live])]
        return label, np.concatenate([whole, ix.comp[ids[live[first[order]]]]])
    fine, parents_f = relabel(out[ids])
    solve, parents_s = relabel(body_rect[ids])
    return fine, solve, parents_f, parents_s
