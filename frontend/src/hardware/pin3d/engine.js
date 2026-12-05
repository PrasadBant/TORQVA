// Renderer of the 3D hardware twin (Three.js, no React). It draws what the scene model says and reports what the person points at; it decides nothing about the hardware.
//
// Rendering is ON DEMAND: a frame is drawn only when the camera moves, the selection / mode / filter / theme / states change, or a camera move is animating. It stops while the canvas
// is off screen or the page is hidden. An adaptive pixel ratio (the same governor the motor twin uses) keeps interaction fluid on weaker graphics, and dispose() frees every
// GPU object this class made. A lost WebGL context is reported once through onLost so the page can fall back to the 2D views.
//
// It reuses the motor twin's studio environment, quality governor and WebGL check, and the OrbitControls add-on already in the bundle; it does NOT touch the motor twin.
//
// What is on screen depends on the MODE (see scene.js): Overview draws the hardware and no wire; Inspect draws only the wires of what is selected and dims the rest; Full wiring
// draws every configured wire. Wires are routed like a bus on a drawing: up from the pad, along a track over the corridor between the controller and the bench row, along to the
// part and down to its pin, with rounded corners. One track per pad, so wires of different pads do not run over each other and wires that share a pad share their first leg.
import {
  AmbientLight, Box3, CanvasTexture, Color, CurvePath, DirectionalLight, EdgesGeometry, Group, HemisphereLight, LineBasicMaterial, LineCurve3, LineSegments, Mesh, MeshBasicMaterial,
  MeshStandardMaterial, NeutralToneMapping, PCFShadowMap, PerspectiveCamera, PlaneGeometry, PMREMGenerator, Path, QuadraticBezierCurve3, Raycaster, Scene, Shape, ShapeGeometry, ShadowMaterial,
  SphereGeometry, TubeGeometry, Sphere, Vector2, Vector3, WebGLRenderer, BoxGeometry, CatmullRomCurve3, Matrix4, Quaternion, SRGBColorSpace,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { canvas2d, studioEnvironment } from '../../shared/twin3d/look.js';
import { QualityGovernor } from '../../shared/twin3d/quality.js';
import { BENCH, isController, layoutBench, resolveSelection, wireShown } from './scene.js';
import { CLASS_FALLBACK, CLASS_HEX, buildComponent, buildEsp32, makeKit, materialLibrary } from './parts.js';

const D2R = Math.PI / 180;
const TONE_HEX = { ok: '#2fa866', info: '#3b82f6', warn: '#e0a21a', crit: '#e05345', off: '#8b929a' };
const THEME = {
  light: { floor: '#dfe4ea', plate: '#eef1f5', plateEdge: '#cfd5dd', exposure: 1.0, env: 1.35, accent: '#1d4ed8', shadow: 0.2 },
  dark: { floor: '#232932', plate: '#323a46', plateEdge: '#454e5c', exposure: 1.2, env: 1.5, accent: '#7fb0ff', shadow: 0.5 },
};
const reduced = () => { try { return typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches; } catch { return false; } };
const ease = (t) => (t < 0.5 ? 2 * t * t : 1 - ((-2 * t + 2) ** 2) / 2);
export const PRESETS = { iso: { az: 16, polar: 62 }, top: { az: 0, polar: 3 }, front: { az: 0, polar: 78 } };
const PLATE_TOP = -1.6; const PLATE_H = 3.0;                       // boards stand on the bench plates: a board's underside is at y = -1.6
const DIM = 0.5;                                                   // how far the parts a selection does not involve are dimmed (subtle: still plainly there)
const WIRE_R = 0.72;

/** A polyline with rounded corners: straight lines joined by quadratic curves, as one curve. */
function roundedPath(pts, radius) {
  const P = pts.filter((p, i) => i === 0 || p.distanceToSquared(pts[i - 1]) > 1e-4);
  const path = new CurvePath();
  let cur = P[0].clone();
  for (let i = 1; i < P.length - 1; i += 1) {
    const a = P[i - 1], b = P[i], c = P[i + 1];
    const dIn = b.clone().sub(a); const dOut = c.clone().sub(b);
    const lin = dIn.length(), lout = dOut.length();
    dIn.normalize(); dOut.normalize();
    if (Math.abs(dIn.dot(dOut)) > 0.9999) continue;                  // collinear: no corner here
    const k = Math.min(radius, lin / 2, lout / 2);
    const p1 = b.clone().addScaledVector(dIn, -k); const p2 = b.clone().addScaledVector(dOut, k);
    if (cur.distanceToSquared(p1) > 1e-6) path.add(new LineCurve3(cur.clone(), p1));
    path.add(new QuadraticBezierCurve3(p1, b.clone(), p2));
    cur = p2;
  }
  const last = P[P.length - 1];
  if (cur.distanceToSquared(last) > 1e-6) path.add(new LineCurve3(cur.clone(), last.clone()));
  return path;
}

export class PinTwinEngine {
  /**
   * host: the element the engine makes its own canvas in and whose size the canvas follows (a fresh canvas per engine, because a canvas whose context was released
   * cannot be given a new one, which is exactly what a remount does). labelLayer: an element the engine fills with absolutely positioned label chips.
   * handlers: { onSelect(sel|null), onHover(info|null), onLost(), onWarm(bool) }.
   */
  constructor(host, labelLayer, handlers = {}) {
    const m0 = performance.now();
    const canvas = this.canvas = document.createElement('canvas');
    canvas.className = 'pin3d-canvas'; canvas.setAttribute('role', 'img'); canvas.dataset.testid = 'pin3d-canvas';
    canvas.setAttribute('aria-label', 'Interactive 3D model of the ESP32-S3 and the hardware wired to it. The Wiring Diagram and Pin Table are the text equivalents.');
    host.insertBefore(canvas, host.firstChild);
    this.layer = labelLayer; this.host = host; this.h = handlers;
    this.theme = 'light'; this.disposed = false; this.lost = false; this.visible = true;
    this.model = null; this.sel = null; this.filter = 'all'; this.mode = 'overview'; this.hover = null; this.showAll = false;
    this.insets = { top: 0, right: 0 }; this.insetCur = { top: 0, right: 0 };     // the part of the stage covered by floating controls and the details panel
    this.userMoved = false; this.autoFramed = false; this.preset = 'iso';
    this.stats = { frames: 0, last: 0, ema: 0, max: 0, builds: 0, buildMs: 0 };
    const r = this.renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
    const mRenderer = performance.now();
    this.maxRatio = Math.min(typeof devicePixelRatio === 'number' ? devicePixelRatio : 1, 2);
    this.quality = new QualityGovernor(this.maxRatio);
    r.setPixelRatio(this.quality.ratio);
    r.outputColorSpace = SRGBColorSpace; r.toneMapping = NeutralToneMapping; r.toneMappingExposure = 1.0;
    r.shadowMap.enabled = true; r.shadowMap.type = PCFShadowMap; r.shadowMap.autoUpdate = false; r.shadowMap.needsUpdate = true;
    r.setClearColor(0x000000, 0);

    this.scene = new Scene();
    this.camera = new PerspectiveCamera(30, 1, 5, 3000);
    this.pmrem = new PMREMGenerator(r);
    this.envTarget = this.pmrem.fromScene(studioEnvironment(), 0.03);
    this.scene.environment = this.envTarget.texture;
    const mEnv = performance.now();
    this.lights = this.makeLights();
    this.lib = materialLibrary();
    this.root = new Group(); this.scene.add(this.root);       // everything the model builds lives here and is replaced as one
    this.floor = this.makeFloor();

    const c = this.controls = new OrbitControls(this.camera, canvas);
    c.enableDamping = true; c.dampingFactor = 0.09; c.rotateSpeed = 0.7; c.zoomSpeed = 0.8; c.panSpeed = 0.8;
    c.minDistance = 40; c.maxDistance = 1500; c.minPolarAngle = 2 * D2R; c.maxPolarAngle = 86 * D2R; c.screenSpacePanning = false;
    c.addEventListener('change', this.onControls = () => { this.clampTarget(); this.invalidate(); });
    c.addEventListener('start', this.onControlsStart = () => { this.moving = true; this.userMoved = true; this.autoFramed = false; this.tween = null; this.invalidate(); });          // a person is dragging: frames run continuously until it ends
    c.addEventListener('end', this.onControlsEnd = () => { this.moving = false; this.idleSoon(); });
    this.ray = new Raycaster(); this.ndc = new Vector2();
    this.labels = new Map();
    this.tween = null; this.raf = 0;

    canvas.addEventListener('webglcontextlost', this.onCtxLost = (e) => { e.preventDefault(); this.lost = true; this.stop(); this.h.onLost?.(); });
    canvas.addEventListener('pointermove', this.onMove = (e) => this.pointer(e, false));
    canvas.addEventListener('pointerdown', this.onDown = (e) => { this.down = { x: e.clientX, y: e.clientY, t: performance.now() }; });
    canvas.addEventListener('pointerup', this.onUp = (e) => { if (this.down && Math.hypot(e.clientX - this.down.x, e.clientY - this.down.y) < 5) this.pointer(e, true); this.down = null; });
    canvas.addEventListener('pointerleave', this.onLeave = () => { if (this.hover) { this.hover = null; this.h.onHover?.(null); this.invalidate(); } });
    this.ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => this.resize()) : null; this.ro?.observe(host);
    this.io = typeof IntersectionObserver !== 'undefined' ? new IntersectionObserver(([en]) => { this.visible = en.isIntersecting; if (this.visible) this.invalidate(); }) : null; this.io?.observe(canvas);
    document.addEventListener('visibilitychange', this.onVis = () => { if (!document.hidden) this.invalidate(); });
    canvas.__pin3d = this;     // test and measurement hook: nothing in the app reads it
    this.setTheme('light'); this.resize();
    this.stats.init = { startedAtMs: Math.round(m0), rendererMs: +(mRenderer - m0).toFixed(1), environmentMs: +(mEnv - mRenderer).toFixed(1), totalMs: +(performance.now() - m0).toFixed(1) };
  }

  // ---------------------------------------------------------------------------------------------------------------- scene set-up
  makeLights() {
    const hemi = new HemisphereLight(0xe6edf7, 0x23272e, 0.36);
    const key = new DirectionalLight(0xfff6ec, 2.3); key.position.set(-160, 320, 220); key.target.position.set(0, 0, 0);
    key.castShadow = true; key.shadow.mapSize.set(2048, 2048); key.shadow.bias = -0.0004; key.shadow.normalBias = 0.6; key.shadow.radius = 3;
    const sc = key.shadow.camera; sc.left = -300; sc.right = 300; sc.top = 250; sc.bottom = -250; sc.near = 60; sc.far = 900;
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
    const mesh = new Mesh(new PlaneGeometry(1500, 1500), mat); mesh.rotation.x = -Math.PI / 2; mesh.position.y = y; mesh.renderOrder = -2;
    this.floorTex = this.fadeTexture(); mat.alphaMap = this.floorTex; mat.color.set(THEME.light.floor);
    const sh = new Mesh(new PlaneGeometry(900, 700), new ShadowMaterial({ opacity: 0.2 })); sh.rotation.x = -Math.PI / 2; sh.position.y = y + 0.05; sh.receiveShadow = true;
    g.add(mesh, sh); this.scene.add(g);
    return { g, mat, sh };
  }

  /** The alpha map of the round studio floor: white in the middle fading to black, so the floor has no edge for the camera to find. (A coloured canvas fade would
   *  blend towards black at its rim, because a canvas stores fully transparent pixels as black.) Null where no 2D canvas exists (tests). */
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
    this.plates?.forEach((p) => p.material.color.set(t.plate));
    if (this.outline) this.outline.material.color.set(t.accent);
    this.refreshLabelTheme(); this.invalidate();
  }

  // ---------------------------------------------------------------------------------------------------------------- building the model
  /** Replace the scene content. `ctx`: { ledStates } (the firmware's sensor-LED mirror, or empty). Cheap enough to call when the pin data changes, not on every state tick. */
  setModel(model, ctx = {}) {
    const t0 = performance.now();
    this.clearContent();
    this.model = model;
    const root = this.root; const lib = this.lib; const S = BENCH.espScale;
    // 1. build every part, centred on its own footprint (the controller is drawn larger than the modules so it reads as the centre of the bench)
    const kitE = makeKit(lib);
    const espComp = model.components.find((c) => c.side === 'centre') || null;
    const board = buildEsp32(kitE, espComp || { id: 'esp32', rows: [] }, model.pads);
    const built = new Map();
    model.components.forEach((comp) => {
      if (comp === espComp) return;
      const kit = makeKit(lib);
      built.set(comp.id, { kit, b: buildComponent(kit, comp, { ...ctx, facing: comp.side === 'front' ? -1 : 1 }) });     // headers face the controller
    });
    // 2. lay the bench out from the real footprints
    const sizes = {};
    const espId = espComp ? espComp.id : 'esp32';
    sizes[espId] = { w: board.size.w * S, d: board.size.d * S };
    built.forEach((v, id) => { sizes[id] = v.b.size; });
    const lay = this.layout = layoutBench(model, sizes);
    this.espSize = sizes[espId];
    // 3. place the controller
    const eg = board.group; eg.userData = { compId: espId, kit: kitE };
    eg.scale.setScalar(S); eg.position.set(0, 1.6 * (S - 1), 0);        // its underside rests on the bench plate like every other board
    root.add(eg);
    this.esp = { group: eg, board, kit: kitE };
    this.parts = new Map([[espId, { group: eg, kit: kitE, comp: espComp, terminals: {}, frame: null }]]);
    this.proxies = [];
    const proxy = (id, w, h, d, x, y, z) => { const p = new Mesh(new BoxGeometry(w, h, d), new MeshBasicMaterial({ visible: false })); p.position.set(x, y, z); p.userData = { compId: id, proxy: true }; root.add(p); this.proxies.push(p); return p; };
    proxy(espId, sizes[espId].w, 5 * S, sizes[espId].d, 0, eg.position.y + 0.9 * S, 0);        // the board itself; its pins are picked as instances
    // 4. place the other parts, each with a status frame under it
    model.components.forEach((comp) => {
      const v = built.get(comp.id); if (!v) return;
      const [x, z] = lay.pos[comp.id] || [0, 0];
      const g = v.b.group; g.userData = { compId: comp.id, kit: v.kit };
      g.position.set(x, v.b.floatY || 0, z);
      root.add(g);
      const frame = this.makeFrame(v.b.size, comp.tone); frame.position.set(x, PLATE_TOP + 0.04, z); root.add(frame);
      this.parts.set(comp.id, { group: g, kit: v.kit, comp, terminals: v.b.terminals, size: v.b.size, frame, ledMats: v.b.ledMats || null });
    });
    root.updateMatrixWorld(true);
    this.parts.forEach((p, id) => { if (id === espId) return; const bb = new Box3().setFromObject(p.group); const s = bb.getSize(new Vector3()); const c = bb.getCenter(new Vector3()); proxy(id, s.x, s.y, s.z, c.x, c.y, c.z); });
    this.pickRoots = [...this.proxies, board.pinMesh, board.capMesh];
    this.buildPlates(lay);
    this.buildWires(model);
    this.buildOutline();
    this.buildLabelSpecs();
    this.sceneBox = this.computeBox();
    this.applyState();
    this.fit(true, this.preset);
    this.renderer.shadowMap.needsUpdate = true;
    this.stats.builds += 1; this.stats.buildMs = performance.now() - t0;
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

  /** A thin rounded-rectangle frame on the bench round a part, in the colour of its live state (the state also shows as a dot on its name). */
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

  /** One low bench plate under the controller and under each group, so the groups read as places and the boards do not float in the studio. */
  buildPlates(lay) {
    const t = THEME[this.theme];
    this.plates = [];
    lay.plates.forEach((pl) => {
      const m = new Mesh(new RoundedBoxGeometry(pl.w, PLATE_H, pl.d, 3, 2.4), new MeshStandardMaterial({ color: t.plate, roughness: 0.82, metalness: 0 }));
      m.position.set(pl.cx, PLATE_TOP - PLATE_H / 2, pl.cz); m.receiveShadow = true; m.userData = { plate: pl.key };
      this.root.add(m); this.plates.push(m);
    });
  }

  /** The bounds of the bench, and the corner points of every part and plate: the camera is fitted to the points (a part's own box), not to one big box whose empty corners would leave the bench small. */
  computeBox() {
    const box = new Box3(); const pts = [];
    const add = (b) => { for (const x of [b.min.x, b.max.x]) for (const y of [b.min.y, b.max.y]) for (const z of [b.min.z, b.max.z]) pts.push(new Vector3(x, y, z)); box.union(b); };
    this.parts.forEach((p) => add(new Box3().setFromObject(p.group)));
    this.plates.forEach((p) => add(new Box3().setFromObject(p)));
    this.fitPoints = pts;
    return box;
  }

  buildWires(model) {
    this.wires = new Map();
    const esp = this.esp; const S = BENCH.espScale;
    const padIdx = new Map(model.pads.map((p, i) => [p.gpio, i]));
    // the two ends of every wire that can be drawn (no terminal or no pad to draw to: nothing is drawn rather than a guess)
    const items = [];
    model.wires.forEach((w) => {
      const part = this.parts.get(w.component); const i = padIdx.get(w.gpio); const local = part?.terminals?.[w.pinName];
      if (!part || i === undefined || !local) return;
      items.push({ w, pad: model.pads[i], a: part.group.localToWorld(local.clone()), b: esp.group.localToWorld(esp.board.anchors[i].clone()) });
    });
    // one TRACK per pad: wires that share a pad share it (they are one bus), different pads never run over each other. Nearest the controller go the pads whose wires do not cross the others'.
    const byPad = new Map();
    items.forEach((it) => { if (!byPad.has(it.w.gpio)) byPad.set(it.w.gpio, { b: it.b, row: it.pad.row, items: [] }); byPad.get(it.w.gpio).items.push(it); });
    const halfD = this.espSize.d / 2;
    [0, 1].forEach((row) => {
      const list = [...byPad.values()].filter((pg) => pg.row === row);
      const sgn = row === 0 ? -1 : 1;
      const mean = (pg) => pg.items.reduce((s, it) => s + it.a.x, 0) / pg.items.length;
      const right = list.filter((pg) => mean(pg) >= pg.b.x).sort((p, q) => q.b.x - p.b.x);       // a part to the right: the rightmost pad takes the nearest track
      const left = list.filter((pg) => mean(pg) < pg.b.x).sort((p, q) => p.b.x - q.b.x);         // a part to the left: the leftmost pad does
      const all = [...right, ...left];
      // Cables lie low on the bench. The track nearest the controller runs highest, so a wire going on to its part passes over the tracks beyond it and no two wires ever meet.
      all.forEach((pg, k) => { pg.zc = sgn * (halfD + 4 + k * BENCH.trackPitch); pg.h = 3.2 + (all.length - 1 - k) * 0.55; });
    });
    items.forEach((it) => {
      const w = it.w; const pg = byPad.get(w.gpio); const { a, b } = it;
      const lift = b.y + 3.2;                                          // out over the edge of the board just above the pin tips, then down to the track
      const pts = [b.clone(), new Vector3(b.x, lift, b.z), new Vector3(b.x, lift, pg.zc), new Vector3(b.x, pg.h, pg.zc), new Vector3(a.x, pg.h, pg.zc), new Vector3(a.x, pg.h, a.z), a.clone()];
      const curve = roundedPath(pts, 2.6);
      const len = curve.getLength();
      const color = new Color(CLASS_HEX[w.cls] || CLASS_FALLBACK);
      const base = new MeshStandardMaterial({ color, roughness: 0.5, metalness: 0.05, emissive: color.clone(), emissiveIntensity: 0, transparent: true });
      let geo;
      if (w.verified) geo = new TubeGeometry(curve, Math.max(24, Math.round(len / 1.5)), WIRE_R, 8, false);
      else {                                                           // configured but not physically verified: drawn dashed, never as a confirmed connection
        const dashes = [];
        const n = Math.floor(len);                                     // samples one millimetre apart along the path from the pad, so wires sharing a pad share their dash pattern
        const at = (i) => curve.getPointAt(Math.min(1, i / len));
        for (let i = 0; i + 4 <= n; i += 7) dashes.push(new TubeGeometry(new CatmullRomCurve3([at(i), at(i + 1.5), at(i + 3), at(i + 4)]), 4, WIRE_R, 6, false));
        geo = mergeGeometries(dashes);
        dashes.forEach((d) => d.dispose());
      }
      const mesh = new Mesh(geo, base); mesh.castShadow = true; mesh.userData = { wire: w.id };
      const hit = new Mesh(new TubeGeometry(curve, Math.max(12, Math.round(len / 4)), 2.2, 6, false), new MeshBasicMaterial({ visible: false })); hit.userData = { wire: w.id };
      const capMat = new MeshStandardMaterial({ color, roughness: 0.4, metalness: 0.1, emissive: color.clone(), emissiveIntensity: 0.15, transparent: true });
      const caps = [a, b].map((p) => { const s = new Mesh(new SphereGeometry(1.15, 14, 10), capMat); s.position.copy(p); return s; });
      const g = new Group(); g.add(mesh, hit, ...caps); g.userData = { wireGroup: w.id };
      g.visible = false;
      this.root.add(g);
      this.wires.set(w.id, { w, group: g, mesh, hit, mat: base, capMat, caps, mid: curve.getPointAt(0.5), a, b, hex: color.getHex() });
    });
  }

  buildOutline() {
    const geo = new EdgesGeometry(new BoxGeometry(1, 1, 1));
    this.outline = new LineSegments(geo, new LineBasicMaterial({ color: THEME[this.theme].accent, depthTest: false, transparent: true }));
    this.outline.renderOrder = 10; this.outline.visible = false; this.root.add(this.outline);
  }

  clearContent() {
    this.labels.forEach((l) => l.el.remove()); this.labels.clear();
    this.disposeTree(this.root); this.root.clear();
    this.parts = new Map(); this.wires = new Map(); this.esp = null; this.outline = null; this.pickRoots = []; this.proxies = []; this.plates = []; this.labelSpecs = [];
  }

  disposeTree(obj) {
    obj.traverse((o) => {
      o.geometry?.dispose?.();
      const ms = Array.isArray(o.material) ? o.material : o.material ? [o.material] : [];
      ms.forEach((m) => { ['map', 'roughnessMap', 'normalMap', 'emissiveMap', 'aoMap', 'alphaMap'].forEach((k) => m[k]?.dispose?.()); m.dispose?.(); });
      if (o.isInstancedMesh) o.dispose();
    });
    this.parts?.forEach((p) => p.kit?.mats?.forEach((m) => m.dispose?.()));
  }

  // ---------------------------------------------------------------------------------------------------------------- state from the page
  setSelection(sel, filter = this.filter) { this.sel = sel; this.filter = filter; this.applyState(); this.invalidate(); }
  setMode(mode) { if (mode === this.mode) return; this.mode = mode; this.applyState(); this.invalidate(); }
  setShowAll(v) { this.showAll = !!v; this.refreshLabelSet(); this.invalidate(); }
  /** The parts of the stage the page covers with floating controls (top) and the details panel (right). The scene is framed in the rest. */
  setInsets(top, right) {
    const next = { top: Math.max(0, Math.round(top)), right: Math.max(0, Math.round(right)) };
    if (next.top === this.insets.top && next.right === this.insets.right) return;
    const panelChanged = next.right !== this.insets.right;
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

  applyState() {
    if (!this.model || !this.esp) return;
    const m = this.model;
    const r = resolveSelection(m, this.sel);
    const active = this.mode !== 'overview' && r.any;                    // Overview shows everything evenly, whatever the page has selected
    // parts: the ones a selection involves stay full, the others are dimmed a little (the controller is related to everything wired to it, so it is never dimmed)
    this.parts.forEach((p, id) => {
      const related = !active || r.components.has(id) || isController(m, id);
      const op = related ? 1 : DIM;
      p.kit.mats.forEach((mat) => { const t = op < 1; if (mat.transparent !== t) { mat.transparent = t; mat.needsUpdate = true; } mat.opacity = op; mat.depthWrite = !t; });
      if (p.frame) p.frame.material.opacity = related ? 0.85 : 0.3;
    });
    // wires: the mode and filter decide what is drawn; of those, what the selection touches is lit and thick, the rest is faint
    this.wires.forEach((wr, id) => {
      const show = wireShown(m, wr.w, this.mode, this.filter, this.sel);
      wr.group.visible = show;
      const on = active && r.wires.has(id);
      const fade = active && !on;
      wr.mat.opacity = fade ? 0.16 : 1; wr.capMat.opacity = fade ? 0.2 : 1;
      wr.mat.emissiveIntensity = on ? 0.85 : 0; wr.capMat.emissiveIntensity = on ? 0.9 : 0.15;
      wr.caps.forEach((c) => c.scale.setScalar(on ? 1.9 : 1));
      wr.mesh.renderOrder = on ? 5 : 0; wr.caps.forEach((c) => { c.renderOrder = on ? 6 : 0; });
      // Inspect: the chosen wires are drawn over whatever stands in front of them, so a pin on the far side of the board is still followed to both ends.
      const through = on && this.mode === 'inspect';
      if (wr.mat.depthTest === through) { wr.mat.depthTest = !through; wr.capMat.depthTest = !through; wr.mat.needsUpdate = true; wr.capMat.needsUpdate = true; }
    });
    // pads: the cap colour is the signal class (quiet in Overview); with a selection the unrelated ones grey out and the related ones lift
    const cap = this.esp.board.capMesh;
    const grey = new Color('#69707a'); const c = new Color();
    const mt = new Matrix4(); const q = new Quaternion(); const sc = new Vector3(); const ps = new Vector3();
    const board = this.esp.board;
    m.pads.forEach((p, i) => {
      const cls = p.classes[0];
      const base = p.state === 'assigned' ? (CLASS_HEX[cls] || CLASS_FALLBACK) : p.state === 'reserved' ? '#7b4a4a' : '#9aa1ab';
      c.set(base);
      const related = r.pads.has(p.gpio);
      if (active && !related) c.lerp(grey, 0.72); else if (!active) c.lerp(grey, 0.3);
      cap.setColorAt(i, c);
      const k = active && related ? 1.7 : 1;
      ps.copy(board.anchors[i]); ps.y -= 0.6; sc.set(k, k, k);
      mt.compose(ps, q, sc); cap.setMatrixAt(i, mt);
    });
    cap.instanceColor.needsUpdate = true; cap.instanceMatrix.needsUpdate = true;
    // an outline round the selected part (or the pad's part)
    const target = active ? (r.kind === 'component' ? this.sel.component : (r.kind === 'wire' ? [...r.components][0] : null)) : null;
    const part = target ? this.parts.get(target) : null;
    if (part && this.outline) {
      const box = new Box3().setFromObject(part.group); const s = box.getSize(new Vector3()); const ctr = box.getCenter(new Vector3());
      this.outline.scale.set(s.x + 3, s.y + 3, s.z + 3); this.outline.position.copy(ctr); this.outline.visible = true;
    } else if (this.outline) this.outline.visible = false;
    this.refreshLabelSet();
  }

  // ---------------------------------------------------------------------------------------------------------------- camera
  /** Camera position for a view of a target at a distance. az: degrees from +z towards +x. polar: degrees from +y. */
  pose(target, dist, az, polar) {
    const a = az * D2R; const p = polar * D2R;
    return { pos: new Vector3(target.x + dist * Math.sin(p) * Math.sin(a), target.y + dist * Math.cos(p), target.z + dist * Math.sin(p) * Math.cos(a)), target: target.clone() };
  }

  /** Half-extents of what the camera sees at distance 1, in the free part of the stage (the part the toolbar and the panel do not cover). */
  freeView() {
    const vf = this.camera.fov * D2R; const tv = Math.tan(vf / 2); const th = tv * (this.vw / this.vh || 1);
    const fx = Math.max(0.35, 1 - this.insets.right / (this.vw || 1)); const fy = Math.max(0.35, 1 - this.insets.top / (this.vh || 1));
    return { tx: th * fx, ty: tv * fy };
  }

  /** The distance at which every corner of `box` is inside the free part of the view, looking at its centre from the given direction. */
  fitDistance(box, az, polar, margin = 0.93) {
    const a = az * D2R; const p = polar * D2R;
    const f = new Vector3(-Math.sin(p) * Math.sin(a), -Math.cos(p), -Math.sin(p) * Math.cos(a));       // forward: from the camera towards the target
    const right = new Vector3().crossVectors(f, new Vector3(0, 1, 0)); if (right.lengthSq() < 1e-8) right.set(1, 0, 0); right.normalize();
    const up = new Vector3().crossVectors(right, f).normalize();
    const { tx, ty } = this.freeView();
    // the centre of the view is the middle of what is actually on screen, not of the bounding box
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

  /** Frame what the selection refers to: a component, a wire's two ends, or a pin. */
  /** `auto` marks a move the workspace made on its own (a selection was made): releasing the selection undoes it, a move the person made is left alone. */
  focus(sel, auto = false) {
    const r = resolveSelection(this.model, sel);
    if (!r.any) { this.fit(false, this.preset); return; }
    const box = new Box3();
    // Selecting the controller frames the board itself (every wire is related to it, so framing them all would frame the whole bench).
    const ctl = r.kind === 'component' && isController(this.model, sel.component);
    const ids = ctl ? [sel.component] : [...r.components];
    ids.forEach((id) => { const p = this.parts.get(id); if (p) box.expandByObject(p.group); });
    if (!ctl) r.wires.forEach((id) => { const w = this.wires.get(id); if (w) { box.expandByPoint(w.a); box.expandByPoint(w.b); box.expandByPoint(w.mid); } });
    if (r.kind === 'pin') r.pads.forEach((g) => { const i = this.model.pads.findIndex((p) => p.gpio === g); if (i >= 0) box.expandByPoint(this.esp.group.localToWorld(this.esp.board.anchors[i].clone())); });
    if (box.isEmpty()) { this.fit(false, this.preset); return; }
    const sph = box.getBoundingSphere(new Sphere());
    const cur = this.camera.position.clone().sub(this.controls.target);
    const az = Math.atan2(cur.x, cur.z) / D2R; const polar = Math.max(48, Math.min(66, Math.acos(cur.y / (cur.length() || 1)) / D2R));
    const { tx, ty } = this.freeView();
    const dist = Math.max(this.controls.minDistance * 1.2, (Math.max(sph.radius, r.kind === 'pin' ? 40 : 52) * 1.15) / Math.min(tx, ty));
    this.userMoved = true; this.autoFramed = auto;
    this.goTo(this.pose(sph.center, Math.min(dist, this.controls.maxDistance), az, polar), false);
  }

  /** The selection was cleared: if the only camera move since the last fit was the automatic framing of it, return to the bench view. */
  releaseFraming() { if (this.autoFramed) { this.autoFramed = false; this.fit(false, this.preset); } }

  goTo(p, instant) {
    if (instant || reduced() || !this.renderer) { this.camera.position.copy(p.pos); this.controls.target.copy(p.target); this.controls.update(); this.invalidate(); return; }
    this.tween = { t0: performance.now(), dur: 460, p0: this.camera.position.clone(), q0: this.controls.target.clone(), p1: p.pos, q1: p.target };
    this.invalidate();
  }

  clampTarget() {
    const t = this.controls.target;
    t.x = Math.max(-340, Math.min(340, t.x)); t.z = Math.max(-280, Math.min(280, t.z)); t.y = Math.max(0, Math.min(70, t.y));
  }

  /** Move the projection's centre to the middle of the free part of the stage (animated, so the scene slides when the panel opens). */
  applyInset() {
    if (!this.vw) return false;
    const c = this.insetCur; const t = this.insets;
    let moving = false;
    ['top', 'right'].forEach((k) => { const d = t[k] - c[k]; if (Math.abs(d) < 0.6) c[k] = t[k]; else { c[k] += d * 0.3; moving = true; } });
    this.camera.setViewOffset(this.vw, this.vh, c.right / 2, -c.top / 2, this.vw, this.vh);
    return moving;
  }

  // ---------------------------------------------------------------------------------------------------------------- picking
  pointer(e, click) {
    if (!this.model || this.lost) return;
    const rect = this.canvas.getBoundingClientRect();
    this.ndc.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    this.ray.setFromCamera(this.ndc, this.camera);
    const hits = this.ray.intersectObjects([...this.pickRoots, ...[...this.wires.values()].filter((w) => w.group.visible).map((w) => w.group)], true);
    let found = null, pin = null; const wireHits = [];
    for (const hit of hits) {
      const o = hit.object;
      if (o.isInstancedMesh && (o === this.esp.board.capMesh || o === this.esp.board.pinMesh) && hit.instanceId != null) { pin = pin || { kind: 'pin', gpio: this.model.pads[hit.instanceId].gpio, point: hit.point, d: hit.distance }; continue; }
      if (o.userData.wire) { wireHits.push({ id: o.userData.wire, d: hit.distance, point: hit.point }); if (!found) found = { kind: 'wire', id: o.userData.wire, point: hit.point, d: hit.distance }; continue; }
      if (!found && o.userData.compId) found = { kind: 'component', id: o.userData.compId, point: hit.point, d: hit.distance };
    }
    // Wires that share a pad lie on top of each other along their first leg: a click there means the shared pin (the bus), not whichever wire happened to be tested first.
    if (found?.kind === 'wire' && wireHits.length > 1) {
      const near = wireHits.filter((h) => Math.abs(h.d - found.d) < 0.9);
      const gpios = new Set(near.map((h) => this.model.wires.find((x) => x.id === h.id)?.gpio));
      if (near.length > 1 && gpios.size === 1) found = { kind: 'pin', gpio: [...gpios][0], point: found.point, d: found.d };
    }
    // A pad is a small target and every wire's fat pick tube starts over one, with the wires of other pads crossing in front of it: a pad under the pointer wins over any
    // wire (a wire is still picked anywhere along its length). A pad hidden well behind a PART stays hidden.
    if (pin && (!found || found.kind === 'wire' || pin.d - found.d < 14)) found = pin;
    if (click) { this.h.onSelect?.(this.selFromHit(found)); return; }
    const key = found ? `${found.kind}:${found.gpio ?? found.id}` : '';
    if (key !== (this.hover?.key || '')) { this.hover = found ? { ...found, key } : null; this.canvas.style.cursor = found ? 'pointer' : 'grab'; this.h.onHover?.(this.hover); this.refreshLabelSet(); this.invalidate(); }
  }

  selFromHit(f) {
    if (!f) return null;
    if (f.kind === 'pin') { const users = this.model.pads.find((p) => p.gpio === f.gpio)?.users || []; return { gpio: f.gpio, component: users[0]?.component }; }
    if (f.kind === 'wire') { const w = this.model.wires.find((x) => x.id === f.id); return { gpio: w.gpio, component: w.component, signal: w.pinName }; }
    return { component: f.id };
  }

  // ---------------------------------------------------------------------------------------------------------------- labels
  buildLabelSpecs() {
    const m = this.model; const specs = [];
    this.parts.forEach((p, id) => {
      const box = new Box3().setFromObject(p.group);
      specs.push({ id: `c:${id}`, kind: 'component', ref: id, pos: new Vector3((box.min.x + box.max.x) / 2, box.max.y + 3, (box.min.z + box.max.z) / 2), text: p.comp?.short || 'ESP32-S3', prio: 1 });
    });
    this.layout.plates.forEach((pl) => { if (pl.side !== 'centre') specs.push({ id: `g:${pl.key}`, kind: 'group', ref: pl.key, pos: new Vector3(pl.cx, PLATE_TOP, pl.cz + pl.d / 2 + 5), text: pl.label, prio: 3 }); });
    m.pads.forEach((pad, i) => {
      const w = this.esp.group.localToWorld(this.esp.board.anchors[i].clone()).add(new Vector3(0, 3, 0));
      const sig = pad.users.map((u) => u.signal).join(' / ');
      specs.push({ id: `p:${pad.gpio}`, kind: 'pad', ref: pad.gpio, pos: w, text: `GPIO ${pad.gpio}${sig ? ` · ${sig}` : pad.state === 'reserved' ? ' · reserved' : ' · free'}`, short: String(pad.gpio), prio: 3 });
    });
    this.wires.forEach((wr, id) => {
      specs.push({ id: `w:${id}`, kind: 'wire', ref: id, pos: wr.mid.clone().add(new Vector3(0, 2, 0)), text: `${wr.w.signal} → GPIO ${wr.w.gpio}`, prio: 0 });
      specs.push({ id: `e:${id}`, kind: 'end', ref: id, pos: wr.a.clone().add(new Vector3(0, 4, 0)), text: wr.w.signal, prio: 1 });
    });
    this.labelSpecs = specs;
    this.refreshLabelSet();
  }

  refreshLabelSet() {
    if (!this.labelSpecs) return;
    const r = resolveSelection(this.model, this.sel);
    const active = this.mode !== 'overview' && r.any;
    const want = new Map();
    const add = (id, prio, full = true) => want.set(id, { prio, full });
    // Part names are always on (so every part can be read), the selected ones first; group captions fill the free space.
    this.labelSpecs.forEach((s) => { if (s.kind === 'component') add(s.id, 1); else if (s.kind === 'group' && !active) add(s.id, 3); });     // captions name the bays; while a selection is inspected they would only print over its pins
    if (this.showAll) this.labelSpecs.forEach((s) => { if (s.kind === 'pad' && this.model.pads.find((p) => p.gpio === s.ref)?.users.length) add(s.id, 3, false); });
    if (active) {
      // The controller is related to every wire, so its pads and partner parts are labelled only where they do not collide (priority 1); everything else is always shown.
      const wide = r.kind === 'component' && isController(this.model, this.sel.component);
      r.components.forEach((id) => add(`c:${id}`, wide && id !== this.sel.component ? 1 : 0));
      r.pads.forEach((g) => add(`p:${g}`, wide ? 1 : 0, !wide));
      // Wire ends are labelled where they stay readable: one wire, a pin's few, or a part's own few. The signal name stands at the part's pin, the GPIO at the pad.
      if (!wide && r.wires.size <= 8) r.wires.forEach((id) => { if (this.wires.get(id)?.group.visible) add(`e:${id}`, 0); });
      if (r.kind === 'wire') r.wires.forEach((id) => add(`w:${id}`, 0));
    }
    if (this.hover) {
      const h = this.hover;
      if (h.kind === 'pin') add(`p:${h.gpio}`, 0); else if (h.kind === 'wire') add(`w:${h.id}`, 0); else add(`c:${h.id}`, 0);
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
    for (const s of list) {
      const v = s.pos.clone().project(this.camera);
      let ok = v.z > -1 && v.z < 1 && Math.abs(v.x) < 1.02 && Math.abs(v.y) < 1.02;
      if (ok && s.kind === 'end') {                     // the signal name at the part's pin: skipped when both ends are so close on screen that the GPIO label at the pad already says it
        const wr = this.wires.get(s.ref); const pa = wr.a.clone().project(this.camera), pb = wr.b.clone().project(this.camera);
        if (Math.hypot((pa.x - pb.x) * w / 2, (pa.y - pb.y) * h / 2) < 110) ok = false;
      }
      const x = (v.x * 0.5 + 0.5) * w, y = (-v.y * 0.5 + 0.5) * h;
      const text = this.wanted.get(s.id).full === false && s.short ? s.short : s.text;
      const big = s.kind === 'component' ? 1.12 : 1;
      const rect = { x: x - (text.length * 3.5 * big + 8), y: y - 24, w: text.length * 7 * big + 16, h: 22 };
      const prio = this.wanted.get(s.id).prio;
      if (ok && idle && prio > 0 && s.kind !== 'component') ok = !this.occluded(s.pos);
      // overlap management: selected labels always win. A part's name is never dropped for a neighbour's: it steps up a tier and keeps a thin leader line to its part.
      const hit = (r) => placed.some((q) => r.x < q.x + q.w && r.x + r.w > q.x && r.y < q.y + q.h && r.y + r.h > q.y);
      let lift = 0;
      if (ok && hit(rect)) {
        if (s.kind === 'component' || prio === 0) {
          // the selection's own labels (a part, its pins, the wire ends) stack upward rather than print over each other; if no tier is free they stay where they are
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
      if (s.kind === 'component') l.el.dataset.tone = this.tones?.[s.ref] || s.tone || 'off';
      l.el.style.display = ''; l.el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y - lift)}px) translate(-50%, -100%)`;
      l.el.style.setProperty('--lead', `${lift}px`);
      placed.push(rect); used.add(s.id);
    }
    this.labels.forEach((l, id) => { if (!used.has(id)) l.el.style.display = 'none'; });
    this.labelsDirty = false;
  }

  occluded(pos) {
    const dir = pos.clone().sub(this.camera.position); const dist = dir.length(); dir.normalize();
    this.ray.set(this.camera.position, dir); this.ray.far = dist - 1.5;
    const hits = this.ray.intersectObjects(this.proxies, true);
    this.ray.far = Infinity;
    return hits.length > 0;
  }

  // ---------------------------------------------------------------------------------------------------------------- frame loop
  resize() {
    if (this.disposed || !this.host) return;
    const w = Math.max(1, this.host.clientWidth), h = Math.max(1, this.host.clientHeight);
    if (w === this.vw && h === this.vh) return;
    this.vw = w; this.vh = h;
    this.renderer.setSize(w, h, false); this.camera.aspect = w / h;
    this.insetCur = { ...this.insets }; this.applyInset();
    this.canvas.style.width = '100%'; this.canvas.style.height = '100%';
    if (this.model && !this.userMoved) this.fit(true, this.preset);
    this.labelsDirty = true; this.invalidate();
  }

  invalidate() { if (!this.raf && !this.disposed && !this.lost) this.raf = requestAnimationFrame(this.tick = this.tick || ((now) => this.frame(now))); }
  stop() { if (this.raf) cancelAnimationFrame(this.raf); this.raf = 0; }
  idleSoon() { this.moving = false; if (this.quality.idle()) this.renderer.setPixelRatio(this.quality.ratio); this.labelsDirty = true; this.invalidate(); }

  frame(now) {
    this.raf = 0;
    if (this.disposed || this.lost || this.warming) return;
    if (!this.visible || document.hidden) return;                      // nothing is drawn while hidden; the observers call invalidate() when it is shown again
    let animating = false;
    if (this.tween) {
      const k = Math.min(1, (now - this.tween.t0) / this.tween.dur); const e = ease(k);
      this.camera.position.lerpVectors(this.tween.p0, this.tween.p1, e); this.controls.target.lerpVectors(this.tween.q0, this.tween.q1, e);
      if (k >= 1) this.tween = null; animating = true;
    }
    if (this.applyInset()) animating = true;
    const changed = this.controls.update();
    const t0 = performance.now();
    this.renderer.render(this.scene, this.camera);
    const ms = performance.now() - t0;
    const s = this.stats; s.frames += 1; s.last = ms; s.ema = s.ema ? s.ema * 0.9 + ms * 0.1 : ms; s.max = Math.max(s.max, ms);
    if (this.moving || animating || changed) {
      const dt = this.lastNow ? now - this.lastNow : 0; this.lastNow = now;
      const ratio = this.quality.frame(dt);
      if (ratio !== this.renderer.getPixelRatio()) this.renderer.setPixelRatio(ratio);
      this.labelsDirty = true;
    } else this.lastNow = 0;
    if (this.labelsDirty) this.drawLabels();
    if (animating || changed || this.moving) this.invalidate();
    else if (this.quality.idle()) { this.renderer.setPixelRatio(this.quality.ratio); this.invalidate(); }
  }

  /** Counters for the measurement script and the status line. */
  perf() { const s = this.stats; return { init: s.init, warmMs: s.warmMs, frames: s.frames, lastMs: +s.last.toFixed(2), emaMs: +s.ema.toFixed(2), maxMs: +s.max.toFixed(2), builds: s.builds, buildMs: +s.buildMs.toFixed(1), pixelRatio: this.renderer.getPixelRatio(), calls: this.renderer.info.render.calls, triangles: this.renderer.info.render.triangles, geometries: this.renderer.info.memory.geometries, textures: this.renderer.info.memory.textures, programs: this.renderer.info.programs?.length ?? null }; }

  dispose() {
    if (this.disposed) return;
    this.disposed = true; this.stop();
    const c = this.canvas;
    c.removeEventListener('webglcontextlost', this.onCtxLost); c.removeEventListener('pointermove', this.onMove); c.removeEventListener('pointerdown', this.onDown);
    c.removeEventListener('pointerup', this.onUp); c.removeEventListener('pointerleave', this.onLeave);
    document.removeEventListener('visibilitychange', this.onVis);
    this.ro?.disconnect(); this.io?.disconnect();
    this.controls.removeEventListener('change', this.onControls); this.controls.removeEventListener('start', this.onControlsStart); this.controls.removeEventListener('end', this.onControlsEnd); this.controls.dispose();
    this.clearContent();
    this.lib.dispose();
    [this.floor.g].forEach((g) => g.traverse((o) => { o.geometry?.dispose?.(); o.material?.dispose?.(); }));
    this.floorTex?.dispose();
    this.envTarget.dispose(); this.pmrem.dispose();
    Object.values(this.lights).forEach((l) => l.shadow?.map?.dispose?.());
    this.scene.environment = null;
    // (a context the browser already took back must not be "lost" again)
    try { this.renderer.renderLists.dispose(); this.renderer.dispose(); if (!this.lost) this.renderer.forceContextLoss?.(); } catch { /* the context may already be gone */ }
    delete c.__pin3d; c.remove();
    this.layer?.replaceChildren?.();
  }
}

export { TONE_HEX };
