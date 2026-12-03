// Rendering engine of the 3D Digital Twin (Three.js, no React). It owns one WebGLRenderer, the scene, the camera controller and the render loop.
// It is told what to show (selection, part tones, evidence alerts, reported motion, view options) and never decides any of it: no telemetry is read,
// derived or invented here, and nothing is sent anywhere. The shaft turns only while setMotion() says the source reports a valid, current speed.
//
// Rendering is on demand: a frame is drawn only when something changed (camera, selection, explode/cutaway, theme) or while the shaft animation
// runs. At most one animation frame is ever queued (schedule()), however many sources ask for one in the same frame. The loop stops when idle, when
// the canvas is off screen and when the page is hidden. dispose() frees every GPU resource it created.
import {
  Box3, Color, DirectionalLight, EdgesGeometry, GridHelper, HalfFloatType, HemisphereLight, LineBasicMaterial, LineSegments, Mesh,
  MOUSE, NeutralToneMapping, OrthographicCamera, PCFShadowMap, PerspectiveCamera, Plane, PlaneGeometry, PMREMGenerator, Quaternion, Raycaster, Scene, ShadowMaterial,
  Spherical, SRGBColorSpace, Vector2, Vector3, WebGLRenderer, WebGLRenderTarget, setConsoleFunction,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { GTAOPass } from 'three/addons/postprocessing/GTAOPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { buildRig, LED_LIT } from './assembly.js';
import { canvas2d, studioEnvironment } from './look.js';
import { QualityGovernor } from './quality.js';
import { AXIS, COMPONENT, EXPLODE, KEY_PRESENT, advanceAngle } from '../twinParts.js';

const D2R = Math.PI / 180;
export const TARGET = new Vector3(-12, 34, -8);           // centre of the rig the camera orbits by default
/** View presets: azimuth from +z towards +x and polar angle from +y (degrees). The front of the rig is its electronics side (-z). */
export const PRESETS = {
  iso: { az: 138, polar: 57, label: 'Isometric' },
  front: { az: 180, polar: 90, label: 'Front' },
  side: { az: 90, polar: 90, label: 'Side (shaft end)' },
  rear: { az: 0, polar: 90, label: 'Rear' },
  left: { az: 270, polar: 90, label: 'Left (rear bell end)' },
  top: { az: 180, polar: 0.05, label: 'Top' },
};
const LIMITS = { minDistance: 60, maxDistance: 1500, minZoom: 0.35, maxZoom: 8 };
const PAN_BOX = new Box3(new Vector3(-190, -20, -140), new Vector3(150, 140, 130));   // the orbit target never leaves the rig
const ORTHO_H = 160;                                                                   // half-height of the orthographic frustum at zoom 1
const ZERO3 = [0, 0, 0];
/** Largest change of the drawn shaft speed (rpm per second): a 0 -> 1500 rpm step takes about one second, a stop about as long. */
const ROTOR_ACCEL = 1500;
const COMPONENT_INDEX = Object.fromEntries(Object.keys(COMPONENT).map((id, i) => [id, i]));
const clamp01 = (v) => Math.min(1, Math.max(0, +v || 0));
const planeOff = (pl) => { pl.normal.set(0, -1, 0); pl.constant = 1e6; };        // a clipping plane that removes nothing
/** Section planes of the whole assembly: which side is kept and where the camera looks from (towards the removed side, onto the cut face). */
const SECTION_AXES = {
  x: { n: [-1, 0, 0], view: [125, 62], flipView: [235, 62] },      // keep x <= p: the shaft / disc end is removed
  y: { n: [0, -1, 0], view: [150, 32], flipView: [170, 82] },      // keep y <= p: everything above the plane is removed
  z: { n: [0, 0, 1], view: [160, 64], flipView: [20, 64] },        // keep z >= p: the electronics (front) side is removed
};
/** Sub-pixel offsets (in pixels) for accumulated still images: a rotated-grid pattern, so edges and the occlusion noise are averaged. */
const JITTER = [[0.125, 0.375], [-0.375, 0.125], [0.375, -0.125], [-0.125, -0.375], [0.3125, 0.3125], [-0.3125, -0.3125], [0.0625, -0.4375], [-0.4375, 0.0625]];
/** Data layer: which theme colour marks each reading status, and how strongly. 'none' (no reading) dims the part instead of tinting it. */
const LAYER = { live: ['ok', 0.2], sim: ['sim', 0.2], derived: ['derived', 0.18], stale: ['warn', 0.2], invalid: ['crit', 0.24] };

// Three.js logs the compiler notes some drivers (ANGLE on Direct3D) attach to programs that linked successfully. Only that informational message is
// dropped; everything else, including real shader errors, goes to the console unchanged.
setConsoleFunction((level, message, ...params) => {
  if (level === 'warn' && String(message).startsWith('THREE.WebGLProgram: Program Info Log')) return;
  (console[level] || console.log)(message, ...params);                       // eslint-disable-line no-console
});

// One WebGLRenderer is kept and lent to each mounted engine instead of creating one per mount. Three.js keeps a 'dispose' listener from every renderer
// on a few module-level placeholder textures, so a disposed renderer (with its GL context and canvas) can never be garbage collected; creating a new
// one on each visit to the twin would grow memory without bound. A second renderer is made only if the shared one is in use or its context died.
let shared = null;
function borrowRenderer() {
  if (shared && !shared.busy && !shared.renderer.getContext().isContextLost()) { shared.busy = true; return shared; }
  const canvas = document.createElement('canvas');
  canvas.className = 'tq-t3-canvas';
  const renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
  const lease = { renderer, canvas, busy: true };
  if (!shared || shared.busy === false || shared.renderer.getContext().isContextLost()) shared = lease;
  return lease;
}
function returnRenderer(lease, broken) {
  lease.busy = false;
  lease.canvas.remove();
  lease.canvas.style.cursor = '';
  if (lease === shared && !broken) return;                          // kept for the next mount, with its reflection map
  if (lease === shared) shared = null;
  try {
    if (!broken) { lease.env?.dispose?.(); lease.renderer.dispose(); }   // a context that was lost owns no live GPU objects: deleting them would only raise WebGL errors
    lease.env = null;
    lease.renderer.forceContextLoss();
  } catch { /* already lost */ }
}

const reducedMotion = () => { try { return !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches; } catch { return false; } };
const ease = (p) => 1 - (1 - p) ** 3;

export class TwinEngine {
  /**
   * host: the element the renderer's canvas fills (the canvas is attached here and detached on dispose; a lost context is never reused);
   * restore: a cameraState() of a previous engine to continue from (after a lost graphics context);
   * cb: { onPick(id, {double}), onHover(id, x, y), onProject(points), onStatus('ready' | 'lost' | 'restored'), onCamera(info) }
   */
  constructor({ host, restore = null, ...cb }) {
    // start-up timing marks (performance.now(), ms), exposed as data attributes so the start-up cost can be measured in the browser
    this.timing = { tStart: performance.now() };
    this.lease = borrowRenderer();                                   // throws when WebGL 2 cannot start: the page falls back to the 2D drawing
    const canvas = this.lease.canvas;
    host.prepend(canvas);
    this.canvas = canvas; this.host = host; this.cb = cb;
    this.reduced = reducedMotion();
    this.renderer = this.lease.renderer;
    const r = this.renderer;
    r.setRenderTarget(null);
    this.quality = new QualityGovernor(Math.min(window.devicePixelRatio || 1, 2));
    r.setPixelRatio(this.quality.ratio);
    r.outputColorSpace = SRGBColorSpace;
    r.toneMapping = NeutralToneMapping; r.toneMappingExposure = 1.05;      // Khronos PBR Neutral: true-to-material colours (status tints stay recognisable)
    r.shadowMap.enabled = true; r.shadowMap.type = PCFShadowMap; r.shadowMap.autoUpdate = false;
    r.localClippingEnabled = true;
    r.setClearColor(0x000000, 0);

    // Production builds do not read back every program's compile status: each read is a synchronous wait on the GPU process, which is what held the
    // page still while the shaders compiled. Development builds keep three's shader diagnostics.
    if (r.debug) r.debug.checkShaderErrors = !!import.meta.env?.DEV;

    this.scene = new Scene();
    this.scene.environmentIntensity = 0.95;
    // Studio reflections (soft boxes and strip lights): metal reads as machined metal, not grey plastic. Made in compileAhead() (in the background
    // when the browser can compile shaders in parallel) and kept with the shared renderer, so a revisit of the twin does not make it again.

    const hemi = new HemisphereLight(0xe6edf7, 0x23272e, 0.28);
    const key = new DirectionalLight(0xfff8f0, 2.6);                    // warm key from above-front-left
    key.position.set(-150, 340, -270); key.target.position.copy(TARGET);
    key.castShadow = true;
    Object.assign(key.shadow.camera, { left: -230, right: 230, top: 200, bottom: -200, near: 50, far: 900 });
    // 4096 px: measured A/B on Intel UHD, 2048 px saved no start-up time (the cost is elsewhere), so the crisper map stays
    key.shadow.mapSize.set(4096, 4096); key.shadow.bias = -0.0003; key.shadow.normalBias = 0.45; key.shadow.radius = 6;   // drawn only when something moved
    const rim = new DirectionalLight(0xd6e2ff, 1.1); rim.position.set(240, 170, 330);                                   // cool rim separating the parts from the floor
    const fill = new DirectionalLight(0xe8eeff, 0.45); fill.position.set(320, 90, -160);                               // lifts the shadow side of the electronics
    this.scene.add(hemi, key, key.target, rim, fill);
    this.lights = [hemi, key, rim, fill];

    // Clipping: every part carries the same two planes, so a part with and without a section shares one shader program. The motor section (through
    // the shaft axis) cuts only the motor's solids, the X / Y / Z section cuts the whole assembly; parts the motor section must not cut carry a
    // plane that never moves in its place. All three remove nothing until a section is switched on.
    this.clip = new Plane(new Vector3(0, -1, 0), 1e6);
    this.clipSection = new Plane(new Vector3(0, -1, 0), 1e6);
    this.clipNone = new Plane(new Vector3(0, -1, 0), 1e6);
    this.rig = buildRig({ clipping: { motor: this.clip, section: this.clipSection, none: this.clipNone } });
    Object.assign(this.timing, this.rig.marks);
    this.timing.tRig = performance.now();
    this.scene.add(this.rig.root);
    this.byPart = {};
    for (const m of this.rig.meshes) (this.byPart[m.userData.part] ||= []).push(m);
    this.bounds = new Box3();                                          // the assembled rig (without the USB lead), for the section positions
    for (const m of this.rig.meshes) if (m.userData.mat !== 'usb') this.bounds.expandByObject(m);

    this.shadowPlane = new Mesh(new PlaneGeometry(1400, 1400), new ShadowMaterial({ opacity: 0.22 }));
    this.shadowPlane.rotation.x = -Math.PI / 2; this.shadowPlane.position.y = -16.05; this.shadowPlane.receiveShadow = true;
    this.gridMinor = new GridHelper(900, 90); this.gridMajor = new GridHelper(900, 18);
    // single-colour grid lines (setTheme sets the colour); decided here, before the programs are compiled ahead, so no recompile follows
    for (const [g, o] of [[this.gridMinor, 0.18], [this.gridMajor, 0.34]]) { g.position.y = -16; g.material.transparent = true; g.material.opacity = o; g.material.depthWrite = false; g.material.vertexColors = false; }
    this.scene.add(this.shadowPlane, this.gridMinor, this.gridMajor);

    this.persp = new PerspectiveCamera(32, 1, 2, 8000);
    this.ortho = new OrthographicCamera(-ORTHO_H, ORTHO_H, ORTHO_H, -ORTHO_H, -4000, 8000);
    this.camera = this.persp;
    this.controls = new OrbitControls(this.persp, canvas);
    this.doc = canvas.getRootNode();                                   // where OrbitControls registered its key listeners (the document)
    // zoomToCursor: the point under the pointer stays put while zooming (inspection zooms into what is being looked at, as in CAD viewers)
    Object.assign(this.controls, { enableDamping: true, dampingFactor: this.reduced ? 0.35 : 0.12, rotateSpeed: 0.8, panSpeed: 0.9, zoomSpeed: 0.9, screenSpacePanning: true,
      zoomToCursor: true, maxPolarAngle: Math.PI / 2, ...LIMITS });
    this.controls.mouseButtons = { LEFT: MOUSE.ROTATE, MIDDLE: MOUSE.DOLLY, RIGHT: MOUSE.PAN };
    this._onCtrlChange = () => { this.clampTarget(); this.invalidate(); };
    this._onCtrlStart = () => { this.tween = null; this.userMoved = true; this.moveSeq = (this.moveSeq || 0) + 1; };
    this.controls.addEventListener('change', this._onCtrlChange);
    this.controls.addEventListener('start', this._onCtrlStart);

    this.state = { selected: null, hover: null, tones: {}, alerts: {}, spinning: false, rpm: null, explode: 0, explodeTarget: 0, exploded: false, explodeAmount: 1,
      isolate: false, cutaway: false, section: 'axis', sectionPos: null, sectionFlip: false, layer: false, edges: false, ortho: false, theme: null,
      wiring: true, leds: {}, keyTone: null, keyTarget: 0, keyPos: 0, motionKnown: true };
    this.shownRpm = 0;                                        // the speed the shaft is drawn at: eased towards the reported speed, never jumps
    this.angle = 0; this.frames = 0; this.raf = 0; this.dirty = true; this.visible = true; this.lost = false;
    this.tick = (t) => { this.raf = 0; this.frame(t); };
    this.projKey = new Float64Array(22); this.reproject = true; this.lastReport = 0; this.rect = null;
    this.pts = Object.keys(COMPONENT).map((id) => ({ id, x: 0, y: 0, inView: false, back: false }));
    this.ray = new Raycaster(); this.ndc = new Vector2(); this.pointer = null; this.down = null;
    this.edgeCache = new Map();
    this._v = new Vector3(); this._n = new Vector3(); this._c = new Vector3(); this._c2 = new Vector3(); this._q = new Quaternion();
    this.axes = [{ id: 'x', dir: [1, 0, 0] }, { id: 'y', dir: [0, 1, 0] }, { id: 'z', dir: [0, 0, 1] }].map((a) => ({ ...a, x: 0, y: 0, z: 0 }));

    this.post = this.makePost();
    this.bind();
    this.resize();
    this.view('iso', { instant: true });
    if (restore) this.restoreCamera(restore);
    r.shadowMap.needsUpdate = true;
    this.compileAhead();
  }

  /**
   * Compile every shader program before the first frame, without blocking the page: with KHR_parallel_shader_compile the driver compiles them on its
   * own threads (in parallel) while the page stays responsive; the first frame is drawn when they are ready, complete with ambient occlusion. Without
   * the extension (or with a stand-in renderer) the first frame compiles them as before.
   */
  async compileAhead() {
    const r = this.renderer;
    const ready = () => { this.timing.tCompiled = performance.now(); this.compiling = false; this.cb.onStatus?.('ready'); this.invalidate(); };
    if (typeof r.compileAsync !== 'function' || !r.extensions?.has?.('KHR_parallel_shader_compile')) { this.makeEnvironment(); this.aoWarm = false; ready(); return; }
    this.compiling = true;
    // compiled while a render target is bound: the frames (and the reflection map) are drawn into one (no tone mapping, linear output; OutputPass
    // finishes the image), so these are the same programs the frames use
    const rt = this.post?.target || new WebGLRenderTarget(1, 1, { type: HalfFloatType });
    const start = (scene, camera) => { r.setRenderTarget(rt); try { return r.compileAsync(scene, camera); } finally { r.setRenderTarget(null); } };
    try {
      // The reflection map is made directly: measured on Intel UHD, compiling its shaders ahead (warmEnvironment) only added ~450 ms of waiting,
      // because its cost is the GPU filtering work, not the compile. It is made once per renderer and re-used on every later visit.
      this.makeEnvironment();
      const jobs = [start(this.scene, this.camera)];                     // the scene's materials need the reflection map to exist (it is part of their programs)
      if (this.post) {
        const { ao } = this.post, quad = new PlaneGeometry(2, 2);
        const warm = new Scene();
        for (const m of [ao.gtaoMaterial, ao.pdMaterial, ao.blendMaterial, ao.normalMaterial]) if (m) warm.add(new Mesh(quad, m));
        jobs.push(start(warm, this.persp).finally(() => { warm.clear(); quad.dispose(); }));
      }
      this.aoWarm = !!this.post;
      // never wait forever: a driver that does not report completion (or a context lost mid-compile) falls back to compiling on the first frame
      this.compileJobs = Promise.all(jobs).catch(() => {});            // dispose() waits for this: freeing programs that are still compiling makes the driver log GL errors
      let waitTimer = 0;
      await Promise.race([
        this.compileJobs,
        new Promise((r) => { waitTimer = setTimeout(r, 8000); }),
      ]).finally(() => clearTimeout(waitTimer));
    } catch { if (!this.env && !this.disposed) this.makeEnvironment(); /* compiling ahead is only an optimisation */ }
    if (rt !== this.post?.target) rt.dispose();
    if (!this.disposed) ready();
  }
  /** The studio reflection map: made once per renderer (it does not depend on the scene) and kept with it; disposed with the renderer. */
  makeEnvironment() {
    if (!this.lease.env) {
      const p = this.pmrem ||= new PMREMGenerator(this.renderer);
      this.envScene ||= studioEnvironment();
      this.lease.env = p.fromScene(this.envScene, 0.02);
    }
    if (this.envScene) { this.envScene.traverse((o) => { o.geometry?.dispose?.(); o.material?.dispose?.(); }); this.envScene = null; }
    if (this.pmrem) { this.pmrem.dispose(); this.pmrem = null; }       // its blur / GGX materials and ping-pong target are only needed to make the map
    this.envTarget = this.lease.env;
    this.env = this.envTarget.texture;
    this.scene.environment = this.env;
    this.timing.tEnv = performance.now();
  }

  /**
   * Ambient occlusion (GTAO) for still frames: contact shading where parts meet (boards on stand-offs, the can in its cradle, wires on the base),
   * which is what makes an assembly read as solid objects. Only on a real WebGL 2 renderer; a stand-in renderer (tests) or any failure draws
   * directly as before. While the view moves or the shaft turns frames are drawn directly (see render()), and the still frame that follows gets it.
   */
  makePost() {
    const r = this.renderer;
    if (!r.capabilities?.isWebGL2) return null;
    try {
      const target = new WebGLRenderTarget(1, 1, { type: HalfFloatType, samples: 4 });
      const composer = new EffectComposer(r, target);
      const render = new RenderPass(this.scene, this.persp);
      const ao = new GTAOPass(this.scene, this.persp, 1, 1);
      ao.updateGtaoMaterial({ radius: 26, distanceExponent: 1.3, thickness: 18, scale: 2.2, samples: 16, distanceFallOff: 1 });
      ao.updatePdMaterial({ lumaPhi: 10, depthPhi: 2, normalPhi: 3, radius: 6, rings: 2, samples: 16 });
      ao.blendIntensity = 1;
      const out = new OutputPass();
      composer.addPass(render); composer.addPass(ao); composer.addPass(out);
      return { composer, target, render, ao, out };
    } catch { return null; }
  }
  /**
   * Quality profile. 'low' = Low Power (30 fps cap, no occlusion); 'balanced' (default) = device pixel ratio up to 2, occlusion on still frames;
   * 'ultra' = supersampled still frames (up to 1.5x the device ratio, at most 3) and more occlusion samples. Only resolution and sampling change.
   */
  setQuality(profile) {
    if (profile === this.profile) return;
    this.profile = profile;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const max = profile === 'ultra' ? Math.min(3, dpr * 1.5) : dpr;
    this.quality = new QualityGovernor(max);
    this.post?.ao.updateGtaoMaterial({ samples: profile === 'ultra' ? 24 : 16 });
    if (this.w) this.setPixelRatio(this.quality.ratio);
    this.invalidate();
  }
  /**
   * Presentation still of the current view, as a PNG data URL. Drawn at `scale` x the current resolution (the long edge at most 4096 px) and
   * accumulated over `samples` sub-pixel-shifted frames (anti-aliasing and occlusion noise averaged, like a progressive renderer's still). `background`
   * (a CSS colour) fills behind the model, otherwise it is transparent; `decorate(ctx, { pts, scale, width, height })` draws annotations on top,
   * from the anchors projected for this exact view. Nothing leaves the page. The live view returns to its normal resolution straight after.
   */
  snapshot(scale = 2, { samples = 8, background = null, decorate = null, grid = true } = {}) {
    const prev = this.renderer.getPixelRatio();
    const grids = [this.gridMinor, this.gridMajor], shown = grids.map((g) => g.visible);
    if (!grid) for (const g of grids) g.visible = false;              // product-style still: the floor shadow stays, the grid goes
    const ratio = Math.max(prev, Math.min(prev * scale, 4096 / Math.max(this.w || 1, this.h || 1), 4));
    this.setPixelRatio(ratio);
    this.updateClip();
    const W = this.canvas.width, H = this.canvas.height;
    const out = canvas2d(W, H);
    const n = out ? Math.max(1, Math.min(samples, JITTER.length)) : 1;
    const cam = this.camera;
    for (let i = 0; i < n; i++) {
      if (n > 1) cam.setViewOffset(W, H, JITTER[i][0], JITTER[i][1], W, H);
      this.render(this.aoAllowed());
      if (out) { out.g.globalAlpha = 1 / (i + 1); out.g.drawImage(this.canvas, 0, 0); }   // running mean, read in the same task as the draw
    }
    if (n > 1) { cam.clearViewOffset(); if (cam === this.persp) { cam.aspect = (this.w || 1) / (this.h || 1); cam.updateProjectionMatrix(); } }   // setViewOffset rewrote the aspect
    let url = null;
    if (out) {
      out.g.globalAlpha = 1;
      if (decorate) { this.reproject = true; this.project(); decorate(out.g, { pts: this.pts, scale: ratio, width: W, height: H }); }
      if (background) { out.g.globalCompositeOperation = 'destination-over'; out.g.fillStyle = background; out.g.fillRect(0, 0, W, H); out.g.globalCompositeOperation = 'source-over'; }
      url = out.c.toDataURL('image/png');
    }                                                                  // without a 2D canvas (test DOM) the frame is drawn but no image is made
    grids.forEach((g, i) => { g.visible = shown[i]; });
    this.setPixelRatio(prev);
    this.reproject = true;
    this.invalidate();
    return url;
  }
  aoAllowed() { return !!this.post && !this.lowPower && !this.state.cutaway && this.camera === this.persp; }
  /**
   * Render the scene once: a still frame with occlusion through the composer, every other frame (moving, Low Power, sections, ortho) straight to the
   * canvas. Measured on Intel UHD at device pixel ratio 1.5: sending the moving frames through the composer's half-float multisampled target too
   * cost ~40 % of the frame rate (shaft turning: 57–71 fps against 112–115 fps drawn directly).
   */
  render(ao) {
    const info = this.renderer.info;
    if (info && 'autoReset' in info) { info.autoReset = false; info.reset?.(); }   // statistics of the whole frame (scene + every pass), not just the last pass
    if (this.post && ao) { this.post.render.camera = this.camera; this.post.composer.render(); }
    else this.renderer.render(this.scene, this.camera);
  }
  /**
   * The programs for frames drawn straight to the canvas (tone mapping in the material shaders) differ from the composer's. They are compiled in the
   * background once the first (occlusion) frame is up, so the first orbit does not stall on them.
   */
  compileDirect() {
    const r = this.renderer;
    if (this.disposed || this.lost || this.directWarm || !this.post || typeof r.compileAsync !== 'function' || !r.extensions?.has?.('KHR_parallel_shader_compile')) return;
    this.directWarm = true;
    try { r.setRenderTarget(null); r.compileAsync(this.scene, this.camera).catch(() => {}); } catch { /* only an optimisation */ }
  }
  /** Draw one frame: with ambient occlusion when the view is still, without while it moves. */
  draw(moving) {
    // without programs compiled ahead the very first frame skips the occlusion, so the model appears before those shaders are compiled
    const ao = !moving && (this.frames > 0 || this.aoWarm) && this.aoAllowed();
    this.render(ao);
    this.drewAO = ao;
    if (!this.timing.tFirst) {
      this.timing.tFirst = performance.now();
      this.directWarmTimer = setTimeout(() => { this.directWarmTimer = 0; this.compileDirect(); }, 0);
    }   // after the first frame is on screen
    if (ao && !this.timing.tAo) this.timing.tAo = performance.now();
    if (this.canvas.dataset) this.canvas.dataset.ao = this.post ? (ao ? 'on' : 'off') : 'unavailable';   // inspectable: was the last frame drawn with ambient occlusion
  }
  setPixelRatio(ratio) {
    this.renderer.setPixelRatio(ratio); this.renderer.setSize(this.w, this.h, false);
    if (this.post) { this.post.composer.setPixelRatio(ratio); this.post.composer.setSize(this.w, this.h); }
  }

  /** Camera, projection and framing state, so a replacement engine can continue where this one stopped. */
  cameraState() {
    return { position: this.camera.position.toArray(), target: this.controls.target.toArray(), zoom: this.camera.zoom, ortho: this.camera === this.ortho, preset: this.preset, userMoved: !!this.userMoved };
  }
  restoreCamera(s) {
    if (s.ortho) { this.state.ortho = true; this.switchCamera(true); }
    this.camera.position.fromArray(s.position); this.controls.target.fromArray(s.target);
    this.camera.zoom = s.zoom; this.camera.updateProjectionMatrix(); this.camera.lookAt(this.controls.target);
    this.tween = null; this.controls.update();
    this.preset = s.preset; this.userMoved = s.userMoved;
  }
  /** Jump running transitions (explode) to their end state. */
  settle() { const s = this.state; if (s.explode !== s.explodeTarget) this.applyExplode(s.explodeTarget); this.invalidate(); }

  // ---------------------------------------------------------------- lifecycle

  bind() {
    const c = this.canvas;
    // A lost context invalidates every GPU object (buffers, programs, the reflection map). On restore the owner replaces this engine with a fresh one
    // on a new canvas instead of patching the old objects back in.
    this.onLost = (e) => { e.preventDefault(); this.lost = true; this.wasLost = true; cancelAnimationFrame(this.raf); this.raf = 0; this.cb.onStatus?.('lost'); };
    this.onRestored = () => { this.cb.onStatus?.('restored'); };
    this.onMove = (e) => { const b = this.canvasRect(); this.pointer = { x: e.clientX - b.left, y: e.clientY - b.top }; this.pickDirty = true; this.invalidate(); };
    this.onLeave = () => { this.pointer = null; this.setHover(null); };
    this.onDown = (e) => { this.down = { x: e.clientX, y: e.clientY, t: performance.now() }; };
    this.onUp = (e) => {
      const d = this.down; this.down = null;
      if (!d || e.button !== 0 || Math.hypot(e.clientX - d.x, e.clientY - d.y) > 5 || performance.now() - d.t > 600) return;
      const id = this.pickAt(e.clientX, e.clientY);
      if (id) this.cb.onPick?.(id, { double: false });
    };
    this.onDbl = (e) => { const id = this.pickAt(e.clientX, e.clientY); if (id) { this.cb.onPick?.(id, { double: true }); this.focus(id); } };
    c.addEventListener('webglcontextlost', this.onLost);
    c.addEventListener('webglcontextrestored', this.onRestored);
    c.addEventListener('pointermove', this.onMove);
    c.addEventListener('pointerleave', this.onLeave);
    c.addEventListener('pointerdown', this.onDown);
    c.addEventListener('pointerup', this.onUp);
    c.addEventListener('dblclick', this.onDbl);
    this.ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => this.resize()) : null;
    this.ro?.observe(this.host);
    this.io = typeof IntersectionObserver !== 'undefined' ? new IntersectionObserver(([en]) => { this.visible = en.isIntersecting; this.rect = null; if (this.visible) { this.last = null; this.invalidate(); } }) : null;
    this.io?.observe(this.host);
    this.onVis = () => {
      if (document.hidden) {
        if (this.raf) {
          cancelAnimationFrame(this.raf);
          this.raf = 0;
        }
      } else {
        this.last = null;
        this.invalidate();
      }
    };
    document.addEventListener('visibilitychange', this.onVis);
    this.onScroll = () => { this.rect = null; };                  // the canvas moved on screen: re-read its rectangle on the next pointer event
    window.addEventListener('scroll', this.onScroll, { capture: true, passive: true });
  }

  dispose() {
    this.disposed = true;
    cancelAnimationFrame(this.raf);
    this.raf = 0;
    clearTimeout(this.pendingTimer);
    clearTimeout(this.directWarmTimer);
    this.pendingTimer = 0;
    this.directWarmTimer = 0;
    if (this.idleId && typeof cancelIdleCallback === 'function') { cancelIdleCallback(this.idleId); this.idleId = 0; }
    const c = this.canvas;
    c.removeEventListener('webglcontextlost', this.onLost); c.removeEventListener('webglcontextrestored', this.onRestored);
    c.removeEventListener('pointermove', this.onMove); c.removeEventListener('pointerleave', this.onLeave);
    c.removeEventListener('pointerdown', this.onDown); c.removeEventListener('pointerup', this.onUp); c.removeEventListener('dblclick', this.onDbl);
    document.removeEventListener('visibilitychange', this.onVis);
    window.removeEventListener('scroll', this.onScroll, { capture: true });
    this.ro?.disconnect(); this.io?.disconnect();
    this.ro = null; this.io = null;
    // OrbitControls removes its document key listeners from canvas.getRootNode(); once the canvas is detached that is no longer the document, and the
    // forgotten listener would keep the controls, the canvas and the viewport DOM alive. Remove them from the document they were added to.
    for (const [type, fn] of [['keydown', this.controls._interceptControlDown], ['keyup', this.controls._interceptControlUp]]) if (fn) this.doc?.removeEventListener?.(type, fn, { capture: true });
    this.controls.removeEventListener('change', this._onCtrlChange);
    this.controls.removeEventListener('start', this._onCtrlStart);
    this.controls.dispose();
    this.cb = {};
    if (this.wasLost) {                                   // its GPU objects died with the old context: deleting them would only raise WebGL errors
      this.host = null;
      returnRenderer(this.lease, true);
      return;
    }
    // GPU teardown. While programs are still compiling in the background it waits (bounded) for that to settle; deleting a program the driver is still
    // compiling raises GL_INVALID_VALUE warnings. The renderer lease is returned only after the teardown.
    const teardown = () => this.freeGpu();
    if (this.compiling && this.compileJobs) {
      let tWait = 0;
      Promise.race([
        this.compileJobs,
        new Promise((r) => { tWait = setTimeout(r, 8000); }),
      ]).finally(() => clearTimeout(tWait)).then(teardown, teardown);
      return;
    }
    teardown();
  }

  freeGpu() {
    this.rig.dispose();
    for (const l of this.edgeCache.values()) { l.geometry.dispose(); l.material.dispose(); }
    this.edgeCache.clear();
    this.byPart = {};
    this.shadowPlane.geometry.dispose(); this.shadowPlane.material.dispose();
    for (const g of [this.gridMinor, this.gridMajor]) g.dispose();
    if (this.post) { const p = this.post; p.ao.dispose(); p.out.dispose(); p.composer.dispose(); p.target.dispose(); this.post = null; }
    // the reflection map belongs to the renderer lease (kept for the next mount, disposed with the renderer: see returnRenderer); only the
    // generator and the studio scene, if still held (disposed while compiling), are this engine's
    this.pmrem?.dispose();
    this.pmrem = null;
    this.envScene?.traverse((o) => { o.geometry?.dispose?.(); o.material?.dispose?.(); });
    this.envScene = null;
    for (const l of this.lights) { if (l.shadow?.dispose) l.shadow.dispose(); else l.shadow?.map?.dispose(); }
    this.lights.length = 0;
    this.scene.environment = null;
    this.scene.clear();
    this.env = null;
    this.envTarget = null;
    this.host = null;
    this.doc = null;
    this.renderer.renderLists.dispose();
    this.renderer.info.reset();
    returnRenderer(this.lease, false);                                // the renderer is kept for the next mount; everything this engine made is freed
  }

  resize() {
    const w = Math.max(1, this.host.clientWidth), h = Math.max(1, this.host.clientHeight);
    if (w === this.w && h === this.h) return;
    this.w = w; this.h = h; this.rect = null; this.reproject = true;
    this.renderer.setSize(w, h, false);
    if (this.post) { this.post.composer.setPixelRatio(this.renderer.getPixelRatio()); this.post.composer.setSize(w, h); }
    this.persp.aspect = w / h; this.persp.updateProjectionMatrix();
    const a = w / h;
    Object.assign(this.ortho, { left: -ORTHO_H * a, right: ORTHO_H * a, top: ORTHO_H, bottom: -ORTHO_H }); this.ortho.updateProjectionMatrix();
    if (this.preset && !this.userMoved) this.view(this.preset, { instant: true });         // keep the preset framed until the user takes over
    this.invalidate();
  }

  /**
   * Queue the next frame unless one is already queued: one frame per display refresh, never a second loop. Visibility only gates the open-ended
   * shaft animation (see frame()); a change, a camera tween, damping or the explode animation always gets its frames, so a stale "off screen"
   * report can never freeze the view.
   */
  schedule() {
    if (this.raf || this.disposed || this.lost || document.hidden) return;
    this.raf = requestAnimationFrame(this.tick);
  }
  invalidate() { this.dirty = true; this.schedule(); }
  /** Markers or callouts were added or changed in the DOM: position them on the next frame even if the camera is still. */
  requestProjection() { this.reproject = true; this.invalidate(); }
  canvasRect() { return (this.rect ||= this.canvas.getBoundingClientRect()); }

  // ---------------------------------------------------------------- state from the React layer

  setSelection(id) { if (this.state.selected === id) return; this.state.selected = id; this.applyHighlight(); if (this.state.isolate) this.applyIsolation(true); this.requestProjection(); }
  setStates(tones, alerts) { this.state.tones = tones || {}; this.state.alerts = alerts || {}; this.applyHighlight(); this.invalidate(); }
  /** Telemetry: only a change of motion needs a frame; a new speed while already turning is picked up by the running loop. */
  setMotion(spinning, rpm, known = true) {
    const was = this.state.spinning, wasKnown = this.state.motionKnown;
    this.state.spinning = !!spinning; this.state.rpm = spinning ? rpm : null; this.state.motionKnown = known !== false;
    if (was !== this.state.spinning || wasKnown !== this.state.motionKnown) this.invalidate();
  }
  /**
   * Indicators, from the reported state only. leds: { ledHall: 'on' | 'off' | 'unknown', ... } (anything but 'on' is drawn unlit); key: null (at rest) or a tone
   * ('ok' | 'crit' | 'info' | 'sim') when an RFID event is being shown, which also slides the key to the reader. Sets state; creates no geometry or material.
   */
  setIndicators(leds, key) {
    const s = this.state;
    s.leds = leds || {};
    s.keyTone = key || null; s.keyTarget = key ? 1 : 0;
    if (this.reduced) { s.keyPos = s.keyTarget; this.applyExplode(s.explode); }
    this.applyHighlight(); this.invalidate();
  }
  setTheme(theme) {
    this.state.theme = theme;
    this.colors = Object.fromEntries(['accent', 'crit', 'stop', 'warn', 'info', 'sim', 'ok', 'derived'].map((k) => [k, new Color(theme[k] || theme.accent || theme.crit)]));
    const minor = new Color(theme.grid), major = new Color(theme.gridMajor);
    this.gridMinor.material.color.copy(minor); this.gridMajor.material.color.copy(major);
    this.shadowPlane.material.opacity = theme.dark ? 0.42 : 0.2;
    for (const l of this.edgeCache.values()) l.material.color.set(l.userData.sel ? theme.accent : theme.edge);
    this.applyHighlight(); this.invalidate();
  }
  /**
   * View options. explode / explodeAmount: the exploded view at a fraction (0..1) of the documented explode offsets (never beyond them);
   * cutaway + section ('axis' = the motor cut through its shaft axis, or 'x' | 'y' | 'z' = the whole assembly cut by an axis-aligned plane at
   * sectionPos, 0..1 of the assembly's extent, sectionFlip keeps the other side); layer: tint the sensor parts by the status of their readings
   * (from setStates); lowPower / ultra: quality profile; inset: room kept free for the callout columns.
   */
  setOptions({ explode, explodeAmount, isolate, cutaway, section, sectionPos, sectionFlip, layer, edges, ortho, inset, lowPower, ultra, wiring }) {
    const s = this.state;
    if (wiring !== undefined && !!wiring !== s.wiring) { s.wiring = !!wiring; this.applyExplode(s.explode); this.applyIsolation(false); }
    if (lowPower !== undefined && lowPower !== s.lowPower) { s.lowPower = !!lowPower; this.lowPower = !!lowPower; this.invalidate(); }
    if (lowPower !== undefined || ultra !== undefined) this.setQuality(s.lowPower ? 'low' : ultra ? 'ultra' : 'balanced');
    if (inset !== undefined && inset !== this.inset) { this.inset = inset; if (!this.userMoved) this.view(this.preset || 'iso', { instant: this.frames === 0 }); }
    const toggled = explode !== undefined && !!explode !== s.exploded;
    if (toggled) s.exploded = !!explode;
    if (explodeAmount !== undefined) s.explodeAmount = clamp01(explodeAmount);
    const target = s.exploded ? s.explodeAmount : 0;
    if (target !== s.explodeTarget) {
      s.explodeTarget = target;
      this.explodeSeq = toggled ? this.moveSeq : -1;                 // switching the view refits the camera when the parts arrive; dragging the amount does not
      if (this.reduced) this.applyExplode(target);
    }
    if (isolate !== undefined && isolate !== s.isolate) { s.isolate = isolate; this.applyIsolation(true); }
    const kind = section !== undefined && ['axis', 'x', 'y', 'z'].includes(section) ? section : s.section;
    const aimed = kind !== s.section || (sectionFlip !== undefined && !!sectionFlip !== s.sectionFlip);
    if (kind !== s.section) { s.section = kind; if (sectionPos === undefined) s.sectionPos = null; }
    if (sectionPos !== undefined) s.sectionPos = sectionPos === null ? null : clamp01(sectionPos);
    if (sectionFlip !== undefined) s.sectionFlip = !!sectionFlip;
    if (cutaway !== undefined && cutaway !== s.cutaway) {
      s.cutaway = cutaway;
      if (cutaway) this.aimSection(); else { planeOff(this.clip); planeOff(this.clipSection); }
    } else if (s.cutaway && aimed) this.aimSection();
    this.applyCaps();
    if (layer !== undefined && !!layer !== s.layer) { s.layer = !!layer; this.applyHighlight(); }
    if (edges !== undefined && edges !== s.edges) { s.edges = edges; this.applyEdges(); }
    if (ortho !== undefined && ortho !== s.ortho) { s.ortho = ortho; this.switchCamera(ortho); }
    this.invalidate();
  }

  /** Section plane position (0..1 of the assembly's extent along its axis); by default through the shaft axis (y, z) or the middle (x). */
  sectionFraction(axis = this.state.section) { return this.state.sectionPos != null ? this.state.sectionPos : this.sectionDefault(axis); }
  sectionDefault(axis) {
    if (!['x', 'y', 'z'].includes(axis)) return null;
    const b = this.bounds, lo = b.min[axis], hi = b.max[axis];
    const at = axis === 'y' ? AXIS.y : axis === 'z' ? AXIS.z : (lo + hi) / 2;
    return hi > lo ? clamp01((at - lo) / (hi - lo)) : 0.5;
  }
  /** Turn the camera towards the cut face of the current section. */
  aimSection() {
    const s = this.state;
    if (s.isolate && s.selected) return;
    if (s.section === 'axis') {                                      // the motor section: from the front quarter, where the bracket does not hide the cut
      const az = 208, polar = 66; this.goTo({ az, polar, ...this.frameBox(this.fitBox('motor'), az, polar) }); return;
    }
    const ax = s.section, [az, polar] = SECTION_AXES[ax][s.sectionFlip ? 'flipView' : 'view'];
    // frame what is left: the assembly's box cut at the plane, on the kept side
    const box = this.fitBox(null), p = this.sectionAt(ax), keepLow = (SECTION_AXES[ax].n['xyz'.indexOf(ax)] < 0) !== s.sectionFlip;
    if (keepLow) box.max[ax] = Math.max(box.min[ax] + 20, Math.min(box.max[ax], p + 4)); else box.min[ax] = Math.min(box.max[ax] - 20, Math.max(box.min[ax], p - 4));
    this.goTo({ az, polar, ...this.frameBox(box, az, polar) });
  }
  /** Section faces: the back faces of the cut solids, shown for the parts the current section cuts (and only the isolated part when isolating). */
  applyCaps() {
    const s = this.state;
    const show = (part) => !s.isolate || !s.selected || part === s.selected;
    for (const c of this.rig.caps) c.visible = s.cutaway && (s.section !== 'axis' || c.userData.cut) && show(c.userData.part);   // caps cast no shadow: the shadow map stays
  }
  /** What the section currently is, for the page (no dimensions: the model is illustrative). */
  sectionInfo() { const s = this.state; return { on: s.cutaway, kind: s.section, pos: s.section === 'axis' ? null : this.sectionFraction(), flip: s.sectionFlip }; }

  // ---------------------------------------------------------------- camera

  switchCamera(ortho) {
    const from = this.camera, to = ortho ? this.ortho : this.persp;
    if (from === to) return;
    const dist = from === this.persp ? from.position.distanceTo(this.controls.target) : null;
    to.position.copy(from.position); to.quaternion.copy(from.quaternion); to.up.copy(from.up);
    if (ortho) { to.zoom = Math.min(LIMITS.maxZoom, Math.max(LIMITS.minZoom, ORTHO_H / (dist * Math.tan((this.persp.fov * D2R) / 2)))); }
    else {                                                        // keep the apparent size when going back to perspective
      const d = ORTHO_H / from.zoom / Math.tan((this.persp.fov * D2R) / 2);
      const dir = this._v.copy(from.position).sub(this.controls.target).normalize();
      to.position.copy(this.controls.target).addScaledVector(dir, Math.min(LIMITS.maxDistance, Math.max(LIMITS.minDistance, d)));
    }
    to.updateProjectionMatrix();
    this.camera = to; this.controls.object = to; this.controls.update();
  }

  /**
   * Framing of a box seen from (az, polar): the target re-centred on the box's projection, the perspective distance that keeps all eight corners in
   * the frustum and the orthographic zoom that does the same. The free area excludes the callout columns (inset), so the cards do not cover the model.
   */
  frameBox(box, az, polar) {
    const inset = (this.w || 0) >= 440 ? this.inset || 0 : 0;                // narrow views show no callout columns
    const aspect = Math.max(0.35, ((this.w || 1) - 2 * inset) / (this.h || 1));
    const tanV = Math.tan((this.persp.fov * D2R) / 2), tanH = tanV * aspect;
    const th = az * D2R, ph = Math.max(polar, 0.05) * D2R;
    const dir = new Vector3(Math.sin(ph) * Math.sin(th), Math.cos(ph), Math.sin(ph) * Math.cos(th));        // target -> camera
    const right = new Vector3(Math.cos(th), 0, -Math.sin(th));
    const up = new Vector3().crossVectors(right, dir.clone().negate()).normalize();
    const c0 = box.getCenter(new Vector3());
    const corners = [];
    for (const x of [box.min.x, box.max.x]) for (const y of [box.min.y, box.max.y]) for (const z of [box.min.z, box.max.z]) corners.push(new Vector3(x, y, z).sub(c0));
    const xs = corners.map((v) => v.dot(right)), ys = corners.map((v) => v.dot(up));
    const cx = (Math.max(...xs) + Math.min(...xs)) / 2, cy = (Math.max(...ys) + Math.min(...ys)) / 2;
    const target = c0.clone().addScaledVector(right, cx).addScaledVector(up, cy);
    let dist = 0, halfH = 1;
    for (const v of corners) {
      const x = v.dot(right) - cx, y = v.dot(up) - cy, z = v.dot(dir);
      dist = Math.max(dist, z + Math.max(Math.abs(x) / tanH, Math.abs(y) / tanV));
      halfH = Math.max(halfH, Math.abs(y), Math.abs(x) / aspect);
    }
    // perspective refinement: project the corners for real, re-centre on their screen bounds and rescale so the box fills ~90% of the free area
    const abs = corners.map((v) => v.clone().add(c0));
    for (let k = 0; k < 4; k++) {
      const P = target.clone().addScaledVector(dir, dist);
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (const c of abs) {
        const d = c.clone().sub(P), z = Math.max(1, -d.dot(dir));
        const nx = d.dot(right) / (z * tanH), ny = d.dot(up) / (z * tanV);
        x0 = Math.min(x0, nx); x1 = Math.max(x1, nx); y0 = Math.min(y0, ny); y1 = Math.max(y1, ny);
      }
      target.addScaledVector(right, ((x0 + x1) / 2) * dist * tanH).addScaledVector(up, ((y0 + y1) / 2) * dist * tanV);
      dist *= Math.max((x1 - x0) / 2, (y1 - y0) / 2) / 0.9;
    }
    return { target, dist: Math.min(LIMITS.maxDistance, Math.max(LIMITS.minDistance, dist)), zoom: Math.min(LIMITS.maxZoom, Math.max(LIMITS.minZoom, ORTHO_H / (halfH * 1.07))) };
  }

  /** Move the camera to a preset view (framing the visible parts). */
  view(name, { instant = false } = {}) {
    const p = PRESETS[name] || PRESETS.iso;
    this.goTo({ az: p.az, polar: p.polar, ...this.frameBox(this.fitBox(null), p.az, p.polar) }, instant);
    this.preset = name; this.userMoved = false;
  }

  /** Frame the visible assembly (or one part) from the current direction. */
  fit(part = null) {
    const sph = new Spherical().setFromVector3(this._v.copy(this.camera.position).sub(this.controls.target));
    const az = sph.theta / D2R, polar = sph.phi / D2R;
    this.goTo({ az, polar, ...this.frameBox(this.fitBox(part), az, polar) });
  }
  focus(id) { if (this.byPart[id]) this.fit(id); }
  reset() { this.view('iso'); }

  /** Box to frame: the visible parts (the USB lead leaving the base is ignored), padded so a single small part is not framed edge to edge. */
  fitBox(part) {
    const box = new Box3();
    for (const m of this.rig.meshes) if (m.visible && (part ? m.userData.part === part : m.userData.mat !== 'usb')) box.expandByObject(m);
    if (box.isEmpty()) box.setFromCenterAndSize(TARGET, new Vector3(300, 120, 220));
    const s = box.getSize(new Vector3()), min = part ? 30 : 80;
    if (part) box.expandByScalar(Math.max(s.x, s.y, s.z) * 0.14);                 // breathing room around a single part
    return box.expandByVector(new Vector3(Math.max(0, (min - s.x) / 2), Math.max(0, (min - s.y) / 2), Math.max(0, (min - s.z) / 2)));
  }

  goTo({ target, az, polar, dist, zoom }, instant = false) {
    const cam = this.camera, ctl = this.controls;
    this.moveSeq = (this.moveSeq || 0) + 1;
    // finish any inertia from the last drag first, so the damping and the tween never drive the camera at the same time
    const damp = ctl.enableDamping; ctl.enableDamping = false; ctl.update(); ctl.enableDamping = damp;
    const to = { target: new Vector3().copy(target), sph: new Spherical(this.camera === this.persp ? dist : cam.position.distanceTo(ctl.target) || dist, polar * D2R, az * D2R), zoom };
    to.target.clamp(PAN_BOX.min, PAN_BOX.max);
    if (this.camera !== this.persp) to.sph.radius = Math.max(400, dist);
    const from = { target: ctl.target.clone(), sph: new Spherical().setFromVector3(this._v.copy(cam.position).sub(ctl.target)), zoom: cam.zoom };
    let dTheta = to.sph.theta - from.sph.theta;                    // shortest way round
    dTheta = Math.atan2(Math.sin(dTheta), Math.cos(dTheta));
    to.sph.theta = from.sph.theta + dTheta;
    // t0 is taken from the first frame's own timestamp (see stepTween), so the tween and the frame loop read one clock: mixing performance.now()
    // here with the requestAnimationFrame timestamp there could start a tween "in the future" and stall it when the two clocks disagree.
    this.tween = { from, to, t0: null, dur: instant || this.reduced ? 0 : 520 };
    if (this.tween.dur === 0) this.stepTween(0);
    this.invalidate();
  }

  stepTween(now) {
    const tw = this.tween; if (!tw) return false;
    if (tw.t0 === null) tw.t0 = now;                               // the tween starts on the frame that first draws it
    const p = tw.dur ? Math.min(1, Math.max(0, (now - tw.t0) / tw.dur)) : 1, k = ease(p);
    const { from, to } = tw, ctl = this.controls, cam = this.camera;
    ctl.target.lerpVectors(from.target, to.target, k);
    const s = new Spherical(from.sph.radius + (to.sph.radius - from.sph.radius) * k, from.sph.phi + (to.sph.phi - from.sph.phi) * k, from.sph.theta + (to.sph.theta - from.sph.theta) * k);
    s.makeSafe();
    cam.position.setFromSpherical(s).add(ctl.target);
    if (cam === this.ortho) { cam.zoom = from.zoom + (to.zoom - from.zoom) * k; cam.updateProjectionMatrix(); }
    cam.lookAt(ctl.target);
    if (p >= 1) { this.tween = null; ctl.update(); }
    return true;
  }

  /** Keyboard camera moves: orbit by degrees, pan by a fraction of the view, zoom by a factor. */
  nudge({ orbit, pan, zoom }) {
    this.tween = null;
    this.nudgedAt = performance.now();                                 // keyboard steps count as camera motion for a moment (see frame())
    const ctl = this.controls, cam = this.camera;
    const off = this._v.copy(cam.position).sub(ctl.target);
    const s = new Spherical().setFromVector3(off);
    if (orbit) { s.theta -= orbit[0] * D2R; s.phi = Math.min(ctl.maxPolarAngle, Math.max(0.01, s.phi - orbit[1] * D2R)); }
    if (zoom) {
      if (cam === this.persp) s.radius = Math.min(LIMITS.maxDistance, Math.max(LIMITS.minDistance, s.radius / zoom));
      else { cam.zoom = Math.min(LIMITS.maxZoom, Math.max(LIMITS.minZoom, cam.zoom * zoom)); cam.updateProjectionMatrix(); }
    }
    cam.position.setFromSpherical(s).add(ctl.target);
    if (pan) {
      const span = cam === this.persp ? s.radius * Math.tan((this.persp.fov * D2R) / 2) : ORTHO_H / cam.zoom;
      const right = this._n.setFromMatrixColumn(cam.matrix, 0).multiplyScalar(pan[0] * span);
      const up = this._c.setFromMatrixColumn(cam.matrix, 1).multiplyScalar(pan[1] * span);
      ctl.target.add(right).add(up); cam.position.add(right).add(up);
    }
    ctl.update();
  }

  clampTarget() {
    const t = this.controls.target;
    if (PAN_BOX.containsPoint(t)) return;
    const before = t.clone(); t.clamp(PAN_BOX.min, PAN_BOX.max);
    this.camera.position.add(before.sub(t).negate());
  }

  cameraInfo() {
    const s = new Spherical().setFromVector3(this._v.copy(this.camera.position).sub(this.controls.target));
    return { az: Math.round((((s.theta / D2R) % 360) + 360) % 360), polar: Math.round(s.phi / D2R), dist: Math.round(s.radius), zoom: +this.camera.zoom.toFixed(2), ortho: this.camera === this.ortho };
  }

  // ---------------------------------------------------------------- appearance

  applyHighlight() {
    const { selected, hover, alerts, theme, layer, tones } = this.state;
    if (!theme) return;
    const accent = this.colors.accent;
    for (const m of this.rig.meshes) {
      const part = m.userData.part, mat = m.material;
      const alert = alerts[part];
      // data layer: the status of the part's own readings, as decided by the mode mapping (live / simulated / derived / stale / invalid / none)
      const status = layer ? tones[part] : undefined;
      let col = null, k = 0;
      if (part === selected) { col = accent; k = 0.18; }                         // restrained tint: the outline carries the selection, the material stays readable
      else if (part === hover) { col = accent; k = 0.09; }
      else if (alert) { col = this.colors[alert] || this.colors.crit; k = 0.07; }   // evidence-backed alert only: a faint steady tint plus an outline
      else if (status && LAYER[status]) { col = this.colors[LAYER[status][0]] || this.colors.accent; k = LAYER[status][1]; }
      if (col) mat.emissive.copy(col).multiplyScalar(k); else mat.emissive.setRGB(0, 0, 0);
      const ledMat = m.userData.mat;
      if (LED_LIT[ledMat] && this.state.leds[ledMat] === 'on') mat.emissive.set(LED_LIT[ledMat]).multiplyScalar(1.15);     // reported healthy: lit. Anything else stays dark
      else if (part === 'rfidKey' && this.state.keyTone && this.colors[this.state.keyTone]) mat.emissive.copy(this.colors[this.state.keyTone]).multiplyScalar(0.3);
      mat.color.copy(mat.userData.baseColor);
      if (selected && part !== selected && !this.state.isolate) mat.color.multiplyScalar(theme.dark ? 0.62 : 0.78);   // the selection stays bright
      else if (layer && part !== selected && (status === undefined || status === 'none')) mat.color.multiplyScalar(theme.dark ? 0.6 : 0.72);   // no reading of its own: recedes
    }
    this.applyEdges();
  }

  edgesFor(mesh) {
    let l = this.edgeCache.get(mesh);
    if (!l) {
      l = new LineSegments(new EdgesGeometry(mesh.geometry, 28), new LineBasicMaterial({ color: this.state.theme?.edge || '#222', transparent: true, opacity: 0.55 }));
      l.raycast = () => {}; l.userData = { sel: false };
      if (mesh.material.clippingPlanes) l.material.clippingPlanes = mesh.material.clippingPlanes;
      mesh.add(l); this.edgeCache.set(mesh, l);
    }
    return l;
  }

  applyEdges() {
    const { edges, selected, theme, alerts } = this.state;
    for (const m of this.rig.meshes) {
      const sel = m.userData.part === selected, alert = !sel && alerts[m.userData.part];
      const hide = (!edges && !sel && !alert) || (m.userData.node === 'harness' && !sel);   // cables have no useful feature edges
      if (hide) { const l = this.edgeCache.get(m); if (l) { l.visible = false; l.userData.shown = false; } continue; }
      const l = this.edgesFor(m);
      l.visible = true; l.userData.sel = sel; l.userData.shown = true;
      if (theme) l.material.color.set(sel ? theme.accent : alert ? theme[alert] || theme.crit : theme.edge);
      l.material.opacity = sel || alert ? 0.95 : 0.5;
    }
  }

  applyIsolation(refit) {
    const { isolate, selected } = this.state;
    const show = (part) => !isolate || !selected || part === selected;
    for (const m of this.rig.meshes) m.visible = show(m.userData.part) && !(m.userData.node === 'harness' && (this.state.explode > 0.02 || !this.state.wiring));
    this.renderer.shadowMap.needsUpdate = true;
    this.applyCaps();
    if (refit) this.fit(isolate && selected ? selected : null);
    this.applyHighlight();
  }

  applyExplode(f) {
    this.state.explode = f;
    for (const [name, g] of Object.entries(this.rig.nodes)) {
      const e = EXPLODE[name] || [0, 0, 0];
      const k = name === 'rfidKey' ? this.state.keyPos : 0;       // the key slides to the reader while an RFID event is shown
      g.position.set(g.userData.base.x + e[0] * f + KEY_PRESENT[0] * k, g.userData.base.y + e[1] * f + KEY_PRESENT[1] * k, g.userData.base.z + e[2] * f + KEY_PRESENT[2] * k);
    }
    const hideWires = f > 0.02 || !this.state.wiring;
    for (const m of this.byPart.harness || []) m.visible = !hideWires && (!this.state.isolate || this.state.selected === 'harness');
    this.renderer.shadowMap.needsUpdate = true;
  }

  updateClip(moving = false) {
    const s = this.state;
    if (!s.cutaway) { planeOff(this.clip); planeOff(this.clipSection); }
    else if (s.section !== 'axis') {                                   // whole assembly, axis-aligned plane at the chosen position
      planeOff(this.clip);
      const ax = s.section, p = this.sectionAt(ax);
      const [nx, ny, nz] = SECTION_AXES[ax].n, f = s.sectionFlip ? -1 : 1;
      this.clipSection.normal.set(nx * f, ny * f, nz * f);
      this.clipSection.constant = -this.clipSection.normal.getComponent('xyz'.indexOf(ax)) * p;   // the plane passes through p on its axis
    } else {
      planeOff(this.clipSection);
      // Section through the shaft axis, removing the half that faces the camera, so the inside is always visible.
      const n = this._n.set(0, this.camera.position.y - AXIS.y, this.camera.position.z - AXIS.z);
      if (n.lengthSq() < 1e-6) n.set(0, 0, 1);
      n.normalize();
      const a = this._c.set(0, AXIS.y, AXIS.z);
      this.clip.normal.copy(n).negate(); this.clip.constant = n.dot(a);
    }
    // The shadows are clipped too (a removed part casts none): redraw the shadow map when a plane moved. The motor section's plane follows the
    // camera, so while the view moves that redraw waits for the still frame (a 4096 px shadow pass per orbit frame halved the frame rate).
    const last = (this._clipLast ||= [new Plane(), new Plane()]);
    if (!last[0].equals(this.clip) || !last[1].equals(this.clipSection)) {
      const motorOnly = last[1].equals(this.clipSection);
      last[0].copy(this.clip); last[1].copy(this.clipSection);
      if (motorOnly && moving) this.shadowPending = true; else this.renderer.shadowMap.needsUpdate = true;
    } else if (this.shadowPending && !moving) { this.shadowPending = false; this.renderer.shadowMap.needsUpdate = true; }
  }
  /** World coordinate of the X / Y / Z section plane on its axis. */
  sectionAt(ax) { const b = this.bounds; return b.min[ax] + (b.max[ax] - b.min[ax]) * this.sectionFraction(ax); }

  // ---------------------------------------------------------------- picking

  pickAt(clientX, clientY) {
    const b = this.canvasRect();
    this.ndc.set(((clientX - b.left) / b.width) * 2 - 1, -((clientY - b.top) / b.height) * 2 + 1);
    this.ray.setFromCamera(this.ndc, this.camera);
    const hits = this.ray.intersectObjects(this.rig.meshes.filter((m) => m.visible), false);
    for (const h of hits) {
      const planes = h.object.material.clippingPlanes;
      if (this.state.cutaway && planes && planes.some((pl) => pl.distanceToPoint(h.point) < 0)) continue;   // clicked where the section removed material
      return h.object.userData.part;
    }
    return null;
  }

  setHover(id, x, y) {
    if (id === this.state.hover) { if (id) this.cb.onHover?.(id, x, y); return; }
    this.state.hover = id;
    this.canvas.style.cursor = id ? 'pointer' : '';
    this.applyHighlight(); this.invalidate();
    this.cb.onHover?.(id, x, y);
  }

  // ---------------------------------------------------------------- loop

  frame(now) {
    if (this.disposed || this.lost || (typeof document !== 'undefined' && document.hidden)) return;
    if (this.compiling) return;                                       // shader programs still compiling in the background: compileAhead() asks for the first frame
    if (this.lowPower && this.last != null) {
      const minInterval = 1000 / 30 - 2; // ~30 fps cap in low-power mode
      if (now - this.last < minInterval) {
        this.schedule();
        return;
      }
    }
    const dt = this.last == null ? 0 : (now - this.last) / 1000;
    this.last = now;
    let active = false;                                               // finite motion: tween, damping, explode
    if (this.stepTween(now)) active = true;
    if (this.controls.update()) active = true;                       // damping still settling
    const s = this.state;
    if (s.explode !== s.explodeTarget) {
      const step = Math.min(1, dt / 0.6);
      const next = s.explodeTarget > s.explode ? Math.min(s.explodeTarget, s.explode + step) : Math.max(s.explodeTarget, s.explode - step);
      this.applyExplode(next); active = true;
      // refit to the new layout, unless another camera move (a preset, the section view, a focus) was asked for while the parts were moving
      if (next === s.explodeTarget && this.moveSeq === this.explodeSeq && (s.isolate || !this.userMoved)) this.fit(s.isolate ? s.selected : null);
    }
    if (s.keyPos !== s.keyTarget) {
      const step = Math.min(1, dt / 0.7);
      s.keyPos = s.keyTarget > s.keyPos ? Math.min(s.keyTarget, s.keyPos + step) : Math.max(s.keyTarget, s.keyPos - step);
      this.applyExplode(s.explode); active = true; this.reproject = true;
    }
    // Drawn speed: follows the reported speed with a limited acceleration, so a step in the telemetry is not a visual jump. While the motion is UNKNOWN
    // (stale or lost telemetry) the shaft is frozen where it is: it is neither kept turning nor slowed down, because neither would be a measurement.
    const goal = s.spinning && s.rpm > 0 ? s.rpm : 0;
    if (s.motionKnown && this.shownRpm !== goal) {
      const step = ROTOR_ACCEL * Math.min(dt, 0.1);
      this.shownRpm = goal > this.shownRpm ? Math.min(goal, this.shownRpm + step) : Math.max(goal, this.shownRpm - step);
      if (this.shownRpm !== goal || goal > 0) active = true;                           // easing towards the reported speed: keep drawing
    }
    const spin = s.motionKnown && this.shownRpm > 0.5 && !this.reduced && this.visible;          // the open-ended animation runs only while the viewport is on screen
    if (spin) {
      this.angle = advanceAngle(this.angle, this.shownRpm, dt);
      this.rig.nodes.rotor.rotation.x = this.angle; this.rig.nodes.disc.rotation.x = this.angle;
    }
    const continuous = active || spin;
    if (this.pickDirty && this.pointer && !this.down) {
      this.pickDirty = false;
      const b = this.canvasRect();
      this.setHover(this.pickAt(b.left + this.pointer.x, b.top + this.pointer.y), this.pointer.x, this.pointer.y);
    }
    if (continuous && dt > 0) {                                       // continuous drawing: let a slow device trade resolution for fluency
      const ratio = this.quality.frame(dt * 1000);
      if (ratio !== this.renderer.getPixelRatio()) this.setPixelRatio(ratio);
    }
    if (this.dirty || continuous) {
      this.dirty = false;
      // the camera (or the parts) are moving, including a burst of keyboard steps; a turning shaft alone is not
      this.updateClip(active || performance.now() - (this.nudgedAt || -1e9) < 250);
      this.draw(continuous);
      this.frames += 1;
      this.project();
    }
    if (continuous || this.dirty) { this.schedule(); this.report(false); return; }
    // the scene is now still: draw it once more at full resolution if it was reduced (and with ambient occlusion if the last frame was a moving one),
    // report the final state, and stop
    this.last = null;
    this.prewarmEdges();
    if (this.quality.idle()) { this.setPixelRatio(this.quality.ratio); this.invalidate(); }
    else if (!this.drewAO && this.aoAllowed()) this.invalidate();     // the still frame with occlusion
    else if (this.shadowPending && !this.pendingTimer) {             // a shadow redraw that waited for the camera to settle (after a keyboard burst: 250 ms)
      this.pendingTimer = setTimeout(() => { this.pendingTimer = 0; this.nudgedAt = 0; this.invalidate(); }, 260);
    }
    this.report(true);
  }

  /**
   * Build the feature-edge outlines of every part while the browser is idle, so the first selection of a part or switching on Edges does not compute
   * them in the middle of an interaction. They stay hidden (and are not uploaded to the GPU) until needed.
   */
  prewarmEdges() {
    if (this.prewarmed || this.idleId || this.disposed || this.lost || (typeof document !== 'undefined' && document.hidden) || !this.visible || typeof requestIdleCallback !== 'function') return;
    const todo = this.rig.meshes.filter((m) => m.userData.node !== 'harness' && !this.edgeCache.has(m));
    const work = (deadline) => {
      this.idleId = 0;
      if (this.disposed || this.lost) return;
      while (todo.length && deadline.timeRemaining() > 3) { const l = this.edgesFor(todo.pop()); if (!l.userData.shown) l.visible = false; }
      if (todo.length) { this.idleId = requestIdleCallback(work, { timeout: 2000 }); return; }
      this.prewarmed = true;
      // compile the outline shaders (plain and section-clipped) now, so the first selection does not stall on a shader compile
      const lines = [...this.edgeCache.values()];
      const plain = lines.find((l) => !l.material.clippingPlanes), clipped = lines.find((l) => l.material.clippingPlanes);
      const warm = new Scene();
      for (const l of [plain, clipped]) if (l) warm.add(new LineSegments(l.geometry, l.material));
      if (!warm.children.length) return;
      const r = this.renderer;
      try {
        if (this.post) r.setRenderTarget(this.post.target);           // the variant the composer's frames use
        if (typeof r.compileAsync === 'function') r.compileAsync(warm, this.camera).catch(() => {}).finally(() => warm.clear());
        else { r.compile(warm, this.camera); warm.clear(); }
      } catch { warm.clear(); /* compiling ahead is only an optimisation */ } finally { r.setRenderTarget(null); }
    };
    this.idleId = requestIdleCallback(work, { timeout: 2000 });
  }

  /** Camera and renderer statistics for the page (data attributes): at most five times a second while animating, and once when the loop stops. */
  report(force) {
    const now = performance.now();
    if (!force && now - this.lastReport < 200) return;
    this.lastReport = now;
    const info = this.renderer.info;
    this.cb.onCamera?.({ ...this.cameraInfo(), frames: this.frames, calls: info.render.calls, triangles: info.render.triangles, geometries: info.memory.geometries,
      textures: info.memory.textures, programs: info.programs?.length ?? 0, ratio: this.renderer.getPixelRatio(), timing: this.timing });
  }

  /**
   * Screen positions of the component anchors, for the DOM markers and callouts. Skipped when the camera, the viewport size, the explode factor and
   * the visibility rules are unchanged (the turning shaft moves no anchor), so a still camera causes no DOM writes.
   */
  project() {
    const cam = this.camera, f = this.state.explode, k = this.projKey, m = cam.matrixWorld.elements;
    const vals = [this.w, this.h, cam.zoom, f, this.state.isolate ? 1 : 0, this.state.selected ? COMPONENT_INDEX[this.state.selected] ?? -2 : -1];
    let same = !this.reproject;
    for (let i = 0; i < 16; i++) { if (k[i] !== m[i]) same = false; k[i] = m[i]; }
    for (let i = 0; i < 6; i++) { if (k[16 + i] !== vals[i]) same = false; k[16 + i] = vals[i]; }
    if (same) return;
    this.reproject = false;
    const camDir = this._c2.set(0, 0, 1).applyQuaternion(cam.quaternion);
    for (const pt of this.pts) {
      const c = COMPONENT[pt.id], e = EXPLODE[c.node] || ZERO3;
      const kk = c.node === 'rfidKey' ? this.state.keyPos : 0;
      const p = this._v.set(c.anchor[0] + e[0] * f + KEY_PRESENT[0] * kk, c.anchor[1] + e[1] * f + KEY_PRESENT[1] * kk, c.anchor[2] + e[2] * f + KEY_PRESENT[2] * kk);
      const view = cam === this.ortho ? camDir : this._c.copy(cam.position).sub(p).normalize();
      const facing = this._n.fromArray(c.normal).normalize().dot(view);
      p.project(cam);
      const shown = !this.state.isolate || !this.state.selected || this.state.selected === pt.id;
      pt.x = ((p.x + 1) / 2) * this.w; pt.y = ((1 - p.y) / 2) * this.h; pt.back = facing < -0.15;
      pt.inView = p.z < 1 && Math.abs(p.x) <= 1.02 && Math.abs(p.y) <= 1.02 && shown && !(pt.id === 'harness' && f > 0.02);
    }
    // orientation indicator: the rig's x / y / z axes in screen space (x right, y up, z towards the viewer), from the camera's rotation only
    const inv = this._q.copy(cam.quaternion).invert();
    for (const a of this.axes) { const v = this._v.set(...a.dir).applyQuaternion(inv); a.x = v.x; a.y = v.y; a.z = v.z; }
    this.cb.onProject?.(this.pts, this.w, this.h, this.axes);
  }
}
