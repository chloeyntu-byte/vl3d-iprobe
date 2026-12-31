"""LVS instance / net cross-reference files.

Two formats are read:

* the per-cell cross reference written by a hierarchical LVS run (``.ixf`` instances, ``.nxf`` nets):
  ``% <layout cell> <n> <source cell> <n>`` opens a cell, each following line is
  ``<id> <layout name>[(x,y)] <id> <source name> [flags]``; coordinates are micrometres in the frame of the
  layout cell. A source name ending in ``==n`` is the n-th copy of a multiplied device.
* a plain two-column table (``schematic<space|tab|comma>layout`` per line, ``#`` comments), the usual
  hand-made form; an optional first column ``inst`` / ``net`` selects what the row maps.
"""
from __future__ import division

import io
import os
import re

from probecore.errors import ProbeError

_ROW = re.compile(r'^\s*(-?\d+)\s+(\S+?)(?:\((-?[\d.eE+-]+),(-?[\d.eE+-]+)\))?\s+(-?\d+)\s+(\S+)\s*(.*)$')
_CELL = re.compile(r'^%\s+(\S+)\s+(-?\d+)\s+(\S+)\s+(-?\d+)')


def _lines(path):
    try:
        with io.open(path, encoding='utf-8', errors='replace') as handle:
            return handle.read().splitlines()
    except OSError:
        raise ProbeError('IPR-E1002', 'cross-reference file not found: %s' % os.path.basename(str(path)))


def read_cells(path):
    """``{layout cell: {'source': cell, 'rows': [{'layout', 'xy', 'source', 'copy'}]}}`` in file order."""
    cells = {}
    current = None
    for line in _lines(path):
        if not line.strip() or line.startswith('#'):
            continue
        m = _CELL.match(line)
        if m:
            current = {'source': m.group(3), 'rows': []}
            cells[m.group(1)] = current
            continue
        m = _ROW.match(line)
        if not m or current is None:
            continue
        src = m.group(6)
        base, _, copy = src.partition('==')
        xy = (float(m.group(3)), float(m.group(4))) if m.group(3) is not None else None
        current['rows'].append({'layout': m.group(2), 'xy': xy, 'source': base, 'copy': int(copy) if copy.isdigit() else 1})
    return cells


def read_table(path):
    """Two-column table -> ``{'instances': {schematic: [layout, ...]}, 'nets': {schematic: [layout, ...]}}``."""
    out = {'instances': {}, 'nets': {}}
    for line in _lines(path):
        line = line.split('#', 1)[0].strip()
        if not line:
            continue
        parts = [p for p in re.split(r'[,\t ]+', line) if p]
        kind = 'instances'
        if parts[0].lower() in ('inst', 'instance', 'net') and len(parts) >= 3:
            kind = 'nets' if parts[0].lower() == 'net' else 'instances'
            parts = parts[1:]
        if len(parts) < 2 or parts[0].lower() in ('schematic', 'source'):
            continue
        out[kind].setdefault(parts[0], []).extend(parts[1:])
    return out


def is_cell_format(path):
    return any(_CELL.match(l) for l in _lines(path)[:4000] if l.startswith('%'))


def locate_instances(cells, layout, root, devices=(), spots=None):
    """Resolve the per-cell rows to layout instance paths by position.

    ``spots``: a dict that receives ``{schematic instance path: [(x, y, layout instance or None), ...]}`` in
    micrometres of the layout, one per finger: devices drawn as plain polygons have no instance to point to.

    Returns ``{schematic instance path: [layout hierPath, ...]}`` for the devices (rows whose source is not
    itself a cross-referenced cell) and a list of rows that could not be placed. ``devices``: instances known to
    be devices, preferred where a via cell covers the same point."""
    children = {}
    info = {}
    for inst in layout.instances:
        p = inst.get('hierPath')
        if not p:
            continue
        bb = inst.get('worldBBox') or inst.get('bbox') or {}
        if not bb.get('min') or not bb.get('max'):
            continue
        parent = inst.get('parentPath') or (p.rsplit('/', 1)[0] if '/' in p else '')
        children.setdefault(parent, []).append(p)
        info[p] = {'cell': (inst.get('master') or {}).get('cell') or inst.get('cell') or '',
                   'box': [float(v) for v in list(bb['min'][:2]) + list(bb['max'][:2])],
                   'xf': inst.get('transform') or {}}
    upper = dict((c.upper(), c) for c in cells)

    def to_world(path, x, y):
        import math
        xf = info[path]['xf'] if path in info else {}
        if xf.get('mirror'):
            y = -y
        m = float(xf.get('magnification') or 1.0)
        a = math.radians(float(xf.get('angle') or 0.0))
        t = xf.get('translation') or [0.0, 0.0]
        return (m * (x * math.cos(a) - y * math.sin(a)) + float(t[0]), m * (x * math.sin(a) + y * math.cos(a)) + float(t[1]))

    def find(path, x, y, want_cell):
        level = children.get(path, [])
        for _ in range(4):                          # instances may sit below grouping levels
            hits = []
            for p in level:
                b = info[p]['box']
                if b[0] - 0.02 <= x <= b[2] + 0.02 and b[1] - 0.02 <= y <= b[3] + 0.02:
                    known = info[p]['cell'].upper() in upper
                    if known != want_cell:
                        continue
                    corner = abs(b[0] - x) + abs(b[1] - y) if want_cell else 0.0
                    hits.append((corner > 0.05, p not in devices, (b[2] - b[0]) * (b[3] - b[1]), p))
            if hits:
                return min(hits)[3]
            level = [c for p in level if info[p]['cell'].upper() not in upper for c in children.get(p, [])]
        return None
    def around(path, x, y):
        """[(depth, instance)] of everything below ``path`` whose box holds the point."""
        chain, todo = [], [(p, 1) for p in children.get(path, [])]
        while todo:
            p, depth = todo.pop()
            b = info[p]['box']
            if b[0] - 0.02 <= x <= b[2] + 0.02 and b[1] - 0.02 <= y <= b[3] + 0.02:
                chain.append((depth, p))
                if depth < 40:
                    todo += [(c, depth + 1) for c in children.get(p, [])]
        return chain

    def certain(chain, x, y, parts):
        """A known device, or the cell placed exactly there (rows of black-box cells give the origin), or None."""
        known = [p for _, p in chain if p in devices]
        if known:
            return min(known, key=lambda p: (area(p), p))
        if parts[-1][:1] not in 'Xx':
            return None
        here = []
        for d, p in chain:
            t = info[p]['xf'].get('translation')
            b = info[p]['box']
            if t and abs(float(t[0]) - x) < 0.011 and abs(float(t[1]) - y) < 0.011:
                here.append((0, d != len(parts), d, p))
            elif min(abs(b[0] - x), abs(b[2] - x)) < 0.011 and min(abs(b[1] - y), abs(b[3] - y)) < 0.011:
                here.append((1, d != len(parts), d, p))
        return min(here)[3] if here else None

    def area(p):
        b = info[p]['box']
        return (b[2] - b[0]) * (b[3] - b[1])
    found, lost, loose, inside = {}, [], [], {}

    def walk(cell, path, prefix, depth):
        spec = cells.get(upper.get(cell.upper()))
        if spec is None or depth > 32:
            return
        subcells = set()
        for row in spec['rows']:
            if row['xy'] is None:
                lost.append(prefix + row['source'])
                continue
            x, y = to_world(path, *row['xy'])
            sub = find(path, x, y, True) if '/' not in row['layout'] and row['layout'][:1] in 'Xx' else None
            # a sub-cell row points at the lower-left corner of a cross-referenced cell
            if sub is not None:
                b = info[sub]['box']
                if min(abs(b[0] - x), abs(b[2] - x)) > 1.0 or min(abs(b[1] - y), abs(b[3] - y)) > 1.0:
                    sub = None
            if sub is not None and sub not in subcells:
                subcells.add(sub)
                walk(info[sub]['cell'], sub, prefix + row['source'] + '/', depth + 1)
                continue
            parts = row['layout'].split('/')
            chain = around(path, x, y)
            dev = certain(chain, x, y, parts)
            if spots is not None:
                spots.setdefault(prefix + row['source'], []).append((x, y, dev))
            for _, p in chain:
                inside.setdefault(p, set()).add(prefix + row['source'])
            if dev is None:
                loose.append((prefix + row['source'], [p for _, p in chain]))
            else:
                put(prefix + row['source'], dev)

    def put(source, dev):
        got = found.setdefault(source, [])
        if dev not in got:
            got.append(dev)
    top = layout.cell
    if top.upper() not in upper and len(cells):
        # the last cell of the file is the top of the comparison
        top = list(cells)[-1]
        for p, rec in info.items():
            if rec['cell'].upper() == top.upper():
                root = p
                break
    walk(top, root, '', 0)
    # otherwise the largest cell around the point that holds nothing but this device
    for source, chain in loose:
        own = [p for p in chain if len(inside[p]) == 1]
        if own:
            put(source, max(own, key=lambda p: (area(p), p)))
        else:
            lost.append(source)
    return found, lost
