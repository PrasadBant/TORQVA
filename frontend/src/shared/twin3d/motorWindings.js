// Enamelled wire of the armature (REPRESENTATIVE: turns, wire size and connection of the real motor are not known) and the swept-wire helper the motor uses
// for its leads and springs. One coil sits on each tooth: a single-tooth coil stays inside its own wedge of the rotor, so neighbouring coils cannot cross.
import { BufferAttribute, BufferGeometry, Vector3 } from 'three';
import { MOTOR as M, SLOTS } from './motorSpec.js';
import { D2R } from './geometry.js';

/**
 * Round wire swept along points, with analytic normals. up: a direction (or a function of the point index) the ring frame is built from, so turns do not
 * twist. closed: the path is a loop; otherwise both ends are capped, so the wire is a closed solid and a section through it shows no hole.
 */
export function sweep(pts, r, sides, { closed = false, up = [1, 0, 0] } = {}) {
  const n = pts.length, pos = [], nor = [], uv = [], idx = [];
  const P = pts.map((p) => new Vector3(...p)), t = new Vector3(), n1 = new Vector3(), n2 = new Vector3(), u = new Vector3(), q = new Vector3();
  const frames = [];
  let len = 0;
  const rows = closed ? n + 1 : n;
  for (let i = 0; i < rows; i++) {
    const k = i % n;
    const a = P[closed ? (k - 1 + n) % n : Math.max(k - 1, 0)], b = P[closed ? (k + 1) % n : Math.min(k + 1, n - 1)];
    t.subVectors(b, a).normalize();
    u.set(...(typeof up === 'function' ? up(k) : up));
    n1.copy(u).addScaledVector(t, -u.dot(t)).normalize(); n2.crossVectors(t, n1);
    if (i) len += P[k].distanceTo(P[(i - 1) % n]);
    frames.push([n1.clone(), n2.clone(), t.clone()]);
    for (let j = 0; j <= sides; j++) {
      const w = ((j % sides) / sides) * Math.PI * 2, c = Math.cos(w), s = Math.sin(w);
      q.set(0, 0, 0).addScaledVector(n1, c).addScaledVector(n2, s);
      pos.push(P[k].x + q.x * r, P[k].y + q.y * r, P[k].z + q.z * r); nor.push(q.x, q.y, q.z); uv.push(len, (j / sides) * 2 * Math.PI * r);
    }
  }
  const W = sides + 1;
  for (let i = 0; i < rows - 1; i++) for (let j = 0; j < sides; j++) {
    const a = i * W + j, b = a + W;
    idx.push(a, a + 1, b, b, a + 1, b + 1);
  }
  if (!closed) {
    for (const [row, dir] of [[0, -1], [rows - 1, 1]]) {
      const base = pos.length / 3, c = P[row], d = frames[row][2];
      pos.push(c.x, c.y, c.z); nor.push(d.x * dir, d.y * dir, d.z * dir); uv.push(0, 0);
      for (let j = 0; j < sides; j++) {
        const o = (row * W + j) * 3;
        pos.push(pos[o], pos[o + 1], pos[o + 2]); nor.push(d.x * dir, d.y * dir, d.z * dir); uv.push(r * Math.cos((j / sides) * 2 * Math.PI), r * Math.sin((j / sides) * 2 * Math.PI));
      }
      for (let j = 0; j < sides; j++) { const a = base + 1 + j, b = base + 1 + ((j + 1) % sides); if (dir > 0) idx.push(base, a, b); else idx.push(base, b, a); }
    }
  }
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(new Float32Array(pos), 3));
  g.setAttribute('normal', new BufferAttribute(new Float32Array(nor), 3));
  g.setAttribute('uv', new BufferAttribute(new Float32Array(uv), 2));
  g.setIndex(idx);
  return g;
}

/** Seeded, so the coils look the same on every load. */
function seeded(seed) { let s = seed >>> 0; return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; }; }

export const WIRE = { d: 0.76, pitch: 0.84, neck: 2.2, uFirst: 7.3, uLast: 11.9 };

/** A point in the frame of the tooth at angle `a` (degrees): x along the shaft, u out along the tooth, v across it. */
export function toothPoint(a, x, u, v) { const c = Math.cos(a * D2R), s = Math.sin(a * D2R); return [x, u * c - v * s, u * s + v * c]; }

/** One turn: a loop round the tooth neck at radial height u, half width hv, its end turns bulging past the core ends. */
function turn(a, u, hv, x0, x1, ends, R) {
  const pts = [], rc = Math.min(1.5, hv - 0.2), j = () => (R() - 0.5) * 0.06;
  const du = j(), tilt = (R() - 0.5) * 0.1;
  const nSide = 5, nCorner = 5, nEnd = 7;
  const put = (x, v, lift) => pts.push(toothPoint(a, x, u + du + lift + tilt * (v / hv), v));
  for (const side of [1, -1]) {                                        // side 1: the run at v = +hv towards +x, then the front end; side -1: back again and the rear end
    const from = side > 0 ? x0 + rc : x1 - rc, to = side > 0 ? x1 - rc : x0 + rc;
    for (let i = 0; i < nSide; i++) put(from + (to - from) * (i / nSide), side * hv + j() * 0.5, 0);
    const xe = side > 0 ? x1 : x0, out = side > 0 ? 1 : -1, b = side > 0 ? ends.front : ends.rear;
    for (let i = 0; i < nCorner; i++) { const w = (i / nCorner) * Math.PI / 2; put(xe - out * rc * (1 - Math.sin(w)), side * (hv - rc + rc * Math.cos(w)), 0); }
    for (let i = 0; i < nEnd; i++) {
      const v = side * (hv - rc) * (1 - (2 * i) / nEnd), k = 1 - (v / hv) ** 2;
      put(xe + out * b * k, v, b * 0.55 * k);                            // the end turn swells outwards and lifts a little, as hand-wound coils do
    }
    for (let i = 0; i < nCorner; i++) { const w = (i / nCorner) * Math.PI / 2; put(xe - out * rc * (1 - Math.cos(w)), -side * (hv - rc + rc * Math.sin(w)), 0); }
  }
  return pts;
}

/** All coils as a list of closed wire loops, one geometry each. */
export function windingGeometries(sides = 6) {
  const out = [], { d, pitch, neck, uFirst, uLast } = WIRE, half = Math.tan((180 / SLOTS) * D2R);
  const coreX0 = M.core.x0 - 0.65, coreX1 = M.core.x1 + 0.65;      // clear of the end insulators
  for (let k = 0; k < SLOTS; k++) {
    const a = (k * 360) / SLOTS, R = seeded(97 + k * 13);
    const ends = { front: 0.3 + R() * 0.25, rear: 0.45 + R() * 0.3 };
    for (let layer = 0; layer < 6; layer++) {
      const hv = neck + 0.32 + d / 2 + layer * pitch;
      const x0 = coreX0 - 0.15 - d / 2 - layer * pitch * 0.98, x1 = coreX1 + 0.15 + d / 2 + layer * pitch * 0.9;
      for (let u = uFirst + (layer % 2) * pitch * 0.5; u <= uLast; u += pitch) {
        if (hv + d / 2 + 0.2 > u * half) continue;                        // this layer would reach into the neighbour's slot half
        const grow = 0.55 + 0.45 * ((u - uFirst) / (uLast - uFirst));
        const pts = turn(a, u, hv, x0, x1, { front: ends.front * grow, rear: ends.rear * grow }, R);
        out.push(sweep(pts, d / 2, sides, { closed: true, up: toothPoint(a, 0, 1, 0) }));
      }
    }
  }
  return out;
}
