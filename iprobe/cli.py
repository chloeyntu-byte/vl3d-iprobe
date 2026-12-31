"""``python -m iprobe net | table | export | map | demo | serve | doctor``."""
from __future__ import division, print_function

import argparse
import io
import json
import os
import sys

from probecore.cliutil import watched
from probecore.errors import ProbeError
from probecore.jsonutil import plain

from .names import layers_left_out


def _json_arg(value):
    if value is None:
        return None
    if os.path.isfile(value):
        with io.open(value, encoding='utf-8') as handle:
            return json.load(handle)
    return json.loads(value)


def _common(p, waves=True):
    p.add_argument('layout', help='schema-v2 layout JSON (.json or .json.gz)')
    p.add_argument('--tech', help='technology file or layer profile')
    p.add_argument('--labels', help='text labels JSON')
    p.add_argument('--options', help='session options (JSON text or file)')
    p.add_argument('--limits', help='limits: a vl3d.tech.v1 document or any JSON with layers[].limits')
    p.add_argument('--waveforms', required=waves, help='vl3d.waveforms.v1 folder, header or .npz')
    p.add_argument('--map', help='user map (JSON or two-column table)')
    p.add_argument('--lvs', action='append', help='LVS instance cross reference (repeatable)')


def _probe(args):
    from . import api
    probe = api.open_probe(args.layout, tech=args.tech, waveforms=args.waveforms, user_map=args.map, lvs=args.lvs,
                          labels=args.labels, options=_json_arg(args.options), limits=_json_arg(args.limits))
    if probe.loaded:
        ix = probe.state.session.ix
        probe.loaded['layersLeftOut'] = layers_left_out(probe.state.session)
        probe.loaded['metalsAssumed'] = [l.name for l in ix.layers if l.kind == 'metal' and l.assumed]
    return probe


def _write(text, path):
    if path:
        with io.open(path, 'w', encoding='utf-8') as handle:
            handle.write(text)
    else:
        sys.stdout.write(text if text.endswith('\n') else text + '\n')


def _pct(v):
    return '-' if v is None else '%.1f%%' % (100 * v)


def print_coverage(loaded):
    c, u = loaded['coverage'], loaded['map']['unmatched']
    print('placed %s of the simulated rms current; devices %d/%d, nets %d/%d'
          % (_pct(c['currentRmsFraction']), c['instancesMatched'], c['instances'], c['netsMatched'], c['nets']))
    if loaded.get('metalsAssumed'):
        print('  textbook values for %s: the technology says nothing about these names (thickness and conductivity decide '
              'every density; see "probecore tech suggest-map")' % ', '.join(loaded['metalsAssumed'][:12]))
    if loaded.get('layersLeftOut'):
        print('  no technology data, left out: %s  (markers are fine here; wiring needs a layer map, see "probecore tech '
              'suggest-map")' % ', '.join('%s (%d)' % (n, k) for n, k in loaded['layersLeftOut'][:12]))
    for r in u['schematic'][:8]:
        print('  not placed  %-32s %8.3g mA  %s' % (r['instance'], r['rmsA'] * 1e3, r['reason']))
    for r in u['terminals'][:8]:
        print('  no contact  %-32s %8.3g mA  %s' % (r['instance'] + ':' + r['net'], r['rmsA'] * 1e3, r['reason']))


def cmd_net(args):
    probe = _probe(args)
    terminals = None
    if args.a and args.b:
        terminals = [{'id': 'a', 'spec': {'pin': args.a}}, {'id': 'b', 'spec': {'pin': args.b}}]
    res = probe.net(args.net, metric=args.metric, time_s=args.time, terminals=terminals)
    if args.json:
        _write(json.dumps(res), args.output)
        return 0
    if probe.loaded:
        print_coverage(probe.loaded)
    print('%s  metric %s%s  %d runs, %d via groups, imbalance %s, %.3f s'
          % (res['net'], res['metric'], ' at %.6g s' % res['time']['timeS'] if 'time' in res else '', res['runCount'],
             res['mesh']['viaGroups'], _pct(res['imbalance']['fraction']), res['timing']['wallSeconds']
             if 'timing' in res else 0.0))
    print('%-8s %9s %9s %10s %10s %10s %9s  %s' % ('layer', 'w um', 'l um', 'avg mA', 'rms mA', 'peak mA', 'mA/um2', 'ratio'))
    for r in res['runs'][:args.top]:
        key = res['limitMetric']
        ratio = r['ratio'][key]
        print('%-8s %9.3g %9.3g %10.4g %10.4g %10.4g %9.3g  %s'
              % (r['layer'], r['widthUm'], r['lengthUm'], r['avgA'] * 1e3, r['rmsA'] * 1e3, r['peakA'] * 1e3,
                 r['jMaPerUm2'][key] or 0.0, '-' if ratio is None else '%.3f' % ratio))
    for note in res['notes']:
        print('note: ' + note)
    return 0


def cmd_table(args):
    probe = _probe(args)
    res = probe.table(sort=args.sort, filt={'text': args.filter} if args.filter else None)
    if args.json:
        _write(json.dumps(res), args.output)
        return 0
    print_coverage(probe.loaded)
    print('%-36s %7s %5s  %-7s %7s %10s %10s' % ('net', 'ratio', 'by', 'layer', 'w um', 'I mA', 'mA/um2|cut'))
    for r in res['rows'][:args.top]:
        b = (r.get('worst') or {}).get(r.get('worstMetric')) or {}
        print('%-36s %7s %5s  %-7s %7s %10s %10s'
              % (r['net'][-36:], '-' if r.get('worstRatio') is None else '%.3f' % r['worstRatio'], r.get('worstMetric') or '-',
                 b.get('layer', '-'), '%.3g' % b['widthUm'] if 'widthUm' in b else 'via',
                 '%.4g' % (b['currentA'] * 1e3) if b else '-', '%.3g' % b.get('jMaPerUm2', b.get('perCutMa', 0.0)) if b else '-'))
    s = res['summary']
    if s['worstRatio'] is None:
        print('no net could be judged: no simulated current was placed on metal with a limit')
        return 1
    print('%d nets, %d over a limit; limits: %s' % (s['nets'], s['overLimit'], ', '.join(sorted(set(
        r['limitsSource'] for r in res['limits'])))))
    return 0


def cmd_export(args):
    _write(_probe(args).export(args.format), args.output)
    return 0


def cmd_map(args):
    probe = _probe(args)
    _write(json.dumps(plain(probe.map_template() if args.template else probe.loaded['map']), indent=1), args.output)
    return 0


def cmd_demo(args):
    import shutil

    from probecore.paths import plugin_dir
    from . import example_buffer
    source = os.path.join(plugin_dir('iprobe') or '', 'examples')
    names = [('oscillator.json', 'layout.json'), ('oscillator.tech.json', 'tech.json')]
    if not all(os.path.isfile(os.path.join(source, name)) for name, _ in names):
        raise ProbeError('IPR-E1001', 'the example files of the viewer plugin were not found; "probecore plugins" says where it is looked for')
    waves = os.path.join(args.folder, 'waveforms')
    if not os.path.isdir(waves):
        os.makedirs(waves)
    for name, target in names:
        shutil.copyfile(os.path.join(source, name), os.path.join(args.folder, target))
    for name in os.listdir(os.path.join(source, 'oscillator.waves')):
        shutil.copyfile(os.path.join(source, 'oscillator.waves', name), os.path.join(waves, name))
    print('layout.json, tech.json and waveforms/ written: a fictional LC oscillator with the currents of a simulation')
    if args.drawn:
        document, reference = example_buffer.layout()
        for name, text in (('clock_buffer.json', json.dumps(document)), ('clock_buffer.ixf', reference),
                           ('clock_buffer.tech.json', json.dumps(example_buffer.technology(), indent=1))):
            with io.open(os.path.join(args.folder, name), 'w', encoding='utf-8') as handle:
                handle.write(text if isinstance(text, type(u'')) else text.decode('utf-8'))
        print('clock_buffer.json, .tech.json, .ixf written: a driven circuit whose transistors are plain polygons, for '
              'examples/iprobe/clock_buffer_tb.scs (pass the .ixf with --lvs)')
    print('In the viewer: Load, "Local file path", %s; then Analysis > Iprobe and "Load these currents"'
          % os.path.abspath(os.path.join(args.folder, 'layout.json')))
    return 0


def cmd_doctor(args):
    from probecore.doctor import doctor, format_doctor
    report = doctor(port=args.port, viewer=args.viewer, packs=('iprobe',), schema='iprobe.doctor.v1')
    print(json.dumps(report, indent=1) if args.json else format_doctor(report, 'iprobe'))
    return 0 if report['ok'] else 1


def cmd_serve(args):
    from probecore import service
    service.serve(port=args.port, packs='iprobe')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='iprobe', description='Simulated currents and current density on a layout.')
    sub = parser.add_subparsers(dest='command')
    p = sub.add_parser('net', help='currents and densities of one net')
    _common(p, waves=False)
    p.add_argument('--net', required=True)
    p.add_argument('--metric', default='rms', choices=['avg', 'rms', 'peak'])
    p.add_argument('--time', type=float, help='instantaneous currents at this time (s)')
    p.add_argument('--a', help='without waveforms: pin where 1 A enters')
    p.add_argument('--b', help='without waveforms: pin where it leaves')
    p.add_argument('--top', type=int, default=20)
    p.add_argument('--json', action='store_true')
    p.add_argument('-o', '--output')
    p.set_defaults(fn=cmd_net)
    p = sub.add_parser('table', help='worst density ratio of every net')
    _common(p)
    p.add_argument('--sort', help='ratio, ratio.avg, current.rms, density.peak, name ... (-key: descending)')
    p.add_argument('--filter', help='glob or part of a net name')
    p.add_argument('--top', type=int, default=30)
    p.add_argument('--json', action='store_true')
    p.add_argument('-o', '--output')
    p.set_defaults(fn=cmd_table)
    p = sub.add_parser('export', help='reliability report')
    _common(p)
    p.add_argument('--format', default='html', choices=['csv', 'json', 'html'])
    p.add_argument('-o', '--output')
    p.set_defaults(fn=cmd_export)
    p = sub.add_parser('map', help='how schematic devices and nets were found in the layout')
    _common(p)
    p.add_argument('--template', action='store_true', help='write a map file to edit and pass back with --map')
    p.add_argument('-o', '--output')
    p.set_defaults(fn=cmd_map)
    p = sub.add_parser('demo', help='write a fictional example (layout, technology, waveforms)')
    p.add_argument('folder')
    p.add_argument('--drawn', action='store_true', help='also a clock buffer, to simulate with its testbench netlist')
    p.set_defaults(fn=cmd_demo)
    p = sub.add_parser('serve', help='loopback HTTP service')
    p.add_argument('--port', type=int, default=5188)
    p.set_defaults(fn=cmd_serve)
    p = sub.add_parser('doctor', help='check the environment, simulator and netlister included')
    p.add_argument('--port', type=int)
    p.add_argument('--viewer')
    p.add_argument('--json', action='store_true')
    p.set_defaults(fn=cmd_doctor)
    args = parser.parse_args(argv)
    if not getattr(args, 'fn', None):
        parser.print_help()
        return 2
    try:
        if args.fn in (cmd_net, cmd_table, cmd_export, cmd_map):
            with watched():
                return args.fn(args)
        return args.fn(args)
    except ProbeError as error:
        sys.stderr.write('%s: %s\n' % (error.code, error.message))
        return 1


if __name__ == '__main__':
    sys.exit(main())
