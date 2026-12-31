// The steps of everything that takes time, in the words the user reads, and how the backend's reports become updates of a
// task in the viewer's task area (pure; tested). Nothing is estimated here: what is not reported is not shown.

export const LABELS = Object.freeze({
  index: 'Index the layout', read: 'Read the waveforms', map: 'Find devices and nets', mesh: 'Mesh the metal', solve: 'Solve the currents',
  nets: 'Solve the nets', colour: 'Colour the layout', draw: 'Draw', write: 'Write the report',
  netlist: 'Netlist', simulate: 'Simulate', convert: 'Convert',
});
export const stages = (ids) => ids.map((id) => ({ id, label: LABELS[id] || id }));

/** An answer of `GET /progress/<task>` (or the `progress` of /overview) as an update. `known`: the stages the task has. */
export function reported(progress, known, moreS = 0) {
  if (!progress?.stage || !known.includes(progress.stage)) return null;
  const counted = progress.fraction != null;
  const etaS = progress.etaS != null ? progress.etaS + moreS : null;     // what is left of this stage, and what follows it
  return { stage: progress.stage, fraction: counted ? progress.fraction : null, etaS, detail: progress.detail || '' };
}

/** Time left in the words of the task area: an estimate is not told to the second. */
export function aboutLeft(seconds) {
  if (seconds == null || !(seconds > 0)) return '';
  const step = seconds < 10 ? 1 : seconds < 60 ? 5 : seconds < 300 ? 10 : 60;
  const whole = Math.max(1, Math.round(seconds / step) * step);
  if (whole < 60) return `about ${whole} s left`;
  if (whole < 3600) return `about ${Math.floor(whole / 60)} min${whole % 60 ? ` ${whole % 60} s` : ''} left`;
  return `about ${Math.floor(whole / 3600)} h${Math.floor((whole % 3600) / 60) ? ` ${Math.floor((whole % 3600) / 60)} min` : ''} left`;
}

/** Counted text of a table pass: "12 of 21 nets · VSS". */
export const netsDone = (progress) => ({ ...progress, detail: [progress.total ? `${progress.done} of ${progress.total} nets` : '', progress.detail].filter(Boolean).join(' · ') });

/** A simulation job of the backend. No weights: the task area then shows the share of the present stage, as the panel does. */
export const jobStages = (job) => stages(job.stages.map((stage) => stage.id));
export function jobUpdate(job) {
  return { stage: job.stage, fraction: job.stage === 'simulate' ? job.fraction ?? null : null, etaS: job.etaS ?? null,
    detail: job.message ? job.message[0].toUpperCase() + job.message.slice(1) : '' };
}
