"""Iprobe: closed-form current distributions, mapping rules, limits, the pack's routes."""
from __future__ import division

import copy
import io
import json
import math
import os
import shutil
import tempfile
import threading

import numpy as np

from iprobe import names, reliability, synthetic, waveforms, xref
from iprobe.currents import NetMesh, modes_of
from probecore.errors import ProbeError
from probecore.session import Session
from tests.synth import box, layout, pin, poly, tech

T1, T2 = 0.2, 0.4            # thickness of M1 / M2 in tests.synth.tech


def dev(shapes, insts, path, plates, kind='mos', scopes=None):
    """A black-box device: plates = [(layer, x0, y0, x1, y1)]."""
    for p in plates:
        shapes.append(box(*p, path=path))
    b = np.array([p[1:] for p in plates])
    insts.append({'hierPath': path, 'name': path.split('/')[-1], 'master': {'cell': 'd'},
                  'bbox': {'min': b[:, :2].min(0).tolist(), 'max': b[:, 2:].max(0).tolist()}})
    if scopes is not None:
        scopes[path] = {'kind': kind}


def probe(shapes, insts, currents, pins=None, ports=None, scopes=None, tech_doc=None, **kw):
    lay = layout(shapes, pins)
    lay['instances'] = insts
    if scopes:
        lay['deviceScopes'] = scopes
    s = Session(lay, tech=tech_doc or tech())
    st = reliability.state_of(s)
    loaded = st.load(synthetic.waveforms_for(currents, ports=ports), **kw)
    return st, loaded


def two_devices(shapes, ends, cur):
    """Two devices A and B on the given plates, ``cur`` flows from the net into B and out of A."""
    insts = []
    dev(shapes, insts, 'TOP/A', [ends[0]])
    dev(shapes, insts, 'TOP/B', [ends[1]])
    neg = dict((k, (v if k in ('phase_deg',) else -v)) for k, v in cur.items())
    return probe(shapes, insts, {('A', 'p', 'n'): neg, ('B', 'p', 'n'): cur})


def runs_of(res, layer=None, kind='wire'):
    return [r for r in res['runs'] if (layer is None or r['layer'] == layer) and (kind is None or r['kind'] == kind)]


def near(a, b, tol=1e-3):
    assert abs(a - b) <= tol * max(abs(a), abs(b), 1e-30), (a, b)


# ------------------------------------------------------------------ analytic
def test_single_wire_density_and_direction():
    st, _ = two_devices([box('M1', 0, 0, 50, 2)], [('M1', 0, 0, 1, 2), ('M1', 49, 0, 50, 2)], {'avg': 3e-3})
    unit = st.units()[0][1]
    res = st.net(unit, metric='avg')
    top = res['runs'][0]
    near(top['avgA'], 3e-3)
    near(top['widthUm'], 2.0)
    near(top['jMaPerUm2']['avg'], 3.0 / (2.0 * T1))
    assert res['arrows'] and all(a['dir'][0] > 0.99 for a in res['arrows'])       # from A to B
    assert res['arrowMeaning'] == 'dc'


def test_sine_statistics_and_time_scrub():
    st, _ = two_devices([box('M1', 0, 0, 50, 2)], [('M1', 0, 0, 1, 2), ('M1', 49, 0, 50, 2)],
                        {'avg': 1e-3, 'amp': 4e-3, 'phase_deg': 30.0})
    unit = st.units()[0][1]
    top = st.net(unit, metric='rms')['runs'][0]
    near(top['avgA'], 1e-3, 5e-3)
    near(top['rmsA'], np.sqrt(1.0 + 8.0) * 1e-3, 5e-3)
    near(top['peakA'], 5e-3, 1e-2)
    wave = st.wave
    for k in (0, 17, 100):
        now = st.net(unit, time_s=wave.t0 + k * wave.dt)
        near(max(r['currentA'] for r in now['runs']), abs(float(wave.data[1, k])), 5e-3)
    light = st.net(unit, time_s=wave.t0, values_only=True)
    assert 'runs' not in light and len(light['maps']['shapeIndices']) == len(light['maps']['densityMaPerUm2'])


def test_t_junction():
    shapes = [box('M1', 0, 0, 40, 1), box('M1', 19.5, 1, 20.5, 20)]
    insts = []
    dev(shapes, insts, 'TOP/A', [('M1', 0, 0, 1, 1)])
    dev(shapes, insts, 'TOP/B', [('M1', 39, 0, 40, 1)])
    dev(shapes, insts, 'TOP/C', [('M1', 19.5, 19, 20.5, 20)])
    st, _ = probe(shapes, insts, {('A', 'p', 'n'): {'avg': -3e-3}, ('B', 'p', 'n'): {'avg': 1e-3}, ('C', 'p', 'n'): {'avg': 2e-3}})
    res = st.net(st.units()[0][1], metric='avg')
    got = {}
    for r in runs_of(res):
        mid = (0.5 * (r['from'][0] + r['to'][0]), 0.5 * (r['from'][1] + r['to'][1]))
        got['left' if mid[0] < 19 else 'right' if mid[0] > 21 else 'up'] = abs(r['avgA'])
        near(r['widthUm'], 1.0)
    near(got['left'], 3e-3)
    near(got['right'], 1e-3)
    near(got['up'], 2e-3)


def test_parallel_branches_share_by_conductance():
    # two arms of 1 um and 3 um between the same end bars
    shapes = [box('M1', 0, 0, 4, 40), box('M1', 100, 0, 104, 40), box('M1', 4, 2, 100, 3), box('M1', 4, 30, 100, 33)]
    st, _ = two_devices(shapes, [('M1', 0, 16, 4, 17), ('M1', 100, 16, 104, 17)], {'avg': 4e-3})
    res = st.net(st.units()[0][1], metric='avg')
    arms = dict((round(r['widthUm'], 2), abs(r['avgA'])) for r in runs_of(res) if r['lengthUm'] > 80)
    near(arms[1.0] + arms[3.0], 4e-3, 1e-3)
    ends = 2 * 13.5 / 4.0                                # squares in the two end bars, the same for both arms
    near(arms[3.0] / arms[1.0], (96.0 + ends) / (32.0 + ends), 0.03)


def test_width_of_slanted_strip():
    w, d = 2.0, 30.0
    s = w / np.sqrt(2.0)
    shapes = [poly('M1', [[0, 0], [2 * s, 0], [d + 2 * s, d], [d, d]])]        # 45 degrees, w wide
    st, _ = two_devices(shapes, [('M1', 0, 0, 2 * s, 0.2), ('M1', d, d - 0.2, d + 2 * s, d)], {'avg': 2e-3})
    res = st.net(st.units()[0][1], metric='avg')
    top = max(runs_of(res), key=lambda r: r['lengthUm'])
    near(top['widthUm'], w, 0.03)
    near(top['jMaPerUm2']['avg'], 2.0 / (w * T1), 0.03)
    assert top['lengthUm'] > 0.85 * d * np.sqrt(2.0)


def test_wire_split_into_stacked_slabs_has_one_width():
    # the wide pad makes the union cut the wire into two slabs of different extent
    shapes = [box('M1', 0, 0, 40, 2), box('M1', 38, 1, 48, 20)]
    st, _ = two_devices(shapes, [('M1', 0, 0, 1, 2), ('M1', 38, 19, 48, 20)], {'avg': 2e-3})
    res = st.net(st.units()[0][1], metric='avg')
    r = [r for r in runs_of(res) if abs(r['widthUm'] - 2.0) < 1e-6][0]
    near(r['avgA'], 2e-3, 0.01)


def carried(st):
    """Per net: no cut through the metal carries more than its sources deliver, at any instant and in rms."""
    st.table(wait=True)
    for unit, name, _, _ in st.units():
        sol = st.solution(unit)
        most = 0.5 * np.abs(sol.currents).sum(axis=0)
        through = np.abs(sol.sections.dot(sol.shapes))
        assert (through <= most[None, :] + 1e-6 * most.max()).all(), name
        for r in st.net(name, metric='rms')['runs']:
            assert r['rmsA'] <= 0.5 * sol.source_rms.sum() * (1 + 1e-6)
            near(r['jMaPerUm2']['rms'], 1e3 * r['rmsA'] / (r['widthUm'] * r['thicknessUm']), 1e-4)


def test_cuts_landing_midway_do_not_add_current():
    """A narrow wire widens (stacked slabs with mesh lines at different places) and hands its current to M2 through
    cuts that land halfway along the wide part, on one of the slabs."""
    for y in (0.15, 0.95, 0.5):
        shapes = [box('M1', 0, 0, 40, 0.8), box('M1', 10, 0, 40, 1.4), box('M2', 24, 0, 60, 1.4)]
        shapes += [box('V1', 25 + 0.4 * i, y, 25.2 + 0.4 * i, y + 0.2) for i in range(9)]
        st, _ = two_devices(shapes, [('M1', 0, 0, 0.5, 0.8), ('M2', 59, 0, 60, 1.4)], {'avg': 1e-3, 'amp': 2e-3})
        carried(st)
        res = st.net(st.units()[0][1], metric='rms')
        want = np.sqrt(1.0 + 2.0) * 1e-3
        for layer, width in (('M1', 0.8), ('M1', 1.4), ('M2', 1.4)):
            near(max(r['rmsA'] for r in runs_of(res, layer, None) if abs(r['widthUm'] - width) < 1e-6), want, 0.005)


def test_pad_fed_by_a_narrower_wire():
    """A square pad: crossed in either direction it carries the current of the wire, not that current scaled
    from the wire's width to the pad's."""
    shapes = [box('M1', 0, 0.0, 20, 0.12), box('M1', 20, 0.0, 20.3, 0.3), box('M2', 20, 0, 20.3, 20)]
    shapes += [box('V1', 20.05, 0.1, 20.15, 0.2), box('V1', 20.2, 0.1, 20.28, 0.2)]
    st, _ = two_devices(shapes, [('M1', 0, 0, 0.2, 0.12), ('M2', 20, 19.8, 20.3, 20)], {'amp': 1e-3})
    carried(st)
    res = st.net(st.units()[0][1], metric='rms')
    assert max(r['rmsA'] for r in res['runs']) <= 1e-3 / np.sqrt(2.0) * 1.001


def test_plate_is_judged_in_both_directions():
    for ends, width in (((('M1', 0, 0, 0.2, 8), ('M1', 9.8, 0, 10, 8)), 8.0), ((('M1', 0, 0, 10, 0.2), ('M1', 0, 7.8, 10, 8)), 10.0)):
        st, _ = two_devices([box('M1', 0, 0, 10, 8)], ends, {'avg': 1e-3})
        carried(st)
        res = st.net(st.units()[0][1], metric='avg')
        assert res['runCount'] == 1 and res['runs'][0]['kind'] == 'plate'
        near(res['runs'][0]['widthUm'], width)
        near(abs(res['runs'][0]['avgA']), 1e-3)
        near(res['maps']['densityMaPerUm2'][0], 1.0 / (width * T1))


def test_demonstration_circuit_conserves_current():
    lay, tec, wave = synthetic.demo_oscillator()
    st = reliability.state_of(Session(lay, tech=tec))
    st.load(wave)
    carried(st)


def test_via_array_current_per_cut():
    shapes = [box('M1', 0, 0, 20, 2), box('M2', 18, 0, 40, 2)]
    shapes += [box('V1', 18.4 + 0.8 * i, 0.4 + 0.8 * j, 18.6 + 0.8 * i, 0.6 + 0.8 * j) for i in range(2) for j in range(2)]
    st, _ = two_devices(shapes, [('M1', 0, 0, 1, 2), ('M2', 39, 0, 40, 2)], {'avg': 4e-3})
    res = st.net(st.units()[0][1], metric='avg')
    assert sum(v['cuts'] for v in res['vias']) == 4
    near(sum(v['currentA'] for v in res['vias']), 4e-3)
    assert all(v['dz'] == 1 for v in res['vias'])                               # M1 up to M2
    if len(res['vias']) == 1:
        near(res['vias'][0]['perCutMa'], 1.0)


def test_strap_is_stitched_along_its_length():
    """A long M1 / M2 strap: the layers share the current by conductance instead of being shorted at one node."""
    shapes = [box('M1', 0, 0, 100, 1), box('M2', 0, 0, 100, 1)]
    shapes += [box('V1', x, 0.4, x + 0.2, 0.6) for x in np.arange(0.4, 100, 0.6)]
    st, _ = two_devices(shapes, [('M1', 0, 0, 0.3, 1), ('M1', 99.7, 0, 100, 1)], {'avg': 3e-3})
    res = st.net(st.units()[0][1], metric='avg')
    mesh = list(st.solutions.values())[0].mesh
    assert len(mesh.net.groups) > 20
    sol = list(st.solutions.values())[0]
    mid = {}
    runs = mesh.runs
    a, _, _ = sol.stats(sol.sections)
    for s in range(len(a)):
        x = runs.sec_xy[s, 0]
        if 40 < x < 60:
            mid.setdefault(mesh.ix.layers[runs.layer[runs.sec_run[s]]].name, []).append(abs(a[s]))
    near(np.mean(mid['M1']) + np.mean(mid['M2']), 3e-3, 0.02)
    near(np.mean(mid['M2']) / np.mean(mid['M1']), T2 / T1, 0.1)
    assert res['mesh']['viaGroups'] == len(mesh.net.groups)


def test_superposition_and_reference_independence():
    shapes = [box('M1', 0, 0, 40, 1), box('M1', 19, 1, 21, 20), box('M1', 0, 20, 40, 21), box('M1', 0, 1, 1, 20)]
    insts = []
    for name, x, y in (('A', 0, 0), ('B', 39, 0), ('C', 39, 20)):
        dev(shapes, insts, 'TOP/' + name, [('M1', x, y, x + 1, y + 1)])
    sets = [{'A': -1.0, 'B': 0.25, 'C': 0.75}, {'A': 0.5, 'B': -2.0, 'C': 1.5}]
    out = []
    for mix in (sets[0], sets[1], dict((k, sets[0][k] + 2 * sets[1][k]) for k in 'ABC')):
        st, _ = probe(copy.deepcopy(shapes), insts, dict(((k, 'p', 'n'), {'avg': 1e-3 * v}) for k, v in mix.items()))
        st.record(st.units()[0][0])
        sol = list(st.solutions.values())[0]
        out.append(sol.stats(sol.sections)[0])
    assert np.allclose(out[0] + 2 * out[1], out[2], atol=1e-8)
    mesh = sol.mesh
    src = [s['node'] for s in mesh.sources]
    rhs = np.zeros((mesh.n_nodes, 1))
    rhs[src[0]], rhs[src[1]] = 1.0, -1.0
    v = mesh.solve(rhs)
    a = v[mesh.ei] - v[mesh.ej]
    flip = mesh.piece.copy()                             # another reference node: relabel by reversing
    order = np.arange(mesh.n_nodes)[::-1]
    mesh.ei, mesh.ej, mesh.piece, mesh._factor = order[mesh.ei], order[mesh.ej], flip[::-1], None
    v2 = mesh.solve(rhs[::-1])
    assert np.allclose(a, v2[mesh.ei] - v2[mesh.ej], atol=1e-6 * np.abs(a).max())


def test_mode_reduction_is_accurate_for_small_rows():
    t = np.linspace(0, 1, 400, endpoint=False)
    big, small = np.cos(2 * np.pi * 3 * t), 1e-4 * np.sin(2 * np.pi * 7 * t)
    X = np.array([big, small, -big - small, 0.5 * big + 2 * small])
    B, W = modes_of(X)
    assert B.shape[1] == 2
    for row, back in zip(X, B.dot(W)):
        assert np.sqrt(((row - back) ** 2).mean()) <= 2e-3 * np.sqrt((row ** 2).mean())


# ------------------------------------------------------------------ the demonstration circuit
def check_tank(st, res):
    coil = [r for r in runs_of(res, 'M3') if r['widthUm'] == 4.0]
    assert len(coil) >= 6
    for r in coil:                                       # each half: 1 mA bias, 3 mA amplitude of tank current
        near(abs(r['avgA']), 1e-3, 5e-3)
        near(r['rmsA'], np.sqrt(1.0 + 4.5) * 1e-3, 5e-3)
        near(r['peakA'], 4e-3, 5e-3)
    tap = [r for r in runs_of(res, 'M3') if r['widthUm'] == 2.0][0]
    near(tap['rmsA'], 2e-3, 5e-3)                        # the supply: dc only


def test_oscillator_end_to_end():
    lay, tec, wave = synthetic.demo_oscillator()
    st = reliability.state_of(Session(lay, tech=tec))
    loaded = st.load(wave)
    assert loaded['coverage']['currentRmsFraction'] > 0.9999
    assert loaded['kirchhoff']['weightedResidual'] < 1e-5
    roles = dict((r['schematic'], r.get('role')) for r in loaded['map']['instances'])
    assert roles['XL0/LA'] == 'wire' and roles['XC0'] is None
    res = st.net('OUTP')
    check_tank(st, res)
    assert res['schematicNets'] == ['OUTN', 'OUTP', 'VDD']
    gnd = st.net('VSS', metric='avg')
    near(abs(gnd['runs'][0]['avgA']), 2e-3)
    tab = st.table(wait=True)
    assert tab['summary']['done'] == 2 and tab['rows'][0]['worstRatio'] >= tab['rows'][1]['worstRatio']
    # the table and the net view quote the same worst place
    for row in tab['rows']:
        for m in ('avg', 'rms', 'peak'):
            view = st.net(row['net'], metric=m)
            near(row['worst'][m]['ratio'], max(w['ratio'] for w in view['worst'] if w['ratio'] is not None), 1e-6)


def test_coil_drawn_as_plain_wiring():
    """Without coil models and scopes the two outputs are one net of metal; the device contacts still tell the
    terminals apart and Kirchhoff gives the coil its current."""
    lay, tec, wave = synthetic.demo_oscillator()
    lay['deviceScopes']['DEMO/L0'] = {'kind': 'module'}
    head = dict(wave.header, terminals=[t for t in wave.header['terminals'] if not t['instance'].startswith('XL0')])
    st = reliability.state_of(Session(lay, tech=tec))
    st.load(waveforms.Waveforms(head, wave.data))
    check_tank(st, st.net('OUTN'))


def test_every_shape_has_exactly_one_value():
    lay, tec, wave = synthetic.demo_oscillator()
    st = reliability.state_of(Session(lay, tech=tec))
    st.load(wave)
    for net in ('OUTP', 'VSS'):
        res = st.net(net)
        idx = res['maps']['shapeIndices']
        mesh = st.solution(st.resolve_unit(net)).mesh
        want = sorted(set(st.ix.r_shape[mesh.target].tolist()))
        assert idx == want
        assert len(res['maps']['limitRatio']) == len(res['maps']['densityMaPerUm2']) == len(idx)
        assert all(np.isfinite(v) and v >= 0 for v in res['maps']['densityMaPerUm2'])


def test_missing_device_is_reported_and_balanced():
    lay, tec, wave = synthetic.demo_oscillator()
    lay['instances'] = [i for i in lay['instances'] if i['hierPath'] != 'DEMO/GM/MN2']
    lay['deviceScopes'].pop('DEMO/GM/MN2')
    st = reliability.state_of(Session(lay, tech=tec))
    loaded = st.load(wave)
    lost = loaded['map']['unmatched']['schematic']
    assert [r['instance'] for r in lost] == ['XGM/XMN2'] and lost[0]['reason']
    assert loaded['coverage']['currentRmsFraction'] < 0.95
    res = st.net('VSS', metric='avg')
    assert res['imbalance']['fraction'] > 0.1 and any('unaccounted' in n for n in res['notes'])


# ------------------------------------------------------------------ names and maps
def test_name_rules():
    assert names.split_path('XI0\\<3\\>/MN1') == ['XI0<3>', 'MN1']
    assert names.same('XMN1', 'MN1') == 2 and names.same('A<3>', 'A_3') == 1
    assert names.same('XA', 'RA') is None and names.same('MN1', 'MN2') is None
    assert names.copy_of('MN1.2') == 'MN1' and names.copy_of('MN1==3') == 'MN1' and names.copy_of('MN') is None


def _named(schematic, drawn, **kw):
    """Devices drawn under ``drawn`` paths along one M1 wire; ``schematic`` names carry the currents."""
    shapes, insts, scopes = [box('M1', 0, 0, 10.0 * len(drawn) + 1, 1)], [], {}
    for k, path in enumerate(drawn):
        dev(shapes, insts, 'TOP/' + path, [('M1', 10.0 * k, 0, 10.0 * k + 1, 1)], scopes=scopes)
    cur = dict(((s, 'd', 'n'), {'avg': 1e-3}) for s in schematic)
    return probe(shapes, insts, cur, scopes=scopes, **kw)


def test_layout_names_and_drawn_copies():
    st, got = _named(['XB<0>/XMN1', 'XB<1>/XMN1', 'XM2'],
                     ['wrap/B_0/MN1', 'wrap/B_1/MN1', 'M2.1', 'M2.2', 'M2.3'])
    rows = dict((r['schematic'], r['layout']) for r in got['map']['instances'])
    assert rows['XB<0>/XMN1'] == ['TOP/wrap/B_0/MN1'] and rows['XB<1>/XMN1'] == ['TOP/wrap/B_1/MN1']
    assert rows['XM2'] == ['TOP/M2.1', 'TOP/M2.2', 'TOP/M2.3']
    assert got['map']['unmatched']['layout'] == []


def test_ambiguous_and_absent_names_give_reasons():
    st, got = _named(['XC/M1', 'XGONE'], ['A/M1', 'B/M1'])
    why = dict((r['instance'], r['reason']) for r in got['map']['unmatched']['schematic'])
    assert 'ambiguous' in why['XC/M1'] and 'no layout instance' in why['XGONE']
    assert got['map']['unmatched']['counts']['layout'] == 2


def test_user_map_wins_and_template_round_trips():
    st, got = _named(['XC/M1', 'XGONE'], ['A/M1', 'B/M1'],
                     user_map={'instances': {'XC/M1': 'B/M1', 'XGONE': ['TOP/A/M1']}})
    rows = dict((r['schematic'], (r['layout'], r['how'])) for r in got['map']['instances'])
    assert rows == {'XC/M1': (['TOP/B/M1'], 'file'), 'XGONE': (['TOP/A/M1'], 'file')}
    from iprobe.map import template
    again = st.load(st.wave, user_map=json.loads(json.dumps(template(st.map))))
    assert again['coverage'] == got['coverage']
    try:
        st.load(st.wave, user_map={'instances': {'XGONE': 'NOPE'}})
        assert any(r['reason'].startswith('map file names') for r in st.map.summary()['unmatched']['schematic'])
    except ProbeError:
        raise AssertionError('a wrong row must not stop the load')


IXF = """# Instance Cross Reference
% PAIR 3 PAIR 3
11 X4/X0(0.500,0.500) 21 XMN1
12 X5/X0(10.500,0.500) 22 XMN2
% TOP 3 TOP 3
13 X9(0.000,0.000) 23 XGM
14 X7/X0(40.500,0.500) 24 XM9
15 X8/X0(50.500,0.500) 24 XM9==2
"""


def test_lvs_cross_reference_by_position():
    """Stream layouts carry no instance names: positions of the LVS cross reference place the devices."""
    shapes, insts, scopes = [box('M1', 0, 0, 60, 1)], [], {}
    insts.append({'hierPath': 'TOP/I1_PAIR', 'master': {'cell': 'PAIR'}, 'bbox': {'min': [0, 0], 'max': [11, 1]},
                  'transform': {'angle': 0, 'magnification': 1, 'mirror': False, 'translation': [0, 0]}})
    for path, x in (('TOP/I1_PAIR/I1_d', 0), ('TOP/I1_PAIR/I2_d', 10), ('TOP/I2_d', 40), ('TOP/I3_d', 50)):
        dev(shapes, insts, path, [('M1', x, 0, x + 1, 1)], scopes=scopes)
    folder = tempfile.mkdtemp()
    try:
        path = os.path.join(folder, 'top.ixf')
        with open(path, 'w') as handle:
            handle.write(IXF)
        assert xref.is_cell_format(path)
        cur = {('GM/MN1', 'd', 'n'): {'avg': 1e-3}, ('XGM/XMN2', 'd', 'n'): {'avg': 1e-3}, ('M9', 'd', 'n'): {'avg': -2e-3}}
        st, got = probe(shapes, insts, cur, scopes=scopes, lvs=[path])
        rows = dict((r['schematic'], (r['layout'], r['how'])) for r in got['map']['instances'])
        assert rows['GM/MN1'] == (['TOP/I1_PAIR/I1_d'], 'lvs') and rows['XGM/XMN2'] == (['TOP/I1_PAIR/I2_d'], 'lvs')
        assert rows['M9'] == (['TOP/I2_d', 'TOP/I3_d'], 'lvs')
        # the comparison ran on a block of the simulated design
        below = dict((('CORE/' + k[0],) + k[1:], v) for k, v in cur.items())
        again = st.load(synthetic.waveforms_for(below), lvs=[path])
        assert again['coverage'] == got['coverage'] and again['coverage']['instancesMatched'] == 3
        with open(path, 'w') as handle:
            handle.write('# schematic layout\nGM/MN1 I1_PAIR/I2_d\nnet n TOPNET\n')
        table = xref.read_table(path)
        assert table == {'instances': {'GM/MN1': ['I1_PAIR/I2_d']}, 'nets': {'n': ['TOPNET']}}
    finally:
        shutil.rmtree(folder)


def test_drawn_transistors_by_the_lvs_cross_reference():
    """Cells of plain polygons: every finger is a device, the wiring of the cells is analysed."""
    from iprobe import example_buffer
    doc, text = example_buffer.layout()
    folder = tempfile.mkdtemp()
    try:
        path = os.path.join(folder, 'top.ixf')
        with open(path, 'w') as handle:
            handle.write(text)
        cur = {}
        for cell, scale, a, y in (('X1', 1.0, 'IN', 'mid'), ('X2', 4.0, 'mid', 'OUT')):
            cur[cell + '/MN', 'd', y] = {'avg': scale * 1e-4, 'amp': scale * 1e-4}
            cur[cell + '/MN', 's', 'VSS'] = {'avg': -scale * 1e-4, 'amp': -scale * 1e-4}
            cur[cell + '/MN', 'g', a] = {'amp': scale * 1e-6}
            cur[cell + '/MP', 'd', y] = {'avg': -scale * 1e-4, 'amp': -scale * 1e-4}
            cur[cell + '/MP', 's', 'VDD'] = {'avg': scale * 1e-4, 'amp': scale * 1e-4}
            cur[cell + '/MP', 'g', a] = {'amp': -scale * 1e-6}
        st = reliability.state_of(Session(doc, tech=example_buffer.technology()))
        wave = synthetic.waveforms_for(cur, ports=['VDD', 'VSS', 'IN', 'OUT'])
        got = st.load(wave, lvs=[path])
        assert got['coverage']['currentRmsFraction'] > 0.9999 and got['coverage']['netsMatched'] == 5
        rows = dict((r['schematic'], r) for r in got['map']['instances'])
        assert len(rows['X2/MN']['layout']) == 4 and rows['X1/MP']['layout'][0].startswith('CLOCK_BUFFER/I1_INV_X1@')
        table = st.table(wait=True)
        assert table['complete'] and set(r['net'] for r in table['rows']) == set(['VDD', 'VSS', 'IN', 'OUT', 'mid'])
        assert max(r['imbalance'] for r in table['rows']) < 1e-3
        rail = [r for r in st.net('VSS', metric='avg')['runs'] if r['layer'] == 'M1']
        near(max(r['currentA'] for r in rail), 5e-4, 1e-3)   # the rail end at the pin carries both cells
        # one column of the output stage: two of three outer straps feed one finger, the middle one two
        out = [abs(r['currentA']) for r in st.net('OUT', metric='avg')['runs'] if r['layer'] == 'M1']
        near(max(out), 2e-4, 2e-2)
        # the viewer names one layer below the contacts and lists all of them; without the list the sources and drains are open
        tech = example_buffer.technology()
        cont = [l for l in tech['layers'] if l['name'] == 'CONT'][0]
        cont['lowerLayer'] = 'POLY'
        assert abs(reliability.state_of(Session(doc, tech=tech)).load(wave, lvs=[path])['coverage']['currentRmsFraction'] - 1.0) < 1e-4
        del cont['lowerLayers']
        assert reliability.state_of(Session(doc, tech=tech)).load(wave, lvs=[path])['coverage']['currentRmsFraction'] < 0.1
        # without the cross reference nothing is guessed
        assert st.load(wave)['coverage']['instancesMatched'] == 0
    finally:
        shutil.rmtree(folder)


def test_path_index_spellings_and_copies():
    look = names.PathIndex({'XA/XU_1/XCU': ['c1'], 'XA/XU_1/XCU__2': ['c2'], 'XA/XU_1/MD': ['d'], 'XA/XB<3>/R1': ['r'],
                            'XA/M1': ['m1'], 'XA/M1_2': ['m2']})
    assert look.get(['XA', 'XU_1', 'CU']) == ['c1'] and look.get(['A', 'U_1', 'CU'], copies=True) == ['c1', 'c2']
    assert look.get(['XA', 'B_3', 'R1']) == ['r'] and look.get(['XA', 'XU_1', 'ZZ']) is None
    assert look.get(['XA', 'M1'], copies=True, taken=['M1', 'M1_2']) == ['m1']
    assert look.get(['XA', 'M1'], copies=True, taken=['M1']) == ['m1', 'm2']


def test_resistor_body_separates_nets():
    """Poly between two contacts is one conductor for geometry and two nets for the circuit."""
    tec = tech()
    tec['layers'] += [{'name': 'PO', 'kind': 'poly', 'zBottomUm': 0.2, 'zTopUm': 0.4, 'sheetResistanceOhmSq': 10.0},
                      {'name': 'CT', 'kind': 'contact', 'lowerLayer': 'PO', 'upperLayer': 'M1', 'resistancePerCutOhm': 5.0,
                       'zBottomUm': 0.4, 'zTopUm': 1.0}]
    shapes, insts, scopes = [box('M1', 0, 0, 10, 1), box('M1', 20, 0, 30, 1)], [], {}
    dev(shapes, insts, 'TOP/R1', [('PO', 9, 0, 21, 1), ('CT', 9.4, 0.4, 9.6, 0.6), ('CT', 20.4, 0.4, 20.6, 0.6)],
        'resistor', scopes)
    dev(shapes, insts, 'TOP/A', [('M1', 0, 0, 1, 1)], scopes=scopes)
    dev(shapes, insts, 'TOP/B', [('M1', 29, 0, 30, 1)], scopes=scopes)
    cur = {('A', 'd', 'left'): {'avg': -1e-3}, ('R1', 'p', 'left'): {'avg': 1e-3},
           ('R1', 'n', 'right'): {'avg': -1e-3}, ('B', 'd', 'right'): {'avg': 1e-3}}
    st, got = probe(shapes, insts, cur, scopes=scopes, tech_doc=tec)
    assert len(st.units()) == 2 and got['coverage']['currentRmsFraction'] > 0.999
    for net in ('left', 'right'):
        res = st.net(net, metric='avg')
        assert res['net'] == net and res['imbalance']['fraction'] < 1e-6
        near(res['runs'][0]['avgA'], 1e-3)


# ------------------------------------------------------------------ limits
def test_limits_sources_and_missing_limits():
    shapes = [box('M1', 0, 0, 50, 2)]
    st, _ = two_devices(shapes, [('M1', 0, 0, 1, 2), ('M1', 49, 0, 50, 2)], {'avg': 3e-3})
    net = st.units()[0][1]
    row = [r for r in st.net(net)['limits'] if r['name'] == 'M1'][0]
    assert row['limitsSource'] == 'default' and 'estimate' in row['note'] and row['thickClass'] == 'thin'
    doc = {'layers': [{'name': 'm1', 'limits': {'jAvgMaPerUm2': 15.0}}]}
    res = st.net(net, metric='avg', tech=doc)
    near(res['runs'][0]['ratio']['avg'], 3.0 / (2 * T1) / 15.0)
    near(res['maps']['limitRatio'][0], 0.5)
    assert res['runs'][0]['ratio']['rms'] is None                    # no rms limit: density only
    res = st.net(net, metric='rms', tech=doc)
    assert 'limitRatio' not in res['maps'] or res['maps']['limitRatio'][0] is None
    assert res['runs'][0]['jMaPerUm2']['rms'] > 0
    tab = st.table(wait=True, tech=doc)['rows'][0]
    near(tab['worstRatio'], 0.5)
    assert tab['worstMetric'] == 'avg' and list(tab['worst']) == ['avg'] and tab['worstCut'] is None
    near(tab['worstRun']['ratio'], 0.5)
    al = tech(sigma=3.5e7)
    from iprobe.limits import layer_table
    lim = layer_table(Session(layout(shapes + [box('V1', 1, 1, 1.2, 1.2), box('M2', 0, 0, 3, 2)]), tech=al).ix)
    assert lim['V1']['perCutArea']['avg'] == 5.0 and lim['V1']['material'] == 'W'         # aluminium above
    assert lim['M1']['material'] == 'Al' and lim['M1']['limits']['avg'] == 5.0 and lim['M1']['materialSource'] == 'assumed'


def test_estimated_limits_are_those_of_the_viewer():
    """The same made-up stack gives the numbers the viewer's Technology table gives (its tests read the same file)."""
    from iprobe.limits import I_KEYS, J_KEYS, estimate, layer_table
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'limit_estimates.json')
    with io.open(here, encoding='utf-8') as handle:
        shared = json.load(handle)
    theirs = os.path.join(os.environ.get('VL3D_ROOT') or '', 'tests', 'fixtures', 'limit-estimates.json')
    if os.environ.get('VL3D_ROOT') and os.path.isfile(theirs):
        with io.open(theirs, encoding='utf-8') as handle:
            assert json.load(handle) == shared
    for want in shared['stacks']:
        tec = {'schema': 'rcprobe.tech.v1', 'name': 'limits', 'layers': want['layers'], 'substrate': want['substrate']}
        shapes = [box(l['name'], 0, 0, 5, 5) for l in want['layers']]
        ix = Session(layout(shapes), tech=tec).ix
        for case in want['cases']:
            got = layer_table(ix, {'assumptions': case['assumptions']}, tec)
            for layer in want['layers']:
                row, expected = got[layer['name']], dict(case['limits'][layer['name']])
                material = expected.pop('material')
                if layer['kind'] == 'poly':
                    assert not row['limits'] and not expected
                    continue
                assert row['material'] == material and row['limitsSource'] == 'default', (want['name'], layer['name'])
                assert row['materialSource'] == ('profile' if layer.get('material') else 'assumed')
                cut = layer['kind'] in ('via', 'contact')
                area = layer['cutSizeUm'][0] * layer['cutSizeUm'][1] if cut else 1.0
                values = dict(((I_KEYS if cut else J_KEYS)[m], v * area) for m, v in row['perCutArea' if cut else 'limits'].items())
                assert set(values) == set(expected)
                for key in values:
                    near(values[key], expected[key], 1e-6)
    # by hand: 3 um of copper, 6 um above the substrate, 10 K over 105 C: J = sqrt(dT k (1/h + 0.88/w) / (rho t))
    rho = 1 / 5.8e7 * (1 + 0.0039 * 95)
    near(estimate('Cu', 3.0, 6.0)['rms'], math.sqrt(10 * 1.1 * (1 / 6e-6 + 0.88 / 10e-6) / (rho * 3e-6)) / 1e9, 5e-3)
    assert estimate('Cu', None, None) == {'avg': 10.0}


def test_changed_limits_and_waveforms_reuse_the_work():
    lay, tec, wave = synthetic.demo_oscillator()
    st = reliability.state_of(Session(lay, tech=tec))
    st.load(wave)
    st.table(wait=True)
    solved = dict(st.solutions)
    meshes = dict(st.meshes)
    st.table(wait=True, tech={'layers': [{'name': 'M2', 'limits': {'jRmsMaPerUm2': 1.0}}]})
    assert dict(st.solutions) == solved
    st.load(synthetic.demo_oscillator(i_tank=8e-3)[2])
    st.table(wait=True)
    assert all(st.meshes[u] is meshes[u] for u in meshes) and all(st.solutions[u] is not solved[u] for u in solved)


# ------------------------------------------------------------------ files, exports, service
def test_waveform_file_round_trip_and_checks():
    wave = synthetic.demo_oscillator()[2]
    folder = tempfile.mkdtemp()
    try:
        path = waveforms.save(wave, folder)
        for src in (folder, path):
            back = waveforms.load(src)
            assert np.array_equal(back.data, wave.data) and back.terminals == wave.terminals and back.digest == wave.digest
        np.savez(os.path.join(folder, 'one.npz'), header=json.dumps(wave.header), currents=wave.data)
        assert waveforms.load(os.path.join(folder, 'one.npz')).digest == wave.digest
        ground = copy.deepcopy(wave.header)
        ground['terminals'][0].update(net='0', implicit=True)
        assert '0' not in [r['net'] for r in waveforms.Waveforms(ground, wave.data).kirchhoff()['worst']]
        bad = [dict(wave.header, schema='x'), dict(wave.header, time=dict(wave.header['time'], count=5)),
               dict(wave.header, terminals=[dict(wave.header['terminals'][0], index=999)]),
               dict(wave.header, matrix=dict(wave.header['matrix'], file='../currents.f32'))]
        for head in bad:
            with open(path, 'w') as handle:
                json.dump(head, handle)
            try:
                waveforms.load(folder)
            except ProbeError as error:
                assert error.code == 'IPR-E1001'
            else:
                raise AssertionError('accepted a broken header')
    finally:
        shutil.rmtree(folder)


def test_exports():
    lay, tec, wave = synthetic.demo_oscillator()
    st = reliability.state_of(Session(lay, tech=tec))
    st.load(wave)
    text = st.export('csv').splitlines()
    assert text[0].startswith('# DEMO; layer data fictional-3m; devices placed: ') and text[0].endswith('2 of 2 nets judged')
    assert 'limits of layers: ' in text[0] and 'estimated' in text[0] and 'one sample every ' in text[0]
    assert text[1].startswith('net,schematic_nets,worst_ratio') and len(text) == 4
    doc = json.loads(st.export('json'))
    assert doc['summary']['nets'] == 2 and doc['violations'] and doc['limits']
    html = st.export('html')
    assert html.startswith('<!DOCTYPE html>') and 'estimated from material' in html
    assert 'http' not in html and '<script' not in html and 'src=' not in html


def test_terminals_without_simulation():
    lay, tec, _ = synthetic.demo_oscillator()
    st = reliability.state_of(Session(lay, tech=tec))
    try:
        st.net('OUTP')
        raise AssertionError('needs waveforms or terminals')
    except ProbeError as error:
        assert error.code == 'IPR-E4009'
    res = st.net('OUTP', terminals=[{'pin': 'OUTP'}, {'pin': 'OUTN'}])
    assert res['excitation'].startswith('default')
    assert 'limitRatio' not in res['maps']               # 1 A is a unit, not a load
    coil = [r for r in runs_of(res, 'M3') if r['widthUm'] == 4.0]
    assert coil and all(abs(r['rmsA'] - 1.0) < 1e-6 for r in coil)
    res = st.net('OUTP', terminals=[{'pin': 'OUTP', 'currentA': 2e-3, 'currentRmsA': 2e-3},
                                    {'pin': 'OUTN', 'currentA': -2e-3, 'currentRmsA': 2e-3}])
    coil = [r for r in runs_of(res, 'M3') if r['widthUm'] == 4.0]
    near(coil[0]['rmsA'], 2e-3)
    assert abs(coil[0]['avgA']) < 1e-9 and 'limitRatio' in res['maps']


def test_routes_on_the_shared_service():
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from probecore import service
    httpd = service.make_server(port=0, packs='rcprobe,iprobe')
    th = threading.Thread(target=httpd.serve_forever)
    th.daemon = True
    th.start()
    folder = tempfile.mkdtemp()
    base = 'http://127.0.0.1:%d' % httpd.server_address[1]

    def post(path, body):
        req = Request(base + path, json.dumps(body).encode(), {'Content-Type': 'application/json'})
        with urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())

    def get(path):
        with urlopen(base + path, timeout=60) as r:
            return r.read().decode()
    try:
        assert json.loads(get('/health'))['packs']['iprobe'] == {'state': 'ready'}
        lay, tec, wave = synthetic.demo_oscillator()
        waveforms.save(wave, folder)
        sid = post('/iprobe/session', {'layout': lay, 'tech': tec})['sessionId']
        try:
            post('/iprobe/table', {'sessionId': sid})
            raise AssertionError('expected 409')
        except HTTPError as error:
            assert error.code == 409
        got = post('/iprobe/load', {'sessionId': sid, 'waveforms': folder})
        assert got['coverage']['currentRmsFraction'] > 0.999
        res = post('/iprobe/net', {'sessionId': sid, 'net': 'OUTP', 'metric': 'rms'})
        assert res['schema'] == 'iprobe.result.v1' and res['runs'] and res['arrows'] and res['vias'] and res['worst']
        assert post('/iprobe/net', {'sessionId': sid, 'net': 'VSS', 'timeS': 1e-10, 'valuesOnly': True})['time']['index'] > 0
        tab = post('/iprobe/table', {'sessionId': sid, 'wait': True, 'sort': '-ratio.avg', 'filter': {'text': 'V*'}})
        assert sorted(r['net'] for r in tab['rows']) == ['OUTN', 'VSS']           # VDD is part of the coil's metal
        assert tab['complete']
        if 'job' in tab:                                 # absent when the content was analysed before
            assert json.loads(get('/iprobe/jobs/' + tab['job']['jobId']))['state'] == 'done'
        assert get('/iprobe/export?sessionId=%s&format=html' % sid).startswith('<!DOCTYPE')
        assert post('/iprobe/map', {'sessionId': sid, 'template': True})['instances']
        assert post('/iprobe/tech', {'sessionId': sid, 'tech': {'layers': [{'name': 'M2', 'limits': {'jRmsMaPerUm2': 1}}]}})
        row = [r for r in post('/iprobe/net', {'sessionId': sid, 'net': 'VDD'})['limits'] if r['name'] == 'M2'][0]
        assert row['limits'] == {'jRmsMaPerUm2': 1.0} and row['limitsSource'] == 'user'
        assert json.loads(get('/iprobe/status?sessionId=' + sid))['loaded']
        assert post('/rcprobe/session', {'layout': lay, 'tech': tec})['nets'] == 2       # the core is untouched
    finally:
        httpd.shutdown()
        httpd.server_close()
        shutil.rmtree(folder)


def test_mesh_has_no_isolated_sources():
    lay, tec, wave = synthetic.demo_oscillator()
    st = reliability.state_of(Session(lay, tech=tec))
    st.load(wave)
    for unit, _, comps, _ in st.units():
        mesh = NetMesh(st.session, st.map, comps)
        assert all(s['node'] >= 0 for s in mesh.sources)
        assert len(set(mesh.piece[[s['node'] for s in mesh.sources]].tolist())) == 1


def test_layouts_that_number_every_instance():
    """Generated layouts append _1, _2 ... to every instance, blocks included; wrapper cells keep their own names."""
    drawn = ['I1_1/M0_1', 'I1_1/M0_2', 'I1_1/R0_1', 'I1_1/R1_1', 'I2_1/M0_1']
    _, got = _named(['I1/M0', 'I2/M0', 'I1/R0/R0', 'I1/R1/R0'], drawn)
    rows = dict((r['schematic'], r['layout']) for r in got['map']['instances'])
    assert rows == {'I1/M0': ['TOP/I1_1/M0_1', 'TOP/I1_1/M0_2'], 'I2/M0': ['TOP/I2_1/M0_1'],
                    'I1/R0/R0': ['TOP/I1_1/R0_1'], 'I1/R1/R0': ['TOP/I1_1/R1_1']}, rows
    blocks = ['D/C0', 'D_1/C0', 'D_2/C0']                # blocks that differ in the number only are three blocks
    _, got = _named(blocks, blocks)
    assert dict((r['schematic'], r['layout']) for r in got['map']['instances']) == dict((b, ['TOP/' + b]) for b in blocks)


def test_labels_over_fill_do_not_join_nets():
    """Text on a layer the technology does not know goes to the topmost metal below it, which may be fill."""
    shapes, insts, labels, cur = [box('M2', -1, -2, 3, 9)], [], [], {}
    for k, net in enumerate(('A', 'B')):
        shapes.append(box('M1', 0, 5 * k, 40, 5 * k + 1))
        dev(shapes, insts, 'TOP/M%d' % k, [('M1', 40, 5 * k, 41, 5 * k + 1)])
        cur['M%d' % k, 's', net] = {'avg': 1e-3 * (k + 1)}
        for layer, mapped in (('M1', True), ('99/0', False)):
            labels.append({'text': net, 'layer': layer, 'x': 0.5, 'y': 5 * k + 0.5, 'hierPath': 'TOP', 'mapped': mapped})
    lay = layout(shapes)
    lay.update(instances=insts, labels=labels)
    st = reliability.state_of(Session(lay, tech=tech()))
    st.load(synthetic.waveforms_for(cur, ports=['A', 'B']))
    assert sorted(r['net'] for r in st.table(wait=True)['rows']) == ['A', 'B']
    near(max(r['currentA'] for r in st.net('B', metric='avg')['runs']), 2e-3)


def test_a_capacitor_never_joins_its_nets():
    """A plate on a layer the technology lacks: the cuts inside the device seem to short both terminals."""
    shapes, insts = [box('M1', -10, 0, 1, 1), box('M2', 3, 0, 14, 1)], []
    dev(shapes, insts, 'TOP/C1', [('M1', 0, 0, 4, 1), ('M2', 2.5, 0, 4, 1), ('V1', 3.0, 0.4, 3.2, 0.6)])
    dev(shapes, insts, 'TOP/A', [('M1', -11, 0, -10, 1)])
    dev(shapes, insts, 'TOP/B', [('M2', 14, 0, 15, 1)])
    cur = {('A', 'd', 'a'): {'amp': -1e-3}, ('C1', 'p', 'a'): {'amp': 1e-3}, ('C1', 'n', 'b'): {'amp': -1e-3},
           ('B', 'd', 'b'): {'amp': 1e-3}}
    lay = layout(shapes)
    lay['instances'] = insts
    for kinds, nets in (({'C1': 'cap', 'A': 'mos', 'B': 'mos'}, 2), ({'C1': 'mos', 'A': 'mos', 'B': 'mos'}, 1)):
        st = reliability.state_of(Session(copy.deepcopy(lay), tech=tech()))
        st.load(synthetic.waveforms_for(cur, kinds=kinds))
        assert len(st.table(wait=True)['rows']) == nets, kinds


def test_a_capacitor_array_wired_through_its_units():
    """The top plate of the array runs through the units, and the ground pin of a unit has no metal of its own."""
    shapes, insts = [box('M1', -10, 0, 0, 1), box('M1', 10, 0, 12, 1), box('M2', 0, 3, 22, 4)], []
    for k in range(2):
        x = 12 * k
        dev(shapes, insts, 'TOP/C%d' % k, [('M1', x, 0, x + 10, 1), ('M2', x + 4, 2, x + 6, 3)])
    dev(shapes, insts, 'TOP/A', [('M1', -11, 0, -10, 1)])
    dev(shapes, insts, 'TOP/B', [('M2', 22, 3, 23, 4)])
    cur = {('A', 'd', 'a'): {'amp': -2e-3}, ('B', 'd', 'b'): {'amp': 1.8e-3}}
    for k in '01':
        cur.update({('C' + k, 'p', 'a'): {'amp': 1e-3}, ('C' + k, 'n', 'b'): {'amp': -0.9e-3},
                    ('C' + k, 'g', 'VSS'): {'amp': -0.1e-3}})
    lay = layout(shapes)
    lay['instances'] = insts
    st = reliability.state_of(Session(lay, tech=tech()))
    st.load(synthetic.waveforms_for(cur, kinds={'C0': 'cap', 'C1': 'cap', 'A': 'mos', 'B': 'mos'}))
    lost = [(r['instance'], r['net']) for r in st.map.summary()['unmatched']['terminals'] if r['net'] != 'VSS']
    assert not lost, lost
    assert len(st.table(wait=True)['rows']) == 2


def test_a_device_in_a_wrapper_cell():
    """The comparison knows the resistor, the netlist a parameterised cell with the resistor inside."""
    shapes, insts = [box('M1', 0, 0, 30, 1)], []
    for path, x in (('TOP/I1_r', 0), ('TOP/I2_r', 29)):
        dev(shapes, insts, path, [('M1', x, 0, x + 1, 1)])
    folder = tempfile.mkdtemp()
    try:
        path = os.path.join(folder, 'top.ixf')
        with open(path, 'w') as handle:
            handle.write('% TOP 1 TOP 1\n1 X1/R0(0.000,0.000) 1 XR0\n2 X2/R0(29.000,0.000) 2 XR1\n')
        cur = {('R0/RES', 'p', 'n'): {'avg': 1e-3}, ('R1/RES', 'p', 'n'): {'avg': -1e-3}}
        _, got = probe(shapes, insts, cur, lvs=[path])
        assert [r['layout'] for r in got['map']['instances']] == [['TOP/I1_r'], ['TOP/I2_r']]
        assert set(r['how'] for r in got['map']['instances']) == set(['lvs'])
    finally:
        shutil.rmtree(folder)


def test_the_plugin_has_the_version_of_its_package():
    import iprobe
    from probecore import paths
    with open(os.path.join(paths.plugin_dir('iprobe'), 'vl3d-extension.json')) as handle:
        assert json.load(handle)['version'] == iprobe.__version__
