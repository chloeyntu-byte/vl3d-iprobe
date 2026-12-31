"""Files for the browser test: the drawn example, its waveforms, a record with foreign names, stand-in tools.

    python tests/make_fixtures.py FOLDER

The stand-ins behave like the netlister and the simulator as far as ``iprobe.sim`` can tell: they write the shipped
example netlist and the shipped small result, slowly enough for the progress to be seen.
"""
import io
import json
import os
import shutil
import stat
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
while not os.path.isdir(os.path.join(ROOT, 'examples', 'iprobe')):       # the repository, wherever this folder is in it
    ROOT = os.path.dirname(ROOT)
sys.path.insert(0, ROOT)

from iprobe import example, waveforms as reader  # noqa: E402
from iprobe.sim import pipeline  # noqa: E402

NETLIST = os.path.join(ROOT, 'examples', 'iprobe', 'lc_oscillator_tb.scs')
DATA = os.path.join(ROOT, 'tests', 'data', 'iprobe')

SPECTRE = '''#!%(python)s
import os, shutil, sys, time
if 'BROKEN' in os.getcwd():                  # the run directory carries the testbench's name
    open('simulator.log', 'w').write("    ERROR (SFE-23): \\"deck.scs\\" 3: The instance `M1' is referencing an undefined\\n"
                                     "        model or subcircuit, `nmos_generic'.\\n\\nspectre terminated prematurely\\n")
    sys.exit(1)
step = float(os.environ.get('IPROBE_TEST_SECONDS', '2')) / 10
with open('simulator.log', 'w') as log:
    log.write('Transient Analysis `tran\\': time = (0 s -> 30 ns)\\n')
    for k in range(1, 11):
        log.write('    tran: time = %%.3g ns     (%%d %%%%), step = 5 ps\\n' %% (3 * k, 10 * k))
        log.flush()
        time.sleep(step)
        while k == 5 and os.path.exists(os.environ.get('IPROBE_TEST_HOLD', '')):      # half way until the test lets go
            time.sleep(0.05)
    for source, target in %(files)r:
        shutil.copy(source, target)
    log.write('spectre completes with 0 errors, 0 warnings, and 0 notices.\\n')
'''
VIRTUOSO = '''#!%(python)s
import os, re, shutil
spec = dict(re.findall(r"'(\\w+) \\"([^\\"]*)\\"", open('job.il').read()))
folder = os.path.join(os.getcwd(), 'made')
os.makedirs(folder)
shutil.copy(%(netlist)r, os.path.join(folder, 'input.scs'))
shutil.copy(os.path.join(os.path.dirname(%(netlist)r), 'generic_models.scs'), folder)
open('netlister.log', 'w').write('netlisting ' + spec['lib'] + '/' + spec['cell'] + '\\n')
view = spec.get('view') or 'schematic'
open(spec['info'], 'w').write('VIEW %%s\\nVIEWPATH %%s\\nNETLISTDIR %%s\\nDONE t\\n' %% (view, folder, folder))
'''


def write(path, text, run=False):
    with io.open(path, 'w', encoding='utf-8') as handle:
        handle.write(text if isinstance(text, type(u'')) else text.decode('utf-8'))
    if run:
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


def main(folder):
    for name in ('data', 'tools'):
        if not os.path.isdir(os.path.join(folder, name)):
            os.makedirs(os.path.join(folder, name))
    layout = example.layout()
    write(os.path.join(folder, 'data', 'OSCILLATOR.json'), json.dumps(layout))
    pinned = dict(example.with_pin_figures(layout), cell='PINNED')      # nets named by pin figures only
    write(os.path.join(folder, 'data', 'PINNED.json'), json.dumps(pinned))
    # a layout with its currents beside it and heights that are only drawn, in a technology of its own
    drawn = dict(layout, cell='BESIDE', library='DRAWN', technology={}, layers=[
        dict((k, v) for k, v in dict(l, approximate=True).items() if k not in ('conductivitySPerM', 'resistancePerCutOhm', 'cutSizeUm')) for l in layout['layers']])
    write(os.path.join(folder, 'data', 'BESIDE.json'), json.dumps(drawn))
    write(os.path.join(folder, 'tech.json'), json.dumps(example.technology()))
    write(os.path.join(folder, 'data', 'manifest.json'), json.dumps({'schemaVersion': 2, 'cells': [
        {'library': doc['library'], 'cell': doc['cell'], 'view': 'layout', 'path': 'data/%s.json' % doc['cell']}
        for doc in (layout, pinned, drawn)]}))
    raw = [os.path.join(DATA, n) for n in ('lc_oscillator.txt', 'subckts.txt', 'nodes.txt')]
    waves = os.path.join(folder, 'lc_oscillator', 'waves')
    os.makedirs(os.path.dirname(waves))
    header, matrix, _ = pipeline.convert(NETLIST, raw[0], waves, None, raw[1], raw[2])
    shutil.copytree(waves, os.path.join(folder, 'data', 'BESIDE.waves'))
    # the files of `iprobe demo`, outside the folder the viewer serves
    os.makedirs(os.path.join(folder, 'given'))
    alone = [100.0, -120.0, 101.0, -119.0]                               # one shape of its own: the service knows layouts by content
    given = dict(layout, cell='GIVEN', shapeCount=layout['shapeCount'] + 1, shapes=layout['shapes'] + [
        {'layer': 'M1', 'type': 'box', 'purpose': 'drawing', 'net': '', 'hierPath': layout['cell'], 'points': [alone[:2], [alone[2], alone[1]], alone[2:], [alone[0], alone[3]]],
         'bbox': {'min': alone[:2], 'max': alone[2:]}}])
    write(os.path.join(folder, 'given', 'layout.json'), json.dumps(given))
    shutil.copytree(waves, os.path.join(folder, 'given', 'waveforms'))
    # the same currents with other names for the pair: a partial map, and the file that repairs it
    for row in header['terminals']:
        row['instance'] = row['instance'].replace('GM/M1', 'CORE/Q17').replace('GM/M2', 'CORE/Q18')
    other = reader.build([(t['instance'], t['terminal'], t['net'], matrix[t['index']], t['device']) for t in header['terminals']],
                         [(p['name'], p['net'], matrix[p['index']]) for p in header['ports']], dt=header['time']['dtS'],
                         t0=header['time']['t0S'], window=header['window'], dut=header['dut'])
    for made, row in zip(other.header['terminals'], header['terminals']):
        made.update((k, row[k]) for k in ('implicit',) if k in row)
    reader.save(other, os.path.join(folder, 'renamed'))
    write(os.path.join(folder, 'map.json'), json.dumps({'instances': {'CORE/Q17': 'GM/M1', 'CORE/Q18': 'GM/M2'}}))
    write(os.path.join(folder, 'cds.lib'), u'-- stand-in\n')
    values = {'python': sys.executable, 'netlist': NETLIST, 'files': list(zip(raw, ('result.raw', 'subckts.txt', 'nodes.txt')))}
    write(os.path.join(folder, 'tools', 'spectre'), SPECTRE % values, run=True)
    write(os.path.join(folder, 'tools', 'virtuoso'), VIRTUOSO % values, run=True)
    write(os.path.join(folder, 'tools', 'no-licence'), u'#!/bin/sh\necho "ERROR (DB-320001): Failed to check out the '
          u'\'Design Framework\' license."\necho "Contact customer support for assistance."\nexit 111\n', run=True)
    print(json.dumps({'waves': waves, 'renamed': os.path.join(folder, 'renamed'), 'map': os.path.join(folder, 'map.json'),
                      'netlist': NETLIST, 'cdsLib': os.path.join(folder, 'cds.lib'), 'tech': os.path.join(folder, 'tech.json'),
                      'given': os.path.join(folder, 'given', 'layout.json')}))


if __name__ == '__main__':
    main(os.path.abspath(sys.argv[1]))
