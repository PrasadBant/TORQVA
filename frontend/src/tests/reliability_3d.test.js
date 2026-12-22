// 3D resources: the context of a disposed view is released whenever it is still alive, and reusing rounded-box geometry changes nothing that is drawn.
import { describe, it, expect, vi } from 'vitest';
import { PerspectiveCamera } from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { PinTwinEngine } from '../hardware/pin3d/engine.js';
import { roundedBox } from '../hardware/pin3d/roundedBox.js';

// dispose() over stand-ins: jsdom has no WebGL, and only the context handling is under test
function disposable(contextLostNow) {
  const canvas = { removeEventListener: () => {}, remove: () => {} };
  const noop = { dispose: () => {} };
  const renderer = { renderLists: noop, dispose: () => {}, forceContextLoss: vi.fn(), getContext: () => ({ isContextLost: () => contextLostNow }) };
  return {
    disposed: false, lost: true, stop: () => {}, canvas, renderer, controls: { removeEventListener: () => {}, dispose: () => {} }, clearContent: () => {}, evictParts: () => {},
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
