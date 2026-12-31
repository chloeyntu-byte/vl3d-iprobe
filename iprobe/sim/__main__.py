"""Terminal currents of a circuit from its testbench: run | convert | inspect | check."""
from __future__ import print_function

import argparse
import json
import sys

from . import netlist, pipeline, waveforms
from .design import Hierarchy
from .tools import Tools


def _pair(text):
    name, sep, value = text.partition('=')
    if not sep or not name or not value:
        raise argparse.ArgumentTypeError('expected NAME=VALUE, got "%s"' % text)
    return name, value


def _model(text):
    path, _, section = text.rpartition(':')
    return (path, section) if path else (section, None)


def _kick(text):
    parts = text.split(',')
    if len(parts) not in (2, 4):
        raise argparse.ArgumentTypeError('expected NODE,NODE[,AMPERES,SECONDS]')
    amps = pipeline.seconds(parts[2]) if len(parts) == 4 else 1e-3
    width = pipeline.seconds(parts[3]) if len(parts) == 4 else 5e-11
    return parts[0], parts[1], amps, width


def _circuit(p):
    p.add_argument('--dut', help='instance of the testbench that is the layout top ("I0", "X1/X2"); "." takes the '
                                 'whole netlist. Default: the only candidate, or the clearly largest one')
    p.add_argument('--layout-cell', metavar='CELL', help='top cell of the layout: its instance in the testbench, at any '
                                                         'level, is the DUT')
    p.add_argument('--include-dir', action='append', default=[], metavar='DIR')
    p.add_argument('--design-file', action='append', default=[], metavar='TEXT',
                   help='an included file whose path contains TEXT is part of the design, not a model library')
    p.add_argument('--device-cell', action='append', default=[], metavar='PATTERN',
                   help='design cells to treat as one device (their pin currents are saved, not the inside)')
    p.add_argument('--hierarchy-cell', action='append', default=[], metavar='PATTERN',
                   help='inline subcircuits of the design to enter instead')
    p.add_argument('--max-devices', type=int, default=200000)


def _window(p):
    p.add_argument('--window', default='auto', help='auto (default: 10 periods, else the tail), periods:N, '
                                                    'tail[:TIME], full')
    p.add_argument('--max-points', type=int, default=4000)
    p.add_argument('--points-per-period', type=int, default=128)


def parser():
    top = argparse.ArgumentParser(prog='python -m iprobe.sim', description=__doc__)
    sub = top.add_subparsers(dest='command')
    p = sub.add_parser('run', help='simulate a testbench and write the waveform file')
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument('--tb', metavar='LIB/CELL[/VIEW]', help='schematic, config or maestro view')
    where.add_argument('--netlist', metavar='FILE', help='your own Spectre netlist with sources and models')
    _circuit(p)
    _window(p)
    p.add_argument('--stop', help='transient length, e.g. 50n (default: the testbench\'s, at most 50n)')
    p.add_argument('--keep', help='length of the saved tail (default: 40 %% of the stop time, at most 60 periods)')
    p.add_argument('--maxstep')
    p.add_argument('--errpreset', choices=['liberal', 'moderate', 'conservative'])
    p.add_argument('--method', help='integration method, e.g. gear2only (default: the testbench\'s)')
    p.add_argument('--f0', help='expected frequency; sets maxstep when nothing else does')
    p.add_argument('--kick', type=_kick, metavar='A,B[,AMPS,SECONDS]', help='current pulse that starts an oscillator')
    p.add_argument('--var', type=_pair, action='append', default=[], metavar='NAME=VALUE')
    p.add_argument('--model', type=_model, action='append', default=[], metavar='FILE[:SECTION]')
    p.add_argument('--drop-models', action='store_true', help='ignore the model files the netlist names')
    p.add_argument('--cds-lib', metavar='FILE')
    p.add_argument('--test', help='test of a maestro view (default: the first enabled one with a transient)')
    p.add_argument('--corner', help='corner of a maestro view: its variables and model files are applied')
    p.add_argument('--workdir', metavar='DIR', help='keep the netlist, deck and log here')
    p.add_argument('--keep-raw', action='store_true')
    p.add_argument('--dry-run', action='store_true', help='write the deck, do not simulate')
    p.add_argument('--spectre')
    p.add_argument('--virtuoso')
    p.add_argument('--env-script')
    p.add_argument('--wrapper', help='command in front of tool runs; {resource} is "spectre" or "virtuoso"')
    p.add_argument('--display')
    p.add_argument('--simulator-option', action='append', default=[], metavar='OPT', help='e.g. +aps, +mt=4')
    p.add_argument('--timeout', type=float, metavar='SECONDS')
    p.add_argument('-o', '--out', required=True, metavar='DIR|FILE.npz')
    p = sub.add_parser('convert', help='waveform file from an existing result (no simulator needed)')
    p.add_argument('--netlist', required=True)
    p.add_argument('--raw', required=True, help='Nutmeg raw file or PSF ASCII transient')
    p.add_argument('--subckts', help='output of "info what=subckts"')
    p.add_argument('--nodes', help='output of "info what=nodes"')
    _circuit(p)
    _window(p)
    p.add_argument('-o', '--out', required=True, metavar='DIR|FILE.npz')
    p = sub.add_parser('inspect', help='what the netlist holds: DUT candidates, analyses, model files')
    p.add_argument('--netlist', required=True)
    _circuit(p)
    p = sub.add_parser('check', help='validate a waveform file and print its summary')
    p.add_argument('path')
    p.add_argument('--nets', type=int, default=0, metavar='N', help='also list the N largest nets')
    return top


def _nets(header, count):
    rows = {}
    for e in header['terminals']:
        rows.setdefault(e['net'], []).append(e)
    out = []
    for net, items in rows.items():
        big = max(items, key=lambda e: e['rmsA'])
        out.append({'net': net, 'terminals': len(items), 'largest': '%s:%s' % (big['instance'], big['terminal']),
                    'avgA': big['avgA'], 'rmsA': big['rmsA'], 'peakA': big['peakA']})
    return sorted(out, key=lambda r: -r['rmsA'])[:count]


def _run(args):
    tools = Tools(spectre=args.spectre, virtuoso=args.virtuoso, envScript=args.env_script, wrapper=args.wrapper,
                  display=args.display)
    return pipeline.run(
        args.out, tb=args.tb, netlist_file=args.netlist, dut=args.dut, stop=args.stop, window=args.window,
        cds_lib=args.cds_lib, workdir=args.workdir, test=args.test, corner=args.corner, variables=dict(args.var),
        models=args.model, drop_models=args.drop_models, maxstep=args.maxstep, errpreset=args.errpreset, f0=args.f0,
        keep=args.keep, kick=args.kick, method=args.method, max_points=args.max_points,
        per_period=args.points_per_period,
        include_dirs=args.include_dir, design_files=args.design_file, device_cells=args.device_cell,
        hierarchy_cells=args.hierarchy_cell, max_devices=args.max_devices, tools=tools,
        simulator_options=args.simulator_option, timeout=args.timeout, keep_raw=args.keep_raw, dry_run=args.dry_run,
        layout_cell=args.layout_cell, progress=lambda text: print('iprobe.sim: ' + text, file=sys.stderr))


def _convert(args):
    header, _, size = pipeline.convert(
        args.netlist, args.raw, args.out, args.dut, args.subckts, args.nodes, args.window, args.max_points,
        args.points_per_period, args.include_dir, args.design_file, args.device_cell, args.hierarchy_cell,
        max_devices=args.max_devices, layout_cell=args.layout_cell)
    return pipeline.summary(header, size)


def _inspect(args):
    design = netlist.parse(args.netlist, args.include_dir, args.design_file)
    tree = Hierarchy(design, args.device_cell, args.hierarchy_cell, args.max_devices)
    return {'dutCandidates': [{'instance': i, 'cell': c, 'devices': n} for i, c, n in tree.candidates()],
            'analyses': [{'name': a.name, 'type': a.type} for a in design.analyses
                         if a.type not in ('info', 'options')],
            'variables': design.top.params, 'globals': design.globals,
            'modelFiles': [{'file': f, 'section': s} for f, s in design.libraries],
            'missingFiles': design.missing_files}


def _check(args):
    header, matrix = waveforms.read(args.path)
    result = pipeline.summary(header)
    result['problems'] = waveforms.validate(header, matrix)
    if args.nets:
        result['largestNets'] = _nets(header, args.nets)
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    if not args.command:
        parser().print_help()
        return 2
    try:
        result = {'run': _run, 'convert': _convert, 'inspect': _inspect, 'check': _check}[args.command](args)
    except pipeline.ERRORS as error:
        print('iprobe.sim: ' + str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=1))
    return 1 if result.get('problems') else 0


if __name__ == '__main__':
    sys.exit(main())
