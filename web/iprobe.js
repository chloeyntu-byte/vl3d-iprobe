// The mode: one session, a panel in the inspector and a dock with the tables.
import { capture, startPlan } from './core/resume.js';
import { buildPanel } from './panel.js';
import { Session } from './session.js';
import { Tables } from './tables.js';

// Kept for the page: switching the mode off and on again continues where it was.
const remembered = new Map();         // layout key -> captured state

function addStyle() {
  const link = Object.assign(document.createElement('link'), { rel: 'stylesheet', href: new URL('./iprobe.css', import.meta.url).href });
  link.dataset.iprobe = '';
  document.head.append(link);
  return () => link.remove();
}

export async function activate(api, ctx, history, jobs) {
  const dropStyle = addStyle();
  const session = new Session(api, ctx, history, jobs);
  const linked = Object.values(ctx.params || {}).some((value) => value != null);
  const plan = startPlan(linked ? ctx.params : remembered.get(session.layoutKey) || {}, session.layoutKey);
  if (plan.tab) session.tab = plan.tab;
  if (plan.dock === false) session.dockOpen = false;
  const tables = new Tables(session, ctx, plan.tables);
  const panel = buildPanel(session, ctx.panel, tables);
  let reloading = false;                // the viewer captures the state when it is about to bring the mode back
  session.start(plan);                  // not awaited: the viewer stays usable while the layout is indexed
  return {
    session,
    capture() { reloading = true; return capture(session); },
    deactivate() {
      if (!reloading) session.leave();
      const state = capture(session);
      if (state.resume.source || state.resume.jobId) remembered.set(session.layoutKey, state); else remembered.delete(session.layoutKey);
      while (remembered.size > 6) remembered.delete(remembered.keys().next().value);
      session.stop();
      panel.destroy();
      tables.destroy();
      dropStyle();
    },
  };
}
