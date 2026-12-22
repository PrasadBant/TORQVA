// The 3D twin's render scheduler, run without a GPU: the real engine, scene and OrbitControls with a stand-in WebGLRenderer and a hand-driven
// requestAnimationFrame queue. Guards the regression where camera damping queued a second frame from inside a frame, so the number of render
// loops doubled on every damped frame (hundreds of renders per display refresh after one orbit while the shaft was turning).
import { vi, describe, it, expect, beforeEach, afterEach } from 'vitest';

vi.mock('three', async (importOriginal) => {
  const T = await importOriginal();
  class FakeRenderer {
    constructor({ canvas }) {
      this.domElement = canvas; this.renders = 0; this.ratio = 1;
      this.shadowMap = { enabled: false, autoUpdate: true, needsUpdate: false, type: 0 };
      this.debug = {}; this.info = { render: { calls: 0, triangles: 0 }, memory: { geometries: 0, textures: 0 }, programs: [] };
      this.renderLists = { dispose() {} };
      this.info.reset = () => {};
    }
    getContext() { return { isContextLost: () => !!this.contextLost }; }
    setRenderTarget() {}
    setPixelRatio(r) { this.ratio = r; } getPixelRatio() { return this.ratio; } setSize() {} setClearColor() {}
    render() { this.renders += 1; }
    dispose() { this.disposed = true; } forceContextLoss() {}
    // parallel shader compilation, only when a test installs globalThis.__compile (otherwise the engine draws its first frame directly)
    get extensions() { return { has: (n) => !!globalThis.__compile && n === 'KHR_parallel_shader_compile' }; }
    compileAsync(...a) { return globalThis.__compile(...a); }
  }
  class FakePMREM { fromScene() { return { texture: { dispose() {} } }; } dispose() {} }
  return { ...T, WebGLRenderer: FakeRenderer, PMREMGenerator: FakePMREM };
});

const { TwinEngine } = await import('../shared/twin3d/engine.js');
const { QualityGovernor } = await import('../shared/twin3d/quality.js');
const { spinRate } = await import('../shared/twinParts.js');
const { Vector3: V3 } = await import('three');

let queue, now;
const tick = () => { const q = queue; queue = []; now += 16.7; for (const f of q) f(now); return q.length; };
const settle = (max = 400) => { let n = 0; while (queue.length && n < max) { tick(); n += 1; } return n; };
const THEME = { dark: true, accent: '#7DA3FF', crit: '#FF6B6B', stop: '#FF6B6B', warn: '#F2B44F', info: '#7DA3FF', sim: '#A78BFA', grid: '#222', gridMajor: '#333', edge: '#ccc' };

function make(extra = {}) {
  const host = document.createElement('div'); document.body.appendChild(host);
  const cb = { onProject: vi.fn(), onCamera: vi.fn(), onStatus: vi.fn(), ...extra };
  const e = new TwinEngine({ host, ...cb });
  e.setTheme(THEME);
  return { e, cb, host };
}

beforeEach(() => {
  queue = []; now = 1000;
  vi.stubGlobal('requestAnimationFrame', (f) => { queue.push(f); return queue.length; });
  vi.stubGlobal('cancelAnimationFrame', () => { queue = []; });
});
afterEach(() => { vi.unstubAllGlobals(); document.body.innerHTML = ''; });

describe('a context lost before the twin was left', () => {
  it('is released when the browser restores it on the detached canvas', () => {
    const { e } = make();
    const loseContext = vi.fn();
    const canvas = e.canvas;
    canvas.getContext = () => ({ getExtension: () => ({ loseContext }) });
    e.renderer.contextLost = true;
    canvas.dispatchEvent(new Event('webglcontextlost', { cancelable: true }));
    e.dispose();
    expect(loseContext).not.toHaveBeenCalled();
    canvas.dispatchEvent(new Event('webglcontextrestored'));
    expect(loseContext).toHaveBeenCalledTimes(1);
  });
});

describe('ambient occlusion teardown', () => {
  it('disposes the two materials GTAOPass.dispose() leaves behind (the kept renderer held them after every visit)', () => {
    const { e } = make();
    const gtaoMaterial = { dispose: vi.fn() }, blendMaterial = { dispose: vi.fn() }, noop = { dispose() {}, setSize() {}, setPixelRatio() {}, render() {} };
    e.post = { ao: { ...noop, gtaoMaterial, blendMaterial }, out: noop, composer: noop, target: noop, render: {} };
    e.dispose();
    expect(gtaoMaterial.dispose).toHaveBeenCalled();
    expect(blendMaterial.dispose).toHaveBeenCalled();
  });
});

describe('render scheduler', () => {
  it('goes idle after the first frames and wakes for a single frame on change', () => {
    const { e } = make();
    settle();
    expect(queue).toHaveLength(0);
    const before = e.renderer.renders;
    e.invalidate(); e.invalidate(); e.requestProjection(); e.setSelection('hall');
    expect(queue).toHaveLength(1);                                              // many requests, one frame
    settle();
    expect(e.renderer.renders - before).toBeLessThanOrEqual(2);
    e.dispose();
  });

  it('camera damping keeps exactly one frame queued per refresh until it settles, then stops', () => {
    const { e } = make();
    settle();
    const real = e.controls.update.bind(e.controls);
    let damping = 12;
    e.controls.update = () => { if (damping > 0) { damping -= 1; e.controls.dispatchEvent({ type: 'change' }); return true; } return real(); };
    e.invalidate();
    let maxQueued = 0, ticks = 0;
    while (queue.length && ticks < 200) { tick(); ticks += 1; maxQueued = Math.max(maxQueued, queue.length); }
    expect(maxQueued).toBe(1);
    expect(queue).toHaveLength(0);
    expect(ticks).toBeGreaterThanOrEqual(12);
    e.dispose();
  });

  it('a turning shaft renders once per refresh, survives new speed values without extra loops, and stops when motion stops', () => {
    const { e, cb } = make();
    settle();
    cb.onProject.mockClear();
    e.setMotion(true, 1500);
    const r0 = e.renderer.renders;
    for (let i = 0; i < 30; i++) { if (i % 10 === 0) e.setMotion(true, 1500 + i); expect(tick()).toBe(1); }
    expect(e.renderer.renders - r0).toBe(30);
    expect(e.rig.nodes.rotor.rotation.x).not.toBe(0);
    expect(cb.onProject.mock.calls.length).toBeLessThanOrEqual(1);                // the camera did not move: no marker re-projection
    e.setMotion(false, null);
    settle();
    expect(queue).toHaveLength(0);
    e.dispose();
  });

  it('nothing is scheduled while the page is hidden or after dispose', () => {
    const { e } = make();
    settle();
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    e.setMotion(true, 1500); e.invalidate();
    expect(queue).toHaveLength(0);
    hidden.mockRestore();
    e.invalidate();
    expect(queue).toHaveLength(1);
    e.dispose();
    expect(queue).toHaveLength(0);
    e.invalidate();
    expect(queue).toHaveLength(0);
  });

  it('after a long pause the shaft advances at most one clamped step (0.1 s of rotation), not the whole gap', () => {
    const { e } = make();
    settle();
    e.setMotion(true, 1500); tick(); tick();
    const a = e.rig.nodes.rotor.rotation.x;
    now += 60000;                                                               // e.g. a background tab
    tick();
    expect(Math.abs(e.rig.nodes.rotor.rotation.x - a)).toBeLessThanOrEqual(spinRate(1500) * 0.1 + 1e-9);
    e.dispose();
  });
});

describe('renderer reuse', () => {
  it('one WebGL renderer is lent to successive engines instead of creating one per mount, and a second is made only while the first is in use', () => {
    const a = make().e; const r1 = a.renderer; a.dispose();
    const b = make().e; expect(b.renderer).toBe(r1);                             // remount: same renderer, canvas re-attached
    expect(b.host.contains(b.canvas)).toBe(true);
    const c = make().e; expect(c.renderer).not.toBe(r1);                         // two viewports at once: a separate renderer
    c.dispose(); expect(c.renderer.disposed).toBe(true);
    b.dispose(); expect(r1.disposed).toBeFalsy();                                // the shared one is kept, its scene freed
    expect(b.canvas.isConnected).toBe(false);
  });
});

describe('rendering quality and presentation', () => {
  it('without a real WebGL 2 renderer there is no post-processing: frames are drawn directly and still idle', () => {
    const { e } = make();
    settle();
    expect(e.post).toBeNull();
    expect(e.canvas.dataset.ao).toBe('unavailable');
    expect(queue).toHaveLength(0);
    e.dispose();
  });
  it('quality profiles change only the resolution ceiling: Low Power and Ultra are mutually exclusive, Balanced is the default', () => {
    const { e } = make();
    e.setOptions({ lowPower: false, ultra: false });
    expect(e.profile).toBe('balanced');
    const balanced = e.quality.max;
    e.setOptions({ ultra: true, lowPower: false });
    expect(e.profile).toBe('ultra');
    expect(e.quality.max).toBeGreaterThanOrEqual(balanced);
    expect(e.quality.max).toBeLessThanOrEqual(3);
    e.setOptions({ lowPower: true, ultra: false });
    expect(e.profile).toBe('low');
    expect(e.lowPower).toBe(true);
    e.dispose();
  });
  it('a snapshot draws one frame at a higher resolution and restores the live resolution', () => {
    const { e } = make();
    settle();
    const before = e.renderer.renders, ratio = e.renderer.getPixelRatio();
    e.snapshot(2);
    expect(e.renderer.renders).toBe(before + 1);
    expect(e.renderer.getPixelRatio()).toBe(ratio);
    const r1 = e.renderer.render.bind(e.renderer); let gridDrawn = null;
    e.renderer.render = (...a) => { gridDrawn = e.gridMinor.visible; return r1(...a); };
    e.snapshot(2, { grid: false });
    expect(gridDrawn).toBe(false);                                                  // the clean still is drawn without the grid ...
    expect(e.gridMinor.visible).toBe(true);                                         // ... and the live view gets it back
    e.dispose();
  });
  it('offers rear and left camera presets next to the existing ones', async () => {
    const { PRESETS } = await import('../shared/twin3d/engine.js');
    expect(Object.keys(PRESETS)).toEqual(expect.arrayContaining(['iso', 'front', 'side', 'top', 'rear', 'left']));
  });
  it('with parallel shader compilation, nothing is drawn until the programs are ready; then the first frame is drawn and the engine reports ready', async () => {
    let done; const pending = new Promise((r) => { done = r; });
    globalThis.__compile = vi.fn(() => pending);
    try {
      const { e, cb } = make();
      const r0 = e.renderer.renders;
      settle();
      expect(e.renderer.renders).toBe(r0);                                         // still compiling: no frame
      expect(cb.onStatus).not.toHaveBeenCalledWith('ready');
      expect(globalThis.__compile).toHaveBeenCalled();
      done(); await new Promise((r) => { setTimeout(r, 0); });
      expect(cb.onStatus).toHaveBeenCalledWith('ready');
      settle();
      expect(e.renderer.renders).toBeGreaterThan(r0);
      expect(e.timing.tCompiled).toBeGreaterThan(0); expect(e.timing.tFirst).toBeGreaterThanOrEqual(e.timing.tCompiled);
      e.dispose();
    } finally { delete globalThis.__compile; }
  });
});

describe('inspection: sections, explode distance, data layer, orientation', () => {
  it('every part carries the same two clipping planes (one shader program with and without a section)', () => {
    const { e } = make();
    const sets = new Set(e.rig.meshes.map((m) => (m.material.clippingPlanes || []).length));
    expect([...sets]).toEqual([2]);
    for (const m of e.rig.meshes) expect(m.material.clippingPlanes[1]).toBe(e.clipSection);
    e.dispose();
  });
  it('an X / Y / Z section cuts the whole assembly at the chosen position and shows every solid\'s section face; the motor-axis section cuts only the motor; off removes nothing', () => {
    const { e } = make();
    settle();
    e.setOptions({ cutaway: true, section: 'x', sectionPos: 0.25 });
    settle();
    const b = e.bounds, x = b.min.x + (b.max.x - b.min.x) * 0.25;
    expect(e.clipSection.distanceToPoint(new V3(x - 1, 0, 0))).toBeGreaterThan(0);                           // kept side
    expect(e.clipSection.distanceToPoint(new V3(x + 1, 0, 0))).toBeLessThan(0);                              // removed side
    expect(e.clip.constant).toBe(1e6);                                                                       // the motor plane is off
    expect(e.rig.caps.every((c) => c.visible)).toBe(true);
    e.setOptions({ sectionFlip: true }); settle();
    expect(e.clipSection.distanceToPoint(new V3(x + 1, 0, 0))).toBeGreaterThan(0);
    e.setOptions({ section: 'axis' }); settle();
    expect(e.clipSection.constant).toBe(1e6);
    expect(e.rig.caps.filter((c) => c.visible).every((c) => c.userData.cut)).toBe(true);
    expect(e.rig.caps.some((c) => c.visible)).toBe(true);
    e.setOptions({ cutaway: false }); settle();
    expect(e.clip.constant).toBe(1e6); expect(e.clipSection.constant).toBe(1e6);
    expect(e.rig.caps.some((c) => c.visible)).toBe(false);
    expect(e.post).toBeNull();                                                                               // (no occlusion pass in sections either way)
    e.dispose();
  });
  it('in the motor-axis section (plane follows the camera), the clipped shadow map is redrawn once the camera settles, not on every orbit frame', async () => {
    const { e } = make();
    settle();
    e.setOptions({ cutaway: true, section: 'axis' }); settle();
    e.renderer.shadowMap.needsUpdate = false;
    const real = e.controls.update.bind(e.controls);
    let damping = 6;
    e.controls.update = () => {
      if (damping > 0) { damping -= 1; e.persp.position.applyAxisAngle(new V3(0, 1, 0), 0.05); e.controls.dispatchEvent({ type: 'change' }); return true; }
      return real();
    };
    e.invalidate();
    let redrawsWhileMoving = 0;
    while (damping > 0 && queue.length) { tick(); if (e.renderer.shadowMap.needsUpdate) redrawsWhileMoving += 1; e.renderer.shadowMap.needsUpdate = false; }
    expect(redrawsWhileMoving).toBe(0);
    settle();
    await new Promise((r) => { setTimeout(r, 320); });                             // the camera has settled: one still frame follows
    settle();
    expect(e.renderer.shadowMap.needsUpdate).toBe(true);                           // ... and brings the shadows up to date
    expect(queue).toHaveLength(0);                                                  // then the loop is idle again
    e.dispose();
  });
  it('the explode distance is a fraction of the documented offsets and never goes beyond them', async () => {
    const { EXPLODE } = await import('../shared/twinParts.js');
    const { e } = make();
    settle();
    e.setOptions({ explode: true, explodeAmount: 0.5 }); settle();
    expect(e.state.explode).toBeCloseTo(0.5, 9);
    expect(e.rig.nodes.disc.position.x - e.rig.nodes.disc.userData.base.x).toBeCloseTo(EXPLODE.disc[0] * 0.5, 6);
    e.setOptions({ explodeAmount: 3 }); settle();
    expect(e.state.explode).toBe(1);
    e.setOptions({ explode: false }); settle();
    expect(e.state.explode).toBe(0);
    e.dispose();
  });
  it('the data layer tints only the sensor parts, by their reading status, and only while it is on; parts without a reading recede', () => {
    const { e } = make();
    e.setStates({ hall: 'live', temp: 'stale', ina: 'none' }, {});
    const em = (part) => e.byPart[part][0].material.emissive.getHex();
    const col = (part) => e.byPart[part][0].material.color.getHex();
    const base = (part) => e.byPart[part][0].material.userData.baseColor.getHex();
    expect(em('hall')).toBe(0); expect(col('base')).toBe(base('base'));
    e.setOptions({ layer: true });
    expect(em('hall')).not.toBe(0); expect(em('temp')).not.toBe(0); expect(em('hall')).not.toBe(em('temp'));
    expect(em('ina')).toBe(0); expect(col('ina')).not.toBe(base('ina'));                                       // no reading: dimmed, not coloured
    expect(col('base')).not.toBe(base('base'));                                                                 // no sensor of its own: dimmed
    e.setOptions({ layer: false });
    expect(em('hall')).toBe(0); expect(col('base')).toBe(base('base'));
    e.dispose();
  });
  it('reports the rig axes in screen space for the orientation indicator', () => {
    const { e, cb } = make();
    settle();
    e.view('top', { instant: true }); settle();
    const axes = cb.onProject.mock.calls.at(-1)[3];
    expect(axes.map((a) => a.id)).toEqual(['x', 'y', 'z']);
    for (const a of axes) expect(Math.hypot(a.x, a.y, a.z)).toBeCloseTo(1, 6);
    expect(axes.find((a) => a.id === 'y').z).toBeGreaterThan(0.99);                                            // from the top, y points at the viewer
    e.dispose();
  });
});

describe('adaptive resolution', () => {
  it('steps the pixel ratio down only after sustained slow frames, never below 1, and restores it when idle', () => {
    const q = new QualityGovernor(2);
    for (let i = 0; i < 200; i++) q.frame(16.7);
    expect(q.ratio).toBe(2);                                                    // 60 fps: full resolution
    for (let i = 0; i < 30; i++) q.frame(40);
    expect(q.ratio).toBe(2);                                                    // a short slow burst is not enough
    for (let i = 0; i < 100; i++) q.frame(40);
    expect(q.ratio).toBeLessThan(2);
    for (let i = 0; i < 1000; i++) q.frame(60);
    expect(q.ratio).toBe(1);
    expect(q.idle()).toBe(true);
    expect(q.ratio).toBe(2);
    expect(q.idle()).toBe(false);
  });
  it('ignores pauses and the first frame of a run', () => {
    const q = new QualityGovernor(2);
    for (let i = 0; i < 500; i++) q.frame(i % 2 ? 5000 : 0);
    expect(q.ratio).toBe(2);
  });
});

describe('camera moves do not fight', () => {
  it('a camera move asked for while the parts are exploding is not overridden when the explode animation ends', () => {
    const { e } = make();
    settle();
    e.setOptions({ explode: true });
    tick(); tick();
    e.view('side');                                                                 // an explicit view while the parts are still moving
    settle();
    expect(e.cameraInfo().az).toBe(90);
    e.dispose();
  });
});

describe('off-screen viewport', () => {
  it('stops the shaft animation while off screen but still renders changes, tweens and explode to completion', () => {
    const { e } = make();
    settle();
    e.visible = false;                                                              // as reported by the IntersectionObserver
    e.setMotion(true, 1500);
    settle();
    expect(queue).toHaveLength(0);                                                  // no open-ended loop off screen
    e.setOptions({ explode: true });
    e.view('side');
    expect(settle()).toBeGreaterThan(5);
    expect(e.state.explode).toBe(1);
    expect(e.cameraInfo().az).toBe(90);
    expect(queue).toHaveLength(0);
    e.visible = true; e.invalidate();
    expect(tick()).toBe(1); expect(queue).toHaveLength(1);                          // back on screen: the shaft turns again
    e.dispose();
  });
});
