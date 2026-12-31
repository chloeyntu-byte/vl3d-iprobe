// The inspector panel, top to bottom: where the currents come from, how much of them is placed, the verdict over all
// nets, the net on show, time. Plain DOM with the viewer's kit; every part redraws only itself.
import { METRICS, NO_LIMIT, ampere, headline, readout, share, sig, sparkline, timeText, verdict, worstItems } from './core/results.js';
import { formProblem, mapSource } from './core/requests.js';
import { LABELS, aboutLeft } from './core/stages.js';
import { busy, describeBalance, describeCoverage, describeLayerData, describeLayers, describePeaks, describeWindow, sourceTitle } from './core/source.js';
import { pickPoint } from './host.js';

const KINDS = [['testbench', 'Testbench', 'Netlist a testbench and simulate it'], ['file', 'Waveforms', 'Open a file from an earlier run'], ['netlist', 'Netlist', 'Simulate your own Spectre netlist']];
const LEVEL = { ok: 'ok', warn: 'warn', error: 'error' };

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  node.append(...children.flat().filter((child) => child != null && child !== false));
  return node;
}
/** A path that breaks after its slashes, not inside a name. */
const path = (text) => String(text).split(/(?<=\/)/).flatMap((part, k) => (k ? [document.createElement('wbr'), part] : [part]));
const facts = (rows) => el('dl', { class: 'ipr-facts' }, rows.filter(Boolean).flatMap(([term, value, title]) => [el('dt', { text: term }), el('dd', { title }, value)]));
const ns = (seconds) => `${sig(seconds * 1e9, 4)}`;
const plural = (count, noun) => `${count.toLocaleString('en-US')} ${noun}${count === 1 ? '' : 's'}`;

export function buildPanel(session, host, tables) {
  const { api } = session;
  const { kit } = api.ui;
  const s = session;
  let editing = false;                  // the set-up form is open although a simulation is loaded
  let problem = null;                   // { field, message } of the form
  const parts = { origin: el('section', { class: 'ipr-origin' }), verdict: el('section', { class: 'ipr-verdict' }), net: el('section', { class: 'ipr-net' }), time: el('section', { class: 'ipr-time' }) };
  const root = el('div', { class: 'ipr' }, parts.origin, parts.verdict, parts.net, parts.time);
  host.append(root);

  // ---- 1. source ---------------------------------------------------------------------------------------------
  let shownOrigin = '';
  let showing = null;                   // brings the bar of the loading card to the latest report
  function drawOrigin() {
    const { origin } = s;
    // while a job runs only its numbers change: the card stays, with its button, its open log and where that is scrolled to
    if (origin.status === 'simulating' && shownOrigin === 'simulating' && job.update) { if (origin.job) job.update(origin.job); return; }
    if (parts.origin.contains(document.activeElement) && document.activeElement.matches('input') && shownOrigin === signature()) return;
    shownOrigin = origin.status === 'simulating' ? 'simulating' : signature();
    job.update = null; showing = null;
    const nodes = [];
    if (s.failure) nodes.push(alertBox(s.failure, 'This layout could not be read'));
    const nothing = origin.status !== 'ready' && s.layerFacts()?.metals.length === 0;   // else the card says it
    if (nothing || (s.layers?.own && (s.failure || origin.error))) nodes.push(layerData());   // a technology file that cannot be read is changed here
    if (origin.error) nodes.push(alertBox(origin.error, origin.error.what === 'simulating' ? 'The simulation did not finish' : 'The waveforms could not be used', () => s.move({ type: 'dismiss' })));
    if (origin.status === 'simulating') nodes.push(job(origin.job));
    else if (origin.status === 'loading' || (s.indexing && origin.status !== 'ready')) {
      const box = el('div', { class: 'ipr-card' }, el('h3', { text: sourceTitle(origin.pending) === 'No simulation' ? 'Preparing' : sourceTitle(origin.pending) }));
      const bar = kit.progress(box, {});
      showing = () => {
        const id = s.indexing ? 'layout' : 'open'; const report = s.tasks.report(id);
        bar.update({ label: [LABELS[report?.stage || (s.indexing ? 'index' : 'read')], report?.detail].filter(Boolean).join(' · '), value: report?.fraction ?? undefined });
      };
      showing();
      nodes.push(box);
    } else if (origin.status === 'ready' && !editing) nodes.push(card());
    else nodes.push(form());
    parts.origin.replaceChildren(...nodes);
  }
  const signature = () => [s.origin.status, s.indexing, s.origin.source?.path, s.origin.error?.message, s.failure?.message, editing, s.shared, s.layers?.path, JSON.stringify(s.layerFacts()), s.machine?.beside?.path, problem?.message, s.form.kind, Boolean(s.machine), s.machine?.runs?.length].join('|');

  function alertBox(error, title, dismiss) {
    const box = el('div', { class: 'ipr-alert', role: 'alert' }, el('strong', { text: title }), el('p', { class: 'ipr-reason', text: error.message }));
    if (error.log?.length || error.detail) box.append(el('details', {}, el('summary', { text: 'Details' }), error.detail ? el('p', { class: 'ipr-note', text: error.detail }) : null, error.log?.length ? el('pre', { text: error.log.join('\n'), tabindex: '0' }) : null));
    if (error.code) box.append(el('small', { class: 'ipr-note', text: error.code }));
    if (dismiss) box.append(kit.button('Dismiss', { quiet: true, onClick: dismiss }));
    return box;
  }

  function job(first) {
    const box = el('div', { class: 'ipr-card' });
    const title = el('h3', { text: first?.label || 'Simulation' });
    const cancel = kit.button('Cancel', { icon: 'stop', onClick: () => { cancel.disabled = true; s.cancelJob(); } });
    const list = el('ol', { class: 'ipr-stages' });
    const message = el('p', { class: 'ipr-note', role: 'status' });
    const log = el('pre', { tabindex: '0' });
    const details = el('details', {}, el('summary', { text: 'Log' }), log);
    // the button is above everything that changes its height while the job runs
    box.append(el('div', { class: 'ipr-head is-top' }, title, cancel), list, message, details);
    job.update = (state) => {
      title.textContent = state.label;
      list.replaceChildren(...state.stages.map((stage) => {
        const running = stage.state === 'running';
        const known = running && stage.id === 'simulate' && state.fraction != null;
        return el('li', { class: `is-${stage.state}`, 'data-stage': stage.id, 'aria-current': running ? 'step' : null }, el('span', { class: 'ipr-dot', 'aria-hidden': 'true' }), el('span', { text: LABELS[stage.id] }),
          el('span', { class: 'ipr-num', text: stage.state === 'waiting' ? '' : `${known ? `${Math.round(100 * state.fraction)}% · ` : ''}${stage.seconds < 10 ? stage.seconds.toFixed(1) : Math.round(stage.seconds)} s${running && state.etaS != null ? `, ${aboutLeft(state.etaS)}` : ''}` }));
      }));
      message.textContent = state.message ? state.message[0].toUpperCase() + state.message.slice(1) : '';
      const bottom = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
      log.textContent = (state.log || []).join('\n') || 'Nothing written yet.';
      if (bottom) log.scrollTop = log.scrollHeight;
    };
    job.update(first || { label: 'Simulation', stages: [{ id: 'netlist', state: 'running', seconds: 0 }], message: 'starting' });
    return box;
  }

  function card() {
    const { load, source } = s.origin;
    const w = describeWindow(load); const cover = describeCoverage(load); const balance = describeBalance(load);
    const box = el('div', { class: 'ipr-card' });
    const head = el('div', { class: 'ipr-head' }, el('h3', { title: source.path }, path(sourceTitle(source))), kit.badge('simulated', { kind: 'info' }));
    const rows = [
      ['Window', `${ns(w.fromS)} – ${ns(w.toS)} ns${w.periods ? `, ${plural(w.periods, 'period')}` : ''}`, w.note],
      load.waveforms?.time?.dtS ? ['Samples', `every ${sig(load.waveforms.time.dtS * 1e12)} ps`, 'Peaks are those of the samples'] : null,
      w.f0Hz ? ['Frequency', kit.format.text(kit.format.hertz(w.f0Hz))] : null,
      ['Circuit', `${plural(w.devices ?? 0, 'device')}, ${plural(w.terminals ?? 0, 'terminal')}`],
      balance ? ['Kirchhoff', balance.text, balance.ok ? `Residual ${sig(balance.residual, 2)} of the current` : `Look at ${balance.worst.join(', ')}`] : null,
    ];
    box.append(head, facts(rows));
    if (!w.settled) box.append(el('p', { class: 'ipr-note is-warn', text: 'Not settled: amplitude or frequency still moves in this window. Simulate longer for steady numbers.' }));
    const peaks = describePeaks(load);
    if (peaks) box.append(el('p', { class: 'ipr-note is-warn', id: 'iprPeaks', text: peaks }));
    if (balance && !balance.ok) box.append(el('p', { class: 'ipr-note is-warn', text: `Currents do not add up on ${balance.worst.join(', ')}. A terminal may be missing in the record.` }));
    box.append(coverage(cover));
    box.append(layerData() || '');
    const missing = describeLayers(load, s.layerFacts()?.known);
    if (missing) box.append(el('p', { class: 'ipr-note', id: 'iprLayers', text: missing }));
    if (source.notes?.length) box.append(el('details', {}, el('summary', { text: 'Notes of the run' }), el('ul', { class: 'ipr-notes' }, source.notes.map((n) => el('li', { text: n })))));
    if (s.shared === 'other') box.append(el('p', { class: 'ipr-note' }, 'Another excitation is loaded, so the other probes do not see these currents. ', kit.button('Use the simulation', { quiet: true, onClick: () => s.shareCurrents(true) })));
    box.append(el('div', { class: 'ipr-actions' }, kit.button('Change…', { onClick: () => { editing = true; drawOrigin(); } }),
      kit.button('Default drive', { quiet: true, title: 'Leave the simulation and drive single nets with 1 A', onClick: () => s.useDefaultDrive() })));
    return box;
  }

  function coverage(cover) {
    const percent = cover.share == null ? '—' : `${(100 * cover.share).toFixed(cover.share > 0.9995 || cover.share < 0.1 ? 0 : 1)} %`;
    const box = el('div', { class: `ipr-coverage is-${LEVEL[cover.level]}` },
      el('div', { class: 'ipr-meter', role: 'img', 'aria-label': `${percent} of the simulated current is placed on the layout` }, el('i', { style: `transform: scaleX(${cover.share ?? 0})` })),
      el('p', {}, el('b', { text: percent }), ' of the current placed · ', `${cover.devices[0]}/${cover.devices[1]} devices · ${cover.nets[0]}/${cover.nets[1]} nets${cover.ideal >= 0.005 ? ` · ${(100 * cover.ideal).toFixed(cover.ideal < 0.1 ? 1 : 0)} % in ideal parts of the netlist` : ''}`));
    const more = el('details', { class: 'ipr-unmatched' }, el('summary', { text: cover.total ? `${cover.total} without a place${cover.share < 0.9999 ? `, ${sig(100 * (1 - cover.share), 2)} % of the current` : ''}` : 'Map' }));
    more.addEventListener('toggle', () => {
      if (!more.open || more.dataset.filled) return;
      more.dataset.filled = '1';
      if (cover.rows.length) {
        more.append(el('ul', { class: 'ipr-list' }, cover.rows.slice(0, 60).map((r) => el('li', {}, el('span', { text: r.name, title: r.name }), el('span', { class: 'ipr-num', text: r.rmsA == null ? r.kind : ampere(r.rmsA) }), el('small', { text: r.reason })))));
        if (cover.total > 60) more.append(el('p', { class: 'ipr-note', text: `${cover.total - Math.min(60, cover.rows.length)} more are in the JSON export.` }));
      }
      more.append(mapForm());
    });
    box.append(more);
    return box;
  }
  /** Where layer thicknesses come from; densities stand or fall with them. */
  function layerData() {
    const layers = s.layers || {};
    const { name, warning, roles } = describeLayerData(layers, s.layerFacts());
    const open = api.tech?.openPanel ? kit.button(roles ? 'Set layer roles…' : 'Technology…', { icon: 'settings', onClick: () => api.tech.openPanel(roles ? {} : { role: 'metal' }) }) : null;
    const box = el('details', {}, el('summary', { text: `Layer data: ${name}`, title: layers.path }));
    const input = el('input', { type: 'text', class: 'vl3d-kit-text', placeholder: '/path/to/technology.json', 'aria-label': 'Technology file', spellcheck: 'false', value: layers.own ? layers.path : '' });
    const apply = () => s.setTechnology(input.value.trim());
    input.addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.stopPropagation(); apply(); } });
    box.append(el('div', { class: 'ipr-map' }, el('p', { class: 'ipr-note', text: 'Thicknesses and conductivities. By default those of the layer profile the layout was opened with, and what you enter in the Technology window. A file given here is used instead.' }), input, el('div', { class: 'ipr-actions' }, kit.button('Apply', { onClick: apply }))));
    if (!warning) return box;
    return el('div', { class: 'ipr-map', id: 'iprLayerData' }, el('p', { class: 'ipr-note is-warn', text: warning }), open ? el('div', { class: 'ipr-actions' }, open) : null, box);
  }
  function mapForm() {
    const box = el('div', { class: 'ipr-map' });
    const input = el('input', { type: 'text', class: 'vl3d-kit-text', placeholder: '/path/to/map.json or .ixf', 'aria-label': 'Map file or LVS cross reference', spellcheck: 'false', value: s.map?.path || s.map?.lvs || '' });
    const file = el('input', { type: 'file', accept: '.json,application/json', hidden: true, onchange: async () => {
      try { await s.setMap({ document: JSON.parse(await file.files[0].text()) }); } catch (error) { api.ui.toast(`Map not read: ${error.message}`, { kind: 'error' }); }
    } });
    const apply = () => s.setMap(mapSource(input.value));
    input.addEventListener('keydown', (event) => { if (event.key === 'Enter') apply(); });
    box.append(el('p', { class: 'ipr-note', text: 'Names differ between schematic and layout? Give an LVS cross reference (.ixf) or a map file.' }), input,
      el('div', { class: 'ipr-actions' }, kit.button('Apply', { onClick: apply }), kit.button('Choose file…', { quiet: true, onClick: () => file.click() }),
        kit.button('Save map to edit', { quiet: true, icon: 'download', onClick: () => s.saveMapTemplate().catch((error) => api.ui.toast(error.message, { kind: 'error' })) }), file));
    return box;
  }

  /** The record that lies next to the layout file, as with the examples: one press, no path to type. */
  function beside() {
    const { path: file, label } = s.machine.beside;
    return el('div', { class: 'ipr-card', id: 'iprBeside' }, el('h3', { text: 'Currents found next to this layout' }), el('p', { class: 'ipr-note', title: file }, path(`${label} · ${file.split(/[\\/]/).pop()}`)),
      el('div', { class: 'ipr-actions' }, kit.button('Load these currents', { primary: true, onClick: () => { editing = false; problem = null; s.failure = null; s.open({ kind: 'file', path: file, label }); } })));
  }

  function form() {
    const f = s.form;
    const box = el('div', { class: 'ipr-setup' });
    const found = s.machine?.beside && s.machine.beside.path !== s.origin.source?.path;
    if (s.origin.status !== 'ready') {
      box.append(el('div', { class: 'ipr-head' }, el('h3', { text: 'No simulation loaded' }), kit.badge('default drive', { kind: 'warn', title: 'Densities are for 1 A, not for simulated currents' })),
        el('p', { class: 'ipr-note', text: 'Load the currents of a transient simulation to check every net against its limits. Until then a selected net shows the density for 1 A between its ends.' }));
    }
    if (found) box.append(beside(), el('h4', { text: 'Or another source' }));
    const field = (id, label, more = {}) => ({ id, type: 'text', label, value: f[id], ...more, help: problem?.field === id ? problem.message : more.help });
    const run = [
      field('dut', 'Layout instance', { placeholder: 'automatic', help: 'Instance of the testbench that this layout is, for example I0' }),
      field('stop', 'Stop time', { placeholder: '50n' }),
      { id: 'periods', type: 'number', label: 'Periods kept', value: Number(f.periods) || 10, min: 1, max: 1000, integer: true },
      { id: 'accurate', type: 'checkbox', label: 'Accurate', value: Boolean(f.accurate), help: 'Conservative steps with gear2only: about 2.5 times slower, right for microampere currents too' },
    ];
    const names = field('names', 'Name map', { placeholder: '/path/to/lvs.ixf or map.json', help: 'Only when names differ between schematic and layout: the LVS cross reference (.ixf), or a map file' });
    const sets = {
      testbench: [field('library', 'Library'), field('cell', 'Cell'), field('view', 'View', { placeholder: 'automatic', help: 'maestro, config or schematic; maestro is preferred' }), field('cdsLib', 'cds.lib', { placeholder: '/path/to/cds.lib' }), ...run],
      netlist: [field('netlist', 'Netlist', { placeholder: '/path/to/testbench.scs' }), ...run],
      file: [field('waveforms', 'Waveforms', { placeholder: '/path/to/waves' }), names],
    };
    const store = (values) => s.setForm(values);
    const choice = kit.form(box, { fields: [{ id: 'kind', type: 'segmented', label: 'Source', options: KINDS, value: f.kind }], onChange: (values) => { problem = null; s.setForm(values); drawOrigin(); } });
    choice.element.classList.add('ipr-wide');
    const main = kit.form(box, { fields: sets[f.kind] || sets.file, onChange: store });
    let extra = null;
    if (f.kind !== 'file') {
      const more = el('details', {}, el('summary', { text: 'More options' }));
      extra = kit.form(more, { onChange: store, fields: [
        ...(f.kind === 'testbench' ? [field('test', 'Test', { placeholder: 'first with a transient' }), field('corner', 'Corner', { placeholder: 'nominal' })] : [field('result', 'Existing result', { placeholder: 'simulate', help: 'Convert this transient result (ASCII PSF or raw) instead of simulating' })]),
        { id: 'samples', type: 'number', label: 'Samples per period', value: Number(f.samples) || 128, min: 16, max: 2048, integer: true, help: 'More of them catch narrow peaks; each step in time is one sample' },
        field('variables', 'Variables', { placeholder: 'vdd=0.9, ib=1m' }), field('models', 'Model files', { placeholder: '/path/models.scs:tt' }), names,
      ] });
      more.open = ['test', 'corner', 'variables', 'models', 'result', 'names'].some((key) => f[key]) || Number(f.samples) !== 128;
      box.append(more);
    }
    const start = () => {
      // a value typed but not left yet counts too
      if (box.contains(document.activeElement)) document.activeElement.blur();
      store({ ...main.values(), ...(extra ? extra.values() : {}) });
      problem = formProblem(s.form);
      if (problem) { drawOrigin(); const row = [...parts.origin.querySelectorAll('.vl3d-kit-field')].find((r) => r.textContent.includes(problem.message)); row?.classList.add('is-invalid'); row?.querySelector('input')?.focus(); return; }
      editing = false; s.failure = null;
      s.useNames(mapSource(s.form.names));
      if (s.form.kind === 'file') s.open({ kind: 'file', path: s.form.waveforms.trim() }); else s.simulate();
    };
    const tools = s.machine?.tools;
    const converts = f.kind === 'netlist' && f.result;
    const missing = f.kind === 'file' || converts || !tools ? null : !tools.spectre.available ? ['Spectre', tools.spectre.command, 'IPROBE_SPECTRE'] : f.kind === 'testbench' && !tools.virtuoso.available ? ['Virtuoso', tools.virtuoso.command, 'IPROBE_VIRTUOSO'] : null;
    if (missing) box.append(el('p', { class: 'ipr-note is-warn', text: `${missing[0]} was not found on this server (“${missing[1]}”). Set ${missing[2]} or IPROBE_ENV_SCRIPT, then restart the viewer.` }));
    else if (f.kind !== 'file' && !converts) box.append(el('p', { class: 'ipr-note', text: `Starts ${f.kind === 'testbench' ? 'Virtuoso (batch, read-only) and ' : ''}Spectre on this server and uses their licences.` }));
    box.append(el('div', { class: 'ipr-actions' }, kit.button(f.kind === 'file' ? 'Load' : converts ? 'Convert' : 'Run simulation', { primary: !found, onClick: start }),
      editing && s.origin.status === 'ready' ? kit.button('Back', { quiet: true, onClick: () => { editing = false; problem = null; drawOrigin(); } }) : null));
    box.addEventListener('keydown', (event) => { if (event.key === 'Enter' && event.target.matches('.vl3d-kit-text')) { event.preventDefault(); start(); } });
    const recent = s.recent();
    if (recent.length) {
      box.append(el('h4', { text: 'Recent' }), el('ul', { class: 'ipr-recent' }, recent.map((r) => el('li', {}, el('button', { type: 'button', title: r.path, onclick: () => { editing = false; s.open({ kind: 'file', path: r.path, label: r.label }); } },
        el('span', { text: r.label || sourceTitle(r) }), el('small', { text: r.at ? new Date(r.at).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '' }))))));
    }
    return box;
  }

  // ---- 2. verdict -----------------------------------------------------------------------------------------------
  // It is drawn again with every batch of finished nets. The nodes stay, buttons above all: a click must find what was pressed.
  const text = (node, value) => { if (node.textContent !== value) node.textContent = value; };
  const kpi = (name, onclick) => { const value = el('b'); const label = el('span', { text: name }); const root = el(onclick ? 'button' : 'div', { type: onclick ? 'button' : null, onclick }, value, label); return { root, value, label }; };
  const goToWorst = () => { const w = headline(s.model).worstNet; if (w) s.goTo(w.net, (w.cut?.ratio || 0) >= (w.run?.ratio || 0) ? w.cut : w.run); };
  const over = kpi('nets over a limit'); const worstShare = kpi('worst share of a limit', goToWorst); const placed = kpi('current placed');
  const setKpi = (item, value, kind, title) => { text(item.value, value); item.root.className = `ipr-kpi is-${kind}`; item.root.title = title || ''; };
  const kpis = el('div', { class: 'ipr-kpis' }, over.root, worstShare.root, placed.root);
  const solved = el('p', { class: 'ipr-note', role: 'status' });
  const stoppedText = el('p', { class: 'ipr-note is-warn' });
  const stopped = el('div', { class: 'ipr-outdated' }, stoppedText, kit.button('Continue', { onClick: () => s.followTable() }));
  const oldText = el('p', { class: 'ipr-note is-warn' });
  const update = kit.button('Update', { icon: 'refresh', title: 'Judge all nets of the present layout; unchanged ones keep their result', onClick: () => s.update() });
  const outdated = el('div', { class: 'ipr-outdated', role: 'status' }, oldText, update);
  const tableFault = el('div');
  const estimated = el('p', { class: 'ipr-note is-warn', id: 'iprPlaceholders' });
  const editLimits = api.tech?.openPanel ? kit.button('Edit limits…', { icon: 'settings', onClick: () => api.tech.openPanel({ role: 'metal' }) }) : null;
  const showTables = kit.button('Show tables', { icon: 'columns', quiet: true, onClick: () => tables.show() });
  const allNets = kit.button('All nets', { icon: 'eye', quiet: true, title: 'Colour the whole layout by share of the limit', onClick: () => s.deselect() });
  const noneBox = el('div', { class: 'ipr-outdated', id: 'iprNone', role: 'status' }, el('p', { class: 'ipr-note is-warn', id: 'iprNoneText' }),
    kit.button('Review map', { onClick: () => { editing = false; drawOrigin(); const box = parts.origin.querySelector('.ipr-unmatched'); if (box) { box.open = true; box.scrollIntoView({ block: 'nearest' }); box.querySelector('summary').focus(); } } }));
  parts.verdict.append(kpis, noneBox, stopped, solved, outdated, tableFault, estimated, el('div', { class: 'ipr-actions' }, editLimits, showTables, allNets));
  function drawVerdict() {
    const ready = s.origin.status === 'ready';
    parts.verdict.hidden = !ready;
    if (!ready) return;
    const h = headline(s.model); const cover = describeCoverage(s.origin.load);
    const pending = !h.complete; const old = Boolean(s.model.outdated);
    kpis.classList.toggle('is-old', old);
    // without a judged net nothing is known, and with half of the current missing nothing is fine
    const none = !pending && !h.judged; const partial = cover.level === 'error';
    setKpi(over, none ? '—' : pending && !h.over ? '…' : String(h.over), h.over ? 'error' : pending || none ? 'plain' : partial ? 'warn' : 'ok', h.near ? `${h.near} more from 80 % of a limit` : partial ? 'Only of the current that has a place' : '');
    noneBox.hidden = !none; text(noneBox.firstElementChild, cover.share ? 'No net could be judged: no metal with a current has a limit.' : 'No mapped current: nothing of the simulation has a place on this layout.');
    text(over.label, h.over === 1 ? 'net over a limit' : 'nets over a limit');
    text(worstShare.label, h.worstNet?.worstMetric ? `worst share of a limit (${h.worstNet.worstMetric})` : 'worst share of a limit');
    setKpi(worstShare, h.worst == null ? (none ? '—' : '…') : share(h.worst), h.worst == null ? 'plain' : { over: 'error', near: 'warn' }[verdict(h.worst)] || 'plain', h.worstNet ? `${h.worstNet.net}: go there` : '');
    worstShare.root.disabled = !h.worstNet;
    setKpi(placed, cover.share == null ? '—' : `${(100 * cover.share).toFixed(cover.share > 0.9995 ? 0 : 1)} %`, { ok: 'plain', warn: 'warn', error: 'error' }[cover.level], 'Share of the simulated rms current that has a place in the layout');
    stopped.hidden = !s.stopped; text(stoppedText, `Stopped: ${h.done} of ${h.total} nets are judged.`);
    solved.hidden = !pending || s.stopped || Boolean(s.tableError); text(solved, h.total ? `${h.done} of ${h.total} nets solved` : 'Preparing the nets');
    outdated.hidden = !old;
    text(oldText, `Outdated: the layout was edited after these ${plural(h.total, 'net')} were judged. ${s.selected ? 'The net on show is up to date.' : 'A net you open is solved again.'}`);
    text(update.querySelector('span:last-child'), s.updating ? 'Updating…' : 'Update'); update.disabled = Boolean(s.updating);
    if (tableFault.fault !== s.tableError) { tableFault.fault = s.tableError; tableFault.replaceChildren(...(s.tableError ? [alertBox(s.tableError, 'The table is incomplete')] : [])); }
    tableFault.hidden = !s.tableError;
    const generic = s.placeholders();
    estimated.hidden = !generic.count;
    text(estimated, `${plural(generic.count, 'limit')} on ${plural(generic.layers.length, 'layer')} ${generic.count === 1 ? 'is' : 'are'} estimated from material and self-heating, not process rules.`);
    showTables.hidden = tables.open; allNets.hidden = !s.selected;
  }

  // ---- 3. the net on show ------------------------------------------------------------------------------------------
  const controls = el('div', { class: 'ipr-controls' });
  const display = kit.form(controls, {
    fields: [
      { id: 'metric', type: 'segmented', label: 'Current', options: METRICS, value: s.metric },
      { id: 'colourBy', type: 'segmented', label: 'Colour', options: [['limit', '% of limit', 'Share of the current limit of the layer'], ['density', 'Density', 'mA/µm², logarithmic']], value: s.colourBy },
      { id: 'arrows', type: 'checkbox', label: 'Direction arrows', value: s.arrows },
      { id: 'labels', type: 'checkbox', label: 'Labels at the worst places', value: s.labels },
      { id: 'seeThrough', type: 'checkbox', label: 'See through other metal', value: s.seeThrough },
    ],
    onChange: (values, id) => { if (id === 'metric') s.setMetric(values.metric); else s.setDisplay({ [id]: values[id] }); },
  });
  const netTitle = el('h3'); const netKind = el('span'); const netState = el('span', { class: 'ipr-note', role: 'status' });
  const closeNet = kit.button('Close', { icon: 'close', iconOnly: true, quiet: true, title: 'Close this net', onClick: () => s.deselect() });
  const netHead = el('div', { class: 'ipr-nethead' }, netTitle, netKind, netState, closeNet);
  const netBody = el('div', { class: 'ipr-netbody' });
  parts.net.append(netHead, controls, netBody);

  function drawNet() {
    const chosen = s.selected; const ready = s.origin.status === 'ready'; const result = chosen?.result;
    controls.hidden = !(ready || result);
    display.setDisabled('metric', s.timeIndex != null);
    display.setDisabled('colourBy', !chosen || Boolean(result && !result.maps.limitRatio));
    if (!chosen) {
      netTitle.replaceChildren(ready ? 'All nets' : 'One net'); netTitle.title = '';
      netKind.replaceChildren(); netState.textContent = ''; closeNet.hidden = true;
      netBody.replaceChildren(...(ready ? [el('p', { class: 'ipr-note', text: s.model.outdated ? 'The layout was edited: colours are those of before. Click a net or a table row for its present numbers.' : s.model.complete ? 'Coloured by the highest share of the limit on each segment. Click a net or a table row for its numbers.' : 'The layout is coloured when all nets are solved. Any net can be opened now.' })]
        : [el('p', { class: 'ipr-note', text: s.hint || 'Select a net or a coil, or click metal in the 3D view.' }), driveButtons()]));
      return;
    }
    const also = (result?.schematicNets || []).filter((n) => n !== chosen.net);
    if (netTitle.title !== (chosen.net || '') || !chosen.net) { netTitle.replaceChildren(...path(chosen.net || 'Selected metal').flat()); netTitle.title = chosen.net || ''; }
    netKind.replaceChildren(...(ready ? [] : [kit.badge(chosen.drive?.kind === 'document' ? 'excitation' : 'default drive', { kind: 'warn' })]));
    netState.textContent = s.solving ? (chosen.former ? 'updating…' : 'solving…') : ''; closeNet.hidden = false;
    if (chosen.error) { netBody.replaceChildren(alertBox(chosen.error, 'This net could not be solved'), ...(ready ? [] : [driveButtons()])); return; }
    if (!result) { if (!s.solving) netBody.replaceChildren(el('p', { class: 'ipr-note is-warn', text: 'Nothing marks two ends of this metal: no winding, no second pin, no device contact. Use “Pick two points”, then click where the current enters and where it leaves.' }), driveButtons()); else if (!netBody.childNodes.length) netBody.append(el('p', { class: 'ipr-note', text: 'Meshing and solving the net…' })); return; }
    const nodes = [];
    if (also.length) nodes.push(el('p', { class: 'ipr-note', title: also.join(', '), text: `One piece of metal with ${also.slice(0, 4).join(', ')}${also.length > 4 ? ` and ${also.length - 4} more` : ''}` }));
    if (!ready) nodes.push(driveBox(chosen, result));
    const { run, cut } = worstItems(result, s.shown);
    nodes.push(run || cut ? el('div', { class: 'ipr-worst' }, run ? worst('Worst segment', run) : null, cut ? worst('Worst cuts', cut) : null) : el('p', { class: 'ipr-note', text: 'No current flows on this net.' }));
    if (s.item) nodes.push(itemBox());
    const notes = (result.notes || []).filter((n) => !/estimated from material|generic placeholders/.test(n));
    if (notes.length) nodes.push(el('ul', { class: 'ipr-notes' }, notes.slice(0, 4).map((n) => el('li', { text: n[0].toUpperCase() + n.slice(1) }))));
    const steady = !ready && s.current?.form !== 'ac' && chosen.drive?.kind !== 'document';
    const meaning = steady ? 'Arrows: direction of the current.' : { dc: 'Arrows: direction of the average current.', instant: 'Arrows: direction at this instant.', 'in-phase': 'Arrows: direction of the common phase; all of them turn together every half period.' }[result.arrowMeaning];
    const grey = s.unlimited && s.colourBy === 'limit' ? el('span', { class: 'ipr-key' }, el('i', { style: `background:${NO_LIMIT}` }), 'no limit set') : null;
    nodes.push(el('p', { class: 'ipr-note ipr-legend' }, s.arrows ? `${meaning || ''} ` : '', grey));
    netBody.replaceChildren(...nodes);
  }
  function worst(title, { kind, item }) {
    const r = readout(kind, item, s.shown);
    return el('button', { type: 'button', class: `ipr-spot is-${verdict(r.ratio)}`, onclick: () => s.point({ kind, item }, { fly: true, locate: true }), title: 'Go there' },
      el('span', { text: title }), el('b', { text: r.ratio == null ? r.rows[1][1] : share(r.ratio) }), el('small', { text: `${r.title} · ${r.rows[0][1]}` }));
  }
  function itemBox() {
    const { kind, item } = s.item;
    const r = readout(kind, item, s.shown);
    return el('div', { class: 'ipr-item', id: 'iprItem' }, el('h4', { text: r.title }), facts(r.rows));
  }
  function driveBox(chosen, result) {
    const box = el('div', {}, el('p', { class: 'ipr-note', id: 'iprDrive', text: `${chosen.drive?.kind === 'document' ? 'Driven by the' : s.current ? `${ampere(s.current.amps)}${s.current.form === 'ac' ? ' amplitude' : ''}` : '1 A'} ${chosen.drive?.text || ''}. Not simulated.` }));
    if (result.resistanceOhm != null) box.append(facts([['Resistance', kit.format.text(kit.format.ohm(result.resistanceOhm, 3)), 'Between the two terminals, metal and cuts only']]));
    box.append(driveButtons());
    return box;
  }
  function driveButtons() {
    const row = el('div', { class: 'ipr-drive' });
    const now = s.current;
    const kindSelect = el('select', { 'aria-label': 'Kind of current', onchange: () => apply() }, el('option', { value: 'dc', text: 'DC' }), el('option', { value: 'ac', text: 'AC amplitude' }));
    kindSelect.value = now?.form || 'dc';
    const number = kit.numberInput(null, { value: now ? now.amps * 1e3 : null, unit: 'mA', min: 0, required: false, placeholder: '1000', label: 'Current', onChange: () => apply() });
    const apply = () => s.setCurrent(number.value > 0 ? { amps: number.value * 1e-3, form: kindSelect.value } : null);
    row.append(number.element, kindSelect, kit.button(s.picking ? 'Click two points' : 'Pick two points', { onClick: pickTwo }));
    return el('div', {}, row, el('p', { class: 'ipr-note', text: now ? 'Compared with the limits as typed.' : 'Enter a current to compare with the limits.' }));
  }
  async function pickTwo(event) {
    if (s.picking) return;
    const label = event.currentTarget.querySelector('span');
    s.picking = true;
    const picks = [];
    for (let k = 0; k < 2; k += 1) {
      if (label) label.textContent = `Click point ${k + 1} of 2 (Esc: stop)`;
      const place = await pickPoint(api, s.signal);
      if (!place) break;
      picks.push(place);
    }
    s.picking = false;
    if (picks.length === 2) s.setPicks(picks); else drawNet();
  }

  // ---- 4. time ----------------------------------------------------------------------------------------------------------
  const slider = el('input', { type: 'range', min: '0', step: '1', 'aria-label': 'Instant in the simulated window', oninput: () => s.setTime(Number(slider.value)) });
  const stamp = el('output', {});
  const plot = el('div', { class: 'ipr-plot' });
  const jump = (count, label, title) => kit.button(label, { quiet: true, title, onClick: () => s.setTime((s.timeIndex ?? 0) + count()) });
  const period = () => s.grid?.perPeriod || Math.max(1, Math.round((s.grid?.count || 10) / 10));
  const steps = el('div', { class: 'ipr-actions ipr-steps' }, jump(() => -period(), '−1 period', 'One period back'), jump(() => -1, '−1 step', 'One sample back'), jump(() => 1, '+1 step', 'One sample on'), jump(() => period(), '+1 period', 'One period on'));
  const modeForm = el('div', { class: 'ipr-controls' });
  const mode = kit.form(modeForm, { fields: [{ id: 'when', type: 'segmented', label: 'Show', options: [['window', 'Whole window', 'Average, rms or peak over the window'], ['instant', 'One instant', 'Currents at one moment, compared with the peak limit']], value: 'window' }],
    onChange: (values) => s.setTime(values.when === 'instant' ? s.timeIndex ?? 0 : null) });
  const scrubber = el('div', { class: 'ipr-scrub' }, plot, slider, stamp, steps, el('p', { class: 'ipr-note', text: 'Compared with the peak limit.' }));
  parts.time.append(modeForm, scrubber);
  let plotKey = '';
  function drawTime() {
    const on = Boolean(s.grid && s.selected && s.origin.status === 'ready');
    parts.time.hidden = !on;
    if (!on) return;
    mode.set({ when: s.timeIndex == null ? 'window' : 'instant' });
    slider.max = String(s.grid.count - 1);
    slider.hidden = steps.hidden = stamp.hidden = s.timeIndex == null;
    scrubber.lastElementChild.hidden = s.timeIndex == null;
    if (s.timeIndex != null) { if (Number(slider.value) !== s.timeIndex) slider.value = String(s.timeIndex); stamp.textContent = timeText(s.grid, s.timeIndex); slider.setAttribute('aria-valuetext', stamp.textContent); }
    if ((s.trace?.key || '') !== plotKey) {
      plotKey = s.trace?.key || '';
      plot.replaceChildren();
      if (s.trace) {
        const t = s.trace; const line = sparkline(t.valuesA, 280, 54);
        const svg = `<svg viewBox="0 0 280 54" preserveAspectRatio="none" role="img" aria-label="Current over the window"><line x1="0" x2="280" y1="${line.zero}" y2="${line.zero}" class="zero"/><path d="${line.path}"/><line class="now" y1="0" y2="54"/></svg>`;
        plot.append(el('p', { class: 'ipr-note', text: `${t.cuts != null ? `${t.layer}, ${plural(t.cuts, 'cut')}` : `${t.layer}, ${sig(t.widthUm)} µm wide`}: ${line.flat ? `constant, ${ampere(line.low < 0 ? line.low : line.high)}` : `${ampere(line.low)} to ${ampere(line.high)}`}` }), Object.assign(el('div', { class: 'ipr-wave' }), { innerHTML: svg }));
      }
    }
    const now = plot.querySelector('.now');
    if (now) { const x = s.timeIndex == null ? -5 : (280 * s.timeIndex) / Math.max(1, s.grid.count - 1); now.setAttribute('x1', x); now.setAttribute('x2', x); }
  }

  const off = s.listen((part) => {
    if (part === 'progress') { showing?.(); return; }
    if (part === 'job') { drawOrigin(); return; }
    if (part === 'origin') { if (busy(s.origin)) editing = false; drawOrigin(); drawVerdict(); drawNet(); }
    if (part === 'table' || part === 'tech' || part === 'dock') drawVerdict();
    if (part === 'table' && !s.selected) drawNet();
    if (part === 'net') { drawVerdict(); drawNet(); }
    if (part === 'view') { display.set({ metric: s.metric, colourBy: s.colourBy, arrows: s.arrows, labels: s.labels, seeThrough: s.seeThrough }); drawNet(); }
    if (part === 'item') drawNet();
    if (part === 'time') { drawTime(); display.setDisabled('metric', s.timeIndex != null); }
    if (part === 'net') drawTime();
  });
  return { destroy() { off(); root.remove(); } };
}
