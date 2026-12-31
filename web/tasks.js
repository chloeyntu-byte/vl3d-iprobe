// Waiting, made visible: every request that may take a while is a task in the viewer's task area (api.ui.tasks). The stage and the
// share come from the backend (`GET /progress/<task>`), which names what it is doing; the panel shows the same report.
import { reported, stages } from './core/stages.js';

const POLL_MS = 350;
const SLOW_S = 0.6;
const frame = () => new Promise((done) => { let once = () => { once = () => {}; clearTimeout(timer); done(); }; const timer = setTimeout(() => once(), 400); requestAnimationFrame(() => once()); });
let serial = 0;
let drawS = 0;                        // how long the picture took the last time: the render loop has no other way to say it

/** One task: `during(send)` reports what the backend does while `send(name)` waits for its answer. */
class Work {
  constructor(tasks, id, title, ids, { cancel } = {}) {
    this.tasks = tasks; this.ids = ids; this.id = id;
    this.handle = tasks.api.ui.tasks.start({ id, title, source: 'iprobe', kind: `${title} ${tasks.api.layout?.info()?.key || ''}`, stages: stages(ids), ...(cancel ? { cancel } : {}), signal: tasks.signal });
    this.report = null; this.started = performance.now();
  }
  update(patch) {
    this.report = { ...this.report, ...patch };
    this.handle.update(patch);
    this.tasks.changed(this.id, this.report);
  }
  /** `progress` in the backend's form; `drawing`: the picture is drawn after this stage. */
  tell(progress, drawing = false) { const patch = reported(progress, this.ids, drawing ? drawS : 0); if (patch) this.update(patch); }
  async during(send) {
    serial += 1;
    const name = `${this.id}-${serial}-${Date.now().toString(36)}`;
    let waiting = true;
    const poll = async () => {
      if (!waiting || this.tasks.signal.aborted) return;
      const progress = await this.tasks.api.backend.json(`/progress/${name}`).catch(() => null);
      if (!waiting) return;
      if (progress?.state === 'running') this.tell(progress);
      timer = setTimeout(poll, POLL_MS);
    };
    let timer = setTimeout(poll, POLL_MS);
    try { return await send(name); } finally { waiting = false; clearTimeout(timer); }
  }
  /** The next stage begins; said at once, because a short one would be over before the backend is asked about it. */
  enter(stage) { this.update({ stage, fraction: null, etaS: null, detail: '' }); }
  /** The picture comes next. Drawing a large layout blocks the page: when it did the last time, the line is painted first. */
  async beforeDrawing() {
    this.enter('draw');
    if (this.handle.active && (drawS > SLOW_S || (performance.now() - this.started) / 1000 > SLOW_S)) await this.handle.paint();
    this.from = performance.now();
  }
  /** Ends the task when what was painted since `beforeDrawing` is on screen: the second frame comes after the first is drawn. */
  async drawn(detail) { await this.pictured(); this.done(detail); }
  /** Waits until that is so. */
  async pictured() { if (this.from) { await frame(); await frame(); drawS = (performance.now() - this.from) / 1000; } }
  done(detail) { this.handle.done(detail); this.tasks.changed(this.id, null); }
  /** Superseded by a later request, or the mode ended. */
  drop() { this.handle.cancelled?.(); this.tasks.changed(this.id, null); }
  fail(error) { this.handle.fail(error?.message || String(error)); this.tasks.changed(this.id, null); }
}

export class Tasks {
  constructor(api, signal, onChange) { Object.assign(this, { api, signal, onChange }); this.reports = new Map(); }
  begin(id, title, ids, options) { return new Work(this, id, title, ids, options); }
  /** The latest report of a task ({ stage, fraction, etaS, detail }), or null: for the panel. */
  report(id) { return this.reports.get(id) || null; }
  changed(id, report) { if (report) this.reports.set(id, report); else this.reports.delete(id); if (!this.signal.aborted) this.onChange(id); }
}
