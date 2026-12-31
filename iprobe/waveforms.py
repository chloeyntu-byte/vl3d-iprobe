"""Reader, checker and writer of ``vl3d.waveforms.v1`` (terminal current waveforms).

A waveform file is a directory (``waveforms.json`` / any single ``*.json`` header plus a raw
little-endian float32 matrix), the header file itself, or one ``.npz`` holding ``header`` (the JSON
text) and ``currents``. Sign convention: ``+`` = from the net into the device terminal; for ports
``+`` = from outside into the design.
"""
from __future__ import division

import hashlib
import json
import math
import os

import numpy as np

from probecore.errors import ProbeError

SCHEMA = 'vl3d.waveforms.v1'
HEADER_NAMES = ('waveforms.json', 'header.json', 'index.json')
MAX_BYTES = 2 * 1024 * 1024 * 1024
KINDS = ('mos', 'res', 'cap', 'ind', 'diode', 'bjt', 'subckt', 'port', 'other')


def _fail(message, **extra):
    raise ProbeError('IPR-E1001', message, **extra)


def _read_json(path):
    try:
        with open(path, 'rb') as handle:
            return json.loads(handle.read().decode('utf-8'))
    except (OSError, ValueError) as error:
        _fail('waveform header %s cannot be read: %s' % (os.path.basename(path), error))


def _header_path(folder):
    for name in HEADER_NAMES:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    found = []
    for name in sorted(os.listdir(folder)):
        if name.lower().endswith('.json'):
            path = os.path.join(folder, name)
            head = _read_json(path)
            if isinstance(head, dict) and head.get('schema') == SCHEMA:
                found.append(path)
    if len(found) != 1:
        _fail('%s holds %s %s header' % (os.path.basename(os.path.normpath(folder)) or 'the folder',
                                         'no' if not found else 'more than one', SCHEMA))
    return found[0]


def _finite(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


class Waveforms(object):
    """Terminal and port currents on one uniform time grid."""

    def __init__(self, header, data, name=''):
        self.header = header
        self.data = data                      # (rows, count), amperes
        self.name = name
        self.terminals = header['terminals']
        self.ports = header.get('ports') or []
        self.missing = header.get('missing') or []
        t = header['time']
        self.count = int(t['count'])
        self.t0 = float(t.get('t0S') or 0.0)
        dt = _finite(t.get('dtS'))
        if not dt:
            t1 = _finite(t.get('t1S'))
            dt = (t1 - self.t0) / (self.count - 1) if t1 is not None and self.count > 1 else 1.0
        self.dt = dt
        self.notes = []
        self._digest = None

    @property
    def digest(self):
        if self._digest is None:
            h = hashlib.sha256()
            h.update(json.dumps(self.header, sort_keys=True, default=str).encode('utf-8'))
            h.update(np.ascontiguousarray(self.data, dtype='<f4').tobytes())
            self._digest = h.hexdigest()
        return self._digest

    def rows(self, indices):
        return np.asarray(self.data[np.asarray(indices, dtype=np.int64)], dtype=float)

    def time_index(self, time_s):
        """Nearest sample; the window repeats for a periodic record, otherwise it is clamped."""
        k = (float(time_s) - self.t0) / self.dt
        if not math.isfinite(k):
            raise ProbeError('IPR-E4001', 'timeS must be a finite number')
        return int(min(max(round(k), 0), self.count - 1))

    def summary(self):
        window = self.header.get('window') or {}
        return {'schema': SCHEMA, 'name': self.name, 'digest': self.digest[:16], 'terminals': len(self.terminals),
                'ports': len(self.ports), 'missing': len(self.missing),
                'time': {'count': self.count, 't0S': self.t0, 't1S': self.t0 + self.dt * (self.count - 1),
                         'dtS': self.dt},
                'window': window, 'dut': self.header.get('dut') or {}, 'source': self.header.get('source') or {},
                'peaks': self.peaks(), 'notes': list(self.notes)}

    def peaks(self):
        """How far the samples stay below the peaks the simulator itself saw (``peakA`` of the header looks at its own time
        points): ``{'rows', 'missed'}``, the number of terminals more than 2 % below and the largest missing share, both among
        terminals with at least 5 % of the largest peak. Peaks of a wire are judged from the samples."""
        rows = [(int(r['index']), _finite(r.get('peakA'))) for r in self.terminals + self.ports]
        rows = [(k, p) for k, p in rows if p]
        if not rows:
            return {'rows': 0, 'missed': 0.0}
        said = np.array([p for _, p in rows])
        seen = np.abs(self.rows([k for k, _ in rows])).max(axis=1)
        missed = np.where(said >= 0.05 * said.max(), 1.0 - seen / said, 0.0)
        return {'rows': int((missed > 0.02).sum()), 'missed': round(float(max(missed.max(), 0.0)), 4)}

    def kirchhoff(self, top=20):
        """Per schematic net: rms of the sum of everything saved on it over the rms of the parts."""
        nets = {}
        for t in self.terminals:
            nets.setdefault(str(t.get('net')), []).append((int(t['index']), 1.0))
        for p in self.ports:
            nets.setdefault(str(p.get('net') or p.get('name')), []).append((int(p['index']), -1.0))
        # the simulator's global ground is not a net of the design: only model-internal returns end there
        outside = set(str(t.get('net')) for t in self.terminals if t.get('implicit')) - set(
            str(p.get('net') or p.get('name')) for p in self.ports)
        rows = []
        for net, members in nets.items():
            if net in outside:
                continue
            wave = self.rows([k for k, _ in members]) * np.array([s for _, s in members])[:, None]
            scale = 0.5 * float(np.sqrt((wave ** 2).mean(axis=1)).sum())
            resid = float(np.sqrt((wave.sum(axis=0) ** 2).mean()))
            rows.append({'net': net, 'terminals': len(members), 'rmsA': scale, 'residualRmsA': resid,
                         'residual': resid / scale if scale > 0 else 0.0})
        rows.sort(key=lambda r: -r['residualRmsA'])
        total = sum(r['rmsA'] for r in rows)
        bad = [r for r in rows if r['residual'] > 0.05]
        return {'nets': len(rows), 'netsOver5Percent': len(bad),
                'weightedResidual': sum(r['residualRmsA'] for r in rows) / total if total > 0 else 0.0,
                'worst': rows[:top]}


def _validate(header, data, name):
    if not isinstance(header, dict) or header.get('schema') != SCHEMA:
        _fail('not a %s file (schema %r)' % (SCHEMA, header.get('schema') if isinstance(header, dict) else None))
    if not isinstance(header.get('terminals'), list) or not isinstance(header.get('time'), dict):
        _fail('the header needs terminals[] and time{}')
    try:
        count = int(header['time']['count'])
    except (KeyError, TypeError, ValueError):
        _fail('time.count is missing')
    if data.ndim != 2 or data.shape[1] != count or count < 1:
        _fail('matrix shape %s does not match time.count %s' % (tuple(data.shape), count))
    if header['time'].get('uniform') is False:
        _fail('the time grid must be uniform (resample before writing)')
    seen = set()
    for group, need in (('terminals', ('instance', 'terminal', 'net')), ('ports', ('name',))):
        for k, row in enumerate(header.get(group) or []):
            if not isinstance(row, dict) or any(row.get(f) in (None, '') for f in need):
                _fail('%s[%d] needs %s' % (group, k, ', '.join(need)))
            try:
                index = int(row['index'])
            except (KeyError, TypeError, ValueError):
                _fail('%s[%d] has no matrix index' % (group, k))
            if not 0 <= index < data.shape[0]:
                _fail('%s[%d]: index %d is outside the matrix (%d rows)' % (group, k, index, data.shape[0]))
            if index in seen:
                _fail('matrix row %d is used twice' % index)
            seen.add(index)
    wave = Waveforms(header, data, name)
    bad = ~np.isfinite(data).all(axis=1)
    if bad.any():
        _fail('%d matrix rows hold NaN or infinite values' % int(bad.sum()))
    # the header's own statistics are a check of row order and unit
    off = 0
    for row in header['terminals'] + (header.get('ports') or []):
        want = _finite(row.get('rmsA'))
        if want is None:
            continue
        got = float(np.sqrt((np.asarray(data[int(row['index'])], dtype=float) ** 2).mean()))
        if abs(got - want) > 0.02 * max(abs(want), got) + 1e-12:
            off += 1
    if off:
        wave.notes.append('%d rows differ by more than 2 %% from the rms values in the header; the matrix is used'
                          % off)
    return wave


def load(source):
    """``source``: folder, header path, ``.npz`` path, or an inline header with ``matrix.values``."""
    if isinstance(source, Waveforms):
        return source
    if isinstance(source, dict):
        values = (source.get('matrix') or {}).get('values')
        if values is None:
            path = source.get('path')
            if path:
                return load(path)
            _fail('an inline waveform header needs matrix.values (rows of samples)')
        header = dict(source, matrix=dict((k, v) for k, v in source['matrix'].items() if k != 'values'))
        return _validate(header, np.asarray(values, dtype=np.float32).reshape(len(values), -1), 'inline')
    path = str(source)
    if not os.path.exists(path):
        _fail('waveform file not found: %s' % os.path.basename(path))
    if os.path.isdir(path):
        path = _header_path(path)
    if path.lower().endswith('.npz'):
        try:
            with np.load(path, allow_pickle=False) as box:
                header = json.loads(str(box['header'][()] if box['header'].shape == () else box['header'][0]))
                key = 'currents' if 'currents' in box.files else [f for f in box.files if f != 'header'][0]
                data = np.asarray(box[key], dtype=np.float32)
        except (KeyError, IndexError, ValueError, OSError) as error:
            _fail('%s is not a waveform archive: %s' % (os.path.basename(path), error))
        return _validate(header, data, os.path.basename(path))
    header = _read_json(path)
    matrix = header.get('matrix') if isinstance(header, dict) else None
    if isinstance(matrix, dict) and matrix.get('values') is not None:                    # all of it in one text file
        wave = load(header)
        wave.name = os.path.basename(os.path.dirname(os.path.abspath(path)))
        return wave
    if not isinstance(matrix, dict) or not matrix.get('file'):
        _fail('the header names no matrix file')
    name = str(matrix['file'])
    if os.path.basename(name) != name:
        _fail('matrix.file must be a plain file name next to the header')
    binary = os.path.join(os.path.dirname(os.path.abspath(path)), name)
    try:
        rows, count = [int(v) for v in matrix['shape']]
        size = os.path.getsize(binary)
    except (OSError, KeyError, TypeError, ValueError) as error:
        _fail('matrix file or shape: %s' % (type(error).__name__,))
    if size != rows * count * 4 or size > MAX_BYTES:
        _fail('matrix file has %d bytes, expected %d x %d float32' % (size, rows, count))
    if str(matrix.get('order') or 'row-major') != 'row-major' or str(matrix.get('unit') or 'A') != 'A':
        _fail('the matrix must be row-major and in amperes')
    data = np.fromfile(binary, dtype='<f4').reshape(rows, count)
    return _validate(header, data, os.path.basename(os.path.dirname(os.path.abspath(path))))


def build(terminals, ports=None, t0=0.0, dt=1e-12, dut=None, window=None, source=None, missing=None):
    """Waveforms object from ``[(instance, terminal, net, samples[, device])]`` and ``[(name, net, samples)]``."""
    head_t, head_p, rows = [], [], []

    def stats(w):
        return {'avgA': float(w.mean()), 'rmsA': float(np.sqrt((w ** 2).mean())), 'peakA': float(np.abs(w).max())}
    for item in terminals:
        inst, term, net, wave = item[:4]
        wave = np.asarray(wave, dtype=float)
        device = dict({'master': '', 'kind': 'other', 'multiplier': 1}, **(item[4] if len(item) > 4 else {}))
        head_t.append(dict({'index': len(rows), 'instance': inst, 'terminal': term, 'net': net, 'device': device},
                           **stats(wave)))
        rows.append(wave)
    for name, net, wave in ports or []:
        wave = np.asarray(wave, dtype=float)
        head_p.append(dict({'index': len(rows), 'name': name, 'net': net}, **stats(wave)))
        rows.append(wave)
    data = np.asarray(rows, dtype=np.float32)
    count = data.shape[1]
    header = {'schema': SCHEMA, 'source': source or {'simulator': 'synthetic', 'analysis': 'tran'},
              'dut': dut or {'instance': 'I0', 'cell': '', 'library': ''},
              'time': {'count': count, 't0S': t0, 't1S': t0 + dt * (count - 1), 'uniform': True, 'dtS': dt},
              'window': window or {'mode': 'full'}, 'terminals': head_t, 'ports': head_p,
              'missing': missing or [],
              'matrix': {'file': 'currents.f32', 'shape': [int(data.shape[0]), count], 'order': 'row-major',
                         'unit': 'A'}}
    return _validate(header, data, 'synthetic')


def save(wave, folder):
    """Write header + matrix; returns the header path."""
    if not os.path.isdir(folder):
        os.makedirs(folder)
    np.ascontiguousarray(wave.data, dtype='<f4').tofile(os.path.join(folder, 'currents.f32'))
    path = os.path.join(folder, HEADER_NAMES[0])
    header = dict(wave.header, matrix={'file': 'currents.f32', 'shape': [int(v) for v in wave.data.shape],
                                       'order': 'row-major', 'unit': 'A'})
    with open(path, 'w') as handle:
        json.dump(header, handle, indent=1)
    return path
