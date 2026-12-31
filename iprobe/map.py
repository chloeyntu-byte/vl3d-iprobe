"""Where the currents of a waveform file enter the layout (``iprobe.map.v1``).

The unit of the mapping is the pair *(instance, net)*: whatever an instance exchanges with a net enters
that net's conductor where the instance's own geometry touches it. Terminal names are used as evidence
only. Three correspondences are built:

* instances: user map file > LVS cross reference > names (see ``names``). A schematic device without a
  layout instance of its own may land on its closest ancestor that has one (a black-box coil, for example),
  provided nothing else below that ancestor was matched;
* regions: the rectangles below a matched instance are the inside of the device. They are left out of the
  analysed conductor, and every place where they meet the wiring is a contact. An instance that is itself
  metal between its terminals (an inductor) is *wire*: it stays in the conductor and its simulated current
  is not injected, because the conductor carries it;
* nets: a schematic net is assigned to connected pieces of layout conductor by name, by pin names of the
  devices, and by "which piece do all devices of this net touch", eliminating as it goes.
"""
from __future__ import division

import collections
import json
import os

import numpy as np

from probecore.errors import ProbeError
from probecore.spatial import GridIndex, components

from . import connect, names, xref
from .schema import MAP_SCHEMA

TOL = 1e-6
SPOT = 0.004                                            # an LVS position is a corner of the gate, on grid
WIRE_KINDS = ('ind',)
IDEAL = {'capacitor': 'capacitor', 'resistor': 'resistor', 'inductor': 'inductor'}     # simulator primitives
LAYOUT_WIRE_KINDS = ('inductor',)
MAX_LISTED = 200


def load_user_map(source):
    """A dict, a JSON file (``instances`` / ``nets`` as lists or objects, ``wire``, ``device``) or a table."""
    if source is None:
        return None
    if isinstance(source, str):
        if not os.path.isfile(source):
            raise ProbeError('IPR-E1002', 'map file not found: %s' % os.path.basename(source))
        if source.lower().endswith('.json'):
            try:
                with open(source, 'rb') as handle:
                    source = json.loads(handle.read().decode('utf-8'))
            except ValueError as error:
                raise ProbeError('IPR-E1002', 'map file is not valid JSON: %s' % error)
        else:
            if xref.is_cell_format(source):
                raise ProbeError('IPR-E1002', '%s is an LVS cross reference, not a name map: give it as one (--lvs, or "lvs" in a '
                                              'request)' % os.path.basename(source))
            path, source = source, xref.read_table(source)
            if not source['instances'] and not source['nets']:
                raise ProbeError('IPR-E1002', '%s holds no pair of names: one "schematic layout" pair per line, or a JSON map'
                                 % os.path.basename(path))
    if not isinstance(source, dict):
        raise ProbeError('IPR-E1002', 'the map must be an object')
    out = {'instances': {}, 'nets': {}, 'wire': [str(p) for p in source.get('wire') or []],
           'device': [str(p) for p in source.get('device') or []]}
    for key in ('instances', 'nets'):
        rows = source.get(key) or {}
        if isinstance(rows, dict):
            rows = [{'schematic': k, 'layout': v} for k, v in rows.items()]
        for row in rows:
            if not isinstance(row, dict) or not row.get('schematic') or 'layout' not in row:
                raise ProbeError('IPR-E1002', 'map.%s rows need schematic and layout' % key)
            if not row['layout']:
                continue                                 # an unfilled row of the template
            lay = row['layout']
            out[key][str(row['schematic'])] = [str(v) for v in (lay if isinstance(lay, (list, tuple)) else [lay])]
    return out


# ------------------------------------------------------------------ instances
class LayoutTree(object):
    """Layout instances by canonical last segment."""

    def __init__(self, layout):
        self.root = layout.cell or ''
        self.paths = []
        self.cells = {}
        self.by_key = collections.defaultdict(list)      # spelling -> [(path, level)]
        self.segs = {}
        self.boxes = {}
        for inst in layout.instances:
            p = inst.get('hierPath')
            if not p:
                continue
            p = str(p)
            self.paths.append(p)
            self.cells[p] = (inst.get('master') or {}).get('cell') or inst.get('cell') or ''
            bb = inst.get('worldBBox') or inst.get('bbox') or {}
            if bb.get('min') and bb.get('max'):
                self.boxes[p] = [float(v) for v in list(bb['min'][:2]) + list(bb['max'][:2])]
        self.known = set(self.paths)
        for p in self.paths:
            segs = self.split(p)
            self.segs[p] = segs
            if not segs:
                continue
            for key, level in names.keys(segs[-1]):
                self.by_key[key].append((p, level))
            base = names.copy_of(segs[-1])
            if base:
                for key, level in names.keys(base):
                    self.by_key[key].append((p, 10 + level))

    def split(self, path):
        parts = [names.segment(s) for s in path.split('/')]
        if parts and parts[0] == names.segment(self.root):
            parts = parts[1:]
        return parts

    def resolve(self, path):
        """A path written by a user: with or without the top cell, any case."""
        if path in self.known:
            return path
        if self.root and self.root + '/' + path in self.known:
            return self.root + '/' + path
        want = self.split(path)
        for p, segs in self.segs.items():
            if segs == want:
                return p
        return None

    def candidates(self, segs):
        """Best layout instances for schematic segments: ``([paths], level, reason)``."""
        rows = {}
        for key, level in names.keys(segs[-1]):
            for p, l2 in self.by_key.get(key, ()):
                if level >= 2 and l2 % 10 >= 2:
                    continue
                lv = max(level, l2 % 10) + (10 if l2 >= 10 else 0)
                rows[p] = min(lv, rows.get(p, 99))
        if not rows:
            return [], None, 'no layout instance is named like it'
        scored = []
        self.missing = 0                                 # schematic levels above the device without a counterpart
        for p, lv in rows.items():
            anc_l = self.segs[p][:-1]
            hit, k, loose = 0, 0, 0
            for s in segs[:-1]:                          # order-preserving match of the ancestors
                for j in range(k, len(anc_l)):
                    exact = names.same(s, anc_l[j]) is not None
                    if exact or names.same(s, names.copy_of(anc_l[j]) or '') is not None:
                        hit += 1
                        loose += not exact
                        k = j + 1
                        break
            scored.append((len(segs) - 1 - hit, len(anc_l) - hit, lv >= 10, lv % 10, p, loose))
        near = min(s[:2] for s in scored)                # block D is D where there is one, and D_1 only otherwise
        few = min(s[5] for s in scored if s[:2] == near)
        scored = sorted(s for s in scored if s[:2] != near or s[5] == few)
        best = scored[0]
        self.missing = best[0]
        same = [s for s in scored if s[:3] == best[:3] and s[3] == best[3]]
        if best[2]:                                      # drawn copies MN1.1 MN1.2 ... under one parent
            parents = set(s[4].rsplit('/', 1)[0] for s in same)
            if len(parents) == 1:
                return [s[4] for s in same], best[3] + 10, None
        else:
            copies = [s for s in scored if s[2] and s[:2] == best[:2]
                      and s[4].rsplit('/', 1)[0] == best[4].rsplit('/', 1)[0]]
            if len(same) == 1:
                return [best[4]] + [s[4] for s in copies], best[3], None
        if best[0] > 0 and len(same) > 1:
            return [], None, 'ambiguous: %d layout instances have this name in other blocks' % len(same)
        if len(same) > 1:
            return [], None, 'ambiguous: %d layout instances match equally well' % len(same)
        return [best[4]], best[3], None


# ------------------------------------------------------------------ map
class InstanceMap(object):
    """``earlier``, ``change``: the map of the same record on the layout this one was edited from. What the edit cannot have
    altered is taken over; the result is that of a map made from nothing."""

    def __init__(self, session, wave, user=None, lvs=None, earlier=None, change=None):
        self.session = session
        self.ix = session.ix
        self.wave = wave
        self.user = load_user_map(user)
        self.notes = []
        self._earlier = earlier if self._same_devices(earlier, change, lvs) else None
        self._change = change
        if self._earlier is not None:
            for name in ('tree', 'inst', 'user', 'lvs_nets', 'match'):
                setattr(self, name, getattr(earlier, name))
            self.reason, self.notes = dict(earlier._reason), list(earlier._notes)
            self.drawn = dict((k, change.edit.rect_map[rects].tolist()) for k, rects in earlier.drawn.items())
        else:
            self.tree = LayoutTree(session.layout)
            self._rms()
            self._instances(lvs)
        self._reason, self._notes = dict(self.reason), list(self.notes)
        self._regions()
        self._contacts()
        self._classify_wire()
        self._split()
        self._nets()
        self._finish()
        self._earlier = self._change = None                  # nothing of the former session is kept

    def _same_devices(self, earlier, change, lvs):
        """Do the devices of the circuit sit in the same instances (or drawn gates) of the layout as before?"""
        if earlier is None or change is None or earlier.wave.digest != self.wave.digest or earlier.user is None:
            return False
        was, now = earlier.session.layout, self.session.layout
        if was.instances != now.instances or was.device_scopes != now.device_scopes or was.cell != now.cell \
                or earlier.ix.ideal_roots != self.ix.ideal_roots or not earlier._same_user(self.user):
            return False
        if lvs and (change.edit.rects.gate.any() or self.ix.r_gate[self._new_rects(change)].any()):
            return False                                     # a transistor found by its gate may be another one now
        return all((change.edit.rect_map[rects] >= 0).all() for rects in earlier.drawn.values())

    def _new_rects(self, change):
        fresh = np.ones(len(self.ix.R), dtype=bool)
        fresh[change.edit.rect_map[change.edit.rect_map >= 0]] = False
        return fresh

    def _same_user(self, user):
        return self.user == (user or {'instances': {}, 'nets': {}, 'wire': [], 'device': []})

    # -------------------------------------------------------------- schematic side
    def _rms(self):
        self.inst = collections.OrderedDict()            # schematic path -> record
        rows = [int(t['index']) for t in self.wave.terminals]
        data = self.wave.rows(rows) if rows else np.zeros((0, 1))
        rms = np.sqrt((data ** 2).mean(axis=1)) if len(rows) else np.zeros(0)
        for t, r in zip(self.wave.terminals, rms):
            if t.get('implicit'):                        # leaves a model through a global net: nothing is drawn
                continue
            path = '/'.join(names.split_path(t['instance'])) or str(t['instance'])
            rec = self.inst.get(path)
            if rec is None:
                dev = t.get('device') or {}
                rec = self.inst[path] = {'name': str(t['instance']), 'terms': [], 'rms': 0.0,
                                         'kind': str(dev.get('kind') or 'other').lower(),
                                         'master': str(dev.get('master') or ''),
                                         'multiplier': dev.get('multiplier') or 1}
            rec['terms'].append((int(t['index']), str(t['terminal']), str(t['net']), float(r)))
            rec['rms'] += float(r)

    # -------------------------------------------------------------- instance correspondence
    def _instances(self, lvs):
        user = self.user or {'instances': {}, 'nets': {}, 'wire': [], 'device': []}
        self.user = user
        given = dict(('/'.join(names.split_path(k)), v) for k, v in user['instances'].items())
        from_lvs, self.lvs_nets = {}, {}
        self.drawn = {}                                  # pseudo instance "<cell>@x,y" -> gate rectangles
        for path in ([lvs] if isinstance(lvs, str) else lvs or []):
            if xref.is_cell_format(path):
                cells = xref.read_cells(path)
                if not any(r['xy'] for c in cells.values() for r in c['rows']):
                    continue                              # the net half (.nxf) carries no positions
                spots = {}
                found, lost = xref.locate_instances(cells, self.session.layout, self.tree.root,
                                                    set(self.ix.ideal_roots), spots)
                found.update(self._drawn_gates(spots))
                for k, v in found.items():
                    from_lvs['/'.join(names.split_path(k))] = v
                lost = [s for s in lost if s not in found]
                if lost:
                    self.notes.append('LVS cross reference: %d rows have no layout instance at their position'
                                      % len(lost))
            else:
                table = xref.read_table(path)
                for k, v in table['instances'].items():
                    from_lvs['/'.join(names.split_path(k))] = v
                self.lvs_nets.update(table['nets'])
        loose = names.PathIndex(from_lvs)
        kids = collections.defaultdict(list)             # block -> names of its devices
        for path in self.inst:
            up, _, last = path.rpartition('/')
            kids[up].append(last)
        block = self._compared_block(loose) if from_lvs else []
        self.match = {}                                  # schematic -> (paths, how, detail)
        self.reason = {}
        for path in self.inst:
            segs = path.split('/')
            hit = None
            if path in given:
                got = [self.tree.resolve(p) for p in given[path]]
                bad = [p for p, g in zip(given[path], got) if g is None]
                if bad:
                    self.reason[path] = 'map file names a layout instance that does not exist: %s' % bad[0]
                    continue
                hit = (got, 'file', None)
            if hit is None:
                rest = segs[len(block):] if segs[:len(block)] == block else segs
                copies = self.inst[path]['multiplier'] > 1
                xr = loose.get(rest, copies, kids[path.rpartition('/')[0]])
                if not xr and len(rest) > 1 and len(kids[path.rpartition('/')[0]]) == 1:
                    xr = loose.get(rest[:-1], copies)    # a device in a wrapper cell of its own (parameterised cells)
                if xr:
                    got = [g for g in (p if p in self.drawn else self.tree.resolve(p) for p in xr) if g]
                    if got:
                        hit = (got, 'lvs', None)
            if hit is None:
                got, level, why = self.tree.candidates(segs)
                if len(segs) > 1 and (not got or self.tree.missing) and len(kids[path.rpartition('/')[0]]) == 1:
                    up = self.tree.candidates(segs[:-1])  # the only device of a wrapper cell: the layout draws the wrapper
                    if up[0] and not self.tree.missing:
                        got, level, why = up
                if not got:
                    alt = names.expand_dots(segs)
                    if alt:
                        got, level, why = self.tree.candidates(alt)
                if got:
                    hit = (got, 'name', level)
                else:
                    self.reason[path] = why
            if hit is not None:
                self.match[path] = hit
        # a layout instance holds one schematic device: the better-named claim keeps it
        claims = collections.defaultdict(list)
        for path, (paths, how, level) in self.match.items():
            for p in paths:
                claims[p].append(path)
        rank = {'file': 0, 'lvs': 1, 'name': 2}
        for p, owners in claims.items():
            if len(owners) < 2 or p in self.drawn:
                continue
            depth = len(self.tree.segs[p])
            owners.sort(key=lambda s: (rank[self.match[s][1]], self.match[s][2] or 0,
                                       abs(len(s.split('/')) - depth)))
            for s in owners[1:]:
                paths, how, level = self.match[s]
                if how != 'name':
                    continue
                rest = [q for q in paths if q != p]
                if rest:
                    self.match[s] = (rest, how, level)
                else:
                    self.match.pop(s)
                    self.reason[s] = 'its layout instance %s belongs to %s' % (p, owners[0])
        self._ancestors()

    def _drawn_gates(self, spots):
        """Transistors drawn as polygons (standard cells, stream files): ``{schematic: [pseudo instance]}``.

        The cross reference gives the position of every finger. Where that is a gate outside any device instance of
        the layout, the gate itself is the device: its edges to diffusion and poly are the contacts, and the wiring of
        the cell stays wiring."""
        ix = self.ix
        gates = np.nonzero(ix.r_gate)[0]
        if not len(gates) or not spots:
            return {}
        ideal = set(ix.ideal_roots)
        shape_path = self.session.layout.shape_path
        grid = GridIndex(ix.R[gates])
        order = [(name, x, y, p) for name, rows in spots.items() for x, y, p in rows]
        pts = np.array([[x, y, x, y] for _, x, y, _ in order], dtype=float)
        q, k = grid.query_pairs(pts, pad=SPOT)
        near = {}
        for i, g in zip(q.tolist(), gates[k].tolist()):
            near.setdefault(i, []).append(g)
        a, b = grid.self_pairs(pad=TOL)                  # the pieces one gate was cut into
        same = ix.r_layer[gates[a]] == ix.r_layer[gates[b]] if len(a) else np.zeros(0, dtype=bool)
        whole = components(len(gates), a[same], b[same]) if len(a) else np.arange(len(gates))
        members = collections.defaultdict(list)
        for i, w in enumerate(whole.tolist()):
            members[w].append(int(gates[i]))
        at = dict((int(g), i) for i, g in enumerate(gates))
        out = {}
        for i, (name, x, y, path) in enumerate(order):
            hits = near.get(i)
            if not hits or (path and self._in(path, ideal)):
                continue
            g = hits[0]
            holder = str(shape_path[ix.r_shape[g]] or self.tree.root)
            if self._in(holder, ideal):
                continue
            key = '%s@%.3f,%.3f' % (holder, x, y)
            self.drawn[key] = members[int(whole[at[g]])]
            self.tree.segs.setdefault(key, self.tree.split(holder))
            out.setdefault(name, []).append(key)
        return out

    @staticmethod
    def _in(path, roots):
        while path:
            if path in roots:
                return True
            path = path.rsplit('/', 1)[0] if '/' in path else ''
        return False

    def _compared_block(self, loose):
        """The schematic block the comparison was run on: the prefix that makes most of its names match."""
        votes = collections.Counter()
        for path in self.inst:
            segs = path.split('/')
            for k in range(len(segs)):
                if loose.get(segs[k:]):
                    votes['/'.join(segs[:k])] += 1
        best = max(votes.items(), key=lambda v: (v[1], -len(v[0])))[0] if votes else ''
        return best.split('/') if best else []

    def _ancestors(self):
        used = set()
        for path in self.match:
            segs = path.split('/')
            for k in range(1, len(segs)):
                used.add('/'.join(segs[:k]))
        taken = set(p for paths, _, _ in self.match.values() for p in paths)
        todo = [p.split('/') for p in self.inst if p not in self.match]
        by_block = collections.defaultdict(list)
        for segs in todo:
            for k in range(1, len(segs)):
                by_block['/'.join(segs[:k])].append('/'.join(segs))
        # the deepest blocks first: what lands on an inner block keeps its siblings off the outer one
        for up in sorted(by_block, key=lambda b: (-b.count('/'), b)):
            if up in used:
                continue
            open_ = [p for p in by_block[up] if p not in self.match]
            if not open_:
                continue
            got, level, _ = self.tree.candidates(up.split('/'))
            if len(got) != 1 or got[0] in taken or any(t.startswith(got[0] + '/') for t in taken):
                continue
            taken.add(got[0])
            for path in open_:
                self.match[path] = (got, 'name', level)
                self.inst[path]['via'] = up
                self.reason.pop(path, None)
            segs = up.split('/')
            for k in range(1, len(segs) + 1):
                used.add('/'.join(segs[:k]))

    # -------------------------------------------------------------- regions
    def _regions(self):
        ix, e = self.ix, self._earlier
        if e is not None:
            self.regions = [dict(r, wire=w) for r, w in zip(e.regions, e._drawn_as_wire)]
            for name in ('scope_kind', 'unclaimed', 'owner', '_owner_memo'):
                setattr(self, name, getattr(e, name))
            src = self._change.shape_src
            region = np.where(src >= 0, e.shape_region[src], -1)
            for i in np.nonzero(src < 0)[0].tolist():
                region[i] = self.owner_of(self.session.layout.shape_path[i])
            self._regions_of_rects(region)
            return
        owner = {}
        self.regions = []                                # {'paths', 'members', 'kinds', 'wire'}
        for path, (paths, how, _) in self.match.items():
            rid = None
            for p in paths:
                if p in owner:
                    rid = owner[p]
            if rid is None:
                rid = len(self.regions)
                self.regions.append({'paths': [], 'members': [], 'kinds': set(), 'wire': False, 'how': how})
            reg = self.regions[rid]
            reg['members'].append(path)
            reg['kinds'].add(self.inst[path]['kind'])
            for p in paths:
                if p not in owner:
                    owner[p] = rid
                    reg['paths'].append(p)
        scopes = self.session.layout.device_scopes
        if isinstance(scopes, list):
            scopes = dict((s.get('hierPath', ''), s) for s in scopes if isinstance(s, dict))
        self.scope_kind = dict((p, str((i or {}).get('kind') or '').lower()) for p, i in (scopes or {}).items()
                               if isinstance(i, dict))
        # devices of the layout that no schematic instance claimed: still opaque, no current known
        mapped = set(owner)
        above = set()
        for p in mapped:
            while '/' in p:
                p = p.rsplit('/', 1)[0]
                above.add(p)
        self.unclaimed = []
        for p in sorted(ix.ideal_roots, key=lambda q: q.count('/')):
            if p in owner or p in above or p == self.tree.root:
                continue
            q, inside = p, False
            while '/' in q:
                q = q.rsplit('/', 1)[0]
                if q in owner:
                    inside = True
                    break
            if inside:
                continue
            kind = self.scope_kind.get(p, '')
            wire = kind in LAYOUT_WIRE_KINDS
            owner[p] = len(self.regions)
            self.regions.append({'paths': [p], 'members': [], 'kinds': set([kind]), 'wire': wire, 'how': None})
            self.unclaimed.append(p)
        self.owner = owner
        self._owner_memo = {}
        paths, code = self.session.layout.codes('path')
        self._regions_of_rects(np.array([self.owner_of(p) for p in paths] or [-1], dtype=np.int64)[code])

    def _regions_of_rects(self, shape_region):
        ix, owner = self.ix, self.owner
        self._drawn_as_wire = [r['wire'] for r in self.regions]
        self.shape_region = shape_region
        self.rect_region = shape_region[ix.r_shape]
        self.is_drawn = np.zeros(len(self.regions) + 1, dtype=bool)
        for key, rects in self.drawn.items():
            if key in owner:
                self.rect_region[rects] = owner[key]
                self.is_drawn[owner[key]] = True

    def _contacts(self):
        """Every place where a device interior meets wiring of the same connected piece."""
        ix = self.ix
        inside = self.rect_region >= 0
        gate = ix.r_gate & ~inside
        outside = ~inside & ~gate
        drawn = self.is_drawn
        c_reg, c_ext, c_int, c_box, c_w, c_cut = [], [], [], [], [], []

        def add(i_ids, e_ids, cut_side):
            if not len(i_ids):
                return
            a, b = ix.R[i_ids], ix.R[e_ids]
            x0, y0 = np.maximum(a[:, 0], b[:, 0]), np.maximum(a[:, 1], b[:, 1])
            x1, y1 = np.minimum(a[:, 2], b[:, 2]), np.minimum(a[:, 3], b[:, 3])
            dx, dy = x1 - x0, y1 - y0
            # a drawn gate ends where source and drain begin: different nets, one device
            ok = ((ix.comp[i_ids] == ix.comp[e_ids]) | drawn[self.rect_region[i_ids]]) & (dx >= -TOL) & (dy >= -TOL) & ((dx > TOL) | (dy > TOL))
            if cut_side:
                ok &= (dx > TOL) & (dy > TOL)
            if not ok.any():
                return
            w = np.maximum(dx, 0.01) * np.maximum(dy, 0.01)      # abutting edges count as a 10 nm strip
            c_reg.append(self.rect_region[i_ids[ok]])
            c_ext.append(e_ids[ok])
            c_int.append(i_ids[ok])
            c_box.append(np.stack([x0, y0, np.maximum(x1, x0), np.maximum(y1, y0)], axis=1)[ok])
            c_w.append(w[ok])
            c_cut.append(np.full(int(ok.sum()), cut_side))
        ext_grid = {}
        int_ids = {}
        for lid, layer in enumerate(ix.layers):
            ids = ix.layer_rects[lid]
            e = ids[outside[ids]]
            ext_grid[lid] = (e, GridIndex(ix.R[e]))
            int_ids[lid] = ids[inside[ids]]
        for lid, layer in enumerate(ix.layers):
            if layer.is_conductor:
                i = int_ids[lid]
                e, grid = ext_grid[lid]
                if len(i) and len(e):
                    q, k = grid.query_pairs(ix.R[i], pad=TOL)
                    add(i[q], e[k], 0)
                for cutter in layer.cut_by:              # source and drain next to a drawn gate
                    i = int_ids.get(ix.layer_id.get(cutter), np.zeros(0, dtype=np.int64))
                    i = i[drawn[self.rect_region[i]]]
                    if len(i) and len(e):
                        q, k = grid.query_pairs(ix.R[i], pad=TOL)
                        add(i[q], e[k], 0)
                continue
            for end in layer.lower + layer.upper:
                eid = ix.layer_id.get(end)
                if eid is None or not ix.layers[eid].is_conductor:
                    continue
                i = int_ids[lid]                         # device cut landing on wiring
                e, grid = ext_grid[eid]
                if len(i) and len(e):
                    q, k = grid.query_pairs(ix.R[i], pad=TOL)
                    add(i[q], e[k], 1)
                e, grid = ext_grid[lid]                  # wiring cut landing on device metal
                i = int_ids[eid]
                if len(i) and len(e):
                    q, k = grid.query_pairs(ix.R[i], pad=TOL)
                    add(i[q], e[k], 2)
        cat = lambda v, dt: np.concatenate(v) if v else np.zeros(0, dtype=dt)
        self.c_region = cat(c_reg, np.int64)
        self.c_rect = cat(c_ext, np.int64)
        self.c_inner = cat(c_int, np.int64)
        self.c_box = np.concatenate(c_box) if c_box else np.zeros((0, 4))
        self.c_weight = cat(c_w, float)
        self.c_kind = cat(c_cut, np.int64)               # 0 metal on metal, 1 device cut, 2 wiring cut
        self._touch(ix.comp, ix.n_comp)

    def _touch(self, label, n):
        self.c_comp = label[self.c_rect] if len(self.c_rect) else np.zeros(0, dtype=np.int64)
        self.touched = collections.defaultdict(dict)     # region -> {piece: contact area}
        if len(self.c_region):
            code = self.c_region * (n + 1) + self.c_comp
            uniq, inv = np.unique(code, return_inverse=True)
            for u, w in zip(uniq, np.bincount(inv, weights=self.c_weight)):
                self.touched[int(u // (n + 1))][int(u % (n + 1))] = float(w)

    def _split(self):
        """Circuit nodes (*fine* pieces) and solvable metal (*solve* pieces); see ``connect``."""
        ix = self.ix
        nr = len(self.regions)
        wire = np.array([r['wire'] for r in self.regions] + [False], dtype=bool)
        body = np.zeros(nr + 1, dtype=bool)
        for k, reg in enumerate(self.regions):
            drawn = any(self.scope_kind.get(p) == 'resistor' for p in reg['paths'])
            body[k] = not reg['wire'] and (reg['kinds'] == set(('res',)) or drawn or self._closes(k, reg))
        self.wire = wire
        fine, solve, pf, ps = connect.split(ix, wire[self.rect_region], body[self.rect_region])
        self.rect_fine, self.rect_solve = fine, solve
        self.n_fine, self.n_solve = len(pf), len(ps)
        self.fine_parent, self.solve_parent = pf, ps
        self.solve_of = np.full(self.n_fine, -1, dtype=np.int64)
        m = fine >= 0
        self.solve_of[fine[m]] = solve[m]
        self._touch(fine, self.n_fine)
        self._name_pieces()

    def _closes(self, rid, reg):
        """A capacitor or film device whose terminals are one piece of metal: its plate or film is on a layer the
        technology does not have, so the cuts inside seem to join the nets. The interior is no connection then."""
        if not reg['members'] or reg['kinds'] & set(('mos', 'bjt', 'diode', 'ind')):
            return False
        rms = {}
        for m in reg['members']:
            for _, _, net, r in self.inst[m]['terms']:
                rms[net] = max(rms.get(net, 0.0), r)
        plates = sorted(rms, key=lambda n: -rms[n])[:2]      # a third net is a ground pin: it may have no metal here
        pieces = set(self.touched.get(rid) or ())
        for c in list(pieces):                               # ... or a guard ring, which carries the name of its net
            told = set(names.segment(p.get('net') or p['name']) for p in self.ix.pins_by_comp.get(c, ())
                       if self._depth(p.get('hierPath')) == 0)
            here = [n for n in rms if names.segment(n) in told]
            if here and not set(here) & set(plates):
                pieces.discard(c)
        if len(plates) < 2 or len(pieces) != 1:
            return False
        ids = np.nonzero(self.rect_region == rid)[0]
        lab = components(len(ids), *connect.edges(self.ix, ids))
        at = (self.c_region == rid) & np.isin(self.c_comp, list(pieces))
        inner = lab[np.searchsorted(ids, self.c_inner[at])]
        return 0 < len(np.unique(inner)) < 2 * max(1, len(reg['paths']))

    def _depth(self, path):
        """0 for the top cell itself, 1 for its instances, ..."""
        path = str(path or '')
        if not path or path == self.tree.root:
            return 0
        return path.count('/') + (0 if path.startswith(self.tree.root + '/') or not self.tree.root else 1)

    def _name_pieces(self):
        """Names per circuit node. A name found below the top cell is local to the cell it comes from: it is
        qualified with its path and never joins two pieces."""
        ix, fine = self.ix, self.rect_fine
        layout = self.session.layout
        moved = np.unique(ix.comp[(fine != ix.comp)])
        is_moved = np.zeros(ix.n_comp, dtype=bool)
        is_moved[moved] = True
        self.pins_of = {}
        for c, pins in ix.pins_by_comp.items():
            if not is_moved[c]:
                self.pins_of[int(c)] = pins
                continue
            for p in pins:                               # which node of a split net the pin sits on
                lid = ix.layer_id.get(p['layer'])
                if lid is None:
                    continue
                ids = ix.layer_rects[lid]
                b = np.asarray(p['bbox'], dtype=float)
                r = ix.R[ids]
                hit = ids[(np.minimum(r[:, 2], b[2]) - np.maximum(r[:, 0], b[0]) >= -TOL)
                          & (np.minimum(r[:, 3], b[3]) - np.maximum(r[:, 1], b[1]) >= -TOL)]
                for f in set(fine[hit[ix.comp[hit] == c]].tolist()):
                    if f >= 0:
                        self.pins_of.setdefault(int(f), []).append(p)
        best = {}                                        # piece -> (depth, inside a device, path, name)
        self.local_names = collections.defaultdict(set)  # piece -> {(path, name)}

        def offer(f, path, name):
            path = str(path or '')
            d = self._depth(path)
            inside = self.owner_of(path) >= 0
            key = (inside, d, path, name)
            if f not in best or key < best[f]:
                best[f] = key
            if d:
                self.local_names[f].add((path, name))
        named = layout.flag('net', bool)
        sel = np.nonzero(named[ix.r_shape] & (fine >= 0))[0]
        if len(sel):
            code = fine[sel] * (layout.n_shapes + 1) + ix.r_shape[sel]
            seen = set()
            for v in np.unique(code).tolist():
                f, sh = int(v // (layout.n_shapes + 1)), int(v % (layout.n_shapes + 1))
                k = (f, layout.shape_path[sh], layout.shape_net[sh])
                if k not in seen:
                    seen.add(k)
                    offer(*k)
        for f, pins in self.pins_of.items():
            for p in pins:
                offer(f, p.get('hierPath'), str(p.get('net') or p['name']))
        first = np.full(self.n_fine, np.iinfo(np.int64).max, dtype=np.int64)
        m = fine >= 0
        np.minimum.at(first, fine[m], ix.r_shape[m])
        self.fine_names = ['_s%d' % int(v) for v in first]
        self.top_named = np.zeros(self.n_fine, dtype=bool)
        head = self.tree.root + '/'
        for f, (inside, d, path, name) in best.items():
            if d == 0:
                self.fine_names[f] = name
                self.top_named[f] = True
            elif not inside:
                self.fine_names[f] = (path[len(head):] if path.startswith(head) else path) + '/' + name

    def owner_of(self, path):
        """Region of an instance path, -1 outside devices."""
        memo = self._owner_memo
        got = memo.get(path)
        if got is not None:
            return got
        q, rid = path, -1
        while q:
            if q in self.owner:
                rid = self.owner[q]
                break
            if '/' not in q:
                break
            q = q.rsplit('/', 1)[0]
        memo[path] = rid
        return rid

    def _classify_wire(self):
        ix = self.ix
        force_wire = set(filter(None, (self.tree.resolve(p) for p in self.user['wire'])))
        force_dev = set(filter(None, (self.tree.resolve(p) for p in self.user['device'])))
        soft = None
        for rid, reg in enumerate(self.regions):
            if any(p in force_dev for p in reg['paths']):
                reg['wire'] = False
                continue
            if any(p in force_wire for p in reg['paths']):
                reg['wire'] = True
                continue
            if any(self.scope_kind.get(p) in LAYOUT_WIRE_KINDS for p in reg['paths']):
                reg['wire'] = True
                continue
            if not reg['members']:
                continue
            kinds = reg['kinds']
            if kinds <= set(('mos', 'bjt', 'diode', 'port')) or 'mos' in kinds:
                continue
            touched = self.touched.get(rid) or {}
            nets = set(t[2] for m in reg['members'] for t in self.inst[m]['terms'])
            if soft is None:                             # poly / diffusion inside a device: not plain metal
                hard = np.array([l.is_conductor and l.kind != 'metal' for l in ix.layers], dtype=bool)
                soft = set()
                m = (self.rect_region >= 0) & hard[ix.r_layer] if len(ix.layers) else np.zeros(0, dtype=bool)
                for r, c in set(zip(self.rect_region[m].tolist(), ix.comp[m].tolist())):
                    soft.add((r, c))
            metal = touched and not any((rid, c) in soft for c in touched)
            if kinds & set(WIRE_KINDS):                  # the shield or guard ring of a coil may well be poly or diffusion
                reg['wire'] = not touched or any((rid, c) not in soft for c in touched)
            elif 'cap' not in kinds and metal and len(nets) >= 2 * len(touched):
                reg['wire'] = True

    # -------------------------------------------------------------- nets
    def _nets(self):
        on = collections.defaultdict(lambda: collections.defaultdict(list))   # net -> region -> [(row, terminal)]
        self.region_of_inst = {}
        for rid, reg in enumerate(self.regions):
            for m in reg['members']:
                self.region_of_inst[m] = rid
                for row, term, net, _ in self.inst[m]['terms']:
                    on[net][rid].append((row, term))
        self.on = on
        pin_comp = collections.defaultdict(set)          # (region, TERMINAL) -> comps
        top_pins = collections.defaultdict(set)          # top-level pin / label name -> comps
        for c, pins in self.pins_of.items():
            for p in pins:
                path = str(p.get('hierPath') or '')
                rid = self.owner_of(path)
                if rid >= 0:
                    pin_comp[(rid, names.segment(p['name']))].add(c)
                elif self._depth(path) == 0:
                    top_pins[names.segment(p['name'])].add(c)
                    if p.get('net'):
                        top_pins[names.segment(p['net'])].add(c)
        # a label over fill or an unconnected scrap names that metal too: only pieces that devices touch count, if any
        in_use = set(c for t in self.touched.values() for c in t)
        for key, pieces in list(top_pins.items()):
            if pieces & in_use and pieces - in_use:
                for c in pieces - in_use:
                    self.top_named[c] = False
                    self.fine_names[c] = '_s%d' % int(np.nonzero(self.rect_fine == c)[0][0])
                top_pins[key] = pieces & in_use
        self.top_pins = top_pins
        self.top_pieces = set(c for cs in top_pins.values() for c in cs)
        by_name = collections.defaultdict(set)
        for c, n in enumerate(self.fine_names):
            if self.top_named[c]:
                by_name[names.flat_bus(names.segment(n))].add(c)
        local = collections.defaultdict(list)            # local net name -> [(piece, segments of its cell)]
        for c, rows in self.local_names.items():
            for path, n in rows:
                if self.owner_of(path) < 0:
                    local[names.flat_bus(names.segment(n))].append((c, self.tree.split(path)))
        given = dict((k, v) for k, v in self.lvs_nets.items())
        given.update(self.user['nets'])
        given = dict((names.segment(k), v) for k, v in given.items())
        wire = [r['wire'] for r in self.regions]
        ports = collections.defaultdict(list)
        for p in self.wave.ports:
            ports[str(p.get('net') or p['name'])].append(p)
        nets = list(on) + [n for n in ports if n not in on]
        self.net_comps = {}                              # schematic net -> {comp: how}
        used = collections.defaultdict(dict)             # region -> {comp: net}
        score = {}
        for s in nets:
            key = names.segment(s)
            sc = collections.Counter()
            strong = {}
            if key in given:
                for lay in given[key]:
                    comps = by_name.get(names.flat_bus(names.segment(lay))) or []
                    for c in comps:
                        strong[c] = 'file' if key in dict((names.segment(k), 1) for k in self.user['nets']) else 'lvs'
            named = set(by_name.get(names.flat_bus(key), ())) | set(top_pins.get(key, ()))
            for p in ports.get(s, ()):
                named |= set(top_pins.get(names.segment(p['name']), ()))
            regs = [r for r in on.get(s, {}) if self.touched.get(r)]
            hit = set()
            for r in regs:
                for c in self.touched[r]:
                    hit.add(c)
                    if not wire[r]:
                        sc[c] += 1.0
                for _, term in on[s][r]:
                    pc = pin_comp.get((r, names.segment(term)), set()) & set(self.touched[r])
                    for c in pc:
                        sc[c] += 2.0 / len(pc)
            top_level = '/' not in s
            for c in named:
                if top_level and (c in hit or not regs or c in top_pins.get(key, ())):
                    strong.setdefault(c, 'name')
            segs = names.split_path(s)
            for c, cell in local.get(names.flat_bus(segs[-1]), ()):         # drawn name of an internal net
                if c in hit or not regs:
                    k = 0
                    for seg in segs[:-1]:
                        k += any(names.same(seg, x) is not None for x in cell)
                    sc[c] += 0.75 * (1.0 + (k == len(segs) - 1)) / 2.0
            if strong:
                self.net_comps[s] = strong
                for r in regs:
                    for c in strong:
                        if c in self.touched[r]:
                            used[r][c] = s
            else:
                score[s] = (sc, [r for r in regs if not wire[r]] or regs)
        ambiguous = {}
        while score:
            ranked = []
            for s, (sc, regs) in score.items():
                best = []
                for c, v in sc.items():
                    for r in regs:                       # a piece another net of the same device owns
                        if c in used[r] and used[r][c] != s and c in self.touched[r]:
                            v -= 1.5
                    best.append((v, c))
                best.sort(key=lambda t: (-t[0], t[1]))
                if not best or best[0][0] <= 0:
                    ranked.append((-1.0, 0.0, s, None, 0))
                    continue
                margin = best[0][0] - (best[1][0] if len(best) > 1 else 0.0)
                full = best[0][0] >= len(regs)
                ties = sum(1 for v, _ in best if v == best[0][0])
                ranked.append((margin, 1.0 if full else 0.0, s, best[0][1], ties))
            ranked.sort(key=lambda t: (-t[0], -t[1], str(t[2])))
            sure = [r for r in ranked if r[0] >= 0.75 and r[3] is not None]
            if not sure:
                sure = ranked[:1]
            for margin, _, s, c, ties in sure:
                sc, regs = score.pop(s)
                if c is None:
                    continue
                self.net_comps[s] = {c: 'connectivity'}
                if ties > 1:
                    ambiguous[s] = ties
                for r in regs:
                    if c in self.touched[r]:
                        used[r].setdefault(c, s)
                if margin < 0.75:
                    break
        # a multiplied block drawn several times has one piece of each internal net per copy; pieces that meet
        # the same pins of the same (multiplied) devices are the same net
        touches = collections.defaultdict(set)           # piece -> {(region, pin)}
        for (r, pin), comps in pin_comp.items():
            if not wire[r] and len(self.regions[r]['paths']) > 1:
                for c in comps:
                    touches[c].add((r, pin))
        taken = dict((c, s) for s, comps in self.net_comps.items() for c in comps)
        owner = dict((frozenset(touches[c]), s) for c, s in taken.items() if touches.get(c))
        for c, pins in touches.items():
            s = owner.get(frozenset(pins))
            if s is not None and c not in taken:
                self.net_comps[s][c] = 'connectivity'
                for r, _ in pins:
                    used[r].setdefault(c, s)
        # nets drawn in several pieces: a device terminal left alone with one free piece
        for s, regs in on.items():
            have = self.net_comps.get(s)
            for r in regs:
                touched = self.touched.get(r)
                if not touched or wire[r] or (have and set(have) & set(touched)):
                    continue
                free = [c for c in touched if c not in used[r]]
                pin = set()
                for _, term in regs[r]:
                    pin |= pin_comp.get((r, names.segment(term)), set()) & set(free)
                open_nets = [n for n in on if r in on[n] and not (set(self.net_comps.get(n) or {}) & set(touched))]
                pick = list(pin) if len(pin) == 1 else (free if len(free) == 1 and len(open_nets) == 1 else [])
                if pick:
                    self.net_comps.setdefault(s, {})[pick[0]] = 'connectivity'
                    have = self.net_comps[s]
                    used[r][pick[0]] = s
        self.ambiguous = ambiguous
        self.ports = ports

    # -------------------------------------------------------------- results
    def _finish(self):
        placed = 0.0
        total = 0.0
        rms_of = {}
        for rec in self.inst.values():
            for row, _, _, r in rec['terms']:
                rms_of[row] = r
        self.injections = collections.defaultdict(list)  # (region, schematic net) -> matrix rows
        self.lost_terms = []
        pending = []
        self.shorts = []                                 # zero-ohm links between names of one conductor
        for path, rec in self.inst.items():
            total += rec['rms']
            if path not in self.match:
                if self._is_short(rec):
                    self.shorts.append(path)
                    placed += rec['rms']
                continue
            reg = self.regions[self.region_of_inst[path]]
            if reg['wire']:
                placed += rec['rms']
        for s, regs in self.on.items():
            comps_s = self.net_comps.get(s) or {}
            for r, terms in regs.items():
                if self.regions[r]['wire']:
                    continue
                rows = [row for row, _ in terms]
                w = sum(rms_of[row] for row in rows)
                comps = [c for c in comps_s if c in self.touched.get(r, {})]
                if not comps:
                    why = ('the device touches no wiring at all' if not self.touched.get(r) else
                           'no layout net was found for %s' % s if not comps_s else
                           'the device does not touch net %s with metal (bulk / well terminal?)' % s)
                    self.lost_terms.append({'instance': self.inst[self.regions[r]['members'][0]]['name'], 'net': s,
                                            'terminals': [t for _, t in terms], 'rmsA': w, 'reason': why})
                    continue
                placed += w
                pending.append((r, comps, s, rows))
        # solve units: pieces tied together by a shared layout name or a shared schematic net
        a, b = [], []
        ties = collections.defaultdict(list)
        for f in np.nonzero(self.top_named & (self.solve_of >= 0))[0]:
            ties[self.fine_names[f]].append(int(self.solve_of[f]))
        groups = list(ties.values()) + [sorted(int(self.solve_of[f]) for f in comps) for comps in self.net_comps.values()]
        for c in groups:
            a += c[:-1]
            b += c[1:]
        self.unit_of = components(self.n_solve, np.asarray(a, dtype=np.int64), np.asarray(b, dtype=np.int64))
        for s, comps in self.net_comps.items():          # an unnamed or locally named piece shows its circuit name
            for c in comps:
                if not self.top_named[c]:
                    self.fine_names[c] = s
        self._islands()
        self.net_of_piece = {}                           # (region, fine piece) -> schematic net
        for s, regs in self.on.items():
            for r in regs:
                for c in self.net_comps.get(s) or ():
                    if c in self.touched.get(r, {}) and (r, s) not in self.apart:
                        self.net_of_piece.setdefault((r, c), s)
        for r, comps, s, rows in pending:
            # two nets of the circuit on one piece of metal share a node unless the device tells them apart
            key = s if (r, s) in self.apart else self._node_key(r, comps, s)
            self.injections[(r, key)].extend(rows)
        ideal = 0.0                                      # wiring parasitics written back into the netlist
        for p, rec in self.inst.items():
            if p not in self.match and p not in self.shorts and rec['master'].lower() in IDEAL:
                self.reason[p] = 'an ideal %s of the netlist: nothing is drawn for it (wiring parasitics written back?)' \
                    % IDEAL[rec['master'].lower()]
                ideal += rec['rms']
        self.unmatched = [{'instance': self.inst[p]['name'], 'kind': self.inst[p]['kind'], 'rmsA': self.inst[p]['rms'],
                           'reason': self.reason.get(p, 'not found')} for p in self.inst if p not in self.match and p not in self.shorts]
        self.unmatched.sort(key=lambda r: -r['rmsA'])
        self.lost_terms.sort(key=lambda r: -r['rmsA'])
        self.coverage = {'currentRmsFraction': placed / total if total > 0 else 1.0, 'placedRmsA': placed,
                         'totalRmsA': total, 'idealRmsA': ideal, 'instancesMatched': len(self.match) + len(self.shorts), 'instances': len(self.inst),
                         'netsMatched': sum(1 for s in self.on if self.net_comps.get(s)), 'nets': len(self.on)}
        self.digest = self._digest()

    def _is_short(self, rec):
        """An instance without geometry whose nets are one piece of metal in the layout."""
        nets = set(t[2] for t in rec['terms'])
        metal = [set(int(self.solve_of[c]) for c in self.net_comps.get(n) or ()) for n in nets]
        return len(nets) > 1 and rec['kind'] not in ('mos', 'bjt', 'cap', 'diode') and all(metal) \
            and bool(set.intersection(*metal))

    def _islands(self):
        """Two terminals of one device on the same piece of metal (a coil drawn as plain wiring joins them):
        the parts of the device interior that are not connected to each other tell their contacts apart."""
        ix = self.ix
        self.net_ids = dict((s, k) for k, s in enumerate(self.on))
        self.net_list = list(self.on)
        self.c_net = np.full(len(self.c_region), -1, dtype=np.int64)
        self.apart = set()
        shared = collections.defaultdict(list)
        for s, regs in self.on.items():
            for r in regs:
                if not self.regions[r]['wire']:
                    for c in self.net_comps.get(s) or ():
                        if c in self.touched.get(r, {}):
                            shared[(r, c)].append(s)
        for (r, c), nets in shared.items():
            if len(nets) < 2:
                continue
            ids = np.nonzero((self.rect_region == r) & ((self.rect_fine == c) | (
                (self.rect_fine < 0) & (ix.comp == self.fine_parent[c]))))[0]     # < 0: interior taken out as a body
            a, b = connect.edges(ix, ids)
            lab = components(len(ids), a, b)
            mine = np.nonzero((self.c_region == r) & (self.c_comp == c))[0]
            of_contact = lab[np.searchsorted(ids, self.c_inner[mine])]
            said = {}                                    # island -> net, by the pin names of the device
            by_term = {}
            for s in nets:
                for _, term in self.on[s][r]:
                    by_term[names.segment(term)] = s
            for p in self.pins_of.get(c, []):
                s = by_term.get(names.segment(p['name']))
                lid = ix.layer_id.get(p['layer'])
                if s is None or lid is None or self.owner_of(str(p.get('hierPath') or '')) != r:
                    continue
                q = p['bbox']
                rr = ix.R[ids]
                on = (ix.r_layer[ids] == lid) & (np.minimum(rr[:, 2], q[2]) - np.maximum(rr[:, 0], q[0]) >= -TOL) \
                    & (np.minimum(rr[:, 3], q[3]) - np.maximum(rr[:, 1], q[1]) >= -TOL)
                for k in set(lab[on].tolist()):
                    said.setdefault(k, s)
            left = [s for s in nets if s not in said.values()]
            free = [k for k in np.unique(of_contact).tolist() if k not in said]
            if len(left) == 1 and free:
                for k in free:
                    said[k] = left[0]
            got = set(said.get(k) for k in np.unique(of_contact).tolist())
            if len(got - set([None])) < 2:
                self.notes.append('%s: its terminals on %s meet on one piece of metal and cannot be told apart'
                                  % (', '.join(self.inst[m]['name'] for m in self.regions[r]['members'][:3]),
                                     ', '.join(nets[:4])))
                continue
            for k, i in zip(of_contact.tolist(), mine.tolist()):
                if said.get(k) is not None:
                    self.c_net[i] = self.net_ids[said[k]]
            for s in got - set([None]):
                self.apart.add((r, s))

    def _node_key(self, region, comps, net):
        for other in self.on:
            if region in self.on[other] and (region, other) not in self.apart and set(self.net_comps.get(other) or ()) & set(comps):
                return other
        return net

    def _digest(self):
        import hashlib
        body = json.dumps([sorted((k, v[0]) for k, v in self.match.items()),
                           sorted((k, sorted(v)) for k, v in self.net_comps.items()),
                           [r['wire'] for r in self.regions]], sort_keys=True)
        return hashlib.sha1(body.encode('utf-8')).hexdigest()

    def pieces_of(self, solve_ids):
        want = np.zeros(self.n_solve + 1, dtype=bool)
        want[np.asarray(list(solve_ids), dtype=np.int64)] = True
        return [int(f) for f in np.nonzero(want[self.solve_of])[0]]      # solve_of -1 reads the last entry

    def pieces_named(self, name):
        return [f for f, n in enumerate(self.fine_names) if n == name and self.solve_of[f] >= 0]

    def schematic_nets(self, comps):
        """Schematic nets with metal in these solve pieces."""
        comps = set(int(c) for c in comps)
        return sorted(s for s, cs in self.net_comps.items() if comps & set(int(self.solve_of[c]) for c in cs))

    def summary(self):
        level_text = {0: 'exact', 1: 'bus spelling', 2: 'netlister prefix', 3: 'prefix and bus spelling'}
        inst = []
        for path, rec in self.inst.items():
            if path not in self.match:
                continue
            paths, how, level = self.match[path]
            reg = self.regions[self.region_of_inst[path]]
            row = {'schematic': rec['name'], 'layout': list(paths), 'how': how, 'kind': rec['kind'], 'rmsA': rec['rms']}
            if how == 'name' and level:
                row['detail'] = level_text.get(level % 10, '') + (' (drawn copies)' if level >= 10 else '')
            if rec.get('via'):
                row['detail'] = 'through its parent block %s' % rec['via']
            if reg['wire']:
                row['role'] = 'wire'
            inst.append(row)
        for path in self.shorts:
            rec = self.inst[path]
            inst.append({'schematic': rec['name'], 'layout': [], 'how': 'connectivity', 'kind': rec['kind'],
                         'rmsA': rec['rms'], 'role': 'wire',
                         'detail': 'links names of one conductor: the metal itself carries its current'})
        nets = []
        for s, comps in sorted(self.net_comps.items()):
            row = {'schematic': s, 'layout': sorted(set(self.fine_names[c] for c in comps)),
                   'how': sorted(set(comps.values()))[0], 'pieces': len(comps)}
            if s in self.ambiguous:
                row['ambiguous'] = self.ambiguous[s]
            nets.append(row)
        lay = []
        for p in self.unclaimed:
            rid = self.owner[p]
            lay.append({'layout': p, 'cell': self.tree.cells.get(p, ''), 'kind': self.scope_kind.get(p) or 'device',
                        'reason': 'no schematic instance corresponds to it' if self.touched.get(rid)
                        else 'no schematic instance; it touches no wiring'})
        no_net = [{'net': s, 'reason': 'no layout conductor found (internal to a device, or not drawn)'}
                  for s in self.on if not self.net_comps.get(s)]
        return {'schema': MAP_SCHEMA, 'instances': inst, 'nets': nets,
                'unmatched': {'schematic': self.unmatched[:MAX_LISTED], 'layout': lay[:MAX_LISTED],
                              'terminals': self.lost_terms[:MAX_LISTED], 'nets': no_net[:MAX_LISTED],
                              'counts': {'schematic': len(self.unmatched), 'layout': len(lay),
                                         'terminals': len(self.lost_terms), 'nets': len(no_net)}},
                'missing': self.wave.missing[:MAX_LISTED], 'coverage': dict(self.coverage), 'notes': list(self.notes)}


def template(imap):
    """A user map file pre-filled with what was found: edit the rows that are wrong or empty."""
    s = imap.summary()
    return {'schema': MAP_SCHEMA,
            'instances': [{'schematic': r['schematic'], 'layout': r['layout']} for r in s['instances']]
            + [{'schematic': r['instance'], 'layout': []} for r in s['unmatched']['schematic']],
            'nets': [{'schematic': r['schematic'], 'layout': r['layout']} for r in s['nets']], 'wire': [], 'device': []}
