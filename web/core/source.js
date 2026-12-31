// Where the currents come from, as a small state machine (pure; tests/source in tests).
//
//   empty --open--> loading --loaded--> ready            a waveform file
//   empty --simulate--> simulating --loaded--> ready      a testbench or netlist
//   any   --failed / cancelled--> the state before, with the reason kept in `error`
//
// "empty" is a working state: the mode then shows the density for a default drive and says so.

export const EMPTY = Object.freeze({ status: 'empty', source: null, load: null, job: null, error: null, before: null });

export function step(state, event) {
  switch (event.type) {
    case 'open':
      return { ...state, status: 'loading', pending: event.source, job: null, error: null, before: settled(state) };
    case 'simulate':
      return { ...state, status: 'simulating', pending: event.source, job: event.job || null, error: null, before: settled(state) };
    case 'progress':
      return state.status === 'simulating' ? { ...state, job: event.job } : state;
    case 'loaded':
      return { status: 'ready', source: event.source || state.pending || state.source, load: event.load, job: null, error: null, before: null };
    case 'refreshed':                                    // the same record on a changed layout
      return state.status === 'ready' ? { ...state, load: event.load } : state;
    case 'failed': {
      const back = state.before || (state.status === 'ready' ? settled(state) : EMPTY);
      return { ...EMPTY, ...back, error: { code: event.error?.code || null, message: event.error?.message || 'failed', detail: event.error?.detail || null, log: event.error?.log || null, what: state.status } };
    }
    case 'cancelled':
      return { ...EMPTY, ...(state.before || {}), error: null };
    case 'dismiss':
      return { ...state, error: null };
    case 'clear':
      return EMPTY;
    default:
      return state;
  }
}
const settled = (state) => (state.status === 'ready' ? { status: 'ready', source: state.source, load: state.load } : state.before);

export const busy = (state) => state.status === 'loading' || state.status === 'simulating';

/** Short name of a source for headings and the recent list. */
export function sourceTitle(source) {
  if (!source) return 'No simulation';
  if (source.label) return source.label;
  const parts = String(source.path || '').split(/[\\/]/).filter(Boolean);
  const last = parts.at(-1) || 'waveforms';
  return /^(waves?|waveforms?(\.json|\.npz)?)$/i.test(last) && parts.length > 1 ? `${parts.at(-2)}/${last}` : last;
}

/** What the loaded record is, for the card: rows of [term, value]. `load` is the answer of /load. */
export function describeWindow(load) {
  const wave = load?.waveforms || {};
  const time = wave.time || {};
  const window = wave.window || {};
  const span = Number(time.t1S) - Number(time.t0S);
  const periods = window.f0Hz > 0 && window.mode !== 'tail' ? Math.round((span + Number(time.dtS || 0)) * window.f0Hz) : null;
  return {
    fromS: time.t0S, toS: time.t1S, points: time.count, periods, f0Hz: window.f0Hz || null,
    settled: window.steady ? window.steady.steady !== false : !/not settled/i.test(window.note || ''),
    note: window.note || '', devices: load?.coverage?.instances ?? null, terminals: wave.terminals ?? null, ports: wave.ports ?? null,
  };
}

/** Coverage and what has no place, ready to show. */
export function describeCoverage(load) {
  const coverage = load?.coverage || {};
  const unmatched = load?.map?.unmatched || {};
  const counts = unmatched.counts || {};
  const milli = (row) => (row.rmsA != null ? row.rmsA : null);
  const rows = [
    ...(unmatched.schematic || []).map((r) => ({ kind: 'device', name: r.instance, rmsA: milli(r), reason: r.reason })),
    ...(unmatched.terminals || []).map((r) => ({ kind: 'contact', name: `${r.instance} : ${r.net}`, rmsA: milli(r), reason: r.reason })),
    ...(unmatched.nets || []).map((r) => ({ kind: 'net', name: r.net, rmsA: null, reason: r.reason })),
    ...(unmatched.layout || []).map((r) => ({ kind: 'layout device', name: r.layout, rmsA: null, reason: r.reason })),
  ];
  const share = coverage.currentRmsFraction;
  return {
    share: share == null ? null : Math.min(1, share),
    // elements of the netlist without a shape by nature (wiring parasitics written back): not a gap of the map
    ideal: coverage.totalRmsA > 0 && coverage.idealRmsA > 0 ? coverage.idealRmsA / coverage.totalRmsA : 0, devices: [coverage.instancesMatched ?? 0, coverage.instances ?? 0],
    nets: [coverage.netsMatched ?? 0, coverage.nets ?? 0], rows,
    total: (counts.schematic || 0) + (counts.terminals || 0) + (counts.nets || 0) + (counts.layout || 0),
    // a missing device or a visible share of the current matters; a bulk terminal without metal does not
    level: share == null ? 'warn' : share < 0.9 ? 'error' : share < 0.99 || counts.schematic ? 'warn' : 'ok',
  };
}

/** What the technology does not say about the drawn layers, as one sentence, or null. `known`: metals whose data was given since
 *  (in the Technology window). */
export function describeLayers(load, known = []) {
  const out = (load?.layersLeftOut || []).slice().sort((a, b) => b[1] - a[1]);
  const list = (names) => `${names.slice(0, 4).join(', ')}${names.length > 4 ? ` and ${names.length - 4} more` : ''}`;
  const said = [];
  if (out.length) said.push(`No layer data for ${list(out.map(([name]) => name))}: drawn there, missing here. If one of them is wiring, its nets are open.`);
  const given = new Set(known.map((name) => String(name).toUpperCase()));
  const assumed = (load?.metalsAssumed || []).filter((name) => !given.has(String(name).toUpperCase()));
  if (assumed.length) said.push(`Assumed data for ${list(assumed)}: check thickness and resistance.`);
  return said.length ? said.join(' ') : null;
}

/**
 * Where thicknesses and conductivities come from: { name, warning, roles }. `layers`: { path, own } of the session, `facts`: layerFacts() of
 * the Technology table, null when a technology file was given to Iprobe. `roles`: no layer is known as metal, so there is nothing to compute.
 */
export function describeLayerData(layers, facts) {
  const file = layers?.path ? layers.path.split(/[\\/]/).pop() : null;
  if (!facts) return { name: file || 'layer stack of the viewer', warning: null, roles: false };
  const { metals, placeholder, edited } = facts;
  if (!metals.length) return { name: file || 'none', warning: 'No layer of this layout is known as metal, so no current can be placed. Say what the layers are.', roles: true };
  const all = edited.length === metals.length;
  const name = all ? 'Technology window' : `${file || (placeholder.length === metals.length ? 'placeholders' : 'layer stack of the viewer')}${edited.length ? `, ${edited.length} of ${metals.length} metals from the Technology window` : ''}`;
  const list = `${placeholder.slice(0, 4).join(', ')}${placeholder.length > 4 ? ` and ${placeholder.length - 4} more` : ''}`;
  const warning = !placeholder.length ? null
    : `${placeholder.length === metals.length ? 'All metal thicknesses are placeholders' : `${list}: the thickness is a placeholder`}. Densities and their shares there are not usable until you give the real one; currents per cut are.`;
  return { name, warning, roles: false };
}

/** What the peaks rest on when the samples miss a visible part of them, or null. */
export function describePeaks(load) {
  const { peaks, time } = load?.waveforms || {};
  if (!(peaks?.missed >= 0.1)) return null;
  return `Peaks are those of the samples, one every ${Number((time.dtS * 1e12).toPrecision(3))} ps: up to ${Math.round(100 * peaks.missed)} % of a peak the simulator saw is missing (${peaks.rows} terminal${peaks.rows === 1 ? '' : 's'}). Simulate with more samples to judge peaks.`;
}

/** Kirchhoff check of the simulated record in one line. */
export function describeBalance(load) {
  const k = load?.kirchhoff;
  if (!k || !k.nets) return null;
  const bad = k.netsOver5Percent || 0;
  const residual = Number(k.weightedResidual) || 0;
  return { ok: bad === 0, text: bad ? `${bad} of ${k.nets} nets do not balance` : `${k.nets} of ${k.nets} nets balance`, residual,
    worst: bad ? (k.worst || []).filter((r) => r.residual > 0.05).slice(0, 5).map((r) => r.net) : [] };
}
