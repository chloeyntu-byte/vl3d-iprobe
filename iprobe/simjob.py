"""Simulations started from the viewer: ``POST /iprobe/sim`` and its progress.

A job goes through four stages, ``netlist`` -> ``simulate`` -> ``convert`` -> ``map``. The first three are
``iprobe.sim`` in a child process (``simworker``), so a crash or a cancellation cannot hurt the service; the
last one loads the new waveforms into the layout session of the request. Tools, environment script and queue
or licence wrapper are those of ``iprobe.sim.tools``.

Every run has a directory below ``runs_dir()`` with the netlist, the deck, the logs and ``waves/``. The most
recent ``KEEP_RUNS`` are kept.
"""
from __future__ import division

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid

from probecore.errors import ProbeError

from . import waveforms
from .sim import pipeline
from .sim.tools import ToolError, Tools

STAGES = ('netlist', 'simulate', 'convert', 'map')
KEEP_RUNS = 20
MARK = 'iprobe-run.json'               # only directories with this file are ever removed
LOG_LINES = 60
MOST_POINTS = 40000                    # samples of a record, however many are asked for
AGREE = 1.4                            # the speed over the whole and of late may differ by this much for a time to be given
SHORT = 5.0                            # seconds under which no time left is given
_JOBS = {}
_LOCK = threading.Lock()
# "tran: time = 12.5 ns  (25 %), step = ...", also "(500 m%)"
_PERCENT = re.compile(r'time\s*=[^(]*\(\s*(\d+(?:\.\d+)?)\s*(m?)%\s*\)')
_SAFE = re.compile(r'[^\w.+-]+')
_BAD = re.compile(r'(?i)(\berror\b|\*error\*|\bfatal\b|failed to|cannot |could not|unable to|denied|not found|no such file|licen[cs]e)')
_LEAD = r'(?i)^(\\[a-z]\s+)?[\s*#]*'            # "\e *Error* ..." of a design environment, "ERROR (X-1): ..." of a simulator
_FINE = re.compile(r'(?i)(\b0 errors|no errors|error\(s\) *: *0|checked out|licen[cs]e(d)? (file|server|to\b)|copyright)')


def reason_of(lines):
    """The line of a tool's log that says what went wrong, or None: the last one marked as an error, else the last that
    sounds like one, with the code in front removed."""
    bad = [line.strip() for line in lines if _BAD.search(line) and not _FINE.search(line)]
    marked = [line for line in bad if re.match(_LEAD + r'(error|fatal|internal error)\b', line)]
    if not bad:
        return None
    text = re.sub(_LEAD + r'(error|fatal)\*?\s*(\([\w-]+\))?\s*:?\s*', '', (marked or bad)[-1]).strip()
    return (text or (marked or bad)[-1])[:300]


def settings():
    """The tool settings of ``iprobe.sim``; an unreadable settings file is reported, not raised."""
    try:
        return Tools(), None
    except ToolError as error:
        return None, str(error)


def runs_dir():
    """``IPROBE_RUNS``, ``runs`` of the iprobe.sim settings file, else a directory in the user's cache."""
    tools, _ = settings()
    cache = os.environ.get('XDG_CACHE_HOME') or os.path.join('~', '.cache')
    path = os.environ.get('IPROBE_RUNS') or (tools.settings.get('runs') if tools else None) \
        or os.path.join(cache, 'iprobe', 'runs')
    return os.path.abspath(os.path.expanduser(path))


# ---------------------------------------------------------------- the request
def _bad(message):
    raise ProbeError('IPR-E4001', message)


def _text(body, key):
    value = body.get(key)
    if value is None or value == '':
        return None
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        _bad('%s must be text' % key)
    return str(value).strip() or None


def _file(body, key, what):
    path = _text(body, key)
    if path is None:
        return None
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        _bad('%s: give the full path, not "%s"' % (what, path))
    if not os.path.isfile(path):
        _bad('%s does not exist: %s' % (what, path))
    return path


def _pairs(value):
    """Design variables as an object or ``"a=1, b=2"``."""
    if not value:
        return {}
    if isinstance(value, dict):
        return dict((str(k), str(v)) for k, v in value.items())
    out = {}
    for part in filter(None, re.split(r'[\s,;]+', str(value))):
        name, _, number = part.partition('=')
        if not name or not number:
            _bad('design variables: expected NAME=VALUE, got "%s"' % part)
        out[name] = number
    return out


def _models(value):
    """Model files as ``[[file, section]]`` or ``"file:section, file"``."""
    if not value:
        return []
    out = []
    for part in value if isinstance(value, (list, tuple)) else filter(None, re.split(r'[\s,;]+', str(value))):
        if isinstance(part, (list, tuple)):
            path, section = part[0], part[1] if len(part) > 1 else None
        else:
            path, _, section = part.rpartition(':')
            path, section = (path, section) if path else (section, None)
        path = os.path.expanduser(path)
        if not os.path.isfile(path):
            _bad('the model file does not exist: %s' % path)
        out.append([path, section or None])
    return out


def _periods(value):
    try:
        number = 10 if value in (None, '') else float(value)
        if number == int(number) and 1 <= number <= 1000:
            return int(number)
    except (TypeError, ValueError, OverflowError):
        pass
    _bad('the number of periods must be a whole number from 1 to 1000')


def _samples(value):
    """Samples kept per period, and in total so that all periods find room."""
    try:
        number = 128 if value in (None, '') else float(value)
        if number == int(number) and 16 <= number <= 2048:
            return int(number)
    except (TypeError, ValueError, OverflowError):
        pass
    _bad('the samples per period must be a whole number from 16 to 2048')


def plan(body, out, workdir):
    """The request of the browser -> what ``simworker.execute`` runs, checked before anything is started."""
    tb, netlist_file = _text(body, 'tb'), _file(body, 'netlist', 'The netlist')
    result = _file(body, 'result', 'The result file')
    if tb is None and netlist_file is None:
        _bad('give a testbench (library/cell) or a netlist')
    if tb is not None and netlist_file is not None:
        _bad('give either a testbench or a netlist, not both')
    args = {'out': out, 'dut': _text(body, 'dut'), 'layout_cell': _text(body, 'layoutCell'),
            'window': _text(body, 'window') or 'auto:%d' % _periods(body.get('periods'))}
    per_period = _samples(body.get('samples'))
    if per_period != 128:                                    # 4000 is the default of the converter
        args.update(per_period=per_period, max_points=min(MOST_POINTS, max(4000, per_period * _periods(body.get('periods')))))
    try:
        pipeline.parse_window(args['window'])
        if result is not None:
            if netlist_file is None:
                _bad('an existing result needs the netlist it was made from')
            args.update(netlist_file=netlist_file, result=result, subckts=_file(body, 'subckts', 'The subckts file'),
                        nodes=_file(body, 'nodes', 'The nodes file'))
            return {'kind': 'convert', 'args': args}
        stop = _text(body, 'stop') or '50n'
        if not (pipeline.seconds(stop) or 0) > 0:
            _bad('the stop time must be positive')
    except pipeline.ERRORS as error:
        _bad(str(error))
    args.update(stop=stop, workdir=workdir, variables=_pairs(body.get('variables')), models=_models(body.get('models')))
    if body.get('accurate'):
        args.update(errpreset='conservative', method='gear2only')
    if netlist_file is not None:
        return {'kind': 'run', 'args': dict(args, netlist_file=netlist_file)}
    parts = [p for p in tb.split('/') if p]
    if len(parts) not in (2, 3):
        _bad('give the testbench as library/cell or library/cell/view, not "%s"' % tb)
    cds_lib = _file(body, 'cdsLib', 'The cds.lib file')
    if cds_lib is None:
        _bad('cds.lib is needed: it says where the library %s is' % parts[0])
    return {'kind': 'run', 'args': dict(args, tb='/'.join(parts), cds_lib=cds_lib, test=_text(body, 'test'),
                                        corner=_text(body, 'corner'))}


def label_of(body):
    if _text(body, 'tb'):
        return '/'.join(p for p in _text(body, 'tb').split('/') if p)
    return os.path.basename(_text(body, 'netlist') or 'netlist')


# ---------------------------------------------------------------- one job
class SimJob(object):
    """``load(path)`` is called with the finished waveform file for the ``map`` stage (None: skip it)."""

    def __init__(self, body, load=None, root=None):
        self.id = uuid.uuid4().hex[:12]
        self.label = label_of(body)
        self.folder = os.path.join(root or runs_dir(), '%s-%s-%s' % (
            time.strftime('%Y%m%d-%H%M%S'), _SAFE.sub('_', self.label)[-60:], self.id[:4]))
        self.out = os.path.join(self.folder, 'waves')
        self.workdir = os.path.join(self.folder, 'work')
        self.request = plan(body, self.out, self.workdir)
        self.first = 'convert' if self.request['kind'] == 'convert' else \
            'netlist' if self.request['args'].get('tb') else 'simulate'
        self.load = load
        self.state, self.stage, self.message = 'running', self.first, ''
        self.started, self.finished = time.time(), None
        self.times = {self.first: [self.started, None]}      # stage -> [start, end]
        self.error = self.result = self.loaded = None
        self._cancel = threading.Event()
        self._child = None
        self._said = []                                      # progress messages of the worker
        self._seen = []                                      # [(time, fraction)] as the simulator's log grows
        self.usual = _last_times(os.path.dirname(self.folder), self.label, self.request)
        try:
            os.makedirs(self.workdir)
        except OSError as error:
            raise ProbeError('IPR-E4001', 'cannot create the run directory %s (%s); set IPROBE_RUNS to a directory '
                                          'you can write' % (self.folder, error.strerror))
        self._write_mark()
        with _LOCK:
            _JOBS[self.id] = self
            for jid in sorted(_JOBS, key=lambda j: _JOBS[j].started)[:-32]:
                if _JOBS[jid].state != 'running':
                    _JOBS.pop(jid)
        self.thread = threading.Thread(target=self._run)
        self.thread.daemon = True
        self.thread.start()
        watcher = threading.Thread(target=self._watch)
        watcher.daemon = True
        watcher.start()

    # ------------------------------------------------------------ running
    def _enter(self, stage):
        if stage != self.stage:
            self.times[self.stage][1] = now = time.time()
            self.stage, self.times[stage] = stage, [now, None]

    def _watch(self):
        """How far the simulator says it is, and when it said so."""
        while self.state == 'running':
            if self.stage == 'simulate':
                lines, path = self._log()
                now = _fraction(lines) if path else None
                if now is not None and (not self._seen or now > self._seen[-1][1]):
                    self._seen.append((time.time(), now))
            time.sleep(0.25)

    def _left(self):
        """Seconds until the job is done, or None while that cannot be told: the transient at its speed so far. What follows it
        (writing, converting, finding the nets) takes a second or two, or what it took the last time."""
        seen = self._seen
        if self.stage != 'simulate' or len(seen) < 3:
            return None
        (t0, f0), (t1, f1) = seen[0], seen[-1]
        late = time.time() - t1
        pace = (t1 - t0) / (f1 - f0)                         # seconds for all of it
        t2, f2 = seen[-1 - max(1, len(seen) // 3)]           # ... and as fast as lately
        lately = (t1 - t2) / (f1 - f2)
        if not 1 / AGREE < lately / max(pace, 1e-9) < AGREE:
            return None
        pace = (pace * lately) ** 0.5
        if f1 - f0 < 0.08 or t1 - t0 < 1.0 or late > 3.0 * pace * (f1 - f0) / (len(seen) - 1) + 1.0:
            return None                                      # too early, or it has become slower than it was
        after = sum(self.usual.get(s, 0.0) for s in ('convert', 'map'))
        left = pace * (1.0 - f1) - late + after
        return round(left, 1) if left >= SHORT else None     # the steps after it weigh too much in less

    def _doing(self):
        """The present step in words."""
        usual = self.usual.get(self.stage)
        if self.stage == 'simulate':
            lines, path = self._log()
            if path is None:
                return 'waiting for the simulator to start (a queue or a licence may be busy)'
            if not self._seen:
                return 'reading the circuit, finding the operating point'
            if self._seen[-1][1] >= 0.97:
                return 'finishing the transient'
            return _in_units(self.message)
        return self.message + (', %.0f s the last time' % usual if usual and usual >= 2.0 else '')

    def _run(self):
        state = 'done'
        try:
            state = self._simulate()
            if state == 'done' and self._cancel.is_set():
                state = 'cancelled'
            if state == 'done' and self.load is not None:
                self._enter('map')
                self.message = 'finding the devices and nets in the layout'
                try:
                    self.loaded = self.load(self.out)
                except ProbeError as error:                  # the waveforms are fine: say where they are
                    state = self._fail(error.code, '%s. The waveforms were written to %s' % (error.message, self.out))
        except Exception as error:  # pragma: no cover - reported, not raised
            state = self._fail('RCP-E5000', '%s: %s' % (type(error).__name__, error))
        self.finished = self.times[self.stage][1] = time.time()
        self.state = state
        self._write_mark()
        if state == 'cancelled':
            shutil.rmtree(self.folder, ignore_errors=True)
        prune(os.path.dirname(self.folder), keep=(self.folder,))

    def _fail(self, code, message):
        self.error = {'code': code, 'message': message}
        return 'error'

    def _simulate(self):
        """Run the worker to its end; returns the state of the job."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ)
        env['PYTHONPATH'] = os.pathsep.join(p for p in (root, env.get('PYTHONPATH')) if p)
        log = os.path.join(self.workdir, 'worker.log')
        with open(log, 'wb') as errors:
            child = self._child = subprocess.Popen([sys.executable, '-m', 'iprobe.simworker'], stdin=subprocess.PIPE,
                                                   stdout=subprocess.PIPE, stderr=errors, env=env, cwd=self.workdir)
        try:
            child.stdin.write((json.dumps(self.request) + '\n').encode('utf-8'))
            child.stdin.flush()
        except (OSError, IOError):
            pass                                             # it died at once: the exit code tells
        if self._cancel.is_set():
            self._stop_child()
        state = None
        for line in iter(child.stdout.readline, b''):
            try:
                event = json.loads(line.decode('utf-8'))
            except ValueError:
                continue
            if event.get('stage'):
                self._enter(event['stage'])
            if event.get('message'):
                self.message = event['message']
                self._said.append(event['message'])
            if 'result' in event:
                self.result, state = event['result'], 'done'
            elif 'error' in event:
                state = self._explain(event['error'])
            elif event.get('cancelled'):
                state = 'cancelled'
        code = child.wait()
        self._stop_child()
        if self._cancel.is_set():
            return 'cancelled'
        return state or self._explain('the simulation process ended unexpectedly (exit code %d); see %s' % (code, log))

    def _explain(self, said):
        """A tool that ended says why in its log, not in its exit code: lead with that line."""
        lines = []
        failed = re.match(r'the simulation failed (\(exit code -?\d+\)): (.+?)\.* (Log: .*)$', said, re.S)
        if failed:                                           # the simulator's own words first
            state = self._fail('IPR-E4100', failed.group(2))
            self.error['detail'] = '%s %s' % (failed.group(1).strip('()'), failed.group(3))
            return state
        if re.search(r'exit code|ended unexpectedly', said) and 'the simulation failed' not in said:
            for name in {'netlist': ('netlister/netlister.log', 'netlister/console.log')}.get(
                    self.stage, ('run/simulator.log', 'run/simulator.out')) + ('worker.log',):
                try:
                    with open(os.path.join(self.workdir, name), 'rb') as handle:
                        lines += handle.read()[-65536:].decode('utf-8', 'replace').splitlines()
                except (OSError, IOError):
                    pass
        why = reason_of(lines)
        last = [line.strip() for line in lines if len(re.findall(r'[A-Za-z]', line)) > 3]
        if not why and last:                                 # nothing that looks like an error: what it was doing last
            why = 'the %s stopped after: %s' % ('netlister' if self.stage == 'netlist' else 'simulator', last[-1][:240])
        state = self._fail('IPR-E4100', why or said)
        if why:
            self.error['detail'] = said
        return state

    def _stop_child(self):
        try:
            self._child.stdin.close()                        # the worker ends its tools and itself
        except (OSError, IOError, ValueError):
            pass

    def cancel(self):
        self._cancel.set()
        if self._child is not None:
            self._stop_child()

    # ------------------------------------------------------------ what the browser sees
    def _log(self):
        """(last lines, file) of the tool that runs now, else what the worker reported."""
        names = {'netlist': ('netlister/netlister.log', 'netlister/console.log'),
                 'simulate': ('run/simulator.log', 'run/simulator.out')}.get(self.stage, ())
        for name in names if self.state in ('running', 'error') else ():
            path = os.path.join(self.workdir, name)
            try:
                with open(path, 'rb') as handle:
                    handle.seek(max(0, os.path.getsize(path) - 16384))
                    lines = handle.read().decode('utf-8', 'replace').splitlines()
            except (OSError, IOError):
                continue
            lines = [line.rstrip() for line in lines if line.strip()]
            if lines:
                return lines[-LOG_LINES:], path
        return self._said[-LOG_LINES:], None

    def to_dict(self):
        now = time.time()
        rows = []
        for stage in STAGES[STAGES.index(self.first):]:
            if stage == 'map' and self.load is None:
                continue
            span = self.times.get(stage)
            row = {'id': stage, 'state': 'waiting' if span is None else 'done' if span[1] else 'running'}
            if span is not None:
                row['seconds'] = round((span[1] or now) - span[0], 2)
            if self.usual.get(stage):
                row['usualSeconds'] = self.usual[stage]
            if stage == self.stage and self.state in ('error', 'cancelled'):
                row['state'] = self.state
            rows.append(row)
        lines, path = self._log()
        out = {'jobId': self.id, 'signature': _signature(self.request), 'label': self.label, 'state': self.state, 'stage': self.stage, 'stages': rows,
               'message': self.message, 'folder': self.folder, 'log': lines, 'logFile': path,
               'elapsedSeconds': round((self.finished or now) - self.started, 2)}
        if self.state == 'running' and self.stage == 'simulate':
            now = _fraction(lines) if path else None
            if now is not None:
                out['fraction'] = now
        if self.state == 'running':
            out['message'] = self._doing()
            left = self._left()
            if left is not None:
                out['etaS'] = left
        if self.error is not None:
            out['error'] = self.error
        if self.result is not None:
            out['summary'], out['waveforms'] = self.result, self.out
        if self.loaded is not None:
            out['load'] = self.loaded
        return out

    def _write_mark(self):
        try:
            with open(os.path.join(self.folder, MARK), 'w') as handle:
                json.dump({'label': self.label, 'state': self.state, 'started': self.started,
                           'seconds': dict((s, round(b - a, 2)) for s, (a, b) in self.times.items() if b),
                           'finished': self.finished, 'request': self.request, 'error': self.error}, handle, indent=1)
        except (OSError, IOError):
            pass


def _in_units(message):
    """"transient to 3e-08 s" -> "transient of 30 ns"."""
    found = re.match(r'transient to ([\d.e+-]+) s$', message)
    if not found:
        return message
    seconds = float(found.group(1))
    scale, unit = next(((k, u) for k, u in ((1e-3, 'ms'), (1e-6, 'us'), (1e-9, 'ns')) if seconds >= k), (1e-12, 'ps'))
    return 'transient of %.4g %s' % (seconds / scale, unit)


def _fraction(lines):
    """Share of the transient that is done, from the simulator's log."""
    for line in reversed(lines):
        found = _PERCENT.search(line)
        if found and 'tran' in line:
            return min(float(found.group(1)) / (100000.0 if found.group(2) else 100.0), 1.0)
    return None


def _signature(request):
    """What was run and how, without where the files went."""
    args = dict((k, v) for k, v in (request.get('args') or {}).items() if k not in ('out', 'workdir'))
    return hashlib.sha1(json.dumps([request.get('kind'), args], sort_keys=True, default=str).encode('utf-8')).hexdigest()[:12]


def _last_times(root, label, request):
    """``{stage: seconds}`` of the last run of the same testbench with the same settings that came to its end."""
    try:
        for run in runs(root):
            if run['label'] == label and run['state'] == 'done' and run['signature'] == _signature(request):
                return dict((str(k), float(v)) for k, v in (run.get('seconds') or {}).items())
    except (OSError, TypeError, ValueError):
        pass
    return {}


def get(job_id):
    job = _JOBS.get(str(job_id))
    if job is None:
        raise ProbeError('RCP-E4004', 'unknown simulation job %s' % job_id)
    return job


def running():
    return next((j for j in list(_JOBS.values()) if j.state == 'running'), None)


def start(body, load=None):
    busy = running()
    if busy is not None:
        raise ProbeError('IPR-E4009', 'a simulation is already running (%s); wait for it or cancel it' % busy.label)
    return SimJob(body, load)


# ---------------------------------------------------------------- finished runs
def runs(root=None):
    """Runs on disk, newest first; ``waveforms`` is None for one that did not get that far."""
    root = root or runs_dir()
    out = []
    for name in os.listdir(root) if os.path.isdir(root) else ():
        folder = os.path.join(root, name)
        try:
            with open(os.path.join(folder, MARK)) as handle:
                mark = json.load(handle)
        except (OSError, IOError, ValueError):
            continue
        waves = os.path.join(folder, 'waves')
        out.append({'folder': folder, 'label': mark.get('label'), 'state': mark.get('state'),
                    'started': mark.get('started') or 0, 'seconds': mark.get('seconds'),
                    'signature': _signature(mark.get('request') or {}),
                    'waveforms': waves if os.path.isfile(os.path.join(waves, 'waveforms.json')) else None})
    out.sort(key=lambda r: -r['started'])
    return out


def prune(root, keep=(), limit=KEEP_RUNS):
    active = set(j.folder for j in list(_JOBS.values()) if j.state == 'running') | set(keep)
    for row in [r for r in runs(root) if r['folder'] not in active][max(0, limit - len(active)):]:
        shutil.rmtree(row['folder'], ignore_errors=True)


def find_cds_lib(start_path):
    """The nearest ``cds.lib`` in the directories above a layout file."""
    folder = os.path.dirname(os.path.abspath(start_path)) if start_path else ''
    while folder and folder != os.path.dirname(folder):
        path = os.path.join(folder, 'cds.lib')
        if os.path.isfile(path):
            return path
        folder = os.path.dirname(folder)
    return None


def waveforms_beside(layout_path):
    """The record that belongs to a layout file by its name: ``<layout>.waves.npz``, ``<layout>.waves/``, for
    ``layout.json`` also ``waveforms/``, as ``{'path', 'label'}``; ``None`` when there is none that can be read."""
    if not layout_path:
        return None
    folder, name = os.path.split(os.path.abspath(str(layout_path)))
    stem = re.sub(r'(?i)\.(json|gds|oas)(\.gz)?$', '', name)
    for found in [stem + '.waves.npz', stem + '.waves'] + (['waveforms'] if stem == 'layout' else []):
        path = os.path.join(folder, found)
        if os.path.exists(path):
            try:
                dut = waveforms.load(path).header.get('dut') or {}
            except ProbeError:
                continue
            return {'path': path, 'label': '/'.join(str(dut[k]) for k in ('library', 'cell') if dut.get(k)) or stem}
    return None


def describe(layout_path=None, source_file=None):
    """What this machine can do, before the user presses the button. ``source_file``: the file ``layout_path`` is a copy of."""
    tools, problem = settings()
    out = {'tools': {}, 'problem': problem, 'runsFolder': runs_dir(), 'keepRuns': KEEP_RUNS,
           'runs': [r for r in runs() if r['waveforms'] and r['state'] == 'done'][:12]}
    for tool in ('spectre', 'virtuoso'):
        out['tools'][tool] = {'available': bool(tools and tools.available(tool)),
                              'command': tools.settings[tool] if tools else None}
    configured = os.environ.get('IPROBE_CDS_LIB') or (tools.settings.get('cdsLib') if tools else None)
    out['cdsLib'] = configured if configured and os.path.isfile(configured) else find_cds_lib(layout_path)
    beside = waveforms_beside(source_file) or waveforms_beside(layout_path)
    if beside:
        out['beside'] = beside
    busy = running()
    if busy is not None:
        out['running'] = busy.id
    return out


# ---------------------------------------------------------------- environment check
def doctor_items():
    """``iprobe doctor``, ``vl3d-probes doctor``: can this machine simulate a testbench?"""
    from probecore.doctor import item
    tools, problem = settings()
    if tools is None:
        return [item('simulation set-up', 'warn', problem, 'waveform files can still be opened')]
    out = []
    use = {'spectre': 'simulating a testbench or netlist', 'virtuoso': 'netlisting a testbench cellview'}
    for tool in ('spectre', 'virtuoso'):
        found, why = _locate(tools, tool)
        out.append(item(tool, 'ok' if found else 'warn', found or why, '' if found else
                        'needed for %s; without it Iprobe still opens waveform files. Set %s to the command, or '
                        'IPROBE_ENV_SCRIPT to the script that sets up the tools' % (use[tool], 'IPROBE_' + tool.upper())))
    wrapper = tools.settings.get('wrapper')
    if wrapper:
        first = wrapper.split()[0]
        ok = shutil.which(first) is not None
        out.append(item('tool wrapper', 'ok' if ok else 'fail', wrapper if ok else '%s was not found' % first,
                        '' if ok else 'IPROBE_WRAPPER is put in front of every tool run'))
    root = runs_dir()
    parent = root
    while parent and not os.path.isdir(parent) and parent != os.path.dirname(parent):
        parent = os.path.dirname(parent)
    ok = os.access(parent, os.W_OK)
    free = shutil.disk_usage(parent).free / 1e9
    out.append(item('simulation runs', 'ok' if ok and free > 5 else 'warn', '%s, %.0f GB free' % (root, free) if ok else
                    '%s cannot be written' % root, '' if ok and free > 5 else 'set IPROBE_RUNS to a directory with 5 GB or more'))
    return out


def _locate(tools, tool, timeout=20):
    """(where the command is, None) or (None, why not); looks through the environment script as a run would."""
    command = shlex.split(tools.settings[tool])
    script = tools.settings.get('envScript')
    if not command:
        return None, 'no command is set'
    if not script:
        path = shutil.which(command[0])
        return (path, None) if path else (None, '%s is not on PATH' % command[0])
    if not os.path.isfile(script):
        return None, 'the environment script does not exist: %s' % script
    try:
        said = subprocess.run(['bash', '-c', '. "$1" >/dev/null 2>&1; command -v "$2"', 'iprobe', script, command[0]],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, 'the environment script %s did not finish (%s)' % (script, type(error).__name__)
    path = said.stdout.decode('utf-8', 'replace').strip().splitlines()
    return ('%s (through %s)' % (path[-1], script), None) if path else \
        (None, '%s is not found after running %s' % (command[0], script))
