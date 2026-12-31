"""Testbench -> netlist -> transient with every terminal current -> `vl3d.waveforms.v1`."""
from __future__ import print_function

import json
import os
import re
import shutil
import tempfile
import time

from . import cadence, deck, netlist, rawfile, waveforms
from .design import Hierarchy
from .netlist import NetlistError, evaluate
from .rawfile import ResultError
from .tools import ToolError, Tools
from .waveforms import WaveformError

ERRORS = (NetlistError, ResultError, ToolError, WaveformError)


class SimulationError(ToolError):
    pass


def seconds(text):
    """'50n', '50ns', 5e-8 -> seconds (or hertz: any number with an SI suffix)."""
    if text is None or isinstance(text, (int, float)):
        return text
    value = evaluate(re.sub(r'(?<=[\dTGMkmunpf.])(s|Hz|hz)$', '', str(text).strip()))
    if value is None:
        raise NetlistError('"%s" is not a number with an optional SI suffix' % text)
    return value


def parse_window(text):
    """'auto', 'periods:10', 'tail', 'tail:20n', 'full' -> (mode, periods, span)."""
    mode, _, value = (text or 'auto').partition(':')
    if mode not in ('auto', 'tail', 'periods', 'full'):
        raise NetlistError('--window is auto, periods:N, tail[:TIME] or full, not "%s"' % text)
    if mode in ('auto', 'periods'):
        if value and not value.isdigit() or value and int(value) < 1:
            raise NetlistError('the number of periods must be a positive integer, not "%s"' % value)
        return mode, int(value) if value else 10, None
    return mode, 10, seconds(value) if value else None


def _read(path):
    try:
        with open(path, errors='replace') as fh:
            return fh.read()
    except (OSError, IOError):
        return ''


def _report_failure(text):
    """The first error messages of a simulator log, as one line."""
    lines = text.split('\n')
    found = []
    for i, line in enumerate(lines):
        if re.match(r'\s*(ERROR|FATAL|Internal error)\b', line):
            message = line.strip()
            for more in lines[i + 1:i + 3]:            # messages continue on indented lines
                if not more.strip() or re.match(r'\s*(ERROR|WARNING|FATAL|Notice)\b', more):
                    break
                message += ' ' + more.strip()
            if message not in found:
                found.append(message)
    return '; '.join(found[:4]) or 'see the end of the log'


def simulate(tools, folder, timeout=None, options=()):
    """Run deck.scs in `folder`; returns the raw file. A crash of the simulator itself is retried once."""
    raw, log = os.path.join(folder, 'result.raw'), os.path.join(folder, 'simulator.log')
    console = os.path.join(folder, 'simulator.out')
    arguments = ['-64', 'deck.scs'] + list(options or ['+mt=1']) + [
        '-format', 'nutbin', '-raw', 'result.raw', '+log', 'simulator.log']
    env = {'MKL_DEBUG_CPU_TYPE': '5'}                  # old math libraries crash on some newer processors
    code, text = 0, ''
    for _ in (1, 2):
        for path in (raw, log):
            if os.path.exists(path):
                os.remove(path)
        code = tools.run('spectre', arguments, folder, console, timeout, env)
        text = _read(log)
        if 'completes with 0 errors' in text and os.path.isfile(raw):
            return raw
        if not ('Segmentation' in text or code < 0 or code == 134):
            break
    if not text:
        raise SimulationError('the simulator did not start (exit code %d): %s'
                              % (code, ' '.join(_read(console).split())[-300:]))
    raise SimulationError('the simulation failed (exit code %d): %s. Log: %s' % (code, _report_failure(text), log))


def convert(netlist_file, result, out, dut=None, subckts=None, nodes=None, window='auto', max_points=4000,
            per_period=128, include_dirs=(), design_files=(), device_cells=(), hierarchy_cells=(), source=None,
            library=None, notes=(), max_devices=200000, circuit=None, layout_cell=None):
    """An existing result plus its netlist -> waveform file. Needs no simulator."""
    if circuit is None:
        design = netlist.parse(netlist_file, include_dirs, design_files)
        target = Hierarchy(design, device_cells, hierarchy_cells, max_devices).dut(dut, layout_cell)
    else:
        design, target = circuit
    tran = rawfile.read_transient(result)
    mode, periods, span = parse_window(window)
    info = {'simulator': 'spectre', 'analysis': 'tran', 'netlist': os.path.basename(netlist_file),
            'stopS': float(tran.time[-1])}
    info.update(source or {})
    header, matrix = waveforms.build(target, tran, rawfile.read_subckts(subckts), rawfile.read_nodes(nodes), mode,
                                     periods, max_points, per_period, span, info, library, notes)
    problems = waveforms.validate(header, matrix)
    if problems:
        raise WaveformError('the waveform file would not be valid: ' + '; '.join(problems))
    store = waveforms.write_npz if out.endswith('.npz') else waveforms.write
    return header, matrix, store(out, header, matrix)


def summary(header, size=None):
    """The numbers a person wants to see after a run."""
    k = header['kirchhoff']
    out = {'dut': header['dut'], 'terminals': len(header['terminals']), 'ports': len(header['ports']),
           'devices': len(set(t['instance'] for t in header['terminals'])),
           'points': header['time']['count'], 'window': header['window'], 'missing': len(header['missing']),
           'kirchhoff': dict((n, k[n]) for n in ('nets', 'checked', 'medianResidual', 'p95Residual', 'maxResidual')),
           'violations': len(k['violations'])}
    if size is not None:
        out['bytes'] = size
    return out


def _library_of(path, cell):
    """The library of a cell from the netlister's comments ("// Library name: ..", "// Cell name: ..")."""
    m = re.search(r'(?m)^// Library name: (\S+)\n// Cell name: %s$' % re.escape(cell), _read(path))
    return m.group(1) if m else None


def _netlist_testbench(tools, tb, workdir, cds_lib, test, corner, notes):
    """Netlist a cellview. Returns (netlist file, source.testbench, set-up variables, corner's model files)."""
    made = cadence.netlist(tools, tb, workdir, cds_lib, test, corner)
    bench = {'library': made['library'], 'cell': made['cell'], 'view': made['view']}
    if made['test']:
        bench['test'] = made['test']
        if test is None and len(made['tests']) > 1:
            notes.append('the testbench has %d enabled tests (%s); used %s'
                         % (len(made['tests']), ', '.join(made['tests'][:6]), made['test']))
    values, models = dict(made['variables']), []
    enabled = [c['name'] for c in made['corners'] if c['enabled']]
    if corner is None and enabled:
        notes.append('nominal set-up; the testbench also has the corners ' + ', '.join(enabled[:12]))
    if corner:
        bench['corner'] = corner
        values.update(made['corner']['variables'])
        for path, section in made['corner']['models']:
            path = os.path.expandvars(path)
            if not os.path.isfile(path):
                raise ToolError('the model file of corner %s does not exist: %s' % (corner, path))
            models.append((path, section))
    if 'temperature' in values:
        values['temp'] = values.pop('temperature')
    return made['netlist'], bench, values, models


def _apply_setup(design, variables, values):
    """Give the netlist's variables the values of the testbench set-up; the caller's own values win."""
    for name, value in values.items():
        if name in variables or not value or name != 'temp' and name not in design.top.params:
            continue
        if len(value.split()) > 1 or ':' in value or ',' in value:
            raise NetlistError('%s is swept in the testbench (%s); choose one value with --var %s=VALUE'
                               % (name, value, name))
        variables[name] = value


def run(out, tb=None, netlist_file=None, dut=None, stop=None, window='auto', cds_lib=None, workdir=None, test=None,
        corner=None, variables=None, models=(), drop_models=False, maxstep=None, errpreset=None, f0=None, keep=None,
        kick=None, method=None, max_points=4000, per_period=128, include_dirs=(), design_files=(), device_cells=(),
        hierarchy_cells=(), max_devices=200000, tools=None, simulator_options=(), timeout=None, keep_raw=False,
        dry_run=False, min_free_gb=5.0, progress=None, layout_cell=None):
    """The whole path. Give `tb` ('lib/cell[/view]', with `cds_lib`) or `netlist_file`. Returns a summary dict."""
    say = progress or (lambda message: None)
    if (tb is None) == (netlist_file is None):
        raise NetlistError('give either a testbench cellview or a netlist file')
    mode, periods, _ = parse_window(window)            # a bad option must not cost a simulation
    tools = tools or Tools()
    temporary = workdir is None
    workdir = os.path.abspath(workdir or tempfile.mkdtemp(prefix='iprobe-'))
    if not os.path.isdir(workdir):
        os.makedirs(workdir)
    free = shutil.disk_usage(workdir).free / 1e9
    if free < min_free_gb:
        raise ToolError('only %.1f GB free at %s, %.1f GB are required' % (free, workdir, min_free_gb))
    marks = [time.time()]
    times, notes, source, variables = {}, [], {}, dict(variables or {})
    models, corner_models, values = list(models), [], {}

    def lap(name):
        marks.append(time.time())
        times[name] = round(marks[-1] - marks[-2], 3)

    if tb is not None:
        say('netlisting %s' % tb)
        netlist_file, source['testbench'], values, corner_models = _netlist_testbench(
            tools, tb, workdir, cds_lib, test, corner, notes)
        lap('netlistS')
    if not os.path.isfile(netlist_file):
        raise NetlistError('there is no netlist %s' % netlist_file)

    design = netlist.parse(netlist_file, include_dirs, design_files)
    if design.missing_files:
        raise NetlistError('files included by the netlist were not found: ' + ', '.join(design.missing_files[:6]))
    if corner_models and not drop_models:             # a corner's section replaces the same file of the test
        models += corner_models
        drop_models = [m[0] for m in corner_models]
        replaced = [s or '-' for f, s in design.libraries if any(os.path.samefile(f, m) for m in drop_models)]
        notes.append('corner %s: %s%s' % (corner, ', '.join('%s section %s' % (os.path.basename(f), s or '-')
                                                            for f, s in corner_models),
                     ' instead of the sections %s of the test' % ', '.join(replaced) if replaced else ''))
    if not design.libraries and not models and any('corners' in n for n in notes):
        raise NetlistError('the test names no model files of its own, its corners do. Choose one with --corner')
    known = dict(design.top.params)
    _apply_setup(design, variables, values)
    design.top.params.update((name, str(value)) for name, value in variables.items())
    unset = sorted(n for n, v in design.top.params.items() if not v.strip('" '))
    if unset:
        raise NetlistError('design variables without a value: %s. Set them with --var NAME=VALUE' % ', '.join(unset))
    target = Hierarchy(design, device_cells, hierarchy_cells, max_devices).dut(dut, layout_cell)
    say('DUT %s (%s): %d devices, %d pins' % (target.instance or '(top level)', target.cell or '-',
                                              len(target.devices), len(target.ports)))
    tran = deck.plan_tran(design, seconds(stop), seconds(maxstep), errpreset, seconds(f0), seconds(keep), kick,
                          method, periods=periods if mode in ('auto', 'periods') else 3)
    notes.extend(tran.notes)
    folder = os.path.join(workdir, 'run')
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    os.makedirs(folder)
    deck.write(design, target, tran, folder, variables, known, models, drop_models)
    lap('prepareS')
    plan = {'stopS': tran.stop, 'savedFromS': tran.output_start, 'settings': tran.params,
            'settingsFrom': tran.source, 'startPulse': list(tran.kick[:2]) if tran.kick else None}
    if dry_run:
        return {'dut': {'instance': target.instance, 'cell': target.cell}, 'devices': len(target.devices),
                'ports': len(target.ports), 'transient': plan, 'notes': notes, 'workdir': workdir}

    say('transient to %.4g s' % tran.stop)
    raw = simulate(tools, folder, timeout, simulator_options)
    lap('simulateS')
    raw_bytes = os.path.getsize(raw)
    source['stopS'] = tran.stop
    source['settings'] = dict((k, tran.params[k]) for k in ('maxstep', 'errpreset', 'method') if k in tran.params)
    say('converting %.1f MB' % (raw_bytes / 1e6))
    header, _, size = convert(netlist_file, raw, out, None, os.path.join(folder, 'subckts.txt'),
                              os.path.join(folder, 'nodes.txt'), window, max_points, per_period, source=source,
                              library=_library_of(netlist_file, target.cell), notes=notes, circuit=(design, target))
    problems = waveforms.validate(*waveforms.read(out))
    if problems:
        raise WaveformError('the file as written does not pass the check (%s); the raw result is kept in %s'
                            % ('; '.join(problems), folder))
    if not keep_raw:
        os.remove(raw)
    lap('convertS')
    times['totalS'] = round(marks[-1] - marks[0], 3)
    result = summary(header, size)
    result.update(transient=plan, timing=times, rawBytes=raw_bytes, output=os.path.abspath(out), notes=notes,
                  workdir=workdir)
    if temporary and not keep_raw:
        shutil.rmtree(workdir)
        result['workdir'] = None
    else:
        with open(os.path.join(workdir, 'summary.json'), 'w') as fh:
            json.dump(result, fh, indent=1)
            fh.write('\n')
    return result
