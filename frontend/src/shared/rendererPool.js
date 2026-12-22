// The WebGL renderers of the 3D views. Three.js keeps a 'dispose' listener from every renderer on a few module-level placeholder textures, so a disposed
// renderer (with its GL context and canvas) can never be garbage collected; creating a new one on each visit grows memory without bound. A pool keeps one
// renderer and lends it to each mounted engine. A second renderer is made only if the kept one is in use or its context died.
import { WebGLRenderer } from 'three';

// A lost context cannot be released: the browser may restore it later, on a canvas that has already left the page, and it then stays live. This releases
// it when (and if) it comes back. The handler captures nothing, so it keeps neither an engine nor its renderer in memory.
function lose(e) { e.target.getContext('webgl2')?.getExtension('WEBGL_lose_context')?.loseContext(); }
export function releaseWhenRestored(canvas) { canvas.addEventListener?.('webglcontextrestored', lose, { once: true }); }

export function createRendererPool() {
  let shared = null;
  return {
    /** { renderer, canvas, busy }. Throws when WebGL 2 cannot start. The caller sets every renderer option it depends on. */
    borrow() {
      if (shared && !shared.busy && !shared.renderer.getContext().isContextLost()) { shared.busy = true; return shared; }
      const canvas = document.createElement('canvas');
      const renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
      const lease = { renderer, canvas, busy: true };
      if (shared && !shared.busy) releaseWhenRestored(shared.canvas);    // an idle renderer is replaced only because its context is lost: nothing else would release it
      if (!shared || shared.busy === false || shared.renderer.getContext().isContextLost()) shared = lease;
      return lease;
    },
    /** broken: the context was lost while this engine held it. */
    giveBack(lease, broken) {
      lease.busy = false;
      lease.canvas.remove();
      if (lease.canvas.style) lease.canvas.style.cursor = '';
      if (lease === shared && !broken) return;                          // kept for the next mount, with whatever the engine cached on the lease
      if (lease === shared) shared = null;
      try {
        if (!broken) { lease.env?.dispose?.(); lease.renderer.dispose(); }   // a context that was lost owns no live GPU objects: deleting them would only raise WebGL errors
        lease.env = null;
        if (lease.renderer.getContext().isContextLost()) releaseWhenRestored(lease.canvas);
        else lease.renderer.forceContextLoss();
      } catch { /* already lost */ }
    },
  };
}
