// The simulation that is running. It goes on when the mode is switched off, and so does its line in the task area.
import { jobStages, jobUpdate } from './core/stages.js';

const sleep = (ms) => new Promise((done) => { setTimeout(done, ms); });

export class Jobs {
  constructor(api) { this.api = api; this.id = null; this.job = null; this.listeners = new Set(); this.watching = null; }
  /** Follow job `id`; resolves with its last state. `hear(job)` is told every state until `signal` aborts. */
  async follow(id, first, hear, signal) {
    const listener = (job) => { if (!signal.aborted) hear(job); };
    this.listeners.add(listener);
    try {
      if (this.id !== id || !this.watching) { this.id = id; this.job = first; this.watching = this.watch(id, first); }
      else if (this.job) listener(this.job);
      return await this.watching;
    } finally { this.listeners.delete(listener); }
  }
  async watch(id, first) {
    const { api } = this;
    let task = null;
    let misses = 0;
    try {
      for (let job = first; ;) {
        if (job) {
          this.job = job;
          task ||= api.ui.tasks.start({ id: 'run', kind: `run ${job.signature || job.label}`, title: `Testbench ${job.label}`, source: 'iprobe', stages: jobStages(job), elapsedS: job.elapsedSeconds,
            cancel: () => this.cancel() });
          for (const listener of [...this.listeners]) listener(job);
          if (job.state === 'running') task.update(jobUpdate(job));
          else {
            if (job.state === 'error') task.fail(job.error?.message || 'failed');
            else if (job.state === 'cancelled') task.cancelled?.();
            else task.done(this.listeners.size ? '' : 'Open Iprobe to see the currents');
            return job;
          }
        }
        await sleep(job ? (job.stage === 'simulate' ? 500 : 300) : misses ? 500 : 0);
        try { job = await api.backend.json(`/sim/${encodeURIComponent(id)}`); misses = 0; } catch (error) {
          misses += 1; job = null;                                    // a service that restarts has lost the job; one missed answer is nothing
          if (/E4004$/.test(error.code || '') || misses > 5) throw error;
        }
      }
    } catch (error) { task?.fail(error.message); throw error; } finally { if (this.id === id) this.watching = null; }
  }
  async cancel() {
    if (!this.id) return;
    await this.api.backend.fetch(`/sim/${encodeURIComponent(this.id)}`, { method: 'DELETE' }).catch(() => {});
    await this.watching?.catch(() => {});                 // until the tools have ended
  }
}
