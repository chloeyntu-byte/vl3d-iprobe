"""A drawn layout for ``examples/iprobe/clock_buffer_tb.scs``: a circuit that does not oscillate, as a stream file
delivers it. The transistors are plain polygons (poly over diffusion), the cells carry no device information and the
instances no schematic names; a cross reference like the one an LVS run writes says where each finger is.

Every number is made up; nothing here comes from a process or a product.
"""
from __future__ import division

from . import example

TOP = 'CLOCK_BUFFER'
CONTACT, LENGTH, PITCH = 0.1, 0.1, 0.5
Y_N, Y_P = (0.0, 1.0), (2.0, 4.0)                        # diffusion of the lower and the upper transistors


def technology():
    """The stack of the oscillator example with a front end below it."""
    doc = example.technology()
    doc['name'] = 'fictional-6m-devices'
    doc['layers'] = [
        {'name': 'DIFF', 'kind': 'diffusion', 'zBottomUm': 0.0, 'zTopUm': 0.05, 'sheetResistanceOhmSq': 15.0, 'cutBy': ['POLY']},
        {'name': 'POLY', 'kind': 'poly', 'zBottomUm': 0.3, 'zTopUm': 0.4, 'sheetResistanceOhmSq': 15.0},
        {'name': 'CONT', 'kind': 'contact', 'zBottomUm': 0.4, 'zTopUm': 1.0, 'resistancePerCutOhm': 20.0,
         'cutSizeUm': [CONTACT, CONTACT], 'lowerLayers': ['DIFF', 'POLY'], 'upperLayers': ['M1']}] + doc['layers']
    return doc


def _inverter(d, path, x, fingers, rows, name):
    """Fingers side by side, sources outside: NMOS below, PMOS above, one poly bar for the input."""
    end = x + (fingers + 1) * PITCH
    d.on('', path)
    for y0, y1 in (Y_N, Y_P):
        d.box('DIFF', x, y0, end, y1)
    d.box('POLY', x - 0.7, 1.4, end - 0.1, 1.6)
    for k in range(fingers):
        gate = x + (k + 1) * PITCH - LENGTH / 2.0
        d.box('POLY', gate, -0.2, gate + LENGTH, 4.2)
        for device, y in (('MN', Y_N[0]), ('MP', Y_P[0])):
            rows.append(('%s/M%d' % (path.split('/')[-1], len(rows)), gate, y, '%s/%s' % (name, device)))
    for k in range(fingers + 1):                         # source and drain columns
        cx = x + k * PITCH + PITCH / 2.0
        for y0, y1 in (Y_N, Y_P):
            y = y0 + 0.1
            while y + CONTACT <= y1 - 0.05:
                d.box('CONT', cx - CONTACT / 2, y, cx + CONTACT / 2, y + CONTACT)
                y += 0.2
        if k % 2:
            d.box('M1', cx - 0.1, 0.0, cx + 0.1, 4.0)     # drain strap over both transistors
            for y in (1.2, 1.7):
                d.box('V1', cx - 0.1, y, cx + 0.1, y + 0.2)
        else:
            d.box('M1', cx - 0.1, -1.0, cx + 0.1, 1.0)
            d.box('M1', cx - 0.1, 2.0, cx + 0.1, 5.0)
    d.box('CONT', x - 0.6, 1.45, x - 0.5, 1.55)
    d.box('M1', x - 0.7, 1.2, x - 0.4, 2.0)
    d.instances.append(example._instance(path, (x - 0.7, -1.0, end, 5.0), path.split('_', 1)[-1]))
    d.scopes[path] = {'kind': 'module'}
    return end


def layout():
    """``(schema-v2 layout, cross reference text)``."""
    d = example._Drawing()
    d.scopes = {TOP: {'kind': 'module'}}
    rows = []
    first = _inverter(d, TOP + '/I1_INV_X1', 1.0, 1, rows, 'X1')
    start = first + 1.5
    last = _inverter(d, TOP + '/I2_INV_X4', start, 4, rows, 'X2')
    d.on('', TOP)
    d.box('M1', 0.0, -1.6, last, -1.0)                    # supply rails
    d.box('M1', 0.0, 5.0, last, 5.6)
    d.box('M2', 1.0 + 1.5 * PITCH - 0.15, 1.2, start - 0.4, 1.9)      # first drain -> second input
    d.box('V1', start - 0.65, 1.7, start - 0.45, 1.9)
    d.box('M2', start + 1.5 * PITCH - 0.15, 1.2, last + 1.0, 1.9)     # output bar over the drains
    for name, layer, box in (('VSS', 'M1', (0.0, -1.6, 0.4, -1.0)), ('VDD', 'M1', (0.0, 5.0, 0.4, 5.6)),
                             ('IN', 'M1', (0.3, 1.2, 0.6, 2.0)), ('OUT', 'M2', (last + 0.7, 1.2, last + 1.0, 1.9))):
        d.pin(name, layer, *box, path=TOP)
    xs = [p[0] for s in d.shapes for p in s['points']]
    drawn = set(s['layer'] for s in d.shapes)
    layers = [dict(l, semantic=l['kind'], defaultVisible=True, approximate=False) for l in technology()['layers'] if l['name'] in drawn]
    doc = {'schemaVersion': 2, 'library': 'EXAMPLE', 'cell': TOP, 'view': 'layout', 'units': 'um', 'shapes': d.shapes,
           'pins': d.pins, 'instances': d.instances, 'connections': [], 'layers': layers,
           'bbox': {'min': [min(xs), -1.6], 'max': [max(xs), 5.6]}}
    text = ['# instance cross reference of a layout comparison (drawn for the example)', '%% %s 4 clock_buffer 4' % TOP]
    text += ['%d X%s(%.3f,%.3f) %d %s' % (k + 1, where, x, y, k + 1, source) for k, (where, x, y, source) in enumerate(rows)]
    return doc, '\n'.join(text) + '\n'
