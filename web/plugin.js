// Iprobe - Layout 3D Viewer plugin (contract apiVersion 1, lazy analysis mode).
//
//   iprobe   simulated currents of the circuit on its layout: share of the current limits of every net, density per
//            routed segment, current per cut, direction, any instant of the simulated window
//
// The mode's code is imported on first activation; the calculation is done by the `iprobe` pack of the shared service.

import { History } from './core/history.js';
import { Jobs } from './jobs.js';

export const id = 'iprobe';

export const MODES = [{ id: 'iprobe', load: () => import('./iprobe.js') }];

/** Register the mode. `capture` lets the viewer bring it back in the same state after it read the layout file again. */
export function activate(api) {
  let handle = null;
  const history = new History();        // written down, not acted on: what an edit means is worked out when the mode is used
  const jobs = new Jobs(api);
  let shown = null;                    // the layout document on screen; held weakly, it can be large
  api.on('layout:loaded', ({ changed }) => {
    const data = api.layout.data();
    history.note(changed, Boolean(data) && shown?.deref() === data);
    shown = data ? new WeakRef(data) : null;
  });
  api.modes.register({
    id: 'iprobe',
    async activate(ctx) {
      const mode = await MODES[0].load();
      if (ctx.signal.aborted) return;
      const made = await mode.activate(api, ctx, history, jobs);
      if (ctx.signal.aborted) made.deactivate(); else handle = made;
    },
    deactivate() { const ended = handle; handle = null; ended?.deactivate(); },
    capture: () => handle?.capture() || {},
  });
  // Handle for scripts and tests: window.VL3D.extensions.get('iprobe').
  return Object.freeze({ get session() { return handle?.session || null; } });
}
