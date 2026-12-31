// What is sent to the backend (pure; tested). Routes and fields: docs/IPROBE.md, sections 5 and 7.

const LIMIT_KEYS = ['jAvgMaPerUm2', 'jRmsMaPerUm2', 'jPeakMaPerUm2', 'iAvgMaPerCut', 'iRmsMaPerCut', 'iPeakMaPerCut'];
const text = (value) => String(value ?? '').trim();

/** Fields of the set-up form with their defaults. */
export const FORM = Object.freeze({
  kind: 'testbench', library: '', cell: '', view: '', cdsLib: '', dut: '', stop: '50n', periods: 10, samples: 128, accurate: false,
  test: '', corner: '', variables: '', models: '', netlist: '', result: '', waveforms: '', names: '',
});

const TIME = /^\d*\.?\d+(e[+-]?\d+)?\s*(f|p|n|u|µ|m)?s?$/i;

/** The first thing that is wrong with the form as { field, message }, or null. */
export function formProblem(form) {
  if (text(form.names) && !absolute(form.names)) return { field: 'names', message: 'Enter the full path of the cross reference or map' };
  if (form.kind === 'file') {
    if (!text(form.waveforms)) return { field: 'waveforms', message: 'Enter the path of a waveform file or directory' };
    return absolute(form.waveforms) ? null : { field: 'waveforms', message: 'Enter the full path' };
  }
  if (form.kind === 'testbench') {
    if (!text(form.library)) return { field: 'library', message: 'Enter the library of the testbench' };
    if (!text(form.cell)) return { field: 'cell', message: 'Enter the cell of the testbench' };
    if (!text(form.cdsLib)) return { field: 'cdsLib', message: 'Enter the cds.lib that defines the library' };
    if (!absolute(form.cdsLib)) return { field: 'cdsLib', message: 'Enter the full path of cds.lib' };
  } else {
    if (!text(form.netlist)) return { field: 'netlist', message: 'Enter the path of the netlist' };
    if (!absolute(form.netlist)) return { field: 'netlist', message: 'Enter the full path of the netlist' };
    if (text(form.result) && !absolute(form.result)) return { field: 'result', message: 'Enter the full path of the result' };
  }
  if (!TIME.test(text(form.stop)) || !(parseFloat(text(form.stop)) > 0)) return { field: 'stop', message: 'Enter a time such as 50n' };
  const periods = Number(form.periods);
  if (!Number.isInteger(periods) || periods < 1 || periods > 1000) return { field: 'periods', message: 'Enter a whole number from 1 to 1000' };
  const samples = Number(form.samples ?? 128);
  if (!Number.isInteger(samples) || samples < 16 || samples > 2048) return { field: 'samples', message: 'Enter a whole number from 16 to 2048' };
  return null;
}
const absolute = (path) => /^(\/|~|[A-Za-z]:[\\/])/.test(text(path));

/** Body of POST /sim. Blank fields are left out, so the backend's own defaults apply. */
export function simRequest(form, { sessionId, tech, map } = {}) {
  const body = {};
  const put = (key, value) => { if (text(value)) body[key] = text(value).replace('µ', 'u'); };
  if (form.kind === 'testbench') {
    body.tb = [form.library, form.cell, form.view].map(text).filter(Boolean).join('/');
    for (const key of ['cdsLib', 'test', 'corner']) put(key, form[key]);
  } else {
    put('netlist', form.netlist);
    put('result', form.result);
  }
  for (const key of ['dut', 'stop', 'variables', 'models']) put(key, form[key]);
  body.periods = Number(form.periods) || 10;
  if (Number(form.samples) && Number(form.samples) !== 128) body.samples = Number(form.samples);
  if (form.accurate) body.accurate = true;
  return attach(body, { sessionId, tech, map });
}

/** Body of POST /load. `map`: null, { path }, { lvs: path } or { document }. */
export function loadRequest(path, { sessionId, tech, map } = {}) {
  return attach({ waveforms: text(path) }, { sessionId, tech, map });
}
function attach(body, { sessionId, tech, map }) {
  if (sessionId) body.sessionId = sessionId;
  if (tech) body.tech = tech;
  if (map?.document) body.map = map.document;
  else if (map?.lvs) body.lvs = [map.lvs];
  else if (map?.path) body.map = map.path;
  return body;
}

/** A path typed for the map: LVS cross-reference files go in as such, everything else is a map file. */
export function mapSource(path) {
  const value = text(path);
  if (!value) return null;
  return /\.(ixf|nxf)$/i.test(value) ? { lvs: value } : { path: value };
}

/** The part of `api.tech.export()` the backend needs to judge densities: small enough for every request. */
export function techLimits(table) {
  if (!table || !Array.isArray(table.layers)) return null;
  const layers = table.layers.filter((l) => ['metal', 'via', 'contact', 'poly'].includes(l.role)).map((l) => {
    const limits = {};
    for (const key of LIMIT_KEYS) if (Number.isFinite(l.limits?.[key])) limits[key] = l.limits[key];
    const row = { name: l.name, limits, limitsSource: l.limitsSource };
    for (const key of ['material', 'materialSource', 'thickClass']) if (l[key]) row[key] = l[key];
    if (l.sources?.thicknessUm === 'user' && l.thicknessUm > 0) row.thicknessUm = l.thicknessUm;
    return row;
  });
  return { schema: 'vl3d.tech.v1', thickThresholdUm: table.thickThresholdUm, layers };
}

const ELECTRICAL = ['conductivitySPerM', 'sheetResistanceOhmSq', 'rhoVsWidth', 'resistancePerCutOhm', 'cutSizeUm'];
/** Electrical values the backend cannot read from the layer profile: edited by the user, or assumed by the viewer because the
 *  profile says nothing. They change the split between parallel paths, as a thickness does. null when there are none. */
export function electricalValues(table) {
  const layers = [];
  for (const layer of table?.layers || []) {
    const sources = layer.sources || {};
    const thicker = sources.thicknessUm === 'user' && layer.thicknessUm > 0;
    const electrical = sources.material === 'user' || ELECTRICAL.some((key) => ['user', 'assumed', 'default'].includes(sources[key]));
    if (!thicker && !electrical) continue;
    const kept = [...(electrical ? [...ELECTRICAL, 'material'] : []), ...(thicker ? ['thicknessUm'] : [])].filter((key) => layer[key] != null);
    layers.push({ name: layer.name, ...Object.fromEntries(kept.map((key) => [key, layer[key]])), sources: Object.fromEntries(kept.map((key) => [key, sources[key]])) });
  }
  return layers.length ? { schema: 'vl3d.tech.v1', layers } : null;
}

const RESISTANCE = ['conductivitySPerM', 'sheetResistanceOhmSq', 'rhoVsWidth'];
/**
 * What the densities rest on, as the Technology table says now: { metals, placeholder, edited, known }, names of metals whose thickness is
 * only the height they are drawn with, that carry values of the user, whose thickness and resistance are both given.
 */
export function layerFacts(table) {
  const metals = (table?.layers || []).filter((l) => l.role === 'metal' && !l.sameAs);
  const drawn = (l) => (l.sources?.thicknessUm ? l.sources.thicknessUm === 'assumed' : l.approximate === true);
  const names = (test) => metals.filter(test).map((l) => l.name);
  return { metals: names(() => true), placeholder: names(drawn), edited: names((l) => ['thicknessUm', 'material', ...RESISTANCE].some((key) => l.sources?.[key] === 'user')),
    known: names((l) => !drawn(l) && RESISTANCE.some((key) => ['user', 'profile', 'derived'].includes(l.sources?.[key]))) };
}

/** How many limits in use nobody has entered: { count, layers }. `used`: names of layers with a result, or null for all. */
export function placeholders(table, used = null) {
  const out = { count: 0, layers: [] };
  const want = used && new Set([...used].map((name) => String(name).toUpperCase()));
  for (const layer of table?.layers || []) {
    if (want && !want.has(String(layer.name).toUpperCase())) continue;
    const mine = LIMIT_KEYS.filter((key) => layer.limits?.[key] != null && layer.sources?.[key] === 'default').length;
    if (mine) { out.count += mine; out.layers.push(layer.name); }
  }
  return out;
}

/** Body of POST /net. `target`: { net } or { indices }. */
export function netRequest(target, { sessionId, metric, tech, timeS = null, valuesOnly = false, row = false } = {}) {
  const body = { sessionId, metric, tech };
  if (target.indices) body.indices = target.indices; else body.net = target.net;
  if (timeS != null) body.timeS = timeS;
  if (row) body.row = true;
  if (valuesOnly) body.valuesOnly = true; else Object.assign(body, { maxRuns: 4000, maxArrows: 400, topN: 12 });
  return body;
}

/** An error answer with the backend's own code: the viewer puts its prefix before the codes it does not know. */
export function backendError(error) {
  const own = /^VL3D-((?:RCP|IPR)-E\d+)$/.exec(error?.code || '');
  return own ? Object.assign(new Error(error.message, { cause: error }), { code: own[1] }) : error;
}
