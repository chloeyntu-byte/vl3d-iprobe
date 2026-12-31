"""The reliability table as the viewer wants it: every net at once, results as they arrive.

``/iprobe/table`` pages over complete rows. A panel that follows a running analysis needs less per request:
the list of nets once, then only the rows finished since the last call. ``after`` is the number of finished
rows the client has; the order of finished rows never changes for one set of waveforms.
"""
from __future__ import division

import time

import numpy as np

from probecore.errors import ProbeError
from probecore.jsonutil import plain

from . import limits as limmod, progress, variants
from .names import drawn_layer
from .reliability import METRICS, net_result, rate

NEAR = 0.8                 # share of a limit from which a net is worth a look
HOTSPOTS = 60
SAME_PLACE_UM = 2.0        # cut arrays and segments of a net this close are one place to look at


def verdict(ratio):
    return 'none' if ratio is None else 'over' if ratio > 1.0 else 'near' if ratio >= NEAR else 'ok'


def block_of(name):
    """``A/B/n1`` -> ``A/B``: the block a net is local to; '' for nets of the top cell."""
    return name.rsplit('/', 1)[0] if '/' in name else ''


def slim(unit, rec, table):
    if rec.get('error'):
        return {'unit': unit, 'state': 'error', 'error': rec['error'].get('message') or 'failed'}
    row = rate(rec, table)
    out = {'unit': unit, 'state': 'done', 'ratio': dict((m, w['ratio']) for m, w in row['worst'].items()),
           'worstRatio': row['worstRatio'], 'worstMetric': row['worstMetric'], 'margin': row['margin'],
           'verdict': verdict(row['worstRatio']), 'over': row['over'], 'maxA': row['maxA'],
           'jMax': row['jMaxMaPerUm2'], 'imbalance': row['imbalance'], 'run': row['worstRun'], 'cut': row['worstCut']}
    if row.get('assumedPins'):
        out['assumedPins'] = row['assumedPins']
    return out


def overview(state, tech=None, after=0, start=True):
    """``{key, total, done, complete, rows, nets?, limits?, hotspots?}``. ``nets`` and ``limits`` only with
    ``after = 0``, ``hotspots`` (the most loaded places of the layout) only once everything is done."""
    t0 = time.time()
    state.need_waveforms()
    recalled = variants.recall(state)
    if start:
        state.start()
    variants.remember(state)
    with state.lock:
        key, records = state.key, state.records
        cached = getattr(state, '_overview', None)
        if cached is None or cached[0] != key:
            cached = state._overview = (key, state.units())
    names = cached[1]
    table = state.limit_table(tech)
    known = set(u[0] for u in names)
    finished = [u for u in list(records) if u in known]
    try:
        after = min(max(int(after or 0), 0), len(finished))
    except (TypeError, ValueError):
        raise ProbeError('IPR-E4001', 'after must be a number')
    out = {'key': key[:16], 'total': len(names), 'done': len(finished), 'complete': len(finished) == len(names),
           'rows': [slim(u, records[u], table) for u in finished[after:]]}
    if not after:
        out['nets'] = [{'unit': unit, 'net': name, 'block': block_of(name), 'shapes': count,
                        'schematicNets': state.map.schematic_nets(comps)} for unit, name, comps, count in names]
        out['limits'] = limmod.describe(table)
    if out['complete']:
        out['hotspots'] = hotspots(state, table)
    if state.job is not None and state.job.state == 'error':
        out['error'] = state.job.error
    running = state.table_progress()
    if running:
        out['progress'] = running
    if not after:
        out['recalled'] = recalled
    out['timing'] = {'wallSeconds': round(time.time() - t0, 4)}
    return plain(out)


def places(items, distance=SAME_PLACE_UM):
    """Loaded segments and cut arrays (worst first) as places: what belongs to one net and lies within ``distance`` of
    a worse one is counted there. A stack of vias is one thing to fix, not twenty rows. Adds ``layers`` (in the
    order met), ``segments`` and ``arrays`` (how many of each the place stands for)."""
    out, cells = [], {}
    for item in items:
        x, y = item['at']['x'], item['at']['y']
        i, j = int(np.floor(x / distance)), int(np.floor(y / distance))
        near = [p for a in (i - 1, i, i + 1) for b in (j - 1, j, j + 1) for p in cells.get((item['net'], a, b), ())
                if (p['at']['x'] - x) ** 2 + (p['at']['y'] - y) ** 2 <= distance ** 2]
        if near:
            place = near[0]
        else:
            place = dict(item, layers=[], segments=0, arrays=0)
            out.append(place)
            cells.setdefault((item['net'], i, j), []).append(place)
        place['arrays' if item['type'] == 'via' else 'segments'] += 1
        if item['layer'] not in place['layers']:
            place['layers'].append(item['layer'])
    return out


def hotspots(state, table, top=HOTSPOTS, metrics=METRICS):
    """The most loaded places of the whole layout by the limits of ``metrics``, with a height for drawing."""
    z = dict((l.name, l.zt if l.is_conductor else 0.5 * ((l.zb or 0.0) + (l.zt or 0.0))) for l in state.session.ix.layers)
    rows = places(state.violations(table, 20 * top, metrics))[:top]
    for row in rows:
        row['at'] = dict(row['at'], zUm=z.get(row['layer']) or 0.0)
        row['verdict'] = verdict(row['ratio'])
    return rows


def on_metal(session, indices, most=200):
    """The conductor shapes meant by some shapes of the layout: themselves, or, for figures that are no metal of their
    own (a pin or label figure is often all that carries the name of a net), the metal of that layer below them."""
    ix, layout = session.ix, session.layout
    try:
        shapes = np.unique(np.asarray([int(i) for i in indices or []], dtype=np.int64))
    except (TypeError, ValueError):
        raise ProbeError('IPR-E4001', 'indices must be shape numbers')
    metal = np.array([l.is_conductor for l in ix.layers] + [False], dtype=bool)
    own = np.unique(ix.r_shape[np.isin(ix.r_shape, shapes)])
    if len(own):
        return own
    found = []
    for i in shapes[(shapes >= 0) & (shapes < layout.n_shapes)][:most]:
        x0, y0, x1, y1 = layout.shape_bbox[i]
        hit = np.nonzero((ix.R[:, 0] < x1) & (ix.R[:, 2] > x0) & (ix.R[:, 1] < y1) & (ix.R[:, 3] > y0) & metal[ix.r_layer])[0]
        lid = ix.layer_id.get(session.tech.canonical(layout.shape_layer[i]))
        same = hit[ix.r_layer[hit] == lid] if lid is not None else hit[:0]
        if len(same):
            found.append(ix.r_shape[same])
        elif lid is None and len(hit):                   # a layer without a role: the highest metal there
            top = max(set(ix.r_layer[hit].tolist()), key=lambda l: ix.layers[l].zt or 0.0)
            found.append(ix.r_shape[hit[ix.r_layer[hit] == top]])
    return np.unique(np.concatenate(found)) if found else own


def connected(state, indices):
    """Every shape on the pieces of metal the given shapes belong to, coils included; needs no waveforms.
    ``direct``: the given shapes are metal themselves. ``ends``: the two device contacts farthest apart on it."""
    ix = state.session.ix
    shapes = on_metal(state.session, indices)
    comps = np.unique(ix.comp[np.isin(ix.r_shape, shapes)])
    comps = comps[comps >= 0]
    given = set(int(i) for i in indices or [])
    return {'shapeIndices': np.unique(ix.r_shape[np.isin(ix.comp, comps)]).tolist(),
            'direct': bool(given & set(shapes.tolist())), 'ends': contact_ends(state, comps)}


def contact_ends(state, comps):
    """[{at, layer, device}] of the two device contacts that are farthest apart on these pieces of metal, or []."""
    from .reliability import _bare_map
    ix = state.session.ix
    im = state.map or state.bare
    if im is None:
        im = state.bare = _bare_map(state.session)
    pick = np.nonzero(np.isin(ix.comp[im.c_rect], comps) & ~im.wire[im.c_region])[0] if len(im.c_rect) else np.zeros(0, dtype=int)
    if len(pick) < 2:
        return []
    mid = 0.5 * (im.c_box[pick][:, :2] + im.c_box[pick][:, 2:])
    a = 0
    for _ in range(3):                                   # the far end of the far end: good enough to drive a net
        b = int(np.argmax(((mid - mid[a]) ** 2).sum(axis=1)))
        a, b = b, a
    if a == b or im.c_region[pick[a]] == im.c_region[pick[b]] and not np.any(mid[a] != mid[b]):
        return []
    out = []
    for k in (b, a):
        rect = im.c_inner[pick[k]] if im.c_kind[pick[k]] == 2 else im.c_rect[pick[k]]
        paths = im.regions[im.c_region[pick[k]]]['paths']
        out.append({'at': {'x': float(mid[k][0]), 'y': float(mid[k][1])}, 'layer': ix.layers[int(ix.r_layer[rect])].name,
                    'device': paths[0] if paths else ''})
    return out


def heatmap(state, metric='worst', tech=None, cancelled=None):
    """Share of the limit of every shape of every solved net: the whole layout in one picture. ``metric``:
    avg, rms, peak, or ``worst`` of the three. Shapes on layers without a limit have ``null``. ``hotspots``: the most loaded
    places by the same metric."""
    t0 = time.time()
    state.need_waveforms()
    if metric != 'worst' and metric not in METRICS:
        raise ProbeError('IPR-E4001', 'metric must be avg, rms, peak or worst')
    table = state.limit_table(tech)
    indices, values, skipped = [], [], 0
    with state.lock:
        records = state.records
    units = state.units()
    progress.stage('colour')
    work, ready = float(sum(u[3] for u in units)) or 1.0, 0.0
    for unit, name, _, size in units:
        progress.count(ready, work)
        ready += size
        rec = records.get(unit)
        if rec is None or rec.get('error'):
            skipped += 1
            continue
        best = None
        for m in METRICS if metric == 'worst' else (metric,):
            maps = net_result(state, state.solution(unit, cancelled), name, m, None, table, 0, 0, 0, True, state.wave)['maps']
            got = maps.get('limitRatio') or [None] * len(maps['shapeIndices'])
            got = np.array([np.nan if v is None else v for v in got], dtype=float)
            best = got if best is None else np.fmax(best, got)
        indices += maps['shapeIndices']
        values += [None if v != v else round(v, 4) for v in best.tolist()]
    return {'metric': metric, 'maps': {'shapeIndices': indices, 'limitRatio': values}, 'netsLeftOut': skipped,
            'hotspots': plain(hotspots(state, table, metrics=METRICS if metric == 'worst' else (metric,))),
            'timing': {'wallSeconds': round(time.time() - t0, 4)}}


def trace(state, net=None, indices=None, run=None, cut=None, points=640):
    """Current over the window at one place of a net: a run (``run`` of the net result), a cut array (``cut``, the
    position in the backend's list of arrays) or, by default, the most loaded run in rms."""
    state.need_waveforms()
    unit = state.resolve_unit(net, on_metal(state.session, indices) if indices else None)
    sol = state.solution(unit)
    tab, runs, groups = sol.table, sol.mesh.runs, sol.mesh.net.groups
    layers = state.session.ix.layers
    try:
        run, cut = None if run is None else int(run), None if cut is None else int(cut)
    except (TypeError, ValueError):
        raise ProbeError('IPR-E4001', 'run and cut are numbers')
    if cut is not None and 0 <= cut < len(groups):
        amps, what = sol.via[cut], {'cut': cut, 'layer': layers[int(groups[cut]['layer'])].name, 'cuts': int(groups[cut]['n'])}
    elif runs.n:
        if run is None or not 0 <= run < runs.n:
            j = tab.value['rms'] / np.maximum(runs.width, 1e-9)
            run = int(np.argmax(j))
        at = int(tab.where['rms'][run])
        amps = sol.sections[at] if at >= 0 else np.zeros(sol.sections.shape[1])
        what = {'run': run, 'layer': layers[int(runs.layer[run])].name, 'widthUm': round(float(runs.width[run]), 4)}
    else:
        raise ProbeError('RCP-E2001', 'the net has no metal to look at')
    wave = amps.dot(sol.shapes) if sol.shapes.shape[0] else np.zeros(state.wave.count)
    step = max(1, int(np.ceil(len(wave) / float(max(16, min(int(points or 640), 4000))))))
    return dict(what, t0S=state.wave.t0, dtS=state.wave.dt * step, valuesA=[float('%.5g' % v) for v in wave[::step]])


# ---------------------------------------------------------------- the simulated currents as an excitation
def excitation(state, limit=20000):
    """The terminal currents as a ``vl3d.excitation.v2`` document for the other plugins.

    One terminal per place where current enters the wiring: pins of the design and (device, net) contacts,
    ``+`` into the metal. A coil is wiring here, and what flows through it is not an injection; its ends are listed with
    ``role: "through"`` and the current that enters the coil there, which is what a field solver drives it with.
    ``at.layer`` is the layer's name in the layout. With a period in the record, ``currentA`` / ``phaseDeg`` are the phasor at the fundamental.
    """
    state.need_waveforms()
    im, wave, ix = state.map, state.wave, state.session.ix
    f0 = (wave.header.get('window') or {}).get('f0Hz')
    probe = None
    if f0 and f0 * wave.dt < 0.25:
        count = max(1, int(round(np.floor(wave.count * wave.dt * f0 + 1e-6) / (f0 * wave.dt))))
        if count <= wave.count:                          # whole periods only
            t = wave.dt * np.arange(count)
            probe = 2.0 / count * np.exp(-2j * np.pi * f0 * t)
    rows = []

    def add(name, where, samples, **more):
        rms = float(np.sqrt((samples ** 2).mean()))
        avg = float(samples.mean())
        row = dict(where, id=name, currentAvgA=avg, currentRmsA=rms, currentPeakA=float(np.abs(samples).max()), **more)
        phasor = complex((samples[:len(probe)] * probe).sum()) if probe is not None else None
        rows.append((row, phasor))

    def place(region, comps):
        """The largest contact of a device with these pieces of metal."""
        best = np.nonzero((im.c_region == region) & np.isin(im.c_comp, list(comps)))[0]
        if not len(best):
            return None
        if (im.c_kind[best] != 2).any():                 # metal meets metal; else cuts landing on the device
            best = best[im.c_kind[best] != 2]
        k = best[int(np.argmax(im.c_weight[best]))]
        box, rect = im.c_box[k], im.c_inner[k] if im.c_kind[k] == 2 else im.c_rect[k]
        return {'at': {'x': float(0.5 * (box[0] + box[2])), 'y': float(0.5 * (box[1] + box[3])),
                       'layer': drawn_layer(state.session, rect)}}
    for port in wave.ports:
        name = str(port.get('name'))
        if im.net_comps.get(str(port.get('net') or name)):
            add('pin ' + name, {'pin': {'name': name}, 'net': str(port.get('net') or name)}, wave.rows([port['index']])[0],
                role='pin', waveform={'index': int(port['index'])})
    for net, regions in im.on.items():
        comps = im.net_comps.get(net)
        for region, terms in regions.items():
            where = place(region, comps) if comps else None
            if where is None:
                continue
            reg = im.regions[region]
            flow = wave.rows([row for row, _ in terms]).sum(axis=0)          # from the net into the device
            name = '%s @ %s' % (im.inst[reg['members'][0]]['name'], net)
            if reg['wire']:
                name = '%s @ %s' % ('/'.join(im.tree.split(reg['paths'][0])) or reg['paths'][0], net)
                add(name, where, flow, role='through', instance=reg['paths'][0] if reg['paths'] else None)
            else:
                add(name, where, -flow, role='device')
    rows.sort(key=lambda r: ({'through': 0, 'pin': 1}.get(r[0]['role'], 2), -r[0]['currentRmsA']))
    rows = rows[:limit]
    # the strongest coil end has phase 0; what is numerically nothing at the fundamental gets no phase
    top = max([abs(p) for _, p in rows if p] or [0.0])
    ends = [p for row, p in rows if p and row['role'] == 'through' and abs(p) > 1e-6 * top]
    turn = max(ends or [p for _, p in rows if p], key=abs) if top > 0 else None
    out, seen = [], {}
    for row, phasor in rows:
        n = seen[row['id']] = seen.get(row['id'], 0) + 1
        if n > 1:
            row['id'] += ' (%d)' % n
        if phasor is not None and turn is not None and abs(phasor) > 1e-6 * top:
            phase = float(np.degrees(np.angle(phasor / turn)))
            sign = 1.0
            if abs(phase) > 90.0 + 1e-6:                 # opposite direction reads better than 180 degrees
                sign, phase = -1.0, phase - np.copysign(180.0, phase)
            row['currentA'], row['phaseDeg'] = sign * abs(phasor), round(phase, 3)
        out.append(row)
    source = wave.header.get('source') or {}
    bench = source.get('testbench') or {}
    label = '/'.join(str(bench[k]) for k in ('library', 'cell') if bench.get(k)) or str(source.get('netlist') or wave.name)
    doc = {'schema': 'vl3d.excitation.v2', 'source': 'simulation', 'label': label or 'simulation', 'terminals': out}
    if probe is not None:
        doc['frequencyHz'] = float(f0)
    return plain(doc)


__all__ = ['METRICS', 'connected', 'excitation', 'heatmap', 'hotspots', 'on_metal', 'overview', 'places', 'trace', 'verdict']
