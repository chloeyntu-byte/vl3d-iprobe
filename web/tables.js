// The dock: every net ranked by its share of the limits, and all segments and cut arrays of the net on show.
import { VERDICTS, basisText, cutRows, headline, netRows, segmentRows, shareCell, worstLayers } from './core/results.js';
import { busy, describeLayerData } from './core/source.js';
import { LABELS } from './core/stages.js';

const el = (tag, className = '', text = null) => { const node = document.createElement(tag); if (className) node.className = className; if (text != null) node.textContent = text; return node; };
/** A hierarchical name keeps its last part when there is no room: that is where names differ. */
function netName(row) {
  const cut = row.net.lastIndexOf('/', row.net.lastIndexOf('/') - 1);
  const box = el('span', 'ipr-name');
  if (cut > 0) box.append(el('span', 'ipr-name-head', row.net.slice(0, cut)), el('span', 'ipr-name-tail', row.net.slice(cut))); else box.append(el('span', 'ipr-name-tail', row.net));
  return box;
}
const badge = (row) => (row.status ? { text: row.status, kind: Object.values(VERDICTS).find((v) => v.text === row.status)?.kind } : null);
// `priority`: what gives way first in a narrow dock (the highest number), so that no table scrolls sideways
const SHARES = ['avg', 'rms', 'peak'].map((key) => ({ key, title: `${key} / limit`, kind: 'percent', format: shareCell, width: 98, help: `${key} value as a share of its limit` }));

const NET_COLUMNS = [
  { key: 'status', title: 'Status', kind: 'badge', width: 70, value: badge, pending: (row) => row.state === 'pending', help: 'over: above a limit; near: from 80 % of it' },
  { key: 'net', title: 'Net', fixed: true, width: 168, grow: true, render: netName, note: (row) => [row.net, row.aliases && `Also: ${row.aliases}`, row.error].filter(Boolean).join('\n') },
  { key: 'worst', title: 'Worst', kind: 'percent', format: shareCell, width: 86, help: 'highest share of any limit', pending: (row) => row.state === 'pending' },
  ...SHARES,
  { key: 'segment', priority: 3, title: 'Worst segment', width: 112, help: 'layer and drawn width of the most loaded routed segment' },
  { key: 'cuts', priority: 2, title: 'Worst cuts', width: 104, help: 'layer and size of the most loaded cut array' },
  { key: 'margin', title: 'Margin', kind: 'percent', format: shareCell, width: 76, hidden: true, help: 'what is left to the nearest limit' },
  { key: 'current', priority: 1, title: 'I rms, max', kind: 'amp', digits: 3, width: 92, help: 'highest rms current of any one segment; a current that several segments share shows as the largest part' },
  { key: 'density', title: 'J rms, max (mA/µm²)', kind: 'number', digits: 3, width: 150, hidden: true },
  { key: 'over', title: 'Places over', kind: 'count', width: 88, hidden: true, help: 'segments and cut arrays above a limit' },
  { key: 'layer', title: 'Worst layer', width: 90, hidden: true },
  { key: 'block', title: 'Block', width: 150, hidden: true },
  { key: 'aliases', title: 'Schematic nets', width: 160, hidden: true },
  { key: 'shapes', title: 'Shapes', kind: 'count', width: 80, hidden: true },
  { key: 'imbalance', title: 'Unbalanced', kind: 'percent', format: shareCell, width: 92, hidden: true, help: 'current on the net that has no place; above 5 % the row is indicative only' },
];
const segmentColumns = (metric, limited) => [
  ...(limited ? [{ key: 'status', title: 'Status', kind: 'badge', width: 76, value: badge }] : []),
  { key: 'layer', title: 'Layer', width: 74, fixed: true },
  { key: 'width', title: 'Width (µm)', kind: 'number', digits: 3, width: 86 },
  { key: 'density', title: `J ${metric} (mA/µm²)`, kind: 'number', digits: 3, width: 142, help: 'current of the segment / (its own width × thickness)' },
  ...(limited ? SHARES : []),
  { key: 'avgA', priority: 2, title: 'I avg', kind: 'amp', digits: 3, width: 84 }, { key: 'rmsA', title: 'I rms', kind: 'amp', digits: 3, width: 84 }, { key: 'peakA', priority: 1, title: 'I peak', kind: 'amp', digits: 3, width: 84 },
  { key: 'length', priority: 3, title: 'Length (µm)', kind: 'number', digits: 3, width: 96 },
  { key: 'crowding', title: 'Crowding', kind: 'number', digits: 2, width: 84, hidden: true, help: 'local peak / mean density across the segment; information only' },
  { key: 'kind', title: 'Shape', width: 80, hidden: true },
];
const cutColumns = (metric, limited) => [
  ...(limited ? [{ key: 'status', title: 'Status', kind: 'badge', width: 76, value: badge }] : []),
  { key: 'layer', title: 'Layer', width: 74, fixed: true }, { key: 'cuts', title: 'Cuts', kind: 'count', width: 64 },
  { key: 'perCut', title: metric === 'now' ? 'Per cut, now' : `Per cut, ${metric}`, kind: 'amp', digits: 3, width: 112 },
  ...(limited ? [{ key: 'share', title: metric === 'now' ? 'now / peak limit' : `${metric} / limit`, kind: 'percent', format: shareCell, width: metric === 'now' ? 120 : 92 }, { key: 'limit', title: 'Limit per cut', kind: 'amp', digits: 3, width: 108 }] : []),
  { key: 'avgA', priority: 2, title: 'Array avg', kind: 'amp', digits: 3, width: 96 }, { key: 'rmsA', priority: 1, title: 'Array rms', kind: 'amp', digits: 3, width: 96 }, { key: 'peakA', priority: 3, title: 'Array peak', kind: 'amp', digits: 3, width: 96 },
];

/**
 * The table draws its rows anew whenever values arrive or it scrolls. A press whose row is replaced before the release gives
 * no click; the row is then chosen here.
 */
function keepPress(holder, table, keyOf) {
  let down = null;
  holder.addEventListener('pointerdown', (event) => {
    const line = event.button === 0 && !event.target.closest('button, a, input') ? event.target.closest('.vl3d-kit-tr[data-key]') : null;
    down = line && { line, key: line.dataset.key, x: event.clientX, y: event.clientY };
  }, true);
  holder.addEventListener('pointerup', (event) => {
    const was = down;
    down = null;
    if (!was || was.line.isConnected || Math.hypot(event.clientX - was.x, event.clientY - was.y) > 5) return;
    table()?.locate((row) => String(keyOf(row)) === was.key, { notify: true });
  }, true);
}

export class Tables {
  constructor(session, ctx, kept = null) {
    this.s = session; this.ctx = ctx; this.kit = session.api.ui.kit;
    this.kept = kept;                                     // search, sort and filter from before a reload
    this.filter = { verdict: '', layer: '', ...(kept?.filter || {}) };
    session.tableState = () => this.state();
    this.off = session.listen((part) => this.update(part));
  }
  destroy() { this.off(); for (const t of Object.values(this.table || {})) t.destroy(); this.table = null; this.bar?.remove(); this.toggle?.remove(); }   // the viewer may keep the dock for what follows

  /** What the user set in the tables, for after a reload. */
  state() {
    const of = (table) => {
      const head = table.element.querySelector('[aria-sort="ascending"], [aria-sort="descending"]');
      return { search: table.element.querySelector('input[type="search"]')?.value || '', sort: head ? { key: head.querySelector('[data-key]')?.dataset.key, desc: head.getAttribute('aria-sort') === 'descending' } : null };
    };
    return { filter: { ...this.filter }, ...(this.kept || {}), ...Object.fromEntries(Object.entries(this.table || {}).map(([id, table]) => [id, of(table)])), filter: { ...this.filter } };
  }
  /** Options of a table that bring its search and order back. */
  again(id, sort) {
    const was = this.kept?.[id];
    return { sort: was?.sort?.key ? was.sort : sort, search: { value: was?.search || '' } };
  }
  get open() { return Boolean(this.body?.isConnected); }
  show() { this.s.dockOpen = true; this.build(); this.s.notify('dock'); }
  build() {
    if (this.open) return;
    const { s, kit } = this;
    this.bar?.remove(); this.toggle?.remove(); this.basis?.remove();
    this.body = this.ctx.dock({ title: 'Iprobe', position: 'bottom', size: 330 });
    if (!this.body) return;
    this.body.classList.add('ipr-dock');
    this.body.parentElement.querySelector('.vl3d-dock-close')?.addEventListener('click', () => { s.dockOpen = false; this.table = null; s.notify('dock'); });
    this.table = {}; this.shown = {}; this.make = {};
    this.tabs = kit.tabs(this.body, { label: 'Iprobe tables', active: s.origin.status === 'ready' || s.model.rows.size ? s.tab : s.tab === 'nets' ? 'segments' : s.tab,
      tabs: [{ id: 'nets', title: 'Nets', render: (panel) => this.nets(panel) }, { id: 'segments', title: 'Segments', render: (panel) => this.items(panel, 'segments') },
        { id: 'cuts', title: 'Via cuts', render: (panel) => this.items(panel, 'cuts') }],
      onChange: (id) => { s.tab = id; this.showBar(id); this.fill(id); } });
    this.showBar(this.tabs.active);
    this.addHeightSwitch();
    this.fill(this.tabs.active);
  }
  /** One click for eight rows more, and back. The viewer owns the height (and remembers it); its handle takes arrow keys. */
  addHeightSwitch() {
    const dock = this.body.parentElement;
    const handle = dock.querySelector('.vl3d-dock-handle'); const close = dock.querySelector('.vl3d-dock-close');
    if (!handle || !close) return;
    let tall = dock.clientHeight > 380;
    const step = (key) => { for (let k = 0; k < 8; k += 1) handle.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })); };
    const label = () => { toggle.querySelector('span:last-child').textContent = tall ? 'Less' : 'More rows'; toggle.title = tall ? 'Give the height back to the picture' : 'Make the tables taller'; };
    const toggle = this.kit.button('More rows', { quiet: true, onClick: () => { step(tall ? 'ArrowDown' : 'ArrowUp'); tall = !tall; label(); } });
    toggle.classList.add('ipr-taller');
    label();
    this.toggle = toggle;
    close.before(toggle);
  }
  showBar(id) { if (this.bar) this.bar.hidden = this.basis.hidden = id !== 'nets'; }
  store(name) { const { api } = this.s; return { get: (key, fallback) => api.storage.get(`table.${name}.${key}`, fallback), set: (key, value) => api.storage.set(`table.${name}.${key}`, value) }; }

  nets(panel) {
    const { s, kit } = this;
    panel.classList.add('ipr-tab');
    const bar = el('div', 'ipr-tabbar');
    const choice = kit.form(bar, { fields: [{ id: 'verdict', type: 'segmented', label: 'Show', value: this.filter.verdict,
      options: [['', 'All'], ['near', 'Near or over', 'from 80 % of a limit'], ['over', 'Over']] }],
    onChange: (values) => { this.filter.verdict = values.verdict; this.fill('nets'); } });
    choice.element.classList.add('ipr-inline');
    this.layerSelect = el('select');
    this.layerSelect.setAttribute('aria-label', 'Worst place on layer');
    this.layerSelect.addEventListener('change', () => { this.filter.layer = this.layerSelect.value; this.fill('nets'); });
    bar.append(this.layerSelect);
    this.progressBox = el('div', 'ipr-tabprogress');
    bar.append(this.progressBox);
    const holder = el('div', 'ipr-tablebox');
    this.netHolder = holder;
    panel.append(holder);
    const header = this.body.parentElement.querySelector('.vl3d-dock-header');    // free space there: more rows below
    header?.insertBefore(bar, header.querySelector('.vl3d-dock-close'));
    this.basis = el('span', 'ipr-basis');
    header?.querySelector('.vl3d-dock-title')?.after(this.basis);
    this.bar = bar;
    const report = (format) => async () => {
      try { await s.exportReport(format); } catch (error) { s.api.ui.toast(`Export failed: ${error.message}`, { kind: 'error' }); }
    };
    this.table.nets = kit.table(holder, { id: 'nets', noun: 'net', rowKey: 'unit', columns: NET_COLUMNS, rows: [], storage: this.store('nets'),
      ...this.again('nets', { key: 'worst', desc: true }), groupings: [['block', 'Block'], ['layer', 'Worst layer'], ['status', 'Status']],
      emptyText: 'No net to show. The nets are ranked when a simulation is loaded; a filter may also hide them.', label: 'Nets by share of the limits',
      exports: [{ label: 'CSV (all nets)', run: report('csv') }, { label: 'JSON (all results)', run: report('json') }, { label: 'HTML report', run: report('html') }],
      rowActions: [{ title: 'Go to the worst place', icon: 'target', run: (row) => s.goTo(row.net, (row.cut?.ratio || 0) >= (row.run?.ratio || 0) ? row.cut : row.run), disabled: (row) => (row.run || row.cut ? false : 'no result yet') }],
      onSelect: (row) => s.select({ net: row.net }, { fly: true, mark: true }),
      onActivate: (row) => s.goTo(row.net, (row.cut?.ratio || 0) >= (row.run?.ratio || 0) ? row.cut : row.run) });
    keepPress(holder, () => this.table?.nets, (row) => row.unit);
  }
  items(panel, id) {
    const { s, kit } = this;
    panel.classList.add('ipr-tab');
    const holder = el('div', 'ipr-tablebox');
    const none = el('div', 'ipr-tablebox');
    panel.append(holder, none);
    const pick = (row, fly) => s.point({ kind: id === 'cuts' ? 'cut' : 'run', item: row.source }, { fly });
    this.make[id] = () => {
      const now = this.table[id];
      const kept = now ? this.state()[id] : this.kept?.[id];
      now?.destroy();
      const best = !this.limited() ? { segments: 'density', cuts: 'perCut' }[id] : { segments: s.metric, cuts: 'share' }[id];
      this.table[id] = kit.table(holder, { id, noun: id === 'cuts' ? 'cut array' : 'segment', rowKey: 'id', rows: [], storage: this.store(id), columns: this.columns(id),
        sort: kept?.sort?.key && !now ? kept.sort : { key: best, desc: true }, search: { value: kept?.search || '' }, groupings: [['layer', 'Layer'], ['status', 'Status']], exportName: `iprobe-${id}`,
        onSelect: (row) => pick(row, true), onActivate: (row) => pick(row, true) });
      this.shown[id] = `${s.metric}|${s.shown}|${this.limited()}`; this.shown[`${id}.limited`] = this.limited();
    };
    this.make[id]();
    keepPress(holder, () => this.table?.[id], (row) => row.id);
    this.none = { ...this.none, [id]: none };
    this.holder = { ...this.holder, [id]: holder };
  }
  limited() { return Array.isArray(this.s.selected?.result?.maps.limitRatio); }
  columns(id) { return id === 'cuts' ? cutColumns(this.s.shown, this.limited()) : segmentColumns(this.s.metric, this.limited()); }

  // ---- contents -----------------------------------------------------------------------------------------------
  update(part) {
    const { s } = this;
    const useful = s.origin.status === 'ready' || s.selected?.result || (busy(s.origin) && s.model.rows.size);
    if (!useful) return;
    if (!this.open) { if (s.dockOpen && part !== 'dock') this.build(); return; }
    if (part === 'ranked') this.tabs.select(s.tab);
    if (part === 'table' || part === 'origin') this.fill('nets');
    if (part === 'net' || part === 'tech') { this.fill('segments'); this.fill('cuts'); if (s.selected) this.followNet(); else this.table.nets?.clearSelection(); }
    if (part === 'locate') this.locateItem();
  }
  fill(id) {
    if (!this.table) return;
    const { s } = this;
    const { result } = s.selected || {};
    this.tabs.setNote('segments', result ? result.runCount.toLocaleString('en-US') : '');
    this.tabs.setNote('cuts', result ? result.vias.length.toLocaleString('en-US') : '');
    if (id === 'nets') {
      const over = [...s.model.rows.values()].filter((r) => r.verdict === 'over').length;
      this.tabs.setNote('nets', over ? `${over} over` : '', 'error');
      if (!this.table.nets) return;
      const layers = worstLayers(s.model).join();
      if (this.shown.layers !== layers) {
        this.shown.layers = layers;
        this.layerSelect.replaceChildren(...[['', 'Any layer'], ...layers.split(',').filter(Boolean).map((l) => [l, l])].map(([value, title]) => Object.assign(el('option', null, title), { value })));
        this.layerSelect.value = this.filter.layer;
      }
      this.table.nets.setRows(netRows(s.model, this.filter));
      const h = headline(s.model);
      this.basis.textContent = s.origin.status === 'ready' ? basisText({ layers: describeLayerData(s.layers, s.layerFacts()).name, load: s.origin.load, limits: s.model.limits, judged: h.judged, total: h.total }) : '';
      this.basis.title = this.basis.textContent;
      this.showProgress();
      return;
    }
    if (!this.table[id]) return;
    const empty = this.none[id];
    this.holder[id].hidden = !result; empty.hidden = Boolean(result);
    if (!result) {
      if (!empty.childNodes.length) this.kit.empty(empty, { icon: 'target', title: 'No net on show', text: 'Choose a net in the Nets tab or click its metal in the 3D view.' });
      return;
    }
    const key = `${s.metric}|${s.shown}|${this.limited()}`;
    // with limits the most loaded comes first, without them the highest density: another table, not only other columns
    if (this.shown[`${id}.limited`] !== this.limited()) this.make[id](); else if (this.shown[id] !== key) { this.shown[id] = key; this.table[id].setColumns(this.columns(id)); }
    this.table[id].setRows(id === 'cuts' ? cutRows(result) : segmentRows(result, s.metric));
  }
  showProgress() {
    const { model, tableError } = this.s;
    const running = this.s.origin.status === 'ready' && !model.complete;
    if (!this.updateButton) {
      this.updateButton = this.kit.button('Update', { icon: 'refresh', title: 'Judge all nets of the present layout', onClick: () => this.s.update() });
      this.outdated = [this.kit.badge('Outdated', { kind: 'warn', title: 'The layout was edited after these nets were judged' }), this.updateButton];
    }
    this.updateButton.querySelector('span:last-child').textContent = this.s.updating ? 'Updating…' : 'Update'; this.updateButton.disabled = Boolean(this.s.updating);
    if (model.outdated && !tableError) {
      this.progress?.remove(); this.progress = null;
      if (!this.updateButton.isConnected) this.progressBox.replaceChildren(...this.outdated);
      return;
    }
    if (tableError || !running) {
      this.progress?.remove(); this.progress = null;
      this.progressBox.replaceChildren(...(tableError ? [this.kit.badge(tableError.message, { kind: 'error' })] : []));
    } else {
      if (this.updateButton.isConnected) this.progressBox.replaceChildren();
      // the same report as in the task area: share of the work, not of the count
      const report = this.s.tasks.report('nets');
      const now = !model.total ? { label: busy(this.s.origin) ? LABELS[this.s.tasks.report('open')?.stage] || LABELS.read : 'Preparing the nets', value: undefined } : { label: `Solving nets, ${model.done} of ${model.total}`, value: this.s.stopped ? model.done / (model.total || 1) : report?.stage === 'nets' ? report.fraction ?? 0 : 0 };
      if (this.progress) this.progress.update(now); else this.progress = this.kit.progress(this.progressBox, now);
    }
  }
  /** Keep the row of the net on show selected when it was chosen elsewhere. */
  followNet() {
    const { s } = this;
    const row = [...s.model.rows.values()].find((r) => r.net === s.selected.net);
    if (row && this.table.nets && this.table.nets.selectedRow()?.unit !== row.unit) this.locate('nets', row.unit);
  }
  locateItem() {
    const { item } = this.s;
    if (!item) return;
    const id = item.kind === 'cut' ? 'cuts' : 'segments';
    this.locate(id, item.kind === 'cut' ? `c${item.item.cut}` : `s${item.item.run}`);
  }
  /** Rows that arrive while the table looks for one make it give up: ask again until the row is chosen. */
  locate(id, key) { return this.table?.[id]?.locate(key); }
}
