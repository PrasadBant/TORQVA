// Rendering engine of the 3D Digital Twin (Three.js, no React). It owns one WebGLRenderer, the scene, the camera controller and the render loop.
// It is told what to show (selection, part tones, evidence alerts, reported motion, view options) and never decides any of it: no telemetry is read,
// derived or invented here, and nothing is sent anywhere. The shaft turns only while setMotion() says the source reports a valid, current speed.
//
// Rendering is on demand: a frame is drawn only when something changed (camera, selection, explode/cutaway, theme) or while the shaft animation
// runs. Once nothing moves, the picture is finished over a fixed number of further frames (pipeline.js: averaged images give smooth edges and soft
// shadows) and drawing stops. At most one animation frame is ever queued (schedule()), however many sources ask for one in the same frame. The loop
// stops when idle, when the canvas is off screen and when the page is hidden. dispose() frees every GPU resource it created.
import {
  Box3, Color, EdgesGeometry, GridHelper, HalfFloatType, LineBasicMaterial, LineSegments, Mesh,
  MOUSE, NeutralToneMapping, OrthographicCamera, PCFShadowMap, PerspectiveCamera, Plane, PlaneGeometry, PMREMGenerator, Quaternion, Raycaster, Scene,
  Spherical, SRGBColorSpace, Vector2, Vector3, Vector4, WebGLRenderTarget, setConsoleFunction,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { buildRig, LED_LIT } from './assembly.js';
import { canvas2d } from './look.js';
import { Pipeline, sampleOffsets } from './pipeline.js';
import { DEFAULT_QUALITY, QUALITY_PRESETS, isQuality } from './presets.js';
import { QualityGovernor } from './quality.js';
import { createStage, twinStudio } from './stage.js';
import { DEMOS, DEMO_TURN, Streams, flowStreams } from './streams.js';
import { studyColor } from './studies.js';
import { XRAY_PARTS, createGhost, setGhostTheme } from './xray.js';
import { createRendererPool } from '../rendererPool.js';
import { AXIS, COMPONENT, EXPLODE, KEY_PRESENT, advanceAngle } from '../twinParts.js';

const D2R = Math.PI / 180;
export const TARGET = new Vector3(-12, 34, -8);           // centre of the rig the camera orbits by default
/** View presets: azimuth from +z towards +x and polar angle from +y (degrees). The front of the rig is its electronics side (-z). */
export const PRESETS = {
  iso: { az: 192, polar: 63, label: 'Isometric' },
  front: { az: 180, polar: 90, label: 'Front' },
  side: { az: 90, polar: 90, label: 'Side (shaft end)' },
  rear: { az: 0, polar: 90, label: 'Rear' },
  left: { az: 270, polar: 90, label: 'Left (rear bell end)' },
  top: { az: 180, polar: 0.05, label: 'Top' },
  internal: { az: 214, polar: 66, label: 'Internal', part: 'm-commutator', k: 1.7 },      // the commutator and brushes; needs a cutaway, X-ray or exploded view to be visible
};
/** The motor on its own opens on its output end, the side with the most to see. */
const MOTOR_ISO = { az: 144, polar: 66 };
const LIMITS = { minDistance: 24, maxDistance: 1500, minZoom: 0.35, maxZoom: 8 };
const PAN_BOX = new Box3(new Vector3(-260, -20, -140), new Vector3(210, 170, 130));   // the orbit target never leaves the rig (its exploded motor included)
const ORTHO_H = 160;                                                                   // half-height of the orthographic frustum at zoom 1
const ZERO3 = [0, 0, 0];
const COMPONENT_INDEX = Object.fromEntries(Object.keys(COMPONENT).map((id, i) => [id, i]));
/** Is this the piece of the motor (and not of another component)? */
const ofMotor = (sub) => !!sub && sub.startsWith('m-');
/** What the visibility rule needs to know of each component: its owner and piece, as the meshes carry them. */
const OWNER = Object.fromEntries(Object.values(COMPONENT).map((c) => [c.id, c.id === 'motor' ? { part: 'motor', sub: 'm-' } : c.parent ? { part: c.id === 'm-shaft' ? 'shaft' : c.parent, sub: c.id } : { part: c.id, sub: null }]));
/** Meshes that never count as something in the way: thin wires (their connector blocks do), and the coils, which fill the slots of a rotor that is tested itself (they are also most of the triangles). */
const THIN = (u) => u.sub === 'm-windings' || (u.sub === 'w-signal' && u.mat !== 'dark') || u.sub === 'w-usb' || u.part === 'leds';
/** Largest change of the drawn shaft speed (rpm per second): a 0 -> 1500 rpm step takes about one second, a stop about as long. */
const ROTOR_ACCEL = 1500;
/** Motor parts that carry the one housing temperature in the thermal study, and the nodes that move together in the vibration study. */
const THERMAL_PARTS = new Set(['m-can', 'm-ring', 'm-endcap']);
const SHAKEN_NODES = ['can', 'ring', 'stator', 'rotor', 'rearBell', 'bearFront', 'bearRear', 'screws', 'disc', 'accel', 'temp'];
const clamp01 = (v) => Math.min(1, Math.max(0, +v || 0));
const planeOff = (pl) => { pl.normal.set(0, -1, 0); pl.constant = 1e6; };        // a clipping plane that removes nothing
/** Section planes of the whole assembly: which side is kept and where the camera looks from (towards the removed side, onto the cut face). */
const SECTION_AXES = {
  x: { n: [-1, 0, 0], view: [125, 62], flipView: [235, 62] },      // keep x <= p: the shaft / disc end is removed
  y: { n: [0, -1, 0], view: [150, 32], flipView: [170, 82] },      // keep y <= p: everything above the plane is removed
  z: { n: [0, 0, 1], view: [160, 64], flipView: [20, 64] },        // keep z >= p: the electronics (front) side is removed
};
/** Height of the floor under the rig, and just under the motor when it is shown on its own. */
const FLOOR_Y = -16.05, MOTOR_FLOOR_Y = AXIS.y - 22.45;
const TURNTABLE = 7 * D2R;                                                             // slow rotation of the presentation view (radians per second)
/** Data layer: which theme colour marks each reading status, and how strongly. 'none' (no reading) dims the part instead of tinting it. */
const LAYER = { live: ['ok', 0.2], sim: ['sim', 0.2], derived: ['derived', 0.18], stale: ['warn', 0.2], invalid: ['crit', 0.24] };

// Three.js logs the compiler notes some drivers (ANGLE on Direct3D) attach to programs that linked successfully. Only that informational message is
// dropped; everything else, including real shader errors, goes to the console unchanged.
setConsoleFunction((level, message, ...params) => {
  if (level === 'warn' && String(message).startsWith('THREE.WebGLProgram: Program Info Log')) return;
  (console[level] || console.log)(message, ...params);                       // eslint-disable-line no-console
});

// The twin's renderer is kept between mounts, with its reflection map (rendererPool.js).
const renderers = createRendererPool();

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
    this.lease = renderers.borrow();                                 // throws when WebGL 2 cannot start: the page falls back to the 2D drawing
    const canvas = this.lease.canvas;
    canvas.className = 'tq-t3-canvas';
    host.prepend(canvas);
    this.canvas = canvas; this.host = host; this.cb = cb;
    this.reduced = reducedMotion();
    this.renderer = this.lease.renderer;
    const r = this.renderer;
    r.setRenderTarget(null);
    this.profile = DEFAULT_QUALITY;
    this.quality = new QualityGovernor(this.ratioFor(this.profile));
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

    // Studio reflections (soft boxes and strip lights): metal reads as machined metal, not grey plastic. Made in compileAhead() (in the background
    // when the browser can compile shaders in parallel) and kept with the shared renderer, so a revisit of the twin does not make it again.

    this.stage = createStage({ target: TARGET });
    this.stage.setShadowSize(this.preset3d.shadow);
    this.scene.add(this.stage.group);

    // Clipping: every part carries the same two planes, so a part with and without a section shares one shader program. The motor section (through
    // the shaft axis) cuts only the motor's solids, the X / Y / Z section cuts the whole assembly; parts the motor section must not cut carry a
    // plane that never moves in its place. All three remove nothing until a section is switched on.
    this.clip = new Plane(new Vector3(0, -1, 0), 1e6);
    this.clipSection = new Plane(new Vector3(0, -1, 0), 1e6);
    this.clipNone = new Plane(new Vector3(0, -1, 0), 1e6);
    // what the section faces need to know (sectionCap.js), shared by all of them
    this.active = { plane: { value: new Vector4(0, -1, 0, 1e6) }, ortho: { value: 0 }, viewDir: { value: new Vector3(0, 0, -1) } };
    this.rig = buildRig({ clipping: { motor: this.clip, section: this.clipSection, none: this.clipNone, active: this.active } });
    Object.assign(this.timing, this.rig.marks);
    this.timing.tRig = performance.now();
    this.scene.add(this.rig.root);
    this.byPart = {};
    for (const m of this.rig.meshes) for (const id of new Set([m.userData.part, m.userData.sub, ofMotor(m.userData.sub) && 'motor'])) if (id) (this.byPart[id] ||= []).push(m);   // the armature shaft belongs to the motor and to the shaft
    this.bounds = new Box3();                                          // the assembled rig (without the USB lead), for the section positions
    for (const m of this.rig.meshes) if (m.userData.mat !== 'usb') this.bounds.expandByObject(m);

    this.gridMinor = new GridHelper(900, 90); this.gridMajor = new GridHelper(900, 18);
    // single-colour grid lines (setTheme sets the colour); decided here, before the programs are compiled ahead, so no recompile follows
    for (const [g, o] of [[this.gridMinor, 0.18], [this.gridMajor, 0.34]]) { g.position.y = -16; g.material.transparent = true; g.material.opacity = o; g.material.depthWrite = false; g.material.vertexColors = false; }
    this.gridMinor.visible = this.gridMajor.visible = false;          // off by default: the floor carries the shadow only
    this.scene.add(this.gridMinor, this.gridMajor);

    this.persp = new PerspectiveCamera(30, 1, 4, 5000);
    this.ortho = new OrthographicCamera(-ORTHO_H, ORTHO_H, ORTHO_H, -ORTHO_H, -4000, 8000);
    this.camera = this.persp;
    this.controls = new OrbitControls(this.persp, canvas);
    this.doc = canvas.getRootNode();                                   // where OrbitControls registered its key listeners (the document)
    // zoomToCursor: the point under the pointer stays put while zooming (inspection zooms into what is being looked at, as in CAD viewers)
    Object.assign(this.controls, { enableDamping: true, dampingFactor: this.reduced ? 0.35 : 0.12, rotateSpeed: 0.8, panSpeed: 0.9, zoomSpeed: 0.9, screenSpacePanning: true,
      zoomToCursor: true, maxPolarAngle: Math.PI / 2, ...LIMITS });
    this.controls.mouseButtons = { LEFT: MOUSE.ROTATE, MIDDLE: MOUSE.DOLLY, RIGHT: MOUSE.PAN };
    this._onCtrlChange = () => { this.clampTarget(); this.invalidate(); };
    this._onCtrlStart = () => { this.tween = null; this.follow = null; this.userMoved = true; this.moveSeq = (this.moveSeq || 0) + 1; };
    this.controls.addEventListener('change', this._onCtrlChange);
    this.controls.addEventListener('start', this._onCtrlStart);

    this.state = { selected: null, hover: null, tones: {}, alerts: {}, spinning: false, rpm: null, explode: 0, explodeTarget: 0, exploded: false, explodeAmount: 1,
      isolate: false, cutaway: false, section: 'axis', sectionPos: null, sectionFlip: false, layer: false, edges: false, ortho: false, theme: null,
      wiring: true, leds: {}, keyTone: null, keyTarget: 0, keyPos: 0, motionKnown: true,
      subject: 'rig', xray: false, grid: false, turntable: false, study: null, housing: null, vib: null, amps: null, ampsLive: false, hidden: [], explore: false, demo: null };
    this.streams = new Streams(); this.scene.add(this.streams.group);          // markers of the tour and of the electrical-flow overlay
    this.samples = 0;                                         // images averaged so far for the finished picture (see finish())
    this.ghosts = new Map(); this.shakePhase = 0;
    this.shownRpm = 0;                                        // the speed the shaft is drawn at: eased towards the reported speed, never jumps
    this.angle = 0; this.frames = 0; this.raf = 0; this.dirty = true; this.visible = true; this.lost = false;
    this.tick = (t) => { this.raf = 0; this.frame(t); };
    this.projKey = new Float64Array(23); this.reproject = true; this.lastReport = 0; this.rect = null;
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
        const quad = new PlaneGeometry(2, 2);
        const warm = new Scene();
        for (const m of this.post.warmMaterials()) warm.add(new Mesh(quad, m));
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
      this.envScene ||= twinStudio();
      this.lease.env = p.fromScene(this.envScene, 0.02);
    }
    if (this.envScene) { this.envScene.traverse((o) => { o.geometry?.dispose?.(); o.material?.dispose?.(); }); this.envScene = null; }
    if (this.pmrem) { this.pmrem.dispose(); this.pmrem = null; }       // its blur / GGX materials and ping-pong target are only needed to make the map
    this.envTarget = this.lease.env;
    this.env = this.envTarget.texture;
    this.scene.environment = this.env;
    this.timing.tEnv = performance.now();
  }

  /** The finishing pipeline. Only on a real WebGL 2 renderer; a stand-in renderer (tests) or any failure draws directly to the canvas. */
  makePost() {
    if (!this.renderer.capabilities?.isWebGL2) return null;
    try { return new Pipeline(this.renderer, this.scene, this.persp); } catch { return null; }
  }
  get preset3d() { return QUALITY_PRESETS[this.profile]; }
  ratioFor(name) { const q = QUALITY_PRESETS[name], dpr = Math.min(window.devicePixelRatio || 1, 2); return Math.min(q.dprCap, dpr * q.dpr); }
  /** Quality preset (presets.js): resolution, sampling and shading passes only, never the geometry or the data. */
  setQuality(name) {
    if (!isQuality(name) || name === this.profile) return;
    this.profile = name;
    this.quality = new QualityGovernor(this.ratioFor(name));
    this.stage.setShadowSize(this.preset3d.shadow); this.renderer.shadowMap.needsUpdate = true;
    this.post?.setOcclusion(this.preset3d.aoSamples);
    if (this.w) this.setPixelRatio(this.quality.ratio);
    this.invalidate();
  }
  /**
   * Presentation still of the current view, as a PNG data URL. Drawn at `scale` x the current resolution (the long edge at most 4096 px) and
   * accumulated over `samples` sub-pixel-shifted frames (anti-aliasing and occlusion noise averaged, like a progressive renderer's still). `background`
   * (a CSS colour) fills behind the model, otherwise it is transparent; `decorate(ctx, { pts, scale, width, height })` draws annotations on top,
   * from the anchors projected for this exact view. Nothing leaves the page. The live view returns to its normal resolution straight after.
   */
  snapshot(scale = 2, { samples = 24, background = null, decorate = null, grid = true } = {}) {
    const prev = this.renderer.getPixelRatio();
    const grids = [this.gridMinor, this.gridMajor], shown = grids.map((g) => g.visible);
    if (!grid) for (const g of grids) g.visible = false;              // product-style still: the floor shadow stays, the grid goes
    this.stage.showBench(!!background);                               // model only: its shadow stays, the bench goes
    const ratio = Math.max(prev, Math.min(prev * scale, 4096 / Math.max(this.w || 1, this.h || 1), 4));
    this.setPixelRatio(ratio);
    this.updateClip();
    const W = this.canvas.width, H = this.canvas.height;
    if (this.post) { for (let k = 0; k < samples; k++) this.drawSample(k, samples, k === samples - 1); this.restSamples(); }
    else this.render(false);
    const out = canvas2d(W, H);                                        // read back in the same task as the draw
    let url = null;
    if (out) {
      out.g.drawImage(this.canvas, 0, 0);
      if (decorate) { this.reproject = true; this.project(); decorate(out.g, { pts: this.pts, scale: ratio, width: W, height: H }); }
      if (background) { out.g.globalCompositeOperation = 'destination-over'; out.g.fillStyle = background; out.g.fillRect(0, 0, W, H); out.g.globalCompositeOperation = 'source-over'; }
      url = out.c.toDataURL('image/png');
    }                                                                  // without a 2D canvas (test DOM) the frame is drawn but no image is made
    grids.forEach((g, i) => { g.visible = shown[i]; });
    this.stage.showBench(true);
    this.setPixelRatio(prev);
    this.reproject = true;
    this.invalidate();
    return url;
  }
  occlusion() { return this.preset3d.ao !== 'none'; }
  /** The section faces and the camera agree on one projection: called before every draw (the averaged images shift the camera slightly). */
  syncSection() {
    const cam = this.camera, a = this.active, s = this.state;
    cam.updateMatrixWorld();
    a.ortho.value = cam === this.ortho ? 1 : 0; cam.getWorldDirection(a.viewDir.value);
    const pl = s.section === 'axis' ? this.clip : this.clipSection;
    a.plane.value.set(pl.normal.x, pl.normal.y, pl.normal.z, pl.constant);
  }
  /**
   * Draw the scene once: `full` through the pipeline (occlusion, tone mapping), otherwise straight to the canvas. Measured on Intel UHD: sending moving
   * frames through the pipeline too costs a large part of the frame rate, so Eco and Balanced draw them directly.
   */
  render(full) {
    const info = this.renderer.info;
    if (info && 'autoReset' in info) { info.autoReset = false; info.reset?.(); }   // statistics of the whole frame (scene + every pass), not just the last pass
    this.syncSection();
    if (this.post && full) this.post.frame(this.camera, this.occlusion());
    else { this.renderer.setRenderTarget(null); this.renderer.render(this.scene, this.camera); }
  }
  /** Averaged image k of n of the finished picture: its own sub-pixel shift, its own point on the key light and, with a lens, its own point on the aperture. */
  drawSample(k, n, show = true) {
    const cam = this.camera, o = sampleOffsets(k), W = this.canvas.width, H = this.canvas.height, info = this.renderer.info;
    if (info && 'autoReset' in info) { info.autoReset = false; info.reset?.(); }
    let [px, py] = o.pixel;
    const lens = cam === this.persp ? this.preset3d.lens : 0, home = lens ? cam.position.clone() : null;
    if (lens) {                                                        // the camera moves inside its lens; the shift keeps the focus plane (through the orbit target) still
      const d = cam.position.distanceTo(this.controls.target), a = lens * d, dx = o.lens[0] * a, dy = o.lens[1] * a, perPx = (H / 2) / (d * Math.tan((cam.fov * D2R) / 2));
      cam.position.addScaledVector(this._v.setFromMatrixColumn(cam.matrixWorld, 0), dx).addScaledVector(this._n.setFromMatrixColumn(cam.matrixWorld, 1), dy);
      px -= dx * perPx; py += dy * perPx;
    }
    cam.setViewOffset(W, H, px, py, W, H);
    if (k > 0) { this.stage.jitterKey(o.light[0], o.light[1]); this.renderer.shadowMap.needsUpdate = true; this.jittered = true; }      // image 0 has the light at rest
    this.syncSection();
    this.post.sample(cam, this.occlusion(), k, n, show);
    cam.clearViewOffset();
    if (cam === this.persp) { cam.aspect = (this.w || 1) / (this.h || 1); cam.updateProjectionMatrix(); }   // setViewOffset rewrote the aspect
    if (home) { cam.position.copy(home); cam.updateMatrixWorld(); }
  }
  /** Back to the key light's own position; the next ordinary frame redraws its shadow map. */
  restSamples() { if (this.jittered) { this.jittered = false; this.stage.jitterKey(0, 0); this.renderer.shadowMap.needsUpdate = true; } }
  /**
   * The programs for frames drawn straight to the canvas (tone mapping in the material shaders) differ from the pipeline's. They are compiled in the
   * background once the first (occlusion) frame is up, so the first orbit does not stall on them.
   */
  compileDirect() {
    const r = this.renderer;
    if (this.disposed || this.lost || this.directWarm || !this.post || typeof r.compileAsync !== 'function' || !r.extensions?.has?.('KHR_parallel_shader_compile')) return;
    this.directWarm = true;
    try { r.setRenderTarget(null); r.compileAsync(this.scene, this.camera).catch(() => {}); } catch { /* only an optimisation */ }
  }
  /** Draw one frame. A moving one goes straight to the canvas unless the preset shades moving pictures as well. */
  draw(moving) {
    this.restSamples(); this.samples = 0;
    // without programs compiled ahead the very first frame is drawn directly, so the model appears before the finishing shaders are compiled
    const full = !!this.post && (this.frames > 0 || this.aoWarm) && this.preset3d.ao !== 'none' && (!moving || this.preset3d.ao === 'always');
    if (full && !moving && this.preset3d.samples > 1) this.startFinish();             // a still picture is image 0 of its own average: nothing is drawn twice
    else this.render(full);
    if (!this.timing.tFirst) {
      this.timing.tFirst = performance.now();
      this.directWarmTimer = setTimeout(() => { this.directWarmTimer = 0; this.compileDirect(); }, 0);
    }   // after the first frame is on screen
    this.markFrame(full ? 'on' : 'off');
  }
  markFrame(ao) {
    if (ao === 'on' && !this.timing.tAo) this.timing.tAo = performance.now();
    const d = this.canvas.dataset; if (!d) return;                     // inspectable: how the last frame was drawn
    d.ao = this.post ? ao : 'unavailable'; d.samples = String(this.samples);
  }
  startFinish() { this.finishAt = performance.now(); this.drawSample(0, this.preset3d.samples); this.samples = 1; this.setFence(); }
  /** Marks the end of the work sent to the GPU so far. */
  setFence() {
    const gl = this.renderer.getContext?.();
    this.dropFence();
    if (gl?.fenceSync) { this.fence = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0); gl.flush(); }
  }
  dropFence() { if (this.fence) { if (!this.lost) this.renderer.getContext().deleteSync(this.fence); this.fence = null; } }
  /** Has the GPU finished the last averaged image? Always true where that cannot be asked. */
  gpuReady() {
    if (!this.fence) return true;
    const gl = this.renderer.getContext();
    if (gl.getSyncParameter(this.fence, gl.SYNC_STATUS) !== gl.SIGNALED) return false;
    this.dropFence(); return true;
  }
  /**
   * Nothing moves: add one more image to the finished picture. Returns false once it is complete: after the preset's number of images or its time, so a
   * slow graphics chip gets a slightly rougher picture and not a long wait. Only one image is under way at a time: an unbounded queue would make the
   * next click or drag wait for all of it (measured: over a second on integrated graphics).
   */
  finish() {
    const n = this.post ? this.preset3d.samples : 1;
    if (n < 2 || this.samples >= n) return false;
    if (!this.gpuReady()) return true;
    if (this.samples >= 4 && performance.now() - this.finishAt > this.preset3d.finishMs) { this.samples = n; return false; }
    if (!this.samples) { this.startFinish(); this.frames += 1; this.markFrame(this.occlusion() ? 'on' : 'off'); return true; }
    this.drawSample(this.samples, n); this.samples += 1; this.frames += 1; this.setFence();
    this.markFrame(this.occlusion() ? 'on' : 'off');
    return this.samples < n;
  }
  setPixelRatio(ratio) {
    this.renderer.setPixelRatio(ratio); this.renderer.setSize(this.w, this.h, false);
    this.post?.setSize(Math.floor(this.w * ratio), Math.floor(this.h * ratio));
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
    this.onMove = (e) => { const b = this.canvasRect(); this.pointer = { x: e.clientX - b.left, y: e.clientY - b.top }; this.pickDirty = true; this.schedule(); };      // looks for the part under the pointer; draws only if that changes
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
    this.cb = {}; this.streams.clear();
    if (this.wasLost) {                                   // its GPU objects died with the old context: deleting them would only raise WebGL errors
      this.host = null;
      renderers.giveBack(this.lease, true);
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
    for (const g of this.ghosts.values()) g.dispose();
    this.ghosts.clear();
    for (const g of [this.gridMinor, this.gridMajor]) g.dispose();
    this.dropFence();
    this.post?.dispose(); this.post = null;
    // the reflection map belongs to the renderer lease (kept for the next mount, disposed with the renderer: see rendererPool.js); only the
    // generator and the studio scene, if still held (disposed while compiling), are this engine's
    this.pmrem?.dispose();
    this.pmrem = null;
    this.envScene?.traverse((o) => { o.geometry?.dispose?.(); o.material?.dispose?.(); });
    this.envScene = null;
    this.stage.dispose();
    this.scene.environment = null;
    this.scene.clear();
    this.env = null;
    this.envTarget = null;
    this.host = null;
    this.doc = null;
    this.renderer.renderLists.dispose();
    this.renderer.info.reset();
    renderers.giveBack(this.lease, false);                                // the renderer is kept for the next mount; everything this engine made is freed
  }

  resize() {
    const w = Math.max(1, this.host.clientWidth), h = Math.max(1, this.host.clientHeight);
    if (w === this.w && h === this.h) return;
    this.w = w; this.h = h; this.rect = null; this.reproject = true;
    this.renderer.setSize(w, h, false);
    { const k = this.renderer.getPixelRatio(); this.post?.setSize(Math.floor(w * k), Math.floor(h * k)); }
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
    this.stage.setTheme({ dark: !!theme.dark }); this.scene.environmentIntensity = this.stage.envIntensity ?? 1;
    for (const g of this.ghosts.values()) setGhostTheme(g, !!theme.dark);
    this.renderer.shadowMap.needsUpdate = true;
    this.colors = Object.fromEntries(['accent', 'crit', 'stop', 'warn', 'info', 'sim', 'ok', 'derived'].map((k) => [k, new Color(theme[k] || theme.accent || theme.crit)]));
    const minor = new Color(theme.grid), major = new Color(theme.gridMajor);
    this.gridMinor.material.color.copy(minor); this.gridMajor.material.color.copy(major);
    for (const l of this.edgeCache.values()) l.material.color.set(l.userData.sel ? theme.accent : theme.edge);
    this.applyHighlight(); this.invalidate();
  }
  /**
   * View options. explode / explodeAmount: the exploded view at a fraction (0..1) of the documented explode offsets (never beyond them);
   * cutaway + section ('axis' = the motor cut through its shaft axis, or 'x' | 'y' | 'z' = the whole assembly cut by an axis-aligned plane at
   * sectionPos, 0..1 of the assembly's extent, sectionFlip keeps the other side); layer: tint the sensor parts by the status of their readings
   * (from setStates); quality: a preset of presets.js; inset: room kept free for the callout columns; subject: 'rig' or 'motor' (the motor on its own);
   * xray: see-through casing; study: null, 'thermal', 'vibration' or 'flow' (values from setStudy); turntable: slow rotation; grid: the floor grid;
   * hidden: ids of components or pieces that are not drawn; explore: every piece can be picked on its own, whatever the view.
   */
  setOptions({ hidden, explore, explode, explodeAmount, isolate, cutaway, section, sectionPos, sectionFlip, layer, edges, ortho, inset, quality, wiring, subject, xray, study, turntable, grid }) {
    const s = this.state;
    if (grid !== undefined && !!grid !== s.grid) { s.grid = !!grid; this.gridMinor.visible = this.gridMajor.visible = s.grid; }
    if (turntable !== undefined) s.turntable = !!turntable;
    if (explore !== undefined) s.explore = !!explore;
    if (hidden !== undefined && hidden.join() !== s.hidden.join()) { s.hidden = [...hidden]; this.reproject = true; this.applyIsolation(false); }
    if (study !== undefined && study !== s.study) { s.study = study || null; this.applyHighlight(); this.applyExplode(s.explode); this.applyStreams(); }
    if (wiring !== undefined && !!wiring !== s.wiring) { s.wiring = !!wiring; this.applyExplode(s.explode); this.applyIsolation(false); }
    if (quality !== undefined) this.setQuality(quality);
    if (inset !== undefined && inset !== this.inset) { this.inset = inset; if (!this.userMoved) this.view(this.preset || 'iso', { instant: this.frames === 0 }); }
    const toggled = explode !== undefined && !!explode !== s.exploded;
    if (toggled) { s.exploded = !!explode; if (this.follow) this.follow.wait = true; }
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
      if (cutaway) this.aimSection(); else { planeOff(this.clip); planeOff(this.clipSection); this.reframe(); }
    } else if (s.cutaway && aimed) this.aimSection();
    this.applyCaps();
    if (layer !== undefined && !!layer !== s.layer) { s.layer = !!layer; this.applyHighlight(); }
    if (xray !== undefined && !!xray !== s.xray) { s.xray = !!xray; this.applyXray(); if (!s.xray) this.reframe(); }
    if (subject !== undefined && ['rig', 'motor'].includes(subject) && subject !== s.subject) this.setSubject(subject);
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
  /** After a change of view mode: a camera that is now much too close, too far or beside the model (the parts moved) is framed again, in its own direction. A view that still fits stays. */
  reframe() {
    const s = this.state;
    if (s.isolate && s.selected) return;
    const o = new Spherical().setFromVector3(this._v.copy(this.camera.position).sub(this.controls.target)), az = o.theta / D2R, polar = o.phi / D2R, f = this.frameBox(this.fitBox(null), az, polar);
    const k = this.camera === this.persp ? o.radius / f.dist : f.zoom / this.camera.zoom;
    if (k > 0.7 && k < 1.5 && this.controls.target.distanceTo(f.target) < f.dist * 0.2) return;
    this.goTo({ az, polar, ...f });
    if (PRESETS[this.preset]?.part) this.preset = 'iso';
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
    const box = this.fitBox(null); box.points = null;
    const p = this.sectionAt(ax), keepLow = (SECTION_AXES[ax].n['xyz'.indexOf(ax)] < 0) !== s.sectionFlip;
    if (keepLow) box.max[ax] = Math.max(box.min[ax] + 20, Math.min(box.max[ax], p + 4)); else box.min[ax] = Math.min(box.max[ax] - 20, Math.max(box.min[ax], p - 4));
    this.goTo({ az, polar, ...this.frameBox(box, az, polar) });
  }
  /** Section faces, shown for the parts the current section cuts (and only for parts that are shown). */
  applyCaps() {
    const s = this.state;
    for (const c of this.rig.caps) c.visible = s.cutaway && (s.section !== 'axis' || c.userData.cut) && this.shown(c.userData) && !(s.xray && XRAY_PARTS[c.userData.sub]);   // caps cast no shadow: the shadow map stays
  }
  /** Does this mesh belong to component or motor part `id`? The armature shaft belongs to both the motor and the shaft. */
  isOf(u, id) { return u.part === id || u.sub === id || (id === 'motor' && ofMotor(u.sub)); }
  /**
   * The one visibility rule, for meshes, section faces, labels, framing and picking alike: not hidden by the subject (the motor on its own, without the screws, which clamp the
   * hidden bracket), not hidden by the user, and not left out by isolating the selected part. Cables also follow the wiring switch and the exploded view (applyIsolation, applyExplode).
   */
  shown(u) {
    const s = this.state;
    return (s.subject !== 'motor' || (ofMotor(u.sub) && u.sub !== 'm-screws')) && !s.hidden.some((id) => this.isOf(u, id)) && (!s.isolate || !s.selected || this.isOf(u, s.selected));
  }
  /** Can single motor parts be picked in the current view? Assembled in the rig, the motor is one object. */
  get partLevel() { const s = this.state; return s.explore || s.subject === 'motor' || s.explodeTarget > 0 || s.explode > 0 || s.cutaway || s.xray; }
  /** The whole rig, or the motor alone on the studio floor. Same parts, same identities: the rest is only hidden. */
  setSubject(subject) {
    this.state.subject = subject;
    const y = subject === 'motor' ? MOTOR_FLOOR_Y : FLOOR_Y;
    this.stage.setHeight(y); this.gridMinor.position.y = this.gridMajor.position.y = y + 0.05;
    this.applyIsolation(false);
    if (this.state.cutaway) this.aimSection(); else this.view(this.preset || 'iso', { instant: this.frames === 0 });
  }
  /** See-through casing: the outline material replaces the real one on the parts that hide the inside. */
  applyXray() {
    const on = this.state.xray;
    for (const m of this.rig.meshes) {
      const k = XRAY_PARTS[m.userData.sub];
      if (!k) continue;
      const real = (m.userData.real ||= m.material);
      if (on && !this.ghosts.has(m)) { const g = createGhost(k, real.clippingPlanes); setGhostTheme(g, !!this.state.theme?.dark); this.ghosts.set(m, g); }
      m.material = on ? this.ghosts.get(m) : real;
      m.castShadow = !on; m.renderOrder = on ? 2 : 0;
    }
    this.renderer.shadowMap.needsUpdate = true;
    this.applyCaps();
  }
  /**
   * Values for the studies, exactly as reported: housing temperature (degC) and vibration RMS (g), each with the status of the page's reading ('ok' | 'stale' | anything else: no value). The
   * thermal study colours the casing with that ONE value (there is no other motor temperature sensor); the vibration study shakes the drawing by an
   * illustrative amount that follows the RMS. Neither estimates anything.
   */
  setStudy({ housingC = null, housingState = null, vibG = null, vibState = null, amps = null, ampsState = null } = {}) {
    const s = this.state, num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
    const housing = ['ok', 'stale'].includes(housingState) ? num(housingC) : null, vib = vibState === 'ok' ? num(vibG) : null;
    const flow = ['ok', 'stale'].includes(ampsState) ? num(amps) : null, live = ampsState === 'ok';
    if (flow !== s.amps || live !== s.ampsLive) { s.amps = flow; s.ampsLive = live; if (s.study === 'flow') this.applyStreams(); }
    if (housing === s.housing && vib === s.vib) return;
    s.housing = housing; s.vib = vib;
    if (s.study === 'thermal') { this.applyHighlight(); this.invalidate(); } else if (s.study === 'vibration') this.invalidate();
  }
  /**
   * The moving drawing of one step of the tour (streams.js), or null. A channel of its own: it never touches the reported motion (setMotion), and when it ends the shaft
   * is back at the angle it had, so a shaft that was frozen because its motion is unknown is still frozen in the same place.
   */
  setDemo(name) {
    const s = this.state, next = DEMOS[name] ? name : null;
    if (next === s.demo) return;
    if (!s.demo) this.angleBefore = this.angle;
    s.demo = next;
    if (!next) { this.angle = this.angleBefore; this.turnShaft(); this.reproject = true; this.renderer.shadowMap.needsUpdate = true; }
    this.applyStreams();
  }
  turnShaft() { this.rig.nodes.rotor.rotation.x = this.angle; this.rig.nodes.disc.rotation.x = this.angle; }
  /** Draw the markers that belong to the current step or overlay. The overlay needs the wires it runs along. */
  applyStreams() {
    const s = this.state, wires = s.wiring && s.subject === 'rig' && s.explode < 0.02 && !s.isolate && !['harness', 'w-power'].some((id) => s.hidden.includes(id));
    const demo = s.demo ? DEMOS[s.demo]() : null;
    this.demoTurn = !!demo?.turn;
    this.streams.set(demo ? demo.streams : s.study === 'flow' && wires ? flowStreams(s.amps, s.ampsLive).filter((x) => !(s.hidden.includes('w-motor') && x.gap === 20)) : []);
    this.invalidate();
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
  frameBox(box, az, polar, k = 1) {
    const low = Math.min(this.insetBottom || 0, (this.h || 0) * 0.45), full = this.h || 1;      // a card along the bottom (tour): the model is framed in the room above it
    const inset = (this.w || 0) >= 440 ? this.inset || 0 : 0;                // narrow views show no callout columns
    const aspect = Math.max(0.35, ((this.w || 1) - 2 * inset) / (full - low));
    const tanFull = Math.tan((this.persp.fov * D2R) / 2), tanV = tanFull * (1 - low / full), tanH = tanV * aspect;
    const th = az * D2R, ph = Math.max(polar, 0.05) * D2R;
    const dir = new Vector3(Math.sin(ph) * Math.sin(th), Math.cos(ph), Math.sin(ph) * Math.cos(th));        // target -> camera
    const right = new Vector3(Math.cos(th), 0, -Math.sin(th));
    const up = new Vector3().crossVectors(right, dir.clone().negate()).normalize();
    const c0 = box.getCenter(new Vector3());
    const corners = [];
    if (box.points?.length) for (const v of box.points) corners.push(v.clone().sub(c0).multiplyScalar(1.08));
    else for (const x of [box.min.x, box.max.x]) for (const y of [box.min.y, box.max.y]) for (const z of [box.min.z, box.max.z]) corners.push(new Vector3(x, y, z).sub(c0));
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
    if (low) target.addScaledVector(up, -(low / full) * dist * k * tanFull);
    return { target, dist: Math.min(LIMITS.maxDistance, Math.max(LIMITS.minDistance, dist)), zoom: Math.min(LIMITS.maxZoom, Math.max(LIMITS.minZoom, ORTHO_H / (halfH * 1.07))) };
  }

  /** Move the camera to a preset view (framing the visible parts). */
  view(name, { instant = false } = {}) {
    this.follow = null;
    const p = name === 'iso' && this.state.subject === 'motor' ? MOTOR_ISO : PRESETS[name] || PRESETS.iso;
    const f = this.frameBox(this.fitBox(p.part || null), p.az, p.polar);
    if (p.k) f.dist *= p.k;
    this.goTo({ az: p.az, polar: p.polar, ...f }, instant);
    this.preset = name; this.userMoved = false;
    if (this.state.explode !== this.state.explodeTarget) this.explodeSeq = this.moveSeq;      // parts still on their way: framed again when they arrive
  }

  /** Frame the visible assembly (or one part) from the current direction. */
  fit(part = null) {
    this.follow = null;
    const sph = new Spherical().setFromVector3(this._v.copy(this.camera.position).sub(this.controls.target));
    const az = sph.theta / D2R, polar = sph.phi / D2R;
    this.goTo({ az, polar, ...this.frameBox(this.fitBox(part), az, polar) });
    if (!part && this.state.explode !== this.state.explodeTarget) this.explodeSeq = this.moveSeq;       // as in view(): framed again when the parts arrive
  }
  /** Frame one part from the current direction. */
  focus(id) { if (this.byPart[id]) this.fit(id); }
  /**
   * Explore: bring a part into view with some of its surroundings, from a direction in which it can really be seen: the current one if possible, otherwise the nearest turn
   * that has a free line to the part. While the parts are still moving apart or together, it is repeated when they arrive.
   */
  inspect(id, near, look) {
    const c = COMPONENT[id];
    if (!c || !this.byPart[id]?.some((m) => m.visible)) return;
    this.follow = { id, near, look, wait: this.state.explode !== this.state.explodeTarget };
    const sph = this.tween ? this.tween.to.sph : new Spherical().setFromVector3(this._v.copy(this.camera.position).sub(this.controls.target));
    const az = sph.theta / D2R, polar = look ? look[1] : Math.min(78, Math.max(38, sph.phi / D2R)), box = this.fitBox(id);
    const k = near || 1.2 + 0.7 * Math.min(1, 30 / Math.max(1, box.getSize(new Vector3()).length()));      // a small part with more of its surroundings than a large one
    // directions worth trying: the current one, the side the part faces, a little to either side of that, and the opposite of the current one
    const n = c.normal, faces = Math.hypot(n[0], n[2]) > 0.25 ? Math.atan2(n[0], n[2]) / D2R : az, all = this.obstacles();
    let best = null;
    for (const at of look ? [look[0]] : [az, faces, faces + 40, faces - 40, az + 180]) {
      const f = this.frameBox(box, at, polar, k); f.dist = Math.min(LIMITS.maxDistance, Math.max(LIMITS.minDistance, f.dist * k)); f.zoom /= k;
      const free = this.seen(id, at, polar, f, all, best ? best.free + 0.15 : 0);
      if (!best || free > best.free + 0.15) best = { az: az + ((((at - az) % 360) + 540) % 360) - 180, polar, free, ...f };          // the short way round
      if (free > 0.6) break;
    }
    this.goTo(best);
  }
  /** What can stand in the way of a view: the visible meshes, without thin ones and without a see-through casing. */
  obstacles() { return this.rig.meshes.filter((m) => m.visible && !THIN(m.userData) && !(this.state.xray && XRAY_PARTS[m.userData.sub])); }
  /** Share of six sample points on a part that a camera at (az, polar) would see. Gives up (0) as soon as it cannot get above `need`. */
  seen(id, az, polar, { target, dist }, all, need = 0) {
    const N = 6, eye = new Vector3().setFromSpherical(new Spherical(dist, polar * D2R, az * D2R)).add(target), own = this.byPart[id].filter((m) => m.visible);
    // the motor section follows the camera: test with the plane this camera would have
    const cut = this.state.cutaway && this.state.section === 'axis' ? new Vector3(0, eye.y - AXIS.y, eye.z - AXIS.z).normalize() : null;
    let hit = 0, miss = 0;
    for (let i = 0; i < N; i++) {
      const m = own[i % own.length], P = m.geometry.attributes.position, p = new Vector3().fromBufferAttribute(P, Math.floor(((i + 0.5) / N) * P.count)).applyMatrix4(m.matrixWorld);
      if (cut && m.userData.cut && (p.y - AXIS.y) * cut.y + (p.z - AXIS.z) * cut.z > 0) continue;
      this.ray.set(eye, this._c.copy(p).sub(eye).normalize()); this.ray.far = eye.distanceTo(p) - 0.2;
      const first = this.ray.intersectObjects(all, false).find((h) => !(cut && h.object.userData.cut && (h.point.y - AXIS.y) * cut.y + (h.point.z - AXIS.z) * cut.z > 0));
      this.ray.far = Infinity;
      if (!first || this.isOf(first.object.userData, id)) hit += 1; else miss += 1;
      if (miss > 0 && (N - miss) / N <= need) return 0;
    }
    return hit + miss ? hit / (hit + miss) : 0;
  }
  reset() { this.view('iso'); }

  /** Box to frame: the visible parts (the USB lead leaving the base is ignored), padded so a single small part is not framed edge to edge. */
  fitBox(part) {
    const box = new Box3();
    for (const m of this.rig.meshes) if (m.visible && (part ? this.isOf(m.userData, part) : m.userData.mat !== 'usb')) box.expandByObject(m);
    if (box.isEmpty()) box.setFromCenterAndSize(TARGET, new Vector3(300, 120, 220));
    const s = box.getSize(new Vector3()), min = part ? 16 : 80;
    if (part) box.expandByScalar(Math.max(s.x, s.y, s.z) * 0.14);                 // breathing room around a single part
    if (Math.max(s.x, s.y, s.z) >= min) box.points = this.outline(part);           // round parts leave the corners of their box empty: frame the shape itself
    return this.minBox(box, s, min);
  }
  /** Points on the surface of what is shown (of one part, or all), enough to frame it. */
  outline(part) {
    const out = [];
    for (const m of this.rig.meshes) {
      if (!m.visible || (part ? !this.isOf(m.userData, part) : m.userData.mat === 'usb')) continue;
      m.updateWorldMatrix(true, false);
      const p = m.geometry.attributes.position, step = Math.max(1, Math.floor(p.count / 160));
      for (let i = 0; i < p.count; i += step) out.push(new Vector3().fromBufferAttribute(p, i).applyMatrix4(m.matrixWorld));
    }
    return out;
  }
  minBox(box, s, min) {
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
    const { study, housing } = this.state, heat = study === 'thermal' && housing !== null ? studyColor(housing) : null;
    const is = (m, id) => !!id && this.isOf(m.userData, id);
    const known = selected && this.byPart[selected];
    for (const m of this.rig.meshes) {
      const part = m.userData.part, mat = m.userData.real || m.material;
      const alert = alerts[part];
      // data layer: the status of the part's own readings, as decided by the mode mapping (live / simulated / derived / stale / invalid / none)
      const status = layer ? tones[part] : undefined;
      let col = null, k = 0;
      if (is(m, hover) && !is(m, selected)) { col = accent; k = 0.05; }        // selected and flagged parts keep their real colour: outline, label and marker name them
      else if (status && LAYER[status]) { col = this.colors[LAYER[status][0]] || this.colors.accent; k = LAYER[status][1]; }
      if (col) mat.emissive.copy(col).multiplyScalar(k); else mat.emissive.setRGB(0, 0, 0);
      const ledMat = m.userData.mat;
      if (LED_LIT[ledMat] && this.state.leds[ledMat] === 'on') mat.emissive.set(LED_LIT[ledMat]).multiplyScalar(1.15);     // reported healthy: lit. Anything else stays dark
      else if (part === 'rfidKey' && this.state.keyTone && this.colors[this.state.keyTone]) mat.emissive.copy(this.colors[this.state.keyTone]).multiplyScalar(0.3);
      mat.color.copy(mat.userData.baseColor);
      if (known && !is(m, selected) && !this.state.isolate) mat.color.multiplyScalar(theme.dark ? 0.8 : 0.88);   // the selection stays bright
      else if (layer && !is(m, selected) && (status === undefined || status === 'none')) mat.color.multiplyScalar(theme.dark ? 0.6 : 0.72);   // no reading of its own: recedes
      if (heat && THERMAL_PARTS.has(m.userData.sub) && m.userData.mat !== 'moulded') { mat.color.copy(heat); mat.emissive.copy(heat).multiplyScalar(0.12); }   // the one housing reading, on the metal of the housing only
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
      const sel = !!selected && this.isOf(m.userData, selected), alert = !sel && alerts[m.userData.part];
      const hide = (!edges && !sel && !alert) || (m.userData.node === 'harness' && !sel);   // cables have no useful feature edges
      if (hide) { const l = this.edgeCache.get(m); if (l) { l.visible = false; l.userData.shown = false; } continue; }
      const l = this.edgesFor(m);
      l.visible = true; l.userData.sel = sel; l.userData.shown = true;
      if (theme) l.material.color.set(sel ? theme.accent : alert ? theme[alert] || theme.crit : theme.edge);
      l.material.opacity = sel ? 0.6 : alert ? 0.4 : 0.5;
    }
  }

  applyIsolation(refit) {
    const { isolate, selected } = this.state;
    for (const m of this.rig.meshes) m.visible = this.shown(m.userData) && !(m.userData.node === 'harness' && (this.state.explode > 0.02 || !this.state.wiring));
    this.renderer.shadowMap.needsUpdate = true;
    this.applyCaps();
    if (this.state.study === 'flow') this.applyStreams();
    if (refit) this.fit(isolate && selected ? selected : null);
    this.applyHighlight();
  }

  applyExplode(f) {
    const joined = f < 0.02, was = this.state.explode < 0.02;
    this.state.explode = f;
    if (joined !== was && this.state.study === 'flow') this.applyStreams();
    for (const [name, g] of Object.entries(this.rig.nodes)) {
      const e = EXPLODE[name] || [0, 0, 0];
      const k = name === 'rfidKey' ? this.state.keyPos : 0;       // the key slides to the reader while an RFID event is shown
      g.userData.shake = null;
      g.position.set(g.userData.base.x + e[0] * f + KEY_PRESENT[0] * k, g.userData.base.y + e[1] * f + KEY_PRESENT[1] * k, g.userData.base.z + e[2] * f + KEY_PRESENT[2] * k);
    }
    const hideWires = f > 0.02 || !this.state.wiring;
    for (const m of this.byPart.harness || []) m.visible = !hideWires && this.shown(m.userData);
    this.applyShake();
    this.renderer.shadowMap.needsUpdate = true;
  }

  /**
   * Vibration study: the motor and what is fixed to it shake by an amount that follows the reported RMS. The size is an exaggeration chosen to be visible
   * (up to 1.4 mm on the drawing), NOT a displacement: the sensor reports acceleration, and no frequency is given that would allow converting it.
   */
  shakeSize() { const s = this.state; return s.study === 'vibration' && s.vib > 0 && s.spinning && s.motionKnown && !this.reduced ? 1.4 * (s.vib / (s.vib + 0.25)) : 0; }
  applyShake() {
    const a = this.shakeSize();
    if (!a && !this.shaken) return;
    const y = a * Math.sin(this.shakePhase), z = a * 0.6 * Math.sin(this.shakePhase * 1.31 + 0.8);
    for (const name of SHAKEN_NODES) { const g = this.rig.nodes[name], last = (g.userData.shake ||= [0, 0]); g.position.y += y - last[0]; g.position.z += z - last[1]; last[0] = y; last[1] = z; }
    this.shaken = a > 0;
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
    let through = null;
    for (const h of hits) {
      const planes = h.object.material.clippingPlanes;
      if (this.state.cutaway && planes && planes.some((pl) => pl.distanceToPoint(h.point) < 0)) continue;   // clicked where the section removed material
      const u = h.object.userData;
      if (this.state.xray && XRAY_PARTS[u.sub]) { through ||= u.sub; continue; }                             // the see-through casing: what is behind it comes first
      return u.sub && (ofMotor(u.sub) ? this.partLevel : this.state.explore) ? u.sub : u.part;
    }
    return through;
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
    if (this.preset3d.fps && this.last != null) {
      const minInterval = 1000 / this.preset3d.fps - 2;               // frame cap of the Eco preset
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
      if (next === s.explodeTarget && this.follow?.wait) this.inspect(this.follow.id, this.follow.near, this.follow.look);
      else if (next === s.explodeTarget && this.moveSeq === this.explodeSeq) { if (s.isolate || !this.userMoved) this.fit(s.isolate ? s.selected : null); else this.reframe(); }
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
    const demo = !!s.demo && !this.reduced && this.visible;           // a tour step moves only its own drawing: the reported motion waits until it ends
    if (demo && this.demoTurn) { this.angle = (this.angle + DEMO_TURN * Math.min(dt, 0.1)) % (2 * Math.PI); this.turnShaft(); }
    const flowing = this.streams.moving && !this.reduced && this.visible;
    if (flowing) this.streams.step(Math.min(dt, 0.1));
    const spin = !s.demo && s.motionKnown && this.shownRpm > 0.5 && !this.reduced && this.visible;          // the open-ended animation runs only while the viewport is on screen
    if (spin) {
      this.angle = advanceAngle(this.angle, this.shownRpm, dt);
      this.rig.nodes.rotor.rotation.x = this.angle; this.rig.nodes.disc.rotation.x = this.angle;
    }
    if (spin && this.shakeSize() > 0) { this.shakePhase += dt * 2 * Math.PI * 7; this.applyShake(); } else if (this.shaken) { this.applyShake(); this.dirty = true; }
    const turn = s.turntable && !this.reduced && this.visible && !this.tween;
    if (turn) {
      const off = this._v.copy(this.camera.position).sub(this.controls.target).applyAxisAngle(this._n.set(0, 1, 0), TURNTABLE * Math.min(dt, 0.1));
      this.camera.position.copy(this.controls.target).add(off); this.camera.lookAt(this.controls.target);
    }
    const continuous = active || spin || turn || flowing || (demo && this.demoTurn);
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
      if (!active && !turn) this.markCovered();
    }
    if (continuous || this.dirty) { this.schedule(); this.report(false); return; }
    // the scene is now still: draw it once more at full resolution if it was reduced (and with ambient occlusion if the last frame was a moving one),
    // report the final state, and stop
    this.last = null;
    this.prewarmEdges();
    if (this.quality.idle()) { this.setPixelRatio(this.quality.ratio); this.invalidate(); }
    else if (this.shadowPending) {                                    // a shadow redraw that waited for the camera to settle (after a keyboard burst: 250 ms)
      if (!this.pendingTimer) this.pendingTimer = setTimeout(() => { this.pendingTimer = 0; this.nudgedAt = 0; this.invalidate(); }, 260);
    } else if (this.finish()) this.schedule();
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
        if (this.post) r.setRenderTarget(this.post.target);           // the variant the pipeline's frames use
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

  /** The point of a part its label leads to: on the section face where the motor section cuts the part, otherwise the first of its points that faces the camera. */
  labelSpot(c, cam, e, f) {
    if (c.cut && this.state.cutaway && this.state.section === 'axis' && f < 0.02) {
      const y = cam.position.y - AXIS.y, z = cam.position.z - AXIS.z, l = Math.hypot(y, z) || 1, r = c.cut[1] * (z > 0 ? -1 : 1);     // along the cut, on its upper side
      return { anchor: [c.cut[0], AXIS.y - (z / l) * r, AXIS.z + (y / l) * r], onCut: true };
    }
    if (!c.alt) return c;
    const n = c.normal, a = c.anchor, d = (cam.position.x - a[0] - e[0] * f) * n[0] + (cam.position.y - a[1] - e[1] * f) * n[1] + (cam.position.z - a[2] - e[2] * f) * n[2];
    return d >= 0 ? c : c.alt;
  }
  /**
   * Screen positions of the component anchors, for the DOM markers and callouts. Skipped when the camera, the viewport size, the explode factor and
   * the visibility rules are unchanged (the turning shaft moves no anchor), so a still camera causes no DOM writes.
   */
  /**
   * Explore: a number whose component is behind another part from here is drawn faint, so it is not read as the name of the part in front. One ray per number, once per
   * camera position and state (never while the camera moves).
   */
  markCovered() {
    const s = this.state, key = s.explore && s.subject === 'rig' ? [...this.camera.position.toArray(), this.camera.zoom, s.explode, s.hidden.join(), s.isolate && s.selected, s.wiring].join() : '';
    if (key === this.coverKey) return;
    this.coverKey = key;
    const all = key ? this.obstacles() : [], eye = this.camera === this.persp ? this.camera.position : null;
    let changed = false;
    for (const pt of this.pts) {
      const c = COMPONENT[pt.id]; let hid = false;
      if (key && eye && pt.inView && c.kind !== 'motorpart' && pt.id !== 's-magnet') {
        const e = EXPLODE[c.node] || ZERO3, p = new Vector3(...c.anchor).addScaledVector(new Vector3(...e), s.explode);
        this.ray.set(eye, this._c.copy(p).sub(eye).normalize());
        this.ray.far = eye.distanceTo(p) - 4; const first = this.ray.intersectObjects(all, false)[0]; this.ray.far = Infinity;
        hid = !!first && !this.isOf(first.object.userData, pt.id);
      }
      if (hid !== !!pt.covered) { pt.covered = hid; changed = true; }
    }
    if (changed) { this.reproject = true; this.project(); }
  }
  project() {
    const cam = this.camera, f = this.state.explode, k = this.projKey, m = cam.matrixWorld.elements;
    const vals = [this.w, this.h, cam.zoom, f, (this.state.isolate ? 1 : 0) + (this.state.subject === 'motor' ? 2 : 0) + (this.state.cutaway ? 4 : 0) + (this.state.xray ? 8 : 0) + (this.state.section === 'axis' ? 16 : 0), this.clipSection.constant, this.state.selected ? COMPONENT_INDEX[this.state.selected] ?? -2 : -1];
    let same = !this.reproject;
    for (let i = 0; i < 16; i++) { if (k[i] !== m[i]) same = false; k[i] = m[i]; }
    for (let i = 0; i < 7; i++) { if (k[16 + i] !== vals[i]) same = false; k[16 + i] = vals[i]; }
    if (same) return;
    this.reproject = false;
    const camDir = this._c2.set(0, 0, 1).applyQuaternion(cam.quaternion);
    for (const pt of this.pts) {
      const c = COMPONENT[pt.id], e = EXPLODE[c.node] || ZERO3;
      const turning = pt.id === 's-magnet';                            // the only label on a turning part that is not on the axis
      const kk = c.node === 'rfidKey' ? this.state.keyPos : 0;
      const spot = this.labelSpot(c, cam, e, f);
      const p = this._v.set(spot.anchor[0] + e[0] * f + KEY_PRESENT[0] * kk, spot.anchor[1] + e[1] * f + KEY_PRESENT[1] * kk, spot.anchor[2] + e[2] * f + KEY_PRESENT[2] * kk);
      if (turning) { const y = p.y - AXIS.y, z = p.z - AXIS.z, co = Math.cos(this.angle), si = Math.sin(this.angle); p.y = AXIS.y + y * co - z * si; p.z = AXIS.z + y * si + z * co; }
      const view = cam === this.ortho ? camDir : this._c.copy(cam.position).sub(p).normalize();
      const facing = spot.onCut ? 1 : this._n.fromArray(spot.normal).normalize().dot(view);
      const covered = c.kind === 'motorpart' && (this.state.cutaway && !spot.onCut && (this.clipSection.distanceToPoint(p) < -0.5 || (c.cut && this.clip.distanceToPoint(p) < -0.5)) || (c.inside && f < 0.02 && !this.state.cutaway && !this.state.xray));
      p.project(cam);
      const shown = this.shown(OWNER[pt.id]) && !(turning && (this.shownRpm > 0.5 || this.demoTurn));     // a label that runs round with the disc could not be clicked
      pt.x = ((p.x + 1) / 2) * this.w; pt.y = ((1 - p.y) / 2) * this.h; pt.back = facing < -0.15 || !!covered || !!pt.covered;
      pt.inView = p.z < 1 && Math.abs(p.x) <= 1.02 && Math.abs(p.y) <= 1.02 && shown && !(OWNER[pt.id].part === 'harness' && (f > 0.02 || !this.state.wiring));
    }
    // orientation indicator: the rig's x / y / z axes in screen space (x right, y up, z towards the viewer), from the camera's rotation only
    const inv = this._q.copy(cam.quaternion).invert();
    for (const a of this.axes) { const v = this._v.set(...a.dir).applyQuaternion(inv); a.x = v.x; a.y = v.y; a.z = v.z; }
    this.cb.onProject?.(this.pts, this.w, this.h, this.axes);
  }
}
