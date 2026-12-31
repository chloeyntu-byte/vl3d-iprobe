"""Results that survive a change: of the conductivities, or of the layout file.

**Another layout session** (the file was written again with a change): the table row of a net is kept under a signature of
everything it was computed from - the net's rectangles, where which currents enter, layer data, waveforms. A net that looks the
same in the new session has its result at once, only the others are solved (``recall`` / ``remember``).

**Edited conductivities** re-solve only the nets they touch. The layout session, the waveforms and the instance map do not depend on electrical values. What does, is the split
between parallel paths, and only on nets with metal or cuts on an edited layer. ``of(state, doc)`` gives the state
for a ``vl3d.tech.v1`` document of electrical values (``Session.with_electrical``), filled with everything an
earlier state already knows about the other nets.
"""
from __future__ import division

import collections
import hashlib
import threading

import numpy as np

from probecore.session import content_key

from .reliability import State

KEEP = 3                   # variants kept per layout session
ROWS = 20000               # table rows remembered over all sessions
_ROWS = collections.OrderedDict()
_ROWS_LOCK = threading.Lock()


def signature(layer):
    """The electrical values of a layer as something to compare."""
    return repr([getattr(layer, name, None) for name in ('sigma', 'rs', 'rho_table', 'r_cut', 'r_area', 'cut_size', 'thickness')])


def changed_layers(a, b):
    """Names of layers whose electrical values differ between two index objects of one layout."""
    before = dict((l.name, signature(l)) for l in a.layers)
    return set(l.name for l in b.layers if before.get(l.name) != signature(l))


def units_on(state, layers):
    """Solve units with metal or cuts on one of the layers."""
    ix, im = state.session.ix, state.map
    ids = [k for k, layer in enumerate(ix.layers) if layer.name in layers]
    hit = np.isin(ix.r_layer, ids) & (im.rect_solve >= 0)
    return set(int(u) for u in np.unique(im.unit_of[im.rect_solve[hit]]))


def carry(new, old, stale):
    """Give ``new`` the inputs of ``old`` and every result of a unit that is not in ``stale``."""
    with old.lock:
        for name in ('wave', 'map', 'bare', 'tech_doc', 'kirchhoff'):
            setattr(new, name, getattr(old, name))
        for store in ('meshes', 'solutions'):
            kept = [(u, v) for u, v in getattr(old, store).items() if u not in stale]
            setattr(new, store, collections.OrderedDict(kept))
        new.records = dict((u, r) for u, r in old.records.items() if u not in stale)
    return new


def of(state, doc):
    """The state to answer from: ``state`` itself without a document or when it changes nothing."""
    view = state.session.with_electrical(doc) if doc else state.session
    if view is state.session or state.wave is None:
        return state
    key = content_key(doc)
    with state.lock:
        store = state.__dict__.setdefault('_variants', collections.OrderedDict())
        for k in [k for k, v in store.items() if v.wave is not state.wave or v.map is not state.map]:
            _stop(store.pop(k))                          # another record was loaded
        found = store.get(key)
        if found is not None:
            store.move_to_end(key)
            return found
        best = None
        for old in [state] + list(store.values()):       # the one that has most of what is still right
            _stop(old)
            stale = units_on(state, changed_layers(old.session.ix, view.ix))
            kept = sum(1 for u in list(old.records) + list(old.solutions) if u not in stale)
            if best is None or kept >= best[0]:
                best = (kept, old, stale)
        made = State(view)
        carry(made, best[1], best[2])
        made.key = content_key([state.key, key])
        store[key] = made
        while len(store) > KEEP:
            _stop(store.popitem(last=False)[1])
        return made


def _stop(state):
    if state.job is not None and state.job.state == 'running':
        state.job.cancel()


# ---------------------------------------------------------------- rows of unchanged nets in another session
def signatures(state):
    """``{unit: signature}`` of what the result of each net is computed from."""
    ix, im, wave = state.session.ix, state.map, state.wave
    region = im.rect_region
    use = (im.rect_solve >= 0) & ((region < 0) | im.wire[region]) & ~ix.r_gate
    rects = np.nonzero(use)[0]
    unit = im.unit_of[im.rect_solve[rects]]
    box = np.round(ix.R[rects] * 1e4).astype(np.int64)
    order = np.lexsort((box[:, 3], box[:, 2], box[:, 1], box[:, 0], ix.r_layer[rects], unit))
    unit, table = unit[order], np.concatenate([ix.r_layer[rects][order][:, None], box[order]], axis=1)
    common = repr([wave.digest, [(l.name, l.kind, signature(l)) for l in ix.layers]]).encode('utf-8')
    entries = collections.defaultdict(list)              # unit -> where currents enter
    if len(im.c_rect):
        solve = im.solve_of[im.c_comp]
        keys = {}
        for k in np.nonzero((solve >= 0) & ~im.wire[im.c_region])[0]:
            r, c, told = int(im.c_region[k]), int(im.c_comp[k]), int(im.c_net[k])
            key = (r, c, told)
            if key not in keys:
                net = im.net_list[told] if told >= 0 else im.net_of_piece.get((r, c), c)
                rows = tuple(im.injections.get((r, net)) or ())
                keys[key] = (tuple(im.regions[r]['paths'][:1]), rows)
            entries[int(im.unit_of[solve[k]])].append((keys[key], tuple(np.round(im.c_box[k] * 1e4).astype(int).tolist()),
                                                       int(im.c_kind[k])))
    for net, ports in im.ports.items():
        for comp in im.net_comps.get(net) or ():
            u = int(im.unit_of[im.solve_of[comp]]) if im.solve_of[comp] >= 0 else -1
            for port in ports:
                pins = sorted((str(p['name']), str(p['layer']), tuple(np.round(p['bbox'], 4).tolist()))
                              for p in im.pins_of.get(comp, []) if im._depth(p.get('hierPath')) == 0)
                entries[u].append((('port', str(port['name']), int(port['index'])), tuple(pins), 0))
    out = {}
    edges = np.nonzero(np.diff(unit))[0] + 1
    for part in np.split(np.arange(len(unit)), edges):
        if len(part):
            u = int(unit[part[0]])
            h = hashlib.sha1(common)
            h.update(table[part].tobytes())
            h.update(repr(sorted(entries.get(u, []), key=repr)).encode('utf-8'))
            out[u] = h.hexdigest()
    return out


def recall(state):
    """Fill the rows of nets that were solved before in another session; returns how many."""
    if getattr(state, '_signed', None) != state.key:
        state._signatures, state._signed = signatures(state), state.key
        with _ROWS_LOCK:
            known = [(u, _ROWS[sig]) for u, sig in state._signatures.items() if sig in _ROWS]
        for u, rec in known:
            state.records.setdefault(u, rec)
        return len(known)
    return 0


def remember(state):
    if getattr(state, '_signed', None) != state.key:
        return
    with _ROWS_LOCK:
        for u, rec in list(state.records.items()):
            sig = state._signatures.get(u)
            if sig is not None and not rec.get('error'):
                _ROWS[sig] = rec
                _ROWS.move_to_end(sig)
        while len(_ROWS) > ROWS:
            _ROWS.popitem(last=False)
