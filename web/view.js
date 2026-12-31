// The 3D side: shape colours, arrows, labels, hover. Static objects only; a time step or a metric change touches the
// colours of the declared shapes, so the viewer redraws the overlay and not the layout.
import { METRICS, NO_LIMIT, RATIO_STOPS, ampere, densityRange, itemAt, microns, paintValues, palette, readout, share, sig, verdict } from './core/results.js';

const SHAPES = 'iprobe';
const MAX_LABELS = 4;
// Neutral grey for the rest while one net is on show: thick metal is drawn in the orange of "close to the limit".
const DIM_OTHERS = { color: 0x808080, strength: 0.85 };

export class View {
  constructor(session) {
    this.s = session;
    this.api = session.api;
    this.none = parseInt(NO_LIMIT.slice(1), 16);
    this.limitColors = palette(this.api.overlay.colormap(RATIO_STOPS));
    this.densityColors = palette(this.api.overlay.colormap('viridis'));
    this.net = null;                                      // { result, maps, range }
    this.all = null;
    this.labelNames = new Set();
  }

  // ---- colours ---------------------------------------------------------------------------------------------
  colour(maps, by, range, dimOthers = DIM_OTHERS) {
    const painted = paintValues(maps, by, { colors: by === 'limit' ? this.limitColors : this.densityColors, none: this.none, range });
    // The rest is dimmed, not coloured: as part of the analysed set it could not stay a finished picture while values change.
    this.api.overlay.shapeColors(SHAPES, { indices: painted.indices, colors: painted.colors }, { dimOthers });
    return painted;
  }
  legend(by, painted) {
    const { s } = this;
    const metric = s.timeIndex != null && this.net ? 'instant' : METRICS.find(([id]) => id === s.metric)[1].toLowerCase();
    if (by === 'limit') this.api.overlay.legend(SHAPES, { title: `% of the ${metric === 'instant' ? 'peak' : metric} limit`, unit: '', min: 0, max: 100, colormap: RATIO_STOPS });
    else this.api.overlay.legend(SHAPES, { title: `Density, ${metric}`, unit: 'mA/µm²', min: painted.range[0], max: painted.range[1], colormap: 'viridis', log: true });
    s.unlimited = painted.unlimited;
  }

  paintNet(result) {
    this.all = null;
    const limited = Array.isArray(result.maps.limitRatio);
    this.by = this.s.colourBy === 'limit' && limited ? 'limit' : 'density';
    // one density scale for a net whatever the instant, else a time scrub would only rescale the colours
    let range = densityRange(result.maps);
    if (this.s.timeIndex != null) { let top = 0; for (const r of result.runs) top = Math.max(top, r.jMaPerUm2.peak || 0); if (top > 0) range = [top / 1000, Math.max(top, range[1])]; }
    this.net = { result, maps: result.maps, range };
    this.api.overlay.focus(SHAPES, { indices: result.maps.shapeIndices, xray: this.s.seeThrough });
    this.legend(this.by, this.colour(result.maps, this.by, range));
    this.drawArrows();
    this.drawLabels();
    this.markItem();
    this.api.requestRender();
  }
  /** New values for the shapes of the net on show (a step in time). */
  paintValues(maps) {
    if (!this.net) return;
    this.net.maps = maps;
    this.colour(maps, this.by, this.net.range);
    if (this.arrows) { this.arrows.remove(); this.arrows = null; }       // directions of another instant would mislead
    this.dropLabels('worst');
  }
  paintAll(heat) {
    this.net = null; this.all = heat; this.by = 'limit';
    this.api.overlay.focus(SHAPES, null);
    const painted = this.colour(heat.maps, 'limit', null, true);
    this.legend('limit', painted);
    this.clearArrows();
    this.drawLabels();
    this.api.requestRender();
  }
  redraw(all = false) {
    if (this.net && all) this.paintNet(this.net.result);
    else if (this.net) this.drawArrows();
    else if (this.all && all) this.paintAll(this.all);
  }
  clear() {
    this.net = null; this.all = null;
    const { overlay } = this.api;
    overlay.clearShapes(SHAPES); overlay.focus(SHAPES, null); overlay.legend(SHAPES, null);
    this.clearArrows(); this.dropLabels();
    overlay.remove('iprobe-item'); overlay.remove('iprobe-hover');
    this.api.requestRender();
  }
  dispose() { clearTimeout(this.cameraTimer); }

  // ---- arrows ------------------------------------------------------------------------------------------------
  clearArrows() { this.arrows?.remove(); this.arrows = null; }
  /** About the same size on screen at every zoom. */
  arrowLength() {
    const { position, target } = this.api.camera.get();
    const distance = Math.hypot(position[0] - target[0], position[1] - target[1], position[2] - target[2]);
    const fov = ((this.api.camera.object()?.fov || 45) * Math.PI) / 180;
    return Math.max(0.03, 0.075 * distance * Math.tan(fov / 2));
  }
  drawArrows() {
    this.clearArrows();
    this.arrowUm = this.arrowLength();
    const list = this.s.arrows ? this.thin(this.net?.result.arrows || [], 1.7 * this.arrowUm) : [];
    if (!list.length) return;
    const at = new Float32Array(3 * list.length); const dir = new Float32Array(3 * list.length);
    list.forEach((a, k) => { at.set([a.at.x, a.at.y, this.s.drawn(a.at, a.layer).zUm + (a.dir[2] ? 0 : 0.05)], 3 * k); dir.set(a.dir, 3 * k); });
    const light = this.api.ui.theme().name === 'light';
    this.arrows = this.api.overlay.arrows('iprobe-arrows', { at, dir }, { lengthUm: this.arrowUm, widthUm: 0.3 * this.arrowUm, color: light ? '#14202a' : '#ffffff', opacity: 0.92, hideWhileMoving: true });
  }
  /** Arrows of a stack of vias or of parallel fingers would cover each other: one per place, along the wires first. */
  thin(list, distance) {
    const taken = new Set();
    const cell = (a, dx, dy, dz) => `${Math.floor(a.x / distance) + dx},${Math.floor(a.y / distance) + dy},${Math.floor(a.zUm / distance) + dz}`;
    const kept = [];
    for (const vertical of [false, true]) {
      for (const arrow of list) {
        if (Boolean(arrow.dir[2]) !== vertical) continue;
        const at = this.s.drawn(arrow.at, arrow.layer);
        const world = this.api.stack.toWorld(at.x, at.y, at.zUm);
        const place = { x: world.x, y: world.z, zUm: world.y };
        const here = cell(place, 0, 0, 0);
        if (taken.has(here)) continue;
        taken.add(here);
        if (vertical) for (const dz of [-1, 1]) taken.add(cell(place, 0, 0, dz));
        kept.push(arrow);
      }
    }
    return kept;
  }
  /** The view came to rest: labels that now have room, arrows of the right size. */
  onCamera() {
    if (!this.net && !this.all) return;
    clearTimeout(this.cameraTimer);
    this.cameraTimer = setTimeout(() => {
      if (this.s.signal.aborted) return;
      if (!this.s.item) this.drawLabels();
      if (!this.arrows) return;
      const next = this.arrowLength();
      if (next / this.arrowUm > 0.7 && next / this.arrowUm < 1.45) return;
      this.arrowUm = next;
      this.drawArrows();
    }, 350);
  }

  // ---- labels -------------------------------------------------------------------------------------------------
  label(name, spec) { this.labelNames.add(name); this.api.overlay.label(name, spec); }
  dropLabels(prefix = '') { for (const name of [...this.labelNames]) if (name.startsWith(`iprobe-${prefix}`)) { this.api.overlay.remove(name); this.labelNames.delete(name); } }
  drawLabels() {
    this.dropLabels();
    if (!this.s.labels) return;
    if (this.net) {
      const { result } = this.net;
      // long lines consist of many equal segments: one label says it
      const said = new Set();
      const places = (result.worst || []).filter((w) => { const key = `${w.type}|${w.layer}|${w.widthUm ?? w.cuts}|${sig(w.ratio ?? w.jMaPerUm2 ?? w.perCutMa, 2)}`; return said.has(key) ? false : said.add(key); });
      const top = places[0]?.ratio;
      this.apart(top > 0 ? places.filter((w) => w.ratio > 0.2 * top) : places).forEach((w, k) => {
        const value = w.ratio != null ? share(w.ratio) : w.type === 'via' ? `${ampere(w.perCutMa * 1e-3)} per cut` : `${sig(w.jMaPerUm2)} mA/µm²`;
        const what = w.type === 'via' ? `${w.layer} · ${w.cuts} cut${w.cuts === 1 ? '' : 's'}${w.ratio != null ? ` · ${ampere(w.perCutMa * 1e-3)} per cut` : ''}` : `${w.layer} · ${microns(w.widthUm)}`;
        this.label(`iprobe-worst${k}`, { at: this.s.drawn(w.at, w.layer), text: `${what}\n${value}${w.ratio != null ? ' of limit' : ''}`, kind: verdict(w.ratio) === 'over' || verdict(w.ratio) === 'near' ? 'warn' : 'value', anchor: 'top' });
      });
    } else if (this.all) {
      const seen = new Set();
      // the places of the metric that is coloured; a former result without them has those of any limit, and says which
      const own = this.all.hotspots;
      const spots = (own || this.s.model.hotspots).filter((h) => (seen.has(h.net) ? false : seen.add(h.net)));
      this.apart(spots).forEach((h, k) => {
        this.label(`iprobe-spot${k}`, { at: this.s.drawn(h.at, h.layer), text: `${h.net}\n${h.layer} · ${share(h.ratio)} of ${own ? '' : `${h.metric} `}limit`, kind: h.verdict === 'ok' ? 'value' : 'warn', anchor: 'top' });
      });
    }
  }
  /** The first places whose labels do not cover each other from the present point of view. */
  apart(list) {
    const camera = this.api.camera.object();
    const box = document.getElementById('scene')?.getBoundingClientRect();
    const kept = [];
    for (const item of list) {
      if (!item.at || kept.length >= MAX_LABELS) continue;
      const at = this.s.drawn(item.at, item.layer);
      const p = this.api.stack.toWorld(at.x, at.y, at.zUm ?? 0).clone().project(camera);
      const x = (p.x * (box?.width || 1000)) / 2; const y = (p.y * (box?.height || 700)) / 2;
      if (Math.abs(p.z) <= 1 && !kept.some((k) => Math.abs(k.x - x) < 165 && Math.abs(k.y - y) < 52)) kept.push({ x, y, item });
    }
    return kept.map((k) => k.item);
  }
  markItem() {
    const { item } = this.s;
    if (!item) { this.api.overlay.remove('iprobe-item'); return; }
    const text = readout(item.kind, item.item, this.s.shown);
    this.dropLabels('worst');
    this.api.overlay.label('iprobe-item', { at: this.s.drawn(item.item.at, item.item.layer), text: `${text.title}\n${text.rows[0][1]} · ${text.ratio == null ? text.rows[1][1] : share(text.ratio)}`, kind: ['over', 'near'].includes(verdict(text.ratio)) ? 'warn' : 'value', anchor: 'top' });
  }
  hover(hit) {
    const maps = this.net?.maps || this.all?.maps;
    if (!maps || !hit || hit.shapeIndex == null) { if (this.hovering) { this.api.overlay.remove('iprobe-hover'); this.hovering = false; } return; }
    if (this.lookupOf !== maps) { this.lookupOf = maps; this.lookup = new Map(maps.shapeIndices.map((i, k) => [i, k])); }
    const k = this.lookup.get(hit.shapeIndex);
    if (k === undefined) { if (this.hovering) { this.api.overlay.remove('iprobe-hover'); this.hovering = false; } return; }
    let text;
    const found = this.net && this.s.timeIndex == null ? itemAt(this.net.result, this.s.calculated(hit.layer), hit.point, hit.shapeIndex) : null;
    if (found) {
      const r = readout(found.kind, found.item, this.s.metric);
      text = `${r.title}\n${r.rows[0][1]} · ${r.rows[1][1]}${found.kind === 'cut' ? ' per cut' : ''}\n${r.ratio == null ? 'no limit set' : `${share(r.ratio)} of limit`}`;
    } else {
      const ratio = maps.limitRatio?.[k]; const density = maps.densityMaPerUm2?.[k];
      text = [hit.layer, density == null ? null : `${sig(density)} mA/µm²`, ratio == null ? 'no limit set' : `${share(ratio)} of limit`].filter(Boolean).join('\n');
    }
    this.hovering = true;
    this.api.overlay.label('iprobe-hover', { at: hit.point, text, kind: 'info', anchor: 'top' });
  }
}
