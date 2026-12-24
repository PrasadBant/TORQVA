// Renderer of the 3D hardware twin (Three.js, no React): a breadboard wiring workspace. It draws what the scene model says and reports what the person points at; it
// decides nothing about the hardware.
//
// Rendering is ON DEMAND: a frame is drawn only when the camera moves, the selection / mode / filter / theme / states / live chips change, or a camera move is animating.
// It stops while the canvas is off screen or the page is hidden. An adaptive pixel ratio (the same governor the motor twin uses) keeps interaction fluid on weaker
// graphics, and dispose() frees every GPU object this class made. A lost WebGL context is reported once through onLost so the page can fall back to the 2D views.
//
// What is drawn (scene.js + breadboard.js decide; this file only draws):
//   - the controller on its plate (pads in LOGICAL order, the board is NOT_VERIFIED), with its documented 3V3 / GND pins;
//   - the sensor and peripheral breadboards (ILLUSTRATIVE teaching layout) with their modules seated, header pins in the holes of the model's placement;
//   - one Dupont jumper per firmware wire (pad → a hole in the module's strip, or the header pin of a part off the boards), dashed while not physically verified;
//   - the documented power / ground jumpers (ESP32 3V3 / GND → rail, rail → module VCC / GND strip) with a tracer-striped sleeve: documented intent, not verified;
//   - the documented passives seated across their holes (or standing beside the part they serve), and the separate "Motor power" zone (PSU, driver, bulk capacitor,
//     motor) whose heavy cables never touch a breadboard.
// What shows in each mode is scene.js's itemShown / wireShown; what is lit is resolveSelection's sets. Neither rule is re-implemented here.
import {
  AmbientLight, Box3, CanvasTexture, Color, DirectionalLight, EdgesGeometry, Group, HemisphereLight, LineBasicMaterial, LineSegments, Matrix4, Mesh, MeshBasicMaterial,
  MeshStandardMaterial, NeutralToneMapping, OrthographicCamera, PCFShadowMap, PerspectiveCamera, PlaneGeometry, PMREMGenerator, Path, Quaternion, Raycaster, Scene, Shape,
  ShapeGeometry, ShadowMaterial, Sphere, Vector2, Vector3, BoxGeometry, SRGBColorSpace,
} from 'three';
import { SIGNAL_CATEGORY, signalCategory } from '../pinStyle.js';
import { AutoQuality, QUALITY_PRESETS, resolvePreset } from './quality.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { roundedBox } from './roundedBox.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { canvas2d, studioEnvironment } from '../../shared/twin3d/look.js';
import { QualityGovernor } from '../../shared/twin3d/quality.js';
import { createRendererPool } from '../../shared/rendererPool.js';
import { isController, itemShown, partById, resolveSelection } from './scene.js';
import { WORKSPACE, layoutWorkspace, netOfHole, parseHole } from './breadboard.js';
import { BREADBOARD, DUPONT, NET_HEX, buildBreadboard, buildCable, buildCeramic, buildComponent, buildElectrolytic, buildEsp32, buildJumper, buildResistor, makeKit, materialLibrary, passiveParts, seatOnBoard, terminalOf } from './parts.js';

const D2R = Math.PI / 180;
const TONE_HEX = { ok: '#2fa866', info: '#3b82f6', warn: '#e0a21a', crit: '#e05345', off: '#8b929a' };
const THEME = {
  light: { floor: '#dfe4ea', plate: '#eef1f5', mat: '#e4e9ef', abs: '#f3f0e7', exposure: 1.0, env: 1.35, accent: '#1d4ed8', shadow: 0.2, socket: '#25272c' },
  dark: { floor: '#232932', plate: '#323a46', mat: '#2a313b', abs: '#d6d1c4', exposure: 1.2, env: 1.5, accent: '#7fb0ff', shadow: 0.5, socket: '#1c1d21' },
};
const reduced = () => { try { return typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches; } catch { return false; } };
const ease = (t) => (t < 0.5 ? 2 * t * t : 1 - ((-2 * t + 2) ** 2) / 2);
export const PRESETS = { iso: { az: 16, polar: 62 }, top: { az: 0, polar: 3 }, front: { az: 0, polar: 78 }, side: { az: 90, polar: 78 } };
/** The colour of a firmware wire / pad / signal net: the studio's signal convention (pinStyle.js), never a claim about the physical wire colour. */
const wireHex = (w) => signalCategory(w).hex;
const GIZMO_AXES = [['x', new Vector3(1, 0, 0)], ['y', new Vector3(0, 1, 0)], ['z', new Vector3(0, 0, 1)]];
const PLATE_TOP = -1.6; const PLATE_H = 3.0;                       // everything stands on the bench plates: a board's underside is at y = -1.6
const DIM = 0.5;                                                   // how far the parts a selection does not involve are dimmed (subtle: still plainly there)
const NET_TINT = { power: '#ff5a4f', ground: '#a7b0bb', motor_power: '#ff6a3d' };
const FAR = Infinity;
const renderers = createRendererPool();                             // the studio's renderer is kept between mounts (rendererPool.js)

export class PinTwinEngine {
  /**
   * host: the element the engine puts its canvas in and whose size the canvas follows (the canvas is lent with its renderer and detached on dispose; a lost context
   * is never reused). labelLayer: an element the engine fills with absolutely positioned label chips.
   * handlers: { onSelect(sel|null), onHover({ kind, sel, label, x, y }|null), onLost(), onWarm(bool) }.
   */
  constructor(host, labelLayer, handlers = {}) {
    const m0 = performance.now();
    this.lease = renderers.borrow();                                 // throws when WebGL 2 cannot start
    const canvas = this.canvas = this.lease.canvas;
    canvas.className = 'pin3d-canvas'; canvas.setAttribute('role', 'img'); canvas.dataset.testid = 'pin3d-canvas';
    canvas.setAttribute('aria-label', 'Interactive 3D breadboard workspace of the ESP32-S3 and the hardware wired to it. The Wiring Diagram and Pin Table are the text equivalents.');
    host.insertBefore(canvas, host.firstChild);
    this.layer = labelLayer; this.host = host; this.h = handlers;
    labelLayer?.setAttribute?.('data-mode', 'overview');
    this.theme = 'light'; this.disposed = false; this.lost = false; this.visible = true;
    this.model = null; this.sel = null; this.filter = 'all'; this.mode = 'overview'; this.hover = null; this.showAll = false;
    this.insets = { top: 0, right: 0, bottom: 0, left: 0 }; this.insetCur = { top: 0, right: 0, bottom: 0, left: 0 };    // the part of the stage covered by floating controls, the details panel and (narrow screens) the bottom sheet
    this.userMoved = false; this.autoFramed = false; this.preset = 'iso';
    this.stats = { frames: 0, last: 0, ema: 0, max: 0, builds: 0, buildMs: 0, warmMs: null, drawCalls: 0, triangles: 0 };
    const r = this.renderer = this.lease.renderer;
    r.setRenderTarget(null);
    const mRenderer = performance.now();
    this.maxRatio = Math.min(typeof devicePixelRatio === 'number' ? devicePixelRatio : 1, 2);
    // graphics quality: the person's choice ('auto' | 'performance' | 'balanced' | 'ultra'); Auto's controller picks between Performance and Balanced (quality.js)
    this.qualityChoice = handlers.quality || 'auto'; this.autoQ = new AutoQuality();
    this.preset_q = resolvePreset(this.qualityChoice, this.autoQ);
    this.quality = new QualityGovernor(Math.min(this.maxRatio, this.preset_q.ratioCap));
    r.setPixelRatio(this.quality.ratio);
    r.outputColorSpace = SRGBColorSpace; r.toneMapping = NeutralToneMapping; r.toneMappingExposure = 1.0;
    r.shadowMap.enabled = true; r.shadowMap.type = PCFShadowMap; r.shadowMap.autoUpdate = false; r.shadowMap.needsUpdate = true;
    r.setClearColor(0x000000, 0);

    this.scene = new Scene();
    // Two cameras share one pose: the perspective camera (Realistic, Overview) and an orthographic one (Beginner's top-down plan, or the person's choice). Framing is
    // always computed with the perspective camera; the orthographic frustum is sized each frame from the same distance, so a fit or focus means the same in both.
    this.persp = this.camera = new PerspectiveCamera(30, 1, 5, 3000);
    this.ortho = new OrthographicCamera(-1, 1, 1, -1, -2000, 4000);
    this.projection = 'perspective'; this.projAuto = false;
    this.pmrem = new PMREMGenerator(r);
    const studio = studioEnvironment();
    this.envTarget = this.pmrem.fromScene(studio, 0.03);
    studio.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); });   // the kept renderer would otherwise hold their GPU buffers
    this.scene.environment = this.envTarget.texture;
    const mEnv = performance.now();
    this.lights = this.makeLights();
    this.applyShadowPreset();
    this.lib = materialLibrary();
    this.hitMat = new MeshBasicMaterial({ visible: false });        // shared by every invisible pick tube
    this.root = new Group(); this.scene.add(this.root);       // everything the model builds lives here and is replaced as one
    this.floor = this.makeFloor();

    const c = this.controls = new OrbitControls(this.camera, canvas);
    c.enableDamping = true; c.dampingFactor = 0.09; c.rotateSpeed = 0.7; c.zoomSpeed = 0.8; c.panSpeed = 0.8;
    c.minDistance = 40; c.maxDistance = 1500; c.minPolarAngle = 2 * D2R; c.maxPolarAngle = 86 * D2R; c.screenSpacePanning = false;
    c.minZoom = 0.2; c.maxZoom = 14;                                      // the orthographic view zooms by scale, within the same limits the perspective distance has
    c.addEventListener('change', this.onControls = () => { this.clampTarget(); this.invalidate(); });
    c.addEventListener('start', this.onControlsStart = () => { this.moving = true; this.userMoved = true; this.autoFramed = false; this.tween = null; this.invalidate(); });          // a person is dragging: frames run continuously until it ends
    c.addEventListener('end', this.onControlsEnd = () => { this.moving = false; this.idleSoon(); });
    this.ray = new Raycaster(); this.ndc = new Vector2();
    this.labels = new Map(); this.chipEls = new Map(); this.chips = null; this.compScreen = new Map();
    this.tween = null; this.raf = 0; this.moveRaf = 0;
    this._v = new Vector3(); this._v2 = new Vector3(); this._c = new Color();          // scratch objects for the per-frame paths

    canvas.addEventListener('webglcontextlost', this.onCtxLost = (e) => { e.preventDefault(); this.lost = true; this.stop(); this.h.onLost?.(); });
    // pointer moves are picked once per animation frame (the last move wins), never once per event
    canvas.addEventListener('pointermove', this.onMove = (e) => { this.pendingMove = e; if (!this.moveRaf) this.moveRaf = requestAnimationFrame(() => { this.moveRaf = 0; const ev = this.pendingMove; this.pendingMove = null; if (ev && !this.disposed) this.pointer(ev, false); }); });
    canvas.addEventListener('pointerdown', this.onDown = (e) => { this.down = { x: e.clientX, y: e.clientY, t: performance.now() }; });
    canvas.addEventListener('pointerup', this.onUp = (e) => { if (this.down && Math.hypot(e.clientX - this.down.x, e.clientY - this.down.y) < 5) this.pointer(e, true); this.down = null; });
    canvas.addEventListener('pointerleave', this.onLeave = () => { this.pendingMove = null; if (this.hover) { this.hover = null; this.h.onHover?.(null); this.refreshLabelSet(); this.paintHoles(); this.invalidate(); } });
    this.ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => this.resize()) : null; this.ro?.observe(host);
    this.io = typeof IntersectionObserver !== 'undefined' ? new IntersectionObserver(([en]) => { this.visible = en.isIntersecting; if (this.visible) this.invalidate(); }) : null; this.io?.observe(canvas);
    document.addEventListener('visibilitychange', this.onVis = () => { if (!document.hidden) this.invalidate(); });
    canvas.__pin3d = this;     // test and measurement hook: nothing in the app reads it (canvas.__pin3d.stats: frames, buildMs, warmMs, drawCalls, triangles, init)
    this.setTheme('light'); this.resize();
    this.stats.init = { startedAtMs: Math.round(m0), rendererMs: +(mRenderer - m0).toFixed(1), environmentMs: +(mEnv - mRenderer).toFixed(1), totalMs: +(performance.now() - m0).toFixed(1) };
  }

  // ---------------------------------------------------------------------------------------------------------------- scene set-up
  makeLights() {
    const hemi = new HemisphereLight(0xe6edf7, 0x23272e, 0.36);
    const key = new DirectionalLight(0xfff6ec, 2.3); key.position.set(-160, 320, 220); key.target.position.set(0, 0, 0);
    key.castShadow = true; key.shadow.mapSize.set(2048, 2048); key.shadow.bias = -0.0004; key.shadow.normalBias = 0.6; key.shadow.radius = 3;
    const sc = key.shadow.camera; sc.left = -320; sc.right = 320; sc.top = 260; sc.bottom = -260; sc.near = 60; sc.far = 900;
    const rim = new DirectionalLight(0xd6e2ff, 0.9); rim.position.set(220, 140, -240);
    const fill = new DirectionalLight(0xe8eeff, 0.5); fill.position.set(260, 120, 200);
    const amb = new AmbientLight(0xffffff, 0.08);
    this.scene.add(hemi, key, key.target, rim, fill, amb);
    return { hemi, key, rim, fill, amb };
  }

  makeFloor() {
    const g = new Group();
    const mat = new MeshBasicMaterial({ color: 0xffffff, transparent: true, depthWrite: false, opacity: 0.94 });
    const y = PLATE_TOP - PLATE_H - 0.1;
    const mesh = new Mesh(new PlaneGeometry(1600, 1600), mat); mesh.rotation.x = -Math.PI / 2; mesh.position.y = y; mesh.renderOrder = -2;
    this.floorTex = this.fadeTexture(); mat.alphaMap = this.floorTex; mat.color.set(THEME.light.floor);
    const sh = new Mesh(new PlaneGeometry(1000, 800), new ShadowMaterial({ opacity: 0.2 })); sh.rotation.x = -Math.PI / 2; sh.position.y = y + 0.05; sh.receiveShadow = true;
    g.add(mesh, sh); this.scene.add(g);
    return { g, mat, sh };
  }

  /** The alpha map of the round studio floor: white in the middle fading to black, so the floor has no edge for the camera to find. Null where no 2D canvas exists (tests). */
  fadeTexture() {
    const cv = canvas2d(256, 256);
    if (!cv) return null;
    const { c, g } = cv;
    const grd = g.createRadialGradient(128, 128, 20, 128, 128, 128);
    grd.addColorStop(0, '#fff'); grd.addColorStop(0.55, '#ebebeb'); grd.addColorStop(1, '#000');
    g.fillStyle = '#000'; g.fillRect(0, 0, 256, 256); g.fillStyle = grd; g.fillRect(0, 0, 256, 256);
    return new CanvasTexture(c);
  }

  setTheme(theme) {
    this.theme = theme === 'dark' ? 'dark' : 'light';
    const t = THEME[this.theme];
    this.renderer.toneMappingExposure = t.exposure; this.scene.environmentIntensity = t.env;
    this.floor.mat.color.set(t.floor); this.floor.sh.material.opacity = t.shadow;
    if (this.plateMesh) { this.plateMesh.material.color.set(t.plate); }
    if (this.matMesh) { this.matMesh.material.color.set(t.mat); }
    this.boards?.forEach((b) => { b.built.bodyMat.color.set(t.abs); b.built.socketColor.set(t.socket); });
    if (this.outline) this.outline.material.color.set(t.accent);
    if (this.model && this.esp) this.applyState(); else this.paintHoles();     // wire sheen depends on the theme
    this.refreshLabelTheme(); this.invalidate();
  }

  // ---------------------------------------------------------------------------------------------------------------- quality, projection, gizmo, snapshot
  /** Shadow map size and softness of the current preset (the map is re-made only when its size changes). */
  applyShadowPreset() {
    const key = this.lights?.key; if (!key) return;
    const p = this.preset_q;
    if (key.shadow.mapSize.x !== p.shadowMap) { key.shadow.mapSize.set(p.shadowMap, p.shadowMap); key.shadow.map?.dispose(); key.shadow.map = null; }
    key.shadow.radius = p.shadowRadius;
    this.renderer.shadowMap.needsUpdate = true;
  }

  /** Switch to a concrete preset: resolution cap and shadows. Nothing about what is drawn changes. */
  usePreset(preset) {
    if (this.preset_q === preset) return;
    this.preset_q = preset;
    this.quality = new QualityGovernor(Math.min(this.maxRatio, preset.ratioCap));
    this.renderer.setPixelRatio(this.quality.ratio);
    this.applyShadowPreset();
    this.h.onQuality?.({ choice: this.qualityChoice, level: preset.key });
    this.labelsDirty = true; this.invalidate();
  }

  /** The person's quality choice: 'auto' | 'performance' | 'balanced' | 'ultra'. Returns the concrete preset now in use. */
  setQuality(choice) {
    this.qualityChoice = ['auto', 'performance', 'balanced', 'ultra'].includes(choice) ? choice : 'auto';
    if (this.qualityChoice === 'auto') this.autoQ = new AutoQuality();
    const before = this.preset_q;
    this.usePreset(resolvePreset(this.qualityChoice, this.autoQ));
    if (before === this.preset_q) this.h.onQuality?.({ choice: this.qualityChoice, level: this.preset_q.key });
    return this.preset_q.key;
  }

  /** 'perspective' | 'orthographic'. `auto`: a switch the mode made (Beginner), undone when the mode is left; a switch the person made stays. */
  setProjection(kind, auto = false) {
    const next = kind === 'orthographic' ? 'orthographic' : 'perspective';
    if (!auto) this.projAuto = false; else if (next === 'orthographic' && this.projection === 'perspective') this.projAuto = true;
    if (next === this.projection) return;
    const from = this.camera; const to = next === 'orthographic' ? this.ortho : this.persp;
    if (next === 'perspective' && this.ortho.zoom !== 1) {                // keep the apparent size: an orthographic zoom becomes a perspective distance
      const t = this.controls.target; const d = from.position.clone().sub(t);
      this.persp.position.copy(t).addScaledVector(d, 1 / this.ortho.zoom);
    } else to.position.copy(from.position);
    to.quaternion.copy(from.quaternion); to.up.copy(from.up);
    this.ortho.zoom = 1; this.ortho.updateProjectionMatrix();
    this.camera = to; this.controls.object = to; this.projection = next;
    this.insetCur = { ...this.insets }; this.applyInset(); this.syncOrtho();
    this.controls.update();
    this.h.onProjection?.(next);
    this.labelsDirty = true; this.invalidate();
  }

  /** Size the orthographic frustum from the pose distance, so it shows what the perspective camera would show at the target. */
  syncOrtho() {
    if (this.camera !== this.ortho || !this.vw) return;
    const d = this.ortho.position.distanceTo(this.controls.target);
    const hh = d * Math.tan((this.persp.fov * D2R) / 2); const hw = hh * (this.vw / this.vh || 1);
    const o = this.ortho;
    if (o.top !== hh || o.right !== hw) { o.left = -hw; o.right = hw; o.top = hh; o.bottom = -hh; o.updateProjectionMatrix(); }
  }

  /** An element holding [data-axis="x|y|z"] children: the engine places them each frame the camera turns (a small orientation gizmo; pure DOM, no extra draw). */
  setGizmo(el) { this.gizmo = el || null; this.gizmoKey = ''; this.invalidate(); }

  drawGizmo() {
    const g = this.gizmo; if (!g) return;
    const q = this._q || (this._q = new Quaternion());
    q.copy(this.camera.quaternion).invert();
    const key = q.toArray().map((x) => x.toFixed(3)).join(',');
    if (key === this.gizmoKey) return; this.gizmoKey = key;
    GIZMO_AXES.forEach(([k, axis]) => {
      const el = g.querySelector(`[data-axis="${k}"]`); if (!el) return;
      const v = this._v2.copy(axis).applyQuaternion(q);
      el.style.setProperty('--gx', v.x.toFixed(3)); el.style.setProperty('--gy', (-v.y).toFixed(3));
      el.style.zIndex = v.z > 0 ? '2' : '1'; el.dataset.back = v.z < -0.2 ? 'true' : 'false';
    });
  }

  /**
   * A PNG of the 3D view as drawn now (a fresh frame is rendered first in the same task, so the drawing buffer still holds it). The HTML labels are drawn on top by the
   * page, not into the canvas: `labels` (an array of { x, y, text }) are painted onto the image here, so the export reads like the screen.
   */
  snapshot({ labels = true, background = null } = {}) {
    if (this.lost || this.disposed) return null;
    this.syncOrtho();
    this.renderer.render(this.scene, this.camera);
    const src = this.canvas; const w = src.width, h = src.height;
    const out = typeof document !== 'undefined' ? document.createElement('canvas') : null;
    const g = out?.getContext?.('2d');
    if (!g) return src.toDataURL('image/png');
    out.width = w; out.height = h;
    g.fillStyle = background || (this.theme === 'dark' ? '#161b22' : '#f4f6f9'); g.fillRect(0, 0, w, h);
    g.drawImage(src, 0, 0);
    if (labels) {
      const k = w / (this.canvas.clientWidth || w);
      g.font = `600 ${Math.round(12 * k)}px system-ui, sans-serif`; g.textAlign = 'center'; g.textBaseline = 'bottom';
      this.labels.forEach((l) => {
        if (l.el.style.display === 'none' || !l.at) return;
        const tw = g.measureText(l.text).width + 12 * k; const x = l.at.x * k, y = l.at.y * k;
        g.fillStyle = this.theme === 'dark' ? 'rgba(22,27,34,.88)' : 'rgba(255,255,255,.92)'; g.fillRect(x - tw / 2, y - 20 * k, tw, 18 * k);
        g.fillStyle = this.theme === 'dark' ? '#e6edf3' : '#1f2328'; g.fillText(l.text, x, y - 4 * k);
      });
    }
    return out.toDataURL('image/png');
  }

  // ---------------------------------------------------------------------------------------------------------------- building the model
  /** Replace the scene content. `ctx`: { ledStates } (the firmware's sensor-LED mirror, or empty). Cheap enough to call when the pin data changes, not on every state tick. */
  setModel(model, ctx = {}) {
    const t0 = performance.now();
    this.clearContent();
    this.model = model;
    const root = this.root; const lib = this.lib; const S = WORKSPACE.espScale;
    // 1. the breadboards (illustrative) and the parts, each centred on its own footprint
    this.boards = new Map();
    (model.boards || []).forEach((b) => { const kit = makeKit(lib); const built = buildBreadboard(kit, b, { socketHex: THEME[this.theme].socket }); built.bodyMat.color.set(THEME[this.theme].abs); this.boards.set(b.id, { spec: b, built, kit, group: built.group }); });
    // Built parts are cached per engine, keyed by everything they are built from (the component's identity and rows, the pads, the seat or placement). A rebuild reuses
    // an unchanged part's geometry and materials instead of making them again; an entry this build does not use is freed below, and dispose() frees the rest.
    const cache = this.partCache || (this.partCache = new Map()); const used = new Set();
    const cached = (key, make) => { let e = cache.get(key); if (!e) { e = make(); cache.set(key, e); } used.add(key); e.b.group.position.set(0, 0, 0); e.b.group.rotation.set(0, 0, 0); e.b.group.scale.set(1, 1, 1); return e; };
    const sig = (c) => [c?.id, c?.kind, c?.group, c?.name, c?.short, (c?.rows || []).map((r) => [r.pin_name, r.signal, r.gpio, r.class])];
    const espComp = model.components.find((c) => isController(model, c.id)) || null;
    const espKey = JSON.stringify(['esp', sig(espComp), model.pads.map((p) => [p.gpio, p.state, p.row, p.col, p.classes, p.users.map((u) => [u.signal, u.class, u.pin_name])])]);
    const espE = cached(espKey, () => { const kit = makeKit(lib); return { kit, b: buildEsp32(kit, espComp || { id: 'esp32', rows: [] }, model.pads) }; });
    const kitE = espE.kit; const board = espE.b;
    const espId = espComp ? espComp.id : 'esp32';
    const docTerms = (id) => [...new Set((model.wiring?.nets || []).flatMap((n) => n.members.filter((m) => m.component === id).map((m) => m.terminal)).filter((t) => /^(VCC|GND|3V3)$/i.test(t)))];
    const built = new Map();
    [...model.components, ...(model.documentedParts || [])].forEach((comp) => {
      if (comp === espComp) return;
      const pl = model.placements?.[comp.id];
      let ctxc;
      if (pl) {
        const bs = this.boards.get(pl.board);
        const rowZ = bs ? bs.built.holeLocal(pl.pins[0]?.holeId)?.z ?? 0 : 0;
        const edge = bs ? bs.built.size.d / 2 - pl.bodyDir * rowZ : 20;
        ctxc = { ...ctx, facing: -pl.bodyDir, seat: { pins: pl.pins, edge, drop: BREADBOARD.height } };
      } else ctxc = { ...ctx, facing: 1, extraTerminals: docTerms(comp.id) };
      const key = JSON.stringify(['part', sig(comp), !!comp.documented, ctxc.facing, ctxc.seat ? [ctxc.seat.pins.map((p) => [p.terminal, p.holeId, p.kind]), ctxc.seat.edge, ctxc.seat.drop] : null, ctxc.extraTerminals || null]);
      const { kit, b } = cached(key, () => { const k = makeKit(lib); return { kit: k, b: buildComponent(k, comp, ctxc) }; });
      const lit = ctx.ledStates || {}; b.ledMats?.forEach((m, i) => { m.emissiveIntensity = lit[i] === 1 ? 2.2 : 0; });     // a reused part takes this build's LED states
      const turn = !pl && comp.rows?.length && (comp.group === 'Motor and drive');       // a driver in the motor zone turns its header towards the controller (-x)
      built.set(comp.id, { kit, b, pl, turn });
    });
    this.evictParts(used);                                              // parts the new model no longer has (or builds differently) are freed now
    // 2. lay the workspace out from the real footprints (breadboard.js)
    const sizes = { [espId]: { w: board.size.w * S, d: board.size.d * S } };
    built.forEach((v, id) => { sizes[id] = v.turn ? { w: v.b.size.d, d: v.b.size.w } : v.b.size; });
    const lay = this.layout = layoutWorkspace(model, sizes);
    this.espSize = sizes[espId];
    // 3. the bench: one plate per zone and per breadboard, merged into one mesh
    this.buildPlates(lay);
    this.boards.forEach((bs, id) => { const p = lay.boards[id] || { cx: 0, cz: 0 }; bs.group.position.set(p.cx, PLATE_TOP, p.cz); root.add(bs.group); bs.group.updateMatrixWorld(true); });
    // 4. the controller
    const eg = board.group; eg.userData = { compId: espId, kit: kitE };
    eg.scale.setScalar(S); eg.position.set(0, 1.6 * (S - 1), 0);        // its underside rests on the bench plate like every other board
    root.add(eg); eg.updateMatrixWorld(true);
    this.esp = { group: eg, board, kit: kitE };
    this.parts = new Map([[espId, { group: eg, kit: kitE, comp: espComp, terminals: board.terminals, frame: null, scale: S, isEsp: true }]]);
    this.proxies = []; this.seatedGroups = [];
    const proxy = (id, box) => { const s = box.getSize(new Vector3()); const c = box.getCenter(new Vector3()); const p = new Mesh(new BoxGeometry(s.x, s.y, s.z), this.hitMat); p.position.copy(c); p.userData = { compId: id, proxy: true }; root.add(p); this.proxies.push(p); return p; };
    proxy(espId, new Box3(new Vector3(-sizes[espId].w / 2, eg.position.y - 1.6 * S, -sizes[espId].d / 2), new Vector3(sizes[espId].w / 2, eg.position.y + 3.4 * S, sizes[espId].d / 2)));
    // 5. the other parts: seated on their breadboard, or placed in their zone; each with a thin status frame
    built.forEach((v, id) => {
      const comp = partById(model, id);
      const g = v.b.group; g.userData = { compId: id, kit: v.kit };
      let frameY = PLATE_TOP + 0.04; let seatErr = null;
      if (v.pl && this.boards.has(v.pl.board)) {
        const bs = this.boards.get(v.pl.board);
        seatErr = seatOnBoard(v.b, v.pl, bs.built, bs.group);
        frameY = PLATE_TOP + BREADBOARD.height + 0.06;
        this.seatedGroups.push(g);
      } else {
        const [x, z] = lay.pos[id] || [0, 0];
        if (v.turn) g.rotation.y = -Math.PI / 2;
        g.position.set(x, v.b.floatY || 0, z);
      }
      root.add(g); g.updateMatrixWorld(true);
      const bb = new Box3().setFromObject(g);
      const fs = { w: bb.max.x - bb.min.x, d: bb.max.z - bb.min.z };
      const frame = this.makeFrame(fs, comp?.tone); frame.position.set((bb.min.x + bb.max.x) / 2, frameY, (bb.min.z + bb.max.z) / 2); root.add(frame);
      this.parts.set(id, { group: g, kit: v.kit, comp, terminals: v.b.terminals, size: v.b.size, frame, ledMats: v.b.ledMats || null, seated: !!v.pl, seatErr });
      // a pick / occlusion proxy above the board surface only (the pins in the holes must not hide the holes round them)
      if (v.pl) bb.min.y = Math.max(bb.min.y, PLATE_TOP + BREADBOARD.height + 0.6);
      if (!v.pl || id !== 'ds18b20') proxy(id, bb);
    });
    root.updateMatrixWorld(true);
    // wires, jumpers, passives and cables get a kit of their own: their materials fade on their own rule, never with the controller's (which is never dimmed)
    this.wireKit = makeKit(lib);
    this.buildWires(model);
    this.buildPowerJumpers(model);
    this.buildPassives(model, lay);
    this.buildCables(model);
    this.pickParts = [...this.proxies, board.pinMesh, board.capMesh];
    this.pickBoards = [...this.boards.values()].flatMap((b) => [b.built.holeMesh, b.group.children.find((o) => o.userData.body)]).filter(Boolean);
    this.buildOutline();
    this.buildLabelSpecs();
    this.sceneBox = this.computeBox();
    this.applyState();
    this.fit(true, this.preset);
    this.renderer.shadowMap.needsUpdate = true;
    this.stats.builds += 1; this.stats.buildMs = +(performance.now() - t0).toFixed(1);
    this.warm();
    this.invalidate();
  }

  /** The first draw compiles every shader program. Done in one blocking call that is more than a second on a cold shader cache; compileAsync lets the browser compile them in
   *  parallel while the page stays responsive. Nothing is drawn until it finishes (the workspace shows "Preparing…"); if it is unsupported or fails, drawing proceeds as before. */
  warm() {
    if (this.warmed || !this.renderer?.compileAsync) { this.warmed = true; return; }
    this.warmed = true; this.warming = true; this.h.onWarm?.(true);
    const t0 = performance.now();
    const done = () => { this.stats.warmMs = +(performance.now() - t0).toFixed(1); this.warming = false; this.h.onWarm?.(false); this.invalidate(); };
    try { this.renderer.compileAsync(this.scene, this.camera).then(done, done); } catch { done(); }
  }

  /** A thin rounded-rectangle frame round a part, in the colour of its live state (the state also shows as a dot on its name). */
  makeFrame(size, tone) {
    const w = (size?.w || 20) + 5, d = (size?.d || 20) + 5;
    const outer = new Shape(); this.rr(outer, w, d, 2.4);
    const inner = new Path(); this.rr(inner, w - 1.6, d - 1.6, 1.8); outer.holes.push(inner);
    const m = new Mesh(new ShapeGeometry(outer, 10).rotateX(-Math.PI / 2), new MeshBasicMaterial({ color: TONE_HEX[tone] || TONE_HEX.off, transparent: true, opacity: 0.85, depthWrite: false }));
    m.renderOrder = 1;
    return m;
  }

  rr(p, w, d, r) {
    const x = -w / 2, y = -d / 2; const k = Math.min(r, w / 2 - 0.001, d / 2 - 0.001);
    p.moveTo(x + k, y); p.lineTo(x + w - k, y); p.absarc(x + w - k, y + k, k, -Math.PI / 2, 0, false); p.lineTo(x + w, y + d - k); p.absarc(x + w - k, y + d - k, k, 0, Math.PI / 2, false);
    p.lineTo(x + k, y + d); p.absarc(x + k, y + d - k, k, Math.PI / 2, Math.PI, false); p.lineTo(x, y + k); p.absarc(x + k, y + k, k, Math.PI, Math.PI * 1.5, false);
  }

  /** The bench: a low plate under the controller and under the motor-power zone, and a work mat under each breadboard, all merged into one mesh per material. */
  buildPlates(lay) {
    const t = THEME[this.theme];
    const plates = []; const mats = [];
    lay.zones.forEach((z) => plates.push(roundedBox(z.w, PLATE_H, z.d, 3, 2.4).translate(z.cx, PLATE_TOP - PLATE_H / 2, z.cz)));
    Object.values(lay.boards).forEach((b) => mats.push(roundedBox(b.w + 14, PLATE_H, b.d + 14, 3, 3.2).translate(b.cx, PLATE_TOP - PLATE_H / 2, b.cz)));
    this.plateRects = [...lay.zones, ...Object.values(lay.boards).map((b) => ({ ...b, w: b.w + 14, d: b.d + 14 }))];
    if (plates.length) {
      this.plateMesh = new Mesh(mergeGeometries(plates, false), new MeshStandardMaterial({ color: t.plate, roughness: 0.82, metalness: 0 }));
      this.plateMesh.receiveShadow = true; this.plateMesh.userData = { plate: true }; this.root.add(this.plateMesh);
    }
    if (mats.length) {
      this.matMesh = new Mesh(mergeGeometries(mats, false), new MeshStandardMaterial({ color: t.mat, roughness: 0.9, metalness: 0 }));
      this.matMesh.receiveShadow = true; this.matMesh.userData = { plate: true }; this.root.add(this.matMesh);
    }
    plates.forEach((p) => p.dispose()); mats.forEach((p) => p.dispose());
  }

  /** The bounds of the bench and the corner points of every part, board and plate: the camera is fitted to the points, not to one big box with empty corners. */
  computeBox() {
    const box = new Box3(); const pts = [];
    const add = (b) => { for (const x of [b.min.x, b.max.x]) for (const y of [b.min.y, b.max.y]) for (const z of [b.min.z, b.max.z]) pts.push(new Vector3(x, y, z)); box.union(b); };
    this.parts.forEach((p) => add(new Box3().setFromObject(p.group)));
    this.boards.forEach((b) => add(new Box3().setFromObject(b.group)));
    (this.plateRects || []).forEach((r) => add(new Box3(new Vector3(r.cx - r.w / 2, PLATE_TOP - PLATE_H, r.cz - r.d / 2), new Vector3(r.cx + r.w / 2, PLATE_TOP, r.cz + r.d / 2))));
    this.fitPoints = pts;
    return box;
  }

  // ---------------------------------------------------------------------------------------------------------------- positions of model things
  holeWorld(id) {
    const p = parseHole(id); const bs = p && this.boards.get(p.board);
    const l = bs?.built.holeLocal(id);
    return l ? bs.group.localToWorld(l) : null;
  }
  padWorld(gpio) { const i = this.model.pads.findIndex((p) => p.gpio === gpio); return i < 0 ? null : this.esp.group.localToWorld(this.esp.board.anchors[i].clone()); }
  termWorld(component, terminal) { const p = this.parts.get(component); const t = p && terminalOf(p.terminals, terminal); return t ? p.group.localToWorld(t.clone()) : null; }
  /** The world position of a jumper end: a hole, a GPIO pad, or a part's terminal. */
  endWorld(end) { if (!end) return null; if (end.hole) return this.holeWorld(end.hole); if (end.gpio != null) return this.padWorld(end.gpio); if (end.component) return this.termWorld(end.component, end.terminal); return null; }
  /** Which way a cable leaves a terminal: straight up from a pin top, otherwise out from the part's centre (a screw terminal faces outwards, the motor's tabs face back). */
  termDir(component, terminal) {
    const p = this.parts.get(component); const t = p && terminalOf(p.terminals, terminal);
    if (!t) return new Vector3(0, 1, 0);
    if (p.isEsp) return new Vector3(1, 0, 0);
    const c = new Box3().setFromObject(p.group).getCenter(new Vector3()); const w = p.group.localToWorld(t.clone());
    const d = new Vector3(w.x - c.x, 0, w.z - c.z);
    return d.lengthSq() > 1e-6 ? d.normalize() : new Vector3(0, 1, 0);
  }

  // ---------------------------------------------------------------------------------------------------------------- jumpers (firmware wires)
  /**
   * One Dupont jumper per firmware wire, routed like bench wiring: up from the pad, out over the corridor to a track, along it, over the board's free near half and down
   * into the hole (or onto the header pin of a part off the boards). One TRACK per pad: wires that share a pad share it, different pads never run over each other, and
   * the track nearest the controller runs highest, so a wire going on to its part passes over the tracks beyond it.
   */
  buildWires(model) {
    this.wires = new Map();
    const items = [];
    (model.jumpers || []).filter((j) => j.kind === 'signal').forEach((j) => {
      const w = model.wires.find((x) => x.id === j.wire); const pad = model.pads.find((p) => p.gpio === j.from?.gpio);
      const a = this.padWorld(j.from?.gpio); const b = this.endWorld(j.to);
      if (!w || !pad || !a || !b) return;                                            // nothing to draw to: nothing is drawn rather than a guess
      items.push({ j, w, pad, a, b, off: !j.to.hole });
    });
    const byPad = new Map();
    items.forEach((it) => { if (!byPad.has(it.pad.gpio)) byPad.set(it.pad.gpio, { a: it.a, row: it.pad.row, items: [] }); byPad.get(it.pad.gpio).items.push(it); });
    const halfD = this.espSize.d / 2; const L = DUPONT.housing + DUPONT.gap;
    this.trackCount = { 0: 0, 1: 0 };
    [0, 1].forEach((row) => {
      const list = [...byPad.values()].filter((pg) => pg.row === row);
      const sgn = row === 0 ? -1 : 1;
      const mean = (pg) => pg.items.reduce((s, it) => s + it.b.x, 0) / pg.items.length;
      const right = list.filter((pg) => mean(pg) >= pg.a.x).sort((p, q) => q.a.x - p.a.x);
      const left = list.filter((pg) => mean(pg) < pg.a.x).sort((p, q) => p.a.x - q.a.x);
      const all = [...right, ...left];
      all.forEach((pg, k) => { pg.zc = sgn * (halfD + 6 + k * WORKSPACE.trackPitch); pg.h = pg.a.y + L + 4 + (all.length - 1 - k) * 0.9; });
      this.trackCount[row] = all.length;
    });
    this.padTop = Math.max(0, ...[...byPad.values()].map((pg) => pg.h || 0));
    items.forEach((it) => {
      const pg = byPad.get(it.pad.gpio); const { a, b } = it;
      const gapB = it.off ? 0.2 : DUPONT.gap;
      const h = it.off ? Math.max(pg.h, this.partTopNear(b) + 10) : pg.h;
      const via = [new Vector3(a.x, h, a.z), new Vector3(a.x, h, pg.zc), new Vector3(b.x, h, pg.zc), new Vector3(b.x, h, b.z)];
      const jw = buildJumper(this.wireKit, { a, b, via, hex: wireHex(it.w), style: it.w.verified ? 'verified' : 'unverified', gapA: 0.3, gapB, hitMat: this.hitMat });
      jw.group.userData = { wireGroup: it.w.id };
      [jw.tube, jw.housing, jw.hit].forEach((o) => { o.userData = { wire: it.w.id, jumper: it.j.id }; });
      jw.group.visible = false;
      this.root.add(jw.group);
      this.wires.set(it.w.id, { w: it.w, j: it.j, group: jw.group, mesh: jw.tube, hit: jw.hit, mat: jw.mat, capMat: jw.housingMat, housing: jw.housing, mid: jw.mid, a: jw.a, b: jw.b, end: jw.topB, hex: jw.hex });
    });
  }

  /** Height of the tallest part near a point (a jumper or cable to a part off the boards flies over it). */
  partTopNear(p, r = 60) {
    let top = 0;
    this.parts.forEach((q) => { const bb = new Box3().setFromObject(q.group); if (p.x > bb.min.x - r && p.x < bb.max.x + r && p.z > bb.min.z - r && p.z < bb.max.z + r) top = Math.max(top, bb.max.y); });
    return top;
  }

  // ---------------------------------------------------------------------------------------------------------------- documented power jumpers
  /** ESP32 3V3 / GND → rail, and rail → the VCC / GND strip of a module. Documented intent (docs), drawn with a tracer-striped sleeve; never a firmware connection. */
  buildPowerJumpers(model) {
    this.pjumpers = new Map();
    const halfD = this.espSize.d / 2;
    const L = DUPONT.housing + DUPONT.gap;
    let feed = 0; const perBoard = {};
    (model.jumpers || []).filter((j) => j.kind !== 'signal').forEach((j) => {
      const a = this.endWorld(j.from); const b = this.endWorld(j.to);
      if (!a || !b) return;
      const hex = j.kind === 'ground' ? SIGNAL_CATEGORY.ground.hex : SIGNAL_CATEGORY.power.hex;
      let via;
      if (j.from.component) {                                           // from the controller's supply pin: high over the pad tracks, out past them, down to the rail
        const side = (this.layout.boards[j.board]?.side || 'back') === 'back' ? -1 : 1;
        const zc = side * (halfD + 6 + (this.trackCount?.[side < 0 ? 0 : 1] || 0) * WORKSPACE.trackPitch + 3 + feed * 2.4);
        const h = Math.max(this.padTop || 0, a.y + L) + 5 + feed * 1.2; feed += 1;
        via = [new Vector3(a.x, h, a.z), new Vector3(a.x, h, zc), new Vector3(b.x, h, zc), new Vector3(b.x, h, b.z)];
      } else {                                                          // rail → strip on one board: a short arch
        const k = (perBoard[j.board] = (perBoard[j.board] || 0) + 1);
        const h = Math.max(a.y, b.y) + L + 3 + (k % 3) * 0.8;
        via = [new Vector3(a.x, h, a.z), new Vector3(b.x, h, b.z)];
      }
      const jw = buildJumper(this.wireKit, { a, b, via, hex, style: 'documented', gapA: j.from.component ? 0.3 : DUPONT.gap, hitMat: this.hitMat });
      [jw.tube, jw.housing, jw.hit].forEach((o) => { o.userData = { pjumper: j.id }; });
      jw.group.visible = false; this.root.add(jw.group);
      this.pjumpers.set(j.id, { j, group: jw.group, mesh: jw.tube, hit: jw.hit, mat: jw.mat, capMat: jw.housingMat, mid: jw.mid, a: jw.a, b: jw.b, end: jw.topB, hex: jw.hex });
    });
  }

  // ---------------------------------------------------------------------------------------------------------------- documented passives
  /**
   * Passives the docs name: seated across their two holes; a passive whose second end the docs do not give keeps one leg in its hole and the other leg open (lifted,
   * in no hole); one the model anchors by a part (the driver's pull-down, the bulk capacitor) stands beside it in the motor-power zone with its leads open: which
   * point it lands on is not written down, so no connection is drawn.
   */
  buildPassives(model, lay) {
    this.passives = new Map();
    const top = PLATE_TOP;
    (model.passives || []).forEach((p) => {
      const kinds = passiveParts(p); if (!kinds.length) return;
      const kit = this.wireKit; const group = new Group(); group.userData = { passive: p.id };
      const mats = [];
      const add = (res) => { group.add(res.group); res.group.traverse((o) => { if (o.material) mats.push(o.material); }); };
      const holes = (p.holes || []).map((h) => this.holeWorld(h)).filter(Boolean);
      if (holes.length === 2) {
        const [a, b] = holes;
        kinds.forEach((k, i) => { if (i > 0) return; add(k.type === 'resistor' ? buildResistor(kit, k.value, a, b) : k.type === 'ceramic' ? buildCeramic(kit, k.value, a, b) : buildResistor(kit, k.value, a, b)); });
      } else if (holes.length === 1) {
        // the open ends are lifted well clear of the board and off the hole grid (half a pitch), so nothing reads as seated in a hole the docs do not name
        const a = holes[0]; const lift = new Vector3(0, 6.5, 1.27);
        kinds.forEach((k, i) => {
          const o = a.clone().add(new Vector3(i * 2 * 2.54 + 2.54, 0, 0));
          if (k.type === 'resistor') add(buildResistor(kit, k.value, a, a.clone().add(new Vector3(3.5 * 2.54, 0, 0)).add(lift)));    // far leg open: no hole is documented for it
          else add(buildCeramic(kit, k.value, o.clone().add(new Vector3(2.54 * 2, 0, 1.8)).add(lift), o.clone().add(new Vector3(2.54 * 3, 0, 1.8)).add(lift)));   // both legs open
        });
      } else if (lay.anchors?.[p.id]) {
        const [x, z] = lay.anchors[p.id];
        kinds.forEach((k, i) => {
          const o = new Vector3(x, top, z + i * 8);
          if (k.type === 'electrolytic') { const e = buildElectrolytic(kit, k.value); e.group.position.copy(o); add(e); }
          else if (k.type === 'resistor') add(buildResistor(kit, k.value, o.clone().add(new Vector3(-5.5, 2.6, 0)), o.clone().add(new Vector3(5.5, 2.6, 0))));
          else add(buildCeramic(kit, k.value, o.clone().add(new Vector3(-1.27, 2.6, 0)), o.clone().add(new Vector3(1.27, 2.6, 0))));
        });
      } else return;                                                    // no hole and no anchor: nothing is drawn rather than a guess
      group.traverse((o) => { if (o.isMesh) o.userData = { ...o.userData, passive: p.id }; });
      group.visible = false; this.root.add(group);
      group.updateMatrixWorld(true);
      const bb = new Box3().setFromObject(group);
      this.passives.set(p.id, { p, group, mats: [...new Set(mats)], box: bb, mid: bb.getCenter(new Vector3()) });
    });
  }

  // ---------------------------------------------------------------------------------------------------------------- motor-power cables
  /** Heavy red / black cables between the PSU, INA219 screw terminal, driver, motor and the controller's ground: documented intent, never through a breadboard. */
  buildCables(model) {
    this.cables = new Map();
    (model.cables || []).forEach((c, i) => {
      let a = this.termWorld(c.from?.component, c.from?.terminal); let b = this.termWorld(c.to?.component, c.to?.terminal);
      if (!a || !b) return;
      const da = this.termDir(c.from.component, c.from.terminal); const db = this.termDir(c.to.component, c.to.terminal);
      // on the controller the cable lands on the GND pin below the Dupont housing, coming in from the side
      if (this.parts.get(c.from.component)?.isEsp) a = a.clone().add(new Vector3(0, -7, 0));
      if (this.parts.get(c.to.component)?.isEsp) b = b.clone().add(new Vector3(0, -7, 0));
      const neg = /-|−/.test(`${c.from.terminal}${c.to.terminal}`) || c.net === 'gnd';
      const hex = neg ? NET_HEX.motor_ground : NET_HEX.motor_power;
      const out = 14;
      const H = Math.max(a.y, b.y, this.partTopNear(a, 10), this.partTopNear(b, 10), PLATE_TOP + BREADBOARD.height + 30) + 10 + i * 3.2;
      const a1 = a.clone().addScaledVector(da, out); const b1 = b.clone().addScaledVector(db, out);
      const via = [a1, new Vector3(a1.x, H, a1.z), new Vector3(b1.x, H, b1.z), b1];
      const cb = buildCable(this.wireKit, { a, b, via, hex, hitMat: this.hitMat });
      [cb.tube, cb.ends, cb.hit].forEach((o) => { o.userData = { cable: c.id }; });
      cb.group.visible = false; this.root.add(cb.group);
      this.cables.set(c.id, { c, group: cb.group, mesh: cb.tube, hit: cb.hit, mat: cb.mat, capMat: cb.endMat, mid: cb.mid, a: cb.a, b: cb.b, hex: cb.hex });
    });
  }

  buildOutline() {
    const geo = new EdgesGeometry(new BoxGeometry(1, 1, 1));
    this.outline = new LineSegments(geo, new LineBasicMaterial({ color: THEME[this.theme].accent, depthTest: false, transparent: true }));
    this.outline.renderOrder = 10; this.outline.visible = false; this.root.add(this.outline);
  }

  clearContent() {
    this.labels.forEach((l) => l.el.remove()); this.labels.clear();
    // cached parts are taken out first (kept for the next build, freed by evictParts / dispose), everything else the build made is freed
    const keep = [...(this.partCache?.values() || [])];
    keep.forEach((e) => e.b.group.removeFromParent());
    this.keptKits = new Set(keep.map((e) => e.kit));
    this.disposeTree(this.root); this.root.clear();
    this.parts = new Map(); this.wires = new Map(); this.pjumpers = new Map(); this.passives = new Map(); this.cables = new Map(); this.boards = new Map();
    this.esp = null; this.outline = null; this.pickParts = []; this.pickBoards = []; this.proxies = []; this.seatedGroups = []; this.labelSpecs = [];
    this.plateMesh = null; this.matMesh = null; this.plateRects = [];
  }

  /** Free cached parts whose key is not in `used` (all of them when `used` is null): their geometry, materials and non-shared textures. */
  evictParts(used = null) {
    this.partCache?.forEach((e, key) => {
      if (used?.has(key)) return;
      e.b.group.removeFromParent();
      e.b.group.traverse((o) => { o.geometry?.dispose?.(); if (o.isInstancedMesh) o.dispose(); });
      e.kit.mats.forEach((m) => { ['map', 'roughnessMap', 'normalMap', 'emissiveMap', 'aoMap', 'alphaMap'].forEach((k) => { const t = m[k]; if (t && !t.userData?.shared) t.dispose(); }); m.dispose?.(); });
      this.partCache.delete(key);
    });
  }

  disposeTree(obj) {
    const mats = new Set();
    obj.traverse((o) => {
      o.geometry?.dispose?.();
      (Array.isArray(o.material) ? o.material : o.material ? [o.material] : []).forEach((m) => mats.add(m));
      if (o.isInstancedMesh) o.dispose();
    });
    this.parts?.forEach((p) => { if (!this.keptKits?.has(p.kit)) p.kit?.mats?.forEach((m) => mats.add(m)); });
    this.boards?.forEach((b) => b.kit?.mats?.forEach((m) => mats.add(m)));
    this.wireKit?.mats?.forEach((m) => mats.add(m)); this.wireKit = null;
    mats.delete(this.hitMat);
    mats.forEach((m) => { ['map', 'roughnessMap', 'normalMap', 'emissiveMap', 'aoMap', 'alphaMap'].forEach((k) => { const t = m[k]; if (t && !t.userData?.shared) t.dispose(); }); m.dispose?.(); });
  }

  // ---------------------------------------------------------------------------------------------------------------- state from the page
  setSelection(sel, filter = this.filter) { this.sel = sel; this.filter = filter; this.applyState(); this.invalidate(); }
  /**
   * The studio's viewing mode (scene.js MODES). Beginner is a top-down orthographic plan with large labels; leaving it restores the perspective camera (unless the person
   * chose the projection) and the isometric view. Realistic shows only the labels of what is hovered or selected, so the assembly reads like a photograph.
   */
  setMode(mode) {
    if (mode === this.mode) return;
    const was = this.mode; this.mode = mode;
    this.layer?.setAttribute('data-mode', mode);
    if (mode === 'beginner') { this.setProjection('orthographic', true); if (this.model) this.fit(false, 'top'); }
    else if (was === 'beginner') { if (this.projAuto) { this.setProjection('perspective', true); this.projAuto = false; } if (this.model) this.fit(false, 'iso'); }
    this.applyState(); this.invalidate();
  }
  setShowAll(v) { this.showAll = !!v; this.refreshLabelSet(); this.invalidate(); }
  /**
   * The parts of the stage the page covers with floating controls (top), the details panel (right), the explorer (left) and, on narrow screens or in the Engineering
   * table, a bottom sheet (bottom). The scene is framed in the rest.
   */
  setInsets(top, right, bottom = 0, left = 0) {
    const n = (v) => Math.max(0, Math.round(v || 0));
    const next = { top: n(top), right: n(right), bottom: n(bottom), left: n(left) };
    if (['top', 'right', 'bottom', 'left'].every((k) => next[k] === (this.insets[k] || 0))) return;
    const panelChanged = next.right !== this.insets.right || next.bottom !== this.insets.bottom || next.left !== (this.insets.left || 0);
    this.insets = next;
    if (this.model && panelChanged && !this.userMoved) this.fit(false, this.preset);      // the camera has not been touched: keep the whole bench in the free part of the stage
    this.invalidate();
  }
  /** Tone per component id and the firmware's LED mirror, from the inventory. A component that stops responding stays in the scene with its state shown. */
  setStates(tones, ledStates = {}) {
    this.tones = tones || {}; this.ledStates = ledStates || {};
    this.parts?.forEach((p, id) => {
      if (p.frame) p.frame.material.color.set(TONE_HEX[this.tones[id]] || TONE_HEX.off);
      if (p.ledMats) p.ledMats.forEach((m, i) => { m.emissiveIntensity = this.ledStates[i] === 1 ? 2.2 : 0; });
    });
    this.labelsDirty = true;
    this.invalidate();
  }
  /**
   * Live chips: { [componentId]: { text, tone: 'ok'|'warn'|'crit'|'off'|'info', stale, title } } or null. One small chip per component above its name, in the label layer
   * (class "pin3d-live", "is-stale", "is-<tone>"); text is set with textContent. Changing chips never rebuilds the scene: it only asks for one frame (labels are placed then).
   */
  setLiveChips(chips) {
    this.chips = chips && typeof chips === 'object' ? chips : null;
    const want = new Set(this.chips ? Object.keys(this.chips) : []);
    this.chipEls.forEach((c, id) => { if (!want.has(id)) { c.el.remove(); this.chipEls.delete(id); } });
    want.forEach((id) => {
      const d = this.chips[id] || {};
      let c = this.chipEls.get(id);
      if (!c) { const el = document.createElement('div'); el.dataset.id = id; el.style.display = 'none'; this.layer?.appendChild(el); c = { el, text: null, cls: null, title: null }; this.chipEls.set(id, c); }
      const text = String(d.text ?? ''); const tone = ['ok', 'warn', 'crit', 'off', 'info'].includes(d.tone) ? d.tone : 'off';
      const cls = `pin3d-live is-${tone}${d.stale ? ' is-stale' : ''}`;
      if (c.text !== text) { c.el.textContent = text; c.text = text; }
      if (c.cls !== cls) { c.el.className = cls; c.cls = cls; c.el.dataset.tone = tone; c.el.dataset.stale = d.stale ? 'true' : 'false'; }
      const title = d.title ? String(d.title) : '';
      if (c.title !== title) { if (title) c.el.title = title; else c.el.removeAttribute('title'); c.title = title; }
    });
    this.labelsDirty = true;
    this.invalidate();
  }

  applyState() {
    if (!this.model || !this.esp) return;
    const m = this.model;
    const r = this.resolved = resolveSelection(m, this.sel);
    const active = r.any;                                                // a selection lights its path and fades the rest, in every mode
    // parts: the ones a selection involves stay full, the others are dimmed a little (the controller is related to everything wired to it, so it is never dimmed)
    this.parts.forEach((p, id) => {
      const related = !active || r.components.has(id) || isController(m, id);
      const op = related ? 1 : DIM;
      p.kit.mats.forEach((mat) => { const t = op < 1; if (mat.transparent !== t) { mat.transparent = t; mat.needsUpdate = true; } mat.opacity = op; mat.depthWrite = !t; });
      if (p.frame) p.frame.material.opacity = related ? 0.85 : 0.3;
    });
    // wires, jumpers, passives and cables: the mode and filter decide what is drawn (scene.js); of those, what the selection touches is lit, the rest is faint
    const accent = new Color(THEME[this.theme].accent);
    const style = (wr, on, fade, inspectThrough) => {
      wr.mat.opacity = fade ? 0.16 : 1; if (wr.capMat) wr.capMat.opacity = fade ? 0.2 : 1;
      const dark = (wr.hex ?? 0xffffff) < 0x303030;
      // a black (ground) insulation would vanish on the dark bench: in the dark theme it keeps a faint grey sheen so it stays readable; lit wires glow in their colour
      wr.mat.emissive.copy(dark ? (on ? accent : this._c.set('#9aa3ad')) : new Color(wr.hex));
      wr.mat.emissiveIntensity = on ? (dark ? 0.55 : 0.85) : (dark && this.theme === 'dark' && !fade ? 0.22 : 0);
      if (wr.mesh) wr.mesh.renderOrder = on ? 5 : 0;
      if (wr.mat.depthTest === inspectThrough) { wr.mat.depthTest = !inspectThrough; wr.mat.needsUpdate = true; if (wr.capMat) { wr.capMat.depthTest = !inspectThrough; wr.capMat.needsUpdate = true; } }
    };
    this.wires.forEach((wr, id) => {
      wr.group.visible = itemShown(m, wr.j, this.mode, this.filter, this.sel);
      const on = active && (r.wires.has(id) || r.jumpers.has(wr.j.id)); const fade = active && !on;
      style(wr, on, fade, on && this.mode === 'inspect');                // Inspect: the chosen wires are drawn over whatever stands in front of them
    });
    this.pjumpers.forEach((wr, id) => {
      wr.group.visible = itemShown(m, wr.j, this.mode, this.filter, this.sel);
      const on = active && r.jumpers.has(id); style(wr, on, active && !on, on && this.mode === 'inspect');
    });
    this.cables.forEach((cb, id) => {
      cb.group.visible = itemShown(m, cb.c, this.mode, this.filter, this.sel);
      const on = active && r.cables.has(id); style(cb, on, active && !on, false);
    });
    this.passives.forEach((ps, id) => {
      ps.group.visible = itemShown(m, ps.p, this.mode, this.filter, this.sel);
      const on = active && r.passives.has(id); const op = active && !on ? 0.3 : 1;
      ps.mats.forEach((mat) => { const t = op < 1; if (mat.transparent !== t) { mat.transparent = t; mat.needsUpdate = true; } mat.opacity = op; if (mat.emissive) { mat.emissive.copy(accent); mat.emissiveIntensity = on ? 0.35 : 0; } });
    });
    // pads: the cap colour is the signal class (quiet in Overview); with a selection the unrelated ones grey out and the related ones lift
    const cap = this.esp.board.capMesh;
    const grey = new Color('#69707a'); const c = new Color();
    const mt = new Matrix4Lite(); const board = this.esp.board;
    m.pads.forEach((p, i) => {
      const base = p.state === 'assigned' && p.users[0] ? signalCategory(p.users[0]).hex : p.state === 'reserved' ? '#7b4a4a' : '#9aa1ab';
      c.set(base);
      const related = r.pads.has(p.gpio);
      if (active && !related) c.lerp(grey, 0.72); else if (!active) c.lerp(grey, 0.3);
      cap.setColorAt(i, c);
      const k = active && related ? 1.7 : 1;
      cap.setMatrixAt(i, mt.compose(board.anchors[i], -0.6, k));
    });
    cap.instanceColor.needsUpdate = true; cap.instanceMatrix.needsUpdate = true;
    this.paintHoles();
    // an outline round the selected part (or the wire's part)
    const target = active ? (r.kind === 'component' ? this.sel.component : (r.kind === 'wire' ? [...r.components][0] : null)) : null;
    const part = target ? this.parts.get(target) : null;
    if (part && this.outline) {
      const box = new Box3().setFromObject(part.group); const s = box.getSize(new Vector3()); const ctr = box.getCenter(new Vector3());
      this.outline.scale.set(s.x + 3, s.y + 3, s.z + 3); this.outline.position.copy(ctr); this.outline.visible = true;
    } else if (this.outline) this.outline.visible = false;
    this.refreshLabelSet();
  }

  /** Hole colours: dark sockets; the holes of the selection's path tinted in the colour of their net (outside Overview); the hovered hole in the accent colour. */
  paintHoles() {
    if (!this.boards?.size || !this.model) return;
    const r = this.resolved || resolveSelection(this.model, this.sel);
    const active = r.any;
    const accent = this._c.set(THEME[this.theme].accent).clone();
    const tint = new Color();
    const hoverHole = this.hover?.kind === 'hole' ? this.hover.id : null;
    this.boards.forEach((bs) => {
      const mesh = bs.built.holeMesh; const L = bs.built.layout; const base = bs.built.socketColor;
      let changed = false;
      const want = (bs.lit ||= new Set()); const next = new Set();
      if (active) r.holes.forEach((h) => { if (L.index.has(h)) next.add(h); });
      if (hoverHole && L.index.has(hoverHole)) next.add(hoverHole);
      const all = new Set([...want, ...next]);
      if (bs.theme !== this.theme) { bs.theme = this.theme; L.holes.forEach((_, i) => mesh.setColorAt(i, base)); changed = true; }
      all.forEach((h) => {
        const i = L.index.get(h);
        if (!next.has(h)) { mesh.setColorAt(i, base); changed = true; return; }
        if (h === hoverHole) tint.copy(accent);
        else {
          const n = netOfHole(this.model, h); const net = n && this.model.nets?.[n];
          const sw = net?.kind === 'signal' ? this.model.wires.find((x) => x.id === net.wire) : null;
          tint.set(net ? (net.kind === 'signal' ? signalCategory(sw || net).hex : (NET_TINT[net.kind] || THEME[this.theme].accent)) : THEME[this.theme].accent);
        }
        mesh.setColorAt(i, tint); changed = true;
      });
      bs.lit = next;
      if (changed) mesh.instanceColor.needsUpdate = true;
    });
  }

  // ---------------------------------------------------------------------------------------------------------------- camera
  /** Camera position for a view of a target at a distance. az: degrees from +z towards +x. polar: degrees from +y. */
  pose(target, dist, az, polar) {
    const a = az * D2R; const p = polar * D2R;
    return { pos: new Vector3(target.x + dist * Math.sin(p) * Math.sin(a), target.y + dist * Math.cos(p), target.z + dist * Math.sin(p) * Math.cos(a)), target: target.clone() };
  }

  /** Half-extents of what the camera sees at distance 1, in the free part of the stage (the part the toolbar and the panel do not cover). */
  freeView() {
    const vf = this.persp.fov * D2R; const tv = Math.tan(vf / 2); const th = tv * (this.vw / this.vh || 1);
    const fx = Math.max(0.35, 1 - (this.insets.right + (this.insets.left || 0)) / (this.vw || 1)); const fy = Math.max(0.35, 1 - (this.insets.top + this.insets.bottom) / (this.vh || 1));
    return { tx: th * fx, ty: tv * fy };
  }

  /** The distance at which every corner of `box` is inside the free part of the view, looking at its centre from the given direction. */
  fitDistance(box, az, polar, margin = 0.93) {
    const a = az * D2R; const p = polar * D2R;
    const f = new Vector3(-Math.sin(p) * Math.sin(a), -Math.cos(p), -Math.sin(p) * Math.cos(a));       // forward: from the camera towards the target
    const right = new Vector3().crossVectors(f, new Vector3(0, 1, 0)); if (right.lengthSq() < 1e-8) right.set(1, 0, 0); right.normalize();
    const up = new Vector3().crossVectors(right, f).normalize();
    const { tx, ty } = this.freeView();
    let uMin = Infinity, uMax = -Infinity, vMin = Infinity, vMax = -Infinity;
    const pts = this.fitPoints?.length ? this.fitPoints : [box.min, box.max];
    pts.forEach((q) => { const u = q.dot(right), v = q.dot(up); uMin = Math.min(uMin, u); uMax = Math.max(uMax, u); vMin = Math.min(vMin, v); vMax = Math.max(vMax, v); });
    const ctr = right.clone().multiplyScalar((uMin + uMax) / 2).addScaledVector(up, (vMin + vMax) / 2).addScaledVector(f, box.getCenter(new Vector3()).dot(f));
    let D = 0;
    for (const q of pts) {
      const v = q.clone().sub(ctr);
      const along = v.dot(f);
      D = Math.max(D, Math.abs(v.dot(right)) / (tx * margin) - along, Math.abs(v.dot(up)) / (ty * margin) - along);
    }
    this.fitCentre = ctr;
    return Math.min(this.controls.maxDistance, Math.max(this.controls.minDistance * 1.2, D));
  }

  fit(instant = false, preset = 'iso') {
    if (!this.sceneBox || this.sceneBox.isEmpty()) return;
    const pr = PRESETS[preset] || PRESETS.iso; this.preset = PRESETS[preset] ? preset : 'iso'; this.userMoved = false;
    const dist = this.fitDistance(this.sceneBox, pr.az, pr.polar);
    this.goTo(this.pose(this.fitCentre.clone(), dist, pr.az, pr.polar), instant);
  }

  view(name) { this.fit(false, name); }
  reset() { this.fit(false, 'iso'); }

  /** Frame what the selection refers to: a part, a wire's two ends, a pin, a hole's strip and net, a passive, a cable. */
  /** `auto` marks a move the workspace made on its own (a selection was made): releasing the selection undoes it, a move the person made is left alone. */
  focus(sel, auto = false) {
    const r = resolveSelection(this.model, sel);
    if (!r.any) { this.fit(false, this.preset); return; }
    const box = new Box3();
    // Selecting the controller frames the board itself (every wire is related to it, so framing them all would frame the whole bench).
    const ctl = r.kind === 'component' && isController(this.model, sel.component);
    const ids = ctl ? [sel.component] : [...r.components];
    ids.forEach((id) => { const p = this.parts.get(id); if (p) box.expandByObject(p.group); });
    if (!ctl) {
      r.wires.forEach((id) => { const w = this.wires.get(id); if (w) { box.expandByPoint(w.a); box.expandByPoint(w.b); box.expandByPoint(w.mid); } });
      r.jumpers.forEach((id) => { const w = this.pjumpers.get(id); if (w) { box.expandByPoint(w.a); box.expandByPoint(w.b); } });
      r.cables.forEach((id) => { const c = this.cables.get(id); if (c) { box.expandByPoint(c.a); box.expandByPoint(c.b); } });
      r.passives.forEach((id) => { const p = this.passives.get(id); if (p) box.union(p.box); });
      if (r.kind === 'hole' || r.kind === 'net' || r.kind === 'passive') r.holes.forEach((h) => { const q = this.holeWorld(h); if (q) box.expandByPoint(q); });
    }
    if (r.kind === 'pin') r.pads.forEach((g) => { const q = this.padWorld(g); if (q) box.expandByPoint(q); });
    if (r.kind === 'hole' && sel.hole) { const q = this.holeWorld(sel.hole); if (q) box.expandByPoint(q); }
    if (box.isEmpty()) { this.fit(false, this.preset); return; }
    const sph = box.getBoundingSphere(new Sphere());
    const cur = this.camera.position.clone().sub(this.controls.target);
    const az = Math.atan2(cur.x, cur.z) / D2R; const polar = Math.max(48, Math.min(66, Math.acos(cur.y / (cur.length() || 1)) / D2R));
    const { tx, ty } = this.freeView();
    const min = r.kind === 'pin' || r.kind === 'hole' ? 40 : 52;
    const dist = Math.max(this.controls.minDistance * 1.2, (Math.max(sph.radius, min) * 1.15) / Math.min(tx, ty));
    this.userMoved = true; this.autoFramed = auto;
    this.goTo(this.pose(sph.center, Math.min(dist, this.controls.maxDistance), az, polar), false);
  }

  /** The selection was cleared: if the only camera move since the last fit was the automatic framing of it, return to the bench view. */
  releaseFraming() { if (this.autoFramed) { this.autoFramed = false; this.fit(false, this.preset); } }

  goTo(p, instant) {
    // a fit or focus is a distance: in the orthographic view the zoom returns to 1 with it (animated with the move)
    if (instant || reduced() || !this.renderer) { this.camera.position.copy(p.pos); this.controls.target.copy(p.target); if (this.ortho.zoom !== 1) { this.ortho.zoom = 1; this.ortho.updateProjectionMatrix(); } this.controls.update(); this.invalidate(); return; }
    this.tween = { t0: performance.now(), dur: 460, p0: this.camera.position.clone(), q0: this.controls.target.clone(), p1: p.pos, q1: p.target, z0: this.ortho.zoom };
    this.invalidate();
  }

  clampTarget() {
    const t = this.controls.target; const b = this.layout?.bounds;
    const x0 = b ? b.minX - 60 : -340, x1 = b ? b.maxX + 60 : 340, z0 = b ? b.minZ - 60 : -280, z1 = b ? b.maxZ + 60 : 280;
    t.x = Math.max(x0, Math.min(x1, t.x)); t.z = Math.max(z0, Math.min(z1, t.z)); t.y = Math.max(0, Math.min(70, t.y));
  }

  /** Move the projection's centre to the middle of the free part of the stage (animated, so the scene slides when the panel opens). */
  applyInset() {
    if (!this.vw) return false;
    const c = this.insetCur; const t = this.insets;
    let moving = false;
    ['top', 'right', 'bottom', 'left'].forEach((k) => { const d = (t[k] || 0) - (c[k] || 0); if (Math.abs(d) < 0.6) c[k] = t[k] || 0; else { c[k] = (c[k] || 0) + d * 0.3; moving = true; } });
    this.camera.setViewOffset(this.vw, this.vh, (c.right - c.left) / 2, (c.bottom - c.top) / 2, this.vw, this.vh);
    return moving;
  }

  // ---------------------------------------------------------------------------------------------------------------- picking
  pickTargets() {
    const vis = (map) => [...map.values()].filter((x) => x.group.visible).map((x) => x.group);
    return [...this.pickParts, ...this.seatedGroups, ...this.pickBoards, ...vis(this.wires), ...vis(this.pjumpers), ...vis(this.cables), ...vis(this.passives)];
  }

  pointer(e, click) {
    if (!this.model || this.lost || !this.esp) return;
    const rect = this.canvas.getBoundingClientRect();
    this.ndc.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    this.ray.setFromCamera(this.ndc, this.camera);
    const hits = this.ray.intersectObjects(this.pickTargets(), true);
    let found = null, pin = null, fat = null; const wireHits = [];
    const classify = (hit) => {
      const o = hit.object; const u = o.userData || {};
      if (u.wire) return { kind: 'wire', id: u.wire, point: hit.point, d: hit.distance };
      if (u.pjumper) return { kind: 'jumper', id: u.pjumper, d: hit.distance };
      if (u.cable) return { kind: 'cable', id: u.cable, d: hit.distance };
      if (u.passive) return { kind: 'passive', id: u.passive, d: hit.distance };
      if (o.isInstancedMesh && u.holes && hit.instanceId != null) { const id = this.boards.get(u.board)?.built.holeIdAt(hit.instanceId); if (id) return { kind: 'hole', id, d: hit.distance }; }
      if (u.body && u.board) {                                       // the board surface next to a hole means that hole; elsewhere the board is not a selection of its own
        const bs = this.boards.get(u.board); const l = bs.group.worldToLocal(hit.point.clone()); const id = bs.built.holeNear(l.x, l.z);
        return id ? { kind: 'hole', id, d: hit.distance } : { kind: 'board', id: u.board, d: hit.distance };
      }
      const comp = u.compId || this.compOf(o);
      return comp ? { kind: 'component', id: comp, point: hit.point, d: hit.distance } : null;
    };
    for (const hit of hits) {
      const o = hit.object; const u = o.userData || {};
      if (o.isInstancedMesh && (o === this.esp.board.capMesh || o === this.esp.board.pinMesh) && hit.instanceId != null) { pin = pin || { kind: 'pin', gpio: this.model.pads[hit.instanceId].gpio, point: hit.point, d: hit.distance }; continue; }
      if (u.wire) wireHits.push({ id: u.wire, d: hit.distance });
      if (found) continue;
      const cand = classify(hit); if (!cand) continue;
      // A wire's pick tube is fat (easy to hit) and invisible: something small and visible just behind it (a capacitor beside a jumper's leg, a hole) wins over it.
      const isFat = o.material === this.hitMat && !u.proxy;
      if (isFat) { if (!fat) fat = cand; continue; }
      found = fat && (hit.distance - fat.d > 8 || cand.kind === 'component' || cand.kind === 'board') ? fat : cand;
    }
    if (!found && fat) found = fat;
    // Wires that share a pad lie on top of each other along their first leg: a click there means the shared pin (the bus), not whichever wire happened to be tested first.
    if (found?.kind === 'wire' && wireHits.length > 1) {
      const near = wireHits.filter((h) => Math.abs(h.d - found.d) < 0.9);
      const gpios = new Set(near.map((h) => this.model.wires.find((x) => x.id === h.id)?.gpio));
      if (near.length > 1 && gpios.size === 1) found = { kind: 'pin', gpio: [...gpios][0], point: found.point, d: found.d };
    }
    // A pad is a small target and wires of other pads cross in front of it: a pad under the pointer wins over any wire. A pad hidden well behind a PART stays hidden.
    if (pin && (!found || found.kind === 'wire' || found.kind === 'jumper' || pin.d - found.d < 14)) found = pin;
    if (found?.kind === 'board') found = null;
    if (click) { this.h.onSelect?.(this.selFromHit(found)); return; }
    const key = found ? `${found.kind}:${found.gpio ?? found.id}` : '';
    const x = Math.round(e.clientX - rect.left), y = Math.round(e.clientY - rect.top);
    if (key !== (this.hover?.key || '')) {
      this.hover = found ? { ...found, key } : null; this.canvas.style.cursor = found ? 'pointer' : 'grab';
      this.h.onHover?.(found ? { kind: found.kind, sel: this.selFromHit(found), label: this.hoverLabel(found), x, y } : null);
      this.hoverXY = { x, y };
      this.refreshLabelSet(); this.paintHoles(); this.invalidate();
    } else if (found && this.hoverXY && Math.hypot(x - this.hoverXY.x, y - this.hoverXY.y) > 8) {
      this.hoverXY = { x, y };
      this.h.onHover?.({ kind: found.kind, sel: this.selFromHit(found), label: this.hoverLabel(found), x, y });
    }
  }

  compOf(o) { let q = o; while (q && q !== this.root) { if (q.userData?.compId) return q.userData.compId; q = q.parent; } return null; }

  selFromHit(f) {
    if (!f) return null;
    const m = this.model;
    if (f.kind === 'pin') { const users = m.pads.find((p) => p.gpio === f.gpio)?.users || []; return { gpio: f.gpio, component: users[0]?.component }; }
    if (f.kind === 'wire') { const w = m.wires.find((x) => x.id === f.id); return { gpio: w.gpio, component: w.component, signal: w.pinName }; }
    if (f.kind === 'hole') return { hole: f.id };
    if (f.kind === 'jumper') { const j = this.pjumpers.get(f.id)?.j; return j?.net ? { net: j.net } : null; }
    if (f.kind === 'passive') return { passive: f.id };
    if (f.kind === 'cable') return { cable: f.id };
    return { component: f.id };
  }

  hoverLabel(f) {
    const m = this.model; const short = (id) => partById(m, id)?.short || id;
    switch (f.kind) {
      case 'pin': { const p = m.pads.find((x) => x.gpio === f.gpio); return `GPIO ${f.gpio}${p?.users.length ? ` · ${p.users.map((u) => u.signal).join(' / ')}` : ''}`; }
      case 'wire': { const w = m.wires.find((x) => x.id === f.id); return w ? `${w.signal} → GPIO ${w.gpio}${w.verified ? '' : ' (not physically verified)'}` : f.id; }
      case 'hole': { const n = netOfHole(m, f.id); const net = n && m.nets?.[n]; const p = parseHole(f.id); return `Hole ${p ? (p.type === 'main' ? `${p.col}${p.row}` : `${p.rail} rail ${p.k + 1}`) : f.id} · ${net ? net.label : 'no connection'} (illustrative)`; }
      case 'jumper': { const j = this.pjumpers.get(f.id)?.j; const net = j && m.nets?.[j.net]; return `${net?.label || j?.net || 'Power'} jumper · documented intent, not verified`; }
      case 'passive': { const p = this.passives.get(f.id)?.p; return `${p?.label || f.id} · documented intent, not verified`; }
      case 'cable': { const c = this.cables.get(f.id)?.c; return c ? `${short(c.from.component)} ${c.from.terminal} → ${short(c.to.component)} ${c.to.terminal} · documented, not verified` : f.id; }
      default: return short(f.id);
    }
  }

  // ---------------------------------------------------------------------------------------------------------------- labels
  buildLabelSpecs() {
    const m = this.model; const specs = [];
    this.parts.forEach((p, id) => {
      const box = new Box3().setFromObject(p.group);
      specs.push({ id: `c:${id}`, kind: 'component', ref: id, pos: new Vector3((box.min.x + box.max.x) / 2, box.max.y + 3, (box.min.z + box.max.z) / 2), text: p.comp?.short || 'ESP32-S3', prio: 1 });
    });
    this.layout.zones.forEach((z) => { if (z.key !== 'controller') specs.push({ id: `g:${z.key}`, kind: 'group', ref: z.key, pos: new Vector3(z.cx, PLATE_TOP, z.cz + z.d / 2 + 5), text: z.label, prio: 3 }); });
    (m.boards || []).forEach((b) => { const l = this.layout.boards[b.id]; if (l) specs.push({ id: `g:${b.id}`, kind: 'group', ref: b.id, pos: new Vector3(l.cx, PLATE_TOP, l.cz + (l.side === 'front' ? 1 : -1) * (l.d / 2 + 9)), text: `${b.label} · illustrative`, prio: 3 }); });
    m.pads.forEach((pad, i) => {
      const w = this.esp.group.localToWorld(this.esp.board.anchors[i].clone()).add(new Vector3(0, 3, 0));
      const sig = pad.users.map((u) => u.signal).join(' / ');
      specs.push({ id: `p:${pad.gpio}`, kind: 'pad', ref: pad.gpio, pos: w, text: `GPIO ${pad.gpio}${sig ? ` · ${sig}` : pad.state === 'reserved' ? ' · reserved' : ' · free'}`, short: `GPIO ${pad.gpio}`, prio: 3 });
    });
    this.wires.forEach((wr, id) => {
      specs.push({ id: `w:${id}`, kind: 'wire', ref: id, pos: wr.mid.clone().add(new Vector3(0, 2, 0)), text: `${wr.w.signal} → GPIO ${wr.w.gpio}`, prio: 0 });
      specs.push({ id: `e:${id}`, kind: 'end', ref: id, pos: wr.end.clone().add(new Vector3(0, 3, 0)), text: wr.w.signal, prio: 1 });
    });
    this.pjumpers.forEach((wr, id) => { const net = m.nets?.[wr.j.net]; specs.push({ id: `j:${id}`, kind: 'wire', ref: id, pos: wr.mid.clone().add(new Vector3(0, 2, 0)), text: `${net?.label || wr.j.net} · documented`, prio: 0 }); });
    this.passives.forEach((ps, id) => specs.push({ id: `x:${id}`, kind: 'end', ref: id, pos: new Vector3(ps.mid.x, ps.box.max.y + 3, ps.mid.z), text: `${ps.p.value} · documented`, prio: 1 }));
    this.cables.forEach((cb, id) => specs.push({ id: `k:${id}`, kind: 'wire', ref: id, pos: cb.mid.clone().add(new Vector3(0, 4, 0)), text: `${cb.c.net === 'v24' ? '24 V' : cb.c.net === 'gnd' ? 'GND' : 'motor'} · documented`, prio: 0 }));
    this.labelSpecs = specs;
    this.refreshLabelSet();
  }

  refreshLabelSet() {
    if (!this.labelSpecs || !this.model) return;
    const r = this.resolved || resolveSelection(this.model, this.sel);
    const active = r.any;
    const want = new Map();
    const add = (id, prio, full = true) => want.set(id, { prio, full });
    const realistic = this.mode === 'realistic'; const beginner = this.mode === 'beginner';
    // Part names are on (so every part can be read), the selected ones first; zone and board captions fill the free space. Realistic keeps the assembly clean: only what
    // is hovered or selected is named there.
    if (!realistic) this.labelSpecs.forEach((s) => { if (s.kind === 'component') add(s.id, 1); else if (s.kind === 'group' && !active) add(s.id, 3); });
    // Pin labels: on request, and always in Beginner (the GPIO number at each used pad and the signal name at the module end of every drawn wire).
    if (this.showAll || beginner) this.labelSpecs.forEach((s) => { if (s.kind === 'pad' && this.model.pads.find((p) => p.gpio === s.ref)?.users.length) add(s.id, 2, !beginner); });
    if (beginner && !active) this.wires.forEach((wr, id) => { if (wr.group.visible) add(`e:${id}`, 2); });
    if (active) {
      // The controller is related to every wire, so its pads and partner parts are labelled only where they do not collide (priority 1); everything else is always shown.
      const wide = r.kind === 'component' && isController(this.model, this.sel.component);
      r.components.forEach((id) => add(`c:${id}`, wide && id !== this.sel.component ? 1 : 0));
      r.pads.forEach((g) => add(`p:${g}`, wide ? 1 : 0, !wide));
      if (!wide && r.wires.size <= 8) r.wires.forEach((id) => { if (this.wires.get(id)?.group.visible) add(`e:${id}`, 0); });
      if (r.kind === 'wire') r.wires.forEach((id) => add(`w:${id}`, 0));
      if (r.jumpers.size <= 6) r.jumpers.forEach((id) => { if (this.pjumpers.get(id)?.group.visible) add(`j:${id}`, 1); });
      r.passives.forEach((id) => { if (this.passives.get(id)?.group.visible) add(`x:${id}`, 1); });
      if (r.cables.size <= 6) r.cables.forEach((id) => { if (this.cables.get(id)?.group.visible) add(`k:${id}`, 1); });
    }
    if (this.hover) {
      const h = this.hover;
      if (h.kind === 'pin') add(`p:${h.gpio}`, 0); else if (h.kind === 'wire') add(`w:${h.id}`, 0); else if (h.kind === 'component') add(`c:${h.id}`, 0);
    }
    this.wanted = want;
    this.labelsDirty = true;
  }

  refreshLabelTheme() { this.layer?.setAttribute('data-theme3d', this.theme); }

  drawLabels() {
    if (!this.layer || !this.wanted) return;
    const w = this.canvas.clientWidth, h = this.canvas.clientHeight;
    const placed = [];
    const used = new Set();
    const list = this.labelSpecs.filter((s) => this.wanted.has(s.id)).sort((a, b) => this.wanted.get(a.id).prio - this.wanted.get(b.id).prio);
    const idle = !this.moving && !this.tween;
    const v = this._v, v2 = this._v2;
    this.compScreen.clear();
    for (const s of list) {
      v.copy(s.pos).project(this.camera);
      let ok = v.z > -1 && v.z < 1 && Math.abs(v.x) < 1.02 && Math.abs(v.y) < 1.02;
      if (ok && s.kind === 'end' && this.wires.has(s.ref)) {           // the signal name at the hole: skipped when both ends are so close on screen that the GPIO label at the pad already says it
        const wr = this.wires.get(s.ref); v2.copy(wr.a).project(this.camera); const ax = v2.x, ay = v2.y; v2.copy(wr.b).project(this.camera);
        if (Math.hypot((ax - v2.x) * w / 2, (ay - v2.y) * h / 2) < 110) ok = false;
      }
      const x = (v.x * 0.5 + 0.5) * w, y = (-v.y * 0.5 + 0.5) * h;
      const text = this.wanted.get(s.id).full === false && s.short ? s.short : s.text;
      const big = (s.kind === 'component' ? 1.12 : 1) * (this.mode === 'beginner' ? 1.25 : 1);       // Beginner draws larger labels (CSS); the collision box follows
      const lh = this.mode === 'beginner' ? 27 : 22;
      const dot = s.kind === 'component' ? 14 : 0;                                                  // a part name carries a status dot before the text
      const rect = { x: x - (text.length * 3.5 * big + 8 + dot / 2), y: y - lh - 2, w: text.length * 7 * big + 16 + dot, h: lh };
      const prio = this.wanted.get(s.id).prio;
      if (ok && idle && prio > 0 && s.kind !== 'component') ok = !this.occluded(s.pos);
      // overlap management: selected labels always win. A part's name is never dropped for a neighbour's: it steps up a tier and keeps a thin leader line to its part.
      const hit = (r) => placed.some((q) => r.x < q.x + q.w && r.x + r.w > q.x && r.y < q.y + q.h && r.y + r.h > q.y);
      let lift = 0;
      if (ok && hit(rect)) {
        if (s.kind === 'component' || prio === 0) {
          let free = false;
          for (let k = 1; k <= 4 && !free; k += 1) { const r = { ...rect, y: rect.y - k * 24 }; if (r.y >= (this.insetCur?.top || 0) && !hit(r)) { free = true; lift = k * 24; rect.y = r.y; } }
          if (!free) ok = prio === 0;
        } else if (prio > 0) ok = false;
      }
      let l = this.labels.get(s.id);
      if (!ok) { if (l) l.el.style.display = 'none'; continue; }
      if (!l) { const el = document.createElement('div'); el.className = `pin3d-label is-${s.kind}`; el.dataset.id = s.id; this.layer.appendChild(el); l = { el, text: '' }; this.labels.set(s.id, l); }
      if (l.text !== text) { l.el.textContent = text; l.text = text; }
      l.el.classList.toggle('is-sel', prio === 0);
      if (s.kind === 'component') { l.el.dataset.tone = this.tones?.[s.ref] || s.tone || 'off'; this.compScreen.set(s.ref, { x, y: y - lift - 24 }); }
      l.el.style.display = ''; l.el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y - lift)}px) translate(-50%, -100%)`;
      l.el.style.setProperty('--lead', `${lift}px`); l.at = { x, y: y - lift };
      placed.push(rect); used.add(s.id);
    }
    this.labels.forEach((l, id) => { if (!used.has(id)) l.el.style.display = 'none'; });
    // live chips: one above each part's name, wherever that name was placed (hidden with it)
    this.chipEls.forEach((c, id) => {
      const at = this.compScreen.get(id);
      if (!at || !this.chips) { if (c.el.style.display !== 'none') c.el.style.display = 'none'; return; }
      c.el.style.display = ''; c.el.style.transform = `translate(${Math.round(at.x)}px, ${Math.round(at.y - 2)}px) translate(-50%, -100%)`;
    });
    this.labelsDirty = false;
  }

  occluded(pos) {
    const dir = this._v2.copy(pos).sub(this.camera.position); const dist = dir.length(); dir.normalize();
    this.ray.set(this.camera.position, dir); this.ray.far = dist - 1.5;
    const hits = this.ray.intersectObjects(this.proxies, false);
    this.ray.far = FAR;
    return hits.length > 0;
  }

  // ---------------------------------------------------------------------------------------------------------------- frame loop
  resize() {
    if (this.disposed || !this.host) return;
    const w = Math.max(1, this.host.clientWidth), h = Math.max(1, this.host.clientHeight);
    if (w === this.vw && h === this.vh) return;
    this.vw = w; this.vh = h;
    this.renderer.setSize(w, h, false); this.persp.aspect = w / h; this.persp.updateProjectionMatrix(); this.syncOrtho();
    this.insetCur = { ...this.insets }; this.applyInset();
    this.canvas.style.width = '100%'; this.canvas.style.height = '100%';
    if (this.model && !this.userMoved) this.fit(true, this.preset);
    this.labelsDirty = true; this.invalidate();
  }

  invalidate() { if (!this.raf && !this.disposed && !this.lost) this.raf = requestAnimationFrame(this.tick = this.tick || ((now) => this.frame(now))); }
  stop() { if (this.raf) cancelAnimationFrame(this.raf); this.raf = 0; if (this.moveRaf) cancelAnimationFrame(this.moveRaf); this.moveRaf = 0; }
  idleSoon() { this.moving = false; this.autoQ?.idle(); if (this.quality.idle()) this.renderer.setPixelRatio(this.quality.ratio); this.labelsDirty = true; this.invalidate(); }

  frame(now) {
    this.raf = 0;
    if (this.disposed || this.lost || this.warming) return;
    if (!this.visible || document.hidden) return;                      // nothing is drawn while hidden; the observers call invalidate() when it is shown again
    let animating = false;
    if (this.tween) {
      const k = Math.min(1, (now - this.tween.t0) / this.tween.dur); const e = ease(k);
      this.camera.position.lerpVectors(this.tween.p0, this.tween.p1, e); this.controls.target.lerpVectors(this.tween.q0, this.tween.q1, e);
      if (this.tween.z0 !== 1) { this.ortho.zoom = this.tween.z0 + (1 - this.tween.z0) * e; this.ortho.updateProjectionMatrix(); }
      if (k >= 1) this.tween = null; animating = true;
    }
    if (this.applyInset()) animating = true;
    const changed = this.controls.update();
    this.syncOrtho();
    this.drawGizmo();
    const t0 = performance.now();
    this.renderer.render(this.scene, this.camera);
    const ms = performance.now() - t0;
    const s = this.stats; s.frames += 1; s.last = ms; s.ema = s.ema ? s.ema * 0.9 + ms * 0.1 : ms; s.max = Math.max(s.max, ms);
    const info = this.renderer.info.render; s.drawCalls = info.calls; s.triangles = info.triangles;
    if (this.moving || animating || changed) {
      const dt = this.lastNow ? now - this.lastNow : 0; this.lastNow = now;
      if (this.qualityChoice === 'auto') { const lvl = this.autoQ.frame(dt, now); if (lvl !== this.preset_q.key) this.usePreset(QUALITY_PRESETS[lvl]); }
      const ratio = this.quality.frame(dt);
      if (ratio !== this.renderer.getPixelRatio()) this.renderer.setPixelRatio(ratio);
      this.labelsDirty = true;
    } else this.lastNow = 0;
    if (this.labelsDirty) this.drawLabels();
    if (animating || changed || this.moving) this.invalidate();
    else if (this.quality.idle()) { this.renderer.setPixelRatio(this.quality.ratio); this.invalidate(); }
  }

  /** Counters for the measurement script and the status line. */
  perf() { const s = this.stats; return { init: s.init, warmMs: s.warmMs, frames: s.frames, lastMs: +s.last.toFixed(2), emaMs: +s.ema.toFixed(2), maxMs: +s.max.toFixed(2), builds: s.builds, buildMs: s.buildMs, pixelRatio: this.renderer.getPixelRatio(), calls: s.drawCalls, drawCalls: s.drawCalls, triangles: s.triangles, geometries: this.renderer.info.memory.geometries, textures: this.renderer.info.memory.textures, programs: this.renderer.info.programs?.length ?? null, projection: this.projection, quality: this.qualityChoice, qualityLevel: this.preset_q.key, mode: this.mode }; }

  dispose() {
    if (this.disposed) return;
    this.disposed = true; this.stop();
    const c = this.canvas;
    c.removeEventListener('webglcontextlost', this.onCtxLost); c.removeEventListener('pointermove', this.onMove); c.removeEventListener('pointerdown', this.onDown);
    c.removeEventListener('pointerup', this.onUp); c.removeEventListener('pointerleave', this.onLeave);
    document.removeEventListener('visibilitychange', this.onVis);
    this.ro?.disconnect(); this.io?.disconnect();
    this.controls.removeEventListener('change', this.onControls); this.controls.removeEventListener('start', this.onControlsStart); this.controls.removeEventListener('end', this.onControlsEnd); this.controls.dispose();
    // OrbitControls looks its document up through the canvas, which React has already detached by now: its key listener would stay and keep this engine alive
    for (const [type, fn] of [['keydown', this.controls._interceptControlDown], ['keyup', this.controls._interceptControlUp]]) if (fn) document.removeEventListener(type, fn, { capture: true });
    this.clearContent();
    this.evictParts(null);
    this.chipEls.forEach((ch) => ch.el.remove()); this.chipEls.clear();
    this.hitMat.dispose();
    this.lib.dispose();
    [this.floor.g].forEach((g) => g.traverse((o) => { o.geometry?.dispose?.(); o.material?.dispose?.(); }));
    this.floorTex?.dispose();
    this.envTarget.dispose(); this.pmrem.dispose();
    Object.values(this.lights).forEach((l) => l.shadow?.map?.dispose?.());
    this.scene.environment = null;
    let broken = this.lost;
    try { this.renderer.renderLists.dispose(); broken = broken || !!this.renderer.getContext?.()?.isContextLost?.(); } catch { broken = true; }
    delete c.__pin3d;
    renderers.giveBack(this.lease, broken);
    this.layer?.replaceChildren?.();
  }
}

/** A tiny reusable instance-matrix writer for the pad caps (translation + uniform scale), so applyState allocates nothing per pad. */
class Matrix4Lite {
  constructor() { this.m = new Matrix4(); }
  compose(p, dy, k) {
    const e = this.m.elements; e.fill(0); e[0] = k; e[5] = k; e[10] = k; e[15] = 1; e[12] = p.x; e[13] = p.y + dy; e[14] = p.z;
    return this.m;
  }
}

export { TONE_HEX };
