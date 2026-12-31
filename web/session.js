// State of the mode and everything that talks to the backend or the viewer. The panel, the tables and the 3D view
// subscribe with `listen(part => …)`; parts: origin, table, net, time, view, tech.
import { atWindingPorts, chooseDrive, pinsOnConductor, windingOf } from './core/drive.js';
import { FORM, backendError, electricalValues, layerFacts, loadRequest, netRequest, placeholders, simRequest, techLimits } from './core/requests.js';
import { History, reaches, renumber, renumberResult, touching } from './core/history.js';
import { clampIndex, emptyModel, headline, itemAt, mergeOverview, outdate, patchRow, refind, rowNamed, timeGrid, timeOf, viewerNet, withInstant } from './core/results.js';
import { addRecent } from './core/resume.js';
import { EMPTY, busy, sourceTitle, step } from './core/source.js';
import { bboxOf, conventions, selectedPassive, selectionTarget, sessionConventions, sessionRequest, useTechnology } from './host.js';
import { netsDone } from './core/stages.js';
import { Jobs } from './jobs.js';
import { Tasks } from './tasks.js';
import { View } from './view.js';

const sleep = (ms) => new Promise((done) => { setTimeout(done, ms); });
/** Requests whose answer depends on conductivities; the values of the Technology window go with them. */
const ELECTRICAL = new Set(['/net', '/overview', '/heatmap', '/trace', '/export']);
const isAbort = (error) => error?.name === 'AbortError' || error?.code === 'IPR-ENDED';

export class Session {
  constructor(api, ctx, history = new History(), jobs = new Jobs(api)) {
    Object.assign(this, { api, ctx, history, jobs, signal: ctx.signal });
    this.tasks = new Tasks(api, ctx.signal, () => this.notify('progress'));
    this.version = history.version;                       // of the layout this session is about
    this.layoutKey = api.layout.info()?.key || null;
    this.techKey = `techPath.${api.tech?.get?.()?.technologyId || this.layoutKey}`;   // one file per technology, not per browser
    const linked = conventions(api, ctx.params).tech;     // read in any case: from here on it holds for the page
    const kept = api.storage.get(this.techKey, null);
    if (kept && !linked) useTechnology(api, kept);
    this.listeners = new Set();
    this.offs = [];
    this.timers = new Set();
    this.origin = EMPTY;
    this.sessionId = null; this.base = null; this.indexing = false; this.failure = null;
    // a testbench belongs to a layout: another one starts with its own fields, only the ways of working carry over
    const { kind, cdsLib, accurate } = { ...FORM, ...(api.storage.get('form', null) || {}) };
    this.form = { ...FORM, kind, cdsLib, accurate, ...(api.storage.get(`form.${this.layoutKey}`, null) || {}) };
    this.map = null; this.machine = null; this.shared = null;
    this.model = emptyModel(); this.tableRun = 0;
    this.selected = null; this.netRun = 0; this.solving = false; this.picks = []; this.current = null;
    this.metric = api.storage.get('metric', 'rms'); this.colourBy = api.storage.get('colourBy', 'limit');
    this.arrows = api.storage.get('arrows', true); this.labels = api.storage.get('labels', true); this.seeThrough = api.storage.get('seeThrough', true);
    this.timeIndex = null; this.grid = null; this.timeWanted = null; this.trace = null;
    this.item = null;                                     // the segment or cut array the user pointed at
    this.tab = 'nets'; this.dockOpen = true;
    this.timings = {};
    this.ours = null;                                     // nets the viewer has selected on our behalf (or kept over a reload)
    this.view = new View(this);
  }

  // ---- plumbing -------------------------------------------------------------------------------------------
  listen(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
  notify(...parts) { if (!this.signal.aborted) for (const fn of [...this.listeners]) for (const part of parts) fn(part); }
  on(type, fn) { this.offs.push(this.api.on(type, (payload) => { if (!this.signal.aborted) fn(payload); })); }
  later(ms, fn) { const id = setTimeout(() => { this.timers.delete(id); if (!this.signal.aborted) fn(); }, ms); this.timers.add(id); return id; }
  stop() {
    for (const off of this.offs) { try { off(); } catch { /* the host removes what is left */ } }
    for (const id of this.timers) clearTimeout(id);
    this.tableRun += 1; this.netRun += 1;
    this.listeners.clear();
    this.view.dispose();
  }
  async call(path, body) {
    const answer = await this.api.backend.json(path, body).catch((error) => { throw backendError(error); });
    if (this.signal.aborted) throw Object.assign(new Error('ended'), { code: 'IPR-ENDED' });
    return answer;
  }
  /** A request on the layout session; `make(sessionId)` builds the body. A restarted backend is given the layout again. */
  async ask(path, make) {
    if (!this.sessionId && path === '/net' && this.edited && !this.opening && !this.asking) { const answer = await this.askAfterEdit(make); if (answer) return answer; }
    if (!this.sessionId) await this.openLayout();
    const body = () => ({ ...make(this.sessionId), ...(ELECTRICAL.has(path) ? { electrical: this.electrical() } : {}), ...this.follow() });
    try { const answer = await this.call(path, body()); this.following = true; return answer; } catch (error) {
      const gone = error.code === 'RCP-E4004' && /session/.test(error.message);
      const unloaded = error.code === 'IPR-E4009' && this.origin.status === 'ready' && /no waveform/.test(error.message);
      if (!gone && !unloaded) throw error;
      if (gone) { this.sessionId = null; await this.openLayout(); } else await this.loadRecord();
      return this.call(path, body());
    }
  }
  /** As long as the mode is on the backend indexes a new version of the layout file when it appears, not when it is asked. */
  follow() { return this.following ? {} : { follow: 'iprobe' }; }
  /** The mode is switched off: nothing is done for it from now on. */
  leave() {
    const id = this.sessionId || this.base;
    if (this.following && id) this.api.backend.json('/follow', { sessionId: id, pack: 'iprobe', stop: true }).catch(() => {});
    this.following = false;
  }
  context() { return { sessionId: this.sessionId, tech: this.tech(), map: this.map }; }
  electrical() { return electricalValues(this.api.tech?.get?.() || null); }
  tech() { return techLimits(this.api.tech?.get?.() || null); }

  /**
   * The net on show right after an edit, in one request: index the edit, place the currents, solve this net. Where the layout file
   * and the layer data are is taken from the last request and checked meanwhile. null: ask step by step.
   */
  async askAfterEdit(make) {
    const { body, techPath, wanted } = this.requested;
    if (sessionConventions(this.api) !== wanted) return null;
    let settle;
    this.asking = new Promise((done) => { settle = done; });
    const started = performance.now();
    try {
      const record = loadRequest(this.origin.source.path, { tech: this.tech(), map: this.map });
      const [reply, now] = await Promise.all([
        this.call('/net', { ...make(undefined), electrical: this.electrical(), ...this.follow(), session: { ...body, baseSessionId: this.base }, record }),
        Promise.resolve(this.api.layout.sourcePath()).catch(() => null)]);
      if (now !== body.layoutPath) return null;
      this.sessionId = reply.sessionId;
      this.layers = { ...this.layers, path: techPath };
      if (this.model.outdated && reply.sessionId === this.base) this.model = { ...this.model, outdated: false };
      this.base = null; this.edited = false; this.following = true;
      if (reply.load) this.origin = step(this.origin, { type: 'refreshed', load: reply.load });
      this.timings.sessionMs = performance.now() - started;
      return reply;
    } finally { this.asking = null; settle(); }
  }
  /** The waveforms on show, for a layout session that does not have them (a changed layout, a restarted backend). */
  async loadRecord() {
    if (this.origin.status !== 'ready' || !this.origin.source) return;
    const load = await this.call('/load', loadRequest(this.origin.source.path, this.context()));
    this.move({ type: 'refreshed', load });
  }
  /** The layout session of the backend, shared with the other probe plugins. After an edit it is made from the former one,
   *  and only now: nothing is asked while the present picture can be shown from what is known. */
  openLayout() {
    if (this.asking) return this.asking.then(() => (this.sessionId ? null : this.openLayout()));
    this.opening ||= (async () => {
      const { api } = this;
      const known = this.origin.status === 'ready' && this.origin.source;
      const work = this.tasks.begin('layout', this.base ? 'Reading the edited layout' : 'Reading the layout', known ? ['index', 'read', 'map'] : ['index']);
      this.indexing = true;
      this.notify('origin');
      const started = performance.now();
      try {
        const wanted = conventions(api);
        const asked = sessionConventions(api);
        if (wanted.tech) this.layers = { path: wanted.tech, own: true };       // named even when it cannot be read, to be corrected
        const { body, techPath } = await sessionRequest(api, wanted);
        const record = known ? { record: loadRequest(known.path, { tech: this.tech(), map: this.map }) } : {};
        const reply = await work.during((task) => this.call('/open', { session: this.base ? { ...body, baseSessionId: this.base } : body, ...record, ...this.follow(), task }));
        this.following = true;
        this.requested = body.layoutPath ? { body, techPath, wanted: asked } : null;
        this.edited = false;
        this.sessionId = reply.sessionId;
        this.asked = asked;
        this.layerNames = reply.layerNames || null;
        this.layers = { path: techPath, own: Boolean(wanted.tech) };
        if (this.model.outdated && reply.sessionId === this.base) this.model = { ...this.model, outdated: false };   // the same content after all
        this.base = null;
        if (reply.load) this.move({ type: 'refreshed', load: reply.load });
        this.timings.sessionMs = this.timings.indexMs = performance.now() - started;
        work.done();
        return reply;
      } catch (error) { if (isAbort(error)) work.drop(); else work.fail(error); throw error; } finally { this.indexing = false; this.opening = null; this.notify('origin'); }
    })();
    return this.opening;
  }

  // ---- start and resume --------------------------------------------------------------------------------------
  async start(plan) {
    for (const key of ['metric', 'colourBy', 'arrows', 'seeThrough']) if (plan[key] != null) this[key] = plan[key];
    if (plan.form) this.form = { ...this.form, ...plan.form };
    if (plan.map) this.map = plan.map;
    if (plan.picks) this.picks = plan.picks;
    this.timeIndex = plan.timeIndex ?? null;
    // the viewer brings its selection back by name: that is not the user choosing a net
    if (plan.resumed && plan.viewer) { this.ours = plan.viewer.keys; this.seen = plan.viewer; }
    this.on('selection:changed', ({ selection }) => this.onSelection(selection));
    this.on('pick', (pick) => this.onPick(pick));
    this.on('hover', (hit) => this.view.hover(hit));
    this.on('tech:changed', () => this.onTechnology());
    this.on('excitation:changed', () => { if (this.writing) return; this.shared = null; this.notify('origin'); if (this.selected && !this.selected.simulated) this.solve(); });
    this.on('view:changed', () => { this.faces = null; this.view.redraw(); });
    this.on('camera:changed', () => this.view.onCamera());
    this.machine = plan.live?.machine || null;
    if (!plan.resumed) this.notify('origin', 'table', 'net', 'view', 'tech');
    if (!this.machine) this.describeMachine();
    try {
      if (plan.resumed && (plan.load || !plan.source)) await this.resume(plan);
      else if (plan.source) await this.open(plan.source, { net: plan.net });
      else if (plan.net) await this.select(plan.net, { fly: !plan.resumed });
      else if (!this.onSelection(this.api.selection.get())) this.notify('net');
      if (plan.jobId) await this.followJob(plan.jobId);      // a simulation that was running goes on
    } catch (error) { if (!isAbort(error)) { this.failure = error; this.notify('origin'); } }
  }
  /**
   * Back after the mode was off or the layout file was read again. What was on show is on show again at once, in the numbers of
   * the present layout; the backend is asked only for a net that the edit reaches. The table of all nets waits for `update()`.
   */
  async resume(plan) {
    const started = performance.now();
    this.timings.resumedAt = started;
    const live = plan.live || {};
    const edit = this.history.since(plan.version);
    this.reused = Boolean(edit?.same);
    if (this.reused) { this.sessionId = plan.sessionId; this.base = plan.base; } else this.base = plan.sessionId || plan.base;
    this.requested = live.requested || null;
    this.asked = live.asked || null; this.layerNames = live.layerNames || null;
    // roles or connections of layers were edited meanwhile: the same drawing, but not what that session knows as connected
    const otherLayers = this.reused && Boolean(this.sessionId && this.asked && this.asked !== sessionConventions(this.api));
    if (otherLayers) this.sessionId = null;
    this.following = Boolean(live.following);
    this.edited = Boolean(this.base && this.requested && plan.source && edit && !edit.same && !edit.parts?.stack);
    this.layers = live.layers || null;
    this.netTech = live.netTech || null; this.tableTech = live.tableTech || null;
    const now = this.techNow();
    const otherTech = this.tableTech !== now;
    if (plan.source) {
      this.origin = step(this.origin, { type: 'loaded', source: plan.source, load: plan.load });
      this.grid = timeGrid(plan.load);
      if (this.timeIndex != null) this.timeIndex = this.grid ? clampIndex(this.grid, this.timeIndex) : null;
      if (live.model?.rows.size) this.model = this.reused ? live.model : outdate(live.model);
      const known = live.heat && (this.reused || edit?.idMap);
      this.heat = known ? { ...live.heat, maps: renumber(live.heat.maps, edit.idMap) } : null;
    }
    if (otherLayers && plan.source) { this.model = emptyModel(); this.heat = null; await this.open(plan.source, { net: plan.net }); return; }
    // the backend first: it works while the picture is drawn
    const begun = plan.net ? this.begin(plan.net, live, edit, otherLayers || this.netTech !== now) : null;
    this.timings.askedMs = performance.now() - started;
    this.notify('origin', 'ranked', 'table', 'time', 'view', 'tech');
    if (plan.source) {
      // an unfinished table goes on, a finished one is right as long as neither the layout nor the technology changed
      if (this.reused && (!this.model.complete || otherTech)) this.followTable();
      if (!plan.net) {
        if (!this.model.outdated && this.model.complete && !otherTech && this.heat?.metric === this.metric) { this.view.paintAll(this.heat); this.notify('view'); } else this.paintAll();
        this.notify('net');
        return;
      }
    } else if (!plan.net) { if (!this.onSelection(this.api.selection.get())) this.notify('net'); return; }
    if (begun?.former && this.selected?.result === begun.former) this.view.paintNet(begun.former);      // until there is a better one
    this.timings.resumeMs = performance.now() - started;
    this.notify('net', 'time', 'view');
    if (begun) await begun.solving;
  }
  /** The net that was on show: its former result in the numbers of now, and the request for a new one when it needs one. */
  begin(net, live, edit, otherTech) {
    let { indices } = net;
    if (indices && !edit?.same) {                         // other shape numbers now; without the pairing only a name still means the same
      indices = edit?.idMap ? indices.map((i) => edit.idMap[i]).filter((i) => i >= 0) : null;
      if (!indices?.length) { indices = null; if (/^Metal on /.test(net.net || '')) return null; }
    }
    const was = live.chosen;
    const chosen = { net: net.net, indices, simulated: this.origin.status === 'ready', result: null, error: null };
    this.selected = chosen;
    if (!was || (!edit?.same && !edit?.idMap)) return { former: null, solving: this.solve() };
    const former = renumberResult(was.result, edit.idMap);
    chosen.result = former;
    chosen.drive = was.drive;
    chosen.former = !edit.same || was.former;            // its segment numbers belong to the former session
    this.item = live.item ? refind(former, live.item) : null;
    this.trace = live.trace || null;
    this.kept = !otherTech && was.drive?.kind !== 'document' && was.metric === this.metric && was.timeIndex === this.timeIndex
      && !reaches(edit, was.result.maps.shapeIndices, this.api.layout.viewData().shapes, touching(this.api.stack.layers()));
    return { former, solving: this.kept ? null : this.solve({ quiet: true }) };
  }
  /** What the results depend on besides the layout: edited limits and electrical values. */
  techNow() { return JSON.stringify([this.tech(), this.electrical()]); }
  /** What the densities rest on: the Technology table of the viewer, unless a technology file was given here. */
  layerFacts() { const table = this.api.tech?.get?.(); return this.layers?.own || !table ? null : layerFacts(table); }
  /** All nets again after an edit. Nets that look the same take their former result over, so it is mostly a short wait. */
  async update() {
    if (this.origin.status !== 'ready') return;
    this.updating = true;
    this.notify('table');
    try {
      if (!this.sessionId) await this.openLayout();
      this.shareCurrents(false);
      await this.followTable();
    } catch (error) { if (!isAbort(error)) { this.tableError = error; this.notify('table'); } } finally { this.updating = false; this.notify('table'); }
  }
  /** What the server can run, and earlier runs; the set-up form uses it when it arrives. */
  async describeMachine() {
    try {
      const info = this.api.layout.info();
      const path = info ? await Promise.resolve(this.api.layout.sourcePath()).catch(() => null) : null;
      // a file loaded by its path is served from a copy; what belongs to it lies next to the original
      if (/^(\/|[A-Za-z]:[\\/])/.test(info?.source || '')) this.api.storage.set(`file.${this.layoutKey}`, info.source);
      const file = this.api.storage.get(`file.${this.layoutKey}`, null);
      const query = Object.entries({ layoutPath: path, sourceFile: file }).filter(([, value]) => value).map(([key, value]) => `${key}=${encodeURIComponent(value)}`).join('&');
      this.machine = await this.call(`/sim${query ? `?${query}` : ''}`);
      if (!this.form.cdsLib && this.machine.cdsLib) this.form.cdsLib = this.machine.cdsLib;
      if (this.machine.running && this.origin.status === 'empty' && this.api.storage.get('job', null) === this.machine.running) this.followJob(this.machine.running);
      this.notify('origin');
    } catch (error) { if (!isAbort(error)) this.machine = { error: error.message }; }
  }
  setForm(patch) {
    Object.assign(this.form, patch);
    const { kind, cdsLib, accurate } = this.form;
    this.api.storage.set('form', { kind, cdsLib, accurate });
    this.api.storage.set(`form.${this.layoutKey}`, this.form);
  }
  recent() {
    const mine = this.api.storage.get(`recent.${this.layoutKey}`, []) || [];
    const runs = (this.machine?.runs || []).map((r) => ({ path: r.waveforms, label: r.label, at: r.started * 1000 }));
    return [...mine, ...runs.filter((r) => !mine.some((m) => m.path === r.path))].slice(0, 8);
  }

  // ---- source of the currents -----------------------------------------------------------------------------------
  /** What a running job reports several times a second concerns its card alone. */
  move(event) { this.origin = step(this.origin, event); this.notify(event.type === 'progress' ? 'job' : 'origin'); }

  async open(source, { net = null } = {}) {
    this.move({ type: 'open', source });
    const started = performance.now();
    let work = null;
    try {
      if (!this.sessionId) await this.openLayout();
      work = this.tasks.begin('open', 'Opening the currents', ['read', 'map']);
      const load = await work.during((task) => this.ask('/load', () => ({ ...loadRequest(source.path, this.context()), task })));
      work.done();
      this.timings.loadMs = performance.now() - started;
      await this.adopt({ ...source, label: source.label || null }, load, net);
      return true;
    } catch (error) {
      if (isAbort(error)) { work?.drop(); return false; }
      work?.fail(error);
      this.move({ type: 'failed', error });
      return false;
    }
  }
  async adopt(source, load, net = null) {
    const same = this.selected?.simulated && this.lastPath === source.path;    // a new map for the same record: stay at the net
    this.lastPath = source.path;
    this.move({ type: 'loaded', source: { ...source, label: source.label || benchName(load) }, load });
    this.grid = timeGrid(load);
    this.timeIndex = this.timeIndex == null || !this.grid ? null : clampIndex(this.grid, this.timeIndex);
    this.trace = null;
    this.model = emptyModel(); this.heat = null;
    this.api.storage.set(`recent.${this.layoutKey}`, addRecent(this.api.storage.get(`recent.${this.layoutKey}`, []), { path: source.path, label: sourceTitle(this.origin.source), at: Date.now() }));
    if (!net && !this.selected?.simulated) this.tab = 'nets';
    this.notify('ranked', 'table', 'time', 'view');
    this.shareCurrents(false);
    this.followTable();
    const again = net || (same ? { net: this.selected.net } : null);
    if (again) await this.select(again); else if (this.selected) this.deselect();
  }
  useDefaultDrive() {
    this.tableRun += 1;
    this.move({ type: 'clear' });
    this.model = emptyModel(); this.grid = null; this.timeIndex = null; this.trace = null; this.heat = null;
    const was = this.selected;
    this.selected = null;
    this.view.clear();
    this.notify('table', 'net', 'time', 'view');
    if (was) this.select({ net: was.net, indices: was.indices || was.result?.maps.shapeIndices });
  }
  /** Layer data (heights, conductivities) from a file on the server; '' goes back to the viewer's. */
  async setTechnology(path) {
    this.api.storage.set(this.techKey, path || undefined);
    useTechnology(this.api, path);
    await this.reindex();
  }
  /** The same layout, read in another way: other layer data or other roles of its layers. */
  async reindex() {
    this.sessionId = null; this.failure = null;
    if (this.origin.source) await this.open(this.origin.source);
    else { try { await this.openLayout(); if (this.selected) this.solve(); } catch (error) { if (!isAbort(error)) { this.failure = error; this.notify('origin'); } } }
  }
  /** The map of the set-up form; one chosen elsewhere (a file, an edited template) stays when the form names none. */
  useNames(map) { if (map || this.namesUsed) this.map = map; this.namesUsed = Boolean(map); }
  setMap(map) { this.map = map; if (this.origin.source) return this.open(this.origin.source); return null; }

  async simulate() {
    this.move({ type: 'simulate', source: { kind: this.form.kind === 'netlist' ? 'netlist' : 'testbench', path: null, label: null } });
    try {
      if (!this.sessionId) await this.openLayout();
      const job = await this.ask('/sim', () => simRequest(this.form, this.context()));
      await this.followJob(job.jobId, job);
    } catch (error) { if (!isAbort(error)) this.move({ type: 'failed', error }); }
  }
  async followJob(id, first = null) {
    if (this.origin.status !== 'simulating') this.move({ type: 'simulate', source: { kind: 'testbench', path: null, label: null } });
    this.api.storage.set('job', id);
    try {
      const job = await this.jobs.follow(id, first, (state) => { if (state.state === 'running') this.move({ type: 'progress', job: state }); }, this.signal);
      if (this.signal.aborted) return;                    // the mode is off: it is taken up when it is on again
      this.api.storage.set('job', undefined);
      if (job.state === 'cancelled') { this.move({ type: 'cancelled' }); return; }
      if (job.state === 'error') { this.move({ type: 'failed', error: { ...job.error, log: job.log } }); return; }
      const source = { kind: 'simulation', path: job.waveforms, label: job.label, notes: job.summary?.notes || [] };
      // the job mapped the currents onto the session it was started with
      if (job.load && job.load.sessionId === this.sessionId) await this.adopt(source, job.load);
      else await this.open(source);
      this.describeMachine();
    } catch (error) { if (!isAbort(error) && !this.signal.aborted) this.move({ type: 'failed', error: backendError(error) }); }
  }
  cancelJob() { this.jobs.cancel(); }

  /** Give the simulated currents to the other analyses. Never replaces a document the user loaded unless asked. */
  async shareCurrents(asked = true) {
    const ex = this.api.excitation;
    if (!ex) return;
    const present = ex.get();
    if (!asked && present && !['simulation', 'default'].includes(present.source)) { this.shared = 'other'; this.notify('origin'); return; }
    try {
      const doc = await this.ask('/excitation', (sessionId) => ({ sessionId }));
      if (this.api.passives && doc.terminals.some((t) => t.role === 'through')) {
        doc.terminals = atWindingPorts(doc.terminals, await this.api.passives.list({ signal: this.signal }), this.api.layout.viewData().shapes);
      }
      doc.waveforms = { schema: 'vl3d.waveforms.v1', path: this.origin.source.path };
      this.writing = true;
      try { ex.set(doc, { source: 'simulation' }); } finally { this.writing = false; }
      this.shared = 'yes';
    } catch (error) { if (isAbort(error)) return; this.shared = null; console.warn('Iprobe: currents not shared', error); }
    this.notify('origin');
  }

  // ---- all nets ------------------------------------------------------------------------------------------------------
  async followTable() {
    const run = ++this.tableRun;
    const started = performance.now();
    let after = 0;
    this.tableError = null; this.stopped = false;
    const work = this.tasks.begin('nets', 'Currents of all nets', ['nets', 'colour', 'draw'], { cancel: () => this.stopTable() });
    try {
      for (let wait = 120; run === this.tableRun; wait = Math.min(600, wait * 1.3)) {
        this.tableTech = this.techNow();
        const reply = await this.ask('/overview', (sessionId) => ({ sessionId, tech: this.tech(), after }));
        if (run !== this.tableRun) { work.drop(); return; }
        if (after && reply.key !== this.model.key) { after = 0; continue; }    // conductivities edited meanwhile: another table, from its start
        this.model = mergeOverview(this.model, reply);
        if (reply.progress) work.tell(netsDone(reply.progress), !this.selected);
        after = reply.done;
        if (!this.timings.firstTableMs || after === 0) this.timings.firstTableMs = performance.now() - started;
        this.notify('table');
        if (reply.error) throw reply.error;
        if (reply.complete) break;
        await sleep(wait);
      }
      this.timings.tableMs = performance.now() - started;
      if (run === this.tableRun && !this.selected) await this.paintAll(work);
      if (run !== this.tableRun) { work.drop(); return; }
      const failed = [...this.model.rows.values()].filter((row) => row.state === 'error').length;
      if (failed) work.fail(new Error(`${failed} of ${this.model.total} nets could not be solved; their rows say why`)); else work.done();
    } catch (error) {
      if (isAbort(error) || run !== this.tableRun) { work.drop(); return; }
      work.fail(error); this.tableError = error; this.notify('table');
    }
  }
  /** The user ends the pass over the nets: what is done stays, "Continue" takes it up again. */
  async stopTable() {
    this.tableRun += 1;
    try { this.model = mergeOverview(this.model, await this.ask('/overview', (sessionId) => ({ sessionId, tech: this.tech(), after: 0, stop: true }))); } catch (error) { if (isAbort(error)) return; }
    this.stopped = !this.model.complete;
    this.notify('table');
  }
  /** The whole layout by share of the limit; also what "All nets" returns to. */
  async paintAll(within = null) {
    if (this.origin.status !== 'ready') return;
    const run = ++this.netRun;
    if (this.selected) { this.selected = null; this.item = null; this.view.clear(); this.notify('net', 'time'); }
    if (!this.model.complete) return;                     // comes by itself when the table is done
    if (!headline(this.model).judged) { this.heat = null; this.view.clear(); this.notify('view'); return; }     // no colour that looks like a pass
    const metric = this.metric;
    if (this.model.outdated) {                            // the colours of before, if any: the rest waits for Update
      if (this.heat?.metric === metric) this.view.paintAll(this.heat); else this.view.clear();
      this.notify('view');
      return;
    }
    const work = within || this.tasks.begin('nets', 'Colouring all nets', ['colour', 'draw']);
    if (within) work.enter('colour');
    try {
      this.heat = await work.during((task) => this.ask('/heatmap', (sessionId) => ({ sessionId, metric, tech: this.tech(), task })));
      if (run === this.netRun) {
        await work.beforeDrawing();
        if (run === this.netRun) { this.view.paintAll(this.heat); this.notify('view'); }
      }
      const left = this.heat.netsLeftOut;
      if (within) await work.pictured(); else { await work.pictured(); work.done(left ? `${left} net${left === 1 ? '' : 's'} left out: not solved` : undefined); }
    } catch (error) { if (within) throw error; if (isAbort(error)) work.drop(); else work.fail(error); }
  }

  // ---- one net --------------------------------------------------------------------------------------------------------
  /** target: { net } or { indices } (with an optional `net` as label). */
  async select(target, { fly = false, mark = false } = {}) {
    if (this.selected?.net !== target.net || target.indices) this.item = null;
    this.selected = { net: target.net || null, indices: target.indices || null, simulated: this.origin.status === 'ready', result: null, error: null };
    this.trace = null;
    this.selected.mark = mark;                            // selected in the viewer together with the colours: one frame, not two
    this.notify('net', 'time');
    const done = await this.solve();
    if (done && fly) this.flyToNet();
  }
  deselect() {
    if (this.selected && this.origin.status === 'ready') { this.ours = ''; this.api.selection.clear(); }
    this.netRun += 1; this.selected = null; this.item = null; this.trace = null; this.picks = []; this.solving = false; this.view.clear(); this.notify('net', 'time', 'view');
    if (this.origin.status === 'ready') this.paintAll();
  }

  /** Ask for the selected net with the present metric and instant. The metal is solved once per net and record. */
  async solve({ quiet = false } = {}) {
    const run = ++this.netRun;
    const chosen = this.selected;
    if (!chosen || busy(this.origin)) return false;
    this.solving = true; this.kept = false; this.netTech = this.techNow(); chosen.error = null;
    if (!quiet) this.notify('net');
    const started = performance.now();
    const work = this.tasks.begin('net', `Currents of ${chosen.net || 'the selected metal'}`, [...(!this.sessionId && this.edited ? ['index', 'read', 'map'] : []), 'mesh', 'solve', 'draw']);
    try {
      let result;
      if (this.origin.status === 'ready') {
        chosen.simulated = true;
        const timeS = this.timeIndex == null ? null : timeOf(this.grid, this.timeIndex);
        const target = chosen.indices ? { indices: sample(chosen.indices, 400) } : { net: chosen.net };
        result = await work.during((task) => this.ask('/net', (sessionId) => ({ ...netRequest(target, { sessionId, metric: this.metric, tech: this.tech(), timeS, row: this.model.outdated }), task })));
        chosen.net = result.net; chosen.indices = null;
        if (this.model.outdated && run === this.netRun) { this.model = patchRow(this.model, result.net, result.row); this.notify('table'); }
      } else result = await this.solveDefault(chosen, run, work);
      if (run !== this.netRun) { work.drop(); return false; }
      if (!result) { work.drop(); this.solving = false; this.view.clear(); this.notify('net', 'view'); return false; }
      chosen.result = withInstant(result);
      if (chosen.former) { chosen.former = false; this.trace = null; }
      if (this.item) this.item = refind(result, this.item);
      await work.beforeDrawing();
      if (run !== this.netRun) { work.drop(); return false; }
      this.solving = false;
      this.timings.netMs = performance.now() - started;
      if (chosen.mark && chosen.net) this.markInViewer(chosen.net);
      chosen.mark = false;
      this.view.paintNet(result);
      this.timings.paintMs = performance.now() - started - this.timings.netMs;
      this.notify('net', 'view');
      if (this.grid) this.fetchTrace();
      work.drawn();
      return true;
    } catch (error) {
      if (isAbort(error) || run !== this.netRun) { work.drop(); return false; }
      work.fail(error);
      this.solving = false; chosen.error = error; chosen.result = null;
      this.view.clear();
      this.notify('net', 'view');
      return false;
    }
  }
  /** No simulation: a unit or typed current between two places of the conductor. */
  async solveDefault(chosen, run, work) {
    const { api } = this;
    if (!this.sessionId) await this.openLayout();
    if (!chosen.indices) {
      const key = viewerNet(api.layout.nets(), chosen.net);
      chosen.indices = key ? api.layout.shapes({ netKey: key }).map((shape) => shape.index)
        : (await this.call('/net-shapes', { sessionId: this.sessionId, net: chosen.net })).indices;
    }
    const { shapes } = api.layout.viewData();
    const doc = api.excitation?.get() || null;
    // pins inside a device belong to its interior, which is not part of the wiring; a coil is driven at its ports instead
    const inside = (api.layout.devices() || []).filter((d) => d.kind !== 'unknown').map((d) => d.hierPath);
    const devices = new Set(inside);
    const within = (path) => { for (let p = String(path || ''); p; p = p.slice(0, Math.max(0, p.lastIndexOf('/')))) if (devices.has(p)) return true; return false; };
    const allPins = (api.layout.pins() || []).filter((p) => !within(p.hierPath));
    const driveOf = async (indices, ends = []) => {
      const winding = this.picks.length >= 2 || !api.passives ? null : await windingOf(api.passives, indices, shapes, { signal: this.signal }).catch(() => null);
      return chooseDrive({ picks: this.picks, doc, located: doc ? api.excitation.forNet(indices) : [], winding, pins: pinsOnConductor(allPins, indices, shapes), ends, current: this.current });
    };
    const metal = await this.connected(sample(chosen.indices, 400));
    if (!metal.direct) chosen.indices = metal.shapeIndices;    // a pin or label figure: the metal below it is meant
    chosen.drive = await driveOf(chosen.indices);
    if (chosen.drive.needPicks && metal.shapeIndices.length > chosen.indices.length) {
      const wider = await driveOf(metal.shapeIndices);         // the net may end at a coil that carries another name or none
      if (!wider.needPicks) { chosen.indices = metal.shapeIndices; chosen.drive = wider; }
    }
    if (chosen.drive.needPicks) chosen.drive = await driveOf(chosen.indices, metal.ends);
    if (run !== this.netRun || chosen.drive.needPicks) return null;
    const body = { ...netRequest({ indices: chosen.indices }, { sessionId: this.sessionId, metric: this.metric, tech: this.tech() }), terminals: chosen.drive.terminals };
    // a pin drawn on metal the analysis leaves to a device: the device contacts are certainly on the wiring
    const contacts = ['pins', 'coil'].includes(chosen.drive.kind) && metal.ends.length ? chooseDrive({ ends: metal.ends, current: this.current }) : null;
    const result = await work.during((task) => this.ask('/net', (sessionId) => ({ ...body, sessionId, task, ...(contacts ? { orTerminals: contacts.terminals } : {}) })));
    if (result.usedOther) chosen.drive = contacts;
    return result;
  }
  /** { shapeIndices, direct, ends }: everything connected to some shapes, through coils and whatever the names say. */
  connected(indices) { return this.ask('/connected', (sessionId) => ({ sessionId, indices })); }
  setPicks(picks) {
    this.picks = picks;
    if (picks.length < 2) { this.notify('net'); return; }
    const chosen = this.selected || { net: null };
    if (chosen.indices) this.select({ net: chosen.net, indices: chosen.indices }); else this.selectMetal(picks[0].shapeIndex);
  }
  /** A click on metal without a net name. */
  async selectMetal(shapeIndex) {
    if (this.origin.status === 'ready') { this.select({ net: null, indices: [shapeIndex] }); return; }
    const layer = this.api.layout.viewData().shapes[shapeIndex]?.layer || '';
    const metal = await this.connected([shapeIndex]).catch(() => null);
    if (!this.signal.aborted) this.select({ net: `Metal on ${layer}`, indices: metal?.shapeIndices.length ? metal.shapeIndices : [shapeIndex] });
  }
  setCurrent(current) { this.current = current; if (this.selected) this.solve(); }

  viewerSelection() { const now = this.api.selection.get(); return { keys: (now?.netKeys || []).join(), module: (now?.instancePaths || []).join() }; }

  // ---- what the user does in the viewer -------------------------------------------------------------------------------------
  onSelection(selection) {
    const now = { keys: (selection?.netKeys || []).join(), module: (selection?.instancePaths || []).join() };
    const { keys, module } = now;
    // the viewer keeps the net selected when a module is chosen: what changed is what the user did
    const before = this.seen || { keys: '', module: '' };
    this.seen = now;
    const moduleOnly = module && module !== before.module && (keys === before.keys || keys === this.ours) && !selection.tracedShapeIndices?.length;
    if (!moduleOnly && this.ours != null && keys === this.ours && !selection?.tracedShapeIndices?.length) return Boolean(keys);
    if (keys && keys !== this.ours) this.ours = null;    // nothing selected for a moment (a reload) says nothing about the net on show
    clearTimeout(this.selectionTimer);
    this.hint = null;
    if (moduleOnly) { if (!busy(this.origin)) this.onModule(selection); return true; }
    const target = selectionTarget(this.api, selection);
    if (!target || busy(this.origin)) return Boolean(target);
    this.selectionTimer = this.later(120, () => {
      const pick = this.lastPick && performance.now() - this.lastPick.at < 1200 ? this.lastPick.shapeIndex : null;
      const indices = pick != null && target.indices.includes(pick) ? [pick] : target.indices;
      if (busy(this.origin)) return;
      this.picks = [];
      if (this.origin.status === 'ready') {
        if (pick != null && this.selected?.result?.maps.shapeIndices.includes(pick)) return;  // a click on the net on show reads a value
        // by name where the table knows it: the figure that carries the name may be a pin without metal
        const row = pick == null && target.name ? rowNamed(this.model, target.name) : null;
        if (row && row.net === this.selected?.net && (this.selected.result || this.solving)) return;   // on show already
        this.select(row ? { net: row.net } : { net: target.label, indices });
      } else this.select({ net: target.label, indices: target.indices });
    });
    return true;
  }
  /** A module: an inductor or transformer is driven at its ends, anything else has no current of its own. */
  async onModule(selection) {
    const passive = await selectedPassive(this.api, selection, { signal: this.signal }).catch(() => null);
    if (this.signal.aborted || busy(this.origin)) return;
    if (passive) { this.picks = []; this.select(this.origin.status === 'ready' ? { net: null, indices: passive.indices } : { net: passive.label, indices: passive.indices }); return; }
    if (!this.selected || !this.selected.result) { this.hint = 'A module is selected. Currents belong to nets: choose one, or click its metal.'; this.notify('net'); }
  }
  onPick(pick) {
    if (!pick || pick.shapeIndex == null) return;
    this.lastPick = { shapeIndex: pick.shapeIndex, at: performance.now() };
    if (this.picking) return;
    const result = this.selected?.result;
    if (!result || !result.maps.shapeIndices.includes(pick.shapeIndex)) {
      if (pick.netKey == null && !pick.pin && pick.button !== 2 && !busy(this.origin)) this.selectMetal(pick.shapeIndex);
      return;
    }
    const hit = itemAt(result, this.calculated(pick.layer), pick.point, pick.shapeIndex);
    if (hit) this.point(hit, { locate: true });
  }
  /** Show one segment or cut array: read-out, marker, waveform. */
  point(hit, { fly = false, locate = false } = {}) {
    this.item = hit;
    this.view.markItem();
    if (fly) this.flyToPoint(this.drawn(hit.item.at, hit.item.layer));
    this.notify('item');
    if (locate) this.notify('locate');
    if (this.grid) this.fetchTrace();
  }
  markInViewer(net) {
    const key = viewerNet(this.api.layout.nets(), net);
    if (!key) return;
    this.ours = key;                                      // must not come back as the user's
    this.api.selection.selectNet(key, { fly: false });
  }
  flyToNet() {
    const box = this.selected?.result && bboxOf(this.api, this.selected.result.maps.shapeIndices);
    if (box) this.api.camera.flyTo({ bbox: box }, { padding: 0.25 });
  }
  /** What the results call a layer of the layout, when the technology has another name for it. */
  calculated(layer) { const name = String(layer || '').toUpperCase(); return this.layerNames?.[Object.keys(this.layerNames).find((k) => k.toUpperCase() === name)] ?? layer; }
  /** A place of the backend on the layer as the viewer draws it (its stack may have other heights). */
  drawn(at, layer) {
    if (!this.faces) this.faces = new Map(this.api.stack.layers().map((l) => [String(l.name).toUpperCase(), /via|contact|cut/i.test(l.semantic || '') ? (l.zBottomUm + l.zTopUm) / 2 : l.zTopUm]));
    const name = String(layer).toUpperCase();
    const z = this.faces.get(name) ?? this.faces.get(Object.keys(this.layerNames || {}).find((k) => this.layerNames[k].toUpperCase() === name)?.toUpperCase());
    return Number.isFinite(z) ? { x: at.x, y: at.y, zUm: z } : at;
  }
  flyToPoint(at, radius = 0) {
    const info = this.api.layout.info();
    const size = info?.bounds ? Math.hypot(info.bounds.maxX - info.bounds.minX, info.bounds.maxY - info.bounds.minY) : 100;
    const pad = Math.max(3, radius, 0.03 * size);
    this.api.camera.flyTo({ bbox: { min: [at.x - pad, at.y - pad], max: [at.x + pad, at.y + pad] }, zUm: at.zUm });
  }
  /** The worst place of a table row or hot spot: select its net, fly there, show its numbers. */
  async goTo(net, spot) {
    if (this.selected?.net !== net || !this.selected.result) await this.select({ net }, { mark: true });
    const result = this.selected?.result;
    if (!result || !spot) return;
    const list = spot.type === 'via' ? result.vias : result.runs;
    let best = null;
    for (const item of list) {
      if (item.layer !== spot.layer) continue;
      const d = Math.hypot(item.at.x - spot.at.x, item.at.y - spot.at.y);
      if (!best || d < best.d) best = { d, kind: spot.type === 'via' ? 'cut' : 'run', item };
    }
    if (best) this.point(best, { fly: true, locate: true });
  }

  // ---- display ---------------------------------------------------------------------------------------------------------------
  setMetric(metric) {
    if (metric === this.metric) return;
    this.metric = metric; this.api.storage.set('metric', metric);
    this.notify('view');
    if (this.selected) this.solve(); else this.paintAll();
  }
  setDisplay(patch) {
    for (const [key, value] of Object.entries(patch)) { this[key] = value; this.api.storage.set(key, value); }
    this.view.redraw(true);
    this.notify('view');
  }
  onTechnology() {
    clearTimeout(this.techTimer);
    this.notify('tech', 'origin');
    this.techTimer = this.later(80, async () => {         // limits: ratios only; conductivities: the nets on those layers
      const started = performance.now();
      if (this.sessionId && this.asked && this.asked !== sessionConventions(this.api)) { await this.reindex(); return; }   // roles and connections: another layout
      const now = this.techNow();                        // the viewer says it again after a reload, and for what is not used here
      if (this.selected && this.netTech !== now) await this.solve();    // what is on show first, the other nets after it
      if (this.origin.status === 'ready' && !this.model.outdated && this.tableTech !== now) this.followTable();
      this.timings.techMs = performance.now() - started;
      this.notify('tech');
    });
  }
  placeholders() {
    const table = this.api.tech?.get?.();
    const used = this.model.rows.size ? null : this.selected?.result?.limits?.map((l) => l.name) || null;
    return table ? placeholders(table, used) : { count: 0, layers: [] };
  }

  /** What the numbers of the net on show are: avg, rms, peak, or `now` at one instant. */
  get shown() { return this.selected?.result?.time ? 'now' : this.metric; }

  // ---- time -------------------------------------------------------------------------------------------------------------------------
  /** index: sample of the window, or null for the statistics. Only the values of the net on show change. */
  setTime(index) {
    this.timeIndex = index == null || !this.grid ? null : clampIndex(this.grid, index);
    this.notify('time');
    clearTimeout(this.settleTimer);
    if (this.timeIndex == null) { this.timeWanted = null; this.solve(); return; }
    this.timeWanted = this.timeIndex;
    this.scrub();
  }
  async scrub() {
    if (this.scrubbing) return;
    this.scrubbing = true;
    const work = this.tasks.begin('instant', 'Currents at one instant', ['mesh', 'solve']);
    try {
      while (this.timeWanted != null && this.selected?.result) {
        const index = this.timeWanted;
        const run = this.netRun;
        this.timeWanted = null;
        const { net } = this.selected;
        const started = performance.now();
        const reply = await work.during((task) => this.ask('/net', (sessionId) => ({ ...netRequest({ net }, { sessionId, metric: this.metric, tech: this.tech(), timeS: timeOf(this.grid, index), valuesOnly: true }), task })));
        if (run !== this.netRun || this.timeIndex == null) return;
        this.view.paintValues(reply.maps);
        this.timings.scrubMs = performance.now() - started;
        this.notify('frame');
      }
      // directions and labels once the slider rests
      clearTimeout(this.settleTimer);
      this.settleTimer = this.later(260, () => { if (this.timeIndex != null) this.solve(); });
      work.done();
    } catch (error) { if (!isAbort(error)) work.fail(error); } finally { work.drop(); this.scrubbing = false; if (this.timeWanted != null) this.scrub(); }
  }
  async fetchTrace() {
    const { net } = this.selected;
    const hit = this.item;
    const key = `${net}|${hit ? `${hit.kind}${hit.item.run ?? hit.item.cut}` : ''}`;
    if (this.trace?.key === key) return;
    if (this.selected.former) { if (!this.solving) this.solve(); return; }   // numbers of the former layout: solved again, then asked
    try {
      const reply = await this.ask('/trace', (sessionId) => ({ sessionId, net, ...(hit ? { [hit.kind]: hit.item[hit.kind] } : {}) }));
      if (this.selected?.net === net && this.item === hit) { this.trace = { key, ...reply }; this.notify('time'); }
    } catch (error) { if (!isAbort(error)) this.trace = null; }
  }

  // ---- files ---------------------------------------------------------------------------------------------------------------------------
  async exportReport(format) {
    if (this.model.outdated) await this.update();         // a file must not mix two layouts
    if (!this.sessionId) await this.openLayout();
    const work = this.tasks.begin('export', `Report as ${format.toUpperCase()}`, ['nets', 'write']);
    try {
      const response = await work.during((task) => this.api.backend.fetch('/export', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sessionId: this.sessionId, format, tech: this.tech(), electrical: this.electrical(), task }) }));
      if (!response.ok) { const reply = await response.json().catch(() => null); throw new Error(reply?.error?.message || `HTTP ${response.status}`); }
      const blob = await response.blob();
      const name = `${(this.api.layout.info()?.cell || 'layout').replace(/[^\w.-]+/g, '_')}-current-density.${format}`;
      save(blob, name);
      work.done(name);
      return blob.size;
    } catch (error) { work.fail(error); throw error; }
  }
  async saveMapTemplate() {
    const doc = await this.ask('/map', (sessionId) => ({ sessionId, template: true }));
    save(new Blob([JSON.stringify(doc, null, 1)], { type: 'application/json' }), 'iprobe-map.json');
  }
}

function save(blob, name) {
  const link = Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: name });
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 2000);
}
function benchName(load) {
  const bench = load?.waveforms?.source?.testbench;
  return bench?.cell ? [bench.library, bench.cell].filter(Boolean).join('/') : null;
}
const sample = (list, count) => (list.length <= count ? list : Array.from({ length: count }, (_, k) => list[Math.floor((k * list.length) / count)]));
