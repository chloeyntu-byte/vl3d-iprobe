"""A drawn layout for ``examples/iprobe/lc_oscillator_tb.scs``: the public example of the whole path.

Testbench netlist -> transient -> currents on this layout. A one-turn coil with a centre tap, two switched
capacitor units (one of them drawn twice for ``m=2``), a cross-coupled pair, a current mirror with four output
copies and a supply capacitor, on an invented six-metal stack. Devices are black boxes: one plate per terminal.
Every number is made up; nothing here comes from a process or a product.
"""
from __future__ import division

import math

TOP = 'OSCILLATOR'
#: name, kind, bottom, top (um), conductivity (S/m) or ohm per cut, cut size (um)
STACK = [('M1', 'metal', 1.0, 1.3, 5.0e7), ('V1', 'via', 1.3, 1.7, 1.5, 0.2), ('M2', 'metal', 1.7, 2.0, 5.0e7),
         ('V2', 'via', 2.0, 2.4, 1.5, 0.2), ('M3', 'metal', 2.4, 2.7, 5.0e7), ('V3', 'via', 2.7, 3.1, 1.5, 0.2),
         ('M4', 'metal', 3.1, 3.5, 5.0e7), ('V4', 'via', 3.5, 4.1, 0.6, 0.36), ('M5', 'metal', 4.1, 5.0, 5.3e7),
         ('V5', 'via', 5.0, 6.0, 0.1, 1.0), ('M6', 'metal', 6.0, 9.0, 5.6e7)]


def technology():
    """``rcprobe.tech.v1`` of the invented stack; without current limits, so the generic ones apply."""
    layers = []
    for k, row in enumerate(STACK):
        layer = {'name': row[0], 'kind': row[1], 'zBottomUm': row[2], 'zTopUm': row[3]}
        if row[1] == 'metal':
            layer['conductivitySPerM'] = row[4]
        else:
            layer.update(resistancePerCutOhm=row[4], cutSizeUm=[row[5], row[5]], lowerLayer=STACK[k - 1][0],
                         upperLayer=STACK[k + 1][0])
        layers.append(layer)
    return {'schema': 'rcprobe.tech.v1', 'name': 'fictional-6m', 'layers': layers,
            'dielectrics': [{'name': 'oxide', 'zBottomUm': 0.0, 'zTopUm': 12.0, 'epsilonR': 4.0}],
            'substrate': {'zTopUm': 0.0, 'epsilonR': 11.9}, 'defaultEpsilonR': 4.0}


class _Drawing(object):
    def __init__(self):
        self.shapes, self.pins, self.instances = [], [], []
        self.scopes = {TOP: {'kind': 'module'}}
        self.net, self.path = '', TOP                        # of the wiring drawn next

    def on(self, net, path=TOP):
        self.net, self.path = net, path

    def polygon(self, layer, points, path=None):
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        box = len(points) == 4 and len(set(xs)) == 2 and len(set(ys)) == 2
        self.shapes.append({'layer': layer, 'type': 'box' if box else 'polygon', 'purpose': 'drawing',
                            'net': self.net if path is None else '', 'hierPath': path or self.path, 'points': [[round(x, 4), round(y, 4)] for x, y in points],
                            'bbox': {'min': [min(xs), min(ys)], 'max': [max(xs), max(ys)]}})

    def box(self, layer, x0, y0, x1, y1, path=None):
        self.polygon(layer, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], path)

    def pin(self, name, layer, x0, y0, x1, y1, path=TOP):
        self.pins.append({'name': name, 'net': name if path == TOP else '', 'layer': layer, 'hierPath': path,
                          'points': [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                          'worldBBox': {'min': [x0, y0], 'max': [x1, y1]}})

    def stack(self, low, high, x0, y0, x1, y1):
        """Cut arrays and landing metal from metal ``low`` to ``high`` inside a box."""
        for m in range(low, high + 1):
            self.box('M%d' % m, x0, y0, x1, y1)
            if m == high:
                break
            size = next(r[5] for r in STACK if r[0] == 'V%d' % m)
            pitch, edge = 2.0 * size, 0.3 * size
            nx = max(1, int((x1 - x0 - 2 * edge - size) / pitch + 1e-6) + 1)
            ny = max(1, int((y1 - y0 - 2 * edge - size) / pitch + 1e-6) + 1)
            left = 0.5 * (x0 + x1) - 0.5 * ((nx - 1) * pitch + size)
            low_y = 0.5 * (y0 + y1) - 0.5 * ((ny - 1) * pitch + size)
            for i in range(nx):
                for j in range(ny):
                    x, y = left + i * pitch, low_y + j * pitch
                    self.box('V%d' % m, x, y, x + size, y + size)

    def block(self, path, box):
        self.scopes[path] = {'kind': 'module'}
        self.instances.append(_instance(path, box, 'block'))

    def device(self, path, kind, plates):
        """``plates``: [(terminal, layer, x0, y0, x1, y1)]."""
        for name, layer, x0, y0, x1, y1 in plates:
            self.box(layer, x0, y0, x1, y1, path)
            self.pin(name, layer, x0, y0, x1, y1, path)
        self.scopes[path] = {'kind': kind}
        self.instances.append(_instance(path, (min(p[2] for p in plates), min(p[3] for p in plates),
                                               max(p[4] for p in plates), max(p[5] for p in plates)), kind))


def _instance(path, box, cell):
    return {'hierPath': path, 'name': path.split('/')[-1], 'master': {'library': 'EXAMPLE', 'cell': cell, 'view': 'layout'},
            'bbox': {'min': [box[0], box[1]], 'max': [box[2], box[3]]}}


def _bank(d, path, copies):
    """Capacitor units between the two output rails; ``copies``: [(suffix, y)]."""
    ys = [y for _, y in copies]
    d.block(path, (-14.0, min(ys) - 6.3, 14.0, max(ys) + 3.0))
    for suffix, y in copies:
        for side, cap, res, rail, inner in ((-1, 'CP', 'RA', 'outp', 'a'), (1, 'CN', 'RB', 'outn', 'b')):
            def x(a, b):
                return (a, b) if side > 0 else (-b, -a)
            a, b = x(5.0, 9.0)
            d.device('%s/%s%s' % (path, cap, suffix), 'capacitor', [('p', 'M4', a, y - 2.0, b, y + 2.0),
                                                                     ('n', 'M3', a, y - 2.0, b, y + 2.0)])
            d.on(rail)
            a, b = x(8.5, 13.5)                              # rail - top plate
            d.box('M4', a, y - 1.0, b, y + 1.0)
            a, b = x(10.5, 13.5)
            d.stack(4, 5, a, y - 1.0, b, y + 1.0)
            d.on(inner, path)
            a, b = x(1.6, 5.5)                               # bottom plate - switch
            d.box('M3', a, y - 0.4, b, y + 0.4)
            a, b = x(1.6, 2.4)
            d.stack(1, 3, a, y - 0.8, b, y + 0.8)
            a, b = x(3.6, 4.4)                               # and to the bias resistor
            d.box('M3', a, y - 2.9, b, y - 0.4)
            d.stack(1, 3, a, y - 3.7, b, y - 2.9)
            d.device('%s/%s%s' % (path, res, suffix), 'resistor', [('p', 'M1', a, y - 3.9, b, y - 3.5),
                                                                    ('n', 'M1', a, y - 5.6, b, y - 5.2)])
        d.device('%s/MSW%s' % (path, suffix), 'mos', [('d', 'M1', -2.6, y - 1.0, -1.7, y + 1.0),
                                                       ('s', 'M1', 1.7, y - 1.0, 2.6, y + 1.0),
                                                       ('g', 'M1', -0.3, y + 1.5, 0.3, y + 2.1)])
        d.on('en')
        d.stack(1, 2, -0.3, y + 1.9, 0.3, y + 2.5)
        d.on('vss')
        d.box('M1', -28.0, y - 6.3, 28.0, y - 5.3)           # ground strap


def with_pin_figures(document):
    """The document as some exports deliver it: no net on the wiring, only figures of purpose ``pin`` carry names, and the
    coil is a plain module."""
    out = dict(document, shapes=[dict(s, net='') for s in document['shapes']], deviceScopes=dict(document['deviceScopes']))
    for path, scope in document['deviceScopes'].items():
        if scope['kind'] == 'inductor':
            out['deviceScopes'][path] = {'kind': 'module'}
    for pin in document['pins']:
        if pin['hierPath'] == TOP:
            (x0, y0), _, (x1, y1), _ = pin['points']
            out['shapes'].append({'layer': pin['layer'], 'type': 'box', 'purpose': 'pin', 'net': pin['name'], 'hierPath': TOP,
                                  'points': pin['points'], 'bbox': {'min': [x0, y0], 'max': [x1, y1]}})
    out['shapeCount'] = len(out['shapes'])
    return out


def layout():
    """The schema-v2 layout document (micrometres)."""
    d = _Drawing()
    # coil: one octagonal turn on the thick metal, open at the bottom, centre tap at the top
    outer, width, cy = 88.0, 8.0, 100.0
    t = math.tan(math.pi / 8.0)

    def ring(r):
        return [(6.0, cy - r), (r * t, cy - r), (r, cy - r * t), (r, cy + r * t), (r * t, cy + r), (-r * t, cy + r),
                (-r, cy + r * t), (-r, cy - r * t), (-r * t, cy - r), (-6.0, cy - r)]
    turn = ring(outer)
    inner = ring(outer - width)
    inner[0], inner[-1] = (14.0, cy - outer + width), (-14.0, cy - outer + width)
    # legs at x = 6 .. 14 on both sides
    points = [(6.0, 4.0), (14.0, 4.0)] + [(14.0, cy - outer)] + turn[1:-1] + [(-14.0, cy - outer), (-14.0, 4.0), (-6.0, 4.0)] \
        + [(-6.0, cy - outer + width)] + inner[1:-1][::-1] + [(6.0, cy - outer + width)]
    coil = TOP + '/TANK'
    d.polygon('M6', points, coil)
    d.instances.append(_instance(coil, (-outer, 4.0, outer, cy + outer), 'coil'))
    d.scopes[coil] = {'kind': 'inductor'}
    for name, x0 in (('p', -14.0), ('n', 6.0)):
        d.pin(name, 'M6', x0, 4.0, x0 + 8.0, 8.0, coil)
    d.pin('ct', 'M6', -4.0, cy + outer - 4.0, 4.0, cy + outer, coil)
    # supply: from the tap around the coil to the decoupling capacitor
    d.on('vdd')
    d.box('M6', -4.0, cy + outer - 1.0, 4.0, 212.0)
    d.box('M6', -4.0, 204.0, 112.0, 212.0)
    d.box('M6', 104.0, -140.0, 112.0, 212.0)
    d.pin('vdd', 'M6', 104.0, 204.0, 112.0, 212.0)
    # output rails
    for name, x0 in (('outp', -14.0), ('outn', 10.0)):
        d.on(name)
        d.box('M5', x0, -95.0, x0 + 4.0, 8.0)
        d.stack(5, 6, x0, 4.0, x0 + 4.0, 8.0)
        d.pin(name, 'M5', x0, -95.0, x0 + 4.0, -92.0)
    # ground: two verticals and a strap at the bottom
    d.on('vss')
    for x0 in (-30.0, 26.0):
        d.box('M1', x0, -126.0, x0 + 4.0, -14.0)
        d.box('M2', x0, -126.0, x0 + 4.0, -14.0)
        for y in range(-124, -14, 10):
            d.stack(1, 2, x0 + 0.6, y, x0 + 3.4, y + 3.0)
    d.box('M1', -30.0, -126.0, 60.0, -120.0)
    d.pin('vss', 'M1', -30.0, -126.0, -26.0, -120.0)
    # capacitor bank and its enable line
    _bank(d, TOP + '/BANK<1>', [('_0', -8.0), ('_1', -24.0)])
    _bank(d, TOP + '/BANK<0>', [('', -42.0)])
    d.on('en')
    d.box('M2', -0.2, -40.1, 0.2, 2.0)
    d.pin('en', 'M2', -0.2, 1.0, 0.2, 2.0)
    # cross-coupled pair: drains to the rails on M3, gates across on M2 and M3
    d.block(TOP + '/GM', (-8.0, -84.0, 8.0, -74.0))
    for name, s in (('M1', -1), ('M2', 1)):
        def x(a, b):
            return (a, b) if s > 0 else (-b, -a)
        plates = [('d', 'M1') + _span(x(7.0, 8.0), -84.0, -76.0), ('g', 'M1') + _span(x(5.6, 6.4), -75.5, -74.9),
                  ('s', 'M1') + _span(x(4.0, 5.0), -84.0, -76.0)]
        d.device('%s/GM/%s' % (TOP, name), 'mos', plates)
        d.on('outp' if s < 0 else 'outn')
        a, b = x(7.0, 8.0)
        d.stack(1, 3, a, -83.6, b, -76.4)
        a, b = x(7.0, 13.5)
        d.box('M3', a, -83.6, b, -76.4)
        a, b = x(10.5, 13.5)
        d.stack(3, 5, a, -83.6, b, -76.4)
        d.on('tail')
        a, b = x(4.0, 5.0)
        d.stack(1, 2, a, -83.6, b, -76.4)
    d.on('outn')
    d.stack(1, 2, -6.4, -75.1, -5.6, -74.0)
    d.box('M2', -6.4, -74.8, 13.5, -74.0)
    d.stack(2, 5, 10.5, -74.8, 13.5, -73.8)
    d.on('outp')
    d.box('M1', 5.6, -75.1, 6.4, -71.6)
    d.stack(1, 3, 5.6, -72.6, 6.4, -71.6)
    d.box('M3', -13.5, -72.6, 6.4, -71.8)
    d.stack(3, 5, -13.5, -72.6, -10.5, -71.6)
    # tail, down to the mirror
    d.on('tail')
    d.box('M2', -5.0, -83.6, 5.0, -78.0)
    d.box('M2', -2.0, -100.0, 2.0, -78.0)
    d.box('M2', -7.4, -113.0, 7.4, -100.0)
    d.block(TOP + '/MIR', (-18.0, -114.0, 8.0, -104.0))
    for name, c in (('MREF', -16.0), ('MOUT_0', -6.0), ('MOUT_1', -2.0), ('MOUT_2', 2.0), ('MOUT_3', 6.0)):
        d.device('%s/MIR/%s' % (TOP, name), 'mos', [('d', 'M1', c - 1.2, -114.0, c - 0.4, -106.0),
                                                     ('g', 'M1', c - 0.3, -105.4, c + 0.3, -104.8),
                                                     ('s', 'M1', c + 0.4, -114.0, c + 1.2, -106.0)])
        d.on('vss')
        d.box('M1', c + 0.4, -121.0, c + 1.2, -107.0)
        d.on('bias' if name == 'MREF' else 'tail')
        if name == 'MREF':
            d.box('M1', c - 1.2, -108.0, c - 0.4, -104.8)
        else:
            d.stack(1, 2, c - 1.2, -112.8, c - 0.4, -106.6)
    d.on('bias')
    d.box('M1', -24.0, -105.4, 7.0, -104.8)
    d.pin('bias', 'M1', -24.0, -105.4, -23.0, -104.8)
    # supply capacitor
    d.device(TOP + '/CD', 'capacitor', [('p', 'M4', 62.0, -138.0, 88.0, -127.0), ('n', 'M3', 62.0, -138.0, 88.0, -127.0)])
    d.on('vdd')
    d.box('M4', 86.0, -135.0, 111.0, -131.0)
    d.stack(4, 6, 104.0, -135.0, 112.0, -131.0)
    d.on('vss')
    d.box('M3', 56.0, -135.0, 64.0, -131.0)
    d.stack(1, 3, 56.0, -135.0, 60.0, -131.0)
    d.box('M1', 56.0, -135.0, 60.0, -120.0)

    layers = []
    for k, row in enumerate(STACK):
        layer = {'index': k, 'name': row[0], 'kind': row[1], 'semantic': row[1], 'routing': True, 'defaultVisible': True,
                 'zBottomUm': row[2], 'zTopUm': row[3], 'thickness': round(row[3] - row[2], 4), 'approximate': False}
        if row[1] == 'metal':
            layer.update(metal=int(row[0][1:]), conductivitySPerM=row[4])
        else:
            layer.update(lowerLayer=STACK[k - 1][0], upperLayer=STACK[k + 1][0], connectivitySource='explicit',
                         resistancePerCutOhm=row[4], cutSizeUm=[row[5], row[5]])
        layers.append(layer)
    xs = [c for s in d.shapes for c in (s['bbox']['min'][0], s['bbox']['max'][0])]
    ys = [c for s in d.shapes for c in (s['bbox']['min'][1], s['bbox']['max'][1])]
    for k, p in enumerate(d.pins):
        p.update(id=k, terminal=p['name'], purpose='pin', ownerCell=p['hierPath'].split('/')[-1], source='synthetic')
    return {'schemaVersion': 2, 'units': 'um', 'library': 'EXAMPLE', 'cell': TOP, 'view': 'layout',
            'description': 'Fictional LC oscillator, the layout of examples/iprobe/lc_oscillator_tb.scs.',
            'technology': dict(profile='fictional-6m', source='synthetic', approximate=False, dielectrics=technology()['dielectrics'],
                 substrate=technology()['substrate']),
            'layers': layers, 'shapes': d.shapes, 'pins': d.pins, 'instances': d.instances, 'connections': [],
            'deviceScopes': d.scopes, 'deviceMetadataComplete': True, 'shapeCount': len(d.shapes),
            'pinCount': len(d.pins), 'instanceCount': len(d.instances), 'connectionCount': 0,
            'bbox': {'min': [min(xs), min(ys)], 'max': [max(xs), max(ys)]}}


def _span(x, y0, y1):
    return (x[0], y0, x[1], y1)
