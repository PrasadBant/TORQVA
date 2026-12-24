// Geometry helpers of the 3D twin: closed solids of revolution, extrusions and cables, and the collector that merges pieces into few draw calls.
// Units are millimetres in the rig frame of ../twinParts.js. An angle `a` round the shaft axis is measured from +y towards +z: y = r cos a, z = r sin a.
import { BoxGeometry, BufferAttribute, BufferGeometry, CatmullRomCurve3, CylinderGeometry, Euler, ExtrudeGeometry, Matrix4, Quaternion, Shape, TubeGeometry, Vector3 } from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';

export const D2R = Math.PI / 180;

const tmpQ = new Quaternion();
const tmpPos = new Vector3();
const tmpScl = new Vector3(1, 1, 1);
const tmpEul = new Euler();
/** Translation + rotation (degrees, XYZ) as a matrix. */
export function T(x = 0, y = 0, z = 0, rx = 0, ry = 0, rz = 0) {
  return new Matrix4().compose(tmpPos.set(x, y, z), tmpQ.setFromEuler(tmpEul.set(rx * D2R, ry * D2R, rz * D2R)), tmpScl);
}

/**
 * Solid of revolution about the x axis. profile: [[x, r, smooth?], ...] traced clockwise in the (x right, r up) plane, so outward normals point out of
 * the solid. Unlike LatheGeometry, every corner stays sharp (per-segment normals) unless the point is flagged smooth.
 */
export function revolve(profile, seg = 64, { mm = false } = {}) {
  const around = mm ? 2 * Math.PI * Math.max(...profile.map((p) => p[1])) : 1;   // mm: u and v in millimetres (surface textures keep one scale on every part); else 0..1
  const n = profile.length;
  const segN = [];
  for (let k = 0; k < n - 1; k++) {
    const [x0, r0] = profile[k], [x1, r1] = profile[k + 1];
    const dx = x1 - x0, dr = r1 - r0, l = Math.hypot(dx, dr) || 1;
    segN.push([-dr / l, dx / l]);                                   // [nx, nr]
  }
  const nAt = (k, end) => {                                        // normal of segment k at its start (end = false) or end point
    const p = end ? k + 1 : k;
    const other = end ? k + 1 : k - 1;
    if (profile[p][2] && other >= 0 && other < segN.length) { const a = segN[k], b = segN[other], l = Math.hypot(a[0] + b[0], a[1] + b[1]) || 1; return [(a[0] + b[0]) / l, (a[1] + b[1]) / l]; }
    return segN[k];
  };
  const pos = [], nor = [], uv = [], idx = [];
  let len = 0;
  const total = profile.slice(1).reduce((s, p, i) => s + Math.hypot(p[0] - profile[i][0], p[1] - profile[i][1]), 0) || 1;
  for (let k = 0; k < n - 1; k++) {
    const ends = [[profile[k], nAt(k, false), len / total]];
    len += Math.hypot(profile[k + 1][0] - profile[k][0], profile[k + 1][1] - profile[k][1]);
    ends.push([profile[k + 1], nAt(k, true), len / total]);
    const base = pos.length / 3;
    for (let i = 0; i <= seg; i++) {
      const a = (i / seg) * Math.PI * 2, c = Math.cos(a), s = Math.sin(a);
      for (const [[x, r], [nx, nr], v] of ends) { pos.push(x, r * c, r * s); nor.push(nx, nr * c, nr * s); uv.push((i / seg) * around, mm ? v * total : v); }
    }
    for (let i = 0; i < seg; i++) {
      const a0 = base + i * 2, b0 = a0 + 1, a1 = a0 + 2, b1 = a0 + 3;
      idx.push(a0, a1, b0, b0, a1, b1);
    }
  }
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(new Float32Array(pos), 3));
  g.setAttribute('normal', new BufferAttribute(new Float32Array(nor), 3));
  g.setAttribute('uv', new BufferAttribute(new Float32Array(uv), 2));
  g.setIndex(idx);
  return g;
}

/** Closed cylinder along x from x0 to x1. */
export const rod = (x0, x1, r, seg = 32, ch = 0, opt = undefined) => revolve(ch ? [[x0, 0], [x0, r - ch], [x0 + ch, r], [x1 - ch, r], [x1, r - ch], [x1, 0]] : [[x0, 0], [x0, r], [x1, r], [x1, 0]], seg, opt);
export const box = (w, h, d, r = 0) => (r > 0 ? new RoundedBoxGeometry(w, h, d, 2, r) : new BoxGeometry(w, h, d));
/** Vertical cylinder (axis y) standing on y = 0 at its base. */
export const post = (r, h, seg = 20) => new CylinderGeometry(r, r, h, seg).translate(0, h / 2, 0);
/** Swept cable through control points. */
export const cable = (pts, r, { step = 1.8, sides = 8 } = {}) => {
  const curve = new CatmullRomCurve3(pts.map((p) => new Vector3(...p)), false, 'centripetal');
  return new TubeGeometry(curve, Math.min(150, Math.max(24, Math.round(curve.getLength() / step))), r, sides, false);      // a ring every `step` mm, so bends stay round close up
};

/** Annular sector (angles in degrees) extruded along +x from x0 by `len`, centred on the shaft axis. */
export function arcSegment(rIn, rOut, a0, a1, x0, len) {
  const s = new Shape();
  s.absarc(0, 0, rOut, a0 * D2R, a1 * D2R, false);
  s.absarc(0, 0, rIn, a1 * D2R, a0 * D2R, true);
  s.closePath();
  return new ExtrudeGeometry(s, { depth: len, bevelEnabled: false, curveSegments: 28 }).rotateY(Math.PI / 2).translate(x0, 0, 0);
}

/** Collects geometry per (node, part, motor part, material, cut) and merges it at the end. */
export class Collector {
  constructor() { this.groups = new Map(); }
  add(geo, node, part, mat, m, { cut = false, sub = null } = {}) {
    if (m) geo.applyMatrix4(m);
    const key = `${node}|${part}|${sub || ''}|${mat}|${cut ? 1 : 0}`;
    if (!this.groups.has(key)) this.groups.set(key, { node, part, sub, mat, cut, geos: [] });
    this.groups.get(key).geos.push(geo);
  }
}
