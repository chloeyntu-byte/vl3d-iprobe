"""Iprobe as a feature pack of the shared service (probecore/packs.py). Routes under ``/iprobe``:

  POST   /load      {sessionId, waveforms: path | inline header, map?, lvs?, tech?}
  POST   /net       {sessionId, net | indices, metric: avg|rms|peak, timeS?, terminals?, tech?, valuesOnly?,
                     maxRuns?, maxArrows?, topN?, row?, orTerminals?}
  POST   /open      {session}                             open the layout: {sessionId}
  POST   /table     {sessionId, sort?, filter?, page?, pageSize?, tech?, wait?}
  GET    /export    ?sessionId=&format=csv|json|html      (POST: the same as a body, with tech)
  POST   /map       {sessionId, template?}                the full instance / net map, or an editable file
  POST   /limits    {sessionId, tech?}                    the limits in use, per layer, with their source
  POST   /tech      {sessionId, tech}                     keep edited limits for the following requests
  GET    /status    ?sessionId=                           what is loaded, state of the table job
  POST   /overview  {sessionId, tech?, after?, stop?}     the table for a live view: nets once, then finished rows; ``stop`` ends
                                                          the pass over the nets
  POST   /heatmap   {sessionId, metric: worst|avg|rms|peak, tech?}   share of the limit of every shape, all nets
  POST   /connected {sessionId, indices}                  all shapes of the pieces of metal these belong to
  POST   /trace     {sessionId, net | indices, run? | cut?}          current over the window at one place
  POST   /excitation {sessionId}                          simulated terminal currents as vl3d.excitation.v2
  GET    /progress/<task>                                 what the request sent with ``task: "<task>"`` is doing (progress.py)
  GET    /sim       ?sessionId= | layoutPath=&sourceFile=  simulation tools of this machine, recent runs, currents beside the layout
  POST   /sim       {sessionId?, tb | netlist, ...}       simulate and load; 202 with the job (simjob.plan: fields)
  GET    /sim/<id>                                        stages, log tail, result
  DELETE /sim/<id>                                        cancel

Every ``POST`` may have ``session`` (the body of ``POST /session``) in place of ``sessionId``, and ``record`` (that of ``/load``) with it:
one request then opens the layout, places the currents and answers. ``task`` names it for ``/progress``.

``tech`` is a ``vl3d.tech.v1`` document (or any object with ``layers[].limits``). ``electrical`` (every POST but ``/load``) is one
with conductivities, sheet resistances and resistances per cut (``Session.with_electrical``): they change the split between
parallel paths, so the nets on edited layers are solved again and the others keep their results (``variants``). Both belong to
these requests, not to ``POST /session``: they do not touch the geometry, and a session is shared with other plugins.
"""
from __future__ import division

import json
import os

from probecore.errors import ProbeError
from probecore.jsonutil import plain
from probecore.packs import Reply

from . import limits as limmod, overview as live, progress, simjob, variants
from .names import layer_names, layers_left_out
from .reliability import State

TYPES = {'csv': 'text/csv', 'json': 'application/json', 'html': 'text/html'}


def dumps(payload):
    """JSON bytes. Large value maps are plain lists already, so nothing is walked twice."""
    try:
        return json.dumps(payload, allow_nan=False, default=_scalar).encode('utf-8')
    except ValueError:                                   # a NaN slipped through: null
        return json.dumps(plain(payload)).encode('utf-8')


def _scalar(value):
    if hasattr(value, 'tolist'):
        return value.tolist()
    raise TypeError('not JSON: %r' % type(value))


def _int(body, key, default):
    value = body.get(key)
    try:
        return default if value is None else int(value)
    except (TypeError, ValueError):
        raise ProbeError('IPR-E4001', '%s must be a number' % key)


def load(state, body):
    if not body.get('waveforms'):
        raise ProbeError('IPR-E4001', 'waveforms (a path or an inline header) required')
    return described(state, state.load(body['waveforms'], user_map=body.get('map'), lvs=body.get('lvs'), tech=body.get('tech')))


def described(state, out):
    """The answer of a load with what limits it on this layout: layers without data, metals with assumed data."""
    if getattr(state, '_layers_said', None) is None:
        state._layers_said = {'layersLeftOut': layers_left_out(state.session),
                              'metalsAssumed': [l.name for l in state.session.ix.layers if l.kind == 'metal' and l.assumed]}
    return dict(out, **state._layers_said)


def net(state, body):
    indices = body.get('indices')
    if indices:
        indices = live.on_metal(state.session, indices)
        if not len(indices):
            raise ProbeError('RCP-E2001', 'there is no metal of a known layer at the selected shapes; choose the net in the '
                                          'table or click its wiring')
    def ask(terminals):
        return state.net(net=body.get('net'), indices=indices, metric=body.get('metric') or 'rms',
                         time_s=body.get('timeS'), tech=body.get('tech'), max_runs=_int(body, 'maxRuns', 2000),
                         max_arrows=_int(body, 'maxArrows', 400), top_n=_int(body, 'topN', 20),
                         terminals=terminals, values_only=bool(body.get('valuesOnly')))
    try:
        out = ask(body.get('terminals'))
    except ProbeError as error:                          # a pin drawn on metal that belongs to a device is not on the wiring
        if error.code != 'RCP-E2002' or not body.get('orTerminals'):
            raise
        out = dict(ask(body['orTerminals']), usedOther=True)
    if body.get('row') and not body.get('terminals'):    # the net's row of the table, for a client whose table is older
        unit = state.resolve_unit(net=body.get('net'), indices=indices)
        out['row'] = live.slim(unit, state.record(unit), state.limit_table(body.get('tech')))
    return out


def table(state, body):
    return state.table(sort=body.get('sort'), filt=body.get('filter'), page=_int(body, 'page', 0),
                       page_size=_int(body, 'pageSize', 100), tech=body.get('tech'), wait=bool(body.get('wait')))


def full_map(state, body):
    state.need_waveforms()
    from .map import template
    return template(state.map) if body.get('template') else state.map.summary()


def limits(state, body):
    return {'limits': limmod.describe(state.limit_table(body.get('tech'))), 'note': limmod.PLACEHOLDER_NOTE,
            'metrics': list(limmod.METRICS)}


def tech(state, body):
    state.tech_doc = body.get('tech')
    return limits(state, {})


def status(state, query):
    out = {'loaded': state.wave is not None}
    if state.wave is not None:
        out.update({'waveforms': state.wave.summary(), 'coverage': dict(state.map.coverage)})
    if state.job is not None:
        out['job'] = state.job.to_dict()
    return out


def file_size(path):
    try:
        return '%.0f MB layout file' % (os.path.getsize(path) / 1e6)
    except (OSError, TypeError, ValueError):
        return None


def export(req):
    with progress.on(req.body.get('task') if req.method == 'POST' else None):
        return _export(req)


def _export(req):
    args = dict(req.query)
    if req.method == 'POST':
        args.update(req.body)
    fmt = str(args.get('format') or 'csv').lower()
    state = variants.of(req.feature(), args.get('electrical') if isinstance(args.get('electrical'), dict) else None)
    text = state.export(fmt, tech=args.get('tech') if isinstance(args.get('tech'), dict) else None)
    return Reply(text.encode('utf-8'), content_type=TYPES[fmt] + '; charset=utf-8',
                 headers={'Content-Disposition': 'attachment; filename="iprobe-reliability.%s"' % fmt})


def sim_info(req):
    path = req.query.get('layoutPath')
    if req.query.get('sessionId'):
        path = req.session().layout.source_path
    return simjob.describe(path, req.query.get('sourceFile'))


def sim_start(req):
    body, load_into = req.body, None
    if body.get('sessionId'):
        state = req.feature()

        def load_into(path):
            return described(state, state.load(path, user_map=body.get('map'), lvs=body.get('lvs'), tech=body.get('tech')))
        body = dict({'layoutCell': state.session.layout.cell}, **body)      # the testbench may hold it at any depth
    return Reply(simjob.start(body, load_into).to_dict(), 202)


def sim_job(req):
    job = simjob.get(req.tail)
    if req.method == 'DELETE':
        job.cancel()
    return Reply(dumps(job.to_dict()))


def register(pack):
    pack.feature(State)
    pack.doctor(simjob.doctor_items)

    def state_of(req):
        """The state of the session; with ``session`` (the body of ``POST /session``) in place of ``sessionId`` the layout is opened
        first, and with ``record`` (that of ``/load``) the currents are loaded, too."""
        body, record = req.body, req.body.get('record')
        if body.get('sessionId') or not isinstance(body.get('session'), dict):
            return req.feature(), None
        progress.stage('index', file_size(body['session'].get('layoutPath')))
        session, _ = req.service.open_session(body['session'])
        body['sessionId'] = session.id
        state = req.feature(session.id)
        return state, load(state, record) if isinstance(record, dict) else None

    def post(fn, electrical=True):
        def answer(req):
            with progress.on(req.body.get('task')):
                state, loaded = state_of(req)
                if electrical:                           # edited conductivities: the results for them
                    state = variants.of(state, req.body.get('electrical'))
                out = fn(state, req.body)
                if loaded:
                    out = dict(out, load=loaded)
                return Reply(dumps(out))
        return answer

    def overall(state, body):
        if body.get('stop'):
            state.stop()
        return live.overview(state, body.get('tech'), body.get('after'), start=not body.get('stop'))
    for path, fn in (('/open', lambda state, body: {'sessionId': state.session.id, 'layerNames': layer_names(state.session)}),
                     ('/load', load), ('/net', net), ('/table', table), ('/map', full_map), ('/limits', limits),
                     ('/tech', tech), ('/excitation', lambda state, body: live.excitation(state)),
                     ('/connected', lambda state, body: live.connected(state, body.get('indices'))),
                     ('/heatmap', lambda state, body: live.heatmap(state, body.get('metric') or 'worst', body.get('tech'))),
                     ('/trace', lambda state, body: live.trace(state, body.get('net'), body.get('indices'),
                                                               body.get('run'), body.get('cut'))),
                     ('/overview', overall)):
        pack.route('POST', path, post(fn, electrical=path not in ('/open', '/load')))
    pack.route('GET', '/progress/*', lambda req: progress.read(req.tail))
    pack.route('GET', '/status', lambda req: status(req.feature(), req.query))
    pack.route('GET', '/export', export)
    pack.route('GET', '/sim', sim_info)
    pack.route('POST', '/sim', sim_start)
    pack.route('GET', '/sim/*', sim_job)
    pack.route('DELETE', '/sim/*', sim_job)
    pack.route('POST', '/export', export)
