// Procedural 3D models of the fitted hardware, in millimetres, built from primitives with physically based materials (no image or model files: the scene stays
// small, loads at once and every part can later be replaced by a verified model without touching the engine).
//
// HONESTY: these are ILLUSTRATIVE modules. The exact board and module variants fitted to the rig are not recorded in the repository (the registry marks the development
// board NOT_VERIFIED), so shapes follow the common form of each part and the interface says so. Detail comes from real geometry and materials (board outlines with plated
// holes, gull-wing and QFN leads, USB-C shells, finned heat sinks, screw terminals, clear-coated solder mask), NOT from invented circuitry: no copper traces, vias or reference
// designators are drawn, and the only printed text is the part's own name, its signal names and the GPIO numbers. What is NOT invented: which signal goes to which pin. A builder
// receives the component's own signal list from the API (`comp.rows`) and puts exactly those signals on its header, in the registry's order; any further header pin (supply,
// ground) is drawn grey and unlabelled because the firmware does not record it, UNLESS the documented wiring (docs, not firmware) names it: then it becomes a named terminal
// (VCC, GND) so a documented net can end on it, still drawn as documented intent, never as a verified connection. Every part is centred on its own footprint.
//
// The breadboard workspace adds: solderless breadboards (one merged body, one canvas print texture and ONE instanced mesh for all holes per board), modules seated on them
// with their header pins pointing down into the holes (`ctx.seat`), Dupont jumpers, the documented passives (resistor with colour bands computed from its value, ceramic and
// electrolytic capacitors), the 24 V bench supply and the heavy motor-power cables. Breadboard hole positions are ILLUSTRATIVE (a teaching layout): the docs say the
// breadboard is for bench tests only and the final build is soldered.
import {
  BoxGeometry, Box3, CanvasTexture, CatmullRomCurve3, Color, CurvePath, CylinderGeometry, DataTexture, DoubleSide, ExtrudeGeometry, Float32BufferAttribute, Group, InstancedMesh, LatheGeometry,
  LineCurve3, Matrix4, Mesh, MeshBasicMaterial, MeshPhysicalMaterial, MeshStandardMaterial, NearestFilter, Path, PlaneGeometry, QuadraticBezierCurve3, Quaternion, RepeatWrapping,
  RingGeometry, Shape, SphereGeometry, SRGBColorSpace, TubeGeometry, TorusGeometry, Vector2, Vector3,
} from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { brushedTexture, canvas2d, grainTexture, silkTexture } from '../../shared/twin3d/look.js';
import { BOARD_SPECS, holeId as bbHoleId, holeLocal as bbHoleLocal, railHoleId as bbRailHoleId } from './breadboard.js';

/** Signal class colours of the legend (CSS tokens cannot reach WebGL, so the same hues the 2D diagram uses). Colour is never alone: the legend and labels carry the class name. */
export const CLASS_HEX = { i2c: '#2f7bd1', spi: '#c9741f', i2s: '#8a5bd8', onewire: '#1f9d74', pwm: '#d6492f', pulse: '#b59a12', gpio_out: '#6b7a8c' };
export const CLASS_FALLBACK = '#6b7a8c';
/** Documented power wiring: red for the 3.3 V logic supply and any "+", black for ground, a deeper red for the 24 V motor supply (drawn as heavy cable, never a jumper). */
export const NET_HEX = { power: '#d3312b', ground: '#1e2024', motor_power: '#b3221c', motor_ground: '#1a1b1e' };
export const ESP_BOARD = { w: 70, d: 28 };                         // illustrative; the real development board is NOT_VERIFIED
const PI = Math.PI;
/** Terminal names from the docs use U+2212 (−) and sometimes the ASCII hyphen: one key for both. */
export const termKey = (s) => String(s ?? '').replace(/−/g, '-').trim();

// Small data textures (no 2D canvas needed, so they also exist under jsdom): the dash pattern of unverified wires and the tracer stripe of documented power wires.
function dataTex(w, h, px, { repeat = true, nearest = true, srgb = true } = {}) {
  const t = new DataTexture(px, w, h);
  if (srgb) t.colorSpace = SRGBColorSpace;
  if (repeat) { t.wrapS = RepeatWrapping; t.wrapT = RepeatWrapping; }
  if (nearest) { t.magFilter = NearestFilter; t.minFilter = NearestFilter; }
  t.generateMipmaps = false; t.needsUpdate = true; t.userData.shared = true;
  return t;
}
/** Dash pattern along u: 5 of 8 texels on, 3 off (an alpha map: the green channel is read). */
function dashTexture() {
  const px = new Uint8Array(8 * 4);
  for (let i = 0; i < 8; i += 1) { const v = i < 5 ? 255 : 72; px.set([v, v, v, 255], i * 4); }       // full colour, then a dark band of the same hue (multiplied)
  return dataTex(8, 1, px, { srgb: false });
}
/** A sleeve with a diagonal tracer stripe (u along the wire, v around it): the "documented, not verified" style of power jumpers. */
function stripeTexture(hex, stripeHex) {
  const a = new Color(hex), b = new Color(stripeHex);
  const N = 16; const px = new Uint8Array(N * N * 4);
  const c8 = (c) => [Math.round(c.r * 255), Math.round(c.g * 255), Math.round(c.b * 255), 255];
  const A = c8(a.clone().convertLinearToSRGB()), B = c8(b.clone().convertLinearToSRGB());
  for (let y = 0; y < N; y += 1) for (let x = 0; x < N; x += 1) px.set(((x + y) % N) < 4 ? B : A, (y * N + x) * 4);
  return dataTex(N, N, px);
}

/** Material prototypes. Each component clones what it uses (see `makeKit`), so dimming one component never touches another. */
export function materialLibrary() {
  const brushed = brushedTexture(11);
  const grain = grainTexture(7);
  const std = (o) => new MeshStandardMaterial(o);
  const phys = (o) => new MeshPhysicalMaterial(o);
  const masks = new Map();
  const lib = {
    // Solder mask: glossy, with a fine roughness grain. (The same finish the motor twin gives its boards, without its generic trace artwork.)
    mask: (hex) => { if (!masks.has(hex)) masks.set(hex, phys({ color: hex, roughness: 0.55, metalness: 0, roughnessMap: grain || null, clearcoat: 0.6, clearcoatRoughness: 0.24 })); return masks.get(hex); },
    fr4: std({ color: '#a39a62', roughness: 0.78, metalness: 0, roughnessMap: grain || null }),   // bare glass-epoxy core on the milled board edge
    copper: std({ color: '#b8703a', roughness: 0.3, metalness: 1, roughnessMap: grain || null }),
    gold: std({ color: '#d4aa44', roughness: 0.2, metalness: 1 }),         // gold-plated contacts and header pins
    tin: std({ color: '#c9ced4', roughness: 0.36, metalness: 1, roughnessMap: grain || null }),   // tinned leads and solder (satin, never mirror)
    steel: std({ color: '#c6cbd2', roughness: 0.34, metalness: 0.92, roughnessMap: brushed || null }),
    steelDark: std({ color: '#7d848c', roughness: 0.46, metalness: 0.88, roughnessMap: brushed || null }),
    alu: std({ color: '#c3c8cf', roughness: 0.44, metalness: 0.92, roughnessMap: brushed || null }),   // brushed / anodised-free aluminium
    ic: std({ color: '#15171b', roughness: 0.68, metalness: 0.04, roughnessMap: grain || null }),   // matte black epoxy mould compound
    plasticBlack: std({ color: '#1d1f23', roughness: 0.55, metalness: 0, roughnessMap: grain || null }),   // PA / ABS housings
    plasticBlue: std({ color: '#2a68c4', roughness: 0.45, metalness: 0, roughnessMap: grain || null }),
    plasticGreen: std({ color: '#1f8a52', roughness: 0.45, metalness: 0, roughnessMap: grain || null }),
    plasticWhite: std({ color: '#e9ebee', roughness: 0.5, metalness: 0 }),
    silkWhite: std({ color: '#f1f1ea', roughness: 0.7, metalness: 0 }),
    rubberBlack: std({ color: '#141517', roughness: 0.72, metalness: 0 }),
    rubberRed: std({ color: '#b3261e', roughness: 0.66, metalness: 0 }),
    rubberYellow: std({ color: '#d1a81a', roughness: 0.66, metalness: 0 }),
    capTan: std({ color: '#a98d66', roughness: 0.6, metalness: 0 }),
    flex: std({ color: '#b8794a', roughness: 0.55, metalness: 0 }),
    glass: phys({ color: '#05070a', roughness: 0.06, metalness: 0, clearcoat: 1, clearcoatRoughness: 0.04 }),
    padGrey: std({ color: '#8b929a', roughness: 0.45, metalness: 0.7 }),
    antenna: std({ color: '#c58a4c', roughness: 0.4, metalness: 0.9 }),
    hole: std({ color: '#0b0c0e', roughness: 0.9, metalness: 0 }),
    // breadboard workspace
    abs: phys({ color: '#f3f0e7', roughness: 0.58, metalness: 0, roughnessMap: grain || null, clearcoat: 0.12, clearcoatRoughness: 0.6 }),   // ivory ABS of a solderless breadboard
    socket: new MeshBasicMaterial({ color: '#ffffff' }),            // hole sockets: the per-instance colour is the visible colour (dark), so a hole can be tinted when lit
    housing: std({ color: '#17181b', roughness: 0.55, metalness: 0 }),                              // Dupont housing
    pvc: phys({ color: '#ffffff', roughness: 0.5, metalness: 0, clearcoat: 0.18, clearcoatRoughness: 0.55 }),   // heavy cable insulation (colour set per cable)
    resin: std({ color: '#c8772c', roughness: 0.5, metalness: 0 }),                                // dipped ceramic capacitor
    sleeve: phys({ color: '#20232a', roughness: 0.35, metalness: 0, clearcoat: 0.6, clearcoatRoughness: 0.25 }),   // electrolytic capacitor sleeve
    sleeveStripe: phys({ color: '#b9bec7', roughness: 0.35, metalness: 0, clearcoat: 0.6, clearcoatRoughness: 0.25 }),
    psuCase: std({ color: '#3b4049', roughness: 0.48, metalness: 0.35, roughnessMap: grain || null }),
    postRed: phys({ color: '#c62a22', roughness: 0.3, metalness: 0, clearcoat: 0.6, clearcoatRoughness: 0.2 }),
    postBlack: phys({ color: '#18191c', roughness: 0.3, metalness: 0, clearcoat: 0.6, clearcoatRoughness: 0.2 }),
    brass: std({ color: '#c9a453', roughness: 0.3, metalness: 1 }),
  };
  // shared textures: freed by lib.dispose, never by a material that uses them (they are flagged `userData.shared`)
  if (brushed) brushed.userData.shared = true;
  if (grain) grain.userData.shared = true;
  const stripes = new Map();
  lib.tex = {
    dash: dashTexture(),
    stripe: (hex) => { if (!stripes.has(hex)) stripes.set(hex, stripeTexture(hex, hex === NET_HEX.ground ? '#d9dce1' : '#f4efe6')); return stripes.get(hex); },
  };
  lib.dispose = () => {
    Object.values(lib).forEach((m) => { if (m && m.isMaterial) m.dispose(); });
    masks.forEach((m) => m.dispose());
    lib.tex.dash.dispose(); stripes.forEach((t) => t.dispose()); brushed?.dispose(); grain?.dispose();
  };
  return lib;
}

/** A component's own materials (cloned once per prototype), so the engine can fade a component and free everything on unmount. */
export function makeKit(lib) {
  const mats = []; const cache = new Map(); const silks = new Map();
  const m = (src) => { let c = cache.get(src); if (!c) { c = src.clone(); cache.set(src, c); mats.push(c); } return c; };
  const silkMat = (text) => {
    if (silks.has(text)) return silks.get(text);
    const t = silkTexture(text);
    const mat = t ? new MeshBasicMaterial({ map: t, transparent: true, alphaTest: 0.4, side: DoubleSide, depthWrite: false }) : null;
    if (mat) { mat.userData.silk = text; mats.push(mat); }
    silks.set(text, mat); return mat;
  };
  return { lib, mats, m, silkMat, silks };
}

/**
 * All the printed labels of one part drawn into ONE texture (every silk canvas is 256 x 64, so a 4-wide grid): the part's labels become one mesh and one draw
 * call instead of one per label. The per-label materials and textures are freed. Without a 2D canvas (tests) nothing changes.
 */
function atlasSilks(kit, meshes) {
  const list = meshes.filter((o) => o.material?.userData?.silk && o.material.map?.image);
  const texts = [...new Set(list.map((o) => o.material.userData.silk))];
  if (texts.length < 2) return null;
  const cols = 4; const rows = Math.ceil(texts.length / cols);
  const cv = canvas2d(256 * cols, 64 * rows); if (!cv) return null;
  const slot = new Map();
  texts.forEach((t, i) => {
    const px = (i % cols) * 256, py = Math.floor(i / cols) * 64;
    const src = list.find((o) => o.material.userData.silk === t).material.map.image;
    cv.g.drawImage(src, px, py, 256, 64); slot.set(t, { px, py });
  });
  const tex = new CanvasTexture(cv.c); tex.colorSpace = SRGBColorSpace; tex.anisotropy = 4;
  const mat = new MeshBasicMaterial({ map: tex, transparent: true, alphaTest: 0.4, side: DoubleSide, depthWrite: false });
  const W = 256 * cols, H = 64 * rows;
  const old = new Set();
  list.forEach((o) => {
    const { px, py } = slot.get(o.material.userData.silk); old.add(o.material);
    const geo = o.geometry.clone(); const uv = geo.attributes.uv;
    for (let i = 0; i < uv.count; i += 1) uv.setXY(i, (px + uv.getX(i) * 256) / W, 1 - (py + (1 - uv.getY(i)) * 64) / H);
    o.geometry.dispose(); o.geometry = geo; o.material = mat;
  });
  old.forEach((m) => { m.map?.dispose(); m.dispose(); const i = kit.mats.indexOf(m); if (i >= 0) kit.mats.splice(i, 1); kit.silks.delete(m.userData.silk); });
  kit.mats.push(mat);
  return mat;
}

// ------------------------------------------------------------------------------------------------------------------------------ geometry helpers
const put = (g, geo, mat, x = 0, y = 0, z = 0, rx = 0, ry = 0, rz = 0) => { const o = new Mesh(geo, mat); o.position.set(x, y, z); if (rx || ry || rz) o.rotation.set(rx, ry, rz); g.add(o); return o; };
/** Rounded box standing on y = 0, centred in x and z. */
const rb = (kit, g, w, h, d, mat, x = 0, y = 0, z = 0, r = 0.2) => put(g, new RoundedBoxGeometry(w, h, d, 2, Math.min(r, w / 2 - 0.001, h / 2 - 0.001, d / 2 - 0.001)).translate(0, h / 2, 0), kit.m(mat), x, y, z);
const box = (kit, g, w, h, d, mat, x = 0, y = 0, z = 0) => put(g, new BoxGeometry(w, h, d).translate(0, h / 2, 0), kit.m(mat), x, y, z);
/** Upright cylinder standing on y = 0. */
const cyl = (kit, g, r, h, mat, x = 0, y = 0, z = 0, seg = 28) => put(g, new CylinderGeometry(r, r, h, seg).translate(0, h / 2, 0), kit.m(mat), x, y, z);
const taper = (kit, g, r0, r1, h, mat, x = 0, y = 0, z = 0, seg = 28) => put(g, new CylinderGeometry(r1, r0, h, seg).translate(0, h / 2, 0), kit.m(mat), x, y, z);

/** Trace a rounded rectangle centred on the origin onto a Shape or Path (a hole when it is a Path). */
function traceRR(p, w, d, r) {
  const x = -w / 2, y = -d / 2; const k = Math.min(r, w / 2 - 0.001, d / 2 - 0.001);
  p.moveTo(x + k, y); p.lineTo(x + w - k, y); p.absarc(x + w - k, y + k, k, -PI / 2, 0, false); p.lineTo(x + w, y + d - k); p.absarc(x + w - k, y + d - k, k, 0, PI / 2, false);
  p.lineTo(x + k, y + d); p.absarc(x + k, y + d - k, k, PI / 2, PI, false); p.lineTo(x, y + k); p.absarc(x + k, y + k, k, PI, PI * 1.5, false);
  return p;
}

/** A printed circuit board: rounded outline, real drilled holes with plated annular rings, a generic copper meander at the module antenna end and a generic spiral antenna loop on the RFID module form, SMD passives and IC bodies as they appear on the common form of each module, solder mask on both faces and bare glass-epoxy on the milled edge. Top face at y = 0. */
function pcb(kit, g, w, d, hex, { r = 1.2, holes = [], t = 1.6 } = {}) {
  const s = traceRR(new Shape(), w, d, r);
  holes.forEach(([x, z, rad]) => { const h = new Path(); h.absarc(x, -z, rad, 0, PI * 2, true); s.holes.push(h); });
  const geo = new ExtrudeGeometry(s, { depth: t, bevelEnabled: false, curveSegments: 18 }); geo.rotateX(-PI / 2); geo.translate(0, -t, 0);
  const o = new Mesh(geo, [kit.m(kit.lib.mask(hex)), kit.m(kit.lib.fr4)]); o.castShadow = true; o.receiveShadow = true; g.add(o);
  holes.forEach(([x, z, rad]) => { put(g, new RingGeometry(rad, rad + 0.95, 24).rotateX(-PI / 2), kit.m(kit.lib.tin), x, 0.03, z); });
  return o;
}
/** Mounting holes inset from the corners of a w x d board. */
const corners = (w, d, inset, rad) => [[-1, -1], [1, -1], [-1, 1], [1, 1]].map(([sx, sz]) => [sx * (w / 2 - inset), sz * (d / 2 - inset), rad]);

/** Printed text on the board (white silkscreen). Flat on the board, readable from +z. */
function silk(kit, g, text, w, h, x, y, z, rotY = 0) {
  const mat = kit.silkMat(text); if (!mat) return null;
  const o = new Mesh(new PlaneGeometry(w, h), mat); o.rotation.set(-PI / 2, 0, rotY); o.position.set(x, y + 0.03, z); g.add(o); return o;
}
/** Printed text standing on a vertical face looking towards +z. */
function silkV(kit, g, text, w, h, x, y, z) {
  const mat = kit.silkMat(text); if (!mat) return null;
  const o = new Mesh(new PlaneGeometry(w, h), mat); o.position.set(x, y, z); g.add(o); return o;
}
/** A silkscreen outline of a component footprint (four thin white strips). */
function outline(kit, g, w, d, x, z, th = 0.22) {
  [[0, -d / 2, w, th], [0, d / 2, w, th], [-w / 2, 0, th, d], [w / 2, 0, th, d]].forEach(([ox, oz, ww, dd]) => box(kit, g, ww, 0.04, dd, kit.lib.silkWhite, x + ox, 0, z + oz));
}

/** A surface-mount chip: moulded body, pin-1 dimple, laser mark and leads ('gull' = two sides, 'quad' = four sides, 'qfn' = flat lands under the body, none). */
function chip(kit, g, { x = 0, z = 0, w, d, h = 1.2, leads = 'gull', pitch = 0.65, mark = null, markW = null }) {
  rb(kit, g, w, h, d, kit.lib.ic, x, 0.12, z, 0.2);
  cyl(kit, g, 0.28, 0.02, kit.lib.silkWhite, x - w / 2 + 0.6, 0.12 + h, z - d / 2 + 0.6, 10);
  if (mark) silk(kit, g, mark, markW || Math.min(w - 0.8, mark.length * 0.9), 0.9, x + 0.2, 0.12 + h - 0.02, z + 0.2);
  const lead = (lx, lz, lw, ld) => box(kit, g, lw, 0.18, ld, kit.lib.tin, lx, 0.0, lz);
  if (leads === 'gull' || leads === 'quad') {
    const nx = Math.max(1, Math.floor((w - 0.6) / pitch));
    for (let i = 0; i < nx; i += 1) { const lx = x + (i - (nx - 1) / 2) * pitch; lead(lx, z - d / 2 - 0.35, 0.28, 0.9); lead(lx, z + d / 2 + 0.35, 0.28, 0.9); }
    if (leads === 'quad') { const nz = Math.max(1, Math.floor((d - 0.6) / pitch)); for (let i = 0; i < nz; i += 1) { const lz = z + (i - (nz - 1) / 2) * pitch; lead(x - w / 2 - 0.35, lz, 0.9, 0.28); lead(x + w / 2 + 0.35, lz, 0.9, 0.28); } }
  } else if (leads === 'qfn') {
    const n = Math.max(1, Math.floor((w - 1) / pitch));
    for (let i = 0; i < n; i += 1) { const lx = x + (i - (n - 1) / 2) * pitch; lead(lx, z - d / 2 - 0.1, 0.26, 0.5); lead(lx, z + d / 2 + 0.1, 0.26, 0.5); lead(x - w / 2 - 0.1, z + (i - (n - 1) / 2) * pitch, 0.5, 0.26); lead(x + w / 2 + 0.1, z + (i - (n - 1) / 2) * pitch, 0.5, 0.26); }
  }
}
/** A surface-mount resistor (black) or capacitor (tan) with tinned end caps. */
function smd(kit, g, x, z, { kind = 'res', size = 2.0, rot = 0 } = {}) {
  const t = new Group(); t.position.set(x, 0, z); t.rotation.y = rot; g.add(t);
  const w = size, d = size * 0.6;
  rb(kit, t, w, 0.5, d, kind === 'res' ? kit.lib.ic : kit.lib.capTan, 0, 0.1, 0, 0.1);
  box(kit, t, 0.45, 0.6, d + 0.05, kit.lib.tin, -w / 2 + 0.22, 0.08, 0); box(kit, t, 0.45, 0.6, d + 0.05, kit.lib.tin, w / 2 - 0.22, 0.08, 0);
}
/** A 5 mm through-hole LED: flange, body and a glossy dome. The lens material is returned so the firmware's LED mirror can light it. */
function led5(kit, g, hex, x, z) {
  const lens = new MeshPhysicalMaterial({ color: hex, roughness: 0.18, metalness: 0, clearcoat: 1, clearcoatRoughness: 0.05, emissive: new Color(hex), emissiveIntensity: 0 });
  kit.mats.push(lens);
  cyl(kit, g, 3.0, 0.7, kit.lib.plasticWhite, x, 0, z, 24);
  put(g, new CylinderGeometry(2.55, 2.55, 4.6, 28).translate(0, 2.3, 0), lens, x, 0.7, z);
  put(g, new SphereGeometry(2.55, 28, 14, 0, PI * 2, 0, PI / 2), lens, x, 5.3, z);
  box(kit, g, 0.5, 0.2, 0.5, kit.lib.tin, x - 1.27, -0.15, z); box(kit, g, 0.5, 0.2, 0.5, kit.lib.tin, x + 1.27, -0.15, z);
  return lens;
}
/** An aluminium electrolytic capacitor: black sleeve with a silver polarity stripe, ribbed top. */
function elec(kit, g, r, h, x, z) {
  cyl(kit, g, r, h, kit.lib.plasticBlack, x, 0, z, 36);
  put(g, new CylinderGeometry(r + 0.04, r + 0.04, h * 0.9, 14, 1, true, PI * 0.1, 0.7).translate(0, h * 0.5, 0), kit.m(kit.lib.steel), x, 0, z);
  cyl(kit, g, r * 0.93, 0.35, kit.lib.alu, x, h, z, 36);
  box(kit, g, r * 1.5, 0.12, 0.25, kit.lib.hole, x, h + 0.34, z); box(kit, g, 0.25, 0.12, r * 1.5, kit.lib.hole, x, h + 0.34, z);
  taper(kit, g, r, r * 1.03, 0.7, kit.lib.rubberBlack, x, 0, z, 36);
}
/** A straight 2.54 mm pin header: black housing with chamfered edges and gold pins with tapered tips. Returns the pin tips (header frame, y up from the board). */
function header(kit, g, n, x, z, { pin = 8.6 } = {}) {
  const tips = [];
  rb(kit, g, n * 2.54, 2.5, 2.54, kit.lib.plasticBlack, x, 0, z, 0.22);
  for (let i = 0; i < n; i += 1) {
    const px = x + (i - (n - 1) / 2) * 2.54;
    box(kit, g, 0.64, pin + 2.6, 0.64, kit.lib.gold, px, -2.6, z);
    put(g, new CylinderGeometry(0.2, 0.46, 0.7, 4).rotateY(PI / 4).translate(0, 0.35, 0), kit.m(kit.lib.gold), px, pin, z);
    tips.push(new Vector3(px, pin + 0.7, z));
  }
  return tips;
}
/**
 * A module seated on a breadboard stands on its header: the black spacer sits on the board, the PCB on the spacer, and the pins point DOWN into the holes. Module frame:
 * y = 0 is the top of the module PCB, so the breadboard surface is at y = -SEAT.lift and a pin's terminal (where it enters its hole) is exactly there.
 */
export const SEAT = { pcb: 1.6, spacer: 2.5, below: 6.0, lift: 4.1 };
const pinLabel = (comp, terminal) => { const r = (comp.rows || []).find((x) => x.pin_name === terminal); return (r ? r.signal : terminal).replace(/\s.*$/, '').slice(0, 7); };
function seatedHeader(kit, g, comp, pins, x, z, label = true) {
  const P = 2.54; const n = pins.length; const yb = -SEAT.lift;
  rb(kit, g, n * P, SEAT.spacer, P, kit.lib.plasticBlack, x, yb, z, 0.22);                              // spacer: from the board surface to the PCB underside
  const terminals = {};
  pins.forEach((p, i) => {
    const px = x + (i - (n - 1) / 2) * P;
    box(kit, g, 0.64, SEAT.lift + SEAT.below + 0.9, 0.64, kit.lib.gold, px, yb - SEAT.below, z);      // one straight pin: through the PCB, the spacer and into the hole
    put(g, new CylinderGeometry(0.42, 0.95, 0.7, 12).translate(0, 0.35, 0), kit.m(kit.lib.tin), px, 0, z);   // solder fillet on top of the PCB
    terminals[p.terminal] = new Vector3(px, yb, z);
    if (label) silk(kit, g, pinLabel(comp, p.terminal), 6.2, 1.55, px, 0, z + (z >= 0 ? -3.5 : 3.5));
  });
  return { terminals };
}
/**
 * The module header. On a breadboard (`ctx.seat.pins`, from the model's placement, in header order: documented power pins, then the firmware signals) the pins point down
 * into the holes. Off a breadboard: labelled signal pins first (registry order), then the further supply/ground pins a person would see on this kind of module, drawn grey;
 * those the documented wiring names (`ctx.extraTerminals`, e.g. ['VCC', 'GND']) become terminals so a documented net can end on them.
 */
function moduleHeader(kit, g, comp, extraGrey, x, z, label = true, ctx = {}) {
  if (ctx.seat?.pins?.length) return seatedHeader(kit, g, comp, ctx.seat.pins, x, z, label);
  const sigs = comp.rows; const extra = (ctx.extraTerminals || []).slice(0, Math.max(extraGrey, 0) || (ctx.extraTerminals || []).length);
  const n = sigs.length + Math.max(extraGrey, extra.length);
  const tips = header(kit, g, n, x, z);
  const terminals = {};
  sigs.forEach((r, i) => {
    terminals[r.pin_name] = tips[i].clone();
    if (label) silk(kit, g, r.signal.replace(/\s.*$/, '').slice(0, 7), 6.2, 1.55, tips[i].x, 0, z + (z >= 0 ? -3.5 : 3.5));
  });
  // the pins this file knows nothing about are grey caps, so a person can see they exist and are not recorded
  for (let i = sigs.length; i < n; i += 1) {
    box(kit, g, 0.9, 0.5, 0.9, kit.lib.padGrey, tips[i].x, tips[i].y - 0.1, tips[i].z);
    const name = extra[i - sigs.length];
    if (name) { terminals[name] = tips[i].clone(); if (label) silk(kit, g, termKey(name), 6.2, 1.55, tips[i].x, 0, z + (z >= 0 ? -3.5 : 3.5)); }
  }
  return { terminals };
}
/** A 5 mm pitch screw terminal block (KF301 style): two-level body, slotted screw heads, wire entries on the outward face. */
function terminalBlock(kit, g, n, mat, x, z, facing = -1) {
  const w = n * 5.0;
  rb(kit, g, w, 7.4, 7.8, mat, x, 0, z, 0.35);
  rb(kit, g, w, 2.6, 6.4, mat, x, 7.2, z, 0.35);
  const entries = [];
  for (let i = 0; i < n; i += 1) {
    const sx = x + (i - (n - 1) / 2) * 5.0;
    entries.push(new Vector3(sx, 3.9, z + facing * 4.0));                                            // where a wire enters (the cable end is drawn here)
    cyl(kit, g, 2.15, 0.12, kit.lib.hole, sx, 9.78, z, 24);
    cyl(kit, g, 1.75, 0.9, kit.lib.steel, sx, 9.2, z, 24);
    box(kit, g, 3.0, 0.3, 0.55, kit.lib.hole, sx, 10.05, z); box(kit, g, 0.55, 0.3, 3.0, kit.lib.hole, sx, 10.05, z);
    box(kit, g, 3.7, 3.4, 0.4, kit.lib.hole, sx, 2.2, z + facing * 3.75);
    box(kit, g, 3.4, 0.5, 0.3, kit.lib.tin, sx, 2.0, z + facing * 3.6);
    put(g, new CylinderGeometry(0.4, 0.4, 3.2, 8), kit.m(kit.lib.tin), sx - 1.25, -1.0, z + 1.2);
    put(g, new CylinderGeometry(0.4, 0.4, 3.2, 8), kit.m(kit.lib.tin), sx + 1.25, -1.0, z - 1.2);
  }
  return entries;
}
/** A comb heat sink extruded from one fin profile: base plate and fins, brushed aluminium. */
function heatsink(kit, g, { w, d, baseH = 2.4, finH = 11, fins = 9, finW = 1.2, x = 0, y = 0, z = 0 }) {
  const H = baseH + finH; const pitch = (w - finW) / (fins - 1);
  const s = new Shape();
  s.moveTo(-w / 2, 0); s.lineTo(w / 2, 0); s.lineTo(w / 2, H);
  for (let i = fins - 1; i >= 0; i -= 1) {
    const xl = -w / 2 + i * pitch;
    s.lineTo(xl, H);
    if (i > 0) { s.lineTo(xl, baseH); s.lineTo(xl - (pitch - finW), baseH); s.lineTo(xl - (pitch - finW), H); }
  }
  s.lineTo(-w / 2, 0);
  const geo = new ExtrudeGeometry(s, { depth: d, bevelEnabled: true, bevelThickness: 0.12, bevelSize: 0.12, bevelSegments: 1 }); geo.translate(0, 0, -d / 2);
  put(g, geo, kit.m(kit.lib.alu), x, y, z);
}
/** USB-C receptacle: stamped steel shell (a real hollow tube), black tongue inside, closed back, solder legs. The opening faces -x at x = x0. */
function usbC(kit, g, x0, z, y0 = 0.1) {
  const s = traceRR(new Shape(), 8.94, 3.26, 1.5); const h = traceRR(new Path(), 8.2, 2.5, 1.05); s.holes.push(h);
  const geo = new ExtrudeGeometry(s, { depth: 7.3, bevelEnabled: false, curveSegments: 14 }); geo.rotateY(PI / 2); geo.translate(x0, y0 + 1.63, 0);
  put(g, geo, kit.m(kit.lib.steel), 0, 0, z);
  box(kit, g, 0.6, 2.6, 8.0, kit.lib.plasticBlack, x0 + 6.7, y0 + 0.3, z);
  rb(kit, g, 6.4, 0.7, 6.9, kit.lib.plasticBlack, x0 + 3.7, y0 + 1.28, z, 0.1);
  box(kit, g, 5.4, 0.06, 0.4, kit.lib.gold, x0 + 3.9, y0 + 1.99, z - 2.2); box(kit, g, 5.4, 0.06, 0.4, kit.lib.gold, x0 + 3.9, y0 + 1.99, z + 2.2);
  [[x0 + 1.2, -4.2], [x0 + 1.2, 4.2], [x0 + 5.4, -4.2], [x0 + 5.4, 4.2]].forEach(([lx, lz]) => box(kit, g, 1.0, 0.5, 0.7, kit.lib.tin, lx, -0.4, z + lz));
}
/** A tactile switch: stamped frame, black body, round cap. */
function tact(kit, g, x, z) {
  rb(kit, g, 4.0, 1.5, 3.4, kit.lib.plasticBlack, x, 0.08, z, 0.2);
  box(kit, g, 3.6, 0.35, 3.0, kit.lib.steel, x, 1.5, z);
  cyl(kit, g, 0.95, 0.9, kit.lib.plasticWhite, x, 1.85, z, 20);
  box(kit, g, 0.6, 0.4, 0.9, kit.lib.tin, x - 2.2, 0, z - 1.0); box(kit, g, 0.6, 0.4, 0.9, kit.lib.tin, x + 2.2, 0, z + 1.0);
}

// ------------------------------------------------------------------------------------------------------------------------------ the ESP32-S3 board
const BOARD = { w: ESP_BOARD.w, d: ESP_BOARD.d };

/**
 * The ESP32-S3 development board (ILLUSTRATIVE: the real board model is not verified, and the bench draws it larger than the modules). Pads are in LOGICAL order on two rows because
 * the registry refuses to draw a header order it cannot verify; every pad number and state comes from `pads`.
 * Returns the group, pad anchor points (the top of each gold pin) and the pickable instanced meshes.
 */
export function buildEsp32(kit, comp, pads) {
  const g = new Group();
  pcb(kit, g, BOARD.w, BOARD.d, '#15181d', { r: 1.8, t: 1.6 });
  // module: metal shield, module PCB and the meandered antenna at the +x end
  rb(kit, g, 26, 0.8, 18, kit.lib.plasticBlack, 22.2, 0, 0, 0.2);
  rb(kit, g, 16.6, 2.4, 16.4, kit.lib.steel, 17.2, 0.8, 0, 0.35);
  box(kit, g, 15.0, 0.06, 0.18, kit.lib.steelDark, 17.2, 3.2, -4.6); box(kit, g, 15.0, 0.06, 0.18, kit.lib.steelDark, 17.2, 3.2, 4.6);
  silk(kit, g, 'ESP32-S3', 12.5, 3.1, 17.4, 3.2, 0.2);
  // the module's antenna end: a generic meander of copper trace (an approximation of the common module form, not a recorded layout), as real geometry in the shared copper-finish material
  for (let i = 0; i < 5; i += 1) { const x = 28.6 + i * 1.5; box(kit, g, 0.7, 0.07, 12.6, kit.lib.antenna, x, 0.8, 0); box(kit, g, 0.8, 0.07, 0.7, kit.lib.antenna, x + 0.75, 0.8, i % 2 ? 6.0 : -6.0); }
  box(kit, g, 0.7, 0.07, 0.7, kit.lib.antenna, 27.8, 0.8, -6.0);
  for (let i = 0; i < 10; i += 1) { const x = 11.2 + i * 1.5; box(kit, g, 0.8, 0.05, 0.7, kit.lib.gold, x, 0.8, -8.65); box(kit, g, 0.8, 0.05, 0.7, kit.lib.gold, x, 0.8, 8.65); }   // edge castellations of the module
  rb(kit, g, 1.6, 0.7, 1.6, kit.lib.plasticWhite, -2.0, 0.0, -9.4, 0.2);                                    // a status lamp (unlit: nothing is reported)
  // USB-C connectors, buttons, regulator, bridge chip, passives, status LEDs (-x end)
  usbC(kit, g, -36.4, -6.4); usbC(kit, g, -36.4, 6.4);
  tact(kit, g, -23.6, -5.2); tact(kit, g, -23.6, 5.2);
  silk(kit, g, 'BOOT', 5.2, 1.4, -23.6, 0, -8.2); silk(kit, g, 'RST', 4.2, 1.4, -23.6, 0, 8.2);
  chip(kit, g, { x: -15.4, z: 0, w: 5.0, d: 5.0, h: 0.9, leads: 'qfn', pitch: 0.65 });
  chip(kit, g, { x: -8.6, z: 5.4, w: 6.4, d: 3.4, h: 1.5, leads: 'gull', pitch: 1.9 });
  box(kit, g, 3.2, 0.5, 2.2, kit.lib.tin, -8.6, 0.0, 8.2);
  [[-27.5, 0.4], [-27.5, -0.9], [-12.0, -4.2], [-12.0, 4.2], [-17.4, 4.2], [-17.4, -4.2], [-5.0, -4.6]].forEach(([x, z], i) => smd(kit, g, x, z, { kind: i % 3 === 0 ? 'cap' : 'res', size: 1.6 }));
  [['#d3202a', -4.3], ['#2a9d4a', -2.2]].forEach(([hex, x]) => { const m = new MeshStandardMaterial({ color: hex, roughness: 0.35, metalness: 0 }); kit.mats.push(m); rb(kit, g, 1.6, 0.6, 0.9, m, x, 0.08, 0.2, 0.2); });

  // header pads: black housing strips on both long edges, gold pins and a colour cap per pad (instanced: one draw call, picked by instance)
  const rowZ = [-BOARD.d / 2 + 2.3, BOARD.d / 2 - 2.3];
  const cols = Math.max(1, ...pads.map((p) => p.col + 1));
  const x0 = -6.0 - ((cols - 1) * 2.54) / 2;
  rowZ.forEach((z) => rb(kit, g, cols * 2.54, 2.5, 2.54, kit.lib.plasticBlack, x0 + ((cols - 1) * 2.54) / 2, 0, z, 0.22));
  const pinGeo = new BoxGeometry(0.64, 9.6, 0.64);
  const pinMesh = new InstancedMesh(pinGeo, kit.m(kit.lib.gold), pads.length);
  const capMesh = new InstancedMesh(new BoxGeometry(1.7, 1.2, 1.7), kit.m(new MeshStandardMaterial({ color: '#ffffff', roughness: 0.45, metalness: 0.1 })), pads.length);
  const anchors = [];
  const mtx = new Matrix4();
  pads.forEach((p, i) => {
    const x = x0 + p.col * 2.54; const z = rowZ[p.row];
    mtx.makeTranslation(x, 9.6 / 2 - 3, z); pinMesh.setMatrixAt(i, mtx);
    mtx.makeTranslation(x, 9.6 - 3 + 0.6, z); capMesh.setMatrixAt(i, mtx);
    anchors.push(new Vector3(x, 9.6 - 3 + 1.2, z));
    silk(kit, g, String(p.gpio), 3.6, 1.4, x, 0, z + (p.row === 0 ? 3.3 : -3.3));      // the GPIO number printed beside the pad (from the data, not a table)
  });
  pinMesh.castShadow = true; capMesh.castShadow = true;
  pinMesh.instanceMatrix.needsUpdate = true; capMesh.instanceMatrix.needsUpdate = true;
  g.add(pinMesh, capMesh);
  silk(kit, g, 'logical pad order', 24, 3.4, x0 + ((cols - 1) * 2.54) / 2, 0, 0);
  // the documented supply pins (3V3, GND: named by the docs' power architecture, NOT in the firmware pin table). Like the GPIO pads they are in logical position, one
  // pitch beyond the last pad of each row, with a red / black cap, so a documented power jumper has a pin to start from.
  const terminals = {};
  const power = [['3V3', 0, NET_HEX.power], ['GND', 1, '#2a2c31']];
  power.forEach(([name, row, hex]) => {
    const x = x0 + (cols + 0.6) * 2.54; const z = rowZ[row];
    rb(kit, g, 2.54, 2.5, 2.54, kit.lib.plasticBlack, x, 0, z, 0.22);
    box(kit, g, 0.64, 9.6, 0.64, kit.lib.gold, x, -3, z);
    const capMat = new MeshStandardMaterial({ color: hex, roughness: 0.45, metalness: 0.1 }); kit.mats.push(capMat);
    put(g, new BoxGeometry(1.7, 1.2, 1.7).translate(0, 0.6, 0), capMat, x, 9.6 - 3, z);
    terminals[name] = new Vector3(x, 9.6 - 3 + 1.2, z);
    silk(kit, g, name, 3.6, 1.4, x, 0, z + (row === 0 ? 3.3 : -3.3));
  });
  bake(g, kit);
  return { group: g, anchors, pinMesh, capMesh, terminals, size: { w: BOARD.w, d: BOARD.d, h: 12 } };
}

// ------------------------------------------------------------------------------------------------------------------------------ sensors and modules
/** The A3144 breakout on a breadboard: a narrower board (it must fit its 12-column slot) with the header near the middle. */
function a3144Seated(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 26, 13, '#1d4fa8', { r: 1.0, holes: [[10.6, -3.6 * F, 1.2]] });
  const h = moduleHeader(kit, g, comp, 2, -2, 4.2 * F, false, ctx);
  const d = new Shape(); d.moveTo(-2.25, -0.2); d.lineTo(2.25, -0.2); d.lineTo(2.25, 1.0); d.absarc(0, 1.0, 2.25, 0, PI, false); d.lineTo(-2.25, -0.2);
  const sensor = new ExtrudeGeometry(d, { depth: 4.3, bevelEnabled: false, curveSegments: 16 }); sensor.rotateX(-PI / 2); sensor.translate(0, 2.2, 0);
  put(g, sensor, kit.m(kit.lib.ic), 5.2, 0, -0.6 * F);
  [-1.27, 0, 1.27].forEach((dx) => { box(kit, g, 0.5, 2.4, 0.45, kit.lib.tin, 5.2 + dx, 0, -1.6 * F); });
  silkV(kit, g, 'A3144', 3.8, 1.1, 5.2, 4.3, -0.6 * F + 0.23);
  chip(kit, g, { x: 9.6, z: 2.6 * F, w: 2.9, d: 1.6, h: 1.0, leads: 'gull', pitch: 0.95 });
  smd(kit, g, 8.6, -1.6 * F, { kind: 'res', size: 2.0 }); smd(kit, g, 11.0, 4.0 * F, { kind: 'cap', size: 2.0, rot: PI / 2 });
  rb(kit, g, 1.6, 0.6, 0.9, kit.lib.rubberRed, -9.6, 0.08, -2.4 * F, 0.2);
  silk(kit, g, 'A3144', 9, 2.0, -6.5, 0, -1.2 * F);
  return { group: g, terminals: h.terminals };
}

function a3144(kit, comp, ctx) {
  if (ctx?.seat?.pins?.length) return a3144Seated(kit, comp, ctx);
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 32, 13, '#1d4fa8', { r: 1.0, holes: [[12.4, -3.6, 1.35]] });
  const h = moduleHeader(kit, g, comp, 2, -8.5, 4.2 * F, false, ctx);
  // the Hall sensor: a TO-92 package (flat face towards the viewer, rounded back) on three bent leads
  const d = new Shape(); d.moveTo(-2.25, -0.2); d.lineTo(2.25, -0.2); d.lineTo(2.25, 1.0); d.absarc(0, 1.0, 2.25, 0, PI, false); d.lineTo(-2.25, -0.2);
  const sensor = new ExtrudeGeometry(d, { depth: 4.3, bevelEnabled: false, curveSegments: 16 }); sensor.rotateX(-PI / 2); sensor.translate(0, 2.2, 0);
  put(g, sensor, kit.m(kit.lib.ic), 5.8, 0, 0);
  [-1.27, 0, 1.27].forEach((dx) => { box(kit, g, 0.5, 2.4, 0.45, kit.lib.tin, 5.8 + dx, 0, -1.0); });
  silkV(kit, g, 'A3144', 3.8, 1.1, 5.8, 4.3, 0.23);
  chip(kit, g, { x: 11.6, z: 2.6, w: 2.9, d: 1.6, h: 1.0, leads: 'gull', pitch: 0.95 });
  smd(kit, g, 11.0, -1.4, { kind: 'res', size: 2.0 }); smd(kit, g, 14.0, 4.0, { kind: 'cap', size: 2.0 });
  rb(kit, g, 1.6, 0.6, 0.9, kit.lib.rubberRed, 14.0, 0.08, -1.4, 0.2);
  silk(kit, g, 'A3144', 11, 2.2, -1.5, 0, -3.8);
  return { group: g, terminals: h.terminals };
}

function ina219(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 25.5, 22.5, '#4a2c86', { r: 1.4, holes: corners(25.5, 22.5, 2.3, 1.1) });
  const vin = terminalBlock(kit, g, 2, kit.lib.plasticBlue, 0, -7.2 * F, -F);
  silk(kit, g, 'VIN+ VIN-', 9, 1.5, 0, 0, -2.0 * F);
  chip(kit, g, { x: 4.6, z: 2.2, w: 3.0, d: 3.0, h: 1.1, leads: 'gull', pitch: 0.65, mark: 'INA219', markW: 2.6 });
  rb(kit, g, 6.3, 0.9, 3.2, kit.lib.ic, -5.6, 0.1, 2.6, 0.15); box(kit, g, 1.4, 1.0, 3.3, kit.lib.tin, -8.6, 0.08, 2.6); box(kit, g, 1.4, 1.0, 3.3, kit.lib.tin, -2.6, 0.08, 2.6);
  silk(kit, g, 'R100', 3.6, 1.0, -5.6, 1.05, 2.6);
  smd(kit, g, 0.6, 5.4, { kind: 'cap', size: 1.8 }); smd(kit, g, 8.8, 5.0, { kind: 'res', size: 1.8, rot: PI / 2 });
  const h = moduleHeader(kit, g, comp, 4, 0, 9.0 * F, true, ctx);
  silk(kit, g, 'INA219', 9, 2.0, 0, 0, 0.2);
  // the screw terminal is the motor-power side (VIN+ left, VIN− right, as printed): heavy cables end here, never on the breadboard
  return { group: g, terminals: { ...h.terminals, 'VIN+': vin[0], 'VIN-': vin[1] } };
}

/**
 * DS18B20 on a breadboard: its three insulated cores (red supply, black ground, yellow data, the colours the probe ships with) drop into the holes of the placement; the
 * jacket leaves the board over its edge and the steel probe lies on the bench beyond it. `seat.edge`: distance from the pin row to the board edge on the probe's side,
 * `seat.drop`: breadboard height (the bench is that far below the board surface).
 */
function ds18b20Seated(kit, comp, ctx) {
  const g = new Group(); const pins = ctx.seat.pins; const P = 2.54; const S = ctx.facing === -1 ? 1 : -1;      // S: the side the probe lies on (-z unless told otherwise)
  const yb = -SEAT.lift; const edge = ctx.seat.edge ?? 14; const drop = ctx.seat.drop ?? 8.5;
  const n = pins.length; const xm = 0; const terminals = {};
  const coreKey = (p) => (p.kind === 'power' ? 'rubberRed' : p.kind === 'ground' ? 'rubberBlack' : 'rubberYellow');
  const zJ = S * (edge + 4);                                         // where the cores gather into the jacket: just beyond the board edge
  pins.forEach((p, i) => {
    const x = (i - (n - 1) / 2) * P;
    const c = new CatmullRomCurve3([new Vector3(x, yb + 0.6, 0), new Vector3(x, yb + 3.2, S * 0.6), new Vector3(x * 0.7, yb + 4.2, S * edge * 0.45), new Vector3(xm + (i - 1) * 0.9, yb + 3.0, zJ)]);
    put(g, new TubeGeometry(c, 18, 0.62, 8, false), kit.m(kit.lib[coreKey(p)]));
    put(g, new CylinderGeometry(0.34, 0.34, 3.2, 8), kit.m(kit.lib.tin), x, yb - 1.0, 0);       // the bare, tinned tip in the hole
    terminals[p.terminal] = new Vector3(x, yb, 0);
  });
  const by = yb - drop + 3.0;                                        // probe axis height on the bench
  const jacket = new CatmullRomCurve3([new Vector3(xm, yb + 3.0, zJ), new Vector3(xm, yb + 2.2, zJ + S * 6), new Vector3(xm + 3, by + 0.4, zJ + S * 16), new Vector3(xm + 1, by, zJ + S * 28)]);
  put(g, new TubeGeometry(jacket, 32, 1.15, 10, false), kit.m(kit.lib.rubberBlack));
  // boot, crimp ring and the stainless probe, lying along z away from the board
  const z0 = zJ + S * 28;
  put(g, new CylinderGeometry(3.45, 3.0, 8.4, 28).rotateX(PI / 2), kit.m(kit.lib.rubberBlack), xm + 1, by, z0 + S * 4.2);
  put(g, new TorusGeometry(3.05, 0.35, 8, 36), kit.m(kit.lib.steelDark), xm + 1, by, z0 + S * 8.6);
  const pts = [new Vector2(0, 0), new Vector2(2.7, 0), new Vector2(3.0, 0.4), new Vector2(3.0, 42), new Vector2(2.7, 44.2), new Vector2(1.9, 45.4), new Vector2(0, 46)];
  const probe = new LatheGeometry(pts, 40); probe.rotateX(S * PI / 2);
  put(g, probe, kit.m(kit.lib.steel), xm + 1, by, z0 + S * 8.4);
  return { group: g, terminals };
}

function ds18b20(kit, comp, ctx) {
  if (ctx?.seat?.pins?.length) return ds18b20Seated(kit, comp, ctx);
  const g = new Group();
  // stainless probe: a closed tube with a domed tip, a crimp ring and a black heat-shrink boot
  const pts = [new Vector2(0, 0), new Vector2(2.7, 0), new Vector2(3.0, 0.4), new Vector2(3.0, 42), new Vector2(2.7, 44.2), new Vector2(1.9, 45.4), new Vector2(0, 46)];
  const probe = new LatheGeometry(pts, 40); probe.rotateZ(-PI / 2); probe.translate(-24, 3.0, 0);
  put(g, probe, kit.m(kit.lib.steel));
  put(g, new TorusGeometry(3.05, 0.35, 8, 36).rotateY(PI / 2), kit.m(kit.lib.steelDark), -24.8, 3.0, 0);
  put(g, new CylinderGeometry(3.45, 3.0, 8.4, 28).rotateZ(PI / 2), kit.m(kit.lib.rubberBlack), -27.5, 3.0, 0);
  // cable: a gently curved black jacket ending in three insulated cores with bare, tinned tips (the signal core is the terminal)
  const jacket = new CatmullRomCurve3([new Vector3(-30, 3.0, 0), new Vector3(-39, 2.4, 2.6), new Vector3(-48, 1.6, -2.2), new Vector3(-56, 1.2, 0.8)]);
  put(g, new TubeGeometry(jacket, 40, 1.15, 10, false), kit.m(kit.lib.rubberBlack));
  const cores = [['rubberRed', -2.4, -63.5], ['rubberYellow', 0.9, -64.5], ['rubberBlack', 3.4, -63.0]];
  const terminals = {};
  cores.forEach(([key, z, xEnd], i) => {
    const c = new CatmullRomCurve3([new Vector3(-56, 1.2, 0.8), new Vector3((-56 + xEnd) / 2, 0.9, (0.8 + z) / 2), new Vector3(xEnd + 3.2, 0.7, z)]);
    put(g, new TubeGeometry(c, 14, 0.62, 8, false), kit.m(kit.lib[key]));
    put(g, new CylinderGeometry(0.34, 0.34, 3.0, 8).rotateZ(PI / 2), kit.m(kit.lib.tin), xEnd + 1.7, 0.7, z);
    if (i === 1 && comp.rows[0]) terminals[comp.rows[0].pin_name] = new Vector3(xEnd + 0.2, 1.4, z);
  });
  comp.rows.slice(1).forEach((r) => { terminals[r.pin_name] = new Vector3(-64, 1.4, 0.9); });
  silkV(kit, g, 'DS18B20', 15, 2.6, -2.0, 3.0, 3.06);
  return { group: g, terminals, floatY: -1.6 };
}

function adxl345(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 20.5, 16, '#5a3a9c', { r: 1.0, holes: [[-7.8, -5.6, 1.0], [7.8, -5.6, 1.0]] });
  chip(kit, g, { x: 2.6, z: -2.2, w: 3.0, d: 5.0, h: 1.0, leads: 'none' });
  silk(kit, g, 'ADXL345', 9, 1.6, 2.6, 0, 1.0);
  chip(kit, g, { x: -5.2, z: -2.2, w: 2.9, d: 1.6, h: 1.0, leads: 'gull', pitch: 0.95 });
  smd(kit, g, -2.4, -5.2, { kind: 'cap', size: 1.6 }); smd(kit, g, -2.4, -3.2, { kind: 'cap', size: 1.6 }); smd(kit, g, 7.0, -4.8, { kind: 'res', size: 1.6, rot: PI / 2 });
  chip(kit, g, { x: 6.4, z: 0.6, w: 2.9, d: 2.6, h: 1.1, leads: 'gull', pitch: 1.9 });                      // small three-lead regulator package (SOT-23 form)
  silk(kit, g, 'X→  Y↑', 8, 1.6, -3.0, 0, 1.8);
  const h = moduleHeader(kit, g, comp, 6, 0, 6.2 * F, true, ctx);
  return { group: g, terminals: h.terminals };
}

function inmp441(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 15, 14.5, '#3a2866', { r: 3.4, holes: [[-5.2, -4.4, 0.95], [5.2, -4.4, 0.95]] });
  rb(kit, g, 4.7, 1.2, 3.8, kit.lib.steel, 0, 0.1, -2.4, 0.3);                              // MEMS microphone can
  cyl(kit, g, 0.55, 0.05, kit.lib.hole, 0, 1.33, -2.4, 16);                                    // acoustic port
  chip(kit, g, { x: -4.4, z: 0.6, w: 2.4, d: 2.4, h: 0.9, leads: 'gull', pitch: 0.65 });
  smd(kit, g, 4.4, 0.6, { kind: 'cap', size: 1.6 });
  const h = moduleHeader(kit, g, comp, 3, 0, 5.2 * F, true, ctx);
  silk(kit, g, 'INMP441', 9, 1.8, 0, 0, 1.4);
  return { group: g, terminals: h.terminals };
}

function rc522(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  const W = ctx?.seat?.pins?.length ? 36 : 40;                     // on a breadboard it must fit its 15-column slot (38.1 mm)
  pcb(kit, g, W, 60, '#1b4ea8', { r: 2.0, holes: corners(W, 60, 2.8, 1.6) });
  // the printed antenna loop is the visible feature of this module form: a rectangular copper spiral of four turns (generic shape; the real trace layout is not recorded)
  const ant = [[-15, -19]]; { let x = -15, z = -19, w = 30, d = 26; const st = 3.6; for (let t = 0; t < 4; t += 1) { x += w; ant.push([x, z]); z += d; ant.push([x, z]); x -= w - st; ant.push([x, z]); z -= d - st; ant.push([x, z]); w -= 2 * st; d -= 2 * st; } }
  for (let i = 1; i < ant.length; i += 1) {
    const [x0, z0] = ant[i - 1], [x1, z1] = ant[i]; const th = 0.9;
    if (Math.abs(x1 - x0) < 1e-6 && Math.abs(z1 - z0) < 1e-6) continue;
    box(kit, g, Math.abs(x1 - x0) + th, 0.1, Math.abs(z1 - z0) + th, kit.lib.antenna, (x0 + x1) / 2, 0, (z0 + z1) / 2 - 0.0);
  }
  chip(kit, g, { x: -7.6, z: 18.4, w: 5.0, d: 5.0, h: 0.9, leads: 'qfn', pitch: 0.5, mark: 'MFRC522', markW: 4.4 });
  rb(kit, g, 3.2, 0.8, 2.5, kit.lib.steel, 6.0, 0.1, 18.4, 0.2);                             // crystal
  [[-1.2, 18.4], [-1.2, 20.6], [11.0, 18.0], [11.0, 20.4], [-13.5, 17.0]].forEach(([x, z], i) => smd(kit, g, x, z, { kind: i % 2 ? 'cap' : 'res', size: 1.6 }));
  rb(kit, g, 6, 3.6, 3.4, kit.lib.plasticBlack, 14.0, 0.1, 21.8, 0.2);                       // inductor block
  const h = moduleHeader(kit, g, comp, 3, 0, 26.4 * F, true, ctx);
  silk(kit, g, 'RC522', 12, 3, 0, 0, 13.4);
  return { group: g, terminals: h.terminals };
}

function bts7960(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 50, 50, '#8f1f26', { r: 2.0, holes: corners(50, 50, 2.6, 1.6) });   // red solder mask: one common form of this module (illustrative)
  heatsink(kit, g, { w: 17, d: 19, fins: 8, finH: 12, x: -11.5, z: -3.5 });
  heatsink(kit, g, { w: 17, d: 19, fins: 8, finH: 12, x: 11.5, z: -3.5 });
  // the two half-bridge power ICs stand under the sinks: black bodies with a bent tinned lead row and a metal tab (illustrative; no designators)
  [-11.5, 11.5].forEach((x) => { rb(kit, g, 7.6, 4.2, 5.4, kit.lib.ic, x, 0.1, 9.4, 0.3); box(kit, g, 5.6, 0.35, 1.8, kit.lib.tin, x, 4.3, 9.4); for (let i = 0; i < 5; i += 1) box(kit, g, 0.6, 0.3, 1.4, kit.lib.tin, x + (i - 2) * 1.5, 0.0, 12.6); });
  chip(kit, g, { x: 0, z: 9.4, w: 4.9, d: 3.9, h: 1.4, leads: 'gull', pitch: 1.27 });
  chip(kit, g, { x: 0, z: 13.4, w: 2.9, d: 1.6, h: 1.0, leads: 'gull', pitch: 0.95 });
  [-6.4, -4.6, 4.6, 6.4].forEach((x, i) => smd(kit, g, x, 12.6 + (i % 2) * 0.0, { kind: i % 2 ? 'cap' : 'res', size: 1.8, rot: PI / 2 }));
  elec(kit, g, 4.2, 10, -15.5, 16.4); elec(kit, g, 4.2, 10, 15.5, 16.4);
  const bIn = terminalBlock(kit, g, 2, kit.lib.plasticGreen, -13, -20.4 * F, -F);
  const mOut = terminalBlock(kit, g, 2, kit.lib.plasticGreen, 13, -20.4 * F, -F);
  silk(kit, g, 'B+  B−', 9, 1.8, -13, 0, -14.0 * F); silk(kit, g, 'M+  M−', 9, 1.8, 13, 0, -14.0 * F);
  const h = moduleHeader(kit, g, comp, 4, 0, 22.4 * F, true, ctx);
  silk(kit, g, 'BTS7960', 12, 2.4, 0, 0, 13.8);
  return { group: g, terminals: { ...h.terminals, 'B+': bIn[0], 'B-': bIn[1], 'M+': mOut[0], 'M-': mOut[1] } };
}

function sh1106(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 36, 34, '#173f94', { r: 1.6, holes: corners(36, 34, 2.1, 1.2) });
  // the OLED panel: black frame, glossy glass (the firmware reports nothing shown, so the panel is dark), and the flex cable folding down to the board
  rb(kit, g, 31.4, 1.5, 18.6, kit.lib.plasticBlack, 0, 0, -2.6, 0.3);
  rb(kit, g, 30.0, 0.45, 17.2, kit.lib.glass, 0, 1.5, -2.6, 0.2);
  box(kit, g, 26.4, 0.04, 13.4, kit.lib.hole, 0, 1.94, -2.6);
  box(kit, g, 12, 0.18, 4.2, kit.lib.flex, 0, 1.0, 7.4);
  put(g, new CylinderGeometry(0.9, 0.9, 12, 14, 1, false, 0, PI).rotateZ(PI / 2).rotateY(-PI / 2), kit.m(kit.lib.flex), 0, 1.0, 6.4);                  // the flex tail folds over the panel edge
  box(kit, g, 26.6, 0.06, 13.6, kit.lib.plasticBlack, 0, 1.92, -2.6);                                                                                  // bezel step around the active area
  for (let i = 0; i < 8; i += 1) box(kit, g, 0.7, 0.05, 1.2, kit.lib.gold, (i - 3.5) * 1.3, 1.2, 8.8);
  chip(kit, g, { x: -10.5, z: 9.6, w: 3.6, d: 2.2, h: 0.9, leads: 'gull', pitch: 0.8 });
  smd(kit, g, 9.5, 9.6, { kind: 'cap', size: 1.6 }); smd(kit, g, 12.0, 9.6, { kind: 'cap', size: 1.6 });
  const h = moduleHeader(kit, g, comp, 2, 0, 13.8 * F, true, ctx);
  return { group: g, terminals: h.terminals };
}

function leds(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  const n = Math.max(comp.rows.length, 1);
  const pitch = ctx?.seat?.pins?.length ? 6.6 : 9;                 // on a breadboard the LEDs sit closer so the board fits its 15-column slot (38.1 mm)
  const w = n * pitch + (pitch === 9 ? 8 : 4);
  pcb(kit, g, w, 20, '#1d6a43', { r: 1.4, holes: [[-w / 2 + 2.2, -7.6 * F, 1.0], [w / 2 - 2.2, -7.6 * F, 1.0]] });
  const hexes = ['#35d27c', '#f2a62d', '#3b82f6', '#ef4444', '#eceff3'];
  const ledMats = [];
  comp.rows.forEach((r, i) => {
    const x = (i - (n - 1) / 2) * pitch;
    ledMats.push(led5(kit, g, hexes[i % hexes.length], x, -3.4 * F));
    smd(kit, g, x, 3.4 * F, { kind: 'res', size: 1.8, rot: PI / 2 });
    silk(kit, g, `LED${i + 1}`, 6.4, 1.7, x, 0, 1.0 * F);
  });
  const lit = ctx?.ledStates || {};
  ledMats.forEach((m, i) => { m.emissiveIntensity = lit[i] === 1 ? 2.2 : 0; });
  const h = moduleHeader(kit, g, comp, 0, 0, 8.0 * F, true, ctx);
  return { group: g, terminals: h.terminals, ledMats };
}

/** The buzzer on a breadboard: the can stands on the board over its pins, whose straight leads go into the holes. */
function buzzerSeated(kit, comp, ctx) {
  const g = new Group(); const pins = ctx.seat.pins; const P = 2.54; const yb = -SEAT.lift; const n = pins.length;
  cyl(kit, g, 6.0, 9.4, kit.lib.plasticBlack, 0, yb + 0.6, 0, 44);
  taper(kit, g, 6.0, 5.6, 0.4, kit.lib.plasticBlack, 0, yb + 10.0, 0, 44);
  cyl(kit, g, 1.15, 0.12, kit.lib.hole, 0, yb + 10.38, 0, 20);
  cyl(kit, g, 3.4, 0.05, kit.lib.rubberBlack, 0, yb + 10.38, 0, 36);
  silk(kit, g, '+', 2.6, 2.6, 3.8, yb + 10.4, -3.6);
  const terminals = {};
  pins.forEach((p, i) => {
    const x = (i - (n - 1) / 2) * P;
    box(kit, g, 0.6, 6.6, 0.6, kit.lib.gold, x, yb - 6.0, 0);
    terminals[p.terminal] = new Vector3(x, yb, 0);
  });
  return { group: g, terminals };
}

function buzzer(kit, comp, ctx) {
  if (ctx?.seat?.pins?.length) return buzzerSeated(kit, comp, ctx);
  const g = new Group();
  cyl(kit, g, 6.0, 9.4, kit.lib.plasticBlack, 0, 0, 0, 44);
  taper(kit, g, 6.0, 5.6, 0.4, kit.lib.plasticBlack, 0, 9.4, 0, 44);
  cyl(kit, g, 1.15, 0.12, kit.lib.hole, 0, 9.78, 0, 20);
  cyl(kit, g, 3.4, 0.05, kit.lib.rubberBlack, 0, 9.78, 0, 36);
  silk(kit, g, '+', 2.6, 2.6, 3.8, 9.8, -3.6);
  // two bent leads leave the base; the "+" lead is the terminal
  box(kit, g, 7.4, 0.5, 0.6, kit.lib.gold, -3.4, 0.9, -3.8); box(kit, g, 7.4, 0.5, 0.6, kit.lib.gold, -3.4, 0.9, 3.8);
  const terminals = {};
  comp.rows.forEach((r) => { terminals[r.pin_name] = new Vector3(-7.4, 1.4, -3.8); });
  return { group: g, terminals, floatY: -1.6 };
}

function motor(kit) {
  const g = new Group();
  const R = 21;
  const body = new CylinderGeometry(R, R, 62, 64).rotateZ(PI / 2); put(g, body, kit.m(kit.lib.steel), 0, R, 0);
  [-30.2, 30.2].forEach((x) => put(g, new TorusGeometry(R, 0.75, 8, 64).rotateY(PI / 2), kit.m(kit.lib.steelDark), x, R, 0));      // rolled beads at both can ends
  // drive-end cap: die-cast aluminium disc with a bearing boss, two mounting holes and a stainless shaft with a flat
  put(g, new CylinderGeometry(R + 0.4, R + 0.4, 4, 64).rotateZ(PI / 2), kit.m(kit.lib.alu), 33, R, 0);
  put(g, new CylinderGeometry(6.2, 6.2, 3.2, 40).rotateZ(PI / 2), kit.m(kit.lib.steelDark), 36.6, R, 0);
  put(g, new CylinderGeometry(4.0, 4.0, 1.2, 32).rotateZ(PI / 2), kit.m(kit.lib.hole), 37.5, R, 0);
  const shaft = new LatheGeometry([new Vector2(0, 0), new Vector2(2.3, 0), new Vector2(2.5, 0.3), new Vector2(2.5, 21.2), new Vector2(2.1, 22), new Vector2(0, 22)], 28); shaft.rotateZ(-PI / 2);
  put(g, shaft, kit.m(kit.lib.steel), 35.6, R, 0);
  box(kit, g, 14, 0.4, 3.2, kit.lib.steelDark, 48.6, R + 2.28, 0);
  [-13, 13].forEach((z) => { put(g, new CylinderGeometry(1.7, 1.7, 0.5, 20).rotateZ(PI / 2), kit.m(kit.lib.hole), 35.1, R, z); put(g, new CylinderGeometry(2.2, 2.2, 0.3, 20).rotateZ(PI / 2), kit.m(kit.lib.steelDark), 35.0, R, z); });
  // rear cap: dark bell with vent slots, a bearing boss and the two terminal tabs (the motor's power wiring is not recorded, so nothing is connected to them)
  put(g, new CylinderGeometry(R + 0.3, R + 0.3, 5, 64).rotateZ(PI / 2), kit.m(kit.lib.plasticBlack), -33.5, R, 0);
  put(g, new CylinderGeometry(5.2, 5.2, 2.2, 32).rotateZ(PI / 2), kit.m(kit.lib.steelDark), -37.1, R, 0);
  for (let i = 0; i < 10; i += 1) { const a = (i / 10) * PI * 2; box(kit, g, 1.2, 4.2, 1.4, kit.lib.hole, -36.1, R + Math.sin(a) * 14.2 - 2.1, Math.cos(a) * 14.2); }
  for (const z of [-4.5, 4.5]) { box(kit, g, 2.2, 0.9, 4.2, kit.lib.tin, -44.2, R + 8.2, z); box(kit, g, 7, 0.8, 4.2, kit.lib.copper, -41, R + 8.2, z); put(g, new CylinderGeometry(1.0, 1.0, 1.0, 14).rotateZ(PI / 2), kit.m(kit.lib.hole), -40, R + 8.6, z); }
  for (let i = 0; i < 4; i += 1) { const a = PI / 4 + (i / 4) * PI * 2; put(g, new CylinderGeometry(1.15, 1.15, 0.7, 6).rotateZ(PI / 2), kit.m(kit.lib.steelDark), -36.2, R + Math.sin(a) * 18.4, Math.cos(a) * 18.4); }
  cyl(kit, g, 0.9, 0.3, kit.lib.rubberRed, -38.4, R + 12.2, -4.5, 16);              // the red polarity dot by the "+" tab (as on the common RS-775; which tab is + on the rig is not recorded)
  for (let i = 0; i < 12; i += 1) { const a = (i / 12) * PI * 2; if (Math.sin(a) > 0.55) continue; box(kit, g, 5.2, 0.5, 1.2, kit.lib.hole, 24.5, R + Math.sin(a) * (R - 0.1), Math.cos(a) * (R - 0.1)).rotation.x = -a + PI / 2; }   // stamped vent slots near the drive end (rotation about x puts each flat on the can)
  put(g, new CylinderGeometry(R + 0.25, R + 0.25, 12, 64).rotateZ(PI / 2), kit.m(kit.lib.plasticBlack), -24, R, 0);                            // black rear band: two-tone can
  [-1, 1].forEach((sz) => { put(g, new CylinderGeometry(3.6, 3.6, 5, 20).rotateX(PI / 2), kit.m(kit.lib.plasticBlack), -33.5, R, sz * (R + 2.2)); put(g, new CylinderGeometry(1.4, 1.4, 0.5, 14).rotateX(PI / 2), kit.m(kit.lib.steelDark), -33.5, R, sz * (R + 4.9)); });   // brush holder caps
  silkV(kit, g, 'RS-775', 22, 5, 0, R, R + 0.18);
  silkV(kit, g, 'DC MOTOR', 22, 3.2, 0, R - 5.2, R + 0.18);
  // the two terminal tabs: the documented motor-power cables (docs, not verified) end here
  return { group: g, terminals: { '+': new Vector3(-44.2, R + 8.6, -4.5), '-': new Vector3(-44.2, R + 8.6, 4.5) }, floatY: -1.6 };
}

/** The 24 V DC bench supply (documented in the power architecture; not a firmware component): powder-coated case, blank front panel, red / black binding posts. */
function psu(kit) {
  const g = new Group();
  const W = 64, H = 40, D = 52;
  rb(kit, g, W, H, D, kit.lib.psuCase, 0, 0, 0, 2.2);
  for (let i = 0; i < 7; i += 1) box(kit, g, 34, 0.2, 1.4, kit.lib.hole, -6, H - 0.05, -18 + i * 5);                    // top vent slots
  [[-W / 2 + 5, -D / 2 + 5], [W / 2 - 5, -D / 2 + 5], [-W / 2 + 5, D / 2 - 5], [W / 2 - 5, D / 2 - 5]].forEach(([x, z]) => cyl(kit, g, 3.2, 1.6, kit.lib.rubberBlack, x, -1.5, z, 18));   // feet
  const fz = D / 2;                                                                                                    // front face (+z)
  box(kit, g, W - 6, H - 8, 0.6, kit.lib.plasticBlack, 0, 4, fz);
  // display window: left dark (the bench supply's reading is not something this view knows, so nothing is shown in it)
  box(kit, g, 26, 11, 0.5, kit.lib.glass, -12, 22, fz + 0.5);
  put(g, new CylinderGeometry(4.4, 4.6, 5, 32).rotateX(PI / 2), kit.m(kit.lib.plasticBlack), 16, 25, fz + 3.0);           // adjust knob
  put(g, new CylinderGeometry(3.0, 3.0, 0.6, 32).rotateX(PI / 2), kit.m(kit.lib.alu), 16, 25, fz + 5.7);
  [[-W / 2 + 6, 6], [W / 2 - 6, 34], [-W / 2 + 6, 34], [W / 2 - 6, 6]].forEach(([x, y]) => { put(g, new CylinderGeometry(1.3, 1.3, 0.6, 14).rotateX(PI / 2), kit.m(kit.lib.steel), x, y, fz + 0.9); box(kit, g, 2.0, 0.2, 0.2, kit.lib.hole, x, y - 0.1, fz + 1.25); });   // panel screws
  silkV(kit, g, '24 V DC', 16, 3.4, -12, 13.0, fz + 0.62);                                                         // a longer print overran the silk texture
  const terminals = {};
  [['+', 'postRed', 4.0], ['-', 'postBlack', 16.0]].forEach(([name, mat, x]) => {
    const y = 9.5;
    put(g, new CylinderGeometry(3.6, 3.6, 2.0, 6).rotateX(PI / 2), kit.m(kit.lib.steelDark), x, y, fz + 1.4);         // panel nut
    put(g, new CylinderGeometry(3.0, 3.3, 6.0, 28).rotateX(PI / 2), kit.m(kit.lib[mat]), x, y, fz + 5.4);              // insulated cap
    put(g, new CylinderGeometry(1.1, 1.1, 3.0, 16).rotateX(PI / 2), kit.m(kit.lib.brass), x, y, fz + 9.6);               // brass stud
    silkV(kit, g, name === '+' ? '+' : '−', 3.4, 3.4, x, y + 6.4, fz + 0.62);
    terminals[name] = new Vector3(x, y, fz + 11.1);
  });
  return { group: g, terminals };
}

const BUILDERS = { a3144, ina219, ds18b20, adxl345, inmp441, rc522, bts7960, sh1106, leds, buzzer, psu };

/** A neutral stand-in for a registry component this file has no model for: a labelled module with a header. The component is still selectable and wired. */
function generic(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 24, 18, '#37404c', { r: 1.2 });
  const h = moduleHeader(kit, g, comp, 2, 0, 6.2 * F, true, ctx);
  silk(kit, g, comp.short || comp.id, 14, 2.4, 0, 0, -1.0);
  return { group: g, terminals: h.terminals };
}

/** Merge every plain mesh of a part into one mesh per material: the detail stays, the draw calls do not. Instanced meshes and multi-material meshes are left as they are. */
function bake(g, kit) {
  g.updateMatrixWorld(true);
  const inv = new Matrix4().copy(g.matrixWorld).invert();
  const meshes = []; g.traverse((o) => { if (o.isMesh && !o.isInstancedMesh && !Array.isArray(o.material)) meshes.push(o); });
  if (kit) atlasSilks(kit, meshes);
  const buckets = new Map();
  meshes.forEach((o) => {
    let geo = o.geometry.clone();
    if (geo.index) geo = geo.toNonIndexed();
    Object.keys(geo.attributes).forEach((k) => { if (k !== 'position' && k !== 'normal' && k !== 'uv') geo.deleteAttribute(k); });
    if (!geo.attributes.uv) geo.setAttribute('uv', new (geo.attributes.position.constructor)(new Float32Array((geo.attributes.position.count) * 2), 2));
    geo.applyMatrix4(new Matrix4().multiplyMatrices(inv, o.matrixWorld));
    if (!buckets.has(o.material)) buckets.set(o.material, []);
    buckets.get(o.material).push(geo);
    o.removeFromParent(); o.geometry.dispose();
  });
  buckets.forEach((geos, mat) => {
    const merged = mergeGeometries(geos, false); geos.forEach((x) => x.dispose());
    if (!merged) return;
    const m = new Mesh(merged, mat); m.castShadow = true; m.receiveShadow = true; g.add(m);
  });
  g.children.filter((c) => c.isGroup && !c.children.length).forEach((c) => c.removeFromParent());
}

/** Build one component's model, centred on its own footprint. Returns { group, terminals (local positions by pin_name), size {w,d,h}, ledMats?, floatY? }. */
export function buildComponent(kit, comp, ctx = {}) {
  const fn = comp.id === 'motor' ? motor : (BUILDERS[comp.id] || (comp.kind === 'supply' ? psu : generic));
  const out = fn(kit, comp, ctx);
  bake(out.group, kit);
  out.group.updateMatrixWorld(true);
  const bb = new Box3().setFromObject(out.group);
  const c = bb.getCenter(new Vector3());
  out.group.children.forEach((ch) => { ch.position.x -= c.x; ch.position.z -= c.z; });
  // one key per terminal whatever minus sign the caller uses (the docs write "VIN−", code often "VIN-")
  const terms = {};
  Object.entries(out.terminals).forEach(([k, t]) => { t.x -= c.x; t.z -= c.z; terms[k] = t; terms[termKey(k)] = t; terms[termKey(k).replace(/-$/, '−')] = t; });
  out.terminals = terms;
  out.seated = !!ctx.seat?.pins?.length;
  out.size = { w: bb.max.x - bb.min.x, d: bb.max.z - bb.min.z, h: bb.max.y, minY: bb.min.y };
  return out;
}

/** Terminal lookup that accepts either minus sign. */
export const terminalOf = (terminals, name) => terminals?.[name] || terminals?.[termKey(name)] || null;

/**
 * Put a seated module on its breadboard: translate the module so its first placed pin is exactly on the hole the placement gives it. Module and board are both axis aligned
 * (the header runs along the board's columns), so one translation seats every pin. `boardGroup` must already be positioned; returns the largest pin-to-hole error (mm).
 */
export function seatOnBoard(built, placement, board, boardGroup) {
  const first = placement.pins[0];
  const tLocal = terminalOf(built.terminals, first.terminal); const hLocal = board.holeLocal(first.holeId);
  if (!tLocal || !hLocal) return Infinity;
  boardGroup.updateMatrixWorld(true);
  const hw = boardGroup.localToWorld(hLocal.clone());
  built.group.position.set(hw.x - tLocal.x, hw.y - tLocal.y, hw.z - tLocal.z);
  built.group.updateMatrixWorld(true);
  let err = 0;
  placement.pins.forEach((p) => { const t = terminalOf(built.terminals, p.terminal); const h = board.holeLocal(p.holeId); if (!t || !h) { err = Infinity; return; } err = Math.max(err, built.group.localToWorld(t.clone()).distanceTo(boardGroup.localToWorld(h.clone()))); });
  return err;
}

// ============================================================================================================================== breadboards
export const PITCH = 2.54;
/** A solderless breadboard in millimetres: 2.54 mm pitch, rows a–e and f–j either side of a recessed centre channel, two power rails along each long edge. */
export const BREADBOARD = { height: 8.5, depthP: 21.5, channelHalf: 1.45, channelDepth: 2.4, railInnerP: 7.5, railOuterP: 8.5, hole: 1.3 };
export const BB_ROWS = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i', 'j'];
/** z of a row (a is at the board's top edge, -z; e and f flank the channel). */
export const bbRowZ = (row) => { const i = BB_ROWS.indexOf(row); return i < 0 ? null : (i < 5 ? -(1.5 + (4 - i)) : (1.5 + (i - 5))) * PITCH; };
/** x of a column (1-based, printed numbering), centred on the board. */
export const bbColX = (col, cols) => (col - (cols + 1) / 2) * PITCH;
const defaultRails = (id) => ['top', 'bottom'].flatMap((edge) => ['+', '-'].map((polarity) => ({ id: `${id}:${edge}${polarity}`, edge, polarity })));

/** A model board with every geometric field filled in from the standard board specs (a bare { id, kind } is enough). */
export function boardSpec(board) {
  const std = BOARD_SPECS[board?.kind] || BOARD_SPECS.full;
  return { ...std, ...board, cols: board?.cols || std.cols, railHoles: board?.railHoles || std.railHoles, railGroups: board?.railGroups || std.railGroups, w: board?.w || std.w, d: board?.d || std.d };
}

/**
 * Where every hole of a breadboard is, in the board frame (x along the columns, z across, origin at the board centre). The ids and positions are the scene model's own
 * (breadboard.js: hole ids, rail polarity "+" inner / "−" outer on both edges, rail holes in groups of five with a one-pitch gap), so a hole id picked here is the id
 * the model's nets and strips use. Pure numbers: no Three.js.
 * Returns { id, cols, w, d, h, holes: [{ id, kind:'main'|'rail', col?, row?, rail?, k?, x, z }], index: Map(id -> i), rails: [{ id, key, edge, polarity, net, z, stripeZ, x0, x1, count }] }.
 */
export function holeLayout(board) {
  const b = boardSpec(board); const P = PITCH;
  const holes = [];
  for (let c = 1; c <= b.cols; c += 1) BB_ROWS.forEach((r) => { const id = bbHoleId(b, c, r); const q = bbHoleLocal(b, id); holes.push({ id, kind: 'main', col: c, row: r, x: q.x, z: q.z }); });
  const rails = (b.rails?.length ? b.rails : defaultRails(b.id)).map((r) => {
    const edge = r.edge === 'bottom' ? 'bottom' : 'top'; const pol = termKey(r.polarity) === '-' ? '-' : '+'; const key = `${edge}${pol}`;
    const xs = []; let z = 0;
    for (let k = 0; k < b.railHoles; k += 1) {
      const id = bbRailHoleId(b, key, k); const q = bbHoleLocal(b, id);
      xs.push(q.x); z = q.z;
      holes.push({ id, kind: 'rail', rail: r.id || `${b.id}:${key}`, key, k, x: q.x, z: q.z });
    }
    const outer = Math.abs(z) > BREADBOARD.railInnerP * P + 0.1; const sgn = edge === 'top' ? -1 : 1;
    return { id: r.id || `${b.id}:${key}`, key, edge, polarity: pol, net: r.net ?? null, z, stripeZ: z + sgn * (outer ? 0.78 : -0.78) * P, x0: xs[0], x1: xs[xs.length - 1], count: b.railHoles };
  });
  const index = new Map(holes.map((h, i) => [h.id, i]));
  return { id: b.id, cols: b.cols, w: b.w, d: b.d, h: BREADBOARD.height, holes, index, rails };
}

/** The printing of a breadboard on ONE canvas texture: rail stripes (red +, blue −) with their signs, column numbers every five and the row letters at both ends. */
function breadboardPrint(L) {
  const k = 10; const P = PITCH;
  const cv = canvas2d(Math.round(L.w * k), Math.round(L.d * k));
  if (!cv) return null;
  const { c, g } = cv;
  const X = (x) => (x + L.w / 2) * k; const Z = (z) => (z + L.d / 2) * k;
  g.clearRect(0, 0, c.width, c.height);
  g.textAlign = 'center'; g.textBaseline = 'middle';
  L.rails.forEach((r) => {
    g.fillStyle = r.polarity === '+' ? '#d22f27' : '#2a62c9';
    g.fillRect(X(r.x0 - P), Z(r.stripeZ) - 0.28 * k, (r.x1 - r.x0 + 2 * P) * k, 0.56 * k);
    g.font = `bold ${2.6 * k}px Arial, sans-serif`;
    const sign = r.polarity === '+' ? '+' : '−';
    g.fillText(sign, X(r.x0 - 1.9 * P), Z(r.z)); g.fillText(sign, X(r.x1 + 1.9 * P), Z(r.z));
  });
  g.fillStyle = '#8c877c'; g.font = `${1.75 * k}px Arial, sans-serif`;
  for (let col = 1; col <= L.cols; col += 1) {
    if (col !== 1 && col % 5) continue;
    g.fillText(String(col), X(bbColX(col, L.cols)), Z(bbRowZ('a') - 1.02 * P)); g.fillText(String(col), X(bbColX(col, L.cols)), Z(bbRowZ('j') + 1.02 * P));
  }
  g.font = `${1.65 * k}px Arial, sans-serif`;
  BB_ROWS.forEach((r) => { g.fillText(r, X(bbColX(1, L.cols) - 0.92 * P), Z(bbRowZ(r))); g.fillText(r, X(bbColX(L.cols, L.cols) + 0.92 * P), Z(bbRowZ(r))); });
  const t = new CanvasTexture(c); t.colorSpace = SRGBColorSpace; t.anisotropy = 8;
  return t;
}

/**
 * One breadboard (ILLUSTRATIVE layout): an ivory ABS body with bevelled edges and a recessed centre channel (one merged mesh), the printing (one canvas texture on one
 * plane) and every hole, rails included, as ONE instanced mesh whose instance index maps to a hole id. Board frame: y = 0 is the underside, the surface is at y = h.
 * `board` is a model board: { id, kind: 'full'|'half', cols, rails: [{ id, net, polarity, edge }] }.
 */
export function buildBreadboard(kit, board, { socketHex = '#25272c' } = {}) {
  const L = holeLayout(board);
  const H = BREADBOARD.height; const ch = BREADBOARD.channelHalf; const cd = BREADBOARD.channelDepth;
  const g = new Group(); g.userData = { board: board.id };
  // body: a base slab and two upper halves either side of the channel, merged into one geometry (one draw call)
  const halfD = L.d / 2 - ch;
  const parts = [
    new RoundedBoxGeometry(L.w, H - cd, L.d, 2, 1.1).translate(0, (H - cd) / 2, 0),
    new RoundedBoxGeometry(L.w, cd + 0.8, halfD, 2, 0.45).translate(0, H - (cd + 0.8) / 2, -(ch + halfD / 2)),
    new RoundedBoxGeometry(L.w, cd + 0.8, halfD, 2, 0.45).translate(0, H - (cd + 0.8) / 2, ch + halfD / 2),
  ];
  const bodyGeo = mergeGeometries(parts, false); parts.forEach((p) => p.dispose());
  const bodyMat = kit.m(kit.lib.abs);
  const body = new Mesh(bodyGeo, bodyMat); body.castShadow = true; body.receiveShadow = true; body.userData = { board: board.id, body: true };
  g.add(body);
  // printing
  const tex = breadboardPrint(L);
  let printMat = null;
  if (tex) {
    printMat = new MeshStandardMaterial({ map: tex, transparent: true, depthWrite: false, roughness: 0.6, metalness: 0, polygonOffset: true, polygonOffsetFactor: -2 });
    kit.mats.push(printMat);
    const plane = new Mesh(new PlaneGeometry(L.w, L.d).rotateX(-PI / 2), printMat); plane.position.y = H + 0.02; plane.renderOrder = 1; plane.userData = { board: board.id, print: true };
    g.add(plane);
  }
  // holes: one instanced mesh; the visible colour is the per-instance colour (set for every instance now, so the shader is built with instance colours from the start)
  const holeMesh = new InstancedMesh(new BoxGeometry(BREADBOARD.hole, 0.5, BREADBOARD.hole), kit.m(kit.lib.socket), L.holes.length);
  const m4 = new Matrix4(); const dark = new Color(socketHex);
  L.holes.forEach((h, i) => { m4.makeTranslation(h.x, H - 0.23, h.z); holeMesh.setMatrixAt(i, m4); holeMesh.setColorAt(i, dark); });
  holeMesh.instanceMatrix.needsUpdate = true; holeMesh.instanceColor.needsUpdate = true;
  holeMesh.userData = { board: board.id, holes: true };
  g.add(holeMesh);
  const holeLocal = (id) => { const i = L.index.get(id); if (i === undefined) return null; const h = L.holes[i]; return new Vector3(h.x, H, h.z); };
  /** The hole nearest a point in the board frame, if one is within `tol` mm (a click near a hole means that hole). */
  const holeNear = (x, z, tol = 1.45) => { let best = null, bd = tol * tol; L.holes.forEach((h) => { const q = (h.x - x) ** 2 + (h.z - z) ** 2; if (q < bd) { bd = q; best = h.id; } }); return best; };
  return {
    group: g, size: { w: L.w, d: L.d, h: H }, top: H, layout: L, holeMesh, bodyMat, printMat, socketColor: dark,
    holeIdAt: (i) => L.holes[i]?.id ?? null, holeIndex: (id) => L.index.get(id) ?? -1, holeLocal, holeAnchor: holeLocal, holeNear,
  };
}

// ============================================================================================================================== passive parts
const BAND = [['black', '#1b1b1d'], ['brown', '#7a4520'], ['red', '#d0261f'], ['orange', '#ee7a1c'], ['yellow', '#f2cf1d'], ['green', '#2f9b48'], ['blue', '#2c5fc9'], ['violet', '#8a4fc8'], ['grey', '#8d9096'], ['white', '#f2f2f2']];
const GOLD = ['gold', '#c9a23f']; const SILVER = ['silver', '#b9bdc3'];
const OHM = /[ΩΩ]|ohms?/i;

/** A resistance from a written value: "4.7 kΩ", "10k", "4k7", "470 Ω", "1 MΩ", "0.1 Ω", also the resistor half of "1 kΩ + 1 nF". NaN when there is none. */
export function parseOhms(value) {
  const parts = String(value ?? '').split(/[+/,]/).map((s) => s.replace(/[≥≤~≈]/g, '').trim()).filter(Boolean);
  for (const s of parts) {
    if (/\d\s*[pnµμu]?F\b/.test(s) || /\bV\b/.test(s)) continue;                        // a capacitance or a voltage
    let m = /^(\d+)([rRkKmM])(\d+)$/.exec(s.replace(OHM, '').trim());                          // 4k7, 1M5, 4R7
    if (m) return Number(`${m[1]}.${m[3]}`) * ({ r: 1, R: 1, k: 1e3, K: 1e3, m: 1e6, M: 1e6 }[m[2]]);
    m = /^(\d+(?:\.\d+)?)\s*([kKM]|m(?=\s*[ΩΩ]))?\s*(?:[ΩΩ]|ohms?|R)?$/i.exec(s);
    if (m && (m[2] || OHM.test(s) || /R$/i.test(s))) return Number(m[1]) * ({ k: 1e3, K: 1e3, M: 1e6, m: 1e-3 }[m[2]] || 1);
  }
  return NaN;
}

/** The 4-band colour code of a resistance (two digits, multiplier, 5 % gold tolerance). 4.7 kΩ → yellow violet red gold. Null when the value cannot be read. */
export function resistorBands(value) {
  const ohms = typeof value === 'number' ? value : parseOhms(value);
  if (!(ohms > 0)) return null;
  let exp = Math.floor(Math.log10(ohms) + 1e-9);
  let digits = Math.round(ohms / 10 ** (exp - 1));
  if (digits >= 100) { digits = Math.round(digits / 10); exp += 1; }
  const mult = exp - 1;
  if (mult < -2 || mult > 9) return null;
  const band = (i) => ({ name: BAND[i][0], hex: BAND[i][1] });
  const mb = mult === -1 ? { name: GOLD[0], hex: GOLD[1] } : mult === -2 ? { name: SILVER[0], hex: SILVER[1] } : band(mult);
  return [band(Math.floor(digits / 10)), band(digits % 10), mb, { name: GOLD[0], hex: GOLD[1] }];
}

/** A capacitance in farads from "100 nF", "1 nF", "≥ 470 µF / 35 V", "0.1uF". NaN when there is none. */
export function parseFarads(value) {
  const m = /(\d+(?:\.\d+)?)\s*([pnµμum]?)F\b/.exec(String(value ?? ''));
  if (!m) return NaN;
  return Number(m[1]) * ({ p: 1e-12, n: 1e-9, u: 1e-6, 'µ': 1e-6, 'μ': 1e-6, m: 1e-3 }[m[2]] || 1);
}

/** The three-digit code printed on a ceramic capacitor: 1 nF → "102", 100 nF → "104", 10 pF → "100". */
export function capacitorCode(value) {
  const f = typeof value === 'number' ? value : parseFarads(value);
  if (!(f > 0)) return null;
  const pf = Math.round(f * 1e12 * 1000) / 1000;
  if (pf < 10) return String(pf);
  const exp = Math.floor(Math.log10(pf) + 1e-9);
  return `${Math.round(pf / 10 ** (exp - 1))}${exp - 1}`;
}

/** What a documented passive is drawn as: resistor; capacitor (electrolytic from 1 µF, ceramic below); an RC pair is a resistor and a ceramic capacitor. */
export function passiveParts(p) {
  const v = String(p?.value ?? '');
  if (p?.kind === 'resistor') return [{ type: 'resistor', value: v }];
  if (p?.kind === 'capacitor') return [{ type: parseFarads(v) >= 1e-6 ? 'electrolytic' : 'ceramic', value: v }];
  if (p?.kind === 'rc') { const r = v.split('+').find((s) => parseOhms(s) > 0); const c = v.split('+').find((s) => parseFarads(s) > 0); return [r && { type: 'resistor', value: r.trim() }, c && { type: 'ceramic', value: c.trim() }].filter(Boolean); }
  return [];
}

/** The body colour map of an axial resistor: beige with the colour bands at their usual places along the body (v runs along the body). */
function bandTexture(bands) {
  const N = 64; const px = new Uint8Array(N * 4);
  const base = [217, 196, 155, 255];
  const at = [0.24, 0.35, 0.46, 0.75];
  for (let i = 0; i < N; i += 1) {
    const v = (i + 0.5) / N; let col = base;
    (bands || []).forEach((b, k) => { if (Math.abs(v - at[k]) < 0.045) { const c = new Color(b.hex); c.convertLinearToSRGB(); col = [Math.round(c.r * 255), Math.round(c.g * 255), Math.round(c.b * 255), 255]; } });
    px.set(col, i * 4);
  }
  const t = dataTex(1, N, px, { repeat: false }); t.userData.shared = false;
  return t;
}

/** A local frame for a two-ended part: origin at `a`, +x towards `b` (horizontal), y up. Returns the group and b in that frame. */
function twoEndFrame(a, b) {
  const g = new Group(); g.position.copy(a);
  const dx = b.x - a.x, dz = b.z - a.z; const L = Math.hypot(dx, dz);
  g.rotation.y = L > 1e-6 ? -Math.atan2(dz, dx) : 0;
  return { g, L, dy: b.y - a.y };
}
const leadTubes = (paths, r = 0.27) => { const geos = paths.map((pts) => { const c = roundedPath(pts, 0.9); return new TubeGeometry(c, Math.max(8, Math.round(c.getLength() * 2)), r, 6, false); }); const m = mergeGeometries(geos, false); geos.forEach((x) => x.dispose()); return m; };

/**
 * A through-hole resistor from hole `a` to hole `b` (positions on the board surface). Long enough apart: lying flat, leads bent down into both holes; closer: standing upright
 * over `a` with the far lead looped over to `b`. The colour bands are computed from the value. Returns { group, bodyMat, bands }.
 */
export function buildResistor(kit, value, a, b) {
  const { g, L, dy } = twoEndFrame(a, b);
  const bands = resistorBands(value);
  const tex = bandTexture(bands);
  const bodyMat = new MeshStandardMaterial({ map: tex, roughness: 0.5, metalness: 0 }); kit.mats.push(bodyMat);
  const Lb = 6.0; const n = 33; const prof = [new Vector2(0, 0), new Vector2(0.72, 0.04)];
  for (let i = 1; i < n - 1; i += 1) { const y = 0.25 + ((Lb - 0.5) * (i - 1)) / (n - 3); const bump = Math.exp(-(((y - 0.9) / 0.65) ** 2)) + Math.exp(-(((y - Lb + 0.9) / 0.65) ** 2)); prof.push(new Vector2(1.0 + 0.24 * bump, y)); }
  prof.push(new Vector2(0.72, Lb - 0.04), new Vector2(0, Lb));
  const lathe = new LatheGeometry(prof, 22);
  const sink = -2.4;
  let leads;
  if (L >= Lb + 2.6) {                                                 // lying flat between the holes
    const hb = 2.4; lathe.rotateZ(-PI / 2).translate(L / 2 - Lb / 2, hb, 0);
    const e0 = L / 2 - Lb / 2 + 0.1, e1 = L / 2 + Lb / 2 - 0.1;
    leads = leadTubes([[new Vector3(0, sink, 0), new Vector3(0, hb, 0), new Vector3(e0, hb, 0)], [new Vector3(e1, hb, 0), new Vector3(L, hb + dy, 0), new Vector3(L, sink + dy, 0)]]);
  } else {                                                             // standing over the first hole
    const y0 = 1.4; lathe.translate(0, y0, 0); const top = y0 + Lb + 0.1; const loop = top + 1.6;
    leads = leadTubes([[new Vector3(0, sink, 0), new Vector3(0, y0 + 0.1, 0)], [new Vector3(0, top, 0), new Vector3(0, loop, 0), new Vector3(L, loop, 0), new Vector3(L, sink + dy, 0)]]);
  }
  const body = new Mesh(lathe, bodyMat); body.castShadow = true;
  const lm = new Mesh(leads, kit.m(kit.lib.tin)); lm.castShadow = true;
  g.add(body, lm);
  return { group: g, bodyMat, bands };
}

/** A ceramic disc capacitor standing between holes `a` and `b`, its value code printed on the face (1 nF → "102"). */
export function buildCeramic(kit, value, a, b) {
  const { g, L, dy } = twoEndFrame(a, b);
  const code = capacitorCode(value);
  const yc = 5.6; const r = 2.4;
  const disc = new Mesh(new CylinderGeometry(r, r, 1.5, 28).rotateX(PI / 2).translate(L / 2, yc, 0), kit.m(kit.lib.resin)); disc.castShadow = true;
  g.add(disc);
  if (code) { const mat = kit.silkMat(code); if (mat) { const t = new Mesh(new PlaneGeometry(3.4, 1.3), mat); t.position.set(L / 2, yc, 0.78); g.add(t); } }
  const sink = -2.4; const s = Math.min(1.27, Math.max(0.8, L / 2 - 0.2));
  const leads = leadTubes([[new Vector3(L / 2 - s, yc - r + 0.3, 0), new Vector3(L / 2 - s, 1.6, 0), new Vector3(0, 0.6, 0), new Vector3(0, sink, 0)], [new Vector3(L / 2 + s, yc - r + 0.3, 0), new Vector3(L / 2 + s, 1.6, 0), new Vector3(L, 0.6 + dy, 0), new Vector3(L, sink + dy, 0)]], 0.24);
  const lm = new Mesh(leads, kit.m(kit.lib.tin)); g.add(lm);
  return { group: g, code };
}

/**
 * An aluminium electrolytic capacitor (10 mm × 17 mm, the size of a 470 µF / 35 V part) standing on the bench: sleeve with the light "−" polarity stripe, scored aluminium
 * top, rubber bung and two leads bent out at the base. Terminals '+' and '−' are the lead ends (frame: base centre at the origin, '+' towards +x).
 */
export function buildElectrolytic(kit) {
  const g = new Group(); const r = 5.0, h = 17;
  cyl(kit, g, r, h, kit.lib.sleeve, 0, 1.0, 0, 40);
  put(g, new CylinderGeometry(r + 0.04, r + 0.04, h - 1.2, 16, 1, true, PI * 1.5 - 0.5, 1.0).translate(0, h / 2 + 1.0, 0), kit.m(kit.lib.sleeveStripe));
  [5, 9, 13].forEach((y) => box(kit, g, 0.12, 0.42, 1.9, kit.lib.hole, -r - 0.08, y, 0));            // "−" marks on the stripe
  cyl(kit, g, r * 0.92, 0.4, kit.lib.alu, 0, h + 0.8, 0, 40);
  box(kit, g, r * 1.4, 0.14, 0.3, kit.lib.hole, 0, h + 1.15, 0); box(kit, g, 0.3, 0.14, r * 1.4, kit.lib.hole, 0, h + 1.15, 0);
  taper(kit, g, r * 0.96, r, 1.0, kit.lib.rubberBlack, 0, 0, 0, 40);
  const leads = leadTubes([[new Vector3(2.5, 0.4, 0), new Vector3(2.5, 0.35, 0), new Vector3(8.5, 0.35, 0)], [new Vector3(-2.5, 0.4, 0), new Vector3(-2.5, 0.35, 0), new Vector3(-8.5, 0.35, 0)]], 0.3);
  put(g, leads, kit.m(kit.lib.tin));
  bake(g, kit);
  return { group: g, terminals: { '+': new Vector3(8.5, 0.35, 0), '-': new Vector3(-8.5, 0.35, 0), '−': new Vector3(-8.5, 0.35, 0) }, size: { w: 2 * r, d: 2 * r, h: h + 1.2 } };
}

// ============================================================================================================================== wires and cables
/** A polyline with rounded corners: straight lines joined by quadratic curves, as one curve. */
export function roundedPath(pts, radius) {
  const P = pts.filter((p, i) => i === 0 || p.distanceToSquared(pts[i - 1]) > 1e-4);
  const path = new CurvePath();
  if (P.length < 2) { path.add(new LineCurve3(P[0].clone(), P[0].clone().add(new Vector3(0, 0.01, 0)))); return path; }
  let cur = P[0].clone();
  for (let i = 1; i < P.length - 1; i += 1) {
    const a = P[i - 1], b = P[i], c = P[i + 1];
    const dIn = b.clone().sub(a); const dOut = c.clone().sub(b);
    const lin = dIn.length(), lout = dOut.length();
    dIn.normalize(); dOut.normalize();
    if (Math.abs(dIn.dot(dOut)) > 0.9999 && dIn.dot(dOut) > 0) continue;            // collinear: no corner here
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

/** Dupont jumper dimensions (mm): housing length and width, how much of the pin shows above a hole, wire radius, dash and stripe periods. */
export const DUPONT = { housing: 10.5, w: 2.5, gap: 0.8, r: 0.62, dash: 5.2, stripe: 7.0 };
const scaleU = (geo, k) => { const uv = geo.attributes.uv; for (let i = 0; i < uv.count; i += 1) uv.setX(i, uv.getX(i) * k); uv.needsUpdate = true; };

/**
 * A Dupont jumper wire from end `a` to end `b` (a pin top or a hole on a board surface). Each end has a black housing standing vertically on it, and the wire runs from
 * the top of one housing to the top of the other through `via` (the route the engine computed), with rounded corners.
 *   style 'verified'    solid sleeve in the signal-class colour
 *   style 'unverified'  the same colour, DASHED (an alpha-mapped dash pattern: gaps are real gaps), the existing convention for "configured, not physically verified"
 *   style 'documented'  documented power/ground (docs, not firmware): a sleeve with a light diagonal tracer stripe, red for + / 3.3 V, black for ground
 * Returns { group, tube, housing, hit, mat, housingMat, curve, len, mid, a, b, topA, topB }. The hit tube is invisible and fat, for picking.
 */
export function buildJumper(kit, { a, b, via = [], hex, style = 'verified', radius = DUPONT.r, gapA = DUPONT.gap, gapB = DUPONT.gap, scale = 1, hitMat = null }) {
  const L = DUPONT.housing * scale; const W = DUPONT.w * scale;
  const topA = new Vector3(a.x, a.y + gapA + L, a.z); const topB = new Vector3(b.x, b.y + gapB + L, b.z);
  const curve = roundedPath([topA, ...via, topB], 5.0);
  const len = curve.getLength();
  const color = new Color(hex || CLASS_FALLBACK);
  // ONE mesh per jumper (one draw call): the sleeve and the two housings share a material and are told apart by vertex colour. The housings' uv points at a solid
  // texel of the dash / stripe pattern, so a dashed wire never has a dashed housing, and a black housing times the stripe colour stays black.
  const opts = { color: new Color('#ffffff'), vertexColors: true, roughness: 0.46, metalness: 0, emissive: color.clone(), emissiveIntensity: 0, transparent: true };
  if (style === 'documented') opts.map = kit.lib.tex.stripe(hex);
  // Not physically verified: the sleeve is DASHED by darker bands of its own colour (a map multiplying the vertex colour), never by transparent gaps. Gaps punched
  // through 26 wires turned the bench into a field of stripes and let the background show through every wire; dark bands keep the wire solid and still read as dashed.
  if (style === 'unverified') opts.map = kit.lib.tex.dash;
  const mat = new MeshStandardMaterial(opts); kit.mats.push(mat);
  // one ring every 2 mm (a 5 mm bend still gets four rings): finer sampling only cost rebuild time on the long straight runs, with no visible difference
  let tubeGeo = new TubeGeometry(curve, Math.max(24, Math.round(len / 2)), radius, 8, false);
  if (style === 'unverified') scaleU(tubeGeo, len / DUPONT.dash);
  if (style === 'documented') scaleU(tubeGeo, len / DUPONT.stripe);
  const paint = (geo, c, uv) => {
    const n = geo.attributes.position.count; const col = new Float32Array(n * 3);
    for (let i = 0; i < n; i += 1) col.set([c.r, c.g, c.b], i * 3);
    geo.setAttribute('color', new Float32BufferAttribute(col, 3));
    if (uv) for (let i = 0; i < n; i += 1) geo.attributes.uv.setXY(i, uv[0], uv[1]);
    return geo;
  };
  const sleeve = style === 'documented' ? new Color('#ffffff') : color;
  const hs = [];
  [[a, gapA], [b, gapB]].forEach(([p, gap]) => {
    hs.push(new RoundedBoxGeometry(W, L, W, 1, 0.3 * scale).translate(p.x, p.y + gap + L / 2, p.z));
    hs.push(new BoxGeometry(0.64, gap + 0.6, 0.64).translate(p.x, p.y + (gap + 0.6) / 2 - 0.3, p.z));
  });
  const dark = kit.lib.housing.color;
  const parts = [paint(tubeGeo.toNonIndexed(), sleeve, null), ...hs.map((x) => paint(x.index ? x.toNonIndexed() : x, dark, [0.3, 0.5]))];
  tubeGeo.dispose(); tubeGeo = null;
  const geo = mergeGeometries(parts, false); parts.forEach((x) => x.dispose()); hs.forEach((x) => x.dispose());
  const tube = new Mesh(geo, mat); tube.castShadow = true;
  const hit = new Mesh(new TubeGeometry(curve, Math.max(12, Math.round(len / 4)), 2.2 * Math.max(1, scale * 0.8), 6, false), hitMat || new MeshBasicMaterial({ visible: false }));
  const group = new Group(); group.add(tube, hit);
  return { group, tube, housing: tube, hit, mat, housingMat: null, curve, len, mid: curve.getPointAt(0.5), a: a.clone(), b: b.clone(), topA, topB, hex: color.getHex() };
}

/**
 * A heavy motor-power cable (thick PVC insulation, red or black) from `a` to `b` through `via`, with tinned crimp ferrules at both ends lying along the cable. Documented
 * intent only (docs, not verified on the rig). Returns { group, tube, ends, hit, mat, endMat, curve, len, mid }.
 */
export function buildCable(kit, { a, b, via = [], hex, radius = 2.1, hitMat = null }) {
  // the insulation stops FER mm short of each end; the tinned ferrule bridges that gap to the terminal
  const FER = 5.5;
  const dirA = (via[0] || b).clone().sub(a).normalize(); const dirB = (via[via.length - 1] || a).clone().sub(b).normalize();
  const aIn = a.clone().addScaledVector(dirA, FER); const bIn = b.clone().addScaledVector(dirB, FER);
  const curve = roundedPath([aIn, ...via, bIn], 9.0);
  const len = curve.getLength();
  const color = new Color(hex || NET_HEX.motor_power);
  const mat = kit.lib.pvc.clone(); mat.color = color; mat.emissive = color.clone(); mat.emissiveIntensity = 0; mat.transparent = true; kit.mats.push(mat);
  const tube = new Mesh(new TubeGeometry(curve, Math.max(32, Math.round(len / 2)), radius, 12, false), mat); tube.castShadow = true;
  const fer = [];
  const Y = new Vector3(0, 1, 0), Z = new Vector3(0, 0, 1);
  [[a, dirA, aIn], [b, dirB, bIn]].forEach(([p, dir, pin]) => {
    const qy = new Matrix4().makeRotationFromQuaternion(new Quaternion().setFromUnitVectors(Y, dir));
    const qz = new Matrix4().makeRotationFromQuaternion(new Quaternion().setFromUnitVectors(Z, dir));
    fer.push(new CylinderGeometry(radius * 0.62, radius * 0.62, FER + 0.8, 14).translate(0, (FER + 0.8) / 2, 0).applyMatrix4(qy).translate(p.x, p.y, p.z).toNonIndexed());
    fer.push(new TorusGeometry(radius * 0.86, radius * 0.2, 8, 18).applyMatrix4(qz).translate(pin.x, pin.y, pin.z).toNonIndexed());     // the crimp collar
  });
  const endMat = kit.lib.tin.clone(); endMat.transparent = true; kit.mats.push(endMat);
  const ends = new Mesh(mergeGeometries(fer, false), endMat); fer.forEach((x) => x.dispose());
  const hit = new Mesh(new TubeGeometry(curve, Math.max(12, Math.round(len / 5)), radius + 1.8, 6, false), hitMat || new MeshBasicMaterial({ visible: false }));
  const group = new Group(); group.add(tube, ends, hit);
  return { group, tube, ends, hit, mat, endMat, curve, len, mid: curve.getPointAt(0.5), a: a.clone(), b: b.clone(), hex: color.getHex() };
}
