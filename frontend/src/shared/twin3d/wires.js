// The wires of the rig as data (millimetres, rig frame of ../twinParts.js), used twice: assembly.js draws the cables from it, and streams.js runs the
// current markers along the same lines, so a marker can never leave its wire. Order of connection from docs/hardware/ and pinmap.h; the routes, colours and
// connectors are REPRESENTATIVE: nobody has documented or checked the real ones.
import { AXIS } from '../twinParts.js';

const Z = AXIS.z, Y = AXIS.y;
/** Where wires end: heights of the pin rows and terminals (assembly.js draws the parts there). */
export const ESP = { x0: 57.33, pitch: 2.54, y: 8.6, back: -70.3, front: -93.7 };
export const MOTOR_TAB = { x: -46.4, off: 17.5 };
const HOUSING = 11.6;                                                   // a plugged connector: from the header's top to where its wire leaves

/**
 * Power wires. `path` names what flows where: 'supply' and 'return' carry the current the INA219 measures; 'motor+' and 'motor-' carry the switched motor
 * current, which nothing measures. Points run in the direction of conventional current.
 */
export const POWER_WIRES = [
  { id: 'supply-1', sub: 'w-power', path: 'supply', mat: 'wireRed', r: 1.35, pts: [[-75, 14, -67], [-71, 13, -67], [-68.5, 6, -67], [-67, 3.5, -66.8], [-65, 8.6, -66.5], [-61, 9.8, -66.46]] },
  { id: 'supply-2', sub: 'w-power', path: 'supply', mat: 'wireRed', r: 1.35, pts: [[-61, 9.8, -71.54], [-66, 8.8, -72], [-68, 3.4, -78], [-60, 2.2, -90], [-42, 2.2, -95], [-28, 2.6, -92], [-24, 8.6, -84], [-20, 9.8, -82.62]] },
  { id: 'return', sub: 'w-power', path: 'return', mat: 'wireBlack', r: 1.35, pts: [[-20, 9.8, -77.54], [-25, 8.8, -78.6], [-30, 7, -86], [-36, 5.6, -93.5], [-46, 2.4, -100], [-60, 2.2, -99.5], [-68, 3, -90], [-70.5, 11, -83.6], [-75, 14, -83]] },
  { id: 'motor-plus', sub: 'w-motor', path: 'motor+', mat: 'wireRed', r: 1.3, pts: [[-20, 9.8, -72.46], [-25, 8.6, -71], [-29, 3.2, -62], [-46.5, 2.8, -14], [-62.5, 3, 6], [-68, 6, 22], [-67, 26, Z + 14], [-61, 50, Z + 17.5], [-56, Y, Z + 17.5]] },
  { id: 'motor-minus', sub: 'w-motor', path: 'motor-', mat: 'wireBlack', r: 1.3, pts: [[-56, Y, Z - 17.5], [-61, 50, Z - 17.5], [-62, 24, Z - 14], [-55.5, 4.6, 7], [-43, 2.8, -14], [-25, 3.2, -58], [-23.6, 8.6, -66.6], [-20, 9.8, -67.38]] },
];
/** The way of the current inside the drawn motor, for the explanation only: in by one brush, along the coils under one magnet, back under the other, out. */
export const COIL_LOOP = [[-44, Y, Z + 17.5], [-34, Y, Z + 17], [-25, Y, Z + 12], [-25, Y, Z + 5.8], [-20, Y - 6, Z + 3], [-12, Y - 11.5, Z], [4, Y - 12, Z], [21, Y - 12, Z], [26.5, Y - 6, Z + 6], [26.5, Y + 6, Z + 6], [21, Y + 12, Z], [4, Y + 12, Z],
  [-12, Y + 11.5, Z], [-20, Y + 6, Z - 3], [-25, Y, Z - 5.8], [-25, Y, Z - 12], [-34, Y, Z - 17], [-44, Y, Z - 17.5]];

const row = (z, i, y = ESP.y + HOUSING) => ({ p: [ESP.x0 + i * ESP.pitch, y, z], d: [ESP.pitch, 0, 0] });
/**
 * Signal wires, one bundle per device: n wires side by side along a common route. Every station has a middle point p and the step d from one wire to the
 * next, so the wires start pin by pin, run flat together and fan out again. plug: which ends carry a plug-in connector (the others are soldered).
 */
export const SIGNAL_BUNDLES = [
  { id: 'accel', mats: ['wireRed', 'wireBlack', 'wireBlue', 'wireGreen'], plug: [false, true], at: 0, st: [{ p: [10.8, Y + 26, Z - 6.4], d: [2.16, 0, 0] }, { p: [10.8, Y + 28.5, Z - 9], d: [2, 0, 0] }, { p: [15, Y + 19, Z - 24.5], d: [1.4, 0, 0] }, { p: [23, 30, -8], d: [1.3, 0, 0] },
    { p: [30, 3, -20], d: [1.3, 0, 0] }, { p: [35.5, 2.3, -42], d: [1.3, 0, 0] }, { p: [40, 3.2, -62], d: [1.2, 0, 0.5] }, { p: [52, 22, -67], d: [1, 0.5, 0.6] }] },
  { id: 'temp', mats: ['wireBlack'], r: 1.5, plug: [false, false], st: [{ p: [-27, Y + 17.9, Z - 17.9] }, { p: [-36, Y + 15, Z - 21] }, { p: [-41, 40, -4] }, { p: [-39, 6, -18] }, { p: [-26, 2.3, -34] }, { p: [10, 1.9, -40] }, { p: [31, 2.3, -46] }, { p: [40.5, 6, -62] }, { p: [44, 16, -66] }] },
  { id: 'temp-ends', mats: ['wireRed', 'wireBlack', 'wireOrange'], plug: [false, true], at: 4, st: [{ p: [43.4, 14.6, -65.7], d: [0.7, 0, 0.35] }, { p: [47, 23, -67], d: [1, 0, 0.3] }, { p: [57, 28, -68], d: [1.5, 0, 0.2] }] },       // the three wires inside the sensor's cable
  { id: 'hall', mats: ['wireRed', 'wireBlack', 'wireGrey'], plug: [false, true], at: 7, st: [{ p: [57.2, Y + 22.8, Z], d: [0, 0, 2.54] }, { p: [57, Y + 14, Z], d: [0, 0, 1.4] }, { p: [57.2, 30, Z], d: [0, 0, 1.3] }, { p: [57, 6, Z - 1], d: [0, 0, 1.3] }, { p: [55, 2.3, 14], d: [1.2, 0, 0.4] }, { p: [48, 2.3, -16], d: [1.3, 0, 0] },
    { p: [44, 2.3, -44], d: [1.3, 0, 0] }, { p: [45, 6, -62], d: [1.2, 0, 0] }, { p: [58, 26, -67.5], d: [1.4, 0, 0.3] }] },
  { id: 'ina', mats: ['wireRed', 'wireBlack', 'wireBlue', 'wireGreen'], plug: [true, true], at: 10, st: [{ p: [-36.2, 6.6 + HOUSING, -71.5], d: [0, 0, 2.54] }, { p: [-34.5, 23, -70], d: [0, 0, 1.6] }, { p: [-28, 10, -54], d: [0.6, 0, 1.2] }, { p: [-16, 2.3, -45], d: [0, 0, 1.3] }, { p: [28, 2.3, -47], d: [0, 0, 1.3] }, { p: [47, 4, -57], d: [0.5, 0, 1.2] }, { p: [50, 13, -65.5], d: [0.6, 0, 1.2] }, { p: [70, 27, -66], d: [1.6, 0, 0.4] }] },
  { id: 'driver', mats: ['wireOrange', 'wireGrey', 'wirePurple', 'wireBlue', 'wireRed', 'wireBlack'], plug: [true, true], at: 1, front: true, st: [{ p: [27.6, 6.6 + HOUSING, -75], d: [0, 0, -2.54] }, { p: [30, 26, -78], d: [0.2, 0.2, -1.9] }, { p: [40, 30, -88], d: [0.9, 0.3, -1.1] }, { p: [55, 28, -95], d: [1.8, 0, -0.2] }] },
  { id: 'leds', mats: ['wireGreen', 'wireOrange', 'wireBlue', 'wireRed', 'wireGrey'], plug: [false, true], at: 14, st: [{ p: [65, 5.8, -61.6], d: [6.5, 0, 0] }, { p: [70, 11, -64.6], d: [5, 0, 0] }, { p: [90, 25, -66.5], d: [2.8, 0, 0] }] },
  { id: 'oled', mats: ['wireRed', 'wireBlack', 'wireBlue'], plug: [true, true], at: 19, st: [{ p: [122, 33, -29], d: [2.54, 0, 0] }, { p: [122, 24, -29], d: [2, 0, 0] }, { p: [115, 4, -34], d: [1.3, 0, 0.3] }, { p: [103, 2.3, -47], d: [1.2, 0, 0.4] }, { p: [102.5, 8, -62], d: [1.2, 0, 0] }, { p: [106, 25, -66.5], d: [2, 0, 0] }] },
  { id: 'mic', mats: ['wireRed', 'wireBlack', 'wireBlue', 'wireGreen', 'wireOrange'], plug: [true, true], at: 9, front: true, st: [{ p: [172, 44 + HOUSING - 2, Z], d: [0, 0, 2.54] }, { p: [176, 58, Z - 4], d: [0, 0.2, 1.8] }, { p: [184, 30, 8], d: [1.2, 0, 0.6] }, { p: [190, 3, -8], d: [1.3, 0, 0] }, { p: [196, 2.3, -40], d: [1.2, 0, 0] }, { p: [196, 2.3, -90], d: [1.2, 0, -0.3] }, { p: [180, 2.3, -106], d: [0.5, 0, -1.3] },
    { p: [128, 2.3, -105], d: [0, 0, -1.3] }, { p: [100, 14, -103], d: [0.8, 0.4, -1.1] }, { p: [88, 27, -98], d: [2, 0, -0.4] }] },
  { id: 'rfid', mats: ['wireRed', 'wireOrange', 'wireBlack', 'wireGreen', 'wireBlue', 'wirePurple', 'wireGrey'], plug: [true, true], at: 15, front: true, st: [{ p: [154.5, 6.6 + HOUSING, -75], d: [0, 0, -2.54] }, { p: [151, 25, -77], d: [0, 0.1, -2] }, { p: [136, 27, -88], d: [-0.5, 0.2, -1.6] }, { p: [112, 30, -97], d: [-1.8, 0.1, -0.5] }] },
];

/** Every signal wire on its own: { id, mat, r, pts, plugs: [end points that carry a connector] }. */
export function signalWires() {
  const out = [];
  for (const b of SIGNAL_BUNDLES) {
    const n = b.mats.length, k0 = (n - 1) / 2;
    b.mats.forEach((mat, k) => {
      const pts = b.st.map(({ p, d = [0, 0, 0] }) => p.map((v, i) => v + d[i] * (k - k0)));
      if (b.at !== undefined) { const j = b.front && b.st[b.st.length - 1].d[0] < 0 ? n - 1 - k : k; pts.push(row(b.front ? ESP.front : ESP.back, b.at + j).p); }
      // a wire leaves its connector straight up before it bends
      const lead = ([x, y, z]) => [x, y + 2.2, z];
      if (b.plug[1]) pts.splice(pts.length - 1, 0, lead(pts[pts.length - 1]));
      if (b.plug[0]) pts.splice(1, 0, lead(pts[0]));
      out.push({ id: `${b.id}-${k}`, sub: 'w-signal', mat, r: b.r || 0.62, pts, plugs: [b.plug[0] && pts[0], b.plug[1] && pts[pts.length - 1]].filter(Boolean) });
    });
  }
  return out;
}
export const USB_WIRE = { id: 'usb', sub: 'w-usb', mat: 'usb', r: 1.9, pts: [[38.6, 10.2, -88], [32, 9.4, -90], [24, 4, -102], [12, 3.4, -108], [4, 0.6, -112.6], [0.5, -7, -117], [-4, -13.4, -126], [-18, -14.1, -148], [-52, -14.1, -186], [-110, -14.1, -232], [-190, -14.1, -292]] };       // over the edge of the plate, then along the bench
export const HOUSING_H = HOUSING;
