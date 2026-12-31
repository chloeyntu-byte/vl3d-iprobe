// What survives switching the mode off and on and a reload of the layout file (pure; tested).
import { mapSource } from './requests.js';

/** The state worth keeping. `resume` is plain data; `live` holds what was computed, for the same page only. */
export function capture(session) {
  // a record that is just being read is asked for again; what was there before it does not come back
  const reading = session.origin.status === 'loading' && session.origin.pending?.path ? session.origin.pending : null;
  const source = reading || session.origin.source; const load = reading ? null : session.origin.load;
  const chosen = session.selected;
  return {
    resume: {
      layoutKey: session.layoutKey, version: session.version, sessionId: session.sessionId, base: session.base,
      source: source ? { ...source } : null, map: session.map || null, load, jobId: session.origin.job?.jobId || null,
      form: { ...session.form }, picks: chosen ? [] : session.picks,
      net: chosen ? { net: chosen.net, simulated: chosen.simulated, indices: chosen.simulated ? null : chosen.indices || null } : null,
      metric: session.metric, colourBy: session.colourBy, timeIndex: session.timeIndex, arrows: session.arrows, seeThrough: session.seeThrough, tab: session.tab, dock: session.dockOpen,
      viewer: session.viewerSelection?.() ?? null, tables: session.tableState?.() ?? null,
    },
    live: { model: session.model, heat: session.heat || null, netTech: session.netTech || null, tableTech: session.tableTech || null, layers: session.layers || null, requested: session.requested || null, asked: session.asked || null, layerNames: session.layerNames || null, following: Boolean(session.following), machine: session.machine?.tools ? session.machine : null, item: session.item, trace: session.trace,
      chosen: chosen?.result && !session.solving ? { result: chosen.result, drive: chosen.drive || null, metric: session.metric, timeIndex: session.timeIndex, former: Boolean(chosen.former) } : null },
  };
}

/** Deep-link parameters (strings) or a captured state -> what to start with. */
export function startPlan(params = {}, layoutKey = null) {
  const r = params.resume && typeof params.resume === 'object' ? params.resume : null;
  if (r && r.layoutKey === layoutKey) return { ...r, live: params.live || null, resumed: true };
  const pick = (value, allowed, fallback) => (allowed.includes(value) ? value : fallback);
  return {
    resumed: false, source: params.waveforms ? { kind: 'file', path: String(params.waveforms) } : null, map: mapSource(params.map),
    net: params.net ? { net: String(params.net), simulated: true } : null, metric: pick(params.metric, ['avg', 'rms', 'peak'], null),
    colourBy: pick(params.colour, ['limit', 'density'], null), timeIndex: null,
  };
}

/** Newest first, one entry per path. */
export function addRecent(list, entry, limit = 8) {
  return [entry, ...(list || []).filter((e) => e.path !== entry.path)].slice(0, limit);
}
