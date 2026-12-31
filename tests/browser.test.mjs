// Iprobe in a real viewer (headless Chromium, software rendering) on the shared backend service.
//
//   VL3D_VIEWER=/path/to/layout-3d-viewer VL3D_PYTHON=/path/to/python node tests/browser.test.mjs
//
// Everything runs on the drawn example with stand-in design tools (make_fixtures.py), so no licence is needed.
// Optional: IPROBE_OUTPUT (directory for screenshots and evidence.json), PLAYWRIGHT_CORE, CHROMIUM_BIN.
// Without VL3D_VIEWER the test is skipped.
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const viewer = process.env.VL3D_VIEWER && resolve(process.env.VL3D_VIEWER);
if (!viewer) { console.log('Iprobe browser test skipped: set VL3D_VIEWER'); process.exit(0); }
const here = dirname(fileURLToPath(import.meta.url));
const plugins = resolve(here, '..');
const python = process.env.VL3D_PYTHON || 'python3';
const playwright = process.env.PLAYWRIGHT_CORE || dirname(createRequire(join(viewer, 'package.json')).resolve('playwright-core/package.json'));
const { chromium } = await import(pathToFileURL(join(playwright, 'index.mjs')));
const work = mkdtempSync(join(tmpdir(), 'iprobe-browser-'));
const output = process.env.IPROBE_OUTPUT || join(work, 'out');
mkdirSync(output, { recursive: true });
const made = JSON.parse(execFileSync(python, [join(here, 'make_fixtures.py'), work], { encoding: 'utf8', env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } }));
const layoutFile = join(work, 'data', 'OSCILLATOR.json');

const env = { ...process.env, VL3D_PLUGINS: '', VL3D_EXTENSIONS: '', VL3D_CONFIG_DIR: join(work, 'config'), VL3D_CONFIG: join(work, 'config/none.json'), VL3D_PYTHON: python, PYTHONDONTWRITEBYTECODE: '1',
  IPROBE_RUNS: join(work, 'runs'), IPROBE_SPECTRE: join(work, 'tools/spectre'), IPROBE_VIRTUOSO: join(work, 'tools/virtuoso'), IPROBE_TEST_SECONDS: '4', IPROBE_TEST_HOLD: join(work, 'hold'), IPROBE_CONFIG: '' };
for (const key of ['IPROBE_CONFIG', 'IPROBE_ENV_SCRIPT', 'IPROBE_WRAPPER', 'IPROBE_CDS_LIB']) delete env[key];
const server = spawn(process.execPath, [join(viewer, 'tools/server.mjs'), '--root', viewer, '--host', '127.0.0.1', '--port', '0',
  '--data-dir', join(work, 'data'), '--state-dir', join(work, 'state'), '--plugins', plugins], { stdio: ['ignore', 'pipe', 'pipe'], env });
let log = '';
server.stdout.on('data', (chunk) => { log += chunk; });
server.stderr.on('data', (chunk) => { log += chunk; });
const evidence = { screenshots: [], timings: {} };
let browser; let page; let base;

const panel = 'details[data-mode="iprobe"]';
const dock = '.vl3d-dock[data-mode="iprobe"]';
const asked = [];                                          // backend routes, to see what a step costs
const ip = (fn, arg) => page.evaluate(`(${fn})(window.VL3D.extensions.get('iprobe')?.session, ${arg === undefined ? 'undefined' : JSON.stringify(arg)})`);
// The page's content policy forbids evaluated predicates, so the waiting is done here.
const until = async (fn, arg, timeout = 60000) => {
  for (const end = Date.now() + timeout; ;) {
    const value = await page.evaluate(`(() => { try { return Boolean((${fn})(window.VL3D?.extensions?.get('iprobe')?.session, ${arg === undefined ? 'undefined' : JSON.stringify(arg)})); } catch { return false; } })()`);
    if (value) return;
    if (Date.now() > end) throw new Error(`timed out: ${fn}`);
    await new Promise((done) => { setTimeout(done, 25); });
  }
};
const frame = async () => {
  await page.waitForTimeout(80);
  await page.waitForFunction(() => window.__VL3D_STATE.idleRender, null, { timeout: 120000 });
};
const shot = async (name) => { await frame(); await page.screenshot({ path: join(output, `${name}.png`) }); evidence.screenshots.push(`${name}.png`); };
const theme = async (name) => { await page.evaluate((value) => { const select = document.querySelector('#themeSelect') || document.querySelector('#theme'); select.value = value; select.dispatchEvent(new Event('change', { bubbles: true })); }, name); await frame(); };
const open = async (query = '', cell = 'OSCILLATOR', library = 'EXAMPLE') => {
  await page.goto(`${base}?library=${library}&cell=${cell}&view=layout&style=studio&theme=dark${query}`);
  await page.waitForFunction((name) => window.__VL3D_STATE?.cell === name && window.__VL3D_STATE.idleRender, cell, { timeout: 120000 });
  await page.evaluate(() => window.VL3D.ready);
};
const field = (label) => page.locator(`${panel} .vl3d-kit-field`, { has: page.locator('label', { hasText: new RegExp(`^${label}$`) }) }).locator('input, select').first();
const choose = (name) => page.locator(`${panel} [role="radio"]`, { hasText: new RegExp(`^${name}$`) }).click();
const press = (name) => page.locator(`${panel} button`, { hasText: name }).first().click();
// The page is told new numbers every few milliseconds while `act` runs: what can be pressed must stay what it is, where it is.
const under = async (tell, act) => { await page.evaluate(`window.__noise = setInterval(() => { try { (${tell})(window.VL3D.extensions.get('iprobe').session); } catch { /* the mode is off */ } }, 4)`); try { await act(); } finally { await page.evaluate(() => clearInterval(window.__noise)); } };
const once = (locator) => locator.click({ timeout: 8000 });
const JOB_NEWS = `(s) => { const n = window.__news = (window.__news || 0) + 1; if (s.origin.status === 'simulating' && s.origin.job) s.move({ type: 'progress', job: { ...s.origin.job, etaS: n % 90, message: n % 2 ? 'waiting for the simulator to start (a queue or a licence may be busy)' : 'short', stages: s.origin.job.stages.map((x) => ({ ...x, seconds: (x.seconds || 0) + n })) } }); }`;
const ready = () => until((s) => s?.origin.status === 'ready' && s.model.complete && !s.solving);
const solved = (net) => until((s, name) => s?.selected?.net === name && s.selected.result && !s.solving, net);
const row = (net) => page.locator(`${dock} .vl3d-kit-tr:visible`, { has: page.locator('.vl3d-kit-td', { hasText: new RegExp(`^${net.replace(/[<>/]/g, '\\$&')}$`) }) }).first();
const leftovers = () => page.evaluate(() => {
  let node = window.VL3D.camera.object(); while (node.parent) node = node.parent;
  let primitives = 0; let groups = 0;
  node.traverse((object) => { if (object.userData?.vl3dPrimitive) primitives += 1; if (object.userData?.extension) groups += 1; });
  return { primitives, groups, panels: document.querySelectorAll('[data-mode="iprobe"]:not(button)').length, labels: document.querySelectorAll('.vl3d-ext-label').length,
    legends: document.querySelectorAll('.vl3d-ext-legend').length, colours: window.VL3D.overlay.shapeLayer(), styles: document.querySelectorAll('link[data-iprobe]').length };
});
const CLEAN = { primitives: 0, groups: 0, panels: 0, labels: 0, legends: 0, colours: null, styles: 0 };

try {
  for (let k = 0; k < 600 && !base; k += 1) {
    const line = log.split('\n').find((text) => text.startsWith('VL3D_READY '));
    if (line) base = `http://127.0.0.1:${JSON.parse(line.slice(11)).port}/public/`;
    else if (server.exitCode !== null) throw new Error(log);
    else await new Promise((done) => { setTimeout(done, 50); });
  }
  assert.ok(base, log);
  const executablePath = [process.env.CHROMIUM_BIN, '/usr/bin/chromium-browser', '/usr/bin/chromium', '/usr/bin/google-chrome-stable', '/usr/bin/google-chrome'].filter(Boolean).find((path) => existsSync(path));
  browser = await chromium.launch({ executablePath, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  page = await browser.newPage({ viewport: { width: 1600, height: 1000 }, acceptDownloads: true });
  page.setDefaultTimeout(30000);
  const errors = [];
  page.on('request', (request) => { const at = /\/(?:iprobe|probe-core)\/(.*)$/.exec(new URL(request.url()).pathname); if (at && !at[1].startsWith('web')) asked.push(at[1].replace(/\/.*/, '')); });
  page.on('pageerror', (error) => { errors.push(error.message); console.error('page error:', error.stack); });
  page.on('console', (message) => { if (message.type() === 'error' && !/Failed to load resource/.test(message.text())) errors.push(message.text()); });

  // ---- a link in a browser that knows nothing yet: its technology file is the one used; one that is not there can be corrected ---------------
  const bodies = [];
  page.on('request', (request) => { if (request.method() === 'POST' && /\/iprobe\/(open|load)$/.test(new URL(request.url()).pathname)) bodies.push(JSON.parse(request.postData())); });
  await open(`&mode=iprobe&iprobe.waveforms=${encodeURIComponent(made.waves)}&iprobe.tech=${encodeURIComponent(made.tech)}`, 'BESIDE', 'DRAWN');
  await ready();
  assert.equal(bodies[0].session.techPath, made.tech, 'the first request already');
  assert.match(await page.locator(`${panel} .ipr-card`).first().innerText(), /Layer data: tech\.json/);
  assert.equal(await page.locator('#iprLayerData').count(), 0, 'real thicknesses');
  await open(`&mode=iprobe&iprobe.waveforms=${encodeURIComponent(made.waves)}&iprobe.tech=/no/such/tech.json`, 'BESIDE', 'DRAWN');
  await until((s) => s?.origin.error);
  assert.equal(await page.locator(`${panel} input[aria-label="Technology file"]`).inputValue(), '/no/such/tech.json');

  // ---- currents beside the layout: one press; what is said of the layer data follows the Technology window ------------------------------------
  await open('&mode=iprobe', 'BESIDE', 'DRAWN');
  await page.locator('#iprBeside').waitFor();
  await shot('0-beside');
  await page.locator('#iprBeside button').click();
  await ready();
  assert.equal(await ip((s) => s.origin.source.label), 'oscillator');
  assert.match(await page.locator('#iprLayerData').innerText(), /All metal thicknesses are placeholders[\s\S]*Technology…/);
  await until((s) => s.heat && !s.selected);
  await page.evaluate(() => window.VL3D.tech.set({ layers: Object.fromEntries(window.VL3D.tech.get().layers.filter((l) => l.role === 'metal').map((l) => [l.name, { thicknessUm: l.name === 'M6' ? 2 : 0.3, conductivitySPerM: 5e7 }])) }));
  // the viewer draws the layout again at the entered heights; that is no edit of it, and nothing is out of date
  const drawnAgain = () => until((s) => window.VL3D.tech.isDrawn() && window.__VL3D_STATE.idleRender && !window.__VL3D_RELOAD.state().loading && s?.origin.status === 'ready' && s.model.complete && !s.solving);
  await until((s) => !s.layerFacts().placeholder.length && s.model.complete && !s.solving);
  await drawnAgain();
  assert.deepEqual(await ip((s) => [s.model.outdated ?? false, s.model.rows.size, Boolean(s.heat)]), [false, 9, true]);
  await page.locator('#iprLayerData').waitFor({ state: 'detached' });
  const said = await page.locator(`${panel} .ipr-card`).first().innerText();
  assert.match(said, /Layer data: Technology window/); assert.doesNotMatch(said, /Assumed data|placeholder/);
  // roles are part of it: another index of the layout, asked for by itself
  const wasSession = await ip((s) => s.sessionId);
  await page.evaluate(() => window.VL3D.tech.set({ layers: { M4: { role: 'ignore' } } }));
  await until((s, id) => s?.sessionId && s.sessionId !== id && s.origin.status === 'ready' && s.model.complete && !s.solving, wasSession);
  await drawnAgain();
  assert.equal(await ip((s) => Boolean(s.model.outdated)), false);
  // the same edit while the mode is off is found when it is on again
  await page.evaluate(() => { window.VL3D.modes.deactivate(); window.VL3D.tech.set({ layers: { V4: { role: 'ignore' } } }); });
  for (let k = 0; k < 600 && !(await page.evaluate(() => window.VL3D.tech.isDrawn() && window.__VL3D_STATE.idleRender)); k += 1) await page.waitForTimeout(50);
  await page.evaluate(() => { window.VL3D.modes.activate('iprobe'); });
  await until((s) => s?.origin.status === 'ready' && s.model.complete && !s.solving && !s.model.outdated);
  assert.ok(!bodies.filter((b) => b.session).at(-1).session.tech.layers.some((l) => ['M4', 'V4'].includes(l.name)));
  assert.ok(!bodies.at(-1).session?.tech || !bodies.at(-1).session.tech.layers.some((l) => l.name === 'M4'));
  await page.evaluate(() => window.VL3D.tech.reset());
  await until((s) => s?.layerFacts().placeholder.length === 6 && s.origin.status === 'ready' && s.model.complete && !s.solving);
  await drawnAgain();
  await page.evaluate(() => { window.VL3D.modes.deactivate(); localStorage.clear(); });

  // ---- a layout loaded by its path is served from a copy: the currents beside the original are offered, after a reload of the page, too ----------
  await page.goto(base); await page.waitForFunction(() => window.VL3D?.ready); await page.evaluate(() => window.VL3D.ready);
  await page.locator('#loadLibraryBtn').click();
  await page.locator('#loadSourceKind').selectOption('stream');
  await page.locator('#streamPathInput').fill(made.given);
  await page.locator('#applyLibraryBtn').click();
  for (const again of [false, true]) {
    if (again) await page.reload();
    for (let k = 0; k < 1200 && !(await page.evaluate(() => window.__VL3D_STATE?.cell === 'GIVEN' && window.__VL3D_STATE.idleRender)); k += 1) await page.waitForTimeout(50);
    await page.evaluate(() => window.VL3D.ready.then(() => window.VL3D.modes.activate('iprobe')));
    await page.locator('#iprBeside').waitFor();
  }
  await page.locator('#iprBeside button').click();
  await ready();
  assert.equal(await ip((s) => s.origin.source.path), made.given.replace(/layout\.json$/, 'waveforms'));
  await page.evaluate(() => { window.VL3D.modes.deactivate(); localStorage.clear(); });

  // ---- empty: nothing loaded, the mode works on a default drive -------------------------------------------------
  await open();
  assert.equal(await page.evaluate(() => window.VL3D.extensions.get('iprobe')), undefined, 'lazy: not imported');
  assert.deepEqual(await leftovers(), CLEAN);
  await page.locator('#vl3dModeButton').click();
  await page.locator('.vl3d-modes-item[data-mode="iprobe"]').click();
  await until((s) => s?.machine?.tools);
  assert.match(await page.locator(panel).innerText(), /No simulation loaded[\s\S]*default drive/i);
  assert.equal(await field('cds.lib').inputValue(), made.cdsLib, 'found next to the layout');
  assert.match(await page.locator(panel).innerText(), /Starts Virtuoso[\s\S]*Spectre/);
  assert.equal(await page.locator(dock).count(), 0, 'no table without anything to show');
  await shot('1-empty');
  await page.evaluate(() => window.VL3D.selection.selectNet(window.VL3D.layout.nets().find((n) => n.name === 'outp').key));   // ends at the coil
  await until((s) => s?.selected?.result && !s.solving);
  let state = await ip((s) => ({ drive: s.selected.drive.kind, text: s.selected.drive.text, ohm: s.selected.result.resistanceOhm, ratio: 'limitRatio' in s.selected.result.maps }));
  assert.equal(state.drive, 'coil', JSON.stringify(state));
  assert.equal(state.ratio, false, 'one ampere is a unit, not a load');
  assert.ok(state.ohm > 0.05 && state.ohm < 5, `coil resistance ${state.ohm}`);
  assert.match(await page.locator('#iprDrive').innerText(), /1 A between the ends of TANK.*Not simulated/);
  evidence.defaultDrive = state;
  const amps = page.locator(`${panel} .ipr-drive input`);
  await amps.fill('10'); await amps.press('Enter');
  await until((s) => s.selected.result && !s.solving && 'limitRatio' in s.selected.result.maps);
  await shot('2-default-drive');

  // ---- a source that cannot be used -------------------------------------------------------------------------------
  await choose('Waveforms');
  await field('Waveforms').fill('/no/such/waves');
  await press('Load');
  await until((s) => s.origin.error);
  assert.match(await page.locator(`${panel} .ipr-alert`).innerText(), /could not be used[\s\S]*IPR-E1001/);
  assert.equal((await ip((s) => s.origin.status)), 'empty');
  await choose('Testbench');
  await press('Run simulation');
  assert.match(await page.locator(`${panel} .is-invalid`).innerText(), /Enter the library/, 'the form says what is missing');

  // every line of the viewer's task area, as it changes
  await page.evaluate(() => { window.__tasks = []; window.VL3D.on('tasks:changed', ({ tasks }) => { for (const t of tasks) if (t.source === 'iprobe') window.__tasks.push([t.id, t.state, t.stage, t.stageFraction, t.etaS, t.message, performance.now()]); }); });
  const told = (id) => page.evaluate((name) => window.__tasks.filter((t) => t[0] === name), id);
  const line = (id) => page.evaluate((name) => window.VL3D.ui.tasks.list().find((t) => t.source === 'iprobe' && t.id === name) || null, id);

  // ---- run a testbench: stages, failure with the tool's message, cancel, success ----------------------------------------
  await field('Library').fill('EXAMPLE_TB'); await field('Cell').fill('TB_BROKEN'); await field('Stop time').fill('30n');
  await press('Run simulation');
  await until((s) => s.origin.error);
  assert.match(await page.locator(`${panel} .ipr-alert`).innerText(), /simulation did not finish[\s\S]*undefined model or subcircuit, `nmos_generic'/);
  let task = await line('run');
  assert.equal(task.state, 'failed', 'stays until it is dismissed'); assert.match(task.message, /undefined model or subcircuit/); assert.match(task.title, /EXAMPLE_TB\/TB_BROKEN/);
  await page.locator(`${panel} .ipr-alert summary`).click();
  await shot('3-failed');
  await field('Cell').fill('TB_OSCILLATOR');
  writeFileSync(env.IPROBE_TEST_HOLD, '');                 // these two runs do not end by themselves, however slow the pictures are
  await press('Run simulation');
  await until((s) => s.origin.job?.stage === 'simulate' && s.origin.job.fraction > 0.2);
  await page.locator(`${panel} .ipr-card summary`).click();
  assert.match(await page.locator(`${panel} .ipr-stages`).innerText(), /Netlist[\s\S]*Simulate[\s\S]*%[\s\S]*Find devices and nets/);
  const both = await page.evaluate(() => { const { job } = window.VL3D.extensions.get('iprobe').session.origin; const t = window.VL3D.ui.tasks.list().find((x) => x.id === 'run'); return [t.stage, t.stageFraction, t.state, job.stage, job.fraction, t.stageCount]; });
  assert.deepEqual(both, ['simulate', both[4], 'running', 'simulate', both[4], 4], 'the panel and the task area say the same');
  await shot('4-simulating');
  // cancelled with one click although the numbers change all the time
  await page.evaluate((sel) => { window.__cancel = [...document.querySelectorAll(`${sel} button`)].find((b) => b.textContent === 'Cancel'); }, panel);
  await under(JOB_NEWS, async () => {
    await page.waitForTimeout(150);
    assert.ok(await page.evaluate(() => window.__cancel.isConnected && window.__news > 5), 'the button is not made anew');
    await once(page.locator(`${panel} button`, { hasText: 'Cancel' }));
  });
  await until((s) => s.origin.status === 'empty');
  assert.equal((await told('run')).at(-1)[1], 'cancelled');
  // switched off meanwhile: the run and its line go on, and the mode takes the result up when it is on again
  await press('Run simulation');
  await until((s) => s.origin.job?.stage === 'simulate');
  await page.evaluate(() => { window.VL3D.modes.deactivate(); }); await page.waitForTimeout(700);
  task = await line('run'); assert.equal(task?.state, 'running'); assert.ok(task.cancellable);
  await page.evaluate(() => window.VL3D.modes.activate('iprobe')); await until((s) => s?.origin.status === 'simulating');
  // the same in the task area, while another line changes
  await page.evaluate(() => { window.__other = window.VL3D.ui.tasks.start({ id: 'noise', title: 'Noise' }); });
  await page.locator('.vl3d-task[data-task="noise"]').waitFor();
  await under(`(s) => { (${JOB_NEWS})(s); window.__other.update({ fraction: Math.random(), detail: 'x'.repeat(window.__news % 60) }); }`,
    () => once(page.locator('.vl3d-task[data-source="iprobe"][data-task="run"] .vl3d-task-close')));
  await page.evaluate(() => window.__other.done());
  await until((s) => s.origin.status === 'empty');
  rmSync(env.IPROBE_TEST_HOLD);
  // the viewer's event tells what is so ten times a second; a shorter stage is seen only where the plugin reports it
  await ip((s) => { window.__tasks.length = 0; window.__stages = []; const { tasks } = s; const tell = tasks.changed.bind(tasks); tasks.changed = (id, report) => { if (report) window.__stages.push([id, report.stage]); tell(id, report); }; });
  await press('Run simulation');
  await ready();
  await until((s) => s.heat && !s.selected);                // a new record starts with the overview
  assert.equal(await page.locator(`${dock} [role="tab"][aria-selected="true"]`).innerText(), 'Nets');
  const run = await told('run');
  const order = [...new Set(run.map((t) => t[2]))]; assert.deepEqual(order, ['netlist', 'simulate', 'convert', 'map'].filter((x) => order.includes(x)), 'the stages in their order'); assert.ok(order.includes('netlist') && order.includes('simulate'));
  const moved = run.filter((t) => t[2] === 'simulate' && t[3] != null).map((t) => t[3]); assert.ok(moved.length > 2); assert.deepEqual(moved, [...moved].sort((x, y) => x - y));
  assert.equal(run.at(-1)[1], 'done');
  // the colours are there before they are drawn: the line of the table ends a little later
  for (let k = 0; k < 400 && (await told('nets')).at(-1)?.[1] !== 'done'; k += 1) await page.waitForTimeout(25);
  const nets = await told('nets'); assert.deepEqual([nets[0][2], nets.at(-1)[1], nets.at(-1)[2]], ['nets', 'done', 'draw']);
  const passed = await page.evaluate(() => window.__stages.filter(([id]) => id === 'nets').map(([, stage]) => stage));
  assert.deepEqual([...new Set(['nets', ...passed])], ['nets', 'colour', 'draw'], 'every stage was said, in order');
  assert.deepEqual((await page.evaluate(() => window.VL3D.ui.tasks.list())).filter((t) => t.source === 'iprobe' && t.state === 'running'), [], 'nothing is left running');
  const loaded = await ip((s) => ({ source: s.origin.source, coverage: s.origin.load.coverage, excitation: window.VL3D.excitation.get()?.source, shared: s.shared, total: s.model.total, spots: s.model.hotspots.length }));
  assert.equal(loaded.source.label, 'EXAMPLE_TB/TB_OSCILLATOR');
  assert.ok(loaded.coverage.currentRmsFraction > 0.99);
  await until((s) => s.shared === 'yes');
  assert.equal(await page.evaluate(() => window.VL3D.excitation.get().source), 'simulation');

  // ---- all nets: three numbers, coloured layout, the table ----------------------------------------------------------------------
  const text = await page.locator(panel).innerText();
  assert.match(text, /over a limit[\s\S]*worst share of a limit[\s\S]*current placed/);
  assert.match(text, /14 of 14 nets balance|13 of 13 nets balance/);
  assert.match(await page.locator(`${dock} .ipr-basis`).innerText(), /Layers: .* · devices 19 by name · limits estimated · samples 1\.04 ps · 9 of 9 nets judged/);
  assert.match(await page.locator('#iprPlaceholders').innerText(), /estimated from material and self-heating, not process rules/);
  await page.evaluate(() => window.VL3D.camera.fit());
  await shot('5-all-nets');
  const firstColumn = () => page.locator(`${dock} .vl3d-kit-tr[data-key]:visible`).evaluateAll((rows) => rows.map((r) => r.children[1].textContent.trim()));
  const byWorst = await firstColumn();
  const ranking = await ip((s) => [...s.model.rows.values()].sort((a, b) => (b.worstRatio ?? -1) - (a.worstRatio ?? -1)).map((r) => r.net));
  assert.deepEqual(byWorst.slice(0, 4), ranking.slice(0, 4), 'worst first');
  await page.locator(`${dock} .vl3d-kit-th button[data-key="avg"]:visible`).click();
  const byAvg = await ip((s) => [...s.model.rows.values()].filter((r) => r.ratio?.avg != null).sort((a, b) => b.ratio.avg - a.ratio.avg)[0].net);
  await page.waitForFunction(([sel, net]) => document.querySelector(sel)?.children[1].textContent.trim() === net, [`${dock} .vl3d-kit-tr[data-key]`, byAvg]);
  await page.locator(`${dock} .vl3d-kit-th button[data-key="worst"]:visible`).click();
  await page.locator(`${dock} [role="radio"]`, { hasText: 'Near or over' }).click();
  assert.equal(await page.locator(`${dock} .vl3d-kit-tr[data-key]:visible`).count(), await ip((s) => [...s.model.rows.values()].filter((r) => r.worstRatio >= 0.8).length));
  await page.locator(`${dock} [role="radio"]`, { hasText: /^All$/ }).click();

  // the places named in the picture are those of the metric that is coloured
  for (const [name, id] of [['Peak', 'peak'], ['Average', 'avg'], ['RMS', 'rms']]) {
    await choose(name);
    await until((s, m) => s.heat?.metric === m && s.view.all === s.heat, id);
    await frame();
    const seen = await ip((s) => ({ spots: s.heat.hotspots.map((h) => [h.metric, h.net]), top: s.heat.hotspots[0].ratio, colour: Math.max(...s.heat.maps.limitRatio.filter((v) => v != null)), labels: [...document.querySelectorAll('.vl3d-ext-label')].map((n) => n.textContent) }));
    assert.ok(seen.spots.every(([m]) => m === id) && Math.abs(seen.top - seen.colour) < 1e-3, JSON.stringify([id, seen.top, seen.colour]));
    assert.ok(seen.labels.length && seen.labels.every((t) => /of limit/.test(t)), seen.labels.join('; '));
  }
  // a table without a single judged net is not a pass
  await ip((s) => { window.__model = s.model; s.model = { ...s.model, rows: new Map([...s.model.rows].map(([k, r]) => [k, { ...r, worstRatio: null, verdict: 'none', ratio: {} }])) }; s.notify('table'); });
  assert.match(await page.locator('#iprNone').innerText(), /No net could be judged: no metal with a current has a limit[\s\S]*Review map/);
  assert.equal(await page.locator(`${panel} .ipr-kpi.is-ok`).count(), 0);
  await press('Review map');
  assert.ok(await page.locator(`${panel} .ipr-unmatched`).evaluate((box) => box.open));
  await ip((s) => { s.model = window.__model; s.notify('table'); });
  assert.ok(await page.locator('#iprNone').isHidden());

  // ---- one net: click a row -> selected in the viewer, coloured, in the panel -----------------------------------------------------------
  const before = await page.evaluate(() => window.VL3D.camera.get().target);
  await row('vss').click();
  await solved('vss');
  await frame();
  assert.deepEqual(await page.evaluate(() => window.VL3D.selection.get().netKeys.map((k) => window.VL3D.layout.nets().find((n) => n.key === k).name)), ['vss']);
  assert.notDeepEqual(await page.evaluate(() => window.VL3D.camera.get().target), before, 'flew there');
  assert.equal(await page.evaluate(() => window.VL3D.overlay.shapeLayer().count), await ip((s) => s.selected.result.maps.shapeIndices.length));
  await row('outn').click();
  await solved('outn');
  assert.match(await page.locator(`${panel} .ipr-nethead`).innerText(), /outn/);
  assert.match(await page.locator(`${panel} .ipr-net`).innerText(), /One piece of metal with outp, vdd/);
  const metrics = {};
  for (const [name, id] of [['Average', 'avg'], ['Peak', 'peak'], ['RMS', 'rms']]) {
    await choose(name);
    await until((s, m) => s.metric === m && s.selected.result?.metric === m && !s.solving, id);
    metrics[id] = await ip((s) => ({ top: Math.max(...s.selected.result.maps.densityMaPerUm2), meaning: s.selected.result.arrowMeaning, solve: s.selected.result.timing.solveSeconds }));
  }
  assert.ok(metrics.avg.top < metrics.rms.top && metrics.rms.top < metrics.peak.top, JSON.stringify(metrics));
  assert.equal(metrics.avg.meaning, 'dc'); assert.equal(metrics.rms.meaning, 'in-phase');
  assert.equal(metrics.avg.solve, metrics.rms.solve, 'one solve for every metric');
  await choose('Density');
  await until((s) => s.view.by === 'density');
  assert.match(await page.locator('.vl3d-ext-legend').innerText(), /Density, rms/);
  await choose('% of limit');
  await page.evaluate(() => window.VL3D.camera.flyTo({ bbox: { min: [-60, -90], max: [60, 90] } }, { animate: false }));
  await shot('6-net');

  // the most loaded cuts first; the name keeps its end; every column of the default set is in view
  await page.locator(`${dock} [role="tab"]`, { hasText: 'Via cuts' }).click();
  const shares = await page.locator(`${dock} .vl3d-kit-tr[data-key]:visible`).evaluateAll((rows) => rows.map((r) => parseFloat(r.children[4].textContent)));
  assert.deepEqual(shares, [...shares].sort((a, b) => b - a)); assert.ok(shares[0] > shares.at(-1));
  await page.locator(`${dock} [role="tab"]`, { hasText: 'Nets' }).click();
  const fit = await page.locator(`${dock} .vl3d-kit-body:visible`).evaluate((body) => ({ wide: body.scrollWidth - body.clientWidth, rows: Math.floor(body.clientHeight / 24) }));
  assert.ok(fit.wide <= 0 && fit.rows >= 6, JSON.stringify(fit));
  const heights = [];
  for (let k = 0; k < 2; k += 1) { heights.push(await page.locator(`${dock} .vl3d-kit-body:visible`).evaluate((body) => body.clientHeight)); await page.locator(`${dock} .ipr-taller`).click(); }
  assert.equal(heights[1] - heights[0], 192, 'eight rows more in one click'); assert.equal(await page.locator(`${dock} .vl3d-kit-body:visible`).evaluate((body) => body.clientHeight), heights[0]);

  // segments and cuts of the net, and the read-out of the place under the pointer
  await page.locator(`${dock} [role="tab"]`, { hasText: 'Segments' }).click();
  const segments = await page.locator(`${dock} .vl3d-kit-count:visible`).innerText();
  assert.equal(parseInt(segments, 10), await ip((s) => s.selected.result.runCount));
  await page.locator(`${dock} .vl3d-kit-tr[data-key]:visible`).first().click();
  await until((s) => s.item?.kind === 'run');
  assert.match(await page.locator('#iprItem').innerText(), /wide[\s\S]*Current[\s\S]*Density[\s\S]*mA\/µm²[\s\S]*Limit[\s\S]*Share of limit/);
  await frame();
  await until((s) => s.trace);
  assert.equal(await page.locator(`${panel} .ipr-wave path`).count(), 1);
  await shot('7-segment');
  await page.evaluate(() => window.VL3D.camera.flyTo({ bbox: { min: [-95, 5], max: [95, 195] } }, { animate: false }));
  await frame();
  const spot = await ip((s) => {
    const { THREE } = window.VL3D; const camera = window.VL3D.camera.object(); const rect = document.querySelector('#scene').getBoundingClientRect();
    const coil = s.selected.result.runs.filter((r) => r.layer === 'M6' && r.lengthUm > 10);
    for (const r of coil) {
      const v = window.VL3D.stack.toWorld((r.from[0] + r.to[0]) / 2, (r.from[1] + r.to[1]) / 2, r.zUm, new THREE.Vector3()).project(camera);
      const x = rect.left + ((v.x + 1) * rect.width) / 2; const y = rect.top + ((1 - v.y) * rect.height) / 2;
      if (Math.abs(v.x) < 0.85 && Math.abs(v.y) < 0.8 && document.elementFromPoint(x, y)?.id === 'scene') return { x, y, width: r.widthUm };
    }
    return null;
  });
  assert.ok(spot, 'the coil is on screen');
  {
    await page.mouse.move(spot.x - 4, spot.y); await page.mouse.move(spot.x, spot.y, { steps: 3 });
    await page.waitForFunction(() => [...document.querySelectorAll('.vl3d-ext-label')].some((n) => /M6[\s\S]*mA[\s\S]*of limit/.test(n.textContent)), null, { timeout: 20000 });
    await page.mouse.click(spot.x, spot.y);
    await until((s) => s.item?.kind === 'run' && s.item.item.layer === 'M6');
    evidence.readout = await page.locator('#iprItem').innerText();
  }

  // ---- time: values only while the slider moves, directions when it rests ---------------------------------------------------------------------
  await choose('One instant');
  await until((s) => s.timeIndex === 0 && s.selected.result?.time && !s.solving);
  const colours = () => page.evaluate(() => { const s = window.VL3D.extensions.get('iprobe').session; const v = s.view.net.maps.densityMaPerUm2; return v.reduce((a, b) => a + b, 0); });
  const atZero = await colours();
  const sent = [];
  page.on('request', (request) => { if (/\/net$/.test(new URL(request.url()).pathname) && request.method() === 'POST') sent.push(JSON.parse(request.postData())); });
  await press('+1 step');
  await until((s) => s.timeIndex === 1 && !s.scrubbing);
  assert.notEqual(await colours(), atZero);
  assert.equal(sent[0].valuesOnly, true);
  await press('+1 period');
  await until((s) => s.timeIndex === 1 + s.grid.perPeriod && !s.scrubbing);
  await until((s) => s.selected.result.time?.index === s.timeIndex && !s.solving);
  assert.ok(sent.some((body) => !body.valuesOnly && body.timeS != null), 'arrows of the instant once it rests');
  assert.equal(await ip((s) => s.selected.result.arrowMeaning), 'instant');
  assert.match(await page.locator('#iprItem').innerText(), /at this instant[\s\S]*peak/);
  await page.locator(`${panel} .ipr-scrub input[type="range"]`).focus();
  await page.keyboard.press('ArrowRight');
  await until((s) => s.timeIndex === 2 + s.grid.perPeriod);
  evidence.timings.scrubMs = await ip(async (s) => { const t = []; for (let k = 0; k < 9; k += 1) { s.setTime(20 + 7 * k); while (s.scrubbing || s.timeWanted != null) await new Promise((r) => setTimeout(r, 2)); t.push(s.timings.scrubMs); } return t.sort((a, b) => a - b)[4]; });
  await until((s) => !s.solving && !s.scrubbing);
  await frame();
  await ip(async (s) => { s.setTime(41); while (s.scrubbing || s.timeWanted != null) await new Promise((r) => setTimeout(r, 2)); });
  await page.evaluate(() => new Promise((done) => { requestAnimationFrame(() => requestAnimationFrame(done)); }));
  assert.equal(await page.evaluate(() => window.__VL3D_PERF.frame.path), 'cached', 'a time step redraws the net, not the layout');
  await until((s) => !s.solving && !s.scrubbing);
  await shot('8-instant');
  await choose('Whole window');
  await until((s) => s.timeIndex == null && !s.selected.result?.time && !s.solving);

  // ---- limits come from the engine; a change costs no solve ----------------------------------------------------------------------------------------
  const solveBefore = await ip((s) => s.selected.result.timing.solveSeconds);
  const ratioBefore = await ip((s) => Math.max(...s.selected.result.maps.limitRatio.filter((v) => v != null)));
  const worstBefore = await ip((s) => [...s.model.rows.values()].find((r) => r.net === 'outn').worstRatio);
  await page.evaluate(() => {
    const layers = {};
    for (const l of window.VL3D.tech.get().layers) if (l.role === 'metal') layers[l.name] = { limits: { jRmsMaPerUm2: l.limits.jRmsMaPerUm2 / 4 } };
    window.VL3D.tech.set({ layers });
  });
  await until((s, old) => !s.solving && s.selected.result && Math.max(...s.selected.result.maps.limitRatio.filter((v) => v != null)) > 1.5 * old, ratioBefore);
  await until((s, old) => s.model.complete && [...s.model.rows.values()].find((r) => r.net === 'outn').worstRatio > old, worstBefore);
  assert.equal(await ip((s) => s.selected.result.timing.solveSeconds), solveBefore, 'ratios only');
  assert.ok(await page.locator(`${panel} .ipr-kpi.is-error`).count() >= 1, 'nets over a limit now');
  // far over: a multiple, in the table and in the panel, never a cut-off percentage
  const scale = (by) => page.evaluate((f) => { const layers = {}; for (const l of window.VL3D.tech.get().layers) if (l.role === 'metal') layers[l.name] = { limits: { jRmsMaPerUm2: l.limits.jRmsMaPerUm2 * f } }; window.VL3D.tech.set({ layers }); }, by);
  await scale(1 / 400);
  await page.locator(`${dock} [role="tab"]`, { hasText: 'Nets' }).click();
  await until((s) => Math.max(...[...s.model.rows.values()].map((r) => r.worstRatio || 0)) > 40 && !s.solving);
  await page.waitForFunction((sel) => [...document.querySelectorAll(sel)].some((r) => /\d×/.test(r.textContent)), `${dock} .vl3d-kit-tr[data-key]`);
  assert.match(await page.locator(`${panel} .ipr-kpis`).innerText(), /\d×/);
  const cut = await page.locator(`${dock} .vl3d-kit-tr[data-key]:visible .vl3d-kit-td`).evaluateAll((cells) => cells.filter((c) => /[×%]/.test(c.textContent) && c.scrollWidth > c.clientWidth + 1).map((c) => c.textContent));
  assert.deepEqual(cut, [], 'no share is cut off');
  await shot('9-far-over');
  await scale(400);
  await until((s) => Math.max(...[...s.model.rows.values()].map((r) => r.worstRatio || 0)) < 40 && !s.solving);
  await press('Edit limits');
  const technology = page.locator('[role="dialog"]:visible', { hasText: 'Technology' }).first();
  await technology.waitFor();
  // a thicker metal: the density goes down, and so does the resistance of that branch
  const onM5 = () => ip((s) => { const r = s.selected.result.runs.find((x) => x.layer === 'M5'); return { t: r.thicknessUm, j: r.jMaPerUm2.rms, a: r.rmsA }; });
  const thin = await onM5();
  await technology.locator('.vl3d-kit-tr[data-key="M5"]').click();
  const thickness = technology.locator('[data-field="thicknessUm"] input');
  await thickness.fill(String(2 * thin.t)); await thickness.press('Enter');
  await until((s, t) => !s.solving && s.selected.result && Math.abs(s.selected.result.runs.find((r) => r.layer === 'M5').thicknessUm - 2 * t) < 1e-6, thin.t);
  const thick = await onM5();
  assert.ok(Math.abs(thick.j / thick.a / (thin.j / thin.a) - 0.5) < 1e-3, JSON.stringify([thin, thick]));
  await shot('9-thickness');
  await page.evaluate(() => window.VL3D.tech.set({ layers: { M5: { thicknessUm: null } } }));
  await until((s, t) => !s.solving && Math.abs(s.selected.result.runs.find((r) => r.layer === 'M5').thicknessUm - t) < 1e-6, thin.t);
  await page.keyboard.press('Escape');
  await ip((s) => s.deselect());
  await until((s) => s.heat && !s.selected);
  await page.locator(`${dock} [role="tab"]`, { hasText: 'Nets' }).click();
  await page.evaluate(() => window.VL3D.camera.fit());
  await shot('9-over-limit');

  // ---- export ------------------------------------------------------------------------------------------------------------------------------------------
  for (const [label, check] of [['CSV', /^# OSCILLATOR; layer data .*9 of 9 nets judged\nnet,/], ['JSON', /"schema"/], ['HTML', /^<!DOCTYPE html/]]) {
    await page.locator(`${dock} button[aria-label="Export"]:visible`).click();
    const [download] = await Promise.all([page.waitForEvent('download'), page.locator(`${dock} .vl3d-kit-popover button`, { hasText: label }).click()]);
    const body = readFileSync(await download.path(), 'utf8');
    assert.match(body, check);
    assert.match(download.suggestedFilename(), /^OSCILLATOR-current-density\./);
    if (label === 'HTML') {
      assert.match(body, /outn/);
      const report = await browser.newPage({ viewport: { width: 1200, height: 1500 } });
      await report.setContent(body);
      assert.ok(await report.evaluate(() => document.body.scrollWidth <= window.innerWidth), 'the report fits its page');
      await report.screenshot({ path: join(output, 'report.png') });
      await report.close();
    }
  }

  // ---- the simulated currents drive the other probes -------------------------------------------------------------------------------------------------------
  const coil = await page.evaluate(() => window.VL3D.excitation.get().terminals.filter((t) => t.role === 'through').map((t) => ({ id: t.id, a: t.currentA })));
  assert.deepEqual(coil.map((t) => t.id).sort(), ['TANK @ outn', 'TANK @ outp', 'TANK @ vdd']);
  assert.ok(coil.every((t) => Math.abs(t.a || 0) < 0.03) && Math.max(...coil.map((t) => Math.abs(t.a || 0))) > 0.015, JSON.stringify(coil));

  // ---- a table drawn anew between press and release still takes the click ---------------------------------------------------------------
  const held = await row('bias').boundingBox();
  await page.mouse.move(held.x + 120, held.y + held.height / 2); await page.mouse.down();
  // Either the rows are drawn anew at once (older viewers) or the table holds them until the release: a pause covers both.
  await page.evaluate(() => { const body = document.querySelector('.vl3d-dock[data-mode="iprobe"] .vl3d-kit-body'); body.dispatchEvent(new Event('scroll')); return new Promise((done) => { setTimeout(done, 250); }); });
  await page.mouse.up(); await solved('bias');

  // ---- the pass over the nets: stopped, and taken up again although the panel is told news all the time -------------------------------------
  await ip((s) => { s.stopped = true; s.model = { ...s.model, complete: false }; s.notify('table'); });
  await under(`(s) => { if (s.stopped) s.notify('table'); }`, () => once(page.locator(`${panel} button`, { hasText: /^Continue$/ })));
  await until((s) => !s.stopped && s.model.complete);

  // ---- off and on again ----------------------------------------------------------------------------------------------------------------------------------------
  await row('outn').click(); await solved('outn');
  await page.evaluate(() => window.VL3D.modes.deactivate());
  assert.deepEqual(await leftovers(), CLEAN);
  const idle = asked.length;
  await page.evaluate(() => window.VL3D.modes.activate('iprobe'));
  await ready(); await solved('outn');
  assert.equal(await ip((s) => s.origin.source.label), 'EXAMPLE_TB/TB_OSCILLATOR');
  assert.deepEqual(asked.slice(idle), [], 'nothing changed: shown from memory');

  // ---- the layout file is written again: same shapes -> session reused, moved shape -> new map and results ------------------------------------------------------
  await choose('Peak'); await until((s) => s.selected.result?.metric === 'peak' && !s.solving);
  await choose('One instant'); await until((s) => s.selected.result?.time && !s.solving);
  await ip((s) => s.setTime(33)); await until((s) => s.selected.result?.time?.index === 33 && !s.solving);
  const session = await ip((s) => s.sessionId);
  await page.evaluate(() => { window.__seen = []; window.VL3D.on('layout:reloaded', (e) => window.__seen.push(e.changed)); });
  const original = readFileSync(layoutFile, 'utf8');
  await page.waitForTimeout(700); await until((s) => !s.solving && !s.scrubbing);   // the slider has settled
  const before2 = asked.length;
  writeFileSync(layoutFile, `${original}\n`);
  await page.waitForFunction(() => window.__seen.length === 1, null, { timeout: 60000 });
  await ready(); await solved('outn');
  assert.deepEqual(asked.slice(before2), [], `the same shapes: nothing is asked ${JSON.stringify(await ip((s) => ({ kept: s.kept, tech: s.netTech === s.techNow(), ours: s.ours, seen: s.seen })))}`);
  state = await ip((s) => ({ id: s.sessionId, reused: s.reused, metric: s.metric, time: s.timeIndex, label: s.origin.source.label }));
  assert.deepEqual(state, { id: session, reused: true, metric: 'peak', time: 33, label: 'EXAMPLE_TB/TB_OSCILLATOR' });
  const changed = JSON.parse(original);
  const tail = changed.shapes.find((s) => s.layer === 'M2' && s.bbox.min[0] === -2 && s.bbox.max[0] === 2 && s.bbox.min[1] === -100);
  for (const p of tail.points) p[0] /= 2;
  tail.bbox.min[0] = -1; tail.bbox.max[0] = 1;
  const oldTail = await ip((s) => [...s.model.rows.values()].find((r) => r.net === 'tail').run.ratio);
  await choose('Whole window'); await until((s) => s.timeIndex == null && !s.solving && !s.selected.result.time);
  let mark = asked.length;
  writeFileSync(layoutFile, JSON.stringify(changed));
  await page.waitForFunction(() => window.__seen.length === 2, null, { timeout: 60000 });
  await ready(); await solved('outn');
  // the net on show first and alone; the table says that it is old and waits
  state = await ip((s) => ({ outdated: s.model.outdated, reused: s.reused, metric: s.metric, tail: [...s.model.rows.values()].find((r) => r.net === 'tail').run.ratio }));
  assert.deepEqual(state, { outdated: true, reused: false, metric: 'peak', tail: oldTail });
  assert.ok(!asked.slice(mark).some((r) => ['overview', 'heatmap', 'excitation'].includes(r)), asked.slice(mark).join());
  assert.match(await page.locator('.ipr-outdated:visible').innerText(), /edited after these 9 nets[\s\S]*up to date/);
  await page.locator(`${dock} [role="tab"]`, { hasText: 'Nets' }).click();
  await shot('10-outdated');
  // a net the edit reaches: its row becomes right, the table stays marked
  mark = asked.length;
  await row('tail').click(); await solved('tail');
  assert.deepEqual(asked.slice(mark).filter((r) => r !== 'trace'), ['net'], 'the layout indexed, the currents placed and the net solved in one request');
  const newTail = await ip((s) => [...s.model.rows.values()].find((r) => r.net === 'tail').run.ratio);
  assert.ok(newTail > 1.7 * oldTail && await ip((s) => s.model.outdated));
  // off while the file changes again: nothing is asked until the mode is back, and then only for the net
  await page.evaluate(() => window.VL3D.modes.deactivate());
  mark = asked.length;
  const far = JSON.parse(JSON.stringify(changed));
  far.shapes.push({ ...far.shapes.find((s) => s.layer === 'M1' && s.type === 'box'), net: '', bbox: { min: [900, 900], max: [901, 901] }, points: [[900, 900], [901, 900], [901, 901], [900, 901]] });
  writeFileSync(layoutFile, JSON.stringify(far));
  await page.waitForFunction(() => window.__seen.length === 3, null, { timeout: 60000 });
  await page.waitForTimeout(800);
  assert.deepEqual(asked.slice(mark), [], 'the mode is off');
  await page.evaluate(() => window.VL3D.modes.activate('iprobe')); await ready(); await solved('tail');
  assert.equal(await ip((s) => s.kept), true, 'far from the net: its result is kept');
  assert.deepEqual(asked.slice(mark), []);
  await under(`(s) => { if (s.model.outdated) s.notify('table'); }`, () => once(page.locator(`${panel} button`, { hasText: /^Update$/ })));
  await until((s) => !s.model.outdated && s.model.complete && !s.updating);
  assert.ok(await ip((s) => s.model.recalled >= s.model.total - 1), 'unchanged nets are not solved again');
  state = await ip((s) => ({ other: s.sessionId, metric: s.metric, tail: [...s.model.rows.values()].find((r) => r.net === 'tail').run.ratio }));
  assert.notEqual(state.other, session); assert.equal(state.metric, 'peak'); assert.equal(state.tail, newTail);
  assert.ok(state.tail > 1.7 * oldTail, `the narrowed wire carries ${state.tail} instead of ${oldTail}`);
  evidence.reload = { tail: [oldTail, state.tail] };

  // ---- a record whose names differ: partial map, then a map file -------------------------------------------------------------------------------------------------------
  await open(`&mode=iprobe&iprobe.waveforms=${encodeURIComponent(made.renamed)}&iprobe.metric=avg`);
  await ready();
  assert.equal(await ip((s) => s.metric), 'avg');
  assert.ok(await ip((s) => s.origin.load.coverage.instancesMatched < s.origin.load.coverage.instances));
  await page.locator(`${panel} .ipr-unmatched summary`).click();
  assert.match(await page.locator(`${panel} .ipr-list`).innerText(), /CORE\/Q17[\s\S]*no layout instance/);
  await shot('10-partial-map');
  await page.locator(`${panel} input[aria-label^="Map file"]`).fill(made.map);
  await page.locator(`${panel} .ipr-unmatched button`, { hasText: 'Apply' }).click();
  await until((s) => s.origin.status === 'ready' && s.origin.load.coverage.instancesMatched === s.origin.load.coverage.instances);
  await ready();

  // ---- an export that names nets by pin figures only, the coil a plain module --------------------------------------------------------------------
  await open('&mode=iprobe', 'PINNED');
  await until((s) => s?.machine?.tools);
  const pick = (name) => page.evaluate((n) => window.VL3D.selection.selectNet(window.VL3D.layout.nets().find((x) => x.name === n).key, { fly: false }), name);
  const driven = async (name) => { await until((s, n) => s.selected?.net === n && !s.solving && (s.selected.result || s.selected.error || s.selected.drive?.needPicks), name); return ip((s) => ({ kind: s.selected.drive?.kind, text: s.selected.drive?.text, ok: Boolean(s.selected.result), error: s.selected.error?.message })); };
  await pick('outn');
  state = await driven('outn');
  assert.ok(state.ok && ['coil', 'pins'].includes(state.kind), JSON.stringify(state));
  await page.evaluate(() => window.VL3D.selection.selectInstance('OSCILLATOR/TANK'));
  await until((s) => s.selected && s.selected.net !== 'outn' && s.selected.result && !s.solving);
  assert.equal(await ip((s) => s.selected.drive.kind), 'coil', 'a selected coil is driven at its ends');
  await page.evaluate(() => window.VL3D.selection.clear());
  await ip((s) => s.deselect());
  await page.evaluate(() => window.VL3D.selection.selectInstance('OSCILLATOR/GM'));
  await until((s) => /module is selected/.test(s.hint || ''));
  assert.match(await page.locator(`${panel} .ipr-netbody`).innerText(), /choose one, or click its metal/);
  await page.evaluate(() => window.VL3D.selection.clear());
  await ip((s, path) => { s.open({ kind: 'file', path }); }, made.waves);
  await ready();
  // chosen in the viewer by its pin figure, with a search, on the Segments tab; then the wire of that net is changed
  await page.locator(`${dock} input[type="search"]:visible`).fill('outn');
  await pick('vss'); await solved('vss');
  await page.locator(`${dock} [role="tab"]`, { hasText: 'Segments' }).click();
  await page.locator(`${dock} input[type="search"]:visible`).fill('M1');
  const pinned = join(work, 'data', 'PINNED.json');
  const other = JSON.parse(readFileSync(pinned, 'utf8'));
  const strap = other.shapes.find((s) => s.layer === 'M1' && s.bbox.min[0] === -30 && s.bbox.max[0] === 60);
  for (const p of strap.points) if (p[1] === -126) p[1] = -123;
  strap.bbox.min[1] = -123;
  other.shapes.unshift(other.shapes.pop());
  await page.evaluate(() => { window.__again = 0; window.VL3D.on('layout:reloaded', () => { window.__again += 1; }); });
  writeFileSync(pinned, JSON.stringify(other));
  await page.waitForFunction(() => window.__again === 1, null, { timeout: 60000 });
  await ready();
  await page.waitForTimeout(1500);                         // late echoes of the viewer's own selection
  state = await ip((s) => ({ net: s.selected?.net, ok: Boolean(s.selected?.result), error: s.selected?.error?.message || null, tab: s.tab, reused: s.reused, outdated: s.model.outdated, kept: s.kept }));
  assert.deepEqual(state, { net: 'vss', ok: true, error: null, tab: 'segments', reused: false, outdated: true, kept: false }, 'solved again by itself');
  assert.equal(await page.locator(`${dock} input[type="search"]:visible`).inputValue(), 'M1');
  await page.locator(`${dock} [role="tab"]`, { hasText: 'Nets' }).click();
  assert.equal(await page.locator(`${dock} input[type="search"]:visible`).inputValue(), 'outn');
  await page.locator(`${dock} input[type="search"]:visible`).fill('');
  await under(`(s) => { if (s.model.outdated) s.notify('table'); }`, () => once(page.locator(`${dock} button`, { hasText: /^Update$/ })));
  await until((s) => !s.model.outdated && s.model.complete && !s.updating && s.shared === 'yes');
  assert.equal(await ip((s) => s.model.recalled), await ip((s) => s.model.total - 1), 'the others look the same, this one was just solved');
  // where the coil current enters: the two ports of the winding, as the viewer names them
  const ports = await page.evaluate(async () => {
    const [w] = (await window.VL3D.passives.list()).flatMap((p) => p.windings);
    const through = window.VL3D.excitation.get().terminals.filter((t) => t.measuredAt);
    return { ports: w.ports.map((p) => [p.at.x, p.at.y]).sort(), given: through.map((t) => [t.at.x, t.at.y]).sort(), signs: through.map((t) => Math.sign(t.currentA)).sort() };
  });
  assert.deepEqual(ports.given, ports.ports); assert.deepEqual(ports.signs, [-1, 1]);

  // ---- an edited conductivity moves the current between parallel layers -----------------------------------------------------------------------------
  const upper = () => ip((s) => Math.max(...s.selected.result.runs.filter((r) => r.layer === 'M2' && r.widthUm === 4).map((r) => r.rmsA)));
  await row('vss').click(); await solved('vss');
  const balanced = await upper();
  await page.evaluate(() => window.VL3D.tech.set({ layers: { M2: { conductivitySPerM: 5e6 } } }));
  await until((s, old) => !s.solving && Math.max(...s.selected.result.runs.filter((r) => r.layer === 'M2' && r.widthUm === 4).map((r) => r.rmsA)) < 0.5 * old, balanced);
  await page.evaluate(() => window.VL3D.tech.reset());
  await until((s, old) => !s.solving && Math.abs(Math.max(...s.selected.result.runs.filter((r) => r.layer === 'M2' && r.widthUm === 4).map((r) => r.rmsA)) / old - 1) < 1e-6, balanced);
  await ready();

  // ---- the backend forgets the layout (restarted, or too many newer ones): the next request opens it again --------------------------------
  const lost = await ip((s) => s.sessionId);
  await page.evaluate((id) => window.VL3D.extensions.get('iprobe').session.api.backend.fetch(`/session/${id}`, { method: 'DELETE' }), lost);
  await row('outn').click(); await solved('outn');
  assert.notEqual(await ip((s) => s.sessionId), lost);
  errors.splice(0, errors.length, ...errors.filter((text) => !/status of 404/.test(text)));
  await row('vss').click(); await solved('vss');

  // ---- light theme and a narrow window; keyboard ----------------------------------------------------------------------------------------------------------------------------
  await theme('light');
  await choose('RMS');
  await page.locator(`${dock} .vl3d-kit-body`).first().focus();
  await page.keyboard.press('ArrowDown'); await page.keyboard.press('ArrowDown');
  await until((s) => s.selected?.result && !s.solving);
  await shot('11-light');
  await page.setViewportSize({ width: 1100, height: 760 });
  await shot('12-narrow');
  assert.deepEqual(errors, []);
  evidence.timings = { ...evidence.timings, ...(await ip((s) => s.timings)) };
  writeFileSync(join(output, 'evidence.json'), `${JSON.stringify(evidence, null, 1)}\n`);
  console.log(JSON.stringify(evidence));
  console.log('Iprobe browser test passed');
} catch (error) {
  if (page) { await page.screenshot({ path: join(output, 'failure.png') }).catch(() => {}); console.error((await page.locator(panel).innerText().catch(() => '')).slice(0, 2500)); }
  console.error(log.split('\n').slice(-12).join('\n'));
  throw error;
} finally {
  await browser?.close();
  server.kill('SIGTERM');
  await new Promise((done) => { if (server.exitCode !== null) done(); else { server.once('exit', done); setTimeout(done, 4000); } });
  rmSync(work, { recursive: true, force: true });
}
