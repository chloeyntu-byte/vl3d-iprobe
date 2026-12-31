// What happened to the layout file while the page is open, and what of a finished analysis still holds (pure; tested).
//
// The viewer says with every `layout:loaded` what the edit changed. That is written down here and looked at only when the
// mode needs it: a reload while the mode is off costs nothing, and a net the edit does not touch keeps its result.

const KEEP = 16;                      // edits remembered; before that everything counts as new

export class History {
  constructor() { this.version = 0; this.steps = []; }
  /**
   * `changed`: what the event says, null when the viewer does not know (another layout, a file read anew). `redrawn`: it is the very
   * document that was on screen, drawn again because its layers were described otherwise (Technology window): no shape is another one.
   */
  note(changed, redrawn = false) {
    if (changed && (unchanged(changed) || (redrawn && !changed.shapes))) return;           // the same content
    this.version += 1;
    this.steps.push({ version: this.version, changed: changed?.idMap && changed.shapes ? changed : null });
    while (this.steps.length > KEEP) this.steps.shift();
  }
  /**
   * From a version to now: { same: true }, or { same: false, idMap, added, parts }, or null when it is not known.
   * `idMap`: shape index then -> index now, -1 = gone. `added`: indices of the shapes that were not there.
   */
  since(version) {
    if (version === this.version) return { same: true };
    const steps = this.steps.filter((s) => s.version > version);
    if (version == null || steps.length !== this.version - version || steps.some((s) => !s.changed)) return null;
    let idMap = steps[0].changed.idMap;
    let added = Array.from(steps[0].changed.shapes.added);
    const parts = { ...steps[0].changed.parts };
    for (const { changed } of steps.slice(1)) {
      const next = changed.idMap;
      idMap = idMap.map((i) => (i < 0 ? -1 : next[i]));
      added = [...added.map((i) => next[i]).filter((i) => i >= 0), ...changed.shapes.added];
      for (const [key, value] of Object.entries(changed.parts || {})) parts[key] = parts[key] || value;
    }
    return { same: false, idMap, added, parts };
  }
}
const unchanged = (c) => Boolean(c.shapes && c.parts && !c.shapes.added.length && !c.shapes.removed.length && !Object.values(c.parts).some(Boolean));

/** Whether metal of two layers can touch, from the viewer's stack: the same layer, or a cut and a layer it connects. */
export function touching(layers) {
  const up = (v) => String(v || '').toUpperCase();
  const known = new Map((layers || []).map((l) => [up(l.name), l]));
  const joins = (cut, name) => [cut.lowerLayer, cut.upperLayer].some((n) => up(n) === name);
  return (a, b) => {
    const [p, q] = [up(a), up(b)];
    if (p === q) return true;
    const [one, two] = [known.get(p), known.get(q)];
    const isCut = (l) => Boolean(l && (l.lowerLayer || l.upperLayer));
    if (isCut(one) || isCut(two)) return (isCut(one) && joins(one, q)) || (isCut(two) && joins(two, p));
    const metal = (l) => /^metal/i.test(l?.semantic || '');
    return !(metal(one) && metal(two));                  // two metals never touch directly; for anything else: maybe
  };
}

/**
 * Does an edit reach a net? `net`: shape indices of the net before the edit. True when it lost a shape, when a new shape
 * lies on it, or when devices, pins or connections were edited, too. `shapes`: those of the layout now.
 */
export function reaches(edit, net, shapes, touch = () => true, tol = 0.01) {
  if (!edit) return true;
  if (edit.same) return false;
  if (Object.values(edit.parts || {}).some(Boolean)) return true;
  const mine = [];
  for (const i of net) { const now = edit.idMap[i]; if (now == null || now < 0) return true; mine.push(now); }
  const added = edit.added.map((i) => shapes[i]).filter((s) => s?.bbox);
  if (!added.length) return edit.added.length > 0;
  if (added.length * mine.length > 2e7) return true;    // as much work as asking the backend
  for (const i of mine) {
    const s = shapes[i]; const b = s?.bbox;
    if (!b) return true;
    for (const a of added) {
      if (a.bbox.min[0] <= b.max[0] + tol && a.bbox.max[0] >= b.min[0] - tol && a.bbox.min[1] <= b.max[1] + tol && a.bbox.max[1] >= b.min[1] - tol && touch(a.layer, s.layer)) return true;
    }
  }
  return false;
}

/** `maps` of a result (parallel arrays over `shapeIndices`) in the numbers of now; shapes that are gone are left out. */
export function renumber(maps, idMap) {
  if (!idMap) return maps;
  const now = maps.shapeIndices.map((i) => idMap[i] ?? -1);
  const keep = now.map((i, k) => (i >= 0 ? k : -1)).filter((k) => k >= 0);
  const out = {};
  for (const [key, list] of Object.entries(maps)) out[key] = key === 'shapeIndices' ? keep.map((k) => now[k]) : Array.isArray(list) ? keep.map((k) => list[k]) : list;
  return out;
}
/** A whole net result in the numbers of now. */
export function renumberResult(result, idMap) {
  if (!idMap) return result;
  return { ...result, maps: renumber(result.maps, idMap),
    vias: (result.vias || []).map((v) => (v.shapeIndices ? { ...v, shapeIndices: v.shapeIndices.map((i) => idMap[i] ?? -1).filter((i) => i >= 0) } : v)) };
}
