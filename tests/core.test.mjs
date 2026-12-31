// Rules of the Iprobe panel without a browser: source states, requests, results -> rows and colours, drive, resume.
import assert from 'node:assert/strict';
import test from 'node:test';

const source = await import('../web/core/source.js');
const req = await import('../web/core/requests.js');
const res = await import('../web/core/results.js');
const drive = await import('../web/core/drive.js');
const resume = await import('../web/core/resume.js');
const past = await import('../web/core/history.js');
const steps = await import('../web/core/stages.js');
const { Tasks } = await import('../web/tasks.js');
const { Jobs } = await import('../web/jobs.js');

const run = (state, ...events) => events.reduce(source.step, state);
const LOAD = {
  coverage: { currentRmsFraction: 0.97, instancesMatched: 8, instances: 9, netsMatched: 5, nets: 6 }, kirchhoff: { nets: 6, netsOver5Percent: 0, weightedResidual: 2e-6, worst: [] },
  waveforms: { terminals: 30, ports: 4, time: { count: 256, t0S: 4e-8, t1S: 4.0796875e-8, dtS: 3.125e-12 }, window: { mode: 'periods', f0Hz: 5e9 } },
  map: { unmatched: { schematic: [{ instance: 'GM/M3', rmsA: 1e-3, reason: 'no layout instance is named like it' }], terminals: [{ instance: 'GM/M1', net: 'vss', rmsA: 1e-9, reason: 'bulk' }],
    nets: [{ net: 'L0/x', reason: 'internal' }], layout: [], counts: { schematic: 1, terminals: 1, nets: 1, layout: 0 } } },
};

test('source: loading, simulating, and a failure that keeps what was loaded', () => {
  const file = { kind: 'file', path: '/runs/a/waves' };
  let s = run(source.EMPTY, { type: 'open', source: file });
  assert.equal(s.status, 'loading'); assert.ok(source.busy(s));
  s = run(s, { type: 'loaded', load: LOAD });
  assert.equal(s.status, 'ready'); assert.equal(s.source, file); assert.equal(s.load, LOAD);
  // a simulation that fails, or is cancelled, returns to the record on show
  let t = run(s, { type: 'simulate', source: { kind: 'testbench' } }, { type: 'progress', job: { jobId: 'j', state: 'running' } });
  assert.equal(t.job.jobId, 'j'); assert.ok(source.busy(t));
  t = run(t, { type: 'failed', error: { code: 'IPR-E4100', message: 'undefined model', detail: 'exit code 1', log: ['ERROR'] } });
  assert.equal(t.status, 'ready'); assert.equal(t.load, LOAD);
  assert.deepEqual(t.error, { code: 'IPR-E4100', message: 'undefined model', detail: 'exit code 1', log: ['ERROR'], what: 'simulating' });
  assert.equal(run(t, { type: 'dismiss' }).error, null);
  assert.equal(run(s, { type: 'simulate', source: {} }, { type: 'cancelled' }).load, LOAD);
  t = run(source.EMPTY, { type: 'open', source: file }, { type: 'failed', error: { message: 'no header' } });
  assert.equal(t.status, 'empty'); assert.equal(t.error.what, 'loading');
  assert.equal(run(t, { type: 'open', source: file }).error, null);
  assert.equal(run(s, { type: 'clear' }), source.EMPTY);
  assert.equal(run(s, { type: 'progress', job: {} }), s, 'late progress of another job changes nothing');
});

test('source: what the card says', () => {
  assert.equal(source.sourceTitle({ path: '/runs/osc_tt/waves' }), 'osc_tt/waves');
  assert.equal(source.sourceTitle({ path: '/runs/osc.npz' }), 'osc.npz');
  assert.equal(source.sourceTitle({ path: '/x', label: 'LIB/TB' }), 'LIB/TB');
  const w = source.describeWindow(LOAD);
  assert.deepEqual([w.periods, w.f0Hz, w.devices, w.terminals, w.settled], [4, 5e9, 9, 30, true]);
  assert.equal(source.describeWindow({ waveforms: { time: { t0S: 0, t1S: 1e-9 }, window: { mode: 'tail', note: 'NOT settled' } } }).settled, false);
  const c = source.describeCoverage(LOAD);
  assert.deepEqual([c.share, c.level, c.total, c.devices, c.nets], [0.97, 'warn', 3, [8, 9], [5, 6]]);
  assert.deepEqual(c.rows.map((r) => [r.kind, r.name]), [['device', 'GM/M3'], ['contact', 'GM/M1 : vss'], ['net', 'L0/x']]);
  assert.equal(source.describeCoverage({ coverage: { currentRmsFraction: 0.5 } }).level, 'error');
  assert.equal(source.describeCoverage({ coverage: { currentRmsFraction: 0.9999 }, map: { unmatched: { counts: { terminals: 9 } } } }).level, 'ok', 'bulk contacts are no reason to worry');
  assert.deepEqual(source.describeBalance(LOAD).ok, true);
  assert.deepEqual(source.describeBalance({ kirchhoff: { nets: 3, netsOver5Percent: 1, worst: [{ net: 'a', residual: 0.4 }, { net: 'b', residual: 1e-6 }] } }).worst, ['a']);
});

test('requests: the form is checked and only filled fields are sent', () => {
  const form = { ...req.FORM, library: ' LIB ', cell: 'TB', cdsLib: '/w/cds.lib', stop: '20n', dut: '', accurate: true };
  assert.equal(req.formProblem(form), null);
  assert.deepEqual(req.simRequest(form, { sessionId: 's', tech: { layers: [] }, map: { path: '/m.json' } }),
    { tb: 'LIB/TB', cdsLib: '/w/cds.lib', stop: '20n', periods: 10, accurate: true, sessionId: 's', tech: { layers: [] }, map: '/m.json' });
  assert.equal(req.simRequest({ ...form, view: 'maestro', stop: '1.5 µs' }).stop, '1.5 us');
  assert.equal(req.simRequest({ ...form, view: 'maestro' }).tb, 'LIB/TB/maestro');
  assert.deepEqual(req.simRequest({ ...req.FORM, kind: 'netlist', netlist: '/w/tb.scs', result: '/w/r.raw', dut: 'X0', library: 'LIB' }), { netlist: '/w/tb.scs', result: '/w/r.raw', dut: 'X0', stop: '50n', periods: 10 });
  for (const [patch, field] of [[{ library: '' }, 'library'], [{ cell: ' ' }, 'cell'], [{ cdsLib: '' }, 'cdsLib'], [{ cdsLib: 'cds.lib' }, 'cdsLib'], [{ stop: 'long' }, 'stop'], [{ stop: '0n' }, 'stop'], [{ periods: 0 }, 'periods'],
    [{ kind: 'netlist' }, 'netlist'], [{ kind: 'netlist', netlist: '/a', result: 'r' }, 'result'], [{ kind: 'file' }, 'waveforms'], [{ kind: 'file', waveforms: 'waves' }, 'waveforms']]) assert.equal(req.formProblem({ ...form, ...patch }).field, field);
  assert.equal(req.formProblem({ ...form, kind: 'file', waveforms: '~/waves' }), null);
  assert.deepEqual(req.loadRequest(' /w ', { sessionId: 's', map: { lvs: '/a.ixf' } }), { waveforms: '/w', sessionId: 's', lvs: ['/a.ixf'] });
  assert.deepEqual(req.loadRequest('/w', { sessionId: 's', map: { document: { nets: {} } } }).map, { nets: {} });
  assert.deepEqual([req.mapSource('/a/x.IXF'), req.mapSource('/a/m.txt'), req.mapSource(' ')], [{ lvs: '/a/x.IXF' }, { path: '/a/m.txt' }, null]);
  assert.deepEqual(req.netRequest({ net: 'a' }, { sessionId: 's', metric: 'rms', tech: null, timeS: 0, valuesOnly: true }), { sessionId: 's', metric: 'rms', tech: null, net: 'a', timeS: 0, valuesOnly: true });
  assert.deepEqual(req.netRequest({ indices: [1] }, { sessionId: 's', metric: 'avg' }).indices, [1]);
});

test('requests: limits come from the technology table; placeholders are counted', () => {
  const table = { thickThresholdUm: 1, dielectrics: [1, 2], layers: [
    { name: 'M1', role: 'metal', material: 'Cu', thickClass: 'thin', limitsSource: 'user', limits: { jAvgMaPerUm2: 12, jRmsMaPerUm2: 30 }, sources: { jAvgMaPerUm2: 'user', jRmsMaPerUm2: 'default' }, zTopUm: 1 },
    { name: 'V1', role: 'via', limitsSource: 'default', limits: { iAvgMaPerCut: 0.2, iRmsMaPerCut: 0.4, iPeakMaPerCut: undefined }, sources: { iAvgMaPerCut: 'default', iRmsMaPerCut: 'default' } },
    { name: 'NW', role: 'other', limits: {}, sources: {} }] };
  assert.deepEqual(req.techLimits(table), { schema: 'vl3d.tech.v1', thickThresholdUm: 1, layers: [
    { name: 'M1', limits: { jAvgMaPerUm2: 12, jRmsMaPerUm2: 30 }, limitsSource: 'user', material: 'Cu', thickClass: 'thin' }, { name: 'V1', limits: { iAvgMaPerCut: 0.2, iRmsMaPerCut: 0.4 }, limitsSource: 'default' }] });
  assert.equal(req.techLimits(null), null);
  assert.deepEqual(req.placeholders(table), { count: 3, layers: ['M1', 'V1'] });
  assert.deepEqual(req.placeholders(table, ['m1']), { count: 1, layers: ['M1'] });
});

const NETS = { key: 'k', total: 3, done: 0, complete: false, rows: [], nets: [
  { unit: 1, net: 'out', block: '', shapes: 9, schematicNets: ['out', 'outb'] }, { unit: 2, net: 'A/B/n1', block: 'A/B', shapes: 2, schematicNets: ['A/B/n1'] }, { unit: 3, net: 'vss', block: '', shapes: 50, schematicNets: ['vss'] }] };
const done = (unit, ratio, more = {}) => ({ unit, state: 'done', ratio: { avg: ratio / 2, rms: ratio, peak: ratio / 5 }, worstRatio: ratio, worstMetric: 'rms', margin: 1 - ratio, verdict: res.verdict(ratio), over: ratio > 1 ? 2 : 0,
  maxA: { rms: 1e-3 }, jMax: { rms: 5 }, run: { type: 'run', layer: 'M1', widthUm: 0.09, ratio: ratio / 3 }, cut: { type: 'via', layer: 'V10', cuts: 1, ratio }, ...more });

test('table: rows arrive bit by bit, headline and filters follow', () => {
  let m = res.mergeOverview(res.emptyModel(), NETS);
  assert.deepEqual([m.rows.size, res.headline(m).worst, res.netRows(m)[0].verdict], [3, null, 'pending']);
  m = res.mergeOverview(m, { key: 'k', total: 3, done: 1, complete: false, rows: [done(2, 0.85)] });
  assert.equal(m.rows.get(2).net, 'A/B/n1', 'the name of the first answer stays');
  m = res.mergeOverview(m, { key: 'k', total: 3, done: 3, complete: true, hotspots: [{ net: 'vss' }], rows: [done(3, 1.4), { unit: 1, state: 'done', ratio: {}, worstRatio: null, verdict: 'none', run: null, cut: null }] });
  const h = res.headline(m);
  assert.deepEqual([h.over, h.near, h.worst, h.worstNet.net, h.judged, h.complete], [1, 1, 1.4, 'vss', 2, true]);
  assert.deepEqual(res.netRows(m, { verdict: 'over' }).map((r) => r.net), ['vss']);
  assert.deepEqual(res.netRows(m, { verdict: 'near' }).map((r) => r.net), ['A/B/n1', 'vss']);
  assert.deepEqual(res.netRows(m, { layer: 'V10' }).map((r) => r.net), ['A/B/n1', 'vss']);
  const [out, n1] = res.netRows(m);
  assert.deepEqual([out.status, out.worst, out.aliases, out.block], ['No limit', null, 'outb', '(top level)']);
  assert.deepEqual([n1.status, n1.block, n1.segment, n1.cuts, n1.layer], ['Near', 'A/B', 'M1 · 0.0900 µm', 'V10 · 1 cut', 'V10']);
  assert.deepEqual(res.worstLayers(m), ['M1', 'V10']);
  // new limits: the whole list again, nothing of the old verdicts stays
  m = res.mergeOverview(m, { ...NETS, done: 1, rows: [done(3, 0.2)] });
  assert.deepEqual([res.headline(m).over, m.rows.get(2).state], [0, 'pending']);
  assert.deepEqual([0.79, 0.8, 1, 1.0001, null].map(res.verdict), ['ok', 'near', 'near', 'over', 'none']);
});

test('names: a net of the viewer or the schematic finds its row', () => {
  const m = res.mergeOverview(res.emptyModel(), NETS);
  assert.deepEqual([res.rowNamed(m, 'OUT').unit, res.rowNamed(m, 'outb').unit, res.rowNamed(m, 'n1')], [1, 1, null]);
});

test('requests: values the backend cannot know go along, edited or assumed; profile values do not', () => {
  const layer = (name, source, more = {}) => ({ name, conductivitySPerM: 5e7, material: 'Cu', sources: { conductivitySPerM: source, material: 'profile' }, ...more });
  assert.equal(req.electricalValues({ layers: [layer('M1', 'profile')] }), null);
  assert.deepEqual(req.electricalValues({ layers: [layer('M1', 'profile'), layer('M2', 'user')] }).layers.map((l) => [l.name, l.conductivitySPerM, l.sources.conductivitySPerM]), [['M2', 5e7, 'user']]);
  assert.equal(req.electricalValues(null), null);
  const wide = req.electricalValues({ layers: [{ name: 'M1', rhoVsWidth: [[0.1, 0.03], [1, 0.02]], sources: { rhoVsWidth: 'user' } }] });
  assert.deepEqual(wide.layers, [{ name: 'M1', rhoVsWidth: [[0.1, 0.03], [1, 0.02]], sources: { rhoVsWidth: 'user' } }], 'resistance over the line width, too');
});

test('names: a local net of the table is found in the viewer', () => {
  const nets = [{ key: 'T::out', name: 'OUT', scope: 'T' }, { key: 'T/B0::a', name: 'a', scope: 'T/B0' }, { key: 'T/B1::a', name: 'a', scope: 'T/B1' }];
  assert.deepEqual([res.viewerNet(nets, 'out'), res.viewerNet(nets, 'B1/a'), res.viewerNet(nets, 'T/B0/a'), res.viewerNet(nets, 'B7/a'), res.viewerNet(nets, 'b')], ['T::out', 'T/B1::a', 'T/B0::a', null, null]);
});

const RESULT = { metric: 'rms', runCount: 2,
  runs: [{ run: 4, layer: 'M6', kind: 'wire', widthUm: 8, lengthUm: 100, from: [0, 0], to: [100, 0], at: { x: 50, y: 0, zUm: 9 }, avgA: -1e-3, rmsA: 0.02, peakA: 0.03, jMaPerUm2: { avg: 0.04, rms: 0.83, peak: 1.2 }, ratio: { avg: 0.004, rms: 0.083, peak: null }, crowding: 1.6 },
    { run: 7, layer: 'M6', kind: 'wire', widthUm: 2, lengthUm: 70, from: [100, 0], to: [150, 50], at: { x: 125, y: 25, zUm: 9 }, avgA: 0, rmsA: 0.02, peakA: 0.03, jMaPerUm2: { avg: 0, rms: 3.3, peak: 5 }, ratio: { avg: 0, rms: 1.33, peak: 0.1 }, crowding: null }],
  vias: [{ cut: 0, layer: 'V5', cuts: 4, currentA: 4e-3, perCutMa: 1, limitMaPerCut: 2, ratio: 0.5, avgA: -1e-4, rmsA: 4e-3, peakA: 6e-3, at: { x: 100, y: 0, zUm: 6 }, shapeIndices: [31, 32] },
    { cut: 3, layer: 'V5', cuts: 1, currentA: 1e-3, perCutMa: 1, limitMaPerCut: null, ratio: null, avgA: 0, rmsA: 1e-3, peakA: 1e-3, at: { x: 0, y: 0, zUm: 6 }, shapeIndices: [40] }] };

test('one net: rows, the place under the pointer, the read-out', () => {
  const [a, b] = res.segmentRows(RESULT, 'rms');
  assert.deepEqual([a.id, a.density, a.status, b.status, b.share], ['s4', 0.83, 'OK', 'Over', 1.33]);
  assert.equal(res.segmentRows(RESULT, 'peak')[0].status, 'No limit');
  const [c, d] = res.cutRows(RESULT);
  assert.deepEqual([c.id, c.perCut, c.limit, c.avgA, d.limit, d.status], ['c0', 1e-3, 2e-3, 1e-4, null, 'No limit']);
  assert.equal(res.itemAt(RESULT, 'm6', { x: 40, y: 3 }).item.run, 4);
  assert.equal(res.itemAt(RESULT, 'M6', { x: 125, y: 25.5 }).item.run, 7, 'a slanted wire, not the box around it');
  assert.equal(res.itemAt(RESULT, 'M6', { x: 60, y: 60 }), null);
  assert.equal(res.itemAt(RESULT, 'V5', { x: 60, y: 0 }, 40).item.cut, 3, 'the drawn cut decides');
  assert.equal(res.itemAt(RESULT, 'V5', { x: 99, y: 0 }).item.cut, 0);
  assert.equal(res.itemAt(RESULT, 'M1', { x: 0, y: 0 }), null);
  assert.deepEqual([res.worstItems(RESULT, 'rms').run.item.run, res.worstItems(RESULT, 'rms').cut.item.cut], [7, 0], 'never a mix of shares and currents');
  assert.deepEqual(res.worstItems({ runs: [{ rmsA: 1, jMaPerUm2: { rms: 2 } }], vias: [{ currentA: 1e-12, perCutMa: 1e-9 }] }, 'rms').cut, null, 'noise is no current');
  assert.deepEqual(res.worstItems({ runs: [], vias: [] }, 'avg'), { run: null, cut: null });
  let r = res.readout('run', RESULT.runs[0], 'rms');
  assert.equal(r.title, 'M6 · 8.00 µm wide');
  assert.deepEqual(r.rows.slice(0, 4), [['Current', '20.0 mA rms'], ['Density', '0.830 mA/µm²'], ['Limit', '10.0 mA/µm²'], ['Share of limit', '8.3 %']]);
  assert.ok(r.rows.some(([k]) => k === 'Local crowding'));
  r = res.readout('run', RESULT.runs[0], 'peak');
  assert.deepEqual([r.ratio, r.rows[2][1], r.rows[3][1]], [null, 'not set', 'no limit']);
  assert.equal(res.readout('run', RESULT.runs[0], 'avg').rows[0][1], '-1.00 mA average', 'the sign of a dc current is kept');
  assert.deepEqual(res.readout('cut', RESULT.vias[0], 'rms').rows, [['Current', '4.00 mA rms'], ['Per cut', '1.00 mA'], ['Limit per cut', '2.00 mA'], ['Share of limit', '50 %']]);
  assert.deepEqual([res.share(1.436), res.share(0.0042), res.share(23.1), res.ampere(2.5e-7), res.ampere(0)], ['144 %', '0.4 %', '23.1×', '250 nA', '0 A']);
});

test('one instant: its own current, compared with the peak limit', () => {
  const result = { time: { index: 3 }, runs: [{ widthUm: 2, thicknessUm: 0.5, currentA: 5e-3, avgA: 0, jMaPerUm2: { peak: 10 }, ratio: { peak: 0.1 } }, { widthUm: 1, thicknessUm: null, currentA: 1e-3, jMaPerUm2: {}, ratio: {} }], vias: [] };
  const [a, b] = res.withInstant(result).runs;
  assert.deepEqual([a.jMaPerUm2.now, a.ratio.now, b.jMaPerUm2.now, b.ratio.now], [5, 0.05, null, null]);
  assert.deepEqual(res.readout('run', { ...a, layer: 'M1', lengthUm: 4 }, 'now').rows.slice(0, 4), [['Current', '5.00 mA at this instant'], ['Density', '5.00 mA/µm²'], ['Limit', '100 mA/µm² peak'], ['Share of limit', '5.0 %']]);
  assert.equal(res.withInstant(RESULT), RESULT);
});

test('colours: a hard step above the limit, one neutral colour without a limit, a fixed density scale', () => {
  const colors = Int32Array.from({ length: 11 }, (_, i) => i);
  const maps = { shapeIndices: [5, 6, 7, 8], limitRatio: [0, 0.999, 1.01, null], densityMaPerUm2: [0, 0.01, 1, 10] };
  let p = res.paintValues(maps, 'limit', { colors, none: 99 });
  assert.deepEqual([p.indices, p.colors, p.unlimited], [[5, 6, 7, 8], [0, 9, 10, 99], 1], 'just below the limit never looks like above it');
  p = res.paintValues({ ...maps, limitRatio: undefined }, 'limit', { colors, none: 99 });
  assert.deepEqual(p.colors, [99, 99, 99, 99]);
  p = res.paintValues(maps, 'density', { colors, none: 99 });
  assert.deepEqual([p.range, p.colors], [[0.01, 10], [0, 0, 7, 10]]);
  assert.deepEqual(res.paintValues(maps, 'density', { colors, none: 99, range: [0.1, 1000] }).colors, [0, 0, 3, 5]);
  assert.deepEqual(res.densityRange({ densityMaPerUm2: [0, 0] }), [1e-3, 1]);
});

test('time: samples, periods, text, waveform path', () => {
  const grid = res.timeGrid(LOAD);
  assert.deepEqual([grid.count, grid.perPeriod], [256, 64]);
  assert.equal(res.clampIndex(grid, 900), 255); assert.equal(res.clampIndex(grid, -3), 0);
  assert.equal(res.timeText(grid, 80), '40.2500 ns · 90° of period 2');
  assert.equal(res.timeGrid({ waveforms: { time: { count: 1 } } }), null);
  const line = res.sparkline([-1, 0, 1], 100, 20, 0);
  assert.deepEqual([line.path, line.zero, line.low, line.high], ['M0.0 20.0L50.0 10.0L100.0 0.0', 10, -1, 1]);
  assert.equal(res.sparkline([2, 2], 10, 10, 0).low, 0, 'zero is always on the plot');
});

test('drive: picked points, document, coil ends, farthest pins', async () => {
  const pins = [{ name: 'A', layer: 'M1', bbox: { min: [0, 0], max: [1, 1] } }, { name: 'B', layer: 'M1', bbox: { min: [2, 0], max: [3, 1] } }, { name: 'C', layer: 'M2', bbox: { min: [50, 0], max: [51, 1] } }];
  const winding = { label: 'L0', kind: 'inductor', guessed: true, ports: [{ at: { x: 0, y: 0 }, layer: 'M6' }, { at: { x: 9, y: 0 }, layer: 'M6' }] };
  let d = drive.chooseDrive({ pins });
  assert.deepEqual([d.kind, d.text, d.terminals], ['pins', 'from pin A to pin C', [{ at: { x: 0.5, y: 0.5, layer: 'M1' } }, { at: { x: 50.5, y: 0.5, layer: 'M2' } }]]);
  d = drive.chooseDrive({ pins, winding });
  assert.equal(d.kind, 'coil'); assert.match(d.text, /ends of L0 \(ends guessed\)/);
  const doc = { label: 'tt' };
  const located = [{ id: 'a', pin: { name: 'A' }, currentA: 1e-3, currentRmsA: 2e-3, locatedBy: 'pin' }, { id: 'b', at: { x: 1, y: 1 }, currentA: -1e-3 }, { id: 'coil', role: 'through', at: { x: 0, y: 0 }, currentA: 1 }, { id: 'v', pin: { name: 'C' }, voltageV: 1 }];
  d = drive.chooseDrive({ pins, winding, doc, located });
  assert.deepEqual([d.kind, d.terminals], ['document', [{ pin: { name: 'A' }, currentA: 1e-3, currentRmsA: 2e-3 }, { at: { x: 1, y: 1 }, currentA: -1e-3 }]]);
  assert.equal(drive.chooseDrive({ winding, doc, located: located.slice(2) }).kind, 'coil', 'a document without currents here does not count');
  const picks = [{ at: { x: 1, y: 2 }, layer: 'M1' }, { at: { x: 3, y: 4 }, layer: 'M2' }];
  d = drive.chooseDrive({ picks, winding, doc, located, current: { amps: 2e-3, form: 'ac' } });
  assert.deepEqual([d.kind, d.terminals], ['picked', [{ at: { x: 1, y: 2, layer: 'M1' }, currentA: 2e-3, phaseDeg: 0 }, { at: { x: 3, y: 4, layer: 'M2' }, currentA: -2e-3, phaseDeg: 0 }]]);
  assert.equal('phaseDeg' in drive.chooseDrive({ picks, current: { amps: 1, form: 'dc' } }).terminals[0], false);
  const ends = [{ at: { x: 0, y: 0 }, layer: 'M1', device: 'T/GM/M1' }, { at: { x: 9, y: 0 }, layer: 'M2', device: 'T/MIR/M2' }];
  d = drive.chooseDrive({ pins: pins.slice(0, 1), ends });
  assert.deepEqual([d.kind, d.text, d.needPicks], ['contacts', 'from GM/M1 to MIR/M2, the contacts farthest apart', false]);
  // a ring with one name: its two places; pins of an outer cell count before those inside
  const at = (name, x, hierPath = 'T') => ({ name, layer: 'M1', hierPath, bbox: { min: [x, 0], max: [x + 1, 1] } });
  assert.deepEqual(drive.farthestPins([at('VDD', 0), at('VDD', 30), at('VDD', 60)]).map((p) => p.at.x), [0.5, 60.5]);
  assert.match(drive.chooseDrive({ pins: [at('VDD', 0), at('VDD', 60)] }).text, /pin VDD at \(0\.5, 0\.5\) to pin VDD at \(60\.5/);
  const wire = [{ layer: 'M1', bbox: { min: [0, 0], max: [40, 1] } }];
  assert.deepEqual(drive.pinsOnConductor([at('A', 0), at('B', 30), at('d', 39, 'T/X/M0'), at('far', 90), { ...at('up', 5), layer: 'M2' }], [0], wire).map((p) => p.name), ['A', 'B']);
  assert.deepEqual(drive.pinsOnConductor([at('A', 0), at('d', 39, 'T/X')], [0], wire).map((p) => p.name), ['A', 'd']);
  assert.deepEqual(drive.chooseDrive({ pins: pins.slice(0, 1) }), { kind: 'none', text: 'pick two points of the conductor', terminals: [], needPicks: true });

  // the coil of a conductor: asked once per module and layer; only ports on the conductor count
  const box = (x0, y0, x1, y1) => ({ min: [x0, y0], max: [x1, y1] });
  const shapes = [{ hierPath: 'T', layer: 'M6', bbox: box(-50, 0, 0, 2) }, { hierPath: 'T', layer: 'M6', bbox: box(-60, 0, -40, 2) }, { hierPath: 'T/L1', layer: 'M6', bbox: box(0, 0, 100, 100) }, { hierPath: 'T/L1', layer: 'M5', bbox: box(40, 0, 60, 2) }];
  const port = (name, layer, x) => ({ name, layer, at: { x, y: 1 } });
  const passive = { label: 'L1', kind: 'transformer', windings: [{ ports: [port('S1', 'M7', 1), port('S2', 'M7', 9)] }, { ports: [port('P1', 'm6', 1), port('P2', 'M5', 50)], portsGuessed: false }] };
  const asked = [];
  const service = { containing: async (i, o) => { asked.push(i); assert.ok('signal' in o); return shapes[i].hierPath === 'T/L1' ? passive : null; } };
  const hit = await drive.windingOf(service, [0, 1, 2, 3], shapes);
  assert.deepEqual([hit.label, hit.ports.map((p) => p.name), hit.guessed], ['L1', ['P1', 'P2'], false]);
  assert.deepEqual(asked, [0, 2]);
  assert.equal(await drive.windingOf(service, [0, 2], shapes), null, 'one end only');
});

test('resume: captured state, deep links, recent files', () => {
  const session = { layoutKey: 'L/C/layout', version: 3, sessionId: null, base: 'abc', model: { rows: new Map() }, origin: { source: { path: '/w', label: 'TB' }, load: LOAD, job: null }, map: { path: '/m' }, form: { stop: '20n' }, picks: [],
    selected: { net: 'out', simulated: true, indices: null, result: {} }, metric: 'peak', colourBy: 'density', timeIndex: 12, arrows: false, tab: 'cuts', dockOpen: true };
  const kept = JSON.parse(JSON.stringify(resume.capture(session)));
  let plan = resume.startPlan(kept, 'L/C/layout');
  assert.deepEqual([plan.resumed, plan.source.path, plan.load, plan.net, plan.metric, plan.timeIndex, plan.arrows, plan.tab, plan.map, plan.version, plan.sessionId, plan.base],
    [true, '/w', LOAD, { net: 'out', simulated: true, indices: null }, 'peak', 12, false, 'cuts', { path: '/m' }, 3, null, 'abc']);
  plan = resume.startPlan(kept, 'L/OTHER/layout');
  assert.deepEqual([plan.resumed, plan.source, plan.net], [false, null, null], 'another layout starts afresh');
  plan = resume.startPlan({ waveforms: '/w', net: 'out', metric: 'avg', colour: 'x', map: '/m' }, 'k');
  assert.deepEqual([plan.source, plan.net, plan.metric, plan.colourBy, plan.map], [{ kind: 'file', path: '/w' }, { net: 'out', simulated: true }, 'avg', null, { path: '/m' }]);
  assert.deepEqual(resume.startPlan({ waveforms: '/w', map: '/a/top.ixf' }, 'k').map, { lvs: '/a/top.ixf' }, 'a cross reference in a link is one, as in the form');
  assert.equal(resume.startPlan({ waveforms: '/w' }, 'k').map, null);
  // interrupted while a record is read (the viewer draws the layout again): it is read again, not forgotten
  const half = resume.capture({ ...session, origin: { status: 'loading', source: { path: '/w' }, load: LOAD, pending: { path: '/x' }, job: null } }).resume;
  assert.deepEqual([half.source.path, half.load], ['/x', null]);
  assert.deepEqual(resume.addRecent([{ path: 'a' }, { path: 'b' }], { path: 'b', at: 1 }, 2), [{ path: 'b', at: 1 }, { path: 'a' }]);
});

test('drive: simulated coil currents go to the ports of the winding, one each', () => {
  const box = (x0, y0, x1, y1) => ({ min: [x0, y0], max: [x1, y1] });
  const shapes = [{ layer: 'M6', bbox: box(-20, 0, -10, 100) }, { layer: 'M6', bbox: box(10, 0, 20, 100) }, { layer: 'M6', bbox: box(-60, 100, 60, 200) }, { layer: 'M6', bbox: box(300, 0, 310, 10) }];
  const port = (name, x) => ({ name, layer: 'M6', at: { x, y: 0 } });
  const passives = [{ windings: [{ shapeIndices: [0, 1, 2], ports: [port('N', 15), port('P', -15)], taps: [] }] }];
  const t = (id, x, y, currentA, role = 'through') => ({ id, role, at: { x, y, layer: 'M6' }, currentA });
  // the coil proper starts at y = 100, its legs reach down to the ports at y = 0; the tap is not an end
  const got = drive.atWindingPorts([t('tap', 0, 150, 1e-4), t('p', -15, 100, 0.011), t('n', 15, 100, -0.011), t('gm', 15, 50, 2e-3, 'device'), t('other', 305, 5, 0.5)], passives, shapes);
  assert.deepEqual(got.map((x) => [x.id, x.at.x, x.at.y, x.measuredAt?.y]), [['tap', 0, 150, undefined], ['p', -15, 0, 100], ['n', 15, 0, 100], ['gm', 15, 50, undefined], ['other', 305, 5, undefined]]);
  assert.equal(got[1].currentA, 0.011, 'only the place changes');
  assert.deepEqual(drive.atWindingPorts([t('p', -15, 100, 1)], passives, shapes)[0].at, { x: -15, y: 100, layer: 'M6' }, 'one end is no path');
});

test('results: a chosen segment is found again by place when its number changes', () => {
  const seg = (run, layer, kind, from, to, widthUm, lengthUm) => ({ run, layer, kind, from, to, widthUm, lengthUm });
  const wire = seg(1, 'M4', 'wire', [0, 0], [50, 0], 1, 50); const across = seg(5, 'M4', 'plate', [60, 0], [80, 0], 10, 20); const along = seg(6, 'M4', 'plate', [70, -5], [70, 5], 20, 10);
  const now = { runs: [wire, along], vias: [{ cut: 5, layer: 'V4' }] };
  assert.equal(res.refind(now, { kind: 'run', item: wire }).item, wire);
  assert.equal(res.refind(now, { kind: 'run', item: across }).item, along, 'the other direction of the same plate');
  assert.equal(res.refind(now, { kind: 'run', item: { ...across, layer: 'M5' } }), null);
  assert.equal(res.refind(now, { kind: 'run', item: seg(9, 'M4', 'plate', [200, 0], [220, 0], 10, 20) }), null);
  assert.equal(res.refind(now, { kind: 'cut', item: { cut: 5 } }).item.layer, 'V4');
  assert.equal(res.refind(now, { kind: 'cut', item: { cut: 7 } }), null);
});

test('requests: errors keep the code the backend gave them', () => {
  const error = (code) => Object.assign(new Error('unknown session'), { code });
  assert.equal(req.backendError(error('VL3D-RCP-E4004')).code, 'RCP-E4004');
  assert.equal(req.backendError(error('VL3D-IPR-E4009')).code, 'IPR-E4009');
  assert.equal(req.backendError(error('VL3D-RCP-E4004')).message, 'unknown session');
  assert.equal(req.backendError(error('VL3D-E8010')).code, 'VL3D-E8010');
});

test('requests: an edited thickness changes the density and the split; a drawn one is only assumed', () => {
  const table = (source, extra = {}) => ({ layers: [{ name: 'M1', role: 'metal', thicknessUm: 0.4, conductivitySPerM: 5e7, sheetResistanceOhmSq: 0.05, ...extra, limits: {},
    sources: { thicknessUm: source, conductivitySPerM: 'profile', sheetResistanceOhmSq: 'derived' } }] });
  assert.equal(req.techLimits(table('user')).layers[0].thicknessUm, 0.4);
  assert.equal('thicknessUm' in req.techLimits(table('profile')).layers[0], false);
  assert.equal(req.electricalValues(table('profile')), null);
  assert.deepEqual(req.electricalValues(table('user')).layers, [{ name: 'M1', thicknessUm: 0.4, sources: { thicknessUm: 'user' } }], 'the sheet resistance follows in the backend');
  const facts = (t) => { const f = req.layerFacts(t); return [f.placeholder.length, f.edited.length, f.known.length]; };
  assert.deepEqual(['assumed', 'user', 'profile'].map((s) => facts(table(s))), [[1, 0, 0], [0, 1, 1], [0, 0, 1]]);
  assert.deepEqual(req.layerFacts({ layers: [{ name: 'M1', role: 'metal', approximate: true, sources: {} }, { name: 'X', role: 'unknown' }] }).placeholder, ['M1'], 'a viewer that does not say');
});

const NO_PARTS = { stack: false, instances: false, pins: false, connections: false };
const edited = (idMap, added, removed = [], parts = {}) => ({ idMap: Int32Array.from(idMap), shapes: { added: Int32Array.from(added), removed: Int32Array.from(removed) }, parts: { ...NO_PARTS, ...parts } });

test('history: edits are combined, equal content is no edit, unknown stays unknown', () => {
  const h = new past.History();
  h.note(edited([0, 1, 2], []));
  assert.deepEqual([h.version, h.since(0)], [0, { same: true }], 'written again with the same content');
  h.note(edited([0, -1, 1], [2], [1]));                   // shapes 0 1 2 -> 0 2 new
  h.note(edited([1, 0, 2], [3], [], { pins: true }));     // reordered, one more
  let e = h.since(0);
  assert.deepEqual([[...e.idMap], e.added, e.parts.pins, e.parts.stack], [[1, -1, 0], [2, 3], true, false]);
  e = h.since(1);
  assert.deepEqual([[...e.idMap], e.added], [[1, 0, 2], [3]]);
  h.note(null);
  assert.equal(h.since(0), null); assert.equal(h.since(2), null); assert.deepEqual(h.since(3), { same: true });
  assert.equal(h.since(undefined), null);
  const other = new past.History();
  for (let k = 0; k < 20; k += 1) other.note(edited([0], []  , [], { pins: true }));
  assert.equal(other.since(0), null, 'too long ago'); assert.equal(other.since(5).same, false);
  const drawn = new past.History();
  drawn.note({ cells: [], layers: ['M4'], nets: null, shapes: null, idMap: null, runs: null, parts: null }, true);
  assert.deepEqual(drawn.since(0), { same: true }, 'the same document, its layers described otherwise');
  drawn.note({ shapes: null, idMap: null, parts: null }); assert.equal(drawn.since(0), null, 'a file whose pairing is not known');
});

test('history: an edit reaches a net when it takes, adds or touches its metal, or moves devices and pins', () => {
  const box = (layer, x0, y0, x1, y1) => ({ layer, bbox: { min: [x0, y0], max: [x1, y1] } });
  const stack = [{ name: 'M1', semantic: 'metal1' }, { name: 'V1', semantic: 'via1', lowerLayer: 'M1', upperLayer: 'M2' }, { name: 'M2', semantic: 'metal2' }, { name: 'PO', semantic: 'poly' }];
  const touch = past.touching(stack);
  assert.deepEqual([touch('M1', 'm1'), touch('M1', 'M2'), touch('V1', 'M2'), touch('M1', 'V1'), touch('PO', 'M1'), touch('X', 'M1')], [true, false, true, true, true, true]);
  const shapes = [box('M1', 0, 0, 10, 1), box('M1', 0, 5, 10, 6), box('M2', 0, 0, 10, 1), box('V1', 4, 5, 5, 6)];
  const net = [0, 1];
  const at = (i, more = {}) => past.reaches({ same: false, ...edited([0, 1], [i], [], more), added: [i] }, net, shapes, touch);
  assert.equal(at(2), false, 'another metal above it');
  assert.equal(at(3), true, 'a cut on it');
  shapes.push(box('M1', 10, 0, 12, 1), box('M1', 20, 0, 22, 1));
  assert.equal(at(4), true, 'abutting'); assert.equal(at(5), false, 'apart');
  assert.equal(at(5, { pins: true }), true);
  assert.equal(past.reaches({ same: false, idMap: [0, -1], added: [], parts: NO_PARTS }, net, shapes, touch), true, 'a shape less');
  assert.equal(past.reaches({ same: true }, net, shapes), false); assert.equal(past.reaches(null, net, shapes), true);
  const maps = { shapeIndices: [0, 1, 2], limitRatio: [0.1, null, 0.3], densityMaPerUm2: [1, 2, 3] };
  assert.deepEqual(past.renumber(maps, [5, -1, 0]), { shapeIndices: [5, 0], limitRatio: [0.1, 0.3], densityMaPerUm2: [1, 3] });
  const result = past.renumberResult({ net: 'a', maps, vias: [{ cut: 1, shapeIndices: [1, 2] }] }, [5, -1, 0]);
  assert.deepEqual([result.net, result.vias[0].shapeIndices], ['a', [0]]);
});

test('table: an outdated one takes over the row of a net that was solved again', () => {
  const model = res.outdate({ ...res.emptyModel(), rows: new Map([[1, { unit: 1, net: 'a', worstRatio: 0.2, block: 'A' }], [2, { unit: 2, net: 'b', worstRatio: 0.3 }]]), total: 2, done: 2, complete: true });
  const next = res.patchRow(model, 'a', { unit: 7, worstRatio: 0.9, verdict: 'near' });
  assert.deepEqual(next.rows.get(1), { unit: 1, net: 'a', worstRatio: 0.9, block: 'A', verdict: 'near', renewed: true });
  assert.ok(next.outdated && next.rows.size === 2 && res.headline(next).worst === 0.9);
  assert.equal(res.patchRow(model, 'zz', {}), model);
  assert.equal(res.mergeOverview(next, { nets: [], rows: [], key: 'k', done: 0, total: 0, complete: true }).outdated, undefined, 'a new table is current');
  const loaded = source.step({ ...source.EMPTY, status: 'ready', source: { path: '/w' }, load: 1 }, { type: 'refreshed', load: 2 });
  assert.deepEqual([loaded.load, loaded.source.path], [2, '/w']);
});

test('source: layers without technology data are named, the most drawn first', () => {
  assert.equal(source.describeLayers({ layersLeftOut: [], metalsAssumed: [] }), null); assert.equal(source.describeLayers(null), null);
  const text = source.describeLayers({ layersLeftOut: [['A', 1], ['RDL', 40], ['B', 2], ['C', 1], ['D', 1]], metalsAssumed: ['M7'] });
  assert.match(text, /^No layer data for RDL, B, A, C and 1 more: .*Assumed data for M7:/);
  assert.equal(source.describeLayers({ metalsAssumed: ['M7', 'M8'] }, ['m7', 'M8']), null, 'given since');
  assert.match(source.describeLayers({ metalsAssumed: ['M7', 'M8'] }, ['M7']), /^Assumed data for M8:/);
});

test('source: where the layer data comes from follows the Technology table', () => {
  const facts = (placeholder, edited, metals = ['M1', 'M2', 'M3']) => ({ metals, placeholder, edited, known: [] });
  const say = (...args) => source.describeLayerData({ path: '/profiles/generic.json' }, facts(...args));
  assert.equal(say(['M1', 'M2', 'M3'], []).name, 'generic.json'); assert.match(say(['M1', 'M2', 'M3'], []).warning, /^All metal thicknesses are placeholders/);
  assert.equal(say(['M3'], ['M1', 'M2']).name, 'generic.json, 2 of 3 metals from the Technology window'); assert.match(say(['M3'], ['M1', 'M2']).warning, /^M3: the thickness is a placeholder/);
  assert.deepEqual(say([], ['M1', 'M2', 'M3']), { name: 'Technology window', warning: null, roles: false });
  assert.equal(source.describeLayerData({}, facts([], [])).name, 'layer stack of the viewer');
  assert.equal(source.describeLayerData({}, facts([], [], [])).roles, true);
  assert.deepEqual(source.describeLayerData({ path: '/a/mine.json', own: true }, null), { name: 'mine.json', warning: null, roles: false });
});

test('results: a net without a current is not one without a limit', () => {
  const row = (maxA) => ({ unit: 1, net: 'a', state: 'done', verdict: 'none', worstRatio: null, maxA });
  assert.deepEqual([{ rms: 0 }, { rms: 1e-3 }].map((m) => res.netRows({ rows: new Map([[1, row(m)]]) })[0].status), ['No current', 'No limit']);
});

test('results: what a table rests on in one line; a constant current is a line with room around it', () => {
  const limits = [{ limits: { avg: 1 }, limitsSource: 'default' }, { limits: { avg: 1 }, limitsSource: 'user' }, { limits: {}, limitsSource: 'default' }];
  const load = { placedBy: { name: 3, lvs: 4 }, waveforms: { time: { dtS: 1.0384e-12 } } };
  assert.equal(res.basisText({ layers: 'a.json', load, limits, judged: 5, total: 6 }), 'Layers: a.json · devices 3 by name, 4 by LVS · limits 1 estimated, 1 edited · samples 1.04 ps · 5 of 6 nets judged');
  assert.equal(res.basisText({ layers: 'a.json', load: { placedBy: {} }, limits: limits.slice(0, 1) }), 'Layers: a.json · no device placed · limits estimated');
  const flat = res.sparkline([132e-6, 132e-6, 132.1e-6], 280, 54);
  assert.ok(flat.flat && /^M0\.0 27/.test(flat.path) && flat.zero > 50, flat.path); assert.ok(res.sparkline([-1, -1], 280, 54).zero < 5);
  assert.equal(res.sparkline([0, 1, 0], 280, 54).flat, false); assert.equal(res.sparkline([0, 0], 280, 54).flat, true);
});

test('source: peaks the samples miss are said, small differences are not; more samples go with the request', () => {
  const load = (missed, rows = 3) => ({ waveforms: { peaks: { missed, rows }, time: { dtS: 4.1234e-12 } } });
  assert.equal(source.describePeaks(load(0.04)), null); assert.equal(source.describePeaks({}), null);
  assert.match(source.describePeaks(load(0.481)), /every 4\.12 ps: up to 48 % of a peak .*\(3 terminals\)/);
  const form = { ...req.FORM, kind: 'netlist', netlist: '/n.scs' };
  assert.equal('samples' in req.simRequest(form), false); assert.equal(req.simRequest({ ...form, samples: 512 }).samples, 512);
  assert.equal(req.formProblem({ ...form, samples: 4 }).field, 'samples');
});

test('shares: a multiple from ten times the limit on, in text and in a cell', () => {
  assert.deepEqual([0.031, 0.5, 4.42, 9.99, 10, 42.16, 1234.5, null].map(res.share), ['3.1 %', '50 %', '442 %', '999 %', '10.0×', '42.2×', '1235×', 'no limit']);
  assert.deepEqual([0.0312, 4.421, 42.16, null].map(res.shareCell), [{ num: '3.12', unit: '%' }, { num: '442.1', unit: '%' }, { num: '42.2', unit: '×' }, null]);
});

test('requests: a name map in the form is checked and goes with the request; ideal parts are told apart', () => {
  assert.equal(req.formProblem({ ...req.FORM, kind: 'file', waveforms: '/w', names: 'lvs.ixf' }).field, 'names');
  assert.equal(req.formProblem({ ...req.FORM, kind: 'file', waveforms: '/w', names: '/lvs.ixf' }), null);
  assert.deepEqual(req.simRequest({ ...req.FORM, kind: 'netlist', netlist: '/n.scs', names: '/lvs.ixf' }, { map: req.mapSource('/lvs.ixf') }).lvs, ['/lvs.ixf']);
  const cover = source.describeCoverage({ coverage: { currentRmsFraction: 0.9, idealRmsA: 1, totalRmsA: 20 } });
  assert.equal(cover.ideal, 0.05); assert.equal(source.describeCoverage({ coverage: {} }).ideal, 0);
});

// ---- waiting: tasks of the viewer ---------------------------------------------------------------------------------------------
function board() {                                         // what the viewer's task area is told
  const rows = [];
  const start = (spec) => {
    const row = { ...spec, updates: [], end: null, painted: 0 }; rows.push(row);
    const end = (kind) => (text) => { if (!row.end) row.end = [kind, text]; };
    return { update: (patch) => { if (!row.end) row.updates.push(patch); }, done: end('done'), fail: end('failed'), cancelled: end('cancelled'), paint: async () => { row.painted += 1; }, get active() { return !row.end; } };
  };
  return { rows, tasks: { start } };
}
const until = async (test) => { for (let k = 0; k < 400 && !test(); k += 1) await new Promise((done) => { setTimeout(done, 10); }); assert.ok(test(), 'waited in vain'); };

test('tasks: reports of the backend, nothing made up', () => {
  const known = ['mesh', 'solve', 'draw'];
  assert.deepEqual(steps.reported({ state: 'running', stage: 'mesh', elapsedS: 3 }, known), { stage: 'mesh', fraction: null, etaS: null, detail: '' });
  assert.deepEqual(steps.reported({ stage: 'nets', done: 3, total: 12, fraction: 0.1, etaS: 9, detail: 'vss' }, ['nets', 'draw'], 1.5), { stage: 'nets', fraction: 0.1, etaS: 10.5, detail: 'vss' });
  assert.equal(steps.reported({ stage: 'nets' }, known), null); assert.equal(steps.reported(null, known), null);
  assert.equal(steps.netsDone({ done: 3, total: 12, detail: 'vss' }).detail, '3 of 12 nets · vss');
  const job = { stage: 'simulate', fraction: 0.4, etaS: 12, message: 'transient to 2e-08 s', stages: [{ id: 'netlist', usualSeconds: 10 }, { id: 'simulate', usualSeconds: 30 }] };
  assert.deepEqual(steps.jobStages(job), [{ id: 'netlist', label: 'Netlist' }, { id: 'simulate', label: 'Simulate' }], 'no weights: the share shown is that of the stage, as in the panel');
  assert.deepEqual(steps.jobUpdate(job), { stage: 'simulate', fraction: 0.4, etaS: 12, detail: 'Transient to 2e-08 s' });
  assert.equal(steps.jobUpdate({ ...job, stage: 'netlist' }).fraction, null);
  assert.deepEqual([null, 0, 4.4, 58.8, 83, 4000].map(steps.aboutLeft), ['', '', 'about 4 s left', 'about 1 min left', 'about 1 min 20 s left', 'about 1 h 7 min left']);
});

test('tasks: a slow request is followed until it answers; a quick one costs no more requests', async () => {
  globalThis.requestAnimationFrame ||= (fn) => setTimeout(fn, 1);
  const { rows, tasks } = board(); const asked = []; let answer;
  const backend = { json: async (path) => { asked.push(path); return answer; } };
  const heard = [];
  const work = new Tasks({ ui: { tasks }, backend }, new AbortController().signal, (id) => heard.push(id));
  const quick = work.begin('net', 'Currents of a', ['mesh', 'solve', 'draw']);
  assert.equal(await quick.during(async (task) => { assert.match(task, /^net-/); return 5; }), 5);
  quick.done(); assert.deepEqual([asked, rows[0].end[0], rows[0].stages.map((x) => x.label)], [[], 'done', ['Mesh the metal', 'Solve the currents', 'Draw']]);
  const slow = work.begin('net', 'Currents of b', ['mesh', 'solve', 'draw']);
  answer = { state: 'running', stage: 'solve', fraction: 0.5, etaS: 4 };
  let release; const waiting = slow.during(() => new Promise((done) => { release = done; }));
  await until(() => rows[1].updates.length);
  assert.deepEqual(rows[1].updates[0], { stage: 'solve', fraction: 0.5, etaS: 4, detail: '' }); assert.match(asked[0], /^\/progress\/net-/);
  assert.equal(work.report('net').stage, 'solve', 'the panel reads the same report');
  release('b'); assert.equal(await waiting, 'b');
  const before = asked.length; await new Promise((done) => { setTimeout(done, 450); }); assert.equal(asked.length, before, 'no question after the answer');
  slow.enter('draw'); assert.deepEqual(rows[1].updates.at(-1), { stage: 'draw', fraction: null, etaS: null, detail: '' });
  slow.fail(new Error('no metal')); assert.deepEqual(rows[1].end, ['failed', 'no metal']); assert.equal(work.report('net'), null);
});

test('jobs: the line of a simulation outlives the mode, ends with it, and says why it failed', async () => {
  const { rows, tasks } = board();
  const job = (state, more = {}) => ({ jobId: 'j', label: 'L/TB', state, stage: 'simulate', stages: [{ id: 'simulate' }, { id: 'convert' }], elapsedSeconds: 4, message: 'x', ...more });
  const script = [job('running', { fraction: 0.2 }), null, job('running', { fraction: 0.6, etaS: 2 }), job('done')]; const calls = [];
  const api = { ui: { tasks }, backend: { json: async (path) => { calls.push(path); const next = script.shift(); if (!next) throw Object.assign(new Error('busy'), { code: 'VL3D-E8010' }); return next; }, fetch: async (path, options) => { calls.push(`${options.method} ${path}`); script.unshift(job('cancelled')); } } };
  const jobs = new Jobs(api); const mode = new AbortController(); const seen = [];
  const end = jobs.follow('j', job('running', { fraction: 0.1 }), (x) => { seen.push(x.fraction); mode.abort(); }, mode.signal);
  assert.equal((await end).state, 'done');
  assert.deepEqual(seen, [0.1], 'the mode was switched off');
  assert.deepEqual([rows.length, rows[0].title, rows[0].elapsedS, rows[0].updates.map((u) => u.fraction), rows[0].end[0]], [1, 'Testbench L/TB', 4, [0.1, 0.2, 0.6], 'done']);
  script.push(job('error', { error: { message: 'no licence' } }));
  assert.equal((await jobs.follow('k', job('running'), () => {}, new AbortController().signal)).state, 'error'); assert.deepEqual(rows[1].end, ['failed', 'no licence']);
  script.push(job('running'), job('running'), job('running'));
  const third = jobs.follow('m', job('running'), () => {}, new AbortController().signal);
  await until(() => rows[2]?.updates.length); await rows[2].cancel();
  assert.equal((await third).state, 'cancelled'); assert.equal(rows[2].end[0], 'cancelled'); assert.ok(calls.includes('DELETE /sim/m'));
});
