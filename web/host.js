// What the mode needs from the viewer: the request that opens the layout on the shared backend, the conductor of the
// selection, picking. The viewer serves each plugin directory by itself, so nothing here comes from another plugin.

// ---- the layout session ---------------------------------------------------------------------------------------------
// All probe plugins must build the same POST /session body, or the layout is indexed once per plugin (vl3d-probecore, docs/ARCHITECTURE.md,
// "One service, one session"; tests/plugins.test.mjs compares the bodies). Conventions of a deep link hold for the page.
const PAGE = Symbol.for('vl3d.probes.page');
const page = globalThis[PAGE] || (globalThis[PAGE] = { linked: null });
const SESSION_KEYS = ['deviceMode', 'devicePatterns', 'virtualConnect', 'layerMap', 'gateRegions', 'idealCells', 'excludeCells', 'idealDeviceKinds', 'excludeDeviceKinds'];
const KINDS = ['metal', 'poly', 'via', 'contact', 'diffusion', 'marker'];

function parsed(options) {
  if (!options || typeof options === 'object') return options || {};
  try { const value = JSON.parse(options); return value && typeof value === 'object' ? value : {}; } catch { return {}; }
}

/** Technology file and device conventions for the loaded layout: { tech: path | '', options }. */
export function conventions(api, params = {}) {
  const key = api.layout.info()?.key ?? null;
  if (params.tech || params.opts) page.linked = { key, tech: params.tech || null, opts: params.opts || null };
  const linked = page.linked?.key === key ? page.linked : null;
  const link = parsed(linked?.opts);
  const options = Object.fromEntries(Object.entries(link).filter(([name]) => SESSION_KEYS.includes(name)));
  options.deviceMode = ['ideal', 'exclude', 'conductor'].includes(link.deviceMode) ? link.deviceMode : 'ideal';
  const globs = [link.devicePatterns || []].flat().join(' ').split(/[\s,]+/).filter(Boolean);
  if (globs.length) options.devicePatterns = globs; else delete options.devicePatterns;
  return { tech: linked?.tech || '', options };
}
/** Use this technology file from now on, in every probe plugin of the page ('' : the layer profile again). */
export function useTechnology(api, path) {
  const key = api.layout.info()?.key ?? null;
  const opts = page.linked?.key === key ? page.linked.opts : null;
  page.linked = path || opts ? { key, tech: path || null, opts } : null;
}

/** rcprobe.tech.v1 from the viewer's resolved stack, for a layout without a layer profile on the server. */
export function techFromStack(api) {
  const layers = (api.stack.layers() || []).map((layer) => {
    const electrical = layer.electrical || {};
    return { ...electrical, name: layer.name, kind: electrical.kind || layer.semantic || 'other', zBottomUm: layer.zBottomUm, zTopUm: layer.zTopUm,
      ...(layer.lowerLayer ? { lowerLayer: layer.lowerLayer } : {}), ...(layer.upperLayer ? { upperLayer: layer.upperLayer } : {}),
      ...(layer.lowerLayers ? { lowerLayers: layer.lowerLayers } : {}), ...(layer.upperLayers ? { upperLayers: layer.upperLayers } : {}) };
  }).filter((layer) => KINDS.includes(layer.kind));
  const tech = { schema: 'rcprobe.tech.v1', name: 'from-viewer-stack', layers };
  const dielectrics = api.stack.dielectrics?.();
  if (dielectrics?.length) tech.dielectrics = dielectrics;
  const substrate = api.stack.substrate?.();
  if (substrate) tech.substrate = substrate;
  const extras = api.stack.extras?.();
  if (extras?.textLayers) tech.textLayers = extras.textLayers;
  if (extras?.aliases) tech.aliases = extras.aliases;
  return tech;
}

// What the Technology window calls a layer -> what the backend does.
const ROLES = { metal: 'metal', poly: 'poly', active: 'diffusion', via: 'via', contact: 'contact', marker: 'marker' };
/**
 * The technology with the edits that change what is connected to what - the role of a layer, which layer it stands for, what a via joins, a
 * layer the profile does not have - as rcprobe.tech.v1, or null without such edits. The layout is indexed anew with it.
 *
 * A cut that lands on several layers has them in `lowerLayers` / `upperLayers` (viewer 1.3.1); they go along as they are. Without
 * a list the table names one layer below each cut, also where an imported profile has more: a contact on poly or diffusion is then
 * given both, or every device terminal of the layout would lose its metal.
 */
export function editedStructure(api) {
  const table = api.tech?.export?.();
  if (!(table?.layers || []).some(({ sources = {} }) => ['role', 'sameAs', 'lowerLayer', 'upperLayer'].some((key) => sources[key] === 'user'))) return null;
  const base = techFromStack(api);
  const known = new Map((api.stack.layers() || []).map((layer) => [layer.name, layer.electrical || {}]));
  const under = table.layers.filter((layer) => ['poly', 'active'].includes(layer.role) && !layer.sameAs).map((layer) => layer.name);
  const lands = ({ role, lowerLayer, lowerLayers }) => (!lowerLayers?.length && role === 'contact' && under.includes(lowerLayer) ? { lowerLayers: under } : {});
  const layers = table.layers.filter((layer) => ROLES[layer.role] && !layer.sameAs).map(({ sources, limits, role, ...layer }) => ({ ...known.get(layer.name), ...Object.fromEntries(Object.entries(layer).filter(([, value]) => value != null)), ...lands({ role, ...layer }), kind: ROLES[role] }));
  const extra = Object.fromEntries(['dielectrics', 'substrate', 'defaultEpsilonR'].filter((key) => table[key] != null).map((key) => [key, table[key]]));
  return { ...base, name: 'edited-in-viewer', layers, ...extra, aliases: { ...base.aliases, ...table.aliases } };
}
/** What decides how the layout is indexed, as text to compare: another one needs another session. */
export function sessionConventions(api) {
  const asked = conventions(api);
  return JSON.stringify([asked, asked.tech ? null : editedStructure(api)]);
}

/** { body of POST /session, techPath }. */
export async function sessionRequest(api, { tech, options }) {
  const quiet = (value) => Promise.resolve(value).catch(() => null);
  const edited = tech ? null : editedStructure(api);
  const layoutPath = await quiet(api.layout.sourcePath());
  const techPath = edited ? null : tech || (await quiet(api.stack.profileSource?.()))?.path || null;
  return { techPath, body: { ...(layoutPath ? { layoutPath } : { layout: api.layout.data() }), ...(techPath ? { techPath } : { tech: edited || techFromStack(api) }), options } };
}

// ---- selection and picking ---------------------------------------------------------------------------------------------
/** Conductor of the viewer's selection, { label, name, indices }: traced shapes win, else the selected nets; or null.
 *  `name`: of a single net, the way the backend's table spells it. */
export function selectionTarget(api, selection = api.selection.get()) {
  const traced = selection?.tracedShapeIndices;
  if (traced?.length) return { label: `trace (${traced.length} shapes)`, indices: Array.from(traced) };
  const keys = selection?.netKeys || [];
  const indices = keys.flatMap((netKey) => (api.layout.shapes({ netKey }) || []).map((shape) => shape.index));
  if (!indices.length) return null;
  const nets = api.layout.nets() || [];
  const names = keys.map((key) => nets.find((net) => net.key === key)?.name ?? key);
  return { label: names.join(', '), name: names.length === 1 ? names[0] : null, indices };
}

/** The passive device of a selected module, as { label, indices }: its first winding; or null. */
export async function selectedPassive(api, selection = api.selection.get(), { signal } = {}) {
  const path = selection?.instancePaths?.at(-1);
  if (!path || !api.passives) return null;
  const inside = (a, b) => a === b || a.startsWith(`${b}/`);
  const hit = (await api.passives.list({ signal })).filter((p) => p.windings.length && p.hierPath && (inside(path, p.hierPath) || inside(p.hierPath, path)))
    .sort((a, b) => Math.abs(a.hierPath.length - path.length) - Math.abs(b.hierPath.length - path.length))[0];
  return hit ? { label: hit.label, indices: Array.from(hit.windings[0].shapeIndices) } : null;
}

/** Union box of shapes ({ min, max }) or null. */
export function bboxOf(api, indices, cap = 20000) {
  const list = indices?.length ? api.layout.shapes({ indices: indices.length > cap ? indices.slice(0, cap) : indices }) || [] : [];
  if (!list.length) return null;
  const box = { min: [Infinity, Infinity], max: [-Infinity, -Infinity] };
  for (const { bbox } of list) for (const axis of [0, 1]) {
    box.min[axis] = Math.min(box.min[axis], bbox.min[axis]);
    box.max[axis] = Math.max(box.max[axis], bbox.max[axis]);
  }
  return box;
}

/** One click on metal: { at: { x, y }, layer, shapeIndex }, or null after Escape and when the mode ends. */
export function pickPoint(api, signal) {
  return new Promise((resolve) => {
    const done = (value) => { off(); document.removeEventListener('keydown', onKey, true); signal.removeEventListener('abort', onAbort); resolve(value); };
    const onAbort = () => done(null);
    const onKey = (event) => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); done(null); } };
    const off = api.on('pick', (pick) => { if (pick?.point && pick.shapeIndex != null) done({ at: { x: pick.point.x, y: pick.point.y }, layer: pick.layer, shapeIndex: pick.shapeIndex }); });
    document.addEventListener('keydown', onKey, true);
    signal.addEventListener('abort', onAbort, { once: true });
  });
}
