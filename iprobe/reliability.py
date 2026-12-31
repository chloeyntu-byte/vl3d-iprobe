"""Densities, limit ratios, per-net results and the table over all nets.

``State`` hangs on a layout session: it owns the waveform record, the instance map, the meshes (reused when
only the waveforms change) and the solutions (reused when only the limits change).
"""
from __future__ import division

import collections
import csv
import fnmatch
import hashlib
import io
import json
import os
import re
import threading
import time

import numpy as np

from probecore import jobs, progress as told
from probecore.digest import layout_digest
from probecore.errors import ProbeError
from probecore.jsonutil import plain, read_json_file
from probecore.session import Feature
from probecore.spatial import GridIndex

from . import limits as limmod, progress, waveforms
from .currents import NetMesh, NetSolution, RunTable
from .map import InstanceMap
from .runs import KIND_JUNCTION, KIND_NAMES
from .schema import RESULT_SCHEMA

try:
    from probecore.aliases import aliases
except ImportError:                    # a service without a shared table of names
    aliases = None

METRICS = limmod.METRICS
MESH_CACHE_CELLS = 400000         # mesh cells kept in memory per session
MAX_RUNS = 2000
NET_COST = 45                     # what any net takes, in rectangles: solving one takes about 7 ms + 0.16 ms per rectangle
_TABLES = collections.OrderedDict()      # content key -> {unit: record}, shared by sessions of one process
_TABLES_LOCK = threading.Lock()
APPROXIMATIONS = [
    'currents split by resistance only: no inductance, skin or proximity effect, so the crowding of radio '
    'frequency current at conductor edges is not included',
    'current density = current of the straight run / (its own drawn width x layer thickness)',
    'the current of a device splits over its contacts by contact area; metal inside devices is not analysed',
    'per-cut current = current of a cut array of at most one mesh tile / number of its cuts',
]


def _stamp(path):
    """Size and time of an input file, so that an edited one is read again."""
    try:
        stat = os.stat(path)
        return [stat.st_size, stat.st_mtime]
    except (TypeError, ValueError, OSError):
        return None


def _key(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode('utf-8')).hexdigest()


class State(Feature):
    """This pack's queries on one layout session."""

    def __init__(self, session):
        Feature.__init__(self, session)
        self.wave = None
        self.map = None
        self.bare = None
        self.lock = threading.RLock()
        self.meshes = collections.OrderedDict()
        self.solutions = collections.OrderedDict()
        self.records = {}
        self.job = None
        self.tech_doc = None
        self.kirchhoff = None
        self._tech_cache = None
        self._inputs = None

    # ------------------------------------------------------------- inputs
    def adopt(self, earlier, change):
        """The session of an edited layout starts with the record of the one it was made from. The devices are looked up in
        the new geometry (that is quick), so currents enter where the metal is now; what is known about nets that look
        the same comes back by content (``variants.recall``)."""
        if earlier.wave is None or earlier._inputs is None:
            return
        try:
            self.load(earlier.wave, tech=earlier.tech_doc, change=(earlier, change), **earlier._inputs[1])
            self._inputs = earlier._inputs
        except ProbeError:                                   # say so when it is asked for, not here
            self.wave = self.map = self._inputs = None

    def load(self, wave, user_map=None, lvs=None, tech=None, change=None):
        """``change``: ``(state, Change)`` of the session this one was edited from."""
        t0 = time.time()
        args = dict(user_map=user_map, lvs=lvs)
        progress.stage('read')
        wave = waveforms.load(wave)
        progress.stage('map')
        key = [wave.digest, args, [_stamp(p) for p in [user_map] + (list(lvs) if isinstance(lvs, (list, tuple)) else [lvs])]]
        again = self.wave is not None and self._inputs is not None and self._inputs[0] == key
        if again:
            imap = self.map
        elif change is not None and change[0]._inputs[0] == key:
            imap = InstanceMap(self.session, wave, user=user_map, lvs=lvs, earlier=change[0].map, change=change[1])
        else:
            imap = InstanceMap(self.session, wave, user=user_map, lvs=lvs)
        with self.lock:
            self._inputs = (key, args)
            if again:
                if tech is not None:
                    self.tech_doc = tech
                return self._loaded(t0)
            if self.job is not None and self.job.state == 'running':
                self.job.cancel()
            if self.map is None or imap.digest != self.map.digest:
                self.meshes.clear()
            else:                                            # same places: the meshes stay valid
                for mesh in self.meshes.values():
                    mesh.imap = imap
            self.wave, self.map = wave, imap
            self.solutions.clear()
            self.job = None
            if tech is not None:
                self.tech_doc = tech
            self.kirchhoff = wave.kirchhoff()
            self.key = _key('iprobe-1', layout_digest(self.session.layout), self.session.tech.to_dict(),
                            self.session.options, wave.digest, imap.digest)
            with _TABLES_LOCK:
                self.records = _TABLES.setdefault(self.key, {})
                _TABLES.move_to_end(self.key)
                while len(_TABLES) > 6:
                    _TABLES.popitem(last=False)
        self.share_names()
        return self._loaded(t0)

    def share_names(self):
        """The schematic's names for the metal, for the other packs on this layout session."""
        if aliases is None:
            return
        pieces, first = np.unique(self.map.rect_fine, return_index=True)
        shape = dict(zip(pieces.tolist(), self.session.ix.r_shape[first].tolist()))
        aliases(self.session).set('iprobe', [{'shape': shape[c], 'name': net} for net, comps in sorted(self.map.net_comps.items())
                                             for c in sorted(comps) if c in shape])

    def _loaded(self, t0):
        wave, imap = self.wave, self.map
        out = {'schema': RESULT_SCHEMA, 'kind': 'load', 'sessionId': self.session.id, 'waveforms': wave.summary(),
               'map': imap.summary(), 'coverage': dict(imap.coverage), 'kirchhoff': self.kirchhoff}
        out['placedBy'] = placed_by(imap.summary())
        out['timing'] = {'wallSeconds': round(time.time() - t0, 3)}
        return plain(out)

    def need_waveforms(self):
        if self.wave is None:
            raise ProbeError('IPR-E4009', 'no waveform file loaded (POST /iprobe/load first), and no terminals given')

    # ------------------------------------------------------------- units
    def unit_comps(self, unit):
        return [int(c) for c in np.nonzero(self.map.unit_of == unit)[0]]

    def units(self):
        """[(unit, name, comps)] of every net with wiring, largest names first."""
        ix, im = self.session.ix, self.map
        inside = im.rect_region >= 0
        cond = np.array([l.kind == 'metal' for l in ix.layers], dtype=bool)
        ok = (~inside | im.wire[im.rect_region]) & ~ix.r_gate & cond[ix.r_layer] & (im.rect_solve >= 0)
        rects = np.bincount(im.rect_solve[ok], minlength=im.n_solve)
        used = np.zeros(im.n_solve + 1, dtype=bool)          # metal that something connects to or that has a name
        used[im.solve_of[im.c_comp]] = True
        named = im.top_named.copy()                          # a name inside a cell alone does not make a net
        for comps in im.net_comps.values():
            named[list(comps)] = True
        used[im.solve_of[named]] = True
        rows = []
        for unit in np.unique(im.unit_of):
            comps = np.nonzero(im.unit_of == unit)[0]
            count = int(rects[comps].sum())
            if count and used[comps].any():                  # the rest is fill and dummies
                rows.append((int(unit), self.unit_name(comps, rects), [int(c) for c in comps], count))
        return rows

    def unit_name(self, comps, rects=None):
        """The name a designer would use: top-level pins first, then the shortest name in the layout."""
        im = self.map
        pool = im.pieces_of(comps)
        named = [f for f in pool if im.fine_names[f] and not im.fine_names[f].startswith('_s')]
        pool = named or pool
        pool.sort(key=lambda f: (not im.top_named[f], im.fine_names[f].count('/'), im.fine_names[f]))
        return im.fine_names[pool[0]] if pool else '_'

    def resolve_unit(self, net=None, indices=None):
        ix, im = self.session.ix, self.map
        if indices is not None and len(indices):
            shapes = np.asarray([int(i) for i in indices], dtype=np.int64)
            comps = im.rect_solve[np.isin(ix.r_shape, shapes)]
            comps = comps[comps >= 0]
            if not len(comps):
                raise ProbeError('RCP-E2001', 'the selected shapes have no conductor geometry known to the technology')
            return int(im.unit_of[np.bincount(comps).argmax()])
        if net is None:
            raise ProbeError('RCP-E2001', 'give a net name or shape indices')
        net = str(net)
        hit = im.pieces_named(net) or list(im.net_comps.get(net) or ())
        if hit:
            return int(im.unit_of[im.solve_of[hit[0]]])
        comps = ix.net_comps.get(net)                        # a name of the session: its largest part
        if comps:
            m = np.isin(im.rect_solve, np.nonzero(np.isin(im.solve_parent, comps))[0])
            got = im.rect_solve[m]
            if len(got):
                return int(im.unit_of[np.bincount(got).argmax()])
        for s in im.net_comps:                               # any spelling of a schematic net
            if s.lower() == net.lower():
                return self.resolve_unit(s)
        raise ProbeError('RCP-E2001', 'unknown net %s' % net)

    # ------------------------------------------------------------- solving
    def mesh(self, unit, cancelled=None):
        with self.lock:
            got = self.meshes.get(unit)
            if got is not None:
                self.meshes.move_to_end(unit)
                return got
        progress.step('mesh')
        mesh = NetMesh(self.session, self.map, self.unit_comps(unit), cancelled=cancelled)
        with self.lock:
            self.meshes[unit] = mesh
            while len(self.meshes) > 1 and sum(m.net.n_cells for m in self.meshes.values()) > MESH_CACHE_CELLS:
                self.meshes.popitem(last=False)
        return mesh

    def source_currents(self, mesh, unit):
        """Samples (sources x time) of the current each source sends *into* the net."""
        im, wave = self.map, self.wave
        cur = np.zeros((len(mesh.sources), wave.count))
        for k, s in enumerate(mesh.sources):
            if s['kind'] == 'device':
                rows = im.injections.get((s['region'], s['net']))
                if rows:
                    cur[k] = -wave.rows(rows).sum(axis=0)
            elif s['kind'] == 'port':
                cur[k] = wave.rows([s['row']])[0]
        return cur

    def solution(self, unit, cancelled=None):
        with self.lock:
            got = self.solutions.get(unit)
            if got is not None:
                self.solutions.move_to_end(unit)
                return got
        wave = self.wave
        mesh = self.mesh(unit, cancelled)
        progress.step('solve')
        sol = NetSolution(mesh, self.source_currents(mesh, unit), cancelled=cancelled)
        sol.table = RunTable(sol)
        with self.lock:
            if wave is self.wave:
                self.solutions[unit] = sol
                while len(self.solutions) > 1 and \
                        sum(s.mesh.net.n_cells for s in self.solutions.values()) > MESH_CACHE_CELLS:
                    self.solutions.popitem(last=False)
        return sol

    def limit_table(self, tech=None):
        own = self.session.tech_source
        if isinstance(own, str):
            own = self._tech_file(own)
        return limmod.layer_table(self.session.ix, tech if tech is not None else self.tech_doc, own)

    def _tech_file(self, path):
        cached = self._tech_cache
        if cached is None:
            try:
                cached = read_json_file(path)
            except (OSError, ValueError, EOFError):
                cached = {}
            self._tech_cache = cached
        return cached

    # ------------------------------------------------------------- one net
    def record(self, unit, cancelled=None):
        """Compact per-run / per-via maxima of one unit (what the table and the exports need)."""
        records, wave = self.records, self.wave
        rec = records.get(unit)
        if rec is None:
            rec = compact(self, unit, self.solution(unit, cancelled))
            if wave is self.wave:                            # another record may have been loaded meanwhile
                records[unit] = rec
        return rec

    def net(self, net=None, indices=None, metric='rms', time_s=None, tech=None, max_runs=MAX_RUNS, max_arrows=400,
            top_n=20, terminals=None, values_only=False, cancelled=None):
        t0 = time.time()
        if metric not in METRICS:
            raise ProbeError('IPR-E4001', 'metric must be avg, rms or peak')
        if terminals:
            return self.default_net(net, indices, terminals, metric, time_s, tech, max_runs, max_arrows, top_n)
        self.need_waveforms()
        unit = self.resolve_unit(net, indices)
        sol = self.solution(unit, cancelled)
        body = net_result(self, sol, self.unit_name(self.unit_comps(unit)), metric, time_s, self.limit_table(tech),
                          max_runs, max_arrows, top_n, values_only, self.wave)
        body['schematicNets'] = self.map.schematic_nets(self.unit_comps(unit))
        body['timing'] = {'wallSeconds': round(time.time() - t0, 4), 'meshSeconds': round(sol.mesh.t_build, 4),
                          'solveSeconds': round(sol.t_solve, 4)}
        return body

    def default_net(self, net, indices, terminals, metric, time_s, tech, max_runs, max_arrows, top_n):
        """No simulation: chosen terminals with given currents (one ampere from the first to the second)."""
        terminals = [dict(t) for t in terminals]
        if len(terminals) < 2:
            raise ProbeError('RCP-E2004', 'need at least two terminals')
        given = any(t.get(k) is not None for t in terminals
                    for k in ('currentA', 'currentAvgA', 'currentRmsA', 'currentPeakA'))
        if not given:
            terminals[0]['currentA'], terminals[1]['currentA'] = 1.0, -1.0
        specs = []
        for t in terminals:
            specs.append(terminal_spec(t))
        phase = 2.0 * np.pi * np.arange(64) / 64.0
        cur = []
        for t in terminals:
            now = float(t.get('currentA') or 0.0)
            avg = t.get('currentAvgA')
            rms = t.get('currentRmsA')
            if avg is None and rms is None:
                ph = t.get('phaseDeg')
                cur.append(np.full(64, now) if ph is None else now * np.cos(phase + np.radians(float(ph))))
                continue
            avg = float(avg or 0.0)
            amp = np.sqrt(max(2.0 * (float(rms or abs(avg)) ** 2 - avg ** 2), 0.0))
            cur.append(avg + amp * np.cos(phase + np.radians(float(t.get('phaseDeg') or 0.0))) * (-1 if now < 0 else 1))
        im = self.map or self.bare
        if im is None:
            im = self.bare = _bare_map(self.session)
        keep, self.map = self.map, im
        try:
            comps = self.unit_comps(self.resolve_unit(net, indices))
        finally:
            self.map = keep
        mesh = NetMesh(self.session, im, comps, extra_terminals=specs)
        full = np.zeros((len(mesh.sources), 64))
        for k, s in enumerate(mesh.sources):
            if s['kind'] == 'terminal':
                full[k] = cur[s['terminal']]
        sol = NetSolution(mesh, full)
        sol.table = RunTable(sol)
        table = self.limit_table(tech)
        if not given:                                        # one ampere is a unit, not a load: no ratios
            table = dict((k, dict(v, limits={}, perCutArea=None, limitsSource='none')) for k, v in table.items())
        body = net_result(self, sol, str(net) if net is not None else 'selection', metric, None, table, max_runs,
                          max_arrows, top_n, False, None)
        body['excitation'] = 'terminals' if given else 'default: 1 A from the first terminal to the second'
        body['lossW'] = metal_loss(sol)
        if len(terminals) == 2 and len(sol.source_rms) and sol.source_rms.max() > 0:
            body['resistanceOhm'] = body['lossW'] / float(sol.source_rms.max()) ** 2
        return plain(body)

    # ------------------------------------------------------------- all nets
    def start(self):
        """Background pass over every net (smallest first); returns the job or None when complete."""
        self.need_waveforms()
        with self.lock:
            if self.job is not None and self.job.state == 'running':
                return self.job
            todo = [u for u in sorted(self.units(), key=lambda u: u[3]) if u[0] not in self.records]
            total = len(todo)
            if not todo:
                return self.job
            wave, records = self.wave, self.records

            cost = lambda count: count + NET_COST
            work = float(sum(cost(u[3]) for u in todo)) or 1.0

            def run(job):
                job.task.enter('nets')
                job.task.left = lambda: (self.table_progress() or {}).get('etaS')
                job.progress(0, total)
                job.share, job.at, job.moved, job.alike = 0.0, None, time.time(), False
                for k, (unit, name, _, count) in enumerate(todo):
                    job.at = name
                    if job.cancelled() or wave is not self.wave:
                        break
                    try:
                        self.record(unit, job.cancelled)
                    except ProbeError as error:
                        if error.code == 'RCP-E0499':
                            raise
                        records[unit] = {'error': error.to_dict()}
                    except Exception as error:               # one odd net must not cost the others
                        records[unit] = {'error': {'code': 'RCP-E5000', 'message': '%s: %s' % (type(error).__name__,
                                                                                              error)}}
                    job.task.count(k + 1, detail='%d of %d nets' % (k + 1, total))
                    # they come by size: one much larger than all before it says nothing about its time beforehand
                    job.share, job.moved, job.alike = job.share + cost(count) / work, time.time(), cost(todo[-1][3]) <= 2 * cost(count)
                return {'nets': total}
            self.job = jobs.Job('iprobe-table', run)
            return self.job

    def table_progress(self):
        """The background pass as a client shows it: nets done and to do, share of the work, seconds left."""
        job = self.job
        if job is None or job.state != 'running':
            return None
        now, share, moved = time.time(), min(getattr(job, 'share', 0.0), 1.0), getattr(job, 'moved', job.started)
        out = {'stage': 'nets', 'done': job.done, 'total': job.total, 'fraction': round(share, 4), 'elapsedS': round(now - job.started, 2)}
        left = progress.remaining(moved - job.started, share, now - moved) if getattr(job, 'alike', False) else None
        if left is not None:
            out['etaS'] = left
        if getattr(job, 'at', None):
            out['detail'] = job.at
        return out

    def need_all(self):
        """After waiting for the background pass: every net has a result or its own error, or this is no table."""
        left = sum(1 for u in self.units() if u[0] not in self.records)
        if left:
            job = self.job
            if job is not None and job.state == 'error':
                raise ProbeError(job.error.get('code') or 'RCP-E5000', job.error.get('message') or 'the pass over the nets failed')
            raise ProbeError('IPR-E4009', 'the pass over the nets was stopped with %d still to solve; ask again' % left)

    def stop(self):
        """End the background pass; what is done stays."""
        if self.job is not None and self.job.state == 'running':
            self.job.cancel()
            self.job.wait(5.0)

    def rows(self, tech=None):
        """One row per net; nets still to be computed have ``state: 'pending'``."""
        table = self.limit_table(tech)
        out = []
        for unit, name, comps, count in self.units():
            row = {'net': name, 'unit': unit, 'rects': count, 'pieces': len(comps),
                   'schematicNets': self.map.schematic_nets(comps)}
            rec = self.records.get(unit)
            if rec is None:
                row['state'] = 'pending'
            elif rec.get('error'):
                row.update({'state': 'error', 'error': rec['error']})
            else:
                row['state'] = 'done'
                row.update(rate(rec, table))
            out.append(row)
        return out

    def table(self, sort=None, filt=None, page=0, page_size=100, tech=None, wait=False):
        t0 = time.time()
        self.need_waveforms()
        job = self.start()
        if wait and job is not None:
            with told.waiting(job.task):
                job.wait()
        rows = filter_rows(self.rows(tech), filt)
        rows = sort_rows(rows, sort)
        page, page_size = max(int(page or 0), 0), min(max(int(page_size or 100), 1), 5000)
        if wait:
            self.need_all()
        out = {'schema': RESULT_SCHEMA, 'kind': 'table', 'sessionId': self.session.id, 'total': len(rows),
               'page': page, 'pageSize': page_size, 'rows': rows[page * page_size:(page + 1) * page_size],
               'complete': not any(r['state'] == 'pending' for r in rows),
               'summary': table_summary(rows), 'limits': limmod.describe(self.limit_table(tech)),
               'coverage': dict(self.map.coverage), 'approximations': list(APPROXIMATIONS)}
        if self.job is not None:
            out['job'] = self.job.to_dict()
        out['timing'] = {'wallSeconds': round(time.time() - t0, 4)}
        return plain(out)

    def export(self, fmt='csv', tech=None, wait=True):
        self.need_waveforms()
        job = self.start()
        if wait and job is not None:
            progress.stage('nets')
            while job.state == 'running':
                progress.count(getattr(job, 'share', 0.0), 1.0, '%d of %d nets' % (job.done, job.total))
                job.wait(0.2)
        if wait:
            self.need_all()
        progress.stage('write')
        rows = sort_rows(self.rows(tech), None)
        table = self.limit_table(tech)
        placed, limits = self.map.summary(), limmod.describe(table)
        basis = {'technology': self.session.tech.name, 'placedBy': placed_by(placed), 'sampleS': self.wave.dt,
                 'limitsFrom': dict(collections.Counter(r['limitsSource'] for r in limits if r.get('limits'))),
                 'judged': sum(1 for r in rows if r.get('worstRatio') is not None), 'nets': len(rows)}
        if fmt == 'csv':
            return '# %s; %s\n' % (self.session.layout.cell or 'layout', basis_text(basis)) + export_csv(rows)
        doc = {'schema': RESULT_SCHEMA, 'kind': 'report', 'cell': self.session.layout.cell,
               'basis': basis,
               'waveforms': self.wave.summary(), 'coverage': dict(self.map.coverage),
               'unmatched': placed['unmatched'], 'kirchhoff': self.kirchhoff,
               'limits': limits, 'approximations': list(APPROXIMATIONS),
               'summary': table_summary(rows), 'nets': rows, 'violations': self.violations(table)}
        if fmt == 'json':
            return json.dumps(plain(doc), indent=1)
        if fmt == 'html':
            from .report import html_report
            return html_report(plain(doc))
        raise ProbeError('IPR-E4001', 'format must be csv, json or html')

    def violations(self, table, top=200, metrics=METRICS):
        """The most loaded runs and cut arrays of the whole layout, worst first."""
        out = []
        for unit, name, _, _ in self.units():
            rec = self.records.get(unit)
            if not rec or rec.get('error'):
                continue
            for item in worst_items(rec, table, top, metrics):
                item['net'] = name
                out.append(item)
        out.sort(key=lambda r: -r['ratio'])
        return out[:top]


def _bare_map(session):
    """A map without any simulated current, for the terminal-driven mode."""
    empty = waveforms.Waveforms({'terminals': [], 'ports': [], 'time': {'count': 1, 't0S': 0.0, 'dtS': 1.0}},
                                np.zeros((0, 1), dtype=np.float32))
    return InstanceMap(session, empty)


def terminal_spec(t):
    """Where a terminal of an excitation document sits, as ``probecore.rnet`` wants it."""
    if t.get('spec'):
        return t['spec']
    pin = t.get('pin')
    if pin:
        if not isinstance(pin, dict):
            return {'pin': str(pin)}
        return dict({'pin': pin.get('name')}, **({'hierPath': pin['hierPath']} if pin.get('hierPath') else {}))
    if t.get('shapeIndex') is not None:
        return {'shape': int(t['shapeIndex'])}
    at = t.get('at')
    if at:
        spec = {'point': [float(at['x']), float(at['y'])], 'tolerance': float(t.get('tolerance', 0.5))}
        layer = at.get('layer') or t.get('layer')
        return dict(spec, layer=layer) if layer else spec
    raise ProbeError('RCP-E2002', 'a terminal needs one of pin / shapeIndex / at; a net name does not locate it')


def metal_loss(sol):
    """Mean power (W) dissipated in the metal and cuts of a solved net; contacts to devices do not count."""
    if not sol.F.size:
        return 0.0
    cov = sol.shapes.dot(sol.shapes.T) / sol.shapes.shape[1]
    square = (sol.F.dot(cov) * sol.F).sum(axis=1)
    g = sol.mesh.net.eg
    return float((square[g > 0] / g[g > 0]).sum())


def state_of(session):
    return session.feature('iprobe', State)


# ====================================================================== densities and ratios
def compact(state, unit, sol):
    """Runs and vias as plain arrays; limits are applied later so that editing them costs nothing."""
    tab, runs, net = sol.table, sol.mesh.runs, sol.mesh.net
    ix = state.session.ix
    keep = np.nonzero(runs.kind != KIND_JUNCTION)[0]
    # a junction is wider than what feeds it; it only counts where nothing else covers the net
    if not len(keep):
        keep = np.arange(runs.n)
    sec = runs.sec_xy if len(runs.sec_xy) else np.zeros((1, 2))
    rec = {'layer': runs.layer[keep], 'width': runs.width[keep], 'length': runs.length[keep], 'kind': runs.kind[keep],
           'value': dict((m, tab.value[m][keep]) for m in METRICS),
           'at': dict((m, np.where((tab.where[m][keep] >= 0)[:, None], sec[tab.where[m][keep]],
                                   np.stack([0.5 * (runs.box[keep, 0] + runs.box[keep, 2]),
                                             0.5 * (runs.box[keep, 1] + runs.box[keep, 3])], axis=1)))
                      for m in METRICS)}
    groups = [g for g in range(len(net.groups)) if net.group_node[g] >= 0]
    box = np.array([net.groups[g]['bbox'] for g in groups]).reshape(-1, 4)
    rec['via'] = {'layer': np.array([net.groups[g]['layer'] for g in groups], dtype=np.int64),
                  'cuts': np.array([net.groups[g]['n'] for g in groups], dtype=float),
                  'cutArea': np.array([net.groups[g]['cutArea'] for g in groups], dtype=float),
                  'xy': np.stack([0.5 * (box[:, 0] + box[:, 2]), 0.5 * (box[:, 1] + box[:, 3])], axis=1),
                  'value': dict((m, np.abs(tab.via[m][groups]) if len(groups) else np.zeros(0)) for m in METRICS)}
    rec['maxA'] = dict((m, float(tab.value[m][keep].max()) if len(keep) else 0.0) for m in METRICS)
    rec['imbalance'] = _imbalance(sol)
    rec['sources'] = int((sol.source_rms > 0).sum()) if len(sol.source_rms) else 0
    assumed = [s['name'] for s in sol.mesh.sources if s['kind'] == 'port' and s.get('how') != 'pin'
               and state.wave is not None]
    if assumed:
        rec['assumedPins'] = assumed
    rec['cells'] = int(net.n_cells)
    rec['layerNames'] = [l.name for l in ix.layers]
    return rec


def _imbalance(sol):
    if not sol.imbalance:
        return 0.0
    tot = sum(r['residualRmsA'] for r in sol.imbalance)
    ref = 0.5 * float(sol.source_rms.sum())
    return tot / ref if ref > 0 else 0.0


def run_ratios(rec, table):
    """Per metric: density (mA/um2) and ratio arrays over runs, per-cut current (mA) and ratio over vias."""
    names = rec['layerNames']
    n = len(names)
    thick = np.array([(table[x]['thicknessUm'] or np.nan) if x in table else np.nan for x in names])
    out = {}
    for m in METRICS:
        lim = np.array([table[x]['limits'].get(m, np.nan) if x in table else np.nan for x in names]) if n else thick
        with np.errstate(invalid='ignore', divide='ignore'):
            j = rec['value'][m] * 1e3 / (rec['width'] * thick[rec['layer']])
            ratio = j / lim[rec['layer']]
            via = rec['via']
            cut = via['value'][m] * 1e3 / np.maximum(via['cuts'], 1.0)
            area = np.array([(table[x].get('perCutArea') or {}).get(m, np.nan) if x in table else np.nan for x in names])
            vlim = np.where(np.isnan(lim[via['layer']]), area[via['layer']] * via['cutArea'], lim[via['layer']])
            vratio = cut / vlim
        out[m] = {'j': j, 'ratio': ratio, 'cut': cut, 'vratio': vratio, 'limit': lim, 'vlimit': vlim}
    return out


def rate(rec, table):
    """Table columns of one net."""
    q = run_ratios(rec, table)
    names = rec['layerNames']
    row = {'worst': {}, 'worstRun': None, 'worstCut': None, 'worstRatio': None, 'worstMetric': None,
           'maxA': rec['maxA'], 'imbalance': rec['imbalance'],
           'sources': rec['sources']}
    if rec.get('assumedPins'):
        row['assumedPins'] = rec['assumedPins']
    total_mask = np.zeros(len(rec['layer']), dtype=bool)
    via_mask = np.zeros(len(rec['via']['layer']), dtype=bool)
    for m in METRICS:
        r, v = _nan0(q[m]['ratio']), _nan0(q[m]['vratio'])
        total_mask |= r > 1.0
        via_mask |= v > 1.0
        best = run = cut = None
        if len(r) and r.max() > 0:
            k = int(np.argmax(r))
            run = {'metric': m, 'ratio': float(r[k]), 'type': 'run', 'layer': names[rec['layer'][k]],
                    'widthUm': float(rec['width'][k]), 'lengthUm': float(rec['length'][k]),
                    'currentA': float(rec['value'][m][k]), 'jMaPerUm2': float(q[m]['j'][k]),
                    'limitMaPerUm2': float(q[m]['limit'][rec['layer'][k]]),
                    'at': {'x': float(rec['at'][m][k][0]), 'y': float(rec['at'][m][k][1])}}
        if len(v) and v.max() > 0:
            k = int(np.argmax(v))
            cut = {'metric': m, 'ratio': float(v[k]), 'type': 'via', 'layer': names[rec['via']['layer'][k]],
                    'cuts': int(rec['via']['cuts'][k]), 'currentA': float(rec['via']['value'][m][k]),
                    'perCutMa': float(q[m]['cut'][k]), 'limitMaPerCut': float(q[m]['vlimit'][k]),
                    'at': {'x': float(rec['via']['xy'][k][0]), 'y': float(rec['via']['xy'][k][1])}}
        for key, item in (('worstRun', run), ('worstCut', cut)):
            if item is None:
                continue
            item['margin'] = 1.0 - item['ratio']
            if row[key] is None or item['ratio'] > row[key]['ratio']:
                row[key] = item
            if best is None or item['ratio'] > best['ratio']:
                best = item
        if best is None:
            continue
        row['worst'][m] = best
        if row['worstRatio'] is None or best['ratio'] > row['worstRatio']:
            row['worstRatio'], row['worstMetric'] = best['ratio'], m
    over = int(total_mask.sum()) + int(via_mask.sum())
    row['over'] = over
    row['margin'] = None if row['worstRatio'] is None else 1.0 - row['worstRatio']
    # the highest density is worth a column even where no limit is known
    row['jMaxMaPerUm2'] = dict((m, float(np.max(_nan0(q[m]['j']))) if len(q[m]['j']) else 0.0) for m in METRICS)
    return row


def _nan0(a):
    return np.where(np.isfinite(a), a, -1.0)


def worst_items(rec, table, top, metrics=METRICS):
    """Runs and cut arrays by their highest share of the limits of ``metrics``."""
    q = run_ratios(rec, table)
    names = rec['layerNames']
    r = np.stack([_nan0(q[m]['ratio']) for m in metrics]) if len(rec['layer']) else np.zeros((1, 0))
    v = np.stack([_nan0(q[m]['vratio']) for m in metrics]) if len(rec['via']['layer']) else np.zeros((1, 0))
    out = []
    for arr, is_via in ((r, False), (v, True)):
        if not arr.shape[1]:
            continue
        best = arr.max(axis=0)
        for k in np.argsort(-best, kind='mergesort')[:top]:
            if best[k] <= 0:
                break
            m = metrics[int(np.argmax(arr[:, k]))]
            if is_via:
                item = {'type': 'via', 'layer': names[rec['via']['layer'][k]], 'cuts': int(rec['via']['cuts'][k]),
                        'perCutMa': float(q[m]['cut'][k]), 'limitMaPerCut': float(q[m]['vlimit'][k]),
                        'at': {'x': float(rec['via']['xy'][k][0]), 'y': float(rec['via']['xy'][k][1])}}
                cur = rec['via']['value'][m][k]
            else:
                item = {'type': 'run', 'layer': names[rec['layer'][k]], 'widthUm': float(rec['width'][k]),
                        'lengthUm': float(rec['length'][k]), 'jMaPerUm2': float(q[m]['j'][k]),
                        'limitMaPerUm2': float(q[m]['limit'][rec['layer'][k]]),
                        'at': {'x': float(rec['at'][m][k][0]), 'y': float(rec['at'][m][k][1])}}
                cur = rec['value'][m][k]
            item.update({'metric': m, 'ratio': float(best[k]), 'margin': float(1.0 - best[k]), 'currentA': float(cur)})
            out.append(item)
    out.sort(key=lambda i: -i['ratio'])
    return out[:top]


# ====================================================================== one net, everything a view needs
def shape_values(sol, per_run, per_via, ix):
    """Exactly one value per shape of the measured conductor: the worst run (or cut array) it takes part in."""
    mesh, net, runs = sol.mesh, sol.mesh.net, sol.mesh.runs
    target = net.target
    cache = getattr(mesh, '_shape_cells', None)
    if cache is None:
        cond = np.array([ix.layers[int(l)].is_conductor for l in ix.r_layer[target]], dtype=bool)
        q_all, c_all = [], []
        for lid in net.cond_layers:
            cells = np.nonzero(net.clayer == lid)[0]
            rects = target[cond & (ix.r_layer[target] == lid)]
            if not len(cells) or not len(rects):
                continue
            cx, cy = 0.5 * (net.cx0[cells] + net.cx1[cells]), 0.5 * (net.cy0[cells] + net.cy1[cells])
            q, k = GridIndex(np.stack([cx, cy, cx, cy], axis=1)).query_pairs(ix.R[rects], pad=1e-9)
            q_all.append(rects[q])
            c_all.append(cells[k])
            missing = np.setdiff1d(np.arange(len(rects)), q)
            for m in missing:                        # a small shape inside one cell, or overlapped entirely
                r = ix.R[rects[m]]
                near, _ = net.nearest_cell(lid, 0.5 * (r[0] + r[2]), 0.5 * (r[1] + r[3]))
                if near is not None:
                    q_all.append(np.array([rects[m]]))
                    c_all.append(np.array([near]))
        rect = np.concatenate(q_all) if q_all else np.zeros(0, dtype=np.int64)
        cell = np.concatenate(c_all) if c_all else np.zeros(0, dtype=np.int64)
        shapes = np.unique(ix.r_shape[target])
        via_r, via_g = [], []
        for gi, grp in enumerate(net.groups):
            via_r.append(np.asarray(grp['rects'], dtype=np.int64))
            via_g.append(np.full(len(grp['rects']), gi, dtype=np.int64))
        via_r = np.concatenate(via_r) if via_r else np.zeros(0, dtype=np.int64)
        via_g = np.concatenate(via_g) if via_g else np.zeros(0, dtype=np.int64)
        cache = mesh._shape_cells = (shapes, np.searchsorted(shapes, ix.r_shape[rect]), runs.cell_run[cell],
                                     np.searchsorted(shapes, ix.r_shape[via_r]), via_g)
    shapes, s_of, run, vs, vg = cache
    per_run = np.abs(per_run)
    for rid, other in runs.twin.items():                 # a plate shows the denser of its two directions
        per_run[rid] = max(per_run[rid], per_run[other])
    out = np.zeros(len(shapes))
    ok = run >= 0
    np.maximum.at(out, s_of[ok], per_run[run[ok]])
    np.maximum.at(out, vs, np.abs(per_via)[vg])
    return shapes, out


def net_result(state, sol, name, metric, time_s, table, max_runs, max_arrows, top_n, values_only, wave):
    ix = state.session.ix
    mesh, net, runs, tab = sol.mesh, sol.mesh.net, sol.mesh.runs, sol.table
    names = [l.name for l in ix.layers]
    thick = np.array([table[x]['thicknessUm'] or np.nan if x in table else np.nan for x in names])
    layer = runs.layer
    n = runs.n
    glayer = np.array([g['layer'] for g in net.groups], dtype=np.int64)
    cuts = np.maximum(sol.via_cuts, 1.0)
    carea = np.array([g['cutArea'] for g in net.groups]) if net.groups else np.zeros(0)
    if time_s is not None:
        if wave is None:
            raise ProbeError('IPR-E4001', 'timeS needs a loaded waveform file')
        k = wave.time_index(time_s)
        sec_v = sol.at(sol.sections, k)
        via_v = sol.at(sol.via, k)
        mag = np.abs(sec_v)
        value = np.zeros(n)
        np.maximum.at(value, runs.sec_run, mag)
        where = np.full(n, -1, dtype=np.int64)
        order = np.argsort(mag, kind='mergesort')
        where[runs.sec_run[order]] = order
    else:
        k = None
        sec_v, via_v = tab.sec[metric], tab.via[metric]
        value, where = tab.value[metric], tab.where[metric]
    with np.errstate(invalid='ignore', divide='ignore'):
        j = value * 1e3 / (runs.width * thick[layer])
        percut = np.abs(via_v) * 1e3 / cuts
    j = np.where(np.isfinite(j), j, 0.0)
    shapes, density = shape_values(sol, j, percut / np.maximum(carea, 1e-9), ix)
    body = {'schema': RESULT_SCHEMA, 'kind': 'net', 'sessionId': state.session.id, 'net': name, 'metric': metric,
            'maps': {'shapeIndices': shapes.tolist(), 'densityMaPerUm2': np.round(density, 6).tolist()}}
    if k is not None:
        body['time'] = {'index': k, 'timeS': wave.t0 + k * wave.dt}
    limit_metric = 'peak' if k is not None else metric
    lim = np.array([table[x]['limits'].get(limit_metric, np.nan) for x in names])
    area = np.array([(table[x].get('perCutArea') or {}).get(limit_metric, np.nan) for x in names])
    with np.errstate(invalid='ignore', divide='ignore'):
        ratio = j / lim[layer]
        vlim = np.where(np.isnan(lim[glayer]), area[glayer] * carea, lim[glayer])
        vratio = percut / vlim
    if np.isfinite(lim[np.unique(layer)]).any() or np.isfinite(vlim).any():
        _, sr = shape_values(sol, _nan0(ratio) * (ratio > 0), _nan0(vratio) * (vratio > 0), ix)
        known_layer = np.isfinite(lim) | np.isfinite(area)
        shape_layer = np.full(ix.layout.n_shapes, -1, dtype=np.int64)
        shape_layer[ix.r_shape[net.target]] = ix.r_layer[net.target]
        sr = np.round(sr, 6).tolist()
        for i in np.nonzero(~known_layer[shape_layer[shapes]])[0].tolist():
            sr[i] = None
        body['maps']['limitRatio'] = sr
    if values_only:
        return body
    # ---------------------------------------------------- run records
    order = np.argsort(-np.where(np.isfinite(ratio), ratio, 0.0) - 1e-6 * j, kind='mergesort')
    shown = runs.kind != KIND_JUNCTION
    for rid, other in runs.twin.items():                 # of a plate's two directions list the denser one
        shown[rid if j[other] > j[rid] else other] = False
    order = order[shown[order]]
    crowd = crowding(sol, metric, k)
    z = np.array([l.zt if l.zt is not None else 0.0 for l in ix.layers])
    zmid = np.array([0.5 * ((l.zb or 0.0) + (l.zt or 0.0)) for l in ix.layers])
    q = {}
    full = dict((m, np.array([table[x]['limits'].get(m, np.nan) for x in names])) for m in METRICS)
    for m in METRICS:
        with np.errstate(invalid='ignore', divide='ignore'):
            jm = tab.value[m] * 1e3 / (runs.width * thick[layer])
            q[m] = (jm, jm / full[m][layer])
    rows = []
    for r in order[:max(int(max_runs), top_n)]:
        w = where[r]
        xy = runs.sec_xy[w] if w >= 0 else [0.5 * (runs.box[r, 0] + runs.box[r, 2]), 0.5 * (runs.box[r, 1] + runs.box[r, 3])]
        lid = int(layer[r])
        rows.append({'run': int(r), 'layer': names[lid], 'kind': KIND_NAMES[int(runs.kind[r])],
                     'widthUm': round(float(runs.width[r]), 5), 'lengthUm': round(float(runs.length[r]), 4),
                     'thicknessUm': float(thick[lid]) if np.isfinite(thick[lid]) else None,
                     'from': [round(float(v), 4) for v in runs.box[r, :2]], 'to': [round(float(v), 4) for v in runs.box[r, 2:]],
                     'zUm': float(z[lid]), 'at': {'x': float(xy[0]), 'y': float(xy[1]), 'zUm': float(z[lid])},
                     'currentA': float(value[r]),
                     'avgA': float(tab.signed_avg[r]), 'rmsA': float(tab.value['rms'][r]), 'peakA': float(tab.value['peak'][r]),
                     'jMaPerUm2': dict((m, _clean(q[m][0][r])) for m in METRICS),
                     'ratio': dict((m, _clean(q[m][1][r])) for m in METRICS),
                     'crowding': _clean(crowd[r])})
    body['runs'] = rows
    body['runCount'] = int(shown.sum())
    # ---------------------------------------------------- vias
    vias = []
    for g in np.argsort(-_nan0(vratio) - 1e-9 * percut, kind='mergesort')[:max_runs]:
        if net.group_node[g] < 0:
            continue
        grp, lid = net.groups[g], int(glayer[g])
        vias.append({'cut': int(g), 'layer': names[lid], 'cuts': int(grp['n']), 'currentA': float(abs(via_v[g])),
                     'perCutMa': float(percut[g]), 'ratio': _clean(vratio[g]), 'limitMaPerCut': _clean(vlim[g]),
                     'dz': 0 if abs(via_v[g]) <= 0 else (1 if (via_v[g] if (metric == 'avg' or k is not None) else 1) > 0 else -1),
                     'avgA': float(tab.via['avg'][g]), 'rmsA': float(tab.via['rms'][g]), 'peakA': float(tab.via['peak'][g]),
                     'at': {'x': 0.5 * (grp['bbox'][0] + grp['bbox'][2]), 'y': 0.5 * (grp['bbox'][1] + grp['bbox'][3]),
                            'zUm': float(zmid[lid])},
                     'shapeIndices': sorted(set(int(ix.r_shape[t]) for t in grp['rects']))[:16]})
    body['vias'] = vias
    body['arrows'], body['arrowMeaning'] = arrows(sol, metric, k, sec_v, via_v, ix, max_arrows)
    worst = []
    for row in rows[:top_n]:
        if row['ratio'][limit_metric] is not None or row['jMaPerUm2'][metric]:
            worst.append({'type': 'run', 'run': row['run'], 'layer': row['layer'], 'widthUm': row['widthUm'],
                          'jMaPerUm2': _clean(j[row['run']]), 'ratio': _clean(ratio[row['run']]), 'at': row['at']})
    for row in vias[:top_n]:
        worst.append({'type': 'via', 'layer': row['layer'], 'cuts': row['cuts'], 'perCutMa': row['perCutMa'],
                      'ratio': row['ratio'], 'at': row['at']})
    worst.sort(key=lambda w: -(w['ratio'] if w['ratio'] is not None else -1.0))
    body['worst'] = worst[:top_n]
    body['limits'] = limmod.describe(dict((names[l], table[names[l]]) for l in sorted(set(layer.tolist()) | set(glayer.tolist()))))
    body['limitMetric'] = limit_metric
    src = []
    im = state.map
    for i, s in enumerate(mesh.sources):
        if s['node'] >= 0:
            pos = sol.live.index(i)
            row = {'kind': s['kind'], 'rmsA': float(sol.source_rms[pos]), 'avgA': float(sol.currents[pos].mean()),
                   'contacts': s.get('contacts', 0)}
        else:
            row = {'kind': s['kind'], 'rmsA': 0.0, 'avgA': 0.0, 'contacts': 0}
        if s['kind'] == 'device' and im is not None:
            reg = im.regions[s['region']]
            row['instances'] = [im.inst[m]['name'] for m in reg['members']]
            row['layout'] = reg['paths'][:16]
            if not isinstance(s['net'], int):
                row['net'] = s['net']
        elif s['kind'] == 'port':
            row.update({'name': s['name'], 'how': s['how']})
        elif s['kind'] == 'terminal':
            row['name'] = s['label']
        src.append(row)
    src.sort(key=lambda r: -r['rmsA'])
    body['sources'] = src[:500]
    body['imbalance'] = {'fraction': _imbalance(sol), 'pieces': sol.imbalance[:20]}
    notes = []
    if body['imbalance']['fraction'] > 0.05:
        notes.append('the currents known on this net leave %.0f %% unaccounted for; the rest is spread over its '
                     'sources in proportion to their rms' % (100 * body['imbalance']['fraction']))
    for s in mesh.sources:
        if s['kind'] == 'port' and s['how'] != 'pin':
            notes.append('pin %s has no shape in the layout: its current enters over the top metal of the net (assumed)'
                         % s['name'])
    if any(table[names[l]]['limitsSource'] == 'default' for l in set(layer.tolist())):
        notes.append('limits are estimated from material and self-heating, not the rules of your process')
    body['notes'] = notes
    body['approximations'] = list(APPROXIMATIONS)
    body['mesh'] = {'cells': int(net.n_cells), 'sources': len(sol.live), 'modes': int(sol.shapes.shape[0]),
                    'runs': int(n), 'viaGroups': len(net.groups)}
    body['units'] = {'currentDensity': 'mA/um^2', 'current': 'A', 'perCut': 'mA', 'length': 'um'}
    return body


def _clean(v):
    v = float(v)
    return v if np.isfinite(v) else None


def crowding(sol, metric, k):
    """Cell peak over run average of the sheet density (a secondary number, local spreading at corners)."""
    net, runs = sol.mesh.net, sol.mesh.runs
    n = net.n_cells
    m = (net.ekind >= 0)
    ei, ej = net.ei[m], net.ej[m]
    cy = 0.5 * (net.cy0 + net.cy1)
    horiz = (np.abs(cy[ei] - cy[ej]) < 1e-9) & (net.crect[ei] == net.crect[ej])
    r = sol.F.shape[1]
    F = sol.F[m]
    W = sol.shapes
    amp = np.zeros(n)
    if not r or not n:
        return np.full(runs.n, np.nan)
    comps = []
    for sel, size in ((horiz, net.cy1 - net.cy0), (~horiz, net.cx1 - net.cx0)):
        K = np.zeros((n, r))
        # a cell passes on what enters it: the mean of the two sides that have neighbours
        sides = (np.bincount(ei[sel], minlength=n) > 0).astype(float) + (np.bincount(ej[sel], minlength=n) > 0)
        for c in range(r):
            K[:, c] = np.bincount(ei[sel], weights=F[sel, c], minlength=n) \
                + np.bincount(ej[sel], weights=F[sel, c], minlength=n)
        K /= np.maximum(sides, 1.0)[:, None]
        comps.append(K / size[:, None])
    if k is not None:
        amp = np.hypot(comps[0].dot(W[:, k]), comps[1].dot(W[:, k]))
        ref = sol.at(sol.sections, k)
    elif metric == 'avg':
        amp = np.hypot(comps[0].dot(W.mean(axis=1)), comps[1].dot(W.mean(axis=1)))
        ref = sol.table.sec['avg']
    else:
        cov = W.dot(W.T) / W.shape[1]
        amp = np.sqrt(np.maximum((comps[0].dot(cov) * comps[0]).sum(axis=1) + (comps[1].dot(cov) * comps[1]).sum(axis=1), 0))
        ref = sol.table.sec['rms']
    top = np.zeros(runs.n)
    ok = runs.cell_run >= 0
    np.maximum.at(top, runs.cell_run[ok], amp[ok])
    for rid, other in runs.twin.items():
        top[other] = top[rid]
    mean = np.zeros(runs.n)
    np.maximum.at(mean, runs.sec_run, np.abs(ref))
    with np.errstate(invalid='ignore', divide='ignore'):
        ratio = np.where(mean > 1e-3 * max(float(mean.max()) if len(mean) else 0.0, 1e-15), top * runs.width / mean, np.nan)
    return np.where(runs.kind == KIND_JUNCTION, np.nan, ratio)


def arrows(sol, metric, k, sec_v, via_v, ix, max_arrows):
    """Static arrows at run centres. avg: the direction of the dc current; at one instant: the direction then;
    rms / peak: relative sense of the dominant in-phase component (all of them flip together every half cycle)."""
    runs, net = sol.mesh.runs, sol.mesh.net
    if k is not None:
        meaning, sign_v, sign_g = 'instant', sec_v, via_v
    elif metric == 'avg':
        meaning, sign_v, sign_g = 'dc', sec_v, via_v
    else:
        meaning = 'in-phase'
        ref = sol.reference_shape()
        sign_v, sign_g = sol.sections.dot(ref), sol.via.dot(ref)
    mag = np.abs(sec_v)
    if not len(mag) or mag.max() <= 0:
        return [], meaning
    # the section nearest to the middle of each run
    mid = 0.5 * (runs.box[:, :2] + runs.box[:, 2:])
    dist = np.abs(runs.sec_xy - mid[runs.sec_run]).sum(axis=1)
    order = np.lexsort((dist, runs.sec_run))
    first = np.ones(len(order), dtype=bool)
    first[1:] = runs.sec_run[order][1:] != runs.sec_run[order][:-1]
    pick = order[first]
    pick = pick[(runs.kind[runs.sec_run[pick]] != KIND_JUNCTION) & (mag[pick] >= 0.03 * mag.max())]
    budget = max(1, int(max_arrows) * 3 // 4)
    score = mag[pick] * np.sqrt(np.maximum(runs.length[runs.sec_run[pick]], 1e-3))
    pick = pick[np.argsort(-score, kind='mergesort')[:budget]]
    out = []
    for s in pick:
        r = runs.sec_run[s]
        sg = 1.0 if sign_v[s] >= 0 else -1.0
        d = runs.dir[r]
        lay = ix.layers[int(runs.layer[r])]
        out.append({'at': {'x': float(runs.sec_xy[s, 0]), 'y': float(runs.sec_xy[s, 1]), 'zUm': float(lay.zt or 0.0)},
                    'dir': [float(sg * d[0]), float(sg * d[1]), 0.0], 'magnitudeA': float(mag[s]), 'layer': lay.name})
    vm = np.abs(via_v)
    if len(vm) and vm.max() > 0:
        for g in np.argsort(-vm, kind='mergesort')[:max(0, int(max_arrows) - len(out))]:
            if vm[g] < 0.05 * vm.max() or net.group_node[g] < 0:
                break
            lay = ix.layers[net.groups[g]['layer']]
            b = net.groups[g]['bbox']
            out.append({'at': {'x': 0.5 * (b[0] + b[2]), 'y': 0.5 * (b[1] + b[3]),
                               'zUm': 0.5 * ((lay.zb or 0.0) + (lay.zt or 0.0))},
                        'dir': [0.0, 0.0, 1.0 if sign_g[g] >= 0 else -1.0], 'magnitudeA': float(vm[g]), 'layer': lay.name})
    return out, meaning


# ====================================================================== rows
SORT_KEYS = {
    'ratio': lambda r: r.get('worstRatio'), 'margin': lambda r: None if r.get('margin') is None else -r['margin'],
    'name': lambda r: r['net'], 'over': lambda r: r.get('over'), 'rects': lambda r: r['rects'],
    'imbalance': lambda r: r.get('imbalance'),
}
for _m in METRICS:
    SORT_KEYS['ratio.' + _m] = lambda r, m=_m: ((r.get('worst') or {}).get(m) or {}).get('ratio')
    SORT_KEYS['current.' + _m] = lambda r, m=_m: (r.get('maxA') or {}).get(m)
    SORT_KEYS['density.' + _m] = lambda r, m=_m: (r.get('jMaxMaPerUm2') or {}).get(m)


def sort_rows(rows, sort):
    """``sort``: key, ``-key``, or ``{key, desc}``; default: worst ratio first."""
    key, desc = 'ratio', True
    if isinstance(sort, dict):
        key, desc = str(sort.get('key') or 'ratio'), bool(sort.get('desc', True))
    elif sort:
        key, desc = str(sort).lstrip('-'), str(sort).startswith('-')
    fn = SORT_KEYS.get(key)
    if fn is None:
        raise ProbeError('IPR-E4001', 'sort must be one of %s' % ', '.join(sorted(SORT_KEYS)))
    rows = sorted(rows, key=lambda r: r['net'])
    known = [r for r in rows if fn(r) is not None]
    rest = [r for r in rows if fn(r) is None]
    return sorted(known, key=fn, reverse=desc) + rest


def filter_rows(rows, filt):
    """``{text, minRatio, layer, overOnly, state}``; text is a glob or a substring of layout or schematic names."""
    if not filt:
        return rows
    if isinstance(filt, str):
        filt = {'text': filt}
    text = str(filt.get('text') or '').strip()
    out = rows
    if text:
        if any(ch in text for ch in '*?['):
            rx = re.compile(fnmatch.translate(text), re.I)
            out = [r for r in out if any(rx.match(n) for n in [r['net']] + r['schematicNets'])]
        else:
            low = text.lower()
            out = [r for r in out if any(low in n.lower() for n in [r['net']] + r['schematicNets'])]
    if filt.get('minRatio') is not None:
        out = [r for r in out if (r.get('worstRatio') or 0.0) >= float(filt['minRatio'])]
    if filt.get('overOnly'):
        out = [r for r in out if r.get('over')]
    if filt.get('layer'):
        want = str(filt['layer']).upper()
        out = [r for r in out if any(w['layer'] == want for w in (r.get('worst') or {}).values())]
    if filt.get('state'):
        out = [r for r in out if r['state'] == filt['state']]
    return out


def table_summary(rows):
    done = [r for r in rows if r['state'] == 'done']
    ratios = [r['worstRatio'] for r in done if r.get('worstRatio') is not None]
    return {'nets': len(rows), 'done': len(done), 'overLimit': sum(1 for r in done if r.get('over')),
            'worstRatio': max(ratios) if ratios else None}


def placed_by(summary):
    """How many devices were found in which way: ``{'name': 19, 'lvs': 4, ...}``."""
    return dict(collections.Counter(r['how'] for r in summary['instances']))


HOW = {'name': 'by name', 'lvs': 'by the LVS cross reference', 'file': 'by the map file', 'connectivity': 'by connectivity'}
FROM = {'default': 'estimated', 'profile': 'from the technology', 'user': 'edited'}


def basis_text(basis):
    """What the numbers of a report rest on, in one line."""
    many = lambda counts, words: ', '.join('%d %s' % (n, words.get(k, k)) for k, n in sorted(counts.items())) or 'none'
    return 'layer data %s; devices placed: %s; limits of layers: %s; one sample every %.3g ps; %d of %d nets judged' % (
        basis['technology'] or 'not named', many(basis['placedBy'], HOW), many(basis['limitsFrom'], FROM), basis['sampleS'] * 1e12,
        basis['judged'], basis['nets'])


def export_csv(rows):
    out = io.StringIO()
    w = csv.writer(out, lineterminator='\n')
    head = ['net', 'schematic_nets', 'worst_ratio', 'worst_metric', 'margin', 'items_over_limit']
    for m in METRICS:
        head += [m + '_ratio', m + '_layer', m + '_width_um', m + '_current_mA', m + '_density_mA_per_um2',
                 m + '_per_cut_mA', m + '_limit', m + '_x_um', m + '_y_um']
    w.writerow(head + ['imbalance', 'state'])
    num = lambda v: '' if v is None else '%.6g' % v
    for r in rows:
        line = [r['net'], ' '.join(r['schematicNets']), num(r.get('worstRatio')), r.get('worstMetric') or '',
                num(r.get('margin')), r.get('over', '')]
        for m in METRICS:
            b = (r.get('worst') or {}).get(m) or {}
            at = b.get('at') or {}
            line += [num(b.get('ratio')), b.get('layer', ''), num(b.get('widthUm')),
                     num(None if b.get('currentA') is None else b['currentA'] * 1e3), num(b.get('jMaPerUm2')),
                     num(b.get('perCutMa')), num(b.get('limitMaPerUm2', b.get('limitMaPerCut'))), num(at.get('x')), num(at.get('y'))]
        w.writerow(line + [num(r.get('imbalance')), r['state']])
    return out.getvalue()
