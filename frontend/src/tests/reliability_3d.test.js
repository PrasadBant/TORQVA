// 3D resources: the context of a disposed view is released whenever it is still alive, and reusing rounded-box geometry changes nothing that is drawn.
import { describe, it, expect, vi } from 'vitest';
import { PerspectiveCamera } from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { PinTwinEngine } from '../hardware/pin3d/engine.js';
import { createRendererPool, releaseWhenRestored } from '../shared/rendererPool.js';
import { roundedBox } from '../hardware/pin3d/roundedBox.js';

const studio = vi.hoisted(() => ({ made: 0, freed: 0 }));
vi.mock('three', async (importOriginal) => ({
  ...(await importOriginal()),
  WebGLRenderer: class {
    constructor({ canvas } = {}) { this.canvas = canvas; this.shadowMap = {}; this.renderLists = { dispose() {} }; this.info = { render: {}, memory: {}, programs: [] }; }
    getContext() { return { isContextLost: () => !!this.lost }; }
    setRenderTarget() {} setPixelRatio() {} getPixelRatio() { return 1; } setSize() {} setClearColor() {} render() {} dispose() {} forceContextLoss() {}
  },
  PMREMGenerator: class {
    fromScene(scene) {                                                      // notes which of the studio scene's geometries are freed afterwards
      scene.traverse((o) => { if (!o.geometry) return; studio.made += 1; o.geometry.addEventListener('dispose', () => { studio.freed += 1; }); });
      return { texture: {}, dispose() {} };
    }
    dispose() {}
  },
}));

// dispose() over stand-ins: jsdom has no WebGL, and only the context handling is under test
function disposable(contextLostNow) {
  const canvas = { removeEventListener: () => {}, remove: () => {} };
  const noop = { dispose: () => {} };
  const renderer = { renderLists: noop, dispose: () => {}, forceContextLoss: vi.fn(), getContext: () => ({ isContextLost: () => contextLostNow }) };
  return {
    disposed: false, lost: true, stop: () => {}, canvas, renderer, lease: { renderer, canvas, busy: true }, controls: { removeEventListener: () => {}, dispose: () => {} }, clearContent: () => {}, evictParts: () => {},
    chipEls: new Map(), hitMat: noop, lib: noop, floor: { g: { traverse: () => {} } }, floorTex: null, envTarget: noop, pmrem: noop, lights: {}, scene: {}, layer: null,
  };
}

describe('Pin Studio engine disposal after a context loss', () => {
  it('releases a context the browser has since restored', () => {
    const e = disposable(false);
    PinTwinEngine.prototype.dispose.call(e);
    expect(e.renderer.forceContextLoss).toHaveBeenCalled();
  });
  it('does not lose a context that is still lost', () => {
    const e = disposable(true);
    PinTwinEngine.prototype.dispose.call(e);
    expect(e.renderer.forceContextLoss).not.toHaveBeenCalled();
  });
});

describe('a context that was lost when its view was disposed', () => {
  const withContext = (canvas) => {
    const loseContext = vi.fn();
    canvas.getContext = () => ({ getExtension: () => ({ loseContext }) });
    return loseContext;
  };
  it('Pin Studio: is released once, when the browser restores it', () => {
    const canvas = document.createElement('canvas');
    const loseContext = withContext(canvas);
    const e = { ...disposable(true), canvas };
    e.lease = { renderer: e.renderer, canvas, busy: true };
    PinTwinEngine.prototype.dispose.call(e);
    expect(loseContext).not.toHaveBeenCalled();
    canvas.dispatchEvent(new Event('webglcontextrestored'));
    canvas.dispatchEvent(new Event('webglcontextrestored'));
    expect(loseContext).toHaveBeenCalledTimes(1);
  });
  it('registers the same stateless handler every time (it keeps no engine alive)', () => {
    const canvas = document.createElement('canvas');
    const loseContext = withContext(canvas);
    releaseWhenRestored(canvas); releaseWhenRestored(canvas);
    canvas.dispatchEvent(new Event('webglcontextrestored'));
    expect(loseContext).toHaveBeenCalledTimes(1);
  });
});

describe('Pin Studio engine disposal after its canvas has left the page', () => {
  it('leaves no key listener on the document (it kept the whole engine in memory after every visit)', () => {
    const add = vi.spyOn(document, 'addEventListener').mockImplementation((t, f) => { add.fns = [...(add.fns || []), [t, f]]; });
    const remove = vi.spyOn(document, 'removeEventListener').mockImplementation((t, f) => { add.fns = (add.fns || []).filter(([a, b]) => !(a === t && b === f)); });
    const canvas = document.createElement('canvas');
    document.body.appendChild(canvas);
    const controls = new OrbitControls(new PerspectiveCamera(), canvas);
    expect(add.fns.some(([t]) => t === 'keydown')).toBe(true);
    canvas.remove();                                                        // React detaches the page before the effect cleanup disposes the engine
    PinTwinEngine.prototype.dispose.call({ ...disposable(false), controls });
    expect(add.fns).toEqual([]);
    add.mockRestore(); remove.mockRestore();
  });
});

describe('renderer pool', () => {
  it('lends the same renderer to the next view instead of making one per visit', () => {
    const pool = createRendererPool();
    const first = pool.borrow();
    pool.giveBack(first, false);
    expect(pool.borrow()).toBe(first);
  });
});

describe('Pin Studio with a renderer that is kept between visits', () => {
  it('frees the studio scene it draws the reflection map from, and hands the renderer to the next visit', () => {
    const host = document.createElement('div'); document.body.appendChild(host);
    const first = new PinTwinEngine(host, null);
    expect(studio.made).toBeGreaterThan(0);
    expect(studio.freed).toBe(studio.made);
    const { renderer } = first;
    first.dispose();
    const second = new PinTwinEngine(host, null);
    expect(second.renderer).toBe(renderer);
    second.dispose(); host.remove();
  });
});

describe('renderer pool: an idle renderer whose context was lost', () => {
  it('is released when the browser restores it, since no view holds it any more', () => {
    const pool = createRendererPool();
    const idle = pool.borrow();
    pool.giveBack(idle, false);
    const loseContext = vi.fn();
    idle.canvas.getContext = () => ({ getExtension: () => ({ loseContext }) });
    idle.renderer.lost = true;
    expect(pool.borrow()).not.toBe(idle);
    idle.canvas.dispatchEvent(new Event('webglcontextrestored'));
    expect(loseContext).toHaveBeenCalledTimes(1);
  });
});

describe('reused rounded boxes', () => {
  it('are the same geometry as freshly built ones, and each caller owns its copy', () => {
    for (const a of [[12, 3, 8, 2, 0.2], [70, 1.6, 28, 3, 2.4], [2.5, 6, 2.5, 1, 0.3]]) {
      const fresh = new RoundedBoxGeometry(...a);
      const first = roundedBox(...a).translate(5, 5, 5);                    // what a caller does to its copy must not reach the next one
      const again = roundedBox(...a);
      expect(again).not.toBe(first);
      for (const k of ['position', 'normal', 'uv']) expect(again.attributes[k].array).toEqual(fresh.attributes[k].array);
      expect(again.index).toEqual(fresh.index);
      expect(again.groups).toEqual(fresh.groups);
    }
  });
});
