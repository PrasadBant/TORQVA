// Procedural 3D models of the fitted hardware, in millimetres, built from primitives with physically based materials (no image or model files: the scene stays
// small, loads at once and every part can later be replaced by a verified model without touching the engine).
//
// HONESTY: these are ILLUSTRATIVE modules. The exact board and module variants fitted to the rig are not recorded in the repository (the registry marks the development
// board NOT_VERIFIED), so shapes follow the common form of each part and the interface says so. Detail comes from real geometry and materials (board outlines with plated
// holes, gull-wing and QFN leads, USB-C shells, finned heat sinks, screw terminals, clear-coated solder mask), NOT from invented circuitry: no copper traces, vias or reference
// designators are drawn, and the only printed text is the part's own name, its signal names and the GPIO numbers. What is NOT invented: which signal goes to which pin. A builder
// receives the component's own signal list from the API (`comp.rows`) and puts exactly those signals on its header, in the registry's order; any further header pin (supply,
// ground) is drawn grey and unlabelled because the firmware does not record it. Every part is centred on its own footprint so the bench layout can place it.
import {
  BoxGeometry, Box3, CanvasTexture, CatmullRomCurve3, Color, CylinderGeometry, DoubleSide, ExtrudeGeometry, Group, InstancedMesh, LatheGeometry, Matrix4, Mesh, MeshBasicMaterial,
  MeshPhysicalMaterial, MeshStandardMaterial, Path, PlaneGeometry, RingGeometry, Shape, SphereGeometry, SRGBColorSpace, TubeGeometry, TorusGeometry, Vector2, Vector3,
} from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { brushedTexture, canvas2d, grainTexture, silkTexture } from '../../shared/twin3d/look.js';

/** Signal class colours of the legend (CSS tokens cannot reach WebGL, so the same hues the 2D diagram uses). Colour is never alone: the legend and labels carry the class name. */
export const CLASS_HEX = { i2c: '#2f7bd1', spi: '#c9741f', i2s: '#8a5bd8', onewire: '#1f9d74', pwm: '#d6492f', pulse: '#b59a12', gpio_out: '#6b7a8c' };
export const CLASS_FALLBACK = '#6b7a8c';
export const ESP_BOARD = { w: 70, d: 28 };                         // illustrative; the real development board is NOT_VERIFIED
const PI = Math.PI;

/** Material prototypes. Each component clones what it uses (see `makeKit`), so dimming one component never touches another. */
export function materialLibrary() {
  const brushed = brushedTexture(11);
  const grain = grainTexture(7);
  const std = (o) => new MeshStandardMaterial(o);
  const phys = (o) => new MeshPhysicalMaterial(o);
  const masks = new Map();
  const lib = {
    // Solder mask: glossy, with a fine roughness grain. (The same finish the motor twin gives its boards, without its generic trace artwork.)
    mask: (hex) => { if (!masks.has(hex)) masks.set(hex, phys({ color: hex, roughness: 0.5, metalness: 0, roughnessMap: grain || null, clearcoat: 0.5, clearcoatRoughness: 0.3 })); return masks.get(hex); },
    fr4: std({ color: '#8f8a5a', roughness: 0.7, metalness: 0 }),
    copper: std({ color: '#b9743a', roughness: 0.34, metalness: 1 }),
    gold: std({ color: '#dcb44c', roughness: 0.22, metalness: 1 }),
    tin: std({ color: '#d3d8de', roughness: 0.28, metalness: 1 }),
    steel: std({ color: '#c6cbd2', roughness: 0.34, metalness: 0.92, roughnessMap: brushed || null }),
    steelDark: std({ color: '#8f969e', roughness: 0.42, metalness: 0.88, roughnessMap: brushed || null }),
    alu: std({ color: '#c9ced6', roughness: 0.4, metalness: 0.9, roughnessMap: brushed || null }),
    ic: phys({ color: '#14161a', roughness: 0.5, metalness: 0.05, clearcoat: 0.3, clearcoatRoughness: 0.5 }),
    plasticBlack: std({ color: '#1f2125', roughness: 0.5, metalness: 0, roughnessMap: grain || null }),
    plasticBlue: std({ color: '#2a68c4', roughness: 0.45, metalness: 0, roughnessMap: grain || null }),
    plasticGreen: std({ color: '#1f8a52', roughness: 0.45, metalness: 0, roughnessMap: grain || null }),
    plasticWhite: std({ color: '#e9ebee', roughness: 0.5, metalness: 0 }),
    silkWhite: std({ color: '#f1f1ea', roughness: 0.7, metalness: 0 }),
    rubberBlack: std({ color: '#131415', roughness: 0.85, metalness: 0 }),
    rubberRed: std({ color: '#b3261e', roughness: 0.75, metalness: 0 }),
    rubberYellow: std({ color: '#d1a81a', roughness: 0.75, metalness: 0 }),
    capTan: std({ color: '#a98d66', roughness: 0.6, metalness: 0 }),
    flex: std({ color: '#b8794a', roughness: 0.55, metalness: 0 }),
    glass: phys({ color: '#05070a', roughness: 0.06, metalness: 0, clearcoat: 1, clearcoatRoughness: 0.04 }),
    padGrey: std({ color: '#8b929a', roughness: 0.45, metalness: 0.7 }),
    antenna: std({ color: '#c58a4c', roughness: 0.4, metalness: 0.9 }),
    hole: std({ color: '#0b0c0e', roughness: 0.9, metalness: 0 }),
  };
  lib.dispose = () => { Object.values(lib).forEach((m) => { if (m && typeof m.dispose === 'function') m.dispose(); }); masks.forEach((m) => m.dispose()); };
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
    if (mat) mats.push(mat);
    silks.set(text, mat); return mat;
  };
  return { lib, mats, m, silkMat };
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

/** A printed circuit board: rounded outline, real drilled holes with plated annular rings, solder mask on both faces and bare glass-epoxy on the milled edge. Top face at y = 0. */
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
/** Labelled signal pins first (registry order), then grey unlabelled supply/ground pins: the header a person would see on this kind of module. */
function moduleHeader(kit, g, comp, extraGrey, x, z, label = true) {
  const sigs = comp.rows; const n = sigs.length + extraGrey;
  const tips = header(kit, g, n, x, z);
  const terminals = {};
  sigs.forEach((r, i) => {
    terminals[r.pin_name] = tips[i].clone();
    if (label) silk(kit, g, r.signal.replace(/\s.*$/, '').slice(0, 7), 6.2, 1.55, tips[i].x, 0, z + (z >= 0 ? -3.5 : 3.5));
  });
  // the pins this file knows nothing about are grey caps, so a person can see they exist and are not recorded
  for (let i = sigs.length; i < n; i += 1) box(kit, g, 0.9, 0.5, 0.9, kit.lib.padGrey, tips[i].x, tips[i].y - 0.1, tips[i].z);
  return { terminals };
}
/** A 5 mm pitch screw terminal block (KF301 style): two-level body, slotted screw heads, wire entries on the outward face. */
function terminalBlock(kit, g, n, mat, x, z, facing = -1) {
  const w = n * 5.0;
  rb(kit, g, w, 7.4, 7.8, mat, x, 0, z, 0.35);
  rb(kit, g, w, 2.6, 6.4, mat, x, 7.2, z, 0.35);
  for (let i = 0; i < n; i += 1) {
    const sx = x + (i - (n - 1) / 2) * 5.0;
    cyl(kit, g, 2.15, 0.12, kit.lib.hole, sx, 9.78, z, 24);
    cyl(kit, g, 1.75, 0.9, kit.lib.steel, sx, 9.2, z, 24);
    box(kit, g, 3.0, 0.3, 0.55, kit.lib.hole, sx, 10.05, z); box(kit, g, 0.55, 0.3, 3.0, kit.lib.hole, sx, 10.05, z);
    box(kit, g, 3.7, 3.4, 0.4, kit.lib.hole, sx, 2.2, z + facing * 3.75);
    box(kit, g, 3.4, 0.5, 0.3, kit.lib.tin, sx, 2.0, z + facing * 3.6);
    put(g, new CylinderGeometry(0.4, 0.4, 3.2, 8), kit.m(kit.lib.tin), sx - 1.25, -1.0, z + 1.2);
    put(g, new CylinderGeometry(0.4, 0.4, 3.2, 8), kit.m(kit.lib.tin), sx + 1.25, -1.0, z - 1.2);
  }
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

/** Antenna keep-out meander drawn as a texture on the module's PCB end. */
function antennaTexture() {
  const cv = canvas2d(256, 128);
  if (!cv) return null;
  const { c, g } = cv;
  g.clearRect(0, 0, 256, 128);
  g.strokeStyle = '#d8b25f'; g.lineWidth = 7; g.lineJoin = 'round';
  g.beginPath(); g.moveTo(10, 100);
  for (let i = 0; i < 5; i += 1) { const x = 24 + i * 44; g.lineTo(x, 100); g.lineTo(x, 26); g.lineTo(x + 22, 26); g.lineTo(x + 22, 100); }
  g.lineTo(250, 100); g.stroke();
  const t = new CanvasTexture(c); t.colorSpace = SRGBColorSpace; return t;
}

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
  const at = antennaTexture();
  if (at) { const am = new MeshBasicMaterial({ map: at, transparent: true, depthWrite: false }); kit.mats.push(am); const ap = new Mesh(new PlaneGeometry(7.6, 15.4), am); ap.rotation.set(-PI / 2, 0, PI / 2); ap.position.set(31.0, 0.86, 0); g.add(ap); }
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
  bake(g);
  return { group: g, anchors, pinMesh, capMesh, terminals: {}, size: { w: BOARD.w, d: BOARD.d, h: 12 } };
}

// ------------------------------------------------------------------------------------------------------------------------------ sensors and modules
function a3144(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 32, 13, '#1d4fa8', { r: 1.0, holes: [[12.4, -3.6, 1.35]] });
  const h = moduleHeader(kit, g, comp, 2, -8.5, 4.2 * F, false);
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
  pcb(kit, g, 25.5, 22.5, '#1f56b8', { r: 1.4, holes: corners(25.5, 22.5, 2.3, 1.1) });
  terminalBlock(kit, g, 2, kit.lib.plasticBlue, 0, -7.2 * F, -F);
  silk(kit, g, 'VIN+ VIN-', 9, 1.5, 0, 0, -2.0 * F);
  chip(kit, g, { x: 4.6, z: 2.2, w: 3.0, d: 3.0, h: 1.1, leads: 'gull', pitch: 0.65, mark: 'INA219', markW: 2.6 });
  rb(kit, g, 6.3, 0.9, 3.2, kit.lib.ic, -5.6, 0.1, 2.6, 0.15); box(kit, g, 1.4, 1.0, 3.3, kit.lib.tin, -8.6, 0.08, 2.6); box(kit, g, 1.4, 1.0, 3.3, kit.lib.tin, -2.6, 0.08, 2.6);
  silk(kit, g, 'R100', 3.6, 1.0, -5.6, 1.05, 2.6);
  smd(kit, g, 0.6, 5.4, { kind: 'cap', size: 1.8 }); smd(kit, g, 8.8, 5.0, { kind: 'res', size: 1.8, rot: PI / 2 });
  const h = moduleHeader(kit, g, comp, 4, 0, 9.0 * F, true);
  silk(kit, g, 'INA219', 9, 2.0, 0, 0, 0.2);
  return { group: g, terminals: h.terminals };
}

function ds18b20(kit, comp) {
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
  silk(kit, g, 'X→  Y↑', 8, 1.6, -3.0, 0, 1.8);
  const h = moduleHeader(kit, g, comp, 6, 0, 6.2 * F, true);
  return { group: g, terminals: h.terminals };
}

function inmp441(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 15, 14.5, '#8a2323', { r: 1.0, holes: [[-5.2, -4.4, 0.95], [5.2, -4.4, 0.95]] });
  rb(kit, g, 4.7, 1.2, 3.8, kit.lib.steel, 0, 0.1, -2.4, 0.3);                              // MEMS microphone can
  cyl(kit, g, 0.55, 0.05, kit.lib.hole, 0, 1.33, -2.4, 16);                                    // acoustic port
  chip(kit, g, { x: -4.4, z: 0.6, w: 2.4, d: 2.4, h: 0.9, leads: 'gull', pitch: 0.65 });
  smd(kit, g, 4.4, 0.6, { kind: 'cap', size: 1.6 });
  const h = moduleHeader(kit, g, comp, 3, 0, 5.2 * F, true);
  silk(kit, g, 'INMP441', 9, 1.8, 0, 0, 1.4);
  return { group: g, terminals: h.terminals };
}

function rc522(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 40, 60, '#1b4ea8', { r: 2.0, holes: corners(40, 60, 2.8, 1.6) });
  // printed antenna: flat copper loops on the board (an approximation; the real trace shape is not recorded)
  const loop = (w, d, th) => [[0, -d / 2, w, th], [0, d / 2, w, th], [-w / 2, 0, th, d], [w / 2, 0, th, d]].forEach(([x, z, ww, dd]) => box(kit, g, ww, 0.1, dd, kit.lib.antenna, x, 0, z - 6));
  loop(30, 26, 0.9); loop(26.4, 22.4, 0.9); loop(22.8, 18.8, 0.9); loop(19.2, 15.2, 0.9);
  chip(kit, g, { x: -7.6, z: 18.4, w: 5.0, d: 5.0, h: 0.9, leads: 'qfn', pitch: 0.5, mark: 'MFRC522', markW: 4.4 });
  rb(kit, g, 3.2, 0.8, 2.5, kit.lib.steel, 6.0, 0.1, 18.4, 0.2);                             // crystal
  [[-1.2, 18.4], [-1.2, 20.6], [11.0, 18.0], [11.0, 20.4], [-13.5, 17.0]].forEach(([x, z], i) => smd(kit, g, x, z, { kind: i % 2 ? 'cap' : 'res', size: 1.6 }));
  rb(kit, g, 6, 3.6, 3.4, kit.lib.plasticBlack, 14.0, 0.1, 21.8, 0.2);                       // inductor block
  const h = moduleHeader(kit, g, comp, 3, 0, 26.4 * F, true);
  silk(kit, g, 'RC522', 12, 3, 0, 0, 13.4);
  return { group: g, terminals: h.terminals };
}

function bts7960(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 50, 50, '#16171a', { r: 2.0, holes: corners(50, 50, 2.6, 1.6) });
  heatsink(kit, g, { w: 17, d: 19, fins: 8, finH: 12, x: -11.5, z: -3.5 });
  heatsink(kit, g, { w: 17, d: 19, fins: 8, finH: 12, x: 11.5, z: -3.5 });
  chip(kit, g, { x: 0, z: 9.4, w: 4.9, d: 3.9, h: 1.4, leads: 'gull', pitch: 1.27 });
  chip(kit, g, { x: -8, z: 11.4, w: 2.9, d: 1.6, h: 1.0, leads: 'gull', pitch: 0.95 });
  [-14, -8, 8, 14].forEach((x, i) => smd(kit, g, x, 8.0 + (i % 2) * 2.2, { kind: i % 2 ? 'cap' : 'res', size: 1.8, rot: PI / 2 }));
  elec(kit, g, 4.2, 10, -15.5, 16.4); elec(kit, g, 4.2, 10, 15.5, 16.4);
  terminalBlock(kit, g, 2, kit.lib.plasticGreen, -13, -20.4 * F, -F);
  terminalBlock(kit, g, 2, kit.lib.plasticGreen, 13, -20.4 * F, -F);
  silk(kit, g, 'B+  B−', 9, 1.8, -13, 0, -14.0 * F); silk(kit, g, 'M+  M−', 9, 1.8, 13, 0, -14.0 * F);
  const h = moduleHeader(kit, g, comp, 4, 0, 22.4 * F, true);
  silk(kit, g, 'BTS7960', 12, 2.4, 0, 0, 13.8);
  return { group: g, terminals: h.terminals };
}

function sh1106(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 36, 34, '#173f94', { r: 1.6, holes: corners(36, 34, 2.1, 1.2) });
  // the OLED panel: black frame, glossy glass (the firmware reports nothing shown, so the panel is dark), and the flex cable folding down to the board
  rb(kit, g, 31.4, 1.5, 18.6, kit.lib.plasticBlack, 0, 0, -2.6, 0.3);
  rb(kit, g, 30.0, 0.45, 17.2, kit.lib.glass, 0, 1.5, -2.6, 0.2);
  box(kit, g, 26.4, 0.04, 13.4, kit.lib.hole, 0, 1.94, -2.6);
  box(kit, g, 12, 0.18, 4.2, kit.lib.flex, 0, 1.0, 7.4);
  chip(kit, g, { x: -10.5, z: 9.6, w: 3.6, d: 2.2, h: 0.9, leads: 'gull', pitch: 0.8 });
  smd(kit, g, 9.5, 9.6, { kind: 'cap', size: 1.6 }); smd(kit, g, 12.0, 9.6, { kind: 'cap', size: 1.6 });
  const h = moduleHeader(kit, g, comp, 2, 0, 13.8 * F, true);
  return { group: g, terminals: h.terminals };
}

function leds(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  const n = Math.max(comp.rows.length, 1);
  const w = n * 9 + 8;
  pcb(kit, g, w, 20, '#1d6a43', { r: 1.4, holes: [[-w / 2 + 2.2, -7.6, 1.0], [w / 2 - 2.2, -7.6, 1.0]] });
  const hexes = ['#35d27c', '#f2a62d', '#3b82f6', '#ef4444', '#eceff3'];
  const ledMats = [];
  comp.rows.forEach((r, i) => {
    const x = (i - (n - 1) / 2) * 9;
    ledMats.push(led5(kit, g, hexes[i % hexes.length], x, -3.4));
    smd(kit, g, x, 3.4, { kind: 'res', size: 1.8, rot: PI / 2 });
    silk(kit, g, `LED${i + 1}`, 6.4, 1.7, x, 0, 1.0);
  });
  const lit = ctx?.ledStates || {};
  ledMats.forEach((m, i) => { m.emissiveIntensity = lit[i] === 1 ? 2.2 : 0; });
  const h = moduleHeader(kit, g, comp, 0, 0, 8.0 * F, true);
  return { group: g, terminals: h.terminals, ledMats };
}

function buzzer(kit, comp) {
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
  for (const z of [-4.5, 4.5]) { box(kit, g, 7, 0.8, 4.2, kit.lib.copper, -41, R + 8.2, z); put(g, new CylinderGeometry(1.0, 1.0, 1.0, 14).rotateZ(PI / 2), kit.m(kit.lib.hole), -40, R + 8.6, z); }
  for (let i = 0; i < 4; i += 1) { const a = PI / 4 + (i / 4) * PI * 2; put(g, new CylinderGeometry(1.15, 1.15, 0.7, 6).rotateZ(PI / 2), kit.m(kit.lib.steelDark), -36.2, R + Math.sin(a) * 18.4, Math.cos(a) * 18.4); }
  silkV(kit, g, 'RS-775', 22, 5, 0, R, R + 0.18);
  silkV(kit, g, 'DC MOTOR', 22, 3.2, 0, R - 5.2, R + 0.18);
  return { group: g, terminals: {}, floatY: -1.6 };
}

const BUILDERS = { a3144, ina219, ds18b20, adxl345, inmp441, rc522, bts7960, sh1106, leds, buzzer };

/** A neutral stand-in for a registry component this file has no model for: a labelled module with a header. The component is still selectable and wired. */
function generic(kit, comp, ctx) {
  const g = new Group(); const F = ctx?.facing === -1 ? -1 : 1;
  pcb(kit, g, 24, 18, '#37404c', { r: 1.2 });
  const h = moduleHeader(kit, g, comp, 2, 0, 6.2 * F, true);
  silk(kit, g, comp.short || comp.id, 14, 2.4, 0, 0, -1.0);
  return { group: g, terminals: h.terminals };
}

/** Merge every plain mesh of a part into one mesh per material: the detail stays, the draw calls do not. Instanced meshes and multi-material meshes are left as they are. */
function bake(g) {
  g.updateMatrixWorld(true);
  const inv = new Matrix4().copy(g.matrixWorld).invert();
  const meshes = []; g.traverse((o) => { if (o.isMesh && !o.isInstancedMesh && !Array.isArray(o.material)) meshes.push(o); });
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
  const fn = comp.id === 'motor' ? motor : (BUILDERS[comp.id] || generic);
  const out = fn(kit, comp, ctx);
  bake(out.group);
  out.group.updateMatrixWorld(true);
  const bb = new Box3().setFromObject(out.group);
  const c = bb.getCenter(new Vector3());
  out.group.children.forEach((ch) => { ch.position.x -= c.x; ch.position.z -= c.z; });
  Object.values(out.terminals).forEach((t) => { t.x -= c.x; t.z -= c.z; });
  out.size = { w: bb.max.x - bb.min.x, d: bb.max.z - bb.min.z, h: bb.max.y };
  return out;
}
