// Procedural 3D assembly of the TORQVA rig (Three.js). Geometry only: no data, no animation state, no DOM. Units are millimetres in the rig frame of
// ../twinParts.js (x along the shaft, y up from the base top; the electronics side, which the front view faces, is -z). The model is ILLUSTRATIVE: the RS-775 envelope and the
// breakout boards follow their typical published sizes, the layout follows the build notes, and nothing is measured on the real rig.
//
// Solids are built closed (lathe profiles with wall thickness, extruded sections) so the cutaway can show their section faces correctly. Pieces are
// merged per (scene node, component, material), which keeps the scene to a few dozen draw calls.
import { CylinderGeometry, Group, LatheGeometry, Matrix4, Mesh, PlaneGeometry, SphereGeometry, TorusGeometry, Vector2, Vector3 } from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { AXIS, EXPLODE } from '../twinParts.js';
import { Collector, D2R, T, box, cable, post, revolve, rod } from './geometry.js';
import { LED_LIT, LED_MATS, createMaterials } from './materials.js';
import { buildDrive, buildMotor, buildMount } from './motor.js';
import { createCap } from './sectionCap.js';
import { ESP, HOUSING_H, MOTOR_TAB, POWER_WIRES, USB_WIRE, signalWires } from './wires.js';

export { LED_LIT, LED_MATS, revolve };

/** Seeded RNG for the small surface-mount parts, so the boards look the same on every load. */
function seeded(seed) { let s = seed >>> 0; return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; }; }

// ---------------------------------------------------------------- assembly

/** Nodes that turn with the shaft: their geometry is built in world space and re-centred on the shaft axis. */
export const SPIN_NODES = ['rotor', 'disc'];

function buildBase(c) {
  const add = (g, mat, m) => c.add(g, 'base', 'base', mat, m, { sub: 'b-plate' });
  add(box(380, 12, 220, 1.2), 'basePlate', T(20, -6, 0));      // 380 mm: the plate was extended on the +x side to carry the RC522 reader, the key and the microphone (layout representative)
  for (const [x, z] of [[-160, -100], [-160, 100], [200, -100], [200, 100]]) {
    add(post(10, 4, 28), 'rubber', T(x, -16, z));
    const fx = x + (x < 0 ? 8 : -8), fz = z + (z < 0 ? 8 : -8);
    add(new CylinderGeometry(3.6, 3.6, 1.6, 24), 'fastener', T(fx, 0.8, fz));     // countersunk foot screw
    add(new CylinderGeometry(1.4, 1.4, 1.7, 6), 'dark', T(fx, 0.9, fz));          // its hex socket
  }
}

function buildSensors(c) {
  // A3144 Hall sensor on a small perfboard, on an aluminium post facing the disc (magnet path at r = 30 mm, ~2.5 mm air gap)
  c.add(box(3, 100, 22, 0.6), 'hall', 'hall', 'bracket', T(59.7, 50, AXIS.z));
  c.add(box(18, 3, 22, 0.6), 'hall', 'hall', 'bracket', T(67.2, 1.5, AXIS.z));
  c.add(new CylinderGeometry(3.5, 3.5, 2.4, 6), 'hall', 'hall', 'fastener', T(70, 4.2, AXIS.z));
  c.add(box(1.6, 14, 18), 'hall', 'hall', 'pcbGreen', T(57.4, AXIS.y + 30, AXIS.z));
  c.add(box(1.6, 3.8, 4.4, 0.4), 'hall', 'hall', 'chip', T(55.8, AXIS.y + 30, AXIS.z));
  for (const dz of [-1.27, 0, 1.27]) c.add(box(0.5, 0.5, 0.4), 'hall', 'hall', 'nickel', T(56.4, AXIS.y + 27.6, AXIS.z + dz));
  for (const dz of [-6, 6]) c.add(new CylinderGeometry(1.2, 1.2, 1.2, 12).rotateZ(Math.PI / 2), 'hall', 'hall', 'fastener', T(57.4 - 1.4, AXIS.y + 34, AXIS.z + dz));

  // ADXL345 breakout on an adhesive pad on top of the can
  c.add(box(18, 1.5, 13), 'accel', 'accel', 'rubber', T(14, AXIS.y + 22.95, AXIS.z));
  c.add(box(20.5, 1.6, 15.4, 0.3), 'accel', 'accel', 'pcbPurple', T(14, AXIS.y + 24.55, AXIS.z));
  c.add(box(5, 1, 5), 'accel', 'accel', 'chip', T(14, AXIS.y + 25.85, AXIS.z));
  for (let k = 0; k < 8; k++) c.add(new CylinderGeometry(0.7, 0.7, 0.4, 10), 'accel', 'accel', 'gold', T(5.4 + k * 2.54 * 0.85, AXIS.y + 25.45, AXIS.z - 6.3));

  // DS18B20 stainless probe under a band clamp on the can (upper quarter towards the electronics, 45 degrees)
  const a = -45 * D2R, rp = 25.35;
  const py = AXIS.y + rp * Math.cos(a), pz = AXIS.z + rp * Math.sin(a);
  c.add(revolve([[-24, 0], [-24, 2.6], [-23.6, 3], [4, 3, 1], [5.2, 2.6, 1], [5.9, 1.6, 1], [6.2, 0]], 32), 'temp', 'temp', 'stainless', T(4, py, pz));
  c.add(rod(-31, -24, 3.25, 24, 0.4), 'temp', 'temp', 'rubber', T(4, py, pz));
  c.add(revolve([[-5.5, 22.35], [-5.5, 22.95], [1.5, 22.95], [1.5, 22.35], [-5.5, 22.35]], 96), 'temp', 'temp', 'stainless', T(0, AXIS.y, AXIS.z));
  c.add(box(7, 0.8, 9, 0.3), 'temp', 'temp', 'stainless', T(-2, AXIS.y + 28.7 * Math.cos(a), AXIS.z + 28.7 * Math.sin(a), a / D2R));
  c.add(box(9, 4.5, 6, 0.8), 'temp', 'temp', 'stainless', T(-2, AXIS.y + 24.6 * Math.cos(-a), AXIS.z + 24.6 * Math.sin(-a), -a / D2R));
}

/** A breakout board on four stand-offs: returns the y of the board top. */
/** Hexagonal stand-off: flat sides, so each one catches the light on its own. */
function hexPost(r, h) { const g = post(r, h, 6).toNonIndexed(); g.computeVertexNormals(); return g; }
function board(c, node, part, mat, cx, cz, w, d, lift = 5, t = 1.6, smd = 0) {
  for (const [sx, sz] of [[-1, -1], [-1, 1], [1, -1], [1, 1]]) {
    const x = cx + sx * (w / 2 - 2.6), z = cz + sz * (d / 2 - 2.6);
    c.add(hexPost(1.95, lift), node, part, 'brass', T(x, 0, z, 0, 15, 0));
    c.add(new CylinderGeometry(1.45, 1.45, 0.9, 16), node, part, 'nickel', T(x, lift + t + 0.45, z));                 // pan-head screw on the stand-off
    c.add(box(1.7, 0.25, 0.35), node, part, 'fastener', T(x, lift + t + 0.92, z, 0, 45, 0));                           // its cross recess
    c.add(box(0.35, 0.25, 1.7), node, part, 'fastener', T(x, lift + t + 0.92, z, 0, 45, 0));
  }
  // the board: a glass-epoxy core whose milled edge shows, with the solder mask (and its artwork) on both faces
  c.add(box(w, t - 0.1, d, 0.3), node, part, 'fr4', T(cx, lift + t / 2, cz));
  for (const y of [lift + t - 0.04, lift + 0.04]) c.add(box(w - 0.12, 0.08, d - 0.12), node, part, mat, T(cx, y, cz));
  // small surface-mount passives (0805-like): a dark body with tinned ends; placement is illustrative
  const R = seeded(Math.round(cx * 31 + cz * 17 + w));
  for (let k = 0; k < smd; k++) {
    const x = cx + (R() - 0.5) * (w - 8), z = cz + (R() - 0.5) * (d - 8), rot = R() < 0.5 ? 0 : 90, y = lift + t;
    c.add(box(1.4, 0.55, 1.25), node, part, R() < 0.35 ? 'ferrite' : 'chip', T(x, y + 0.28, z, 0, rot, 0));
    for (const e of [-1, 1]) c.add(box(0.4, 0.6, 1.28), node, part, 'nickel', T(x, y + 0.3, z, 0, rot, 0).multiply(T(e * 0.85, 0, 0)));
  }
  return lift + t;
}
function header(c, node, part, x, y, z, n, along = 'x') {
  const L = n * 2.54;
  c.add(box(along === 'x' ? L : 2.5, 2.5, along === 'x' ? 2.5 : L), node, part, 'dark', T(x, y + 1.25, z));
  for (let k = 0; k < n; k++) {
    const o = -L / 2 + 1.27 + k * 2.54;
    c.add(box(0.64, 6, 0.64), node, part, 'gold', T(x + (along === 'x' ? o : 0), y + 3, z + (along === 'x' ? 0 : o)));
  }
}
function screwTerminal(c, node, part, x, y, z, n, along = 'z') {
  const L = n * 5.08;
  c.add(box(along === 'z' ? 7.6 : L, 8.5, along === 'z' ? L : 7.6, 0.5), node, part, 'terminal', T(x, y + 4.25, z));
  for (let k = 0; k < n; k++) {
    const o = -L / 2 + 2.54 + k * 5.08;
    const cx = x + (along === 'z' ? 0 : o), cz = z + (along === 'z' ? o : 0);
    c.add(new CylinderGeometry(1.6, 1.6, 0.8, 16), node, part, 'nickel', T(cx, y + 8.7, cz));
    c.add(box(2.6, 0.3, 0.45), node, part, 'dark', T(cx, y + 9.02, cz, 0, 35, 0));                                    // the slot of the screw
    if (along === 'z') c.add(box(0.2, 3.6, 3.4, 0.05), node, part, 'dark', T(x - 3.82, y + 3.2, cz));                  // the opening the wire goes into
  }
}

function buildElectronics(c) {
  // INA219 breakout: shunt, chip, supply terminal block, header
  const yi = board(c, 'ina', 'ina', 'pcbBlue', -47, -69, 25.5, 22.3, 5, 1.6, 7);
  c.add(box(6.3, 1, 3.2), 'ina', 'ina', 'shield', T(-46, yi + 0.5, -63));
  c.add(box(5, 1.5, 4), 'ina', 'ina', 'chip', T(-45, yi + 0.75, -72));
  // gull-wing leads of the 8-lead package (1.27 mm pitch), soldered to the board; illustrative of the package type, not read from this board
  for (let k = 0; k < 4; k++) for (const s of [-1, 1]) {
    const x = -45 - 1.905 + k * 1.27;
    c.add(box(0.42, 0.7, 0.22), 'ina', 'ina', 'nickel', T(x, yi + 0.5, -72 + s * 2.08));
    c.add(box(0.42, 0.2, 0.9), 'ina', 'ina', 'nickel', T(x, yi + 0.1, -72 + s * 2.55));
  }
  screwTerminal(c, 'ina', 'ina', -56.5, yi, -69, 2);
  header(c, 'ina', 'ina', -36.2, yi, -69, 6, 'z');

  // BTS7960 / IBT-2: red board, finned heat sink, motor/supply terminals, logic header
  const yd = board(c, 'driver', 'driver', 'pcbRed', 5, -75, 50, 50, 5, 1.6, 6);
  c.add(box(40, 4, 44, 0.3), 'driver', 'driver', 'heatsink', T(7, yd + 2, -75));
  for (let k = 0; k < 9; k++) c.add(box(1.25, 16, 44, 0.22), 'driver', 'driver', 'heatsink', T(7 - 17.6 + k * 4.4, yd + 12, -75));
  screwTerminal(c, 'driver', 'driver', -15.5, yd, -75, 4);
  header(c, 'driver', 'driver', 27.6, yd, -75, 8, 'z');

  // ESP32-S3 DevKitC-1 class board: module with shield and antenna, two USB-C, buttons, pin headers underneath
  const yc = board(c, 'controller', 'controller', 'pcbBlack', 84, -82, 69, 26, 7, 1.6, 10);
  c.add(box(25.5, 0.8, 18, 0.2), 'controller', 'controller', 'pcbBlack', T(105.5, yc + 0.4, -82));
  c.add(box(17.6, 2.4, 15.6, 0.3), 'controller', 'controller', 'shield', T(102, yc + 2, -82));
  c.add(box(6, 0.2, 16), 'controller', 'controller', 'gold', T(114.5, yc + 0.9, -82));
  // castellated pads round the module's edge (the module type has them on both long sides and the short end; the count is illustrative)
  for (let k = 0; k < 14; k++) for (const s of [-1, 1]) c.add(box(0.9, 0.84, 0.5), 'controller', 'controller', 'gold', T(94.2 + k * 1.27, yc + 0.4, -82 + s * 9));
  for (let k = 0; k < 9; k++) c.add(box(0.5, 0.84, 0.9), 'controller', 'controller', 'gold', T(92.75, yc + 0.4, -87.1 + k * 1.27));
  for (const z of [-88, -76]) {
    c.add(box(7.4, 3.2, 9, 1.2), 'controller', 'controller', 'shield', T(53, yc + 1.6, z));                                 // USB-C receptacle
    c.add(box(0.6, 2.1, 7.4, 0.25), 'controller', 'controller', 'dark', T(49.25, yc + 1.6, z));                            // its opening
  }
  for (const z of [-92.5, -71.5]) { c.add(box(4, 1.6, 3, 0.3), 'controller', 'controller', 'shield', T(61, yc + 0.8, z)); c.add(post(0.9, 2.2, 10), 'controller', 'controller', 'dark', T(61, yc + 0.5, z)); }
  c.add(box(1.6, 0.9, 1.6), 'controller', 'controller', 'nickel', T(66, yc + 0.45, -72));
  for (const z of [ESP.front, ESP.back]) header(c, 'controller', 'controller', 84, yc, z, 22, 'x');
  // five sensor-status LEDs (LED1..LED5, GPIO 10, 11, 12, 13, 42) and the buzzer (GPIO 14) on a strip board. Each LED is its own material so the engine can light
  // it individually from the firmware-reported state; unlit unless that state says so. The LED colours are representative (the real ones are not documented).
  const ys = board(c, 'leds', 'leds', 'pcbGreen', 74, -58, 54, 10, 4);
  // 3 mm lamps (the real size is not documented): flange, body and dome in one turned shape, on two leads
  const lamp = [[0, 0], [1.9, 0], [1.9, 0.9], [1.5, 1], [1.5, 3], [1.4, 3.55], [1.06, 4.06], [0.57, 4.4], [0, 4.5]].map((q) => new Vector2(...q));
  LED_MATS.forEach((m, k) => {
    const x = 52 + k * 6.5;
    c.add(new LatheGeometry(lamp, 28), 'leds', 'leds', m, T(x, ys + 1.6, -57.4));
    for (const e of [-1, 1]) c.add(box(0.45, 1.8, 0.45), 'leds', 'leds', 'nickel', T(x + e * 1.27, ys + 0.8, -57.4));
    c.add(box(1.4, 0.5, 0.7), 'leds', 'leds', 'chip', T(x, ys + 0.3, -54.4));                                         // its series resistor
    for (const e of [-1, 1]) c.add(box(0.35, 0.52, 0.72), 'leds', 'leds', 'nickel', T(x + e * 0.62, ys + 0.3, -54.4));
  });
  c.add(revolve([[0, 0], [0, 5.8], [6.9, 5.8, 1], [7.4, 5.5, 1], [7.5, 5, 1], [7.5, 0]], 40).rotateZ(Math.PI / 2), 'buzzer', 'buzzer', 'dark', T(92, ys, -58));
  c.add(new CylinderGeometry(1.1, 1.1, 0.3, 14), 'buzzer', 'buzzer', 'chip', T(92, ys + 7.55, -58));                          // its sound port
  // SH1106 OLED on a small stand, tilted back and facing the front. The screen is drawn dark: the firmware does not send what the screen shows.
  const ox = 122, tilt = T(ox, 20, -43.4, 18), on = (g, mat, x, y, z) => c.add(g.applyMatrix4(T(x, y, z)).applyMatrix4(tilt), 'oled', 'oled', mat);
  // folded aluminium stand: foot, and an upright with the tilt of the display
  c.add(box(38, 2, 22, 0.8), 'oled', 'oled', 'bracket', T(ox, 1, -38));
  on(box(38, 38, 1.6, 0.6), 'bracket', 0, -0.6, 5.6);
  for (const x of [-14, 14]) { c.add(new CylinderGeometry(2.4, 2.4, 1.3, 24), 'oled', 'oled', 'fastener', T(ox + x, 2.6, -31)); c.add(new CylinderGeometry(1.2, 1.2, 1.4, 6), 'oled', 'oled', 'dark', T(ox + x, 2.62, -31)); }
  on(box(35.4, 33.5, 1.5, 0.3), 'pcbBlue', 0, 0, 0);
  for (const x of [-15.2, 15.2]) for (const y of [-14.2, 14.2]) {                                                    // four screws through spacers
    on(new CylinderGeometry(1.5, 1.5, 4, 14).rotateX(Math.PI / 2), 'brass', x, y, 2.8);
    on(new CylinderGeometry(1.7, 1.7, 1, 18).rotateX(Math.PI / 2), 'nickel', x, y, -1.2);
  }
  on(box(34.5, 23, 1.5, 0.25), 'glass', 0, 1.5, -1.5);                                                               // the display glass
  on(box(14, 4.6, 0.25), 'insulator', 0, -12.2, -0.95);                                                              // its flat cable, folded to the back
  on(box(12, 2.5, 2.5), 'dark', 0, 14.6, 2);
  for (let k = 0; k < 4; k++) on(box(0.64, 0.64, 7), 'gold', -3.81 + k * 2.54, 14.6, 3.4);

  buildSupply(c);
}

/** 24 V supply: a folded sheet-metal case with a louvred lid, screws, a rating label and a terminal strip under a clear guard. Its real type is not documented. */
function buildSupply(c) {
  const add = (g, mat, m) => c.add(g, 'psu', 'psu', mat, m), X = -120, D = -75;
  add(box(80, 33, 50, 0.9), 'psu', T(X, 16.5, D));                                                                   // body
  add(box(81.4, 2.2, 51.4, 0.8), 'psu', T(X, 34.2, D));                                                              // lid, a little wider than the body, with a seam under it
  for (const s of [-1, 1]) add(box(81.2, 8, 0.8, 0.3), 'psu', T(X, 30.6, D + s * 25.35));                            // its folded edges
  for (let r = 0; r < 3; r++) for (let k = 0; k < 13; k++) add(box(2.2, 0.3, 11), 'vent', T(X - 30 + k * 4.4, 35.25, D - 15 + r * 15));            // three rows of slots in the lid
  for (let k = 0; k < 7; k++) add(box(0.3, 14, 2.4), 'vent', T(X - 40.05, 17, D - 15 + k * 5));                       // air inlet on the end
  for (const x of [-35, 35]) for (const z of [-25.9, 25.9]) add(new CylinderGeometry(2, 2, 0.9, 20).rotateX(Math.PI / 2), 'nickel', T(X + x, 30.6, D + z));
  for (const x of [-34, 34]) add(new CylinderGeometry(1.6, 1.6, 0.6, 18), 'nickel', T(X + x, 35.5, D + 21));
  add(new PlaneGeometry(46, 17.25).rotateY(Math.PI), 'labelPSU', T(X - 6, 15, D - 25.15));
  // terminal strip in a recess of the end, with barriers between the screws
  add(box(4.4, 13, 44, 0.5), 'dark', T(X + 42, 12.6, D));
  for (let k = 0; k < 6; k++) add(box(5.4, 9, 1, 0.2), 'dark', T(X + 43.6, 14.5, D - 20 + k * 8));
  for (let k = 0; k < 5; k++) { const z = D - 16 + k * 8; add(box(1.2, 6, 5.6, 0.2), 'nickel', T(X + 44.4, 14, z)); add(new CylinderGeometry(1.9, 1.9, 1.2, 18).rotateZ(Math.PI / 2), 'nickel', T(X + 45.4, 14, z)); add(box(0.3, 2.8, 0.5), 'dark', T(X + 46.05, 14, z, 40)); }
}

/** RC522 RFID reader, the RFID key (own node: the engine slides it to the reader for a reported event) and the INMP441 microphone. Layout representative. */
const RFID_C = [172, -75], MIC_C = [172, 25];
function buildRfidAndMic(c) {
  // RC522: blue 40 x 60 mm board on four stand-offs, MFRC522 chip, printed antenna loops, crystal, 8-pin header, silkscreen
  const [rx, rz] = RFID_C;
  const yr = board(c, 'rfid', 'rfid', 'pcbBlue', rx, rz, 40, 60, 5, 1.6, 8);
  c.add(box(5.2, 0.9, 5.2, 0.3), 'rfid', 'rfid', 'chip', T(rx + 4, yr + 0.45, rz + 14));
  for (let k = 0; k < 8; k++) for (const s of [-1, 1]) {                                          // QFN pads (illustrative count)
    c.add(box(0.3, 0.2, 0.7), 'rfid', 'rfid', 'nickel', T(rx + 4 - 2.45 + k * 0.7, yr + 0.1, rz + 14 + s * 2.7));
  }
  [[30, 44], [26, 40], [22, 36]].forEach(([w, d]) => {                                              // antenna: three concentric printed loops (copper under the mask)
    const t = 0.7, cx = rx - 3, cz = rz - 4;
    for (const s of [-1, 1]) {
      c.add(box(w, 0.12, t), 'rfid', 'rfid', 'copper', T(cx, yr + 0.07, cz + s * (d / 2)));
      c.add(box(t, 0.12, d), 'rfid', 'rfid', 'copper', T(cx + s * (w / 2), yr + 0.07, cz));
    }
  });
  c.add(box(3.4, 1.3, 1.8, 0.3), 'rfid', 'rfid', 'shield', T(rx + 10, yr + 0.65, rz + 22));        // 27.12 MHz crystal
  header(c, 'rfid', 'rfid', rx - 17.5, yr, rz, 8, 'z');                                             // 8-pin header on the west short edge, towards the controller
  c.add(new PlaneGeometry(13, 3.25).rotateX(-Math.PI / 2).rotateY(Math.PI), 'rfid', 'rfid', 'silkRC522', T(rx + 6, yr + 0.15, rz + 4.5));

  // RFID key: a blue fob with a metal ring, lying on the plate at rest. Its node is moved by the engine; the geometry is built around the node origin.
  const kz = -20;
  c.add(box(30, 5, 44, 2.2), 'rfidKey', 'rfidKey', 'keyBlue', T(rx, 2.5, kz));
  c.add(box(14, 5, 10, 2.2), 'rfidKey', 'rfidKey', 'keyBlue', T(rx, 2.5, kz - 25));                           // the tab the ring passes through
  c.add(new CylinderGeometry(2.4, 2.4, 5.2, 18), 'rfidKey', 'rfidKey', 'dark', T(rx, 2.5, kz - 26));          // its hole
  c.add(new TorusGeometry(6.5, 0.9, 10, 32).rotateX(Math.PI / 2), 'rfidKey', 'rfidKey', 'nickel', T(rx, 4.4, kz - 31));   // key ring
  c.add(new CylinderGeometry(9.5, 9.5, 0.5, 40), 'rfidKey', 'rfidKey', 'shield', T(rx, 5.15, kz + 4));          // moulded label disc over the tag antenna
  c.add(new CylinderGeometry(6.2, 6.2, 0.6, 40), 'rfidKey', 'rfidKey', 'keyBlue', T(rx, 5.2, kz + 4));

  // INMP441: small board on an aluminium post, facing the motor (-x): MEMS microphone package with its acoustic port, 6-pin header along the top edge
  const [mx, mz] = MIC_C;
  c.add(box(26, 2.5, 22, 0.8), 'mic', 'mic', 'bracket', T(mx, 1.25, mz));                           // foot plate
  c.add(post(2, 26, 18), 'mic', 'mic', 'alu', T(mx, 2.5, mz));
  const yb = 36;                                                                                    // board centre height
  c.add(box(1.6, 13.5, 14, 0.3), 'mic', 'mic', 'pcbPurple', T(mx, yb, mz));                          // vertical board, faces -x
  c.add(box(1.0, 3.8, 4.7, 0.3), 'mic', 'mic', 'shield', T(mx - 1.3, yb + 1, mz));                   // microphone package
  c.add(new CylinderGeometry(0.55, 0.55, 0.3, 14).rotateZ(Math.PI / 2), 'mic', 'mic', 'glass', T(mx - 1.9, yb + 1, mz));   // acoustic port
  for (let k = 0; k < 6; k++) c.add(box(0.64, 3, 0.64), 'mic', 'mic', 'gold', T(mx, yb + 6.75 + 1.5 - 0.2, mz - 6.35 + k * 2.54));
  c.add(box(2.5, 1.6, 15.2), 'mic', 'mic', 'dark', T(mx, yb + 6.55, mz));                           // header body
  c.add(new PlaneGeometry(10, 2.5).rotateY(-Math.PI / 2), 'mic', 'mic', 'silkINMP441', T(mx - 0.85, yb - 3.2, mz));
}

/** The wires of wires.js with what holds them at their ends: ferrules, fork lugs, insulated push-on connectors, jumper housings. */
function buildHarness(c) {
  const add = (g, sub, mat, m) => c.add(g, 'harness', 'harness', mat, m, { sub });
  const along = (x0, x1, r, seg = 18) => rod(x0, x1, r, seg, 0.2);
  for (const w of POWER_WIRES) {
    add(cable(w.pts, w.r), w.sub, w.mat);
    for (const [x, y, z] of [w.pts[0], w.pts[w.pts.length - 1]]) {
      if (y === AXIS.y) {                                                       // motor blade: push-on connector in an insulating sleeve
        add(box(7.6, 5.8, 0.5, 0.15), w.sub, 'tinned', T(MOTOR_TAB.x + 1, y, z - 0.62)); add(box(7.6, 0.5, 1.8, 0.15), w.sub, 'tinned', T(MOTOR_TAB.x + 1, y + 2.75, z)); add(box(7.6, 0.5, 1.8, 0.15), w.sub, 'tinned', T(MOTOR_TAB.x + 1, y - 2.75, z));
        add(along(-57.5, -49, 2.1, 22), w.sub, w.mat, T(0, y, z));
      } else if (x === -75) { add(box(4.6, 5, 0.7, 0.2), w.sub, 'tinned', T(-73.9, y, z, 90)); add(along(-73.4, -68.8, 1.95), w.sub, w.mat, T(0, y - 0.3, z, 0, 0, 0)); }      // fork lug under the screw of the supply
      else { add(along(x - 4.4, x + 0.2, 1.75), w.sub, w.mat, T(0, y - 0.15, z)); add(along(x, x + 3, 0.85, 12), w.sub, 'tinned', T(0, y, z)); }                                // wire-end ferrule
    }
  }
  for (const w of signalWires()) {
    add(cable(w.pts, w.r, { step: 3, sides: 6 }), w.sub, w.mat);
    for (const [x, y, z] of w.plugs) add(box(2.42, HOUSING_H, 2.42, 0.25), w.sub, 'dark', T(x, y - HOUSING_H / 2 + 2.5, z));                  // jumper housing pushed over its pin
  }
  // USB: moulded plug in the port of the board, strain relief, cable
  const [ux, uy, uz] = USB_WIRE.pts[0];
  add(box(9.4, 6.2, 11.4, 1.6), 'w-usb', 'usb', T(ux + 5, uy, uz)); add(along(ux - 5, ux + 0.6, 2.7), 'w-usb', 'usb', T(0, uy - 0.1, uz)); add(cable(USB_WIRE.pts, USB_WIRE.r), 'w-usb', 'usb');
  add(box(3, 2.3, 8.2, 0.9), 'w-usb', 'shield', T(ux + 10.2, uy, uz));
}

/**
 * Build the rig. Returns the root group, its scene nodes (explode / spin transforms), the merged meshes with their component ids, the section-cap
 * meshes for the cutaway, the materials it created and a dispose() that frees everything it owns.
 */
export function buildRig({ clipping = null, clippingPlane = null } = {}) {
  // clipping: { motor, section, none, active } planes (see TwinEngine). Every material gets two planes, the motor plane (or `none` for parts the motor section
  // must not cut) and the whole-assembly section plane, so cut and uncut parts share their shader programs. `clippingPlane` alone: the motor section only.
  const planes = clipping || (clippingPlane ? { motor: clippingPlane, section: null, none: null } : null);
  const c = new Collector();
  buildMotor(c); buildDrive(c); buildMount(c); buildBase(c); buildSensors(c); buildElectronics(c); buildRfidAndMic(c); buildHarness(c);
  const marks = { tGeometry: performance.now() };

  const root = new Group(); root.name = 'torqva-rig';
  const nodes = {};
  for (const name of Object.keys(EXPLODE)) {
    const g = new Group(); g.name = name;
    g.userData.base = SPIN_NODES.includes(name) ? new Vector3(0, AXIS.y, AXIS.z) : new Vector3();
    g.position.copy(g.userData.base);
    nodes[name] = g; root.add(g);
  }
  const meshes = [], caps = [], materials = [], geometries = [];
  const library = createMaterials();
  marks.tTextures = performance.now();
  const unshift = new Matrix4().makeTranslation(0, -AXIS.y, -AXIS.z);
  for (const { node, part, sub, mat, cut, geos } of c.groups.values()) {
    for (const g of geos) {                                            // shared corners are kept: a third of the memory of loose triangles
      for (const k of Object.keys(g.attributes)) if (!['position', 'normal', 'uv'].includes(k)) g.deleteAttribute(k);
      if (!g.index) g.setIndex(Array.from({ length: g.attributes.position.count }, (_, i) => i));
    }
    const geo = mergeGeometries(geos, false);
    geos.forEach((g) => g.dispose());
    if (SPIN_NODES.includes(node)) geo.applyMatrix4(unshift);
    geo.computeBoundingBox(); geo.computeBoundingSphere();
    const m = library.make(mat);
    const clip = planes ? [cut ? planes.motor : planes.none, planes.section].filter(Boolean) : [];
    if (clip.length) { m.clippingPlanes = clip; m.clipShadows = true; }   // a removed part casts no shadow either
    m.userData.baseColor = m.color.clone();
    const mesh = new Mesh(geo, m);
    mesh.name = sub || part;
    mesh.castShadow = node !== 'harness' || sub !== 'w-signal';       // the thin signal wires lie on the plate: their shadow would cost a pass and not be seen
    mesh.receiveShadow = true;
    mesh.userData = { part, sub, node, mat, cut };
    nodes[node].add(mesh);
    meshes.push(mesh); materials.push(m); geometries.push(geo);
    // a cut closed solid shows its section face (sectionCap.js). Every solid gets one when the whole assembly can be cut; the cables (open tubes)
    // get none, so a cut cable shows no false section face
    if (clip.length && (cut || (planes.section && node !== 'harness'))) {
      const cm = createCap(library.capColor(mat), clip, planes.active);
      const cap = new Mesh(geo, cm); cap.visible = false; cap.userData = { part, sub, node, cap: true, cut };
      nodes[node].add(cap); caps.push(cap); materials.push(cm);
    }
  }
  c.groups.clear();
  return {
    root, nodes, meshes, caps, materials, marks, library,
    dispose() { geometries.forEach((g) => g.dispose()); materials.forEach((m) => m.dispose()); library.dispose(); },
  };
}
