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
const { COMPONENT, MOTOR_PARTS, spinRate } = await import('../shared/twinParts.js');
const { Pipeline } = await import('../shared/twin3d/pipeline.js');
const { QUALITY_PRESETS } = await import('../shared/twin3d/presets.js');
const { PerspectiveCamera, Scene, Triangle, Vector3, Vector3: V3 } = await import('three');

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

describe('image pipeline teardown', () => {
  it('an engine disposes its pipeline, and the pipeline frees everything it made, the two materials GTAOPass.dispose() leaves behind included', () => {
    const { e } = make();
    const dispose = vi.fn();
    e.post = { dispose };
    e.dispose();
    expect(dispose).toHaveBeenCalledTimes(1);
    const p = new Pipeline({ extensions: { has: () => true }, toneMappingExposure: 1 }, new Scene(), new PerspectiveCamera());
    const owned = [p.ao.gtaoMaterial, p.ao.blendMaterial, p.ao.pdMaterial, p.compose, p.add, p.show, p.normals, p.surface, p.scene3d, p.scene3d.depthTexture, p.mean].map((o) => vi.spyOn(o, 'dispose'));
    p.dispose();
    for (const o of owned) expect(o).toHaveBeenCalled();
  });
});

describe('the finished picture', () => {
  const fakePost = () => ({ frame: vi.fn(), sample: vi.fn(), setSize() {}, setOcclusion() {}, dispose() {} });
  it('is averaged over exactly the number of images of the preset once nothing moves, then drawing stops; a change starts it again', () => {
    const { e } = make();
    settle();
    e.post = fakePost();
    e.invalidate(); settle();
    const n = QUALITY_PRESETS.balanced.samples;
    expect(e.post.sample).toHaveBeenCalledTimes(n);
    expect(e.post.sample.mock.calls.map((c) => c[2])).toEqual([...Array(n).keys()]);
    expect(queue).toHaveLength(0);                                                  // finished: idle
    const cam = e.camera.projectionMatrix.clone(), pos = e.camera.position.clone();
    expect(e.camera.view?.enabled ?? false).toBe(false);                            // the sub-pixel shift is gone again
    e.setSelection('hall'); settle();
    expect(e.post.sample).toHaveBeenCalledTimes(2 * n);
    expect(e.camera.projectionMatrix.equals(cam)).toBe(true); expect(e.camera.position.equals(pos)).toBe(true);
    e.dispose();
  });
  it('is not attempted while the shaft turns, and moving the pointer over the model without changing the part draws nothing', () => {
    const { e } = make();
    settle(); e.post = fakePost();
    e.setMotion(true, 1500);
    for (let i = 0; i < 90; i++) tick();
    expect(e.post.sample).not.toHaveBeenCalled();
    e.setMotion(false, null); settle();
    e.onMove({ clientX: 5, clientY: 5 }); settle();                                 // may name a part: that is a change and is drawn
    const drawn = e.frames;
    e.onMove({ clientX: 5, clientY: 5 }); settle();
    expect(e.frames).toBe(drawn);
    e.dispose();
  });
  it('waits for the graphics chip: never two averaged images under way, and a slow chip stops at the time limit of the preset', () => {
    const { e } = make();
    settle(); e.post = fakePost();
    let done = false;
    const gl = { isContextLost: () => false, fenceSync: vi.fn(() => ({})), flush() {}, deleteSync: vi.fn(), getSyncParameter: () => (done ? 'yes' : 'no'), SIGNALED: 'yes', SYNC_STATUS: 1, SYNC_GPU_COMMANDS_COMPLETE: 2 };
    e.renderer.getContext = () => gl;
    e.invalidate(); for (let i = 0; i < 20; i++) tick();
    expect(e.post.sample).toHaveBeenCalledTimes(1);                                 // still waiting for the first one
    const clock = vi.spyOn(performance, 'now'); let t = performance.now(); clock.mockImplementation(() => t);
    done = true; e.finishAt = t;
    for (let i = 0; i < 60 && queue.length; i++) { t += 200; tick(); }
    const n = e.post.sample.mock.calls.length;
    expect(n).toBeGreaterThanOrEqual(4); expect(n).toBeLessThan(QUALITY_PRESETS.balanced.samples);
    expect(queue).toHaveLength(0);
    clock.mockRestore(); e.dispose();
    expect(gl.deleteSync).toHaveBeenCalledTimes(gl.fenceSync.mock.calls.length);    // no fence is left behind
  });
  it('the lens of the Cinematic preset moves the camera only while averaging', () => {
    const { e } = make();
    settle(); e.post = fakePost();
    const seen = new Set(); e.post.sample = vi.fn((cam) => seen.add(cam.position.toArray().map((v) => v.toFixed(3)).join()));
    const home = e.camera.position.clone();
    e.setOptions({ quality: 'cinematic' }); settle();
    expect(seen.size).toBeGreaterThan(10);
    expect(e.camera.position.distanceTo(home)).toBeLessThan(1e-9);                  // mm: rounding of the orbit controls only
    e.dispose();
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
  it('quality presets change resolution and sampling only: Balanced is the default, an unknown name is ignored', () => {
    const { e } = make();
    expect(e.profile).toBe('balanced');
    const balanced = e.quality.max, tris = e.rig.meshes.length;
    e.setOptions({ quality: 'ultra' });
    expect(e.profile).toBe('ultra');
    expect(e.quality.max).toBeGreaterThanOrEqual(balanced);
    expect(e.quality.max).toBeLessThanOrEqual(3);
    e.setOptions({ quality: 'eco' });
    expect(e.profile).toBe('eco');
    expect(e.quality.max).toBe(1);
    e.setOptions({ quality: 'nope' });
    expect(e.profile).toBe('eco');
    expect(e.rig.meshes.length).toBe(tris);                                         // never the geometry
    e.dispose();
  });
  it('a snapshot draws one frame at a higher resolution and restores the live resolution', () => {
    const { e } = make();
    e.setOptions({ grid: true });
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

describe('the motor on its own and its parts', () => {
  const visible = (e) => new Set(e.rig.meshes.filter((m) => m.visible).map((m) => m.userData.sub || m.userData.part));
  it('subject Motor hides the rig and the screws of its bracket but no other motor part, keeps the identities, and the rig comes back complete', () => {
    const { e } = make();
    settle();
    const all = visible(e);
    e.setOptions({ subject: 'motor' }); settle();
    expect([...visible(e)].sort()).toEqual(MOTOR_PARTS.map((p) => p.id).filter((id) => id !== 'm-screws').sort());
    e.setOptions({ subject: 'rig' }); settle();
    expect(visible(e)).toEqual(all);
    e.dispose();
  });
  it('exploding and closing puts every node back exactly where it was; the turning parts keep their common axis', () => {
    const { e } = make();
    settle();
    const at = () => Object.fromEntries(Object.entries(e.rig.nodes).map(([k, n]) => [k, n.position.toArray()]));
    const before = at();
    e.setOptions({ explode: true }); settle();
    for (const n of ['rotor', 'disc', 'stator', 'rearBell', 'bearFront', 'bearRear']) expect(at()[n].slice(1)).toEqual(before[n].slice(1));   // along the shaft only
    expect(at().rotor[0]).toBeLessThan(at().stator[0]);
    e.setOptions({ explode: false }); settle();
    expect(at()).toEqual(before);
    e.dispose();
  });
  it('every motor label leads to a point on its own part, in the cutaway on the half that is left', () => {
    const { e } = make();
    settle();
    const tri = new Triangle(), v = [new Vector3(), new Vector3(), new Vector3()], near = new Vector3(), at = new Vector3();
    const gap = (id, p) => { let d = Infinity; at.fromArray(p); for (const m of e.rig.meshes.filter((x) => x.userData.sub === id)) { m.updateWorldMatrix(true, false); const P = m.geometry.attributes.position, I = m.geometry.index;
      for (let i = 0; i < I.count; i += 3) { v.forEach((w, k) => w.fromBufferAttribute(P, I.getX(i + k)).applyMatrix4(m.matrixWorld)); tri.set(...v); const s = tri.closestPointToPoint(at, near).distanceTo(at); if (s < d) d = s; } } return d; };
    for (const p of MOTOR_PARTS) for (const s of [p, p.alt].filter(Boolean)) expect(gap(p.id, s.anchor), p.id).toBeLessThan(0.6);
    e.setOptions({ subject: 'motor', cutaway: true }); settle();
    for (const p of MOTOR_PARTS.filter((x) => x.cut)) { const s = e.labelSpot(p, e.camera, [0, 0, 0], 0); expect(s.onCut).toBe(true); expect(gap(p.id, s.anchor), `${p.id} cut`).toBeLessThan(2);      // inside the solid: at most half the thickness of the magnets, the thickest of them
      expect(Math.abs(e.clip.distanceToPoint(at.fromArray(s.anchor)))).toBeLessThan(0.01); }
    for (const id of ['m-can', 'm-ring', 'm-endcap', 'm-magnets', 'm-brushes']) expect(e.pts.find((p) => p.id === id).back, id).toBe(false);      // a real false: undefined would flip the attribute
    e.setOptions({ cutaway: false }); settle(); expect(e.pts.find((p) => p.id === 'm-windings').back).toBe(true);      // closed: covered
    e.dispose();
  }, 30000);
  it('leaving an inside or an exploded view frames what is shown; a camera that already fits stays where it is', () => {
    const { e } = make();
    settle(); const dist = () => e.camera.position.distanceTo(e.controls.target), away = dist();
    e.setOptions({ cutaway: true }); settle(); e.view('internal', { instant: true }); e.userMoved = true; settle();
    expect(dist()).toBeLessThan(away * 0.4);
    e.setOptions({ cutaway: false, explode: true }); settle(); const open = dist();
    expect(open).toBeGreaterThan(away * 0.7);
    e.setOptions({ subject: 'motor' }); settle(); e.userMoved = true; const wide = dist();
    e.setOptions({ explode: false }); settle(); expect(dist()).toBeLessThan(wide * 0.7);
    e.setOptions({ subject: 'rig' }); settle();
    e.userMoved = true; const p = e.camera.position.clone();
    e.setOptions({ xray: true }); settle(); e.setOptions({ xray: false }); settle();
    expect(e.camera.position.distanceTo(p)).toBeLessThan(1e-6);
    e.dispose();
  });
  it('only the rotor and the disc turn', () => {
    const { e } = make();
    settle(); e.setMotion(true, 1200);
    for (let i = 0; i < 40; i++) tick();
    for (const [k, n] of Object.entries(e.rig.nodes)) expect(n.rotation.x !== 0, k).toBe(['rotor', 'disc'].includes(k));
    const turning = new Set(['rotor', 'disc'].flatMap((n) => e.rig.nodes[n].children.map((m) => m.userData.sub || m.userData.part)));
    expect([...turning].sort()).toEqual(['m-armature', 'm-commutator', 'm-shaft', 'm-windings', 's-disc', 's-magnet']);
    e.dispose();
  });
  it('a click names the whole motor in the assembled rig and the single part once the motor is alone, open or cut', () => {
    const { e } = make();
    expect(e.partLevel).toBe(false);
    for (const o of [{ subject: 'motor' }, { explode: true }, { cutaway: true }, { xray: true }]) { e.setOptions({ subject: 'rig', explode: false, cutaway: false, xray: false }); settle(); e.setOptions(o); expect(e.partLevel).toBe(true); }
    e.dispose();
  });
  it('X-ray swaps the outer parts to a see-through material and gives the real ones back', () => {
    const { e } = make();
    settle();
    const can = e.byPart['m-can'][0], real = can.material;
    e.setOptions({ xray: true });
    expect(can.material).not.toBe(real); expect(can.material.transparent).toBe(true); expect(can.material.depthWrite).toBe(false);
    expect(e.byPart['m-windings'][0].material.transparent).toBe(false);
    e.setOptions({ xray: false });
    expect(can.material).toBe(real);
    e.dispose();
  });
});

describe('studies show reported values only', () => {
  const color = (e, id) => e.byPart[id][0].material.color.getHexString();
  it('the thermal study colours the casing from the housing reading, never the inside, and nothing without a reading', () => {
    const { e } = make();
    settle();
    const can = color(e, 'm-can'), wind = color(e, 'm-windings');
    e.setOptions({ study: 'thermal' });
    expect(color(e, 'm-can')).toBe(can);
    e.setStudy({ housingC: 30, housingState: 'ok' }); const cool = color(e, 'm-can');
    e.setStudy({ housingC: 75, housingState: 'ok' }); const hot = color(e, 'm-can');
    expect(new Set([can, cool, hot]).size).toBe(3);
    expect(color(e, 'm-windings')).toBe(wind);
    const insulators = e.byPart['m-endcap'].filter((m) => m.userData.mat === 'moulded');
    expect(insulators.length).toBeGreaterThan(0);
    for (const m of insulators) expect(m.material.color.getHexString()).toBe(m.material.userData.baseColor.getHexString());     // plastic: not the measured housing
    e.setStudy({ housingC: 75, housingState: 'unavailable' }); expect(color(e, 'm-can')).toBe(can);
    e.setStudy({ housingC: 75, housingState: 'ok' }); e.setOptions({ study: null }); expect(color(e, 'm-can')).toBe(can);
    e.dispose();
  });
  it('the vibration study shakes only for a current value on a turning shaft, and leaves every part where it was', () => {
    const { e } = make();
    settle();
    const y = e.rig.nodes.can.position.y;
    e.setOptions({ study: 'vibration' });
    e.setStudy({ vibG: 0.2, vibState: 'ok' }); expect(e.shakeSize()).toBe(0);      // not turning
    e.setMotion(true, 1500); expect(e.shakeSize()).toBeGreaterThan(0);
    e.setStudy({ vibG: 0.2, vibState: 'stale' }); expect(e.shakeSize()).toBe(0);
    e.setStudy({ vibG: 0.2, vibState: 'ok' });
    let moved = false; for (let i = 0; i < 90; i++) { tick(); moved ||= e.rig.nodes.can.position.y !== y; }
    expect(moved).toBe(true);
    e.setMotion(false, null); settle();
    expect(e.rig.nodes.can.position.y).toBeCloseTo(y, 9);
    e.dispose();
  });
});

describe('exploring: every piece on its own', () => {
  const visible = (e) => new Set(e.rig.meshes.filter((m) => m.visible).flatMap((m) => [m.userData.part, m.userData.sub]).filter(Boolean));
  it('every listed component and piece is drawn, and its label sits on it', () => {
    const { e } = make(); settle();
    const at = new V3(), tri = new Triangle(), near = new V3();
    for (const c of Object.values(COMPONENT)) {
      const own = e.rig.meshes.filter((m) => e.isOf(m.userData, c.id));
      expect(own.length, c.id).toBeGreaterThan(0);
      if (c.kind === 'motorpart') continue;                                       // checked above, more tightly
      at.fromArray(c.anchor); let d = Infinity;
      for (const m of own) {
        m.updateWorldMatrix(true, false); const P = m.geometry.attributes.position, ix = m.geometry.index;
        for (let i = 0; i < (ix ? ix.count : P.count); i += 3) { for (const [k, q] of [[0, tri.a], [1, tri.b], [2, tri.c]]) q.fromBufferAttribute(P, ix ? ix.getX(i + k) : i + k).applyMatrix4(m.matrixWorld); const s = tri.closestPointToPoint(at, near).distanceTo(at); if (s < d) d = s; }
      }
      expect(d, c.id).toBeLessThan(5);
    }
    e.dispose();
  }, 30000);

  it('hiding, isolating and restoring work for components and for single pieces', () => {
    const { e } = make(); settle();
    const all = visible(e);
    e.setOptions({ hidden: ['ina'] }); expect(visible(e).has('ina')).toBe(false); expect(visible(e).has('hall')).toBe(true);
    e.setOptions({ hidden: ['motor'] }); expect([...visible(e)].filter((x) => x.startsWith('m-') || x === 'motor')).toEqual([]);
    expect(visible(e).has('s-disc')).toBe(true);                                 // the disc is not part of the motor
    e.setOptions({ hidden: ['s-magnet'] }); expect(visible(e).has('s-magnet')).toBe(false); expect(visible(e).has('s-disc')).toBe(true);
    e.setOptions({ hidden: [] }); expect(visible(e)).toEqual(all);
    e.setSelection('b-plate'); e.setOptions({ isolate: true }); expect(visible(e)).toEqual(new Set(['base', 'b-plate']));
    e.setOptions({ isolate: false }); expect(visible(e)).toEqual(all);
    e.dispose();
  });

  it('a click names the piece only while exploring; hidden pieces cannot be picked', () => {
    const { e } = make(); settle();
    const target = e.rig.meshes.find((m) => m.userData.sub === 'b-plate');
    const pick = () => { const was = e.ray.intersectObjects; e.ray.intersectObjects = (l) => (l.includes(target) ? [{ object: target, point: new V3(0, 0, 90), distance: 1 }] : []); const id = e.pickAt({ clientX: 1, clientY: 1 }); e.ray.intersectObjects = was; return id; };
    expect(pick()).toBe('base');
    e.setOptions({ explore: true }); expect(pick()).toBe('b-plate');
    e.setOptions({ hidden: ['b-plate'] }); expect(pick()).toBeNull();
    e.dispose();
  });

  it('inspecting a part moves the camera to a place from which it can be seen', () => {
    const { e } = make(); settle();
    for (const id of ['hall', 'oled', 'psu', 's-magnet']) { e.inspect(id); settle(); const c = COMPONENT[id].anchor; expect(e.controls.target.distanceTo(new V3(...c)), id).toBeLessThan(70); }
    const before = e.camera.position.clone(); e.setOptions({ hidden: ['psu'] }); settle(); e.inspect('psu'); settle();
    expect(e.camera.position.distanceTo(before)).toBeLessThan(1e-6);              // a hidden part is not looked for
    e.dispose();
  });
});

describe('the look of the parts', () => {
  it('selected and flagged parts keep their real colour: only an outline is added', () => {
    const { e } = make(); settle(); e.setStates({}, { hall: 'warn' }); expect(e.state.alerts.hall).toBe('warn'); e.setSelection('driver');
    for (const id of ['driver', 'hall']) for (const m of e.byPart[id]) { expect(m.material.emissive.getHex(), id).toBe(0); }
    expect(e.byPart.hall.some((m) => e.edgeCache.get(m)?.visible)).toBe(true);
    for (const m of e.byPart.driver) { expect(m.material.color.getHex()).toBe(m.material.userData.baseColor.getHex()); expect(e.edgeCache.get(m)?.visible).toBe(true); }
    e.dispose();
  });
  it('the rig stands on a bench; a picture of the model only leaves the bench out and keeps the shadow', () => {
    const { e } = make(); settle(); const { bench, floor } = e.stage, seen = [], draw = e.renderer.render;
    expect([bench.visible, floor.visible]).toEqual([true, false]);
    e.renderer.render = (...a) => { seen.push([bench.visible, floor.visible]); return draw.apply(e.renderer, a); };
    e.snapshot(1, { samples: 1, grid: false }); expect(seen.length).toBeGreaterThan(0); expect(seen.every(([b, f]) => !b && f)).toBe(true);
    seen.length = 0; e.snapshot(1, { samples: 1, background: '#fff' }); expect(seen.every(([b, f]) => b && !f)).toBe(true);
    expect([bench.visible, floor.visible]).toEqual([true, false]);
    e.setOptions({ subject: 'motor' }); expect(bench.position.y).toBe(floor.position.y); e.dispose();
  });
});

describe('numbers on the model', () => {
  it('in the first view the motor and the controller are not behind something, and covered ones are marked once the camera rests', () => {
    const { e, cb, host } = make(); Object.defineProperties(host, { clientWidth: { value: 1080 }, clientHeight: { value: 730 } }); e.resize(); e.setOptions({ explore: true }); e.view('iso', { instant: true }); settle();
    const pt = (id) => e.pts.find((p) => p.id === id);
    expect(pt('motor').covered).toBeFalsy(); expect(pt('controller').covered).toBeFalsy();
    expect(pt('buzzer').covered).toBe(true);                                      // it stands behind the pin rows from here
    const rays = vi.spyOn(e.ray, 'intersectObjects'); e.setMotion(true, 1200); for (let i = 0; i < 10; i++) tick();
    expect(rays.mock.calls.length).toBe(0);                                       // a turning shaft or a new frame does not repeat the test
    e.setOptions({ turntable: true }); for (let i = 0; i < 10; i++) tick(); expect(rays.mock.calls.length).toBe(0);
    expect(cb.onProject).toHaveBeenCalled(); e.dispose();
  });
  it('looking for a clear view takes at most 30 rays', () => {
    const { e } = make(); settle(); const rays = vi.spyOn(e.ray, 'intersectObjects');
    for (const id of Object.keys(COMPONENT)) { rays.mockClear(); e.inspect(id); expect(rays.mock.calls.length, id).toBeLessThanOrEqual(30); }
    e.dispose();
  });
});

describe('the moving drawings are kept apart from the reported motion', () => {
  it('a tour turns the shaft by itself, and leaves a stopped or frozen shaft exactly where it was', () => {
    const { e } = make(); settle();
    e.setMotion(true, 1200); for (let i = 0; i < 20; i++) tick();
    e.setMotion(false, null, false); settle(); const frozen = e.angle;
    e.setDemo('rotate'); for (let i = 0; i < 30; i++) tick();
    expect(Math.abs(e.angle - frozen)).toBeGreaterThan(0.2);
    expect(e.rig.nodes.disc.rotation.x).toBe(e.rig.nodes.rotor.rotation.x);
    e.setDemo(null); settle();
    expect(e.angle).toBe(frozen); expect(e.rig.nodes.rotor.rotation.x).toBe(frozen); expect(e.streams.meshes).toHaveLength(0);
    expect(queue).toHaveLength(0);                                                // and drawing stops again
    e.dispose();
  });
  it('a step without rotation does not turn anything, even while a speed is reported', () => {
    const { e } = make(); settle(); e.setMotion(true, 1200); const a = e.angle;
    e.setDemo('field'); for (let i = 0; i < 20; i++) tick();
    expect(e.angle).toBe(a); expect(e.streams.meshes.length).toBeGreaterThan(0);
    e.dispose();
  });
  it('the electrical-flow overlay follows a current reading only: still when stale or missing, gone when the wiring is not shown', () => {
    const { e } = make(); settle();
    const speeds = () => e.streams.list.map((s) => s.speed);
    e.setStudy({ amps: 1.2, ampsState: 'ok' }); expect(e.streams.list).toHaveLength(0);           // the overlay is off
    e.setOptions({ study: 'flow' }); expect(speeds().some((v) => v > 0)).toBe(true);
    e.setStudy({ amps: 1.2, ampsState: 'stale' }); expect(speeds().every((v) => v === 0)).toBe(true); settle(); expect(queue).toHaveLength(0);
    e.setStudy({ amps: null, ampsState: 'unavailable' }); expect(e.streams.list).toHaveLength(0);
    e.setStudy({ amps: 1.2, ampsState: 'ok' }); expect(e.streams.list.length).toBeGreaterThan(0);
    for (const o of [{ wiring: false }, { subject: 'motor' }, { hidden: ['harness'] }]) { e.setOptions(o); settle(); expect(e.streams.list, JSON.stringify(o)).toHaveLength(0); e.setOptions({ wiring: true, subject: 'rig', hidden: [] }); settle(); }
    e.setOptions({ explode: true }); settle(); expect(e.streams.list).toHaveLength(0);
    e.dispose();
  });
});
