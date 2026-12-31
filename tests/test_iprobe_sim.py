"""iprobe.sim: netlist reading, the simulation deck, results, windows and the waveform file.

No simulator is needed: tests/data/iprobe holds a small result of examples/iprobe/lc_oscillator_tb.scs.
"""
import json
import os
import shutil
import stat
import sys
import tempfile

import numpy as np

from iprobe.sim import cadence, deck, netlist, pipeline, rawfile, waveforms
from iprobe.sim import window as W
from iprobe.sim.__main__ import main
from iprobe.sim.design import Hierarchy
from iprobe.sim.netlist import NetlistError, evaluate
from iprobe.sim.tools import ToolError, Tools

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE = os.path.join(HERE, 'examples', 'iprobe', 'lc_oscillator_tb.scs')
DATA = os.path.join(HERE, 'tests', 'data', 'iprobe')
RAW, SUBCKTS, NODES = (os.path.join(DATA, n) for n in ('lc_oscillator.txt', 'subckts.txt', 'nodes.txt'))


for _name in ('CONFIG', 'SPECTRE', 'VIRTUOSO', 'ENV_SCRIPT', 'WRAPPER', 'DISPLAY'):
    os.environ.pop('IPROBE_' + _name, None)            # the machine's own set-up must not decide a test


class _Folder(object):
    def __enter__(self):
        self.path = tempfile.mkdtemp(prefix='iprobe-test-')
        return self.path

    def __exit__(self, *_):
        shutil.rmtree(self.path)


def _design(text, name='tb.scs', **files):
    with _Folder() as folder:
        for key, value in files.items():
            with open(os.path.join(folder, key + '.scs'), 'w') as fh:
                fh.write(value)
        path = os.path.join(folder, name)
        with open(path, 'w') as fh:
            fh.write(text)
        return netlist.parse(path)


def _raises(kind, text, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except kind as error:
        assert text in str(error), '%r is not in %r' % (text, str(error))
        return
    raise AssertionError('%s was not raised' % kind.__name__)


CIRCUIT = r'''simulator lang=spectre
global 0 vdd!
parameters k=2 wide=3u \
    cl=1p
// a comment with ( and "
V1 (vdd! 0) vsource dc=1  // trailing
X1 in out\<1\> 0 0 amp gain=k
subckt amp a y\<1\> vss sub
parameters gain=1
  M\<0\> (y\<1\> a n1
+    sub) nch w=1u l=0.1u m=gain*2
  R1 (n1 vss) resistor r=1k
  C1 (y\<1\> vdd!) capacitor c=1p m=2
  XI (a n1) inner m = 3
  if (gain > 1) {
    R2 (a vss) resistor r=1
  } else {
    R2 (a vss) resistor r=2
  }
ends amp
subckt inner p q
  D1 (p q) dio
ends inner
sw sweep param=k values=[1 2] {
  t2 tran stop=1n
}
tran tran stop=(10n+cl) errpreset=moderate
opt options save=all temp=27 pwr=all
save *:oppoint
'''


def test_netlist_nets_multipliers_and_blocks():
    d = _design(CIRCUIT)
    assert [i.name for i in d.top.instances] == ['V1', 'X1'] and d.globals == ['0', 'vdd!']
    dut = Hierarchy(d).dut()
    assert (dut.instance, dut.cell, dut.ports) == ('X1', 'amp', ['a', 'y<1>', 'vss', 'sub'])
    rows = dict((x.path, x) for x in dut.devices)
    assert sorted(rows) == ['C1', 'M<0>', 'R1', 'R2', 'XI/D1']
    m = rows['M<0>']
    assert m.nets == ['y<1>', 'a', 'n1', 'sub'] and m.flat == ['out<1>', 'in', 'X1.n1', '0'] and m.multiplier == 4
    assert rows['C1'].nets == ['y<1>', 'vdd!'] and rows['C1'].multiplier == 2
    assert rows['XI/D1'].nets == ['a', 'n1'] and rows['XI/D1'].multiplier == 3 and rows['R2'].conditional
    assert dut.tied['0'] == ['vss', 'sub']             # joined by the testbench only
    assert [a.type for a in d.analyses if a.type != 'options'] == ['sweep', 'tran']


def test_numbers():
    assert abs(evaluate('2*w+0.5u', {'w': '1u'}) - 2.5e-6) < 1e-18
    assert evaluate('floor(3.7)') == 3 and evaluate('1e-3') == 1e-3 and evaluate('4.7k') == 4700
    assert evaluate('x') is None and evaluate('a?b:c') is None and evaluate('x', {'x': 'x+1'}) is None
    assert pipeline.seconds('50ns') == pipeline.seconds('50n') and abs(pipeline.seconds('5GHz') - 5e9) < 1
    _raises(NetlistError, 'not a number', pipeline.seconds, 'soon')


def test_spice_section_and_library_detection():
    d = _design('* title\nsimulator lang=spice\n.param vv=1\n.include "cells.scs"\n.include "models.scs"\n'
                'V1 vdd 0 1\nXtop in out vdd 0 cell m=2\n.tran 1p 5n\n.end\n',
                cells='simulator lang=spice\n.subckt cell a y vdd vss\nM1 y a vss vss nch w=1u\n+ l=1u\nR1 y vdd 10k\n'
                      '.ends\n', models='.model nch nmos level=1\n')
    dut = Hierarchy(d).dut()
    assert [(x.path, x.master, x.nets) for x in dut.devices] == [
        ('m1', 'nch', ['y', 'a', 'vss', 'vss']), ('r1', 'resistor', ['y', 'vdd'])]
    assert dut.devices[0].multiplier == 2
    assert len(d.libraries) == 1 and len(d.files) == 2
    assert deck.plan_tran(d).stop == 5e-9


def test_passive_model_files_are_libraries():
    """Coil models come as plain subcircuits of R, L and C: the coil is one device, not its equivalent circuit."""
    text = ('simulator lang=spectre\ninclude "coil.scs"\ninclude "block.scs"\nI1 (a b) block\n')
    coil = ('simulator lang=spectre insensitive=yes\nparameters dr=0\nsubckt coil_rf (1 2)\nparameters r=60u\n'
            'ls (1 3) inductor l=max(r*1e-3, 1p)\nrs (3 2) resistor r=1+dr\nends coil_rf\n')
    block = ('simulator lang=spectre\nsubckt block x y\nL1 (x y) coil_rf r=50u\nM1 (x y 0 0) nfet w=1u\nends block\n')
    d = _design(text, coil=coil, block=block)
    assert [(x.path, x.master) for x in Hierarchy(d).dut('I1').devices] == [('L1', 'coil_rf'), ('M1', 'nfet')]
    assert len(d.libraries) == 1 and len(d.files) == 2


def test_dut_choice():
    two = 'simulator lang=spectre\nsubckt a p\nR1 (p 0) resistor r=1\nends a\nI1 (x) a\nI2 (y) a\n'
    d = _design(two)
    _raises(NetlistError, '--dut', Hierarchy(d).dut)
    assert Hierarchy(d).dut('I2').instance == 'I2'
    _raises(NetlistError, 'no instance "I9"', Hierarchy(d).dut, 'I9')
    nested = _design('simulator lang=spectre\nsubckt core_2 p\nR1 (p 0) resistor r=1\nends core_2\n'
                     'subckt corex p\nR1 (p 0) resistor r=1\nR2 (p 0) resistor r=1\nends corex\n'
                     'subckt wrap p\nIA (p) core_2\nIB (p) corex\nends wrap\nI1 (x) wrap\nI2 (y) corex\n')
    tree = Hierarchy(nested)
    assert tree.dut(layout_cell='CORE').instance == 'I1/IA' and tree.dut(layout_cell='corex').instance == 'I2'
    _raises(NetlistError, 'several instances of a,', Hierarchy(d).dut, layout_cell='a')
    whole = Hierarchy(d).dut('.')
    assert [x.path for x in whole.devices] == ['I1/R1', 'I2/R1'] and not whole.ports
    assert Hierarchy(d, device_cells=['a']).dut('.').devices[0].path == 'I1'
    _raises(NetlistError, 'no DUT', Hierarchy(_design('simulator lang=spectre\nR1 (a 0) resistor r=1\n')).dut)
    loop = _design('simulator lang=spectre\nsubckt a p\nI (p) a\nR (p 0) resistor\nends a\nI1 (x) a\n')
    _raises(NetlistError, 'contains itself', Hierarchy(loop).dut)


def test_deck_leaves_the_users_files_alone():
    with _Folder() as folder:
        with open(EXAMPLE) as fh:
            before = fh.read()
        d = netlist.parse(EXAMPLE)
        dut = Hierarchy(d).dut()
        tran = deck.plan_tran(d)
        assert tran.source == 'testbench' and tran.params['maxstep'] == '5p' and tran.kick is None
        deck.write(d, dut, tran, folder, {'ibias': '2m', 'extra': '1'}, dict(d.top.params))
        text = open(os.path.join(folder, 'deck.scs')).read()
        copy = open(os.path.join(folder, 'design.scs')).read()
        assert open(EXAMPLE).read() == before
        assert 'save X0:currents' in text and 'save X0.BANK\\<1\\>.CP:currents' in text
        assert 'parameters extra=1' in text and '\nparameters vdd=1.2 ibias=2m\n' in copy
        assert '// iprobe: tran tran' in copy and '// iprobe: save outp outn' in copy
        assert os.path.join(HERE, 'examples', 'iprobe', 'generic_models.scs') in copy
        deck.write(d, dut, tran, folder, models=[('/m/other.scs', 'ss')], drop_models=True)
        assert 'include "/m/other.scs" section=ss' in open(os.path.join(folder, 'deck.scs')).read()
        assert '// iprobe: include' in open(os.path.join(folder, 'design.scs')).read()


def test_transient_plan():
    d = _design(CIRCUIT)
    assert abs(deck.plan_tran(d).stop - 1.0001e-8) < 1e-15 or deck.plan_tran(d).stop > 9e-9
    hb = 'simulator lang=spectre\nparameters f=5G\nhb (p n) hb fundfreqs=[(f)] oscic=lin\n%s'
    t = deck.plan_tran(_design(hb % ''))
    assert t.params['method'] == 'gear2only' and t.params['errpreset'] == 'conservative'
    assert t.f0_hint == 5e9 and t.params['maxstep'] == '1e-11' and t.kick[:2] == ('p', 'n') and t.stop == 5e-8
    assert abs(t.output_start - (5e-8 - 1.2e-8)) < 1e-15
    assert deck.plan_tran(_design(hb % 'ic p=1 n=0\n')).kick is None
    slow = _design('simulator lang=spectre\nV1 (a 0) vsource type=sine freq=1K ampl=1\n')
    assert 'V1 (0.001 s)' in deck.plan_tran(slow).notes[0] and not deck.plan_tran(slow, stop=2e-3).notes
    clock = _design('simulator lang=spectre\nV1 (a 0) vsource type=pulse period=4n val1=1\n')
    assert abs(deck.plan_tran(clock, periods=8).output_start - 1.6e-8) < 1e-15     # 8.5 periods, not 40 %
    long = _design('simulator lang=spectre\nt tran stop=1u noisefmax=10G method=gear2\n')
    t = deck.plan_tran(long)
    assert t.stop == 5e-8 and 'stopped' in t.notes[0] and t.params == {'method': 'gear2', 'errpreset': 'moderate'}
    assert deck.plan_tran(long, stop=2e-6).stop == 2e-6


def _nutmeg(path, names, data, order='>f8', points=None):
    with open(path, 'wb') as fh:
        fh.write(b'Title: t\nPlotname: DC\nFlags: real\nNo. Variables: 1\nNo. Points: 1\n'
                 b'Variables:\t0\tv\tV\nBinary:\n')
        fh.write(np.zeros(1).astype(order).tobytes())
        fh.write(('Plotname: Transient\nFlags: real\nNo. Variables: %d\nNo. Points: %d\nVariables:\n'
                  % (len(names), points or len(data))).encode())
        for i, n in enumerate(names):
            fh.write(('\t%d\t%s\tV\n' % (i, n)).encode())
        fh.write(b'Binary:\n' + np.asarray(data).astype(order).tobytes())


def test_result_readers():
    with _Folder() as folder:
        path = os.path.join(folder, 'r.raw')
        data = np.array([[0, 1.0, 2], [1e-12, 3, 4], [3e-12, 5, 6]])
        for order in ('<f8', '>f8'):
            _nutmeg(path, ['time', 'a', 'M:d'], data, order)
            t = rawfile.read_transient(path)
            assert t.names == ['a', 'M:d'] and np.array_equal(np.asarray(t.values), data[:, 1:])
        _nutmeg(path, ['time', 'a', 'M:d'], data, points=9)
        _raises(rawfile.ResultError, 'did not finish', rawfile.read_transient, path)
        with open(path, 'w') as fh:
            fh.write('Title: t\nPlotname: Transient\nFlags: real\nNo. Variables: 2\nNo. Points: 2\nVariables:\n'
                     ' 0 time s\n 1 a V\nValues:\n 0 0.0\n 1.5\n 1 1e-12\n 2.5\n')
        assert rawfile.read_transient(path).values[:, 0].tolist() == [1.5, 2.5]
        with open(path, 'w') as fh:
            fh.write('HEADER\n"x" "y"\nTYPE\nSWEEP\n"time" "sweep"\nTRACE\n"X\\<1\\>:1" "I"\n"a" "V"\nVALUE\n'
                     '"time" 0\n"X\\<1\\>:1" 1e-3\n"a" 1\n"time" 1e-12\n"X\\<1\\>:1" 2e-3\n"a" 2\nEND\n')
        t = rawfile.read_transient(path)
        assert t.names == ['X<1>:1', 'a'] and t.values[1].tolist() == [2e-3, 2]
        with open(path, 'w') as fh:
            fh.write('something else')
        _raises(rawfile.ResultError, 'unknown result format', rawfile.read_transient, path)


def _steps(n, seed=1):
    return np.cumsum(np.random.RandomState(seed).uniform(0.7, 1.4, n)) * 5e-12


def test_period_and_window():
    t, f = _steps(3000), 5.1e9
    fast = 0.5 + np.sin(2 * np.pi * f * t) + 0.4 * np.sin(6 * np.pi * f * t + 1)
    half = np.sign(np.sin(np.pi * f * t + 0.1)) + 0.1 * np.sin(np.pi * f * t)
    win = W.choose(t, np.array([fast]), ['a'], periods=8)
    assert abs(win.period * f - 1) < 1e-4 and win.periods == 8 and win.count == 1024 and win.steady['steady']
    assert abs(win.times[-1] + win.dt - t[-1]) < 1e-15
    win = W.choose(t, np.array([fast, half]), ['a', 'b'])  # a divider: the common period is the longer one
    assert abs(win.period * f / 2 - 1) < 1e-3
    grow = fast * np.exp((t - t[-1]) / 8e-9)
    win = W.choose(t, np.array([grow]), ['a'])
    assert win.period and not win.steady['steady'] and 'NOT settled' in win.note
    step = np.where(t > t[1500], 1.0, 0.0) * (1 - np.exp(-np.maximum(t - t[1500], 0) / 1e-9))
    win = W.choose(t, np.array([step]), ['a'], max_points=500)
    assert win.period is None and win.mode == 'tail' and win.count == 500
    assert W.choose(t, np.array([fast]), ['a'], 'tail', span=1e-9).period is None
    assert W.choose(t, np.zeros((0, 3000)), [], 'full').t0 == t[0]


def test_resampling_is_accurate_and_keeps_sums():
    t, f = _steps(2000), 5e9
    target = np.linspace(t[5], t[-5], 3000)
    r = W.Resampler(t, target)
    x = np.stack([np.sin(2 * np.pi * f * t), np.cos(2 * np.pi * f * t)], axis=1)
    x = np.concatenate([x, -x.sum(axis=1, keepdims=True)], axis=1)
    y = r(x[r.lo:r.hi])
    assert np.abs(y.sum(axis=1)).max() < 1e-12
    assert np.sqrt(np.mean((y[:, 0] - np.sin(2 * np.pi * f * target)) ** 2)) < 2e-3
    edge = np.array([0, 1, 2, 3, 3.001, 4, 5, 6.0])
    r = W.Resampler(edge, np.linspace(0, 6, 601))
    y = r((edge > 3).astype(float)[:, None][r.lo:r.hi])
    assert y.min() > -1e-9 and y.max() < 1 + 1e-9      # no overshoot next to an edge


def _convert(out, **kw):
    return pipeline.convert(EXAMPLE, RAW, out, subckts=SUBCKTS, nodes=NODES, **kw)


def test_sample_result_to_waveforms():
    with _Folder() as folder:
        out = os.path.join(folder, 'waves')
        header, matrix, size = _convert(out, window='periods:4')
        again, data = waveforms.read(out)
        assert again == json.loads(json.dumps(header)) and np.array_equal(data, matrix)
        assert waveforms.validate(again, data) == [] and size > matrix.nbytes
        assert header['window']['mode'] == 'periods' and 5e9 < header['window']['f0Hz'] < 1e10
        assert len(header['ports']) == 6 and not header['missing']
        assert header['dut'] == {'instance': 'X0', 'cell': 'oscillator', 'library': '', 'tiedPins': [['vdd', 'en']]} \
            or 'tiedPins' not in header['dut']
        k = header['kirchhoff']
        assert k['checked'] >= 12 and k['maxResidual'] < 1e-3 and not k['violations']
        rows = dict(((e['instance'], e['terminal']), e) for e in header['terminals'])
        mirror = rows['MIR/MOUT', 'd']
        assert mirror['net'] == 'tail'
        assert mirror['device'] == {'master': 'nmos_generic', 'kind': 'mos', 'multiplier': 4}
        assert 3e-3 < mirror['avgA'] < 6e-3            # the tail current flows into the drain
        tank = rows['TANK/LP', '1']
        assert abs(tank['avgA']) < 0.3 * tank['rmsA'] and tank['net'] == 'outp'
        cap = rows['BANK<1>/CP', 'top']                # a process subcircuit is one device
        assert cap['device']['kind'] == 'cap' and cap['device']['multiplier'] == 2
        assert abs(cap['avgA']) < 1e-3 * cap['rmsA']
        assert rows['BANK<1>/CP', '0 (implicit)']['net'] == '0'
        ports = dict((p['name'], p) for p in header['ports'])
        assert ports['vdd']['avgA'] > 3e-3 and ports['vss']['avgA'] < -3e-3   # into the DUT, out of the DUT


def test_npz_and_command_line():
    with _Folder() as folder:
        out = os.path.join(folder, 'w.npz')
        stdout, sys.stdout = sys.stdout, open(os.devnull, 'w')
        try:
            assert main(['convert', '--netlist', EXAMPLE, '--raw', RAW, '--subckts', SUBCKTS, '--nodes', NODES,
                         '-o', out, '--window', 'periods:3']) == 0
            assert main(['check', out, '--nets', '3']) == 0
            assert main(['inspect', '--netlist', EXAMPLE]) == 0
        finally:
            sys.stdout.close()
            sys.stdout = stdout
        header, matrix = waveforms.read(out)
        assert header['window']['periods'] == 3 and matrix.shape[1] == 384
        header['terminals'][0]['rmsA'] *= 2
        assert any('rmsA' in p for p in waveforms.validate(header, matrix))


def test_without_the_info_files_and_with_lost_signals():
    with _Folder() as folder:
        header, _, _ = pipeline.convert(EXAMPLE, RAW, os.path.join(folder, 'a'))
        assert not header['missing'] and not header['kirchhoff']['violations']
        d = netlist.parse(EXAMPLE)
        dut = Hierarchy(d).dut()
        tran = rawfile.read_transient(RAW)
        keep = [i for i, n in enumerate(tran.names) if not n.startswith('X0.GM.M1:')]
        tran.names, tran.values = [tran.names[i] for i in keep], tran.values[:, keep]
        header, matrix = waveforms.build(dut, tran, rawfile.read_subckts(SUBCKTS), rawfile.read_nodes(NODES))
        assert header['missing'] == [{'instance': 'GM/M1', 'reason': 'the simulator returned no terminal current'}]
        assert any(s['net'] == 'outp' and 'no saved current' in s['reason'] for s in header['kirchhoff']['skipped'])
        other = Hierarchy(_design(CIRCUIT)).dut()
        _raises(waveforms.WaveformError, 'none of the', waveforms.build, other, rawfile.read_transient(RAW))


def test_a_wrong_connection_shows_as_a_violation():
    d = netlist.parse(EXAMPLE)
    dut = Hierarchy(d).dut()
    device = next(x for x in dut.devices if x.path == 'GM/M1')
    device.nets[0], device.nets[1] = device.nets[1], device.nets[0]
    header, _ = waveforms.build(dut, rawfile.read_transient(RAW), rawfile.read_subckts(SUBCKTS),
                                rawfile.read_nodes(NODES))
    assert set(v['net'] for v in header['kirchhoff']['violations']) == {'outp', 'outn'}


SETUP = '''<?xml version="1.0"?>
<setupdb version="6">maestro
 <active>Active Setup
  <corners>
   <corner enabled="0">_default</corner>
   <corner enabled="1">hot
    <vars><var>temperature<value>125</value></var><var enabled="0">vdd<value>9</value></var></vars>
    <models><model enabled="1">x<modelfile>/m/x.scs</modelfile><modelsection>"a"</modelsection></model></models>
    <modelgroupname>"SLOW"</modelgroupname>
   </corner>
  </corners>
  <modelgroups><modelgroup>SLOW
   <models><model enabled="1">p<modelfile>/m/p.scs</modelfile><modelsection>"ss"</modelsection></model>
           <model enabled="0">q<modelfile>/m/q.scs</modelfile></model></models>
  </modelgroup></modelgroups>
  <vars><var>vdd<value>1.1</value></var><var>w<value>1u 2u</value></var></vars>
 </active>
</setupdb>'''


def test_corners_of_a_testbench():
    with _Folder() as folder:
        path = os.path.join(folder, 'maestro.sdb')
        with open(path, 'w') as fh:
            fh.write(SETUP)
        assert cadence.read_setup(path) == ({'vdd': '1.1', 'w': '1u 2u'}, [
            {'name': 'hot', 'enabled': True, 'variables': {'temperature': '125'},
             'models': [('/m/x.scs', 'a'), ('/m/p.scs', 'ss')]}])
        assert cadence.read_setup(path + 'x') == ({}, [])
        # global variables are declared in the netlist of a test but have no value there
        d = _design('simulator lang=spectre\nparameters vdd k=2\nX1 (a) c\nsubckt c p\nR1 (p 0) resistor r=1\nends c\n')
        assert d.top.params == {'vdd': '', 'k': '2'}
        given = {}
        pipeline._apply_setup(d, given, {'vdd': '1.1', 'other': '3', 'temp': '55'})
        assert given == {'vdd': '1.1', 'temp': '55'}
        d.top.params['w'] = ''
        _raises(NetlistError, '--var w=', pipeline._apply_setup, d, {}, {'w': '1u 2u'})
        # a corner's section replaces the same file of the test and leaves the others
        d = netlist.parse(EXAMPLE)
        models = os.path.join(HERE, 'examples', 'iprobe', 'generic_models.scs')
        deck.copy_design(d, folder, [models])
        assert '// iprobe: include' in open(os.path.join(folder, 'design.scs')).read()
        deck.copy_design(d, folder, [EXAMPLE])
        assert '// iprobe: include' not in open(os.path.join(folder, 'design.scs')).read()


FAKE = '''#!%s
import os, shutil, sys
if os.environ.get('FAKE_FAIL'):
    open('simulator.log', 'w').write("    ERROR (SFE-23): \\"x.scs\\" 3: The instance `M1' is referencing an undefined\\n"
                                     "        model or subcircuit, `nch'.\\n\\nspectre terminated prematurely\\n")
    sys.exit(1)
shutil.copy(%r, 'result.raw'); shutil.copy(%r, 'subckts.txt'); shutil.copy(%r, 'nodes.txt')
open('simulator.log', 'w').write('spectre completes with 0 errors, 0 warnings, and 0 notices.\\n')
'''


def test_the_whole_run_with_a_stand_in_simulator():
    with _Folder() as folder:
        fake = os.path.join(folder, 'fake')
        with open(fake, 'w') as fh:
            fh.write(FAKE % (sys.executable, RAW, SUBCKTS, NODES))
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
        work, out = os.path.join(folder, 'work'), os.path.join(folder, 'out')
        result = pipeline.run(out, netlist_file=EXAMPLE, workdir=work, window='periods:4', tools=Tools(spectre=fake),
                              min_free_gb=0)
        assert result['terminals'] > 50 and result['violations'] == 0 and result['timing']['totalS'] > 0
        assert not os.path.exists(os.path.join(work, 'run', 'result.raw'))   # converted, checked, removed
        assert os.path.isfile(os.path.join(work, 'summary.json'))
        plan = pipeline.run(out, netlist_file=EXAMPLE, workdir=work, dry_run=True, tools=Tools(spectre='none-such'),
                            min_free_gb=0)
        assert plan['devices'] == 19
        _raises(ToolError, 'IPROBE_SPECTRE', pipeline.run, out, netlist_file=EXAMPLE, workdir=work,
                tools=Tools(spectre='none-such'), min_free_gb=0)
        failing = Tools(spectre=fake)
        failing.settings['env'] = {'FAKE_FAIL': '1'}
        _raises(pipeline.SimulationError, "undefined model or subcircuit, `nch'", pipeline.run, out,
                netlist_file=EXAMPLE, workdir=work, tools=failing, min_free_gb=0)
        _raises(ToolError, '--cds-lib', pipeline.run, out, tb='lib/cell', workdir=work, tools=failing, min_free_gb=0)
        _raises(ToolError, 'library/cell', pipeline.run, out, tb='cell', workdir=work, tools=failing, min_free_gb=0)
        _raises(NetlistError, '--window', pipeline.run, out, netlist_file=EXAMPLE, window='some', workdir=work)


def test_the_current_engine_reads_what_is_written():
    from iprobe import waveforms as reader
    with _Folder() as folder:
        for out in (os.path.join(folder, 'dir'), os.path.join(folder, 'one.npz')):
            header, _, _ = _convert(out, window='periods:3')
            wave = reader.load(out)
            assert wave.header['matrix']['shape'] == header['matrix']['shape']
