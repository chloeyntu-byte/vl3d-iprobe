"""Write the example the viewer lists for this plugin: the drawn oscillator and the currents of its testbench.

    python tests/make_example.py [FOLDER]        (default: examples/ of the plugin)

The layout is ``iprobe.example``; the currents are the shipped result of ``examples/iprobe/lc_oscillator_tb.scs``, converted. Run it
again when either of them changes; a test compares the files with what this writes.
"""
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = HERE
while not os.path.isdir(os.path.join(ROOT, 'examples', 'iprobe')):       # the repository, wherever this folder is in it
    ROOT = os.path.dirname(ROOT)
sys.path.insert(0, ROOT)

from iprobe import example, waveforms  # noqa: E402
from iprobe.sim import pipeline  # noqa: E402

FOLDER = os.path.join(os.path.dirname(HERE), 'examples')


def write(folder=FOLDER):
    if not os.path.isdir(folder):
        os.makedirs(folder)
    for name, doc in (('oscillator.json', example.layout()), ('oscillator.tech.json', example.technology())):
        with io.open(os.path.join(folder, name), 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(doc, separators=(',', ':'), sort_keys=True) + '\n')
    raw = [os.path.join(ROOT, 'tests', 'data', 'iprobe', n) for n in ('lc_oscillator.txt', 'subckts.txt', 'nodes.txt')]
    waves = os.path.join(folder, 'oscillator.waves')
    pipeline.convert(os.path.join(ROOT, 'examples', 'iprobe', 'lc_oscillator_tb.scs'), raw[0], waves, None, raw[1], raw[2], library='EXAMPLE_TB')
    path = os.path.join(waves, 'waveforms.json')
    with io.open(path, encoding='utf-8') as handle:
        header = json.load(handle)
    header['source'].pop('generatedAt', None)                            # the same file whenever it is written
    rows = waveforms.load(waves).data
    matrix = os.path.join(waves, header['matrix'].pop('file'))
    header['matrix']['values'] = '@'
    text = json.dumps(header, indent=1, sort_keys=True)
    values = '[\n' + ',\n'.join('[' + ','.join('%.5g' % v for v in row) + ']' for row in rows) + ']'
    with io.open(path, 'w', encoding='utf-8') as handle:                 # one text file, no binary beside it
        handle.write(text.replace('"@"', values) + '\n')
    os.remove(matrix)


if __name__ == '__main__':
    write(*sys.argv[1:2])
