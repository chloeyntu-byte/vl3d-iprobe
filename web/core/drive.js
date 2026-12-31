// Without a simulation: which terminals drive a conductor (pure except for the passives lookup; tested).

const LOOKUP_MAX = 256;           // distinct (module, layer) pairs of a conductor asked at most

/** Ports whose point lies on a shape of the conductor (same layer when the port names one). */
export function portsOnConductor(ports, indices, shapes, tol = 0.01) {
  const up = (v) => String(v || '').toUpperCase();
  return (ports || []).filter((p) => p && p.at && indices.some((i) => {
    const s = shapes[i];
    const b = s && s.bbox;
    return b && (!p.layer || up(p.layer) === up(s.layer)) && p.at.x >= b.min[0] - tol && p.at.x <= b.max[0] + tol
      && p.at.y >= b.min[1] - tol && p.at.y <= b.max[1] + tol;
  }));
}

/**
 * The winding a conductor runs through, from the viewer's `api.passives`: { label, kind, ports: [a, b], guessed } or null.
 * One shape per (hierarchy path, layer) is asked, so a conductor that starts in top-level routing still finds its coil.
 * A winding with fewer than two ports on the conductor (the other winding, a cut net) is no drive.
 */
export async function windingOf(passives, indices, shapes, { signal } = {}) {
  const asked = new Set();
  for (const i of indices) {
    const s = shapes[i];
    if (!s) continue;
    const key = `${s.hierPath}|${s.layer}`;
    if (asked.has(key)) continue;
    if (asked.size >= LOOKUP_MAX) break;
    asked.add(key);
    const hit = await passives.containing(i, { signal });
    for (const w of hit?.windings || []) {
      const ports = portsOnConductor(w.ports, indices, shapes);
      if (ports.length >= 2) return { label: hit.label, kind: hit.kind, ports: ports.slice(0, 2), guessed: Boolean(w.portsGuessed) };
    }
  }
  return null;
}

/** Pins ({ name, layer, hierPath, bbox }) that lie on a conductor, those of the outermost cell that has any two. */
export function pinsOnConductor(pins, indices, shapes, tol = 0.01) {
  const up = (v) => String(v || '').toUpperCase();
  const byLayer = new Map();
  for (const i of indices) { const s = shapes[i]; if (!s?.bbox) continue; const key = up(s.layer); if (!byLayer.has(key)) byLayer.set(key, []); byLayer.get(key).push(s.bbox); }
  const on = (pins || []).filter((p) => p.bbox && (byLayer.get(up(p.layer)) || []).some((b) => b.min[0] - tol <= p.bbox.max[0] && b.max[0] + tol >= p.bbox.min[0] && b.min[1] - tol <= p.bbox.max[1] && b.max[1] + tol >= p.bbox.min[1]));
  const depth = (p) => String(p.hierPath || '').split('/').length;
  for (const level of [...new Set(on.map(depth))].sort((a, b) => a - b)) {
    const here = on.filter((p) => depth(p) <= level);
    if (farthestPins(here)) return here;
  }
  return on;
}

/** The two pins ({ name, at } or { name, bbox: { min, max } }) that are farthest apart, or null. Pins of one name count once,
 *  unless there is no other name: a supply ring has its two ends at two places. */
export function farthestPins(pins) {
  const points = new Map();
  const places = new Map();
  for (const p of pins || []) {
    const at = p?.at || (p?.bbox ? { x: (p.bbox.min[0] + p.bbox.max[0]) / 2, y: (p.bbox.min[1] + p.bbox.max[1]) / 2 } : null);
    if (!p?.name || !at) continue;
    const point = { name: p.name, layer: p.layer, at };
    if (!points.has(p.name)) points.set(p.name, point);
    places.set(`${at.x.toFixed(2)},${at.y.toFixed(2)}`, point);
  }
  const list = points.size > 1 ? [...points.values()] : [...places.values()];
  let best = null;
  for (let i = 0; i < list.length; i += 1) {
    for (let j = i + 1; j < list.length; j += 1) {
      const d = (list[i].at.x - list[j].at.x) ** 2 + (list[i].at.y - list[j].at.y) ** 2;
      if (d > 1e-6 && (!best || d > best.d)) best = { d, pair: [list[i], list[j]] };
    }
  }
  return best && best.pair;
}

const at = (point, layer) => ({ at: { x: point.x, y: point.y, ...(layer ? { layer } : {}) } });

/**
 * The drive of a conductor: { kind: 'picked'|'document'|'coil'|'pins'|'contacts'|'none', text, terminals, needPicks }.
 * Two picked points win, then an excitation document with currents here, then coil ends, then the farthest pins, then the
 * device contacts farthest apart (`ends`: [{ at, layer, device }] from the backend).
 * `current`: null (1 A, density only) or { amps, form: 'dc'|'ac' }.
 */
export function chooseDrive({ picks = [], doc = null, located = [], winding = null, pins = [], ends = [], current = null } = {}) {
  const pair = (a, b) => {
    const amps = current?.amps;
    if (!(amps > 0)) return [a, b];                       // the backend then takes 1 A and gives no shares
    const more = current.form === 'ac' ? { phaseDeg: 0 } : {};
    return [{ ...a, currentA: amps, ...more }, { ...b, currentA: -amps, ...more }];
  };
  if (picks.length >= 2) {
    return { kind: 'picked', text: 'between the two picked points', terminals: pair(at(picks[0].at, picks[0].layer), at(picks[1].at, picks[1].layer)), needPicks: false };
  }
  const usable = located.filter((t) => t.role !== 'through' && (t.pin || t.at || t.shapeIndex != null)
    && ['currentA', 'currentAvgA', 'currentRmsA'].some((k) => t[k] != null));
  if (doc && usable.length >= 2) {
    return { kind: 'document', text: `excitation document${doc.label ? ` “${doc.label}”` : ''}`, needPicks: false, terminals: usable.map((t) => {
      const out = {};
      if (t.at) out.at = t.at; else if (t.pin) out.pin = t.pin; else out.shapeIndex = t.shapeIndex;
      for (const k of ['currentA', 'currentAvgA', 'currentRmsA', 'currentPeakA', 'phaseDeg']) if (t[k] != null) out[k] = t[k];
      return out;
    }) };
  }
  if (winding) {
    const [a, b] = winding.ports;
    return { kind: 'coil', text: `between the ends of ${winding.label || `the ${winding.kind}`}${winding.guessed ? ' (ends guessed)' : ''}`,
      terminals: pair(at(a.at, a.layer), at(b.at, b.layer)), needPicks: false };
  }
  const far = farthestPins(pins);
  const where = (p, other) => `pin ${p.name}${p.name === other.name ? ` at (${p.at.x.toFixed(1)}, ${p.at.y.toFixed(1)})` : ''}`;
  if (far) return { kind: 'pins', text: `from ${where(far[0], far[1])} to ${where(far[1], far[0])}`, terminals: pair(at(far[0].at, far[0].layer), at(far[1].at, far[1].layer)), needPicks: false };
  if (ends.length >= 2) {
    const name = (e) => String(e.device || 'a device').split('/').slice(-2).join('/');
    return { kind: 'contacts', text: `from ${name(ends[0])} to ${name(ends[1])}, the contacts farthest apart`, terminals: pair(at(ends[0].at, ends[0].layer), at(ends[1].at, ends[1].layer)), needPicks: false };
  }
  return { kind: 'none', text: 'pick two points of the conductor', terminals: [], needPicks: true };
}

/**
 * Terminals of the simulated currents for the other plugins: what flows through a coil is given at the ports of its winding
 * as `api.passives` names them, the same two places a default drive uses, so that a field solver follows one path
 * whatever the source of the current. The strongest simulated ends lying on a winding take its ports, the nearer one each;
 * `measuredAt` keeps where the current was found. Other terminals stay as they are.
 */
export function atWindingPorts(terminals, passives, shapes) {
  const through = terminals.filter((t) => t.role === 'through' && t.at);
  const moved = new Map();
  const far = (a, b) => (a.x - b.x) ** 2 + (a.y - b.y) ** 2;
  const amps = (t) => Math.abs(t.currentA ?? t.currentRmsA ?? 0);
  for (const passive of passives || []) for (const winding of passive.windings || []) {
    if ((winding.ports || []).length < 2) continue;
    const mine = through.filter((t) => !moved.has(t) && portsOnConductor([{ at: t.at, layer: t.at.layer }], winding.shapeIndices, shapes, 0.05).length).sort((a, b) => amps(b) - amps(a)).slice(0, 2);
    if (mine.length < 2) continue;
    const [p, q] = winding.ports;
    const straight = far(mine[0].at, p.at) + far(mine[1].at, q.at) <= far(mine[0].at, q.at) + far(mine[1].at, p.at);
    moved.set(mine[0], straight ? p : q); moved.set(mine[1], straight ? q : p);
  }
  return terminals.map((t) => { const port = moved.get(t); return port ? { ...t, at: { x: port.at.x, y: port.at.y, ...(port.layer ? { layer: port.layer } : {}) }, measuredAt: t.at } : t; });
}
