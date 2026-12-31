"""What the viewer plugin needs from the iprobe pack: simulation jobs, live overview, heat map, excitation, the example.

No design tools: the jobs run on the shipped netlist and small result, or on stand-in tools.
"""
from __future__ import division

import importlib.util
import json
import os
import shutil
import tempfile
import threading
import time

import numpy as np

from iprobe import example, overview, pack, progress, reliability, simjob, synthetic, variants, waveforms
from iprobe import connect
from iprobe.map import InstanceMap
from iprobe.sim import pipeline
from probecore import paths, service
from probecore.errors import ProbeError
from probecore.session import Session
from probecore.spatial import components

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NETLIST = os.path.join(HERE, 'examples', 'iprobe', 'lc_oscillator_tb.scs')
DATA = os.path.join(HERE, 'tests', 'data', 'iprobe')
RAW, SUBCKTS, NODES = (os.path.join(DATA, n) for n in ('lc_oscillator.txt', 'subckts.txt', 'nodes.txt'))
ENV = ('IPROBE_RUNS', 'IPROBE_SPECTRE', 'IPROBE_VIRTUOSO', 'IPROBE_CONFIG', 'IPROBE_ENV_SCRIPT', 'IPROBE_WRAPPER',
       'IPROBE_CDS_LIB', 'IPROBE_TEST_SECONDS')


class Bench(object):
    """A folder with the browser test's fixtures, its tools in the environment, the environment restored after."""

    def __init__(self, seconds='0.2'):
        self.seconds = seconds

    def __enter__(self):
        self.folder = tempfile.mkdtemp(prefix='iprobe-ui-')
        spec = importlib.util.spec_from_file_location(
            'iprobe_fixtures', os.path.join(paths.plugin_dir('iprobe'), 'tests', 'make_fixtures.py'))
        made = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(made)
        made.main(self.folder)
        self.old = dict((k, os.environ.pop(k, None)) for k in ENV)
        tools = os.path.join(self.folder, 'tools')
        os.environ.update(IPROBE_RUNS=os.path.join(self.folder, 'runs'), IPROBE_SPECTRE=os.path.join(tools, 'spectre'),
                          IPROBE_VIRTUOSO=os.path.join(tools, 'virtuoso'), IPROBE_TEST_SECONDS=self.seconds)
        return self

    def __exit__(self, *_):
        busy = simjob.running()
        if busy is not None:
            busy.cancel()
            busy.thread.join(20)
        for key, value in self.old.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value
        shutil.rmtree(self.folder)

    def path(self, *names):
        return os.path.join(self.folder, *names)


def drawn():
    return reliability.state_of(Session(example.layout(), tech=example.technology()))


def finish(job):
    job.thread.join(120)
    assert job.state != 'running'
    return job.to_dict()


def refused(text, body):
    try:
        simjob.plan(body, '/out', '/work')
    except ProbeError as error:
        assert text in error.message, error.message
        assert error.code == 'IPR-E4001'
        return
    raise AssertionError('accepted: %r' % (body,))


def test_requests_are_checked_before_anything_starts():
    here = os.path.abspath(__file__)
    refused('give a testbench', {})
    refused('not both', {'tb': 'a/b', 'netlist': here})
    refused('full path', {'netlist': 'tb.scs'})
    refused('does not exist', {'netlist': '/none/tb.scs'})
    refused('cds.lib is needed', {'tb': 'lib/cell'})
    refused('library/cell', {'tb': 'cell', 'cdsLib': here})
    refused('not a number', {'netlist': here, 'stop': 'soon'})
    refused('must be positive', {'netlist': here, 'stop': '0'})
    refused('from 1 to 1000', {'netlist': here, 'periods': 2.5})
    refused('NAME=VALUE', {'netlist': here, 'variables': 'vdd'})
    refused('model file does not exist', {'netlist': here, 'models': '/none/m.scs:tt'})
    refused('needs the netlist', {'tb': 'a/b', 'result': here})
    got = simjob.plan({'tb': ' lib/cell/ ', 'cdsLib': here, 'accurate': True, 'periods': '4', 'variables': 'vdd=1, ib = 2'.replace(' = ', '='),
                       'models': '%s:tt' % here, 'dut': 'I0', 'corner': ''}, '/out', '/work')['args']
    assert got['tb'] == 'lib/cell' and got['window'] == 'auto:4' and got['stop'] == '50n' and got['corner'] is None
    assert got['errpreset'] == 'conservative' and got['method'] == 'gear2only'
    assert got['variables'] == {'vdd': '1', 'ib': '2'} and got['models'] == [[here, 'tt']] and got['dut'] == 'I0'
    assert 'errpreset' not in simjob.plan({'netlist': here}, '/out', '/work')['args']


def test_an_existing_result_goes_to_the_layout():
    """Result -> waveform file -> map, the part of a job that needs no tools at all."""
    with Bench() as bench:
        os.environ['IPROBE_SPECTRE'] = 'no-such-simulator'
        st = drawn()
        job = simjob.start({'netlist': NETLIST, 'result': RAW, 'subckts': SUBCKTS, 'nodes': NODES, 'periods': 3}, st.load)
        got = finish(job)
        assert got['state'] == 'done', got
        assert [s['id'] for s in got['stages']] == ['convert', 'map'] and all(s['state'] == 'done' for s in got['stages'])
        assert got['load']['coverage']['instancesMatched'] == 19 and got['load']['coverage']['currentRmsFraction'] > 0.99
        assert got['waveforms'].startswith(bench.path('runs')) and got['summary']['window']['periods'] == 3
        assert st.wave.count == 384
        assert [r['waveforms'] for r in simjob.runs()] == [got['waveforms']]
        info = simjob.describe(bench.path('data', 'OSCILLATOR.json'))
        assert not info['tools']['spectre']['available'] and info['tools']['virtuoso']['available']
        assert info['cdsLib'] == bench.path('cds.lib') and info['runs'][0]['label'] == 'lc_oscillator_tb.scs'


def test_testbench_job_progress_failure_and_cancel():
    with Bench('1.5') as bench:
        st = drawn()
        body = {'tb': 'MYLIB/TB_OSC', 'cdsLib': bench.path('cds.lib'), 'stop': '30n'}
        job = simjob.start(body, st.load)
        try:
            simjob.start(body)
            raise AssertionError('two simulations at once')
        except ProbeError as error:
            assert error.code == 'IPR-E4009'
        seen, shares = set(), []
        while job.state == 'running':
            now = job.to_dict()
            seen.add(now['stage'])
            if 'fraction' in now:
                shares.append(now['fraction'])
                assert any('tran: time' in line for line in now['log'])
            time.sleep(0.02)
        got = finish(job)
        assert got['state'] == 'done', got
        assert set(('netlist', 'simulate')) <= seen and shares == sorted(shares) and 0 < shares[0] < 1
        assert [s['id'] for s in got['stages']] == ['netlist', 'simulate', 'convert', 'map']
        assert got['load']['coverage']['currentRmsFraction'] > 0.99 and st.wave.header['source']['testbench']['cell'] == 'TB_OSC'
        assert not os.path.exists(os.path.join(got['folder'], 'work', 'run', 'result.raw'))
        # the message of the tool reaches the user as it is, the log stays
        got = finish(simjob.start(dict(body, tb='MYLIB/TB_BROKEN')))
        assert got['state'] == 'error' and "undefined model or subcircuit, `nmos_generic'" in got['error']['message'], got
        assert got['stages'][1]['state'] == 'error' and any('ERROR (SFE-23)' in line for line in got['log'])
        os.environ['IPROBE_VIRTUOSO'] = bench.path('tools', 'no-licence')
        got = finish(simjob.start(dict(body)))
        assert got['error']['message'] == "Failed to check out the 'Design Framework' license.", got['error']
        assert 'exit code 111' in got['error']['detail'] and any('DB-320001' in line for line in got['log'])
        os.environ['IPROBE_VIRTUOSO'] = bench.path('tools', 'virtuoso')
        got = finish(simjob.start({'netlist': bench.path('cds.lib')}))
        assert got['state'] == 'error' and got['error']['code'] == 'IPR-E4100'
        # cancelling stops the tool and leaves nothing behind
        os.environ['IPROBE_TEST_SECONDS'] = '60'
        job = simjob.start(body)
        while job.stage != 'simulate' or job.to_dict()['logFile'] is None:
            time.sleep(0.02)
        t0 = time.time()
        job.cancel()
        got = finish(job)
        assert got['state'] == 'cancelled' and time.time() - t0 < 15 and not os.path.exists(got['folder'])


def test_old_runs_are_dropped_and_other_folders_never():
    with Bench() as bench:
        root = bench.path('runs')
        for k in range(5):
            folder = os.path.join(root, 'r%d' % k)
            os.makedirs(os.path.join(folder, 'waves'))
            for name in (simjob.MARK, os.path.join('waves', 'waveforms.json')):
                with open(os.path.join(folder, name), 'w') as handle:
                    json.dump({'label': 'r%d' % k, 'state': 'done', 'started': k}, handle)
        os.makedirs(os.path.join(root, 'mine'))
        simjob.prune(root, keep=(os.path.join(root, 'r0'),), limit=3)
        assert sorted(os.listdir(root)) == ['mine', 'r0', 'r3', 'r4']
        assert [r['label'] for r in simjob.runs()] == ['r4', 'r3', 'r0']


def test_the_drawn_example_matches_its_netlist():
    with Bench() as bench:
        st = drawn()
        load = st.load(bench.path('lc_oscillator', 'waves'))
        assert not load['map']['unmatched']['schematic'] and not load['map']['unmatched']['layout']
        assert load['coverage']['netsMatched'] == 11                       # the two others are inside the coil model
        shapes = example.layout()['shapes']
        metal = overview.connected(st, [next(k for k, s in enumerate(shapes) if s['net'] == 'outp')])['shapeIndices']
        assert set(shapes[k]['net'] for k in metal) >= set(['outp', 'outn', 'vdd']) and 'vss' not in set(shapes[k]['net'] for k in metal)
        # a block drawn twice for m=2: each copy has its own piece of the internal nets, and half of the current
        one = [r for r in st.net('BANK<0>/a')['runs'] if r['layer'] == 'M3' and abs(r['widthUm'] - 0.8) < 1e-6]
        two = [r for r in st.net('BANK<1>/a')['runs'] if r['layer'] == 'M3' and abs(r['widthUm'] - 0.8) < 1e-6]
        assert abs(max(r['rmsA'] for r in two) / max(r['rmsA'] for r in one) - 1) < 0.01
        assert len(set(round(r['from'][1]) for r in two if r['rmsA'] > 1e-3)) == 2
        # the coil carries the current of its model although that was not injected
        coil = [r for r in st.net('outp')['runs'] if r['layer'] == 'M6' and abs(r['widthUm'] - 8.0) < 0.1 and r['lengthUm'] > 20]
        want = max(t['rmsA'] for t in st.wave.terminals if t['instance'] == 'TANK/LP')
        assert abs(max(r['rmsA'] for r in coil) / want - 1) < 0.01


def test_overview_sends_each_result_once_and_limits_cost_no_solve():
    with Bench() as bench:
        st = drawn()
        st.load(bench.path('lc_oscillator', 'waves'))
        first = overview.overview(st)
        rows, after, calls = dict((r['unit'], r) for r in first['rows']), first['done'], 1
        while not first['complete'] and calls < 2000:
            part = overview.overview(st, after=after)
            assert ('nets' in part) == (after == 0) and not set(rows) & set(r['unit'] for r in part['rows'])
            rows.update((r['unit'], r) for r in part['rows'])
            after, calls = part['done'], calls + 1
            if part['complete']:
                break
            time.sleep(0.01)
        final = overview.overview(st)
        assert len(rows) == final['total'] == len(final['nets']) == final['done']
        assert set(r['verdict'] for r in rows.values()) <= set(['ok', 'near', 'over', 'none'])
        spots = final['hotspots']
        assert spots and spots[0]['ratio'] == max(r['worstRatio'] or 0 for r in rows.values()) and spots[0]['at']['zUm'] > 0
        solutions = dict(st.solutions)
        tight = {'layers': [{'name': n, 'limits': {'jAvgMaPerUm2': 1e-3, 'jRmsMaPerUm2': 1e-3, 'jPeakMaPerUm2': 1e-3}} for n in ('M1', 'M2', 'M3')]}
        again = overview.overview(st, tech=tight)
        assert max(r['worstRatio'] or 0 for r in again['rows']) > 100 and any(r['verdict'] == 'over' for r in again['rows'])
        assert all(st.solutions[k] is v for k, v in solutions.items())
        heat = overview.heatmap(st)
        values = [v for v in heat['maps']['limitRatio'] if v is not None]
        assert len(heat['maps']['shapeIndices']) == len(set(heat['maps']['shapeIndices'])) and not heat['netsLeftOut']
        assert abs(max(values) - spots[0]['ratio']) < 1e-3
        assert max(v for v in overview.heatmap(st, 'avg')['maps']['limitRatio'] if v is not None) <= max(values) + 1e-6
        for metric in reliability.METRICS:                    # the places named are those of the colours
            heat = overview.heatmap(st, metric)
            top = heat['hotspots'][0]
            assert set(s['metric'] for s in heat['hotspots']) == set([metric])
            assert abs(top['ratio'] - max(v for v in heat['maps']['limitRatio'] if v is not None)) < 1e-3


def test_trace_is_the_current_of_the_place():
    layout, tech, wave = synthetic.demo_oscillator()
    st = reliability.state_of(Session(layout, tech=tech))
    st.load(wave)
    result = st.net('VSS', metric='avg')
    trace = overview.trace(st, net='VSS')
    assert len(trace['valuesA']) == 256 and trace['layer'] == 'M1'
    run = next(r for r in result['runs'] if r['run'] == trace['run'])
    near = lambda a, b: abs(a - b) < 2e-3 * max(abs(a), abs(b), 1e-12)
    assert near(np.mean(trace['valuesA']), run['avgA']) and near(np.sqrt(np.mean(np.square(trace['valuesA']))), run['rmsA'])
    via = st.net('OUTP')['vias'][0]
    trace = overview.trace(st, net='OUTP', cut=via['cut'])
    assert trace['cuts'] == via['cuts'] and near(np.sqrt(np.mean(np.square(trace['valuesA']))), via['rmsA'])


def test_excitation_document_of_the_simulated_currents():
    layout, tech, wave = synthetic.demo_oscillator()
    st = reliability.state_of(Session(layout, tech=tech))
    st.load(wave)
    doc = overview.excitation(st)
    assert doc['schema'] == 'vl3d.excitation.v2' and doc['source'] == 'simulation' and abs(doc['frequencyHz'] - 5e9) < 1
    rows = doc['terminals']
    assert len(set(r['id'] for r in rows)) == len(rows)
    assert all(r['currentPeakA'] >= 0 and r['currentRmsA'] >= 0 and ('pin' in r or 'at' in r) for r in rows)
    through = dict((r['id'], r) for r in rows if r['role'] == 'through')
    a, b = through['L0 @ OUTP'], through['L0 @ OUTN']
    # the tank current: in at one end and out at the other, in phase, amplitude about that of the model
    assert a['currentA'] * b['currentA'] < 0 and abs(abs(a['currentA']) / 4e-3 - 1) < 0.3 and abs(b['phaseDeg']) < 10
    assert a['at']['layer'] == 'M3' and a['at']['x'] < 0 < b['at']['x']
    # currents into the metal add up to zero on a net without a coil
    ground = [r for r in rows if r['role'] != 'through' and (r.get('net') == 'VSS' or r['id'].endswith('@ VSS'))]
    assert len(ground) == 3 and abs(sum(r['currentAvgA'] for r in ground)) < 1e-9


def test_a_drive_without_simulation_gives_the_resistance():
    from tests.synth import box, layout, tech
    st = reliability.state_of(Session(layout([box('M1', 0, 0, 100, 1)]), tech=tech()))
    ends = [{'at': {'x': 0.5, 'y': 0.5, 'layer': 'M1'}}, {'at': {'x': 99.5, 'y': 0.5, 'layer': 'M1'}}]
    got = st.net(indices=[0], terminals=ends)
    layer = st.session.ix.layers[0]
    square = layer.sheet_resistance() or 1.0 / (layer.sigma * layer.thickness * 1e-6)
    assert abs(got['resistanceOhm'] / (99.0 * square) - 1) < 0.02 and 'limitRatio' not in got['maps']
    ends[0].update(currentA=2e-3)
    ends[1].update(currentA=-2e-3)
    more = st.net(indices=[0], terminals=ends)
    assert abs(more['resistanceOhm'] / got['resistanceOhm'] - 1) < 1e-6 and abs(more['lossW'] / (4e-6 * got['resistanceOhm']) - 1) < 1e-6
    assert 'limitRatio' in more['maps']


def test_the_new_routes():
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from probecore import service
    with Bench() as bench:
        httpd = service.make_server(port=0, packs='rcprobe,iprobe')
        thread = threading.Thread(target=httpd.serve_forever)
        thread.daemon = True
        thread.start()
        base = 'http://127.0.0.1:%d/iprobe' % httpd.server_address[1]

        def call(method, path, body=None):
            request = Request(base + path, None if body is None else json.dumps(body).encode(), {'Content-Type': 'application/json'})
            request.get_method = lambda: method
            with urlopen(request, timeout=60) as reply:
                return reply.status, json.loads(reply.read().decode())
        try:
            assert call('GET', '/sim?layoutPath=' + bench.path('data', 'OSCILLATOR.json'))[1]['cdsLib'] == bench.path('cds.lib')
            sid = call('POST', '/session', {'layoutPath': bench.path('data', 'OSCILLATOR.json'), 'tech': example.technology()})[1]['sessionId']
            status, job = call('POST', '/sim', {'sessionId': sid, 'netlist': NETLIST, 'result': RAW, 'subckts': SUBCKTS, 'nodes': NODES})
            assert status == 202 and job['state'] == 'running'
            while job['state'] == 'running':
                time.sleep(0.05)
                job = call('GET', '/sim/' + job['jobId'])[1]
            assert job['state'] == 'done' and job['load']['sessionId'] == sid
            assert call('POST', '/overview', {'sessionId': sid})[1]['nets']
            assert call('POST', '/trace', {'sessionId': sid, 'net': 'outp'})[1]['valuesA']
            assert call('POST', '/excitation', {'sessionId': sid})[1]['terminals']
            while not call('POST', '/overview', {'sessionId': sid})[1]['complete']:
                time.sleep(0.05)
            assert call('POST', '/heatmap', {'sessionId': sid, 'metric': 'rms'})[1]['maps']['limitRatio']
            for method, path, body, code in (('GET', '/sim/none', None, 404), ('POST', '/sim', {'tb': 'x'}, 400), ('POST', '/heatmap', {'sessionId': sid, 'metric': 'x'}, 400)):
                try:
                    call(method, path, body)
                    raise AssertionError(path)
                except HTTPError as error:
                    assert error.code == code
        finally:
            httpd.shutdown()
            httpd.server_close()


def test_waveforms_of_the_example_are_read_back():
    with Bench() as bench:
        assert waveforms.load(bench.path('renamed')).count == 512
        assert pipeline.parse_window('auto:3') == ('auto', 3, None)


def test_a_pin_figure_stands_for_the_metal_below_it():
    """Exports that name nets by figures of purpose pin only: selecting such a net must find its wiring."""
    plain = example.layout()
    document = example.with_pin_figures(plain)
    session = Session(document, tech=example.technology())
    st = reliability.state_of(session)
    figure = next(k for k, s in enumerate(document['shapes']) if s['purpose'] == 'pin' and s['net'] == 'outn')
    got = overview.connected(st, [figure])
    assert not got['direct'] and figure not in got['shapeIndices']
    names = set(plain['shapes'][k]['net'] for k in got['shapeIndices'] if k < len(plain['shapes']))
    assert set(['outn', 'outp', 'vdd']) <= names and 'vss' not in names
    wire = next(k for k, s in enumerate(plain['shapes']) if s['net'] == 'tail')
    got = overview.connected(st, [wire])
    assert got['direct'] and len(got['ends']) == 2 and all('/GM/' in e['device'] or '/MIR/' in e['device'] for e in got['ends'])
    assert abs(got['ends'][0]['at']['y'] - got['ends'][1]['at']['y']) > 20
    with Bench() as bench:
        st.load(bench.path('lc_oscillator', 'waves'))
        from iprobe.pack import net
        by_figure = net(st, {'indices': [figure]})
        assert by_figure['runs'] and set(['outn', 'outp']) <= set(by_figure['schematicNets'])
        gate = next(k for k, s in enumerate(document['shapes']) if s['hierPath'].endswith('/MSW') and s['layer'] == 'M1')
        assert overview.trace(st, indices=[figure])['valuesA'] and len(overview.on_metal(session, [gate])) == 1
        try:
            net(st, {'indices': [10 ** 7]})
            raise AssertionError('accepted')
        except ProbeError as error:
            assert error.code == 'RCP-E2001' and 'no metal' in error.message


def solved(st):
    while not overview.overview(st)['complete']:
        time.sleep(0.01)
    return dict((n['net'], u) for n, u in ((n, n['unit']) for n in overview.overview(st)['nets']))


def test_edited_conductivity_moves_the_split_and_solves_only_its_nets():
    with Bench() as bench:
        st = drawn()
        st.load(bench.path('lc_oscillator', 'waves'))
        units = solved(st)
        edit = lambda layer, sigma: {'schema': 'vl3d.tech.v1', 'layers': [{'name': layer, 'conductivitySPerM': sigma,
                                                                           'sources': {'conductivitySPerM': 'user'}}]}
        assert variants.of(st, None) is st
        # ground runs on M1 and M2 in parallel; the coil layer does not touch it
        v = variants.of(st, edit('M2', 5e6))
        assert v is not st and variants.of(st, edit('M2', 5e6)) is v and v.map is st.map
        assert units['vss'] not in v.records and units['bias'] in v.records and v.records[units['bias']] is st.records[units['bias']]
        up = lambda state: max(r['rmsA'] for r in state.net('vss')['runs'] if r['layer'] == 'M2' and r['widthUm'] == 4.0)
        assert up(v) < 0.5 * up(st)
        solved(v)
        coil = variants.of(st, edit('M6', 3e7))
        assert units['vss'] in coil.records and units['outn'] not in coil.records
        # a further edit starts from the state that knows most
        more = variants.of(st, {'schema': 'vl3d.tech.v1', 'layers': edit('M2', 5e6)['layers'] + edit('M6', 3e7)['layers']})
        assert units['tail'] in more.records and units['outn'] not in more.records and more.session.ix.comp is st.session.ix.comp
        st.load(bench.path('renamed'))                     # another record: nothing of the old one is used
        assert variants.of(st, edit('M2', 5e6)).wave is st.wave


def test_edited_thickness_scales_the_density():
    with Bench() as bench:
        st = drawn()
        st.load(bench.path('lc_oscillator', 'waves'))
        unit = solved(st)['vss']
        layer = st.session.ix.tech.layer('M2')
        row = lambda **more: {'schema': 'vl3d.tech.v1', 'layers': [dict({'name': 'M2', 'thicknessUm': 2 * layer.thickness}, **more)]}
        run = lambda tech: next(r for r in st.net('vss', tech=tech)['runs'] if r['layer'] == 'M2')
        a, b = run(None), run(row())
        assert abs(b['thicknessUm'] / a['thicknessUm'] - 2) < 1e-9
        assert abs(b['rmsA'] / b['widthUm'] / b['thicknessUm'] * 1e3 / b['jMaPerUm2']['rms'] - 1) < 1e-6
        assert run(row(sources={'thicknessUm': 'assumed'}))['thicknessUm'] == a['thicknessUm']
        worst = lambda tech: [r for r in overview.overview(st, tech)['rows'] if r['unit'] == unit][0]['jMax']['rms']
        assert worst(row()) <= worst(None)


def test_a_changed_layout_solves_only_what_changed():
    with Bench() as bench:
        waves = bench.path('lc_oscillator', 'waves')
        st = drawn()
        st.load(waves)
        solved(st)
        document = example.layout()
        wide = next(s for s in document['shapes'] if s['layer'] == 'M2' and s['net'] == 'tail' and s['bbox']['min'][0] == -2.0)
        for p in wide['points']:
            p[0] *= 0.5
        wide['bbox']['min'][0], wide['bbox']['max'][0] = -1.0, 1.0
        document['shapes'].insert(0, document['shapes'].pop())            # and other shape numbers
        other = reliability.state_of(Session(document, tech=example.technology()))
        other.load(waves)
        first = overview.overview(other, start=False)
        missing = [n['net'] for n in first['nets'] if n['unit'] not in set(r['unit'] for r in first['rows'])]
        assert missing == ['tail'] and first['recalled'] == first['total'] - 1
        solved(other)
        rows = dict((r['unit'], r) for r in overview.overview(other)['rows'])
        fresh = reliability.State(other.session)
        fresh.load(waves)
        fresh.records = {}
        for unit, name, _, _ in fresh.units():
            a, b = overview.slim(unit, fresh.record(unit), fresh.limit_table()), rows[unit]
            assert abs((a['worstRatio'] or 0) - (b['worstRatio'] or 0)) < 1e-9, name


def test_the_session_of_an_edited_layout_has_the_record_already():
    with Bench() as bench:
        waves = bench.path('lc_oscillator', 'waves')
        base = Session(example.layout(), tech=example.technology())
        st = base.feature('iprobe', reliability.State)
        first = st.load(waves)
        same = st.map
        assert st.load(waves)['coverage'] == first['coverage'] and st.map is same, 'nothing is mapped twice'
        st.net('tail')
        assert st.solutions
        st.load(waves)
        assert st.solutions, 'the same record: the solutions stay'
        document = example.layout()
        wide = next(s for s in document['shapes'] if s['layer'] == 'M2' and s['net'] == 'tail' and s['bbox']['min'][0] == -2.0)
        for p in wide['points']:
            p[0] *= 0.5
        wide['bbox']['min'][0], wide['bbox']['max'][0] = -1.0, 1.0
        edited = base.reindex(document)
        assert edited.change is not None
        other = edited.feature('iprobe', reliability.State)
        assert other.wave is st.wave and other.map is not st.map and other.map.session is edited
        fresh = reliability.State(Session(document, tech=example.technology()))
        fresh.load(waves)
        assert other.map.coverage == fresh.map.coverage
        now, want = other.net('tail'), fresh.net('tail')
        assert now['runs'] == want['runs'] and now['runs'] != st.net('tail')['runs']


def moved(shape, dx, dy=0.0):
    for p in shape['points']:
        p[0] += dx
        p[1] += dy
    for end in ('min', 'max'):
        shape['bbox'][end][0] += dx
        shape['bbox'][end][1] += dy


def test_the_map_of_an_edited_layout_is_the_one_made_from_nothing():
    rng = np.random.RandomState(3)
    with Bench() as bench:
        waves = bench.path('lc_oscillator', 'waves')
        base = Session(example.layout(), tech=example.technology())
        st = base.feature('iprobe', reliability.State)
        st.load(waves)
        for step in range(8):
            document = example.layout()
            shapes = document['shapes']
            for k in rng.randint(0, len(shapes), 1 + step):  # moved, taken away, doubled: wires, cuts and insides of devices
                kind = rng.randint(3)
                if kind == 0:
                    moved(shapes[k], *rng.choice([-1.0, -0.3, 0.3, 2.0], 2))
                elif kind == 1:
                    shapes[k]['layer'] = 'unused'
                else:
                    twin = json.loads(json.dumps(shapes[k]))
                    moved(twin, 0.4)
                    shapes.insert(int(rng.randint(len(shapes))), twin)
            edited = base.reindex(document)
            got = edited.feature('iprobe', reliability.State).map
            assert got.tree is st.map.tree and got._earlier is None, 'the devices are not looked for again'
            want = InstanceMap(edited, st.wave)
            for name in ('rect_region', 'rect_fine', 'rect_solve', 'unit_of', 'c_region', 'c_rect', 'c_comp', 'c_net', 'c_box'):
                assert np.array_equal(getattr(got, name), getattr(want, name)), (step, name)
            for name in ('coverage', 'net_comps', 'fine_names', 'notes', 'reason', 'match', 'injections', 'unmatched', 'lost_terms', 'digest'):
                assert getattr(got, name) == getattr(want, name), (step, name)
            assert [r['wire'] for r in got.regions] == [r['wire'] for r in want.regions]
        document = example.layout()                          # an instance less: nothing is taken for granted
        document['instances'] = [i for i in document['instances'] if not i['hierPath'].endswith('/CD')]
        assert len(document['instances']) < len(example.layout()['instances'])
        got = base.reindex(document).feature('iprobe', reliability.State).map
        assert got.tree is not st.map.tree


def test_pieces_without_coils_and_bodies():
    """``connect.split`` against the same thing done net by net."""
    ix = Session(example.layout(), tech=example.technology()).ix
    rng = np.random.RandomState(5)
    for share in (0.0, 0.01, 0.1, 0.5):
        wire, body = rng.rand(len(ix.R)) < share, rng.rand(len(ix.R)) < share / 2
        got = connect.split(ix, wire, body)
        for label, parents, gone in ((got[0], got[2], wire | body), (got[1], got[3], body)):
            assert (label[gone] == -1).all() and (label[~gone] >= 0).all()
            for c in range(ix.n_comp):
                ids = np.nonzero(ix.comp == c)[0]
                a, b = connect.edges(ix, ids)
                keep = ~(gone[ids][a] | gone[ids][b])
                lab = components(len(ids), a[keep], b[keep])
                live = ~gone[ids]
                pairs = set(zip(lab[live].tolist(), label[ids[live]].tolist()))
                assert len(pairs) == len(set(p[0] for p in pairs)) == len(set(p[1] for p in pairs))
                assert all(parents[p[1]] == c for p in pairs)


def test_one_request_opens_places_and_solves():
    from urllib.request import Request, urlopen
    with Bench() as bench:
        waves, path = bench.path('lc_oscillator', 'waves'), bench.path('EDIT.json')

        def write(document):
            with open(path + '.new', 'w') as handle:
                json.dump(document, handle, separators=(',', ':'))
            os.rename(path + '.new', path)
        httpd = service.make_server(port=0, packs='rcprobe,iprobe')
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def post(route, body):
            request = Request('http://127.0.0.1:%d%s' % (httpd.server_address[1], route), json.dumps(body).encode('utf-8'),
                              {'Content-Type': 'application/json'})
            with urlopen(request, timeout=60) as reply:
                return json.loads(reply.read().decode('utf-8'))
        try:
            write(example.layout())
            layout = {'layoutPath': path, 'tech': example.technology()}
            first = post('/session', layout)['sessionId']
            post('/iprobe/load', {'sessionId': first, 'waveforms': waves})
            document = example.layout()
            moved(next(s for s in document['shapes'] if s['layer'] == 'M2' and s['net'] == 'tail'), 0.5)
            write(document)
            body = {'net': 'tail', 'metric': 'rms', 'row': True, 'session': dict(layout, baseSessionId=first), 'record': {'waveforms': waves}}
            out = post('/iprobe/net', body)
            assert out['sessionId'] != first and out['net'] == 'tail' and out['runs'] and out['row']['unit'] >= 0
            assert out['load']['coverage']['currentRmsFraction'] > 0.99
            change = post('/session', layout)
            assert change['reused'] and change['sessionId'] == out['sessionId'] and change['change']['baseSessionId'] == first
            assert post('/iprobe/net', dict(body, session=layout))['runs'] == out['runs']
            # as long as somebody looks, the next version is ready before it is asked for
            serving, sid = httpd.service, out['sessionId']
            post('/iprobe/net', {'net': 'tail', 'sessionId': sid, 'follow': 'iprobe'})
            moved(next(s for s in document['shapes'] if s['layer'] == 'M2' and s['net'] == 'tail'), 0.25)
            write(document)
            deadline = time.time() + 30
            while serving.index_builds < 3 or 'iprobe' in list(serving.sessions.values())[-1]._earlier:
                assert time.time() < deadline
                time.sleep(0.02)
            now = post('/iprobe/net', dict(body, session=dict(layout, baseSessionId=sid)))
            assert now['sessionId'] not in (first, sid) and serving.index_builds == 3 and now['runs'] != out['runs']
            write('half a file')
            time.sleep(0.5)
            assert post('/follow', {'sessionId': now['sessionId'], 'pack': 'iprobe', 'stop': True})['ok']
            write(example.layout())
            time.sleep(0.6)
            assert serving.index_builds == 3 and not serving.follower.files, 'nobody looks any more'
        finally:
            httpd.shutdown()
            httpd.server_close()


def test_net_with_its_table_row_and_a_second_choice_of_terminals():
    with Bench() as bench:
        st = drawn()
        at = lambda x, y, layer: {'at': {'x': x, 'y': y, 'layer': layer}}
        out = [i for i in range(st.session.layout.n_shapes) if st.session.layout.shape_net[i] == 'outn']
        ends = overview.connected(st, out)['ends']
        good = [{'at': dict(e['at'], layer=e['layer'])} for e in ends[:2]]
        off = [at(9000.0, 9000.0, 'M1'), good[1]]
        try:
            pack.net(st, {'indices': out, 'terminals': off})
            raise AssertionError('a point beside the wiring')
        except ProbeError as error:
            assert error.code == 'RCP-E2002'
        got = pack.net(st, {'indices': out, 'terminals': off, 'orTerminals': good})
        assert got['usedOther'] and got['resistanceOhm'] == pack.net(st, {'indices': out, 'terminals': good})['resistanceOhm']
        st.load(bench.path('lc_oscillator', 'waves'))
        unit = solved(st)['tail']
        row = pack.net(st, {'net': 'tail', 'row': True})['row']
        assert row == [r for r in overview.overview(st)['rows'] if r['unit'] == unit][0]
        assert 'row' not in pack.net(st, {'net': 'tail'})


def test_the_schematic_names_are_shared_by_shape():
    told = {}
    old, reliability.aliases = reliability.aliases, lambda session: type('Names', (), {'set': lambda self, source, rows: told.update({source: rows})})()
    try:
        with Bench() as bench:
            st = drawn()
            st.load(bench.path('lc_oscillator', 'waves'))
        net_of = st.session.layout.shape_net
        by = {}
        for row in told['iprobe']:
            by.setdefault(row['name'], set()).add(net_of[row['shape']])
        assert set(('tail', 'bias', 'BANK<0>/a')) <= set(by) and by['vss'] == {'vss'} and by['outn'] == {'outn'} and by['outp'] == {'outp'}
    finally:
        reliability.aliases = old


def test_load_names_layers_without_data_and_the_job_gets_the_cell_of_the_layout():
    document = example.layout()
    document['shapes'].append(dict(document['shapes'][0], layer='RDL9'))
    with Bench() as bench:
        st = reliability.state_of(Session(document, tech=example.technology()))
        out = pack.load(st, {'waveforms': bench.path('lc_oscillator', 'waves')})
        assert [tuple(r) for r in out['layersLeftOut']] == [('RDL9', 1)] and out['metalsAssumed'] == []
    args = simjob.plan({'netlist': __file__, 'layoutCell': 'OSC'}, '/out', '/work')['args']
    assert args['layout_cell'] == 'OSC' and simjob.plan({'netlist': __file__}, '/out', '/work')['args']['layout_cell'] is None


def test_places_and_report():
    via = lambda net, x, layer, ratio, cuts=1: {'net': net, 'type': 'via', 'layer': layer, 'cuts': cuts, 'ratio': ratio, 'at': {'x': x, 'y': 0.0}}
    got = overview.places([via('a', 10.0, 'V5', 0.9), via('a', 10.2, 'V4', 0.8), via('b', 10.1, 'V4', 0.7), via('a', 11.9, 'V3', 0.6),
                           via('a', 12.3, 'V3', 0.5), dict(via('a', 9.0, 'M3', 0.4), type='run')])
    assert [(p['net'], p['ratio'], p['layers'], p['arrays'], p['segments']) for p in got] == [
        ('a', 0.9, ['V5', 'V4', 'V3', 'M3'], 3, 1), ('b', 0.7, ['V4'], 1, 0), ('a', 0.5, ['V3'], 1, 0)]
    with Bench() as bench:
        st = drawn()
        st.load(bench.path('lc_oscillator', 'waves'))
        solved(st)
        html = st.export('html')
        worst = st.table(wait=True)['summary']['worstRatio']
        assert '>%.0f %%<' % (100 * worst) in html and '%.3f' % worst not in html and '1 cuts' not in html and 'cut arrays on' in html
        spots = overview.overview(st)['hotspots']
        for k, p in enumerate(spots):
            assert not any(q['net'] == p['net'] and abs(q['at']['x'] - p['at']['x']) + abs(q['at']['y'] - p['at']['y']) < 1.4 for q in spots[:k])


def test_the_reason_of_a_failure_is_found_in_the_log():
    why = simjob.reason_of
    assert why(["ERROR (DB-320001): Failed to check out the 'Design Framework' license.", 'Contact customer support for assistance.']) \
        == "Failed to check out the 'Design Framework' license."
    assert why(['licence server: port@host', "\\e *Error* eval: undefined function - foo", 'exiting']) == 'eval: undefined function - foo'
    assert why(['reading x', 'sh: spectre: command not found']) == 'sh: spectre: command not found'
    assert why(['spectre completes with 0 errors, 2 warnings']) is None and why([]) is None
    assert why(['ERROR: first', 'WARNING: could not open the display', 'FATAL (X-1): the last one']) == 'the last one'


def test_a_failure_without_an_error_line_says_what_ran_last():
    folder = tempfile.mkdtemp(prefix='iprobe-ui-')
    try:
        os.mkdir(os.path.join(folder, 'run'))
        with open(os.path.join(folder, 'run', 'simulator.log'), 'w') as handle:
            handle.write('Reading the netlist\nInitial transient solution\n----\n\n')
        job = simjob.SimJob.__new__(simjob.SimJob)
        job.stage, job.workdir, job.error = 'simulate', folder, None
        job._fail = lambda code, message: setattr(job, 'error', {'code': code, 'message': message}) or 'error'
        assert job._explain('Spectre failed (exit code 9)') == 'error'
        assert job.error['message'] == 'the simulator stopped after: Initial transient solution' and 'exit code 9' in job.error['detail']
    finally:
        shutil.rmtree(folder)


def test_environment_check_names_the_simulator():
    with Bench() as bench:
        by = dict((i['check'], i) for i in simjob.doctor_items())
        assert by['spectre']['status'] == by['virtuoso']['status'] == 'ok' and by['spectre']['found'] == bench.path('tools', 'spectre')
        assert by['simulation runs']['found'].startswith(bench.path('runs'))
        script = bench.path('env.sh')
        with open(script, 'w') as handle:
            handle.write('export PATH=%s:$PATH\n' % bench.path('tools'))
        os.environ.update(IPROBE_SPECTRE='spectre', IPROBE_VIRTUOSO='no-such-tool', IPROBE_ENV_SCRIPT=script)
        by = dict((i['check'], i) for i in simjob.doctor_items())
        assert by['spectre']['status'] == 'ok' and script in by['spectre']['found']
        assert by['virtuoso']['status'] == 'warn' and 'no-such-tool is not found' in by['virtuoso']['found'] and 'IPROBE_VIRTUOSO' in by['virtuoso']['impact']
        os.environ['IPROBE_CONFIG'] = bench.path('none.json')
        assert simjob.doctor_items()[0]['status'] == 'warn'
        from probecore import packs
        assert packs.load_pack('iprobe').doctor_items is simjob.doctor_items


def test_a_request_says_what_it_is_doing():
    with Bench() as bench:
        st = drawn()
        seen = []
        look = lambda: seen.append(progress.read('t1')) or 0
        old = reliability.NetMesh, reliability.NetSolution
        reliability.NetMesh = lambda *a, **k: look() or old[0](*a, **k)
        reliability.NetSolution = lambda *a, **k: look() or old[1](*a, **k)
        try:
            with progress.on('t1'):
                st.load(bench.path('lc_oscillator', 'waves'))
                look()
                st.net('vss')
                overview.heatmap(st, 'rms')
                look()
        finally:
            reliability.NetMesh, reliability.NetSolution = old
        assert [r['stage'] for r in seen[:3]] == ['map', 'mesh', 'solve'] and seen[0]['state'] == 'running' and 'fraction' not in seen[1]
        assert set(r['stage'] for r in seen[3:]) == set(['colour']) and 0.0 < seen[-1]['fraction'] <= 1.0, 'nets solved on the way do not hide it'
        assert progress.read('t1')['state'] == 'done' and progress.read('nobody') == {'state': 'unknown'}
        progress.stage('nothing listens')                    # outside a task it does nothing
        assert progress.read('t1')['stage'] == 'colour'
    assert progress.remaining(10.0, 0.5) == 10.0 and progress.remaining(10.0, 0.5, 4.0) == 6.0, 'a long last piece does not push the end away'
    assert progress.remaining(10.0, 0.05) is None and progress.remaining(0.2, 0.5) is None and progress.remaining(9.0, 1.0) is None
    assert progress.remaining(10.0, 0.5, 9.0) is None


def test_the_table_reports_work_not_counts_and_can_be_stopped():
    variants._ROWS.clear()                                   # results other tests left would leave nothing to solve
    reliability._TABLES.clear()
    with Bench() as bench:
        st = drawn()
        st.load(bench.path('lc_oscillator', 'waves'))
        sizes = sorted(u[3] + reliability.NET_COST for u in st.units())
        gate, inside, record = threading.Event(), threading.Event(), st.record

        def slow(unit, cancelled=None):
            if len(st.records) == 2:
                inside.set()
                gate.wait(20)
            return record(unit, cancelled)
        st.record = slow
        assert overview.overview(st)['progress']['stage'] == 'nets'
        assert inside.wait(20)
        now = overview.overview(st)['progress']
        assert now['done'] == 2 and now['total'] == len(sizes) and abs(now['fraction'] - sum(sizes[:2]) / float(sum(sizes))) < 1e-3
        assert 'etaS' not in now and now['detail'], 'too early to tell'
        st.job.started -= 100.0
        st.job.share, st.job.moved = 0.25, st.job.started + 100.0
        assert 'etaS' not in overview.overview(st)['progress'], 'much larger nets are to come: nobody knows'
        st.job.alike = True
        assert abs(overview.overview(st)['progress']['etaS'] - 300.0) < 3.0
        st.job.cancel()
        gate.set()
        st.stop()
        got = overview.overview(st, start=False)
        assert not got['complete'] and 2 <= got['done'] < got['total'] and 'progress' not in got
        solved(st)


def test_time_left_of_a_simulation_comes_from_its_log():
    folder = tempfile.mkdtemp(prefix='iprobe-ui-')
    try:
        os.makedirs(os.path.join(folder, 'run'))
        job = simjob.SimJob.__new__(simjob.SimJob)
        job.state, job.stage, job.workdir, job.usual, job._said, job._seen, job.message = 'running', 'simulate', folder, {}, [], [], 'transient to 2e-08 s'
        assert 'licence' in job._doing() and job._left() is None
        log = os.path.join(folder, 'run', 'simulator.log')
        with open(log, 'w') as handle:
            handle.write('Reading file: deck.scs\n')
        assert job._doing().startswith('reading the circuit')
        line = '    tran: time = 1 ns  (%s), step = 4 ps  (20 m%%)\n'
        for text, want in (('250 m%', 0.0025), ('12.5 %', 0.125), ('100 %', 1.0)):
            assert abs(simjob._fraction([(line % text).rstrip()]) - want) < 1e-9
        assert simjob._fraction(['noise: freq = 1 (50 %)', 'done']) is None
        t = time.time()
        job._seen = [(t - 8.0, 0.1), (t - 6.0, 0.2), (t - 4.0, 0.3), (t - 1.0, 0.45)]
        assert abs(job._left() - (7.0 / 0.35 * 0.55 - 1.0)) < 0.3 and job._doing() == 'transient of 20 ns'
        job.usual = {'convert': 2.0, 'map': 1.0}
        assert abs(job._left() - (7.0 / 0.35 * 0.55 + 2.0)) < 0.3
        job._seen = [(t - 9.0, 0.1), (t - 8.0, 0.2), (t - 7.0, 0.3), (t - 1.0, 0.4)]
        assert job._left() is None, 'much slower of late'
        job._seen = [(t - 60.0, 0.1), (t - 58.0, 0.2), (t - 56.0, 0.3)]
        assert job._left() is None, 'it has hardly moved for a minute: no number'
        job.stage, job.message, job.usual = 'netlist', 'netlisting L/C', {'netlist': 17.4}
        assert job._doing() == 'netlisting L/C, 17 s the last time' and job._left() is None
    finally:
        shutil.rmtree(folder)


def test_a_run_remembers_how_long_its_steps_took():
    with Bench('0.4') as bench:
        body = {'tb': 'MYLIB/TB_OSC', 'cdsLib': bench.path('cds.lib'), 'stop': '30n'}
        first = simjob.start(body, drawn().load)
        assert not first.usual and finish(first)['state'] == 'done'
        again = simjob.start(body)
        assert set(again.usual) == set(('netlist', 'simulate', 'convert', 'map')) and all(v >= 0 for v in again.usual.values())
        assert again.to_dict()['stages'][1].get('usualSeconds') == (again.usual['simulate'] or None)
        assert finish(again)['state'] == 'done'
        other = simjob.start(dict(body, stop='60n'))
        assert not other.usual and other.to_dict()['signature'] != again.to_dict()['signature'], 'other settings take another time'
        other.cancel()
        finish(other)


def _close(a, b, where=''):
    """Equal JSON values, numbers to rounding (interpreters add in another order)."""
    if isinstance(a, dict) and isinstance(b, dict):
        assert set(a) == set(b), where
        for k in a:
            _close(a[k], b[k], '%s/%s' % (where, k))
    elif isinstance(a, list) and isinstance(b, list):
        assert len(a) == len(b), where
        for k, (x, y) in enumerate(zip(a, b)):
            _close(x, y, '%s/%d' % (where, k))
    elif isinstance(a, float) or isinstance(b, float):
        assert abs(a - b) <= 1e-5 * max(abs(a), abs(b)) + 1e-12, '%s: %r, %r' % (where, a, b)
    else:
        assert a == b, '%s: %r, %r' % (where, a, b)


def _json(*path):
    with open(os.path.join(*path)) as handle:
        return json.load(handle)


def test_the_example_of_the_viewer_menu_is_what_the_sources_give():
    plugin = paths.plugin_dir('iprobe')
    shipped = os.path.join(plugin, 'examples')
    row, = _json(plugin, 'vl3d-extension.json')['examples']
    assert row['layout'] == 'examples/oscillator.json' and row['mode'] == 'iprobe'
    script = os.path.join(plugin, 'tests', 'make_example.py')
    if not os.path.isfile(script):
        return                                                           # an installed plugin without its tests
    spec = importlib.util.spec_from_file_location('iprobe_example', script)
    made = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(made)
    folder = tempfile.mkdtemp(prefix='iprobe-ui-')
    try:
        made.write(folder)
        for name in ('oscillator.json', 'oscillator.tech.json', os.path.join('oscillator.waves', 'waveforms.json')):
            _close(_json(folder, name), _json(shipped, name), name)
        a, b = (waveforms.load(os.path.join(f, 'oscillator.waves')).data for f in (folder, shipped))
        assert np.allclose(a, b, rtol=1e-3, atol=1e-7)
    finally:
        shutil.rmtree(folder)


def test_a_record_beside_the_layout_is_offered():
    shipped = os.path.join(paths.plugin_dir('iprobe'), 'examples')
    found = simjob.describe(os.path.join(shipped, 'oscillator.json'))['beside']
    assert found == {'path': os.path.join(shipped, 'oscillator.waves'), 'label': 'EXAMPLE_TB/oscillator'}
    folder = tempfile.mkdtemp(prefix='iprobe-ui-')
    try:
        layout = os.path.join(folder, 'layout.json.gz')
        assert simjob.waveforms_beside(layout) is None and simjob.waveforms_beside(None) is None
        os.mkdir(os.path.join(folder, 'waveforms'))
        assert simjob.waveforms_beside(layout) is None, 'nothing in it that can be read'
        shutil.rmtree(os.path.join(folder, 'waveforms'))
        shutil.copytree(os.path.join(shipped, 'oscillator.waves'), os.path.join(folder, 'waveforms'))
        assert simjob.waveforms_beside(layout)['path'].endswith('waveforms')
        shutil.copytree(os.path.join(shipped, 'oscillator.waves'), os.path.join(folder, 'layout.waves'))
        assert simjob.waveforms_beside(layout)['path'].endswith('layout.waves'), 'the one with the name of the layout first'
        assert simjob.waveforms_beside(os.path.join(folder, 'other.json')) is None, 'currents of another layout'
        assert 'beside' not in simjob.describe(None)
        # the viewer works on a copy of a file that was loaded by its path: what lies beside the original counts
        copy = os.path.join(folder, 'data', 'EXAMPLE__OSCILLATOR__layout.json')
        assert 'beside' not in simjob.describe(copy) and simjob.describe(copy, layout)['beside']['path'].endswith('layout.waves')
        assert 'beside' not in simjob.describe(copy, os.path.join(folder, 'gone', 'layout.json'))
        assert simjob.waveforms_beside(os.path.join(folder, 'layout.gds'))['path'].endswith('layout.waves')
    finally:
        shutil.rmtree(folder)


def test_the_demo_is_a_layout_the_viewer_opens_with_its_currents():
    from iprobe.cli import main
    folder = tempfile.mkdtemp(prefix='iprobe-ui-')
    try:
        assert main(['demo', folder, '--drawn']) == 0
        for name in ('layout.json', 'clock_buffer.json'):
            doc = _json(folder, name)
            for key in ('layers', 'shapes', 'pins', 'instances', 'connections'):
                assert isinstance(doc[key], list), (name, key)
            assert all(l['zTopUm'] > l['zBottomUm'] and not l['approximate'] for l in doc['layers']), name
        assert simjob.waveforms_beside(os.path.join(folder, 'layout.json'))
        state = reliability.State(Session(os.path.join(folder, 'layout.json'), tech=os.path.join(folder, 'tech.json')))
        load = state.load(os.path.join(folder, 'waveforms'))
        assert load['coverage']['currentRmsFraction'] > 0.99
    finally:
        shutil.rmtree(folder)
    assert isinstance(synthetic.demo_oscillator()[0]['connections'], list)


def test_a_map_of_the_wrong_kind_is_refused_and_an_empty_one_too():
    from iprobe import example_buffer
    from iprobe.map import load_user_map
    folder = tempfile.mkdtemp(prefix='iprobe-ui-')
    try:
        for name, text, want in (('buffer.ixf', example_buffer.layout()[1], 'LVS cross reference'), ('empty.txt', '# nothing yet\n', 'no pair of names')):
            path = os.path.join(folder, name)
            with open(path, 'w') as handle:
                handle.write(text)
            try:
                load_user_map(path)
            except ProbeError as error:
                assert error.code == 'IPR-E1002' and want in error.message, error.message
            else:
                raise AssertionError(name)
    finally:
        shutil.rmtree(folder)


def test_peaks_between_the_samples_are_reported_and_more_samples_can_be_asked_for():
    wave = waveforms.load(os.path.join(paths.plugin_dir('iprobe'), 'examples', 'oscillator.waves'))
    peaks = wave.summary()['peaks']
    assert peaks['missed'] < 0.1, 'enough samples in the example'
    row = max(wave.terminals, key=lambda t: t['peakA'])
    header = json.loads(json.dumps(wave.header))
    header['terminals'][wave.terminals.index(row)]['peakA'] = 2 * row['peakA']
    got = waveforms.Waveforms(header, wave.data).peaks()
    assert abs(got['missed'] - 0.5) < 0.05 and got['rows'] >= 1
    assert synthetic.demo_oscillator()[2].peaks() == {'rows': 0, 'missed': 0.0}
    body = {'netlist': NETLIST, 'periods': 20}
    assert 'per_period' not in simjob.plan(body, '/out', '/work')['args']
    args = simjob.plan(dict(body, samples=512), '/out', '/work')['args']
    assert (args['per_period'], args['max_points']) == (512, 10240)
    assert simjob.plan(dict(body, samples=2048, periods=1000), '/out', '/work')['args']['max_points'] == simjob.MOST_POINTS
    refused('samples per period', dict(body, samples=3))


def test_a_record_that_fits_nothing_is_not_a_pass():
    from iprobe.cli import main
    folder = tempfile.mkdtemp(prefix='iprobe-ui-')
    try:
        main(['demo', folder])
        wave = waveforms.load(os.path.join(folder, 'waveforms'))
        other = waveforms.build([('X%d' % k, t['terminal'], 'n%d' % k, wave.data[t['index']]) for k, t in enumerate(wave.terminals)], [], dt=wave.dt)
        waveforms.save(other, os.path.join(folder, 'other'))
        where = [os.path.join(folder, n) for n in ('layout.json', 'tech.json')]
        assert main(['table', where[0], '--tech', where[1], '--waveforms', os.path.join(folder, 'other')]) == 1
        report = os.path.join(folder, 'report.html')
        assert main(['export', where[0], '--tech', where[1], '--waveforms', os.path.join(folder, 'other'), '-o', report]) == 0
        with open(report) as handle:
            text = handle.read()
        assert 'No net could be judged' in text and '<b class="ok">0</b>' not in text
        assert main(['table', where[0], '--tech', where[1], '--waveforms', os.path.join(folder, 'waveforms')]) == 0
    finally:
        shutil.rmtree(folder)


def test_a_task_that_ended_has_done_all_of_it_and_a_gap_is_an_error():
    st = drawn()
    st.load(os.path.join(paths.plugin_dir('iprobe'), 'examples', 'oscillator.waves'))
    st.table(wait=True)

    def task(name, fn):
        with progress.on(name):
            fn()
        return progress.read(name)
    for name, fn in (('colour', lambda: overview.heatmap(st)), ('html', lambda: st.export('html')), ('one', lambda: st.net('outn')),
                     ('counted', lambda: (progress.stage('nets'), progress.count(3, 7)))):
        got = task(name, fn)
        assert got['state'] == 'done' and got.get('done') == got.get('total'), (name, got)
    try:
        with progress.on('broken'):
            progress.stage('colour')
            progress.count(3, 7)
            raise ValueError('half way')
    except ValueError:
        got = progress.read('broken')
    assert (got['state'], got['done'], got['total']) == ('failed', 3, 7)
    # the pass over the nets is ended while a report waits for it: no report with holes
    fresh = drawn()
    fresh.load(st.wave)
    unit = fresh.units()[0][0]
    fresh.records.pop(unit, None)
    record = fresh.record
    fresh.record = lambda u, cancelled: (cancelled.__self__.cancel(), record(u))[1]
    for fn in (lambda: fresh.export('json'), lambda: fresh.table(wait=True)):
        fresh.records.clear()
        try:
            fn()
        except ProbeError as error:
            assert error.code == 'IPR-E4009' and 'still to solve' in error.message
        else:
            raise AssertionError('a table with holes was given out')
    fresh.record = record
    assert all(r['state'] == 'done' for r in fresh.table(wait=True)['rows'])


def test_layers_are_named_as_in_the_layout_for_the_other_plugins():
    from iprobe.names import layer_names
    tech = json.loads(json.dumps(example.technology()).replace('"M6"', '"TOP"').replace('"V5"', '"VT"'))
    tech['aliases'] = {'M6': 'TOP', 'V5': 'VT'}
    waves = os.path.join(paths.plugin_dir('iprobe'), 'examples', 'oscillator.waves')
    st = reliability.State(Session(example.layout(), tech=tech))
    st.load(waves)
    assert layer_names(st.session) == {'M6': 'TOP', 'V5': 'VT'}
    plain = drawn()
    plain.load(waves)
    assert layer_names(plain.session) == {}
    ours, usual = overview.excitation(st)['terminals'], overview.excitation(plain)['terminals']
    assert [(t['id'], t.get('at')) for t in ours] == [(t['id'], t.get('at')) for t in usual]
    ends = [t for t in ours if t['role'] == 'through']
    assert len(ends) >= 2 and set(t['at']['layer'] for t in ends) == set(['M6'])
    assert set(t['at']['layer'] for t in ours if 'at' in t) <= set(st.session.layout.shape_layer)
