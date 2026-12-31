"""`vl3d.waveforms.v1`: build it from a transient result, write, read, and check it."""
from __future__ import print_function

import datetime
import json
import os

import numpy as np

from . import window as W
from .netlist import PRIMITIVE_TERMINALS, primitive_kind

SCHEMA = 'vl3d.waveforms.v1'
MATRIX = 'currents.f32'
HEADER = 'waveforms.json'
CHUNK = 256                                            # signals converted at a time


class WaveformError(Exception):
    pass


class _Row(object):
    __slots__ = ('source', 'sign', 'minus', 'entry', 'net', 'is_port')

    def __init__(self, source, sign, entry, net, is_port=False, minus=()):
        self.source, self.sign, self.entry, self.net, self.is_port = source, sign, entry, net, is_port
        self.minus = minus                             # derived rows: minus the sum of these signals


def _wrapped(nodes):
    """What is inside each process subcircuit: {instance: [(kind, [flat nodes])]}."""
    out = {}
    for name, (primitive, connections) in nodes.items():
        item = (primitive_kind(primitive), [c[1] for c in connections])
        while '.' in name:
            name = name.rsplit('.', 1)[0]
            out.setdefault(name, []).append(item)
    return out


def _usual_order(names):
    """Terminal names of a model instance in netlist order, when the simulator's node list is not at hand."""
    for order in ('dgsb', 'cbes', 'dgs', 'cbe', 'ac'):
        if set(order) == set(names):
            return list(order)
    return []


def _device_kind(inside, names, flat):
    """Kind of a process subcircuit, from what is inside and how it joins the first two terminals."""
    kinds = set(k for k, _ in inside)
    low = [n.lower() for n in names]
    if 'mos' in kinds:                                 # a MOS varactor has two or three terminals
        named = any(n.startswith('d') for n in low) and any(n.startswith('g') for n in low)
        return 'mos' if len(names) > 3 or named else 'cap'
    if 'bjt' in kinds:
        return 'bjt'
    if len(flat) >= 2 and flat[0] != flat[1]:          # a DC path makes it a resistor or an inductor
        for through in (('res', 'ind'), ('res', 'ind', 'other')):
            reached, used, grown = {flat[0]}, set(), True
            while grown:
                grown = False
                for kind, ends in inside:
                    if kind in through and len(ends) >= 2 and (ends[0] in reached) != (ends[1] in reached):
                        reached.update(ends[:2])
                        used.add(kind)
                        grown = True
            if flat[1] in reached:                     # behavioural elements do not tell what they are
                return 'subckt' if 'other' in through else 'ind' if 'ind' in used else 'res'
    for kind in ('cap', 'diode', 'res', 'ind'):
        if kind in kinds:
            return kind
    return 'subckt'


def _collect(dut, tran, subckts, nodes):
    """Rows for every device terminal and DUT pin, plus the list of what is missing."""
    column = {}
    for i, name in enumerate(tran.names):
        column.setdefault(name, i)
    prefix = dut.prefix + '.' if dut.prefix else ''
    wrapped = _wrapped(nodes)
    rows, missing, mismatched = [], [], []
    short = []
    given = {}                                         # terminal names in the result, by instance
    for name in tran.names:
        if ':' in name:
            instance, terminal = name.rsplit(':', 1)
            given.setdefault(instance, set()).add(terminal)
    for device in dut.devices:
        flat = prefix + device.path.replace('/', '.')
        primitive, connections = nodes.get(flat, (None, []))
        n = len(device.nets)
        implicit, inner = [], []
        if device.master in subckts:                   # an inline subcircuit shares its name with a primitive inside
            if primitive is not None:
                inner = [(primitive_kind(primitive), [c[1] for c in connections])]
                primitive, connections = None, []
            formal = subckts[device.master]
            implicit, formal = formal[n:], formal[:n]
        elif connections:
            formal = [c[0] for c in connections]
        else:
            formal = PRIMITIVE_TERMINALS.get(device.master) or _usual_order(given.get(flat, ()))
        names = [formal[i] if i < len(formal) else str(i + 1) for i in range(n)]
        if connections and [c[1] for c in connections][:n] != list(device.flat):
            mismatched.append(device.path)
        found = []
        for i, name in enumerate(names):
            hit = column.get('%s:%d' % (flat, i + 1))
            found.append(column.get('%s:%s' % (flat, name)) if hit is None else hit)
        lost = [i for i, f in enumerate(found) if f is None]
        if len(lost) == n:
            reason = 'the simulator returned no terminal current'
            if nodes and primitive is None and flat not in wrapped:
                reason = 'not in the elaborated circuit (switched off by a condition, or m = 0)'
            missing.append({'instance': device.path, 'reason': reason})
            continue
        if primitive is not None:
            kind = primitive_kind(primitive)
        elif device.master in subckts or flat in wrapped:
            kind = _device_kind(inner + wrapped.get(flat, []), names, device.flat)
        else:
            kind = primitive_kind(device.master)
        info = {'master': device.master, 'kind': kind}
        if device.multiplier is not None:
            m = device.multiplier
            info['multiplier'] = int(m) if m == int(m) else m
        for i, name in enumerate(names):
            entry = {'instance': device.path, 'terminal': name, 'net': device.nets[i], 'device': info}
            if found[i] is not None:
                rows.append(_Row(found[i], 1.0, entry, device.nets[i]))
            elif len(lost) == 1 and not implicit:      # the terminals of a device sum to zero
                rows.append(_Row(None, 1.0, entry, device.nets[i], minus=[f for f in found if f is not None]))
            else:
                missing.append({'instance': device.path, 'terminal': name,
                                'reason': 'the simulator returned no current for this terminal'})
        if implicit and not lost:                      # current that leaves the model through a global net
            if len(implicit) == 1:
                entry = {'instance': device.path, 'terminal': '%s (implicit)' % implicit[0], 'net': implicit[0],
                         'device': info, 'implicit': True}
                rows.append(_Row(None, 1.0, entry, implicit[0], minus=list(found)))
        if primitive == 'iprobe' or device.master == 'iprobe':
            short.append((device.nets[0], device.nets[1]))
    ports = []
    formal = subckts.get(dut.cell, dut.ports)
    for i, pin in enumerate(dut.ports):
        hit = column.get('%s:%d' % (dut.prefix, i + 1))
        if hit is None and i < len(formal):
            hit = column.get('%s:%s' % (dut.prefix, formal[i]))
        if hit is None:
            missing.append({'instance': '', 'terminal': pin, 'reason': 'the simulator returned no pin current'})
        else:
            ports.append(_Row(hit, 1.0, {'name': pin, 'net': dut.nets[i]}, dut.nets[i], True))
    return rows + ports, missing, mismatched, short


def _groups(pairs):
    """Nets joined by ideal ammeters: they are one conductor in the layout."""
    parent = {}

    def root(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        parent[root(a)] = root(b)
    out = {}
    for x in parent:
        out.setdefault(root(x), []).append(x)
    return sorted(sorted(g) for g in out.values() if len(g) > 1)


def _references(dut, tran, limit=12):
    """Signals that decide on periodicity: moving pin voltages first, else the largest AC currents."""
    voltages = [i for i, n in enumerate(tran.names) if ':' not in n]
    data = np.array(tran.values[:, voltages], dtype=float).T if voltages else np.zeros((0, len(tran.time)))
    ptp = np.ptp(data, axis=1) if len(data) else np.zeros(0)
    keep = [k for k in np.argsort(-ptp) if ptp[k] > 1e-3 and ptp[k] > 0.05 * ptp.max()][:limit]
    if keep:
        return data[keep], [tran.names[voltages[k]] for k in keep]
    step = max(1, len(tran.time) // 2000)
    currents = [i for i, n in enumerate(tran.names) if ':' in n]
    ac = np.zeros(len(currents))
    for a in range(0, len(currents), CHUNK):
        ac[a:a + CHUNK] = np.asarray(tran.values[::step, currents[a:a + CHUNK]]).std(axis=0)
    best = [currents[k] for k in np.argsort(-ac)[:limit] if ac[k] > 1e-9 and ac[k] > 0.05 * ac.max()]
    return np.array(tran.values[:, best], dtype=float).T, [tran.names[i] for i in best]


def _digits(value):
    return float('%.6g' % value)


def build(dut, tran, subckts=None, nodes=None, mode='auto', periods=10, max_points=4000, per_period=128,
          span=None, source=None, library=None, notes=()):
    """(header, matrix) from a transient result. The matrix is float32, rows x time points."""
    keep = W.strictly_increasing(tran.time)
    if keep.sum() < 4:
        raise WaveformError('the transient has fewer than four time points in the saved part')
    if not keep.all():
        tran.values, tran.time = np.asarray(tran.values)[keep], tran.time[keep]
    rows, missing, mismatched, shorts = _collect(dut, tran, subckts or {}, nodes or {})
    if not any(not r.is_port for r in rows):
        raise WaveformError('none of the %d devices below %s has a current in the result; was it saved from this '
                            'netlist?' % (len(dut.devices), dut.instance or 'the top level'))
    refs, names = _references(dut, tran)
    win = W.choose(tran.time, refs, names, mode, periods, max_points, per_period, span)
    target = win.times
    sampler = W.Resampler(tran.time, target)

    # statistics: from the resampled points of whole periods, else by integration over the solver's points
    lo, hi = sampler.lo, sampler.hi
    begin, end = target[0], target[-1] + (win.dt if win.period else 0.0)
    inside = np.nonzero((tran.time >= begin) & (tran.time <= end))[0]
    raw = slice(inside[0], inside[-1] + 1) if len(inside) > 2 else None
    integrate = win.period is None and raw is not None
    if raw is not None:
        t = tran.time[raw]
        width = np.diff(t)

    matrix = np.zeros((len(rows), win.count), dtype=np.float32)
    nets, order = {}, []
    for r in rows:
        if r.net not in nets:
            nets[r.net] = len(order)
            order.append(r.net)
    total = np.zeros((len(order), win.count))
    absolute = np.zeros((len(order), win.count))
    for a in range(0, len(rows), CHUNK):
        part = rows[a:a + CHUNK]
        wanted = sorted(set([r.source for r in part if r.source is not None] + [m for r in part for m in r.minus]))
        place = dict((c, k) for k, c in enumerate(wanted))
        first, last = min(lo, raw.start if raw else lo), max(hi, raw.stop if raw else hi)
        block = np.array(tran.values[first:last][:, wanted], dtype=float)
        if not np.all(np.isfinite(block)):
            raise WaveformError('the result holds values that are not finite')
        mix = np.zeros((len(wanted), len(part)))
        for k, r in enumerate(part):
            if r.source is not None:
                mix[place[r.source], k] = r.sign
            for m in r.minus:
                mix[place[m], k] -= 1.0
        block = block.dot(mix)
        fine = sampler(block[lo - first:hi - first]).T
        matrix[a:a + len(part)] = fine
        mean, rms = fine.mean(axis=1), np.sqrt((fine ** 2).mean(axis=1))
        peak = np.abs(fine).max(axis=1)
        if raw is not None:
            solver = block[raw.start - first:raw.stop - first]
            peak = np.maximum(peak, np.abs(solver).max(axis=0))
            if integrate:
                y0, y1 = solver[:-1], solver[1:]
                mean = (0.5 * (y0 + y1) * width[:, None]).sum(axis=0) / width.sum()
                rms = np.sqrt(((y0 * y0 + y0 * y1 + y1 * y1) / 3 * width[:, None]).sum(axis=0) / width.sum())
        for k, r in enumerate(part):
            r.entry.update(avgA=_digits(mean[k]), rmsA=_digits(rms[k]), peakA=_digits(peak[k]))
            sign = -1.0 if r.is_port else 1.0
            total[nets[r.net]] += sign * fine[k]
            absolute[nets[r.net]] += np.abs(fine[k])

    header = {
        'schema': SCHEMA, 'source': dict(source or {}),
        'dut': {'instance': dut.instance, 'cell': dut.cell, 'library': library or ''},
        'time': {'count': win.count, 't0S': float(target[0]), 't1S': float(target[-1]), 'uniform': True,
                 'dtS': win.dt},
        'window': {'mode': win.mode, 'periods': win.periods, 'f0Hz': 1.0 / win.period if win.period else None,
                   'note': win.note},
        'terminals': [], 'ports': [],
        'matrix': {'file': MATRIX, 'shape': [len(rows), win.count], 'order': 'row-major', 'unit': 'A'},
        'missing': missing,
    }
    if win.steady:
        header['window']['steady'] = win.steady
    header['source'].setdefault('generatedAt', datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'))
    for i, r in enumerate(rows):
        entry = {'index': i}
        entry.update(r.entry)
        header['ports' if r.is_port else 'terminals'].append(entry)
    header['kirchhoff'] = _kirchhoff(dut, order, total, absolute, rows, missing, subckts or {})
    if dut.cell:
        header['netGroups'] = _groups(shorts)
        tied = sorted(pins for pins in dut.tied.values() if len(pins) > 1)
        if tied:
            header['dut']['tiedPins'] = tied           # joined in the testbench, not inside the DUT
    else:
        header['netGroups'] = _groups(shorts)
    remarks = list(notes)
    if mismatched:
        remarks.append('%d devices are connected differently in the simulated circuit than in the netlist as read: %s'
                       % (len(mismatched), ', '.join(mismatched[:8])))
    if remarks:
        header['notes'] = remarks
    return header, matrix


def _kirchhoff(dut, order, total, absolute, rows, missing, subckts):
    """Residual per net: RMS of the sum of all saved currents over the RMS of the current through the net."""
    residual = np.sqrt((total ** 2).mean(axis=1))
    through = np.sqrt(((0.5 * absolute) ** 2).mean(axis=1))
    counts = {}
    for r in rows:
        counts[r.net] = counts.get(r.net, 0) + 1
    ports = set(dut.nets)
    broken = set(m['instance'] for m in missing)
    incomplete = set()
    for device in dut.devices:
        if device.path in broken:
            incomplete.update(device.nets)
    floor = 1e-9 * max(1e-3, float(through.max()) if len(through) else 0.0) + 1e-12
    checked, skipped = [], []
    for i, net in enumerate(order):
        if net not in ports and (net == '0' or net.endswith('!')):
            skipped.append({'net': net, 'reason': 'global net: current can leave the DUT without a pin'})
        elif net in incomplete:
            skipped.append({'net': net, 'reason': 'a device on this net has no saved current'})
        elif through[i] <= floor:
            skipped.append({'net': net, 'reason': 'no significant current'})
        elif counts[net] < 2:
            skipped.append({'net': net, 'reason': 'only one terminal on the net'})
        else:
            checked.append((residual[i] / through[i], net, residual[i], through[i]))
    checked.sort(reverse=True)
    ratios = np.array([c[0] for c in checked]) if checked else np.zeros(1)
    return {
        'nets': len(order), 'checked': len(checked),
        'medianResidual': float('%.3g' % np.median(ratios)), 'p95Residual': float('%.3g' % np.percentile(ratios, 95)),
        'maxResidual': float('%.3g' % ratios.max()), 'limit': 0.02,
        'violations': [{'net': n, 'residual': float('%.3g' % r), 'residualRmsA': _digits(a), 'netRmsA': _digits(b)}
                       for r, n, a, b in checked if r > 0.02],
        'worst': [{'net': n, 'residual': float('%.3g' % r), 'residualRmsA': _digits(a), 'netRmsA': _digits(b)}
                  for r, n, a, b in checked[:10]],
        'skipped': skipped,
    }


def write(folder, header, matrix):
    """Write the directory form (header JSON + float32 matrix, little-endian). Returns the size in bytes."""
    if not os.path.isdir(folder):
        os.makedirs(folder)
    data = np.ascontiguousarray(matrix, dtype='<f4')
    path = os.path.join(folder, MATRIX)
    with open(path + '.part', 'wb') as fh:
        fh.write(data.tobytes())
    head = os.path.join(folder, HEADER)
    with open(head + '.part', 'w') as fh:
        json.dump(header, fh, indent=1, allow_nan=False)
        fh.write('\n')
    os.rename(path + '.part', path)
    os.rename(head + '.part', head)
    return os.path.getsize(path) + os.path.getsize(head)


def write_npz(path, header, matrix):
    """The single-file form: arrays `header` (JSON text) and `currents`."""
    np.savez_compressed(path, header=np.array(json.dumps(header, allow_nan=False)),
                        currents=np.asarray(matrix, dtype=np.float32))
    return os.path.getsize(path)


def read(path):
    """(header, matrix) from the directory, its header file, or an .npz file."""
    if path.endswith('.npz'):
        with np.load(path) as z:
            return json.loads(str(z['header'])), z['currents']
    if os.path.isdir(path):
        path = os.path.join(path, HEADER)
    try:
        with open(path) as fh:
            header = json.load(fh)
    except (OSError, IOError, ValueError) as error:
        raise WaveformError('cannot read %s: %s' % (path, error))
    name = os.path.basename(header.get('matrix', {}).get('file', MATRIX))
    shape = tuple(header.get('matrix', {}).get('shape', ()))
    data = np.fromfile(os.path.join(os.path.dirname(path), name), dtype='<f4')
    if len(shape) != 2 or data.size != shape[0] * shape[1]:
        raise WaveformError('%s holds %d numbers, the header says %s' % (name, data.size, list(shape)))
    return header, data.reshape(shape)


def validate(header, matrix):
    """Problems of a waveform file as a list of sentences; empty when it is in order."""
    bad = []
    if header.get('schema') != SCHEMA:
        return ['schema is %r, not %s' % (header.get('schema'), SCHEMA)]
    entries = header.get('terminals', []) + header.get('ports', [])
    if [e.get('index') for e in entries] != list(range(matrix.shape[0])):
        bad.append('terminal and port indices do not cover the %d matrix rows in order' % matrix.shape[0])
    if header['time']['count'] != matrix.shape[1]:
        bad.append('time.count is not the number of matrix columns')
    if not np.all(np.isfinite(matrix)):
        bad.append('the matrix holds values that are not finite')
        return bad
    seen = set()
    for e in header.get('terminals', []):
        key = (e['instance'], e['terminal'])
        if key in seen:
            bad.append('%s:%s is listed twice' % key)
        seen.add(key)
    rms = np.sqrt((matrix.astype(float) ** 2).mean(axis=1))
    scale = rms.max() if len(rms) else 0.0
    if header['window'].get('f0Hz'):
        for e, value in zip(entries, rms):
            if abs(e['rmsA'] - value) > 1e-3 * max(value, 1e-6 * scale):
                bad.append('rmsA of row %d does not match its samples' % e['index'])
                break
    if json.dumps(header).find('"/') >= 0:
        bad.append('the header holds an absolute path')
    return bad
