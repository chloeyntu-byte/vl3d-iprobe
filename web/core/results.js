// Backend results -> rows, colours, read-outs (pure; tested).

export const METRICS = [['avg', 'Average'], ['rms', 'RMS'], ['peak', 'Peak']];
/** Below this share of the largest current of a net a value is numerical noise. */
const NOTHING = 1e-7;
export const NEAR = 0.8;
export const VERDICTS = {
  over: { text: 'Over', kind: 'error', rank: 0 }, near: { text: 'Near', kind: 'warn', rank: 1 },
  ok: { text: 'OK', kind: 'ok', rank: 2 }, none: { text: 'No limit', kind: 'neutral', rank: 3 },
};
export const verdict = (ratio) => (ratio == null || !Number.isFinite(ratio) ? 'none' : ratio > 1 ? 'over' : ratio >= NEAR ? 'near' : 'ok');

// Calm below 80 % of a limit, amber up to it, then a hard step to red: "over" must not look like "almost".
export const RATIO_STOPS = [[0, '#2f6f9f'], [0.25, '#3fa7a0'], [0.5, '#8cc26a'], [0.8, '#f2b632'], [0.985, '#f0801f'], [1, '#e0263c']];
export const NO_LIMIT = '#8d86a8';

// ---------------------------------------------------------------- numbers
export function sig(value, digits = 3) {
  if (value == null || !Number.isFinite(value)) return '—';
  if (value === 0) return '0';
  const magnitude = Math.abs(value);
  if (magnitude >= 1e5 || magnitude < 1e-3) return value.toExponential(digits - 1);
  return magnitude >= 10 ** digits ? value.toFixed(0) : value.toPrecision(digits);
}
export function ampere(value, digits = 3) {
  if (value == null || !Number.isFinite(value)) return '—';
  if (value === 0) return '0 A';
  const [scale, unit] = [[1, 'A'], [1e-3, 'mA'], [1e-6, 'µA'], [1e-9, 'nA'], [1e-12, 'pA']].find(([s]) => Math.abs(value) >= s) || [1e-12, 'pA'];
  return `${sig(value / scale, digits)} ${unit}`;
}
/** A share of a limit; from ten times the limit as a multiple, because a percentage of five digits is misread or cut off. */
export const share = (ratio) => (ratio == null || !Number.isFinite(ratio) ? 'no limit' : ratio >= 9.995 ? `${sig(ratio)}×` : `${(100 * ratio).toFixed(ratio >= 0.0995 ? 0 : 1)} %`);
/** The same for a cell of a table: { num, unit }. */
export const shareCell = (ratio) => (ratio == null || !Number.isFinite(ratio) ? null : Math.abs(ratio) >= 9.995 ? { num: sig(ratio), unit: '×' } : { num: (100 * ratio).toFixed(Math.abs(ratio) >= 0.1 ? 1 : 2), unit: '%' });
export const microns = (value) => `${value >= 100 ? value.toFixed(0) : value >= 10 ? value.toFixed(1) : value.toFixed(2)} µm`;

// ---------------------------------------------------------------- table of all nets
export const emptyModel = () => ({ key: null, rows: new Map(), done: 0, total: 0, complete: false, hotspots: [], limits: [] });

/** Merge an answer of /overview (all of it with after = 0, else what finished since). */
export function mergeOverview(model, reply) {
  const fresh = Boolean(reply.nets) || reply.key !== model.key;
  const next = fresh ? emptyModel() : model;
  if (reply.nets) for (const net of reply.nets) next.rows.set(net.unit, { ...net, state: 'pending' });
  for (const row of reply.rows) next.rows.set(row.unit, { ...next.rows.get(row.unit), ...row });
  return { ...next, key: reply.key, done: reply.done, total: reply.total, complete: reply.complete,
    recalled: reply.recalled ?? next.recalled, hotspots: reply.hotspots || next.hotspots, limits: reply.limits || next.limits };
}

/** The three numbers of the first screen (the third, coverage, comes with the load answer). */
export function headline(model) {
  const out = { over: 0, near: 0, worst: null, worstNet: null, judged: 0, done: model.done, total: model.total, complete: model.complete };
  for (const row of model.rows.values()) {
    if (row.worstRatio == null) continue;
    out.judged += 1;
    if (row.verdict === 'over') out.over += 1;
    if (row.verdict === 'near') out.near += 1;
    if (out.worst == null || row.worstRatio > out.worst) { out.worst = row.worstRatio; out.worstNet = row; }
  }
  return out;
}

const place = (item) => (!item ? '' : item.type === 'via' ? `${item.layer} · ${item.cuts} cut${item.cuts === 1 ? '' : 's'}` : `${item.layer} · ${sig(item.widthUm)} µm`);

const HOW = { name: 'by name', lvs: 'by LVS', file: 'by map file', connectivity: 'by connectivity' };
const FROM = { default: 'estimated', profile: 'from the technology', user: 'edited' };
/** What the table rests on, in one line: layer data, how devices were placed, where limits come from, the sampling, nets judged. */
export function basisText({ layers, load, limits = [], judged = 0, total = 0 }) {
  const many = (counts, words) => Object.entries(counts || {}).map(([key, n]) => `${n} ${words[key] || key}`).join(', ');
  const from = {};
  for (const row of limits) if (row.limits && Object.keys(row.limits).length) from[row.limitsSource] = (from[row.limitsSource] || 0) + 1;
  const kinds = Object.keys(from);
  const dt = load?.waveforms?.time?.dtS;
  return [layers && `Layers: ${layers.replace(' of the viewer', '')}`, load?.placedBy && (many(load.placedBy, HOW) ? `devices ${many(load.placedBy, HOW)}` : 'no device placed'),
    kinds.length && `limits ${kinds.length === 1 ? FROM[kinds[0]] || kinds[0] : many(from, FROM)}`, dt && `samples ${sig(dt * 1e12)} ps`, total && `${judged} of ${total} nets judged`].filter(Boolean).join(' · ');
}

/** Rows of the net table; `filter`: { verdict: ''|'over'|'near', layer: '' }. `near` includes the nets over a limit. */
export function netRows(model, filter = {}) {
  const out = [];
  for (const row of model.rows.values()) {
    const pending = row.state === 'pending';
    const v = pending ? 'pending' : row.state === 'error' ? 'error' : row.verdict || 'none';
    if (filter.verdict === 'over' && v !== 'over') continue;
    if (filter.verdict === 'near' && v !== 'over' && v !== 'near') continue;
    const worst = row.worstRatio == null ? null : (row.cut?.ratio || 0) >= (row.run?.ratio || 0) ? row.cut : row.run;
    if (filter.layer && row.run?.layer !== filter.layer && row.cut?.layer !== filter.layer) continue;
    out.push({
      unit: row.unit, net: row.net, block: row.block || '(top level)', aliases: (row.schematicNets || []).filter((n) => n !== row.net).join(', '),
      state: row.state, verdict: v, status: pending || v === 'error' ? null : v === 'none' && row.maxA && !(row.maxA.rms > 0) ? 'No current' : VERDICTS[v].text, error: row.error || null,
      worst: row.worstRatio ?? null, metric: row.worstMetric || null, avg: row.ratio?.avg ?? null, rms: row.ratio?.rms ?? null, peak: row.ratio?.peak ?? null,
      layer: worst?.layer || null, segment: place(row.run), cuts: place(row.cut), margin: row.margin ?? null, current: row.maxA?.rms ?? null,
      density: row.jMax?.rms ?? null, over: row.over ?? null, shapes: row.shapes, imbalance: row.imbalance ?? null, run: row.run || null, cut: row.cut || null,
    });
  }
  return out;
}

/** Layers a filter can offer: those where some net has its worst segment or cut. */
export function worstLayers(model) {
  const seen = new Set();
  for (const row of model.rows.values()) for (const item of [row.run, row.cut]) if (item?.layer) seen.add(item.layer);
  return [...seen].sort((a, b) => a.localeCompare(b, 'en', { numeric: true }));
}

/** Row of the table for a net name of the viewer or the schematic, when exactly one fits. */
export function rowNamed(model, name) {
  const want = String(name).toUpperCase();
  const rows = [...model.rows.values()];
  const same = rows.filter((r) => String(r.net).toUpperCase() === want);
  const also = same.length ? same : rows.filter((r) => (r.schematicNets || []).some((n) => String(n).toUpperCase() === want));
  return also.length === 1 ? also[0] : null;
}

/** Key of the viewer's net ({ key, name, scope }) for a name of the table: `net` of the top cell, or `A/B/net` local to a block. */
export function viewerNet(nets, name) {
  const up = (v) => String(v ?? '').toUpperCase();
  const want = up(name);
  const direct = (nets || []).filter((n) => up(n.name) === want);
  if (direct.length) return direct[0].key;
  const cut = want.lastIndexOf('/');
  if (cut < 0) return null;
  const local = (nets || []).filter((n) => up(n.name) === want.slice(cut + 1) && (up(n.scope) === want.slice(0, cut) || up(n.scope).endsWith(`/${want.slice(0, cut)}`)));
  return local.length === 1 ? local[0].key : null;
}

// ---------------------------------------------------------------- one net
/** The most loaded segment and cut array ({ kind, item }) of a result; a net without current has none. */
export function worstItems(result, metric) {
  const top = Math.max(0, ...(result?.runs || []).map((r) => r[`${metric}A`] == null ? 0 : Math.abs(r[`${metric}A`])), ...(result?.vias || []).map((v) => Math.abs(v.currentA)));
  // by share of the limit when one is known anywhere, else by density or current per cut; never a mix of both
  const best = (list, amps, ratio, plain) => {
    const value = list.some((item) => ratio(item) != null) ? ratio : plain;
    return list.reduce((found, item) => (Math.abs(amps(item)) > NOTHING * top && value(item) != null && (!found || value(item) > value(found)) ? item : found), null);
  };
  const run = best(result?.runs || [], (r) => r[`${metric}A`] || 0, (r) => r.ratio?.[metric], (r) => r.jMaPerUm2?.[metric]);
  const cut = best(result?.vias || [], (v) => v.currentA, (v) => v.ratio, (v) => v.perCutMa);
  return { run: run && { kind: 'run', item: run }, cut: cut && { kind: 'cut', item: cut } };
}

export const segmentRows = (result, metric) => (result?.runs || []).map((r) => ({
  id: `s${r.run}`, run: r.run, layer: r.layer, width: r.widthUm, length: r.lengthUm, kind: r.kind, avgA: r.avgA, rmsA: r.rmsA, peakA: r.peakA,
  density: r.jMaPerUm2?.[metric] ?? null, avg: r.ratio?.avg ?? null, rms: r.ratio?.rms ?? null, peak: r.ratio?.peak ?? null, share: r.ratio?.[metric] ?? null,
  crowding: r.crowding ?? null, status: VERDICTS[verdict(r.ratio?.[metric])].text, source: r,
}));

/** `limits[metric]` per cut is only sent for the metric of the request, so one column of shares. */
export const cutRows = (result) => (result?.vias || []).map((v) => ({
  id: `c${v.cut}`, cut: v.cut, layer: v.layer, cuts: v.cuts, avgA: Math.abs(v.avgA), rmsA: v.rmsA, peakA: v.peakA, perCut: v.perCutMa == null ? null : v.perCutMa * 1e-3,
  limit: v.limitMaPerCut == null ? null : v.limitMaPerCut * 1e-3, share: v.ratio ?? null, status: VERDICTS[verdict(v.ratio)].text, source: v,
}));

/** The segment or cut array under a point of a layer, or null. Boxes of segments overlap at corners and along
 *  slanted wires: the one whose middle line passes closest wins. */
export function itemAt(result, layer, at, shapeIndex = null) {
  if (!result || !layer || !at) return null;
  const name = String(layer).toUpperCase();
  let best = null;
  for (const v of result.vias || []) {
    if (String(v.layer).toUpperCase() !== name) continue;
    const mine = shapeIndex != null && v.shapeIndices?.includes(shapeIndex);
    const d = mine ? -1 : Math.hypot(v.at.x - at.x, v.at.y - at.y);
    if (!best || d < best.d) best = { d, kind: 'cut', item: v };
  }
  if (best) return best;
  for (const r of result.runs || []) {
    if (String(r.layer).toUpperCase() !== name) continue;
    const d = distanceToSegment(at, r.from, r.to) - 0.5 * r.widthUm;
    if (!best || d < best.d) best = { d, kind: 'run', item: r };
  }
  return best && best.d < Math.max(1, best.item.widthUm) ? best : null;
}
function distanceToSegment(p, [x0, y0], [x1, y1]) {
  const dx = x1 - x0; const dy = y1 - y0;
  const length = dx * dx + dy * dy;
  const t = length > 0 ? Math.min(1, Math.max(0, ((p.x - x0) * dx + (p.y - y0) * dy) / length)) : 0;
  return Math.hypot(p.x - x0 - t * dx, p.y - y0 - t * dy);
}

const NAMES = { avg: 'average', rms: 'rms', peak: 'peak', now: 'at this instant' };

/** A result at one instant gets the metric `now` next to avg / rms / peak: the current then, compared with the peak limit. */
export function withInstant(result) {
  if (!result?.time) return result;
  for (const r of result.runs || []) {
    r.nowA = r.currentA;
    const j = r.thicknessUm > 0 && r.widthUm > 0 ? (r.currentA * 1e3) / (r.widthUm * r.thicknessUm) : null;
    const limit = r.ratio?.peak ? r.jMaPerUm2.peak / r.ratio.peak : null;
    r.jMaPerUm2.now = j;
    r.ratio.now = j != null && limit ? j / limit : null;
  }
  return result;
}
/** Read-out of a segment or cut array: { title, rows: [[term, value]], ratio, limit }. `metric` is the one of the result. */
export function readout(kind, item, metric) {
  if (kind === 'cut') {
    return { title: `${item.layer} · ${item.cuts} cut${item.cuts === 1 ? '' : 's'}`, ratio: item.ratio ?? null,
      rows: [['Current', `${ampere(item.currentA)} ${NAMES[metric]}`], ['Per cut', ampere(item.perCutMa * 1e-3)],
        ['Limit per cut', item.limitMaPerCut == null ? 'not set' : ampere(item.limitMaPerCut * 1e-3)], ['Share of limit', share(item.ratio)]] };
  }
  const j = item.jMaPerUm2?.[metric]; const ratio = item.ratio?.[metric] ?? null;
  return { title: `${item.layer} · ${microns(item.widthUm)} wide`, ratio,
    rows: [['Current', `${ampere(metric === 'avg' ? item.avgA : item[`${metric}A`])} ${NAMES[metric]}`], ['Density', j == null ? 'thickness unknown' : `${sig(j)} mA/µm²`],
      ['Limit', ratio ? `${sig(j / ratio)} mA/µm²${metric === 'now' ? ' peak' : ''}` : 'not set'], ['Share of limit', share(ratio)],
      ['Length', microns(item.lengthUm)], ...(item.crowding > 1.3 ? [['Local crowding', `${sig(item.crowding, 2)}×`]] : [])] };
}

// ---------------------------------------------------------------- colours
/** 256 packed colours of a colormap ({ sample(t, target) }) for quick lookups. */
export function palette(map, size = 256) {
  const out = new Int32Array(size);
  for (let i = 0; i < size; i += 1) out[i] = map.sample(i / (size - 1)).getHex();
  return out;
}

/**
 * Colours of a value map. by 'limit': share of the limit, 1 and above is the last colour, no limit is `none`.
 * by 'density': logarithmic between `range[0]` and `range[1]`.
 * -> { indices, colors, unlimited, range }
 */
export function paintValues(maps, by, { colors, none, range = null }) {
  const values = by === 'limit' ? maps.limitRatio || new Array(maps.shapeIndices.length).fill(null) : maps.densityMaPerUm2;
  const last = colors.length - 1;
  const out = new Array(values.length);
  let unlimited = 0;
  if (by === 'limit') {
    for (let i = 0; i < values.length; i += 1) {
      const v = values[i];
      if (v == null) { out[i] = none; unlimited += 1; } else out[i] = v > 1 ? colors[last] : colors[Math.min(last - 1, Math.floor(v * last))];
    }
    return { indices: maps.shapeIndices, colors: out, unlimited, range: [0, 1] };
  }
  const [low, high] = range || densityRange(maps);
  const a = Math.log(low); const k = last / (Math.log(high) - a || 1);
  for (let i = 0; i < values.length; i += 1) out[i] = colors[values[i] > low ? Math.min(last, Math.round((Math.log(values[i]) - a) * k)) : 0];
  return { indices: maps.shapeIndices, colors: out, unlimited: 0, range: [low, high] };
}

/** Three decades below the highest density: what is lower carries next to nothing. */
export function densityRange(maps) {
  let top = 0;
  for (const v of maps.densityMaPerUm2 || []) if (v > top) top = v;
  return top > 0 ? [top / 1000, top] : [1e-3, 1];
}

// ---------------------------------------------------------------- time
/** Sample grid of the loaded window. */
export function timeGrid(load) {
  const time = load?.waveforms?.time;
  if (!time || !(time.count > 1)) return null;
  const f0 = load.waveforms.window?.f0Hz || null;
  return { count: time.count, t0S: time.t0S, dtS: time.dtS, f0Hz: f0, perPeriod: f0 ? Math.max(1, Math.round(1 / f0 / time.dtS)) : null };
}
export const timeOf = (grid, index) => grid.t0S + index * grid.dtS;
export const clampIndex = (grid, index) => Math.min(grid.count - 1, Math.max(0, Math.round(index)));
export function timeText(grid, index) {
  const ns = timeOf(grid, index) * 1e9;
  const period = grid.perPeriod ? ` · ${((index % grid.perPeriod) / grid.perPeriod * 360).toFixed(0)}° of period ${Math.floor(index / grid.perPeriod) + 1}` : '';
  return `${ns.toFixed(4)} ns${period}`;
}

/** SVG path of a waveform in a `width` x `height` box, zero line included. */
export function sparkline(values, width, height, pad = 2) {
  let low = 0; let high = 0;
  let least = Infinity; let most = -Infinity;
  for (const v of values) { if (v < least) least = v; if (v > most) most = v; }
  const flat = values.length > 0 && most - least <= 0.01 * Math.max(Math.abs(most), Math.abs(least));
  // a current that does not change is drawn between the axis and the edge, not on the edge
  low = Math.min(0, flat ? 2 * least : least); high = Math.max(0, flat ? 2 * most : most);
  const span = high - low || 1;
  const y = (v) => pad + (height - 2 * pad) * (1 - (v - low) / span);
  const d = values.map((v, i) => `${i ? 'L' : 'M'}${((i / Math.max(1, values.length - 1)) * width).toFixed(1)} ${y(v).toFixed(1)}`).join('');
  return { path: d, zero: y(0), low: Math.min(0, least), high: Math.max(0, most), flat };
}

/**
 * The same place in a new result (another metric or instant): { kind, item } or null. By position, because the segment
 * listed for a wide plate is the denser of its two directions, which can differ between metrics.
 */
export function refind(result, hit) {
  const { kind, item } = hit;
  const list = (kind === 'cut' ? result.vias : result.runs) || [];
  const same = list.find((x) => x[kind] === item[kind]);
  if (same || kind === 'cut') return same ? { kind, item: same } : null;
  const middle = (r) => [(r.from[0] + r.to[0]) / 2, (r.from[1] + r.to[1]) / 2];
  const [x, y] = middle(item);
  let best = null;
  for (const r of list) {
    if (r.layer !== item.layer || r.kind !== item.kind) continue;
    const [u, v] = middle(r);
    const d = Math.hypot(u - x, v - y);
    if (d <= Math.max(item.widthUm, item.lengthUm) / 2 && (!best || d < best.d)) best = { d, item: r };
  }
  return best && { kind, item: best.item };
}

/** The table of all nets after the layout was edited: the rows stay readable, but they are of the former layout. */
export const outdate = (model) => ({ ...model, outdated: true });

/** One net solved again puts its present row into an outdated table; the rest stays as it was. */
export function patchRow(model, name, row) {
  const old = [...model.rows.values()].find((r) => r.net === name);
  if (!old || !row) return model;
  const rows = new Map(model.rows);
  rows.set(old.unit, { ...old, ...row, unit: old.unit, renewed: true });
  return { ...model, rows };
}
