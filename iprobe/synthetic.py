"""Synthetic test and demonstration data: waveforms for a given layout, and a small fictional oscillator.

``waveforms_for`` writes a valid ``vl3d.waveforms.v1`` record from plain descriptions of the current each
(instance, net) exchanges; ``demo_oscillator`` builds a layout, its technology and matching waveforms with
known answers. Nothing here comes from a process or a product.
"""
from __future__ import division

import numpy as np

from . import waveforms


def wave(count, periods=4.0, avg=0.0, amp=0.0, phase_deg=0.0, harmonics=()):
    """``avg + amp cos(wt + phase) + sum a_k cos(k w t + p_k)`` sampled over whole periods."""
    t = 2.0 * np.pi * periods * np.arange(count) / count
    out = avg + amp * np.cos(t + np.radians(phase_deg))
    for order, a, p in harmonics:
        out = out + a * np.cos(order * t + np.radians(p))
    return out


def waveforms_for(currents, ports=None, count=256, f0=5e9, periods=4, kinds=None):
    """``currents``: ``{(instance, terminal, net): samples or dict(avg, amp, phase_deg, harmonics)}``, positive
    from the net into the device. A port not given closes the balance of its net."""
    rows, sums = [], {}
    for (inst, term, net), spec in currents.items():
        w = wave(count, periods, **spec) if isinstance(spec, dict) else np.asarray(spec, dtype=float)
        rows.append((inst, term, net, w, {'kind': (kinds or {}).get(inst, 'other')}))
        sums[net] = sums.get(net, 0.0) + w
    plist = []
    for name in ports or []:
        name, net = name if isinstance(name, (tuple, list)) else (name, name)
        plist.append((name, net, np.asarray(sums.get(net, np.zeros(count)), dtype=float)))
    dt = periods / f0 / count
    return waveforms.build(rows, plist, dt=dt, window={'mode': 'periods', 'periods': periods, 'f0Hz': f0},
                           dut={'instance': 'I0', 'cell': 'DEMO', 'library': 'SYNTHETIC'})


# ---------------------------------------------------------------- a small layout with hierarchy
def _box(layer, x0, y0, x1, y1, path, net=''):
    return {'layer': layer, 'type': 'box', 'purpose': 'drawing', 'net': net, 'hierPath': path,
            'points': [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], 'bbox': {'min': [x0, y0], 'max': [x1, y1]}}


def _pin(name, layer, x0, y0, x1, y1, path, net=None):
    return {'name': name, 'net': net or name, 'layer': layer, 'hierPath': path,
            'points': [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]}


def _cuts(layer, x0, y0, nx, ny, size, pitch, path):
    return [_box(layer, x0 + i * pitch, y0 + j * pitch, x0 + i * pitch + size, y0 + j * pitch + size, path)
            for i in range(nx) for j in range(ny)]


DEMO_TECH = {
    'schema': 'rcprobe.tech.v1', 'name': 'fictional-3m',
    'layers': [
        {'name': 'M1', 'kind': 'metal', 'zBottomUm': 0.5, 'zTopUm': 0.8, 'conductivitySPerM': 5.8e7},
        {'name': 'V1', 'kind': 'via', 'lowerLayer': 'M1', 'upperLayer': 'M2', 'zBottomUm': 0.8, 'zTopUm': 1.2,
         'resistancePerCutOhm': 1.0, 'cutSizeUm': [0.2, 0.2]},
        {'name': 'M2', 'kind': 'metal', 'zBottomUm': 1.2, 'zTopUm': 1.6, 'conductivitySPerM': 5.8e7},
        {'name': 'V2', 'kind': 'via', 'lowerLayer': 'M2', 'upperLayer': 'M3', 'zBottomUm': 1.6, 'zTopUm': 2.4,
         'resistancePerCutOhm': 0.3, 'cutSizeUm': [0.5, 0.5]},
        {'name': 'M3', 'kind': 'metal', 'zBottomUm': 2.4, 'zTopUm': 4.4, 'conductivitySPerM': 5.8e7}],
    'dielectrics': [{'name': 'D', 'zBottomUm': 0.0, 'zTopUm': 20.0, 'epsilonR': 3.9}],
    'substrate': {'zTopUm': 0.0, 'epsilonR': 11.9}, 'defaultEpsilonR': 3.9}


def _device(path, x, y, pins, w=2.0, h=2.0):
    """A device as a black box: one M1 plate per terminal, ``pins`` = [(name, dx, dy)]."""
    shapes, plist = [], []
    for name, dx, dy in pins:
        shapes.append(_box('M1', x + dx, y + dy, x + dx + 0.6, y + dy + 0.6, path))
        plist.append(_pin(name, 'M1', x + dx, y + dy, x + dx + 0.6, y + dy + 0.6, path))
    return shapes, plist, {'hierPath': path, 'name': path.split('/')[-1],
                           'master': {'library': 'DEMO', 'cell': 'box', 'view': 'layout'},
                           'bbox': {'min': [x, y], 'max': [x + w, y + h]}}


def demo_oscillator(count=256, i_tank=4e-3, i_bias=1e-3):
    """A cross-coupled pair, a tank capacitor and a one-turn centre-tapped coil: ``(layout, tech, waveforms)``.

    Known answers: each coil half carries the tank current (rms ``i_tank / sqrt 2`` plus the dc bias), the
    supply wire carries ``2 i_bias`` dc, the ground wire the same."""
    top = 'DEMO'
    shapes, pins, insts = [], [], []
    scopes = {top: {'kind': 'module'}}

    def add(dev, kind):
        s, p, i = dev
        shapes.extend(s); pins.extend(p); insts.append(i)
        scopes[i['hierPath']] = {'kind': kind}
    insts.append({'hierPath': top + '/GM', 'name': 'GM', 'master': {'library': 'DEMO', 'cell': 'pair', 'view': 'layout'},
                  'bbox': {'min': [-8, 0], 'max': [8, 4]}})
    scopes[top + '/GM'] = {'kind': 'module'}
    add(_device(top + '/GM/MN1', -6.0, 0.0, [('D', 0.0, 1.4), ('G', 1.4, 1.4), ('S', 0.0, 0.0)]), 'mos')
    add(_device(top + '/GM/MN2', 4.0, 0.0, [('D', 1.4, 1.4), ('G', 0.0, 1.4), ('S', 1.4, 0.0)]), 'mos')
    add(_device(top + '/C0', -1.0, 16.0, [('PLUS', -3.0, 0.0), ('MINUS', 4.4, 0.0)]), 'capacitor')
    # drains: M1 landing, V1, M2 leg up to y = 20, V2 to the coil on M3
    for sgn, name in ((-1, 'OUTP'), (1, 'OUTN')):
        x0 = -6.0 if sgn < 0 else 5.4
        shapes += [_box('M1', x0 - 0.2, 1.4, x0 + 0.8, 2.4, top)]
        shapes += _cuts('V1', x0, 1.5, 2, 2, 0.2, 0.4, top)
        shapes += [_box('M2', x0 - 0.2, 1.4, x0 + 0.8, 24.0, top)]
        shapes += _cuts('V2', x0 - 0.1, 22.0, 1, 2, 0.5, 1.0, top)
        # capacitor contact at y = 16
        cx = -4.0 if sgn < 0 else 3.4
        a, b = sorted((x0 + 0.3, cx + 0.3))
        shapes += [_box('M2', a - (0.5 if sgn < 0 else 0.3), 16.0, b + (0.3 if sgn < 0 else 0.5), 16.6, top)]
        shapes += [_box('M1', cx, 16.0, cx + 0.6, 16.6, top)] + _cuts('V1', cx + 0.2, 16.2, 1, 1, 0.2, 0.4, top)
        pins.append(_pin(name, 'M2', x0 - 0.2, 23.4, x0 + 0.8, 24.0, top))
    # crossed gates: MN2.G to OUTP on M1 (y 4), MN1.G to OUTN on M2 (y 6) through V1
    shapes += [_box('M1', 4.0, 1.4, 4.6, 4.6, top), _box('M1', -6.2, 4.0, 4.6, 4.6, top), _box('M1', -6.2, 2.4, -5.6, 4.0, top)]
    shapes += [_box('M1', -4.6, 1.4, -4.0, 3.2, top)] + _cuts('V1', -4.4, 2.8, 1, 1, 0.2, 0.4, top)
    shapes += [_box('M2', -4.6, 2.6, -4.0, 6.6, top), _box('M2', -4.6, 6.0, 5.6, 6.6, top)]
    # sources: one 1 um ground wire on M1 with the pin in the middle
    shapes += [_box('M1', -6.0, -2.0, -5.4, 0.6, top), _box('M1', 5.4, -2.0, 6.0, 0.6, top), _box('M1', -6.0, -3.0, 6.0, -2.0, top),
               _box('M1', -0.5, -8.0, 0.5, -3.0, top)]
    pins.append(_pin('VSS', 'M1', -0.5, -8.0, 0.5, -7.0, top))
    # the coil: a square turn, 4 um wide, opening at the bottom, centre tap at the top
    coil = top + '/L0'
    insts.append({'hierPath': coil, 'name': 'L0', 'master': {'library': 'DEMO', 'cell': 'coil', 'view': 'layout'},
                  'bbox': {'min': [-30, 21], 'max': [30, 80]}})
    scopes[coil] = {'kind': 'inductor'}
    ring = [(-6.4, 21.0), (-1.0, 21.0), (-1.0, 25.0), (-26.0, 25.0), (-26.0, 71.0), (26.0, 71.0), (26.0, 25.0), (1.0, 25.0),
            (1.0, 21.0), (30.0, 21.0), (30.0, 75.0), (-30.0, 75.0), (-30.0, 21.0)]
    shapes.append({'layer': 'M3', 'type': 'polygon', 'purpose': 'drawing', 'net': '', 'hierPath': coil,
                   'points': [list(p) for p in ring]})
    shapes.append(_box('M3', -1.0, 74.0, 1.0, 90.0, top))
    pins.append(_pin('VDD', 'M3', -1.0, 88.0, 1.0, 90.0, top))
    layout = {'schemaVersion': 2, 'units': 'um', 'library': 'DEMO', 'cell': top, 'view': 'layout', 'layers': [],
              'shapes': shapes, 'pins': pins, 'labels': [], 'instances': insts, 'connections': [], 'deviceScopes': scopes}
    # the tank current circulates between the coil and the capacitor; the pair adds bias plus a small signal
    ac, sig = i_tank, 0.2 * i_tank
    cur = {
        ('XGM/XMN1', 'd', 'OUTP'): {'avg': i_bias, 'amp': sig, 'phase_deg': 180.0},
        ('XGM/XMN1', 'g', 'OUTN'): {'amp': 0.05 * ac, 'phase_deg': 0.0},
        ('XGM/XMN1', 's', 'VSS'): {'avg': -i_bias, 'amp': -sig, 'phase_deg': 180.0},
        ('XGM/XMN1', 'b', 'VSS'): {'amp': -0.05 * ac, 'phase_deg': 0.0},
        ('XGM/XMN2', 'd', 'OUTN'): {'avg': i_bias, 'amp': sig, 'phase_deg': 0.0},
        ('XGM/XMN2', 'g', 'OUTP'): {'amp': 0.05 * ac, 'phase_deg': 180.0},
        ('XGM/XMN2', 's', 'VSS'): {'avg': -i_bias, 'amp': -sig, 'phase_deg': 0.0},
        ('XGM/XMN2', 'b', 'VSS'): {'amp': -0.05 * ac, 'phase_deg': 180.0},
        ('XC0', 'plus', 'OUTP'): {'amp': ac}, ('XC0', 'minus', 'OUTN'): {'amp': -ac},
    }
    # each coil half closes the balance of its output; the centre tap takes the sum
    n = count
    total = dict((net, sum(wave(n, 4, **v) for (i, t, m), v in cur.items() if m == net)) for net in ('OUTP', 'OUTN'))
    full = dict((k, wave(n, 4, **v)) for k, v in cur.items())
    full[('XL0/LA', 'p', 'OUTP')] = -total['OUTP']
    full[('XL0/LA', 'n', 'VDD')] = total['OUTP']
    full[('XL0/LB', 'p', 'OUTN')] = -total['OUTN']
    full[('XL0/LB', 'n', 'VDD')] = total['OUTN']
    kinds = {'XGM/XMN1': 'mos', 'XGM/XMN2': 'mos', 'XC0': 'cap', 'XL0/LA': 'ind', 'XL0/LB': 'ind'}
    return layout, DEMO_TECH, waveforms_for(full, ports=['VDD', 'VSS'], count=n, kinds=kinds)
