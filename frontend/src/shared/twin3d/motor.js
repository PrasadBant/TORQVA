// The RS-775 class motor, its hub and disc, and its mount, built procedurally. Outside dimensions come from motorSpec.js; everything inside the can is
// REPRESENTATIVE and drawn for understanding only. Every solid is closed with outward normals (the section faces of sectionCap.js depend on it), openings
// are real openings, and visible edges are bevelled so they catch the light. UVs are millimetres: u along the finish, v across it.
import { BufferAttribute, BufferGeometry, ShapeUtils, Vector2 } from 'three';
import { AXIS } from '../twinParts.js';
import { MOTOR as M, SLOTS } from './motorSpec.js';
import { D2R, T } from './geometry.js';
import { WIRE, sweep, toothPoint, windingGeometries } from './motorWindings.js';

// ---------------------------------------------------------------- solid builders

const dist = (a, b) => Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2] || 0);
const lerp = (a, b, f) => [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f];

/**
 * A list of triangles with UVs. finish() turns it into an indexed geometry: outward winding, sharp edges kept, elsewhere smooth normals weighted by face
 * area and corner angle. It runs on typed arrays because it handles every turned and pressed part of the motor while the page is opening.
 */
function soup() {
  const P = [], U = [];
  const tri = (a, b, c, ua, ub, uc) => { P.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]); U.push(ua[0], ua[1], ub[0], ub[1], uc[0], uc[1]); };
  return {
    tri,
    quad(a, b, c, d, ua, ub, uc, ud) { tri(a, b, c, ua, ub, uc); tri(a, c, d, ua, uc, ud); },
    finish(crease = 35) {
      const corners = P.length / 3, ids = weld(P);
      // faces: collapsed ones (a closed opening, a point on the axis) are left out
      const tris = [], N = new Float64Array(corners), L = new Float64Array(corners / 3), W = new Float64Array(corners);
      let volume = 0;
      for (let f = 0; f < corners / 3; f++) {
        const i = f * 3, o = f * 9;
        if (ids[i] === ids[i + 1] || ids[i + 1] === ids[i + 2] || ids[i] === ids[i + 2]) continue;
        const ax0 = P[o], ay = P[o + 1], az = P[o + 2], bx = P[o + 3], by = P[o + 4], bz = P[o + 5], cx = P[o + 6], cy = P[o + 7], cz = P[o + 8];
        const ux = bx - ax0, uy = by - ay, uz = bz - az, vx = cx - ax0, vy = cy - ay, vz = cz - az;
        const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx, l = Math.sqrt(nx * nx + ny * ny + nz * nz);
        if (l < 1e-9) continue;
        volume += ax0 * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx);
        N[i] = nx; N[i + 1] = ny; N[i + 2] = nz; L[f] = l;
        // weight at each corner: corner angle times area, so a quad counts the same however its diagonal runs (no ripples on uneven grids)
        const wx = cx - bx, wy = cy - by, wz = cz - bz, lu = Math.sqrt(ux * ux + uy * uy + uz * uz), lv = Math.sqrt(vx * vx + vy * vy + vz * vz), lw = Math.sqrt(wx * wx + wy * wy + wz * wz);
        const A = angle((ux * vx + uy * vy + uz * vz) / (lu * lv)), B = angle(-(ux * wx + uy * wy + uz * wz) / (lu * lw));
        W[i] = A; W[i + 1] = B; W[i + 2] = Math.PI - A - B;
        tris.push(f);
      }
      // the faces at each point, as one flat list
      const points = ids.reduce((m, v) => Math.max(m, v), -1) + 1, start = new Uint32Array(points + 1), at = new Uint32Array(tris.length * 3);
      for (const f of tris) for (let i = 0; i < 3; i++) start[ids[f * 3 + i] + 1] += 1;
      for (let k = 0; k < points; k++) start[k + 1] += start[k];
      const fill = start.slice();
      for (const f of tris) for (let i = 0; i < 3; i++) at[fill[ids[f * 3 + i]]++] = f * 3 + i;
      const flip = volume < 0 ? -1 : 1, order = flip < 0 ? [0, 2, 1] : [0, 1, 2], cos = Math.cos(crease * D2R);
      const pos = [], nor = [], uv = [], index = new Uint32Array(tris.length * 3), first = new Int32Array(points).fill(-1), next = [];
      let o = 0;
      for (const f of tris) for (const i of order) {
        const c = f * 3 + i, id = ids[c], n = f * 3, fx = N[n], fy = N[n + 1], fz = N[n + 2];
        let x = 0, y = 0, z = 0;
        for (let k = start[id]; k < start[id + 1]; k++) {
          const e = at[k], g = Math.floor(e / 3) * 3, gx = N[g], gy = N[g + 1], gz = N[g + 2];
          if (fx * gx + fy * gy + fz * gz > cos * L[f] * L[g / 3]) { x += gx * W[e]; y += gy * W[e]; z += gz * W[e]; }
        }
        const l = (Math.sqrt(x * x + y * y + z * z) || 1) * flip; x /= l; y /= l; z /= l;
        const s = U[c * 2], t = U[c * 2 + 1];
        let v = first[id];                                            // share a corner that already has this normal and texture position
        while (v >= 0 && (Math.abs(nor[v * 3] - x) + Math.abs(nor[v * 3 + 1] - y) + Math.abs(nor[v * 3 + 2] - z) > 1e-4 || Math.abs(uv[v * 2] - s) + Math.abs(uv[v * 2 + 1] - t) > 1e-4)) v = next[v];
        if (v < 0) { v = next.length; next.push(first[id]); first[id] = v; pos.push(P[c * 3], P[c * 3 + 1], P[c * 3 + 2]); nor.push(x, y, z); uv.push(s, t); }
        index[o++] = v;
      }
      const g = new BufferGeometry();
      g.setAttribute('position', new BufferAttribute(new Float32Array(pos), 3));
      g.setAttribute('normal', new BufferAttribute(new Float32Array(nor), 3));
      g.setAttribute('uv', new BufferAttribute(new Float32Array(uv), 2));
      g.setIndex(new BufferAttribute(index, 1));
      return g;
    },
  };
}
const angle = (cos) => Math.acos(Math.max(-1, Math.min(1, cos)));

/** Number of the point at each corner of a flat xyz list; corners closer than about 0.0005 mm are one point (open-addressed hash table). */
function weld(P) {
  const n = P.length / 3, size = 2 ** Math.ceil(Math.log2(Math.max(8, n * 2))), mask = size - 1, table = new Int32Array(size).fill(-1), ids = new Int32Array(n), Q = new Int32Array(n * 3);
  let count = 0;
  for (let i = 0; i < n; i++) {
    const x = Math.round(P[i * 3] * 2000), y = Math.round(P[i * 3 + 1] * 2000), z = Math.round(P[i * 3 + 2] * 2000);
    let h = (Math.imul(x, 73856093) ^ Math.imul(y, 19349663) ^ Math.imul(z, 83492791)) & mask;
    for (;;) {
      const k = table[h];
      if (k < 0) { table[h] = count; Q[count * 3] = x; Q[count * 3 + 1] = y; Q[count * 3 + 2] = z; ids[i] = count++; break; }
      if (Q[k * 3] === x && Q[k * 3 + 1] === y && Q[k * 3 + 2] === z) { ids[i] = k; break; }
      h = (h + 1) & mask;
    }
  }
  return ids;
}

/** Joins successive rings of equal length (each a closed loop). caps: close the two ends with a fan (convex sections only). swap: u runs across the rings. */
function loft(rings, { caps = false, swap = false, crease = 35 } = {}) {
  const s = soup(), n = rings[0].length;
  const round = rings.map((r) => { const l = [0]; for (let j = 1; j <= n; j++) l.push(l[j - 1] + dist(r[j - 1], r[j % n])); return l; });
  const uRef = round.reduce((a, b) => (b[n] > a[n] ? b : a));          // one u scale for all rings, so the texture does not shear
  let v = 0;
  const uvAt = (j, w) => (swap ? [w, uRef[j]] : [uRef[j], w]);
  for (let i = 0; i < rings.length - 1; i++) {
    const a = rings[i], b = rings[i + 1], v1 = v + dist(a[0], b[0]) || v + 1e-3;
    for (let j = 0; j < n; j++) { const k = (j + 1) % n; s.quad(a[j], b[j], b[k], a[k], uvAt(j, v), uvAt(j, v1), uvAt(j + 1, v1), uvAt(j + 1, v)); }
    v = v1;
  }
  if (caps) for (const [r, rev] of [[rings[0], false], [rings[rings.length - 1], true]]) {
    const c = [0, 1, 2].map((k) => r.reduce((t, p) => t + p[k], 0) / n), face = (p) => [p[1] + p[0], p[2]];
    for (let j = 0; j < n; j++) { const a = r[j], b = r[(j + 1) % n]; if (rev) s.tri(c, b, a, face(c), face(b), face(a)); else s.tri(c, a, b, face(c), face(a), face(b)); }
  }
  return s.finish(crease);
}

/** Solid of revolution about the x axis from [[x, r], ...] (ending on the axis, or a closed loop). map moves the points before the normals are made. */
function lathe(profile, seg = 64, { map = (p) => p, crease = 35 } = {}) {
  return loft(profile.map(([x, r]) => Array.from({ length: seg }, (_, j) => map([x, r * Math.cos((j / seg) * 2 * Math.PI), r * Math.sin((j / seg) * 2 * Math.PI)]))), { crease });
}
/** A ring of rectangular section with chamfered edges. */
const band = (x0, x1, r0, r1, ch, seg = 72) => lathe([[x0 + ch, r0], [x1 - ch, r0], [x1, r0 + ch], [x1, r1 - ch], [x1 - ch, r1], [x0 + ch, r1], [x0, r1 - ch], [x0, r0 + ch], [x0 + ch, r0]], seg);

/** A curved bar: chamfered rectangle (x0..x1, r0..r1) swept from angle a0 to a1 (degrees), its two ends bevelled. */
function arcBar(x0, x1, r0, r1, a0, a1, b, step = 4) {
  const section = (i) => [[x0 + i + b, r0 + i], [x1 - i - b, r0 + i], [x1 - i, r0 + i + b], [x1 - i, r1 - i - b], [x1 - i - b, r1 - i], [x0 + i + b, r1 - i], [x0 + i, r1 - i - b], [x0 + i, r0 + i + b]];
  const d = (b / ((r0 + r1) / 2)) / D2R, n = Math.max(1, Math.ceil((a1 - a0 - 2 * d) / step));
  const cols = [[a0, b * 0.7], ...Array.from({ length: n + 1 }, (_, i) => [a0 + d + ((a1 - a0 - 2 * d) * i) / n, 0]), [a1, b * 0.7]];
  return loft(cols.map(([a, inset]) => section(inset).map(([x, r]) => [x, r * Math.cos(a * D2R), r * Math.sin(a * D2R)])), { caps: true, swap: true });
}

/** Offset of a closed outline towards its left by d (mitred): inwards for an outline that runs anticlockwise, into the material for a clockwise hole. */
function offsetLoop(pts, d) {
  const n = pts.length, norm = (a, b) => { const x = b[0] - a[0], y = b[1] - a[1], l = Math.hypot(x, y) || 1; return [-y / l, x / l]; };
  return pts.map((p, i) => {
    const a = norm(pts[(i + n - 1) % n], p), c = norm(p, pts[(i + 1) % n]), k = Math.max(0.35, 1 + a[0] * c[0] + a[1] * c[1]);
    return [p[0] + ((a[0] + c[0]) / k) * d, p[1] + ((a[1] + c[1]) / k) * d];
  });
}
const wound = (pts, ccw) => ((ShapeUtils.area(pts.map((p) => new Vector2(...p))) > 0) === ccw ? pts : [...pts].reverse());

/** An outline (with optional holes) in (p, q) extruded from w0 to w1 with bevelled edges. map(w, p, q) places it. */
function prism(outline, w0, w1, b, map, holes = []) {
  const loops = [wound(outline, true), ...holes.map((h) => wound(h, false))];
  const s = soup(), inner = loops.map((l) => offsetLoop(l, b));
  const stations = [[w0, inner], [w0 + b, loops], [w1 - b, loops], [w1, inner]];
  loops.forEach((loop, li) => {
    const n = loop.length, u = [0];
    for (let j = 1; j <= n; j++) u.push(u[j - 1] + Math.hypot(loop[j % n][0] - loop[j - 1][0], loop[j % n][1] - loop[j - 1][1]));
    for (let i = 0; i < 3; i++) {
      const [wa, A] = stations[i], [wb, B] = stations[i + 1];
      for (let j = 0; j < n; j++) {
        const k = (j + 1) % n;
        s.quad(map(wa, ...A[li][j]), map(wb, ...B[li][j]), map(wb, ...B[li][k]), map(wa, ...A[li][k]), [u[j], wa], [u[j], wb], [u[j + 1], wb], [u[j + 1], wa]);
      }
    }
  });
  const flat = inner.flat(), v = inner.map((l) => l.map((p) => new Vector2(...p)));
  for (const f of ShapeUtils.triangulateShape(v[0], v.slice(1))) {
    let [a, c, d] = f.map((i) => flat[i]);
    if ((c[0] - a[0]) * (d[1] - a[1]) - (c[1] - a[1]) * (d[0] - a[0]) < 0) [c, d] = [d, c];
    s.tri(map(w0, ...a), map(w0, ...c), map(w0, ...d), a, c, d);
    s.tri(map(w1, ...a), map(w1, ...d), map(w1, ...c), a, d, c);
  }
  return s.finish();
}
const alongX = (w, p, q) => [w, p, q];
const circle = (p, q, r, n = 24) => Array.from({ length: n }, (_, i) => [p + r * Math.cos((i / n) * 2 * Math.PI), q + r * Math.sin((i / n) * 2 * Math.PI)]);

/**
 * A wall with rounded openings, as ONE closed solid: the can, the end cap, the disc and the bracket. stations(u) lists, along the wall, matching points of
 * the outer and inner skin ({ s, o, i }); u is the other direction (angle round the axis, or width). lanes are the openings: centre c(u) on the s axis and
 * half width half(u), 0 where there is none. Each strip between two openings is lofted over u; the walls of an opening join the two skins.
 */
function sheet({ cols, stations, lanes = [], map, wrap = true, bevel = 0.25, uScale = 1 }) {
  const s = soup();
  const column = (u, ci) => {
    const st = stations(u), edge = !wrap && (ci === 0 || ci === cols.length - 1);
    const at = (x) => {
      let k = 0;
      while (k < st.length - 2 && st[k + 1].s < x) k++;
      const a = st[k], b = st[k + 1], f = (x - a.s) / (b.s - a.s || 1);
      return [lerp(a.o, b.o, f), lerp(a.i, b.i, f)];
    };
    const open = lanes.map((l) => { const h = l.half(u), c = l.c(u); return { c, h: h > 0.02 ? h : 0, b: Math.min(bevel, h > 0.02 ? h : 0) }; });
    const P = (q) => map(u, q);
    const loops = [];
    for (let g = 0; g <= lanes.length; g++) {
      const below = open[g - 1], above = open[g];
      const rows = st.filter((p) => open.filter((l) => l.c < p.s).length === g).map((p) => p.s);
      if (below) rows.unshift(below.c + below.h + below.b);
      if (above) rows.push(above.c - above.h - above.b);
      const skins = rows.map((x) => { const [o, i] = at(x); const t = Math.hypot(o[0] - i[0], o[1] - i[1]), e = edge ? bevel / t : 0; return { s: x, o: lerp(o, i, e), i: lerp(i, o, e) }; });
      const loop = skins.map((r, k) => ({ p: P(r.o), v: r.s, lane: k === skins.length - 1 && above ? g : -1 }));
      const wall = (l, x, order) => { const [o, i] = at(x), t = Math.hypot(o[0] - i[0], o[1] - i[1]) || 1; return order.map((d) => lerp(o, i, (d < 0 ? t + d : d) / t)); };
      if (above) for (const q of wall(above, above.c - above.h, [above.b, -above.b || t0])) loop.push({ p: P(q), v: above.c, lane: g });
      for (let k = skins.length - 1; k >= 0; k--) loop.push({ p: P(skins[k].i), v: skins[k].s + 0.001, lane: k === 0 && below ? g - 1 : -1 });
      if (below) for (const q of wall(below, below.c + below.h, [-below.b || t0, below.b])) loop.push({ p: P(q), v: below.c, lane: g - 1 });
      loops.push({ loop, n: skins.length });
    }
    return { loops, open };
  };
  const data = cols.map(column);
  for (let i = 0; i < cols.length - 1; i++) {
    const A = data[i], B = data[i + 1], u0 = cols[i] * uScale, u1 = cols[i + 1] * uScale;
    A.loops.forEach(({ loop }, g) => {
      const other = B.loops[g].loop;
      for (let j = 0; j < loop.length; j++) {
        const k = (j + 1) % loop.length, lane = loop[j].lane;
        if (lane >= 0 && !A.open[lane].h && !B.open[lane].h) continue;
        s.quad(loop[j].p, other[j].p, other[k].p, loop[k].p, [u0, loop[j].v], [u1, other[j].v], [u1, other[k].v], [u0, loop[k].v]);
      }
    });
  }
  if (!wrap) for (const [d, rev] of [[data[0], false], [data[data.length - 1], true]]) {
    for (const { loop, n } of d.loops) {
      const inner = loop.findIndex((p, k) => k >= n && p.lane === -1 && Math.abs((p.v % 1) - (loop[n - 1].v + 0.001) % 1) < 1e-6);
      const I = (k) => loop[inner + (n - 1 - k)];
      for (let k = 0; k < n - 1; k++) {
        const q = [loop[k], loop[k + 1], I(k + 1), I(k)];
        if (rev) q.reverse();
        s.quad(...q.map((p) => p.p), ...q.map((p) => [p.p[0], p.p[1]]));
      }
    }
  }
  return s.finish();
}
const t0 = -1e-9;   // "the whole wall thickness" for a wall with no bevel

/** Columns of a sheet: even steps, plus fine steps round the rounded end of every opening. ends: [centre, half straight span, radius of the end] in u units. */
function columns(u0, u1, step, ends, min) {
  const keep = [u0, u1];                                                 // the ends of the openings come first: losing one would leave a spike
  for (const [c, span, R] of ends) for (const side of [-1, 1]) for (let k = 7; k >= 0; k--) keep.push(c + side * (span + R * Math.sin((k / 7) * (Math.PI / 2))));
  const n = Math.ceil((u1 - u0) / step);
  for (let i = 1; i < n; i++) keep.push(u0 + ((u1 - u0) * i) / n);
  const list = [];
  for (const u of keep) if (u >= u0 && u <= u1 && !list.some((v) => Math.abs(v - u) < min)) list.push(u);
  return list.sort((a, b) => a - b);
}
const turnTo = (a, b) => ((((a - b) % 360) + 540) % 360) - 180;
/** Half width of obround openings at angle a: centres `at` (degrees), straight half span (degrees), end radius R on the radius rc (mm). */
const slotHalf = (at, span, R, rc) => (a) => {
  for (const c of at) { const d = Math.max(0, Math.abs(turnTo(a, c)) - span) * D2R * rc; if (d < R) return Math.sqrt(R * R - d * d); }
  return 0;
};
const slotEnds = (at, span, R, rc) => at.flatMap((c) => [-360, 0, 360].map((w) => [c + w, span, R / rc / D2R]));
const polar = (a, [x, r]) => [x, r * Math.cos(a * D2R), r * Math.sin(a * D2R)];
const station = (list) => { let s = 0; return list.map(([ox, or, ix, ir], k) => { if (k) s += Math.hypot(ox - list[k - 1][0], or - list[k - 1][1]); return { s, o: [ox, or], i: [ix, ir] }; }); };
const sAt = (st, axis, value) => { for (let k = 0; k < st.length - 1; k++) { const a = st[k].o[axis], b = st[k + 1].o[axis]; if (a !== b && (value - a) * (value - b) <= 0) return st[k].s + (st[k + 1].s - st[k].s) * ((value - a) / (b - a)); } return 0; };

/** Socket-head screw head, axis +x from 0 to h: chamfered, with a real hexagon socket. */
function socketHead(r, h, af, depth, map, n = 36) {
  const hex = (grow) => (j) => (af / 2 + grow) / Math.cos(((((j / n) * 360) % 60) - 30) * D2R);
  const ring = (x, rad) => Array.from({ length: n }, (_, j) => { const a = (j / n) * 2 * Math.PI, q = typeof rad === 'function' ? rad(j) : rad; return map([x, q * Math.cos(a), q * Math.sin(a)]); });
  return loft([ring(0, 0), ring(0, r - 0.3), ring(0.3, r), ring(h - 0.45, r), ring(h - 0.1, r - 0.25), ring(h, r - 0.5), ring(h, hex(0.18)), ring(h - 0.18, hex(0)), ring(h - depth, hex(0)), ring(h - depth - 0.3, 0)]);
}

// ---------------------------------------------------------------- the motor

const ax = () => T(0, AXIS.y, AXIS.z);                                   // parts built round the shaft axis
const SCREW_AT = [90, -90];                                              // the two M4 holes (and the terminals) lie on the z axis

/** The drawn-steel can, its rolled rear lip, the slotted front face and the boss of the front bearing, in one solid. */
function canGeometry() {
  const { r, wall, corner } = M.can, ri = r - wall, fx = M.faceX, bx = M.backX, cx = fx - corner, cr = r - corner, br = M.boss.r, b1 = M.boss.x1;
  const list = [[bx, r - 0.65, bx, ri - 0.3], [bx + 0.08, r - 0.4, bx + 0.25, ri - 0.3], [bx + 0.3, r - 0.14, bx + 0.45, ri - 0.22], [bx + 0.7, r, bx + 0.8, ri],
    [bx + 2.4, r, bx + 2.4, ri], [bx + 2.75, r - 0.28, bx + 2.75, ri], [bx + 3.25, r - 0.28, bx + 3.25, ri], [bx + 3.6, r, bx + 3.6, ri], [-22.5, r, -22.5, ri], [-11, r, -11, ri]];
  for (let k = 0; k <= 6; k++) { const a = (k / 6) * (Math.PI / 2); list.push([cx + corner * Math.sin(a), cr + corner * Math.cos(a), cx + (corner - wall) * Math.sin(a), cr + (corner - wall) * Math.cos(a)]); }
  const ix = fx - wall, f = 0.85;
  list.push([fx, 17.4, ix, 17.4], [fx, 10.4, ix, 10.4]);
  for (let k = 0; k <= 4; k++) { const a = (k / 4) * (Math.PI / 2); list.push([fx + f - f * Math.cos(a), br + f - f * Math.sin(a), ix + Math.max(0, k - 2) * 0.18, br + f - (k * (f + br - 8.05)) / 4]); }
  list.push([b1 - 0.55, br, b1 - 0.55, 8.05], [b1 - 0.12, br - 0.28, b1 - 0.2, 8.05], [b1, br - 0.55, b1 - 0.02, 8.07]);
  const st = station(list);
  const { sideSlots: V, faceSlots: F, screws: S } = M;
  const sideR = V.w / 2, sideSpan = ((V.len - V.w) / 2 / r) / D2R, faceSpan = F.deg / 2, faceR = F.w / 2;
  const nearHole = (a) => SCREW_AT.some((c) => Math.abs(turnTo(a, c)) < 14);
  const slot = slotHalf(F.at, faceSpan, faceR, F.r), hole = slotHalf(SCREW_AT, 0, S.r + 0.05, S.at), side = slotHalf(V.at, sideSpan, sideR, r);
  const sSide = sAt(st, 0, V.x), sSlot = sAt(st, 1, F.r), sHole = sAt(st, 1, S.at);
  const cols = columns(-180, 180, 3, [...slotEnds(F.at, faceSpan, faceR, F.r), ...slotEnds(SCREW_AT, 0, S.r + 0.05, S.at), ...slotEnds(V.at, sideSpan, sideR, r)], 0.25);
  return sheet({ cols, stations: () => st, map: polar, uScale: D2R * r, lanes: [{ c: () => sSide, half: side }, { c: (a) => (nearHole(a) ? sHole : sSlot), half: (a) => (nearHole(a) ? hole(a) : slot(a)) }] });
}

/** The pressed rear cover: bearing boss, plate with four curved slots and two terminal openings, stepped rim held inside the can. */
function endCapGeometry() {
  const x0 = M.rearBoss.x0, br = M.rearBoss.r, out = M.backX + 0.1, inn = out + 1.2;
  const st = station([[x0, 3.4, x0 + 0.6, 3.4], [x0, br - 0.6, x0 + 0.6, 7.9], [x0 + 0.18, br - 0.18, x0 + 0.62, 8.05], [x0 + 0.6, br, x0 + 0.9, 8.05], [out - 0.6, br, out - 0.3, 8.05],
    [out - 0.25, br + 0.15, out + 0.5, 8.05], [out - 0.05, br + 0.45, inn - 0.1, 8.3], [out, br + 0.9, inn, 9.3], [out, 11.2, inn, 11.2], [out, 19.35, inn, 19.35], [out + 0.12, 19.65, inn, 19.7], [out + 0.65, 19.72, inn, 19.75], [out + 0.72, 20.05, inn, 20.05]]);
  const { capSlots: C, terminals: K } = M;
  const R = C.w / 2, span = C.deg / 2 - (R / C.r) / D2R, tr = 0.9, tSpan = 8.5;
  const s1 = sAt(st, 1, C.r), s2 = sAt(st, 1, K.at);
  const cols = columns(-180, 180, 4, [...slotEnds(C.at, span, R, C.r), ...slotEnds(SCREW_AT, tSpan, tr, K.at)], 0.25);
  return sheet({ cols, stations: () => st, map: polar, uScale: D2R * 14, bevel: 0.3, lanes: [{ c: () => s1, half: slotHalf(C.at, span, R, C.r) }, { c: () => s2, half: slotHalf(SCREW_AT, tSpan, tr, K.at) }] });
}

function bearing(add, node, id, [x0, x1]) {
  const cut = { cut: true };
  add(band(x0, x1, 6.6, M.bearings.r, 0.3), node, id, 'bearingSteel', cut);
  add(band(x0, x1, M.shaft.r + 0.04, 4.0, 0.25, 48), node, id, 'bearingSteel', cut);
  for (const x of [x0 + 0.35, x1 - 0.65]) add(band(x, x + 0.3, 4.03, 6.57, 0.08, 56), node, id, 'bearingShield', cut);
  const mid = (x0 + x1) / 2, br = 1.24;
  for (let k = 0; k < 8; k++) {
    const profile = Array.from({ length: 9 }, (_, i) => [-br * Math.cos((i / 8) * Math.PI), br * Math.sin((i / 8) * Math.PI)]);
    add(lathe(profile, 14, { map: ([x, y, z]) => toothPoint(k * 45 + 10, mid + x, 5.3 + y, z), crease: 60 }), node, id, 'bearingSteel', cut);
  }
}

/** Blade terminals, their moulded insulators, the polarity mark, the brush card and the two brushes with holder, spring and lead. */
function rearGear(add) {
  const cut = { cut: true };
  const out = M.backX + 0.1;
  for (const a of SCREW_AT) {
    const s = Math.sign(a), z = s * M.terminals.at, x0 = M.terminals.x0, w = M.terminals.w / 2, t = M.terminals.t / 2;
    const blade = [[-32.8, -w], [-32.8, w], [x0 + 1.6, w], [x0 + 0.6, w - 0.35], [x0 + 0.1, w - 1.1], [x0, 0.6], [x0, -0.6], [x0 + 0.1, -w + 1.1], [x0 + 0.6, -w + 0.35], [x0 + 1.6, -w]];
    add(prism(blade, z - t, z + t, 0.08, (q, x, y) => [x, y, q], [circle(x0 + 2.4, 0, 0.9, 20)]), 'rearBell', 'm-terminals', 'tinned');
    add(prism([[-4, z - 2.1], [-3.2, z - 2.6], [3.2, z - 2.6], [4, z - 2.1], [4, z + 1.6], [3.2, z + 2.1], [-3.2, z + 2.1], [-4, z + 1.6]], out - 1.7, out - 0.03, 0.3, alongX,
      [[[-w - 0.06, z - t - 0.04], [w + 0.06, z - t - 0.04], [w + 0.06, z + t + 0.04], [-w - 0.06, z + t + 0.04]]]), 'rearBell', 'm-endcap', 'moulded', cut);
    // brush: a carbon block whose face follows the commutator, in a folded brass guide, pushed by a coil spring, with its flexible lead to the blade
    const rc = M.commutator.r + 0.05, hw = M.brushes.d / 2, bx = M.brushes.x, bw = M.brushes.w / 2;
    const face = Array.from({ length: 9 }, (_, i) => { const v = -hw + (i / 8) * 2 * hw; return [Math.sqrt(rc * rc - v * v), v]; });
    const radial = (w2, u, v) => toothPoint(a, w2, u, v);
    add(prism([...face, [11, hw], [11, -hw]], bx - bw, bx + bw, 0.3, radial), 'rearBell', 'm-brushes', 'carbon');
    for (const side of [-1, 1]) {
      const v0 = side * (hw + 0.06), v1 = side * (hw + 0.4), xa = bx - bw - 0.3, xb = bx + bw + 0.3;
      add(prism([[7.6, xa], [15.3, xa], [15.3, xb], [7.6, xb]], Math.min(v0, v1), Math.max(v0, v1), 0.1, (v, u, x) => radial(x, u, v), [[[9.2, bx - 1.7], [14.3, bx - 1.7], [14.3, bx + 1.7], [9.2, bx + 1.7]]]), 'rearBell', 'm-brushes', 'brass');
    }
    add(prism([[14.9, -hw - 0.4], [15.35, -hw - 0.4], [15.35, hw + 0.4], [14.9, hw + 0.4]], bx - bw - 0.3, bx + bw + 0.3, 0.12, radial), 'rearBell', 'm-brushes', 'brass');
    add(prism([[14.9, -1], [15.35, -1], [15.35, 1], [14.9, 1]], inn() - 0.05, bx - bw - 0.25, 0.15, radial), 'rearBell', 'm-brushes', 'brass');
    const coil = Array.from({ length: 97 }, (_, i) => { const f = i / 96, w2 = f * 5.5 * 2 * Math.PI; return radial(bx + 1.35 * Math.cos(w2), 11.3 + f * 3.3, 1.35 * Math.sin(w2)); });
    add(sweep(coil, 0.26, 6, { up: radial(0, 1, 0) }), 'rearBell', 'm-brushes', 'spring');
    add(sweep(spline([radial(bx - 1.5, 9.8, s * hw), radial(bx - 3.6, 10.8, s * 3.6), radial(bx - 5.6, 14, s * 3.4), radial(-32.2, 17.2, s * 1.4), radial(-33, 17.4, 0.2 * s)], 40), 0.55, 8, { up: [0, 1, 1] }), 'rearBell', 'm-brushes', 'brass');
  }
  add(band(inn() + 0.03, inn() + 1.25, 9.4, 19.4, 0.3, 80), 'rearBell', 'm-endcap', 'moulded', cut);
  add(lathe([[out - 0.16, 0], [out - 0.16, 0.6], [out - 0.08, 0.85], [out - 0.03, 0.85], [out - 0.03, 0]], 20, { map: ([x, y, z]) => toothPoint(108, x, M.terminals.at + y, z) }), 'rearBell', 'm-endcap', 'redMark', cut);
}
const inn = () => M.backX + 1.3;                                         // inner face of the end cap plate

/** Catmull-Rom through control points, as plain points. */
function spline(c, n) {
  return Array.from({ length: n + 1 }, (_, i) => {
    const f = (i / n) * (c.length - 1), k = Math.min(Math.floor(f), c.length - 2), t = f - k;
    const p0 = c[Math.max(k - 1, 0)], p1 = c[k], p2 = c[k + 1], p3 = c[Math.min(k + 2, c.length - 1)];
    return [0, 1, 2].map((d) => 0.5 * (2 * p1[d] + (p2[d] - p0[d]) * t + (2 * p0[d] - 5 * p1[d] + 4 * p2[d] - p3[d]) * t * t + (3 * p1[d] - p0[d] - 3 * p2[d] + p3[d]) * t * t * t));
  });
}

/** Local (u out along the tooth at angle a, v across) to the (y, z) plane of the lamination. */
const toYZ = (a, u, v) => toothPoint(a, 0, u, v).slice(1);
const at = (a, r, off) => toYZ(a + off, r, 0);
const HUB = 6.8;
/** The boundary of one slot, from the tip of the tooth at angle a to the tip of the next tooth: the lamination outline and the slot liner both follow it. */
function slotPath(a) {
  const n = WIRE.neck, b = a + 360 / SLOTS, e = Math.asin(n / HUB) / D2R + 5;
  const bottom = Array.from({ length: 6 }, (_, i) => at(a, HUB, e + ((360 / SLOTS - 2 * e) * i) / 5));
  return [at(a, 14, 31), toYZ(a, 12.2, n), toYZ(a, 7.5, n), ...bottom, toYZ(b, 7.5, -n), toYZ(b, 12.2, -n), at(b, 14, -31)];
}

function rotor(add) {
  const { core, commutator: C, shaft: S } = M;
  const pitch = 360 / SLOTS, outline = [];
  for (let k = 0; k < SLOTS; k++) {
    const a = k * pitch;
    for (let i = 0; i <= 14; i++) { const off = -31 + (62 * i) / 14; outline.push(at(a, i === 0 || i === 14 ? core.r - 0.25 : core.r, off)); }
    outline.push(...slotPath(a));
  }
  add(prism(outline, core.x0, core.x1, 0.3, alongX, [circle(0, 0, S.r, 32)]), 'rotor', 'm-armature', 'laminate');
  for (const [a, b] of [[core.x0 - 0.62, core.x0 - 0.02], [core.x1 + 0.02, core.x1 + 0.62]]) add(prism(offsetLoop(wound(outline, true), 0.35), a, b, 0.15, alongX, [circle(0, 0, 3.45, 32)]), 'rotor', 'm-armature', 'slotLiner');
  for (let k = 0; k < SLOTS; k++) {
    const path = slotPath(k * pitch);
    // an open line: its two ends are moved square to their own segment, not mitred round the back to each other
    const off = (d) => { const last = path.length - 1; return offsetLoop(path, d).map((p, i) => { if (i && i < last) return p; const [a, b] = i ? [path[last - 1], path[last]] : [path[0], path[1]], l = dist(a, b); return [path[i][0] - ((b[1] - a[1]) / l) * d, path[i][1] + ((b[0] - a[0]) / l) * d]; }); };
    add(prism([...off(-0.04), ...off(-0.24).reverse()], core.x0 - 0.66, core.x1 + 0.66, 0.06, alongX), 'rotor', 'm-armature', 'slotLiner');
  }
  for (const g of windingGeometries()) add(g, 'rotor', 'm-windings', 'wire');

  // commutator: separate copper bars on a moulded core, undercut insulation between them, a hooked riser on each for the two coil ends
  for (let k = 0; k < SLOTS; k++) {
    const a = k * pitch + pitch / 2;
    add(arcBar(C.x0, C.x1, 3.6, C.r, a - pitch / 2 + 3.3, a + pitch / 2 - 3.3, 0.25, 6), 'rotor', 'm-commutator', 'commutatorCu');
    add(arcBar(C.x0 + 0.1, C.x1 - 0.1, 3.55, 4.75, a + pitch / 2 - 3.1, a + pitch / 2 + 3.1, 0.1, 6), 'rotor', 'm-commutator', 'insulator');
    add(prism([[5.2, -1.2], [7.4, -1.2], [7.4, 1.2], [5.2, 1.2]], C.x1 - 0.95, C.x1 - 0.05, 0.2, (w, u, v) => toothPoint(a, w, u, v)), 'rotor', 'm-commutator', 'commutatorCu');
    add(arcBar(C.x1 - 2.1, C.x1 - 0.8, 6.95, 7.45, a - 9, a + 9, 0.15, 6), 'rotor', 'm-commutator', 'commutatorCu');
    for (const s of [-1, 1]) {
      const tooth = a + s * pitch / 2, p = (x, r, d) => toothPoint(a + s * d, x, r, 0);
      add(sweep(spline([p(C.x1 - 1.5, 6.55, 2), p(-18, 6.5, 6), p(-14, 7.0, 13), toothPoint(tooth, core.x0 - 1.15, 7.45, -s * 2.9)], 28), WIRE.d / 2, 6, { up: toothPoint(a, 0, 1, 0) }), 'rotor', 'm-windings', 'wire');
    }
  }
  add(band(C.x0 - 0.7, C.x1 + 0.3, S.r + 0.02, 3.58, 0.2, 48), 'rotor', 'm-commutator', 'insulator');
  add(band(C.x0 - 0.7, C.x0 - 0.05, 3.4, 5.0, 0.2, 48), 'rotor', 'm-commutator', 'insulator');
  add(band(C.x1 + 0.3, core.x0 - 0.64, S.r + 0.02, 3.4, 0.2, 48), 'rotor', 'm-commutator', 'insulator');

  const r = S.r;
  add(lathe([[S.x0, 0], [S.x0, r - 0.5], [S.x0 + 0.5, r], [30.45, r], [30.6, r - 0.28], [31.35, r - 0.28], [31.5, r], [S.x1 - 0.5, r], [S.x1, r - 0.5], [S.x1, 0]], 48), 'rotor', 'm-shaft', 'shaftSteel');
}

export function buildMotor(c) {
  const add = (g, node, sub, mat, o = {}) => c.add(g, node, sub === 'm-shaft' ? 'shaft' : 'motor', mat, ax(), { sub, ...o });
  const cut = { cut: true };
  const { ring, magnets: G, can } = M;

  add(canGeometry(), 'can', 'm-can', 'canSteel', cut);
  // the lip of the can is crimped over the end cap in four places
  for (const a of [22, 158, 202, 338]) add(arcBar(M.backX - 0.38, M.backX + 0.07, 17.9, can.r - can.wall - 0.32, a - 6, a + 6, 0.14, 3), 'can', 'm-can', 'canSteel', cut);
  add(arcBar(ring.x0, ring.x1, can.r + 0.03, ring.r, ring.gapAt + ring.gapDeg / 2, ring.gapAt + 360 - ring.gapDeg / 2, 0.35, 3), 'ring', 'm-ring', 'ringSteel', cut);

  for (const a of G.at) add(arcBar(G.x0, G.x1, G.rIn, G.rOut, a - G.arcDeg / 2, a + G.arcDeg / 2, 0.6, 4), 'stator', 'm-magnets', 'ferrite', cut);
  for (const a of [90, 270]) {                                           // spring clips that push the two magnets apart against the can
    const h = (180 - G.arcDeg) / 2 - 0.2;
    add(arcBar(3, 9, 18.9, 19.45, a - h, a + h, 0.15, 4), 'stator', 'm-magnets', 'spring', cut);
  }

  add(endCapGeometry(), 'rearBell', 'm-endcap', 'capSteel', cut);
  bearing(add, 'bearFront', 'm-bearing-front', M.bearings.front);
  bearing(add, 'bearRear', 'm-bearing-rear', M.bearings.rear);
  rearGear(add);
  rotor(add);

  // two M4 socket-head screws through the bracket into the face
  for (const a of SCREW_AT) {
    const z = Math.sign(a) * M.screws.at, shift = ([x, y, q]) => [x, y, q + z];
    add(lathe([[28.1, 0], [28.1, 1.6], [28.5, 1.95], [35.9, 1.95], [35.9, 0]], 24, { map: shift }), 'screws', 'm-screws', 'fastener');
    add(lathe([[35.15, 2.15], [35.65, 2.15], [35.8, 2.3], [35.8, 3.95], [35.55, 4.2], [35.15, 4.2], [35.02, 4.05], [35.02, 2.3], [35.15, 2.15]], 40, { map: shift }), 'screws', 'm-screws', 'fastener');
    add(socketHead(3.5, 4, 3, 2.2, ([x, y, q]) => [35.82 + x, y, q + z]), 'screws', 'm-screws', 'fastener');
  }
}

// ---------------------------------------------------------------- hub, disc and magnet

/** Hub, disc and magnet on the shaft (component `shaft`, node `disc`). */
export function buildDrive(c) {
  const add = (g, mat, sub = 's-disc') => c.add(g, 'disc', 'shaft', mat, ax(), { sub });
  const r = M.shaft.r + 0.05;
  add(arcBar(38.2, 44.78, r, 9, -177.5, 177.5, 0.45, 5), 'alu');        // split clamping hub
  add(socketHead(2.4, 1.5, 2, 1.1, ([x, y, z]) => toothPoint(-52, 41.5 + y, 8.75 + x, z)), 'fastener');   // its clamp screw

  const front = 49.8, back = 44.8, deep = front - 0.55;
  const st = station([[front - 0.3, r, back + 0.3, r], [front, r + 0.35, back, r + 0.35], [front, 11.4, back, 11.4], [front, 11.8, back, 11.8], [deep, 12.25, back, 12.25], [deep, 16.6, back, 16.6], [front, 17.05, back, 17.05],
    [front, 17.5, back, 17.5], [front, 36, back, 36], [front, 36.3, back, 36.3], [front - 0.3, 36.6, back, 36.6], [front, 36.9, back, 36.9], [front, 39.1, back, 39.1], [front - 0.65, 40, back + 0.65, 40]]);
  const balance = [30, 90, 150, -150, -90, -30], R1 = 3, R2 = 3.05;
  const cols = columns(-180, 180, 3, [...slotEnds(balance, 0, R1, 22), ...slotEnds([0], 0, R2, 30)], 0.2);
  const s1 = sAt(st, 1, 22), s2 = sAt(st, 1, 30);
  add(sheet({ cols, stations: () => st, map: polar, uScale: D2R * 40, bevel: 0.4, lanes: [{ c: () => s1, half: slotHalf(balance, 0, R1, 22) }, { c: () => s2, half: slotHalf([0], 0, R2, 30) }] }), 'alu');
  const seat = ([x, y, z]) => [x, y + 30, z];
  add(lathe([[back + 0.1, 0], [back + 0.1, 3], [48.9, 3], [48.9, 0]], 32, { map: seat }), 'alu');               // floor of the pocket
  add(lathe([[48.9, 0], [48.9, 2.7], [49.2, 2.95], [50.9, 2.95], [51.25, 2.6], [51.3, 0]], 32, { map: seat }), 'nickel', 's-magnet');   // the magnet
}

// ---------------------------------------------------------------- mount

/** Angle bracket and rear cradle (component `base`). */
export function buildMount(c) {
  const br = (g, mat = 'bracket') => c.add(g, 'bracket', 'base', mat, undefined, { sub: 'b-bracket' });
  // one 4 mm plate: foot, bend (inner radius 2, outer 6) and upright with rounded top corners, the bore for the boss and the two screw holes
  const half = 31.5, bore = 9.3, hole = 2.2;
  const plate = (z) => {
    const e = Math.max(0, Math.abs(z) - (half - 6)), top = 92 - (6 - Math.sqrt(Math.max(0, 36 - e * e)));
    const list = [[-5, 0.7, -5, 3.3], [-4.3, 0, -4.3, 4], [12, 0, 12, 4], [29, 0, 29, 4]];
    for (let k = 1; k <= 8; k++) { const a = (k / 8) * (Math.PI / 2); list.push([29 + 6 * Math.sin(a), 6 - 6 * Math.cos(a), 29 + 2 * Math.sin(a), 6 - 2 * Math.cos(a)]); }
    const st = station(list);
    const s6 = st[st.length - 1].s;
    for (const y of [20, 40, 75, top - 0.7]) st.push({ s: s6 + y - 6, o: [35, y], i: [31, y] });
    st.push({ s: s6 + top - 6, o: [34.3, top], i: [31.7, top] });
    return st;
  };
  const s58 = plate(0).find((p) => p.o[1] === 6).s + AXIS.y - 6;
  const openings = (z) => {
    if (Math.abs(z) < bore) return Math.sqrt(bore * bore - z * z);
    const d = Math.abs(Math.abs(z) - M.screws.at);
    return d < hole ? Math.sqrt(hole * hole - d * d) : 0;
  };
  const cols = columns(-half + 0.6, half - 0.6, 2.6, [[0, 0, bore], [M.screws.at, 0, hole], [-M.screws.at, 0, hole], [half - 6, 0, 5.4], [-(half - 6), 0, 5.4]], 0.15);
  br(sheet({ cols: [-half, ...cols, half], stations: plate, map: (z, [x, y]) => [x, y, AXIS.z + z], wrap: false, bevel: 0.6, lanes: [{ c: () => s58, half: openings }] }));
  for (const z of [-half + 0.05, half - 3.05]) br(prism([[31.15, 3.6], [31.15, 40], [29.4, 40], [28.2, 39], [8, 5], [7, 3.6]], z, z + 3, 0.5, (w, x, y) => [x, y, AXIS.z + w]));
  for (const s of [-1, 1]) {                                             // foot screws with washers
    const up = (y0) => ([x, y, z]) => [4 + y, y0 + x, AXIS.z + s * 20 + z];
    br(lathe([[0, 2.2], [0.8, 2.2], [0.8, 4.8], [0.6, 5.1], [0.05, 5.1], [0, 4.9], [0, 2.2]], 40, { map: up(4) }), 'fastener');
    br(socketHead(4, 3.6, 3.4, 2.2, up(4.82)), 'fastener');
  }
  // rear cradle: a block with a saddle that follows the can, and a thin rubber liner between the two
  const seat = M.can.r + 1.03, edge = 48;
  const arc = Array.from({ length: 17 }, (_, i) => { const a = (180 + edge - (i * 2 * edge) / 16) * D2R; return [AXIS.y + seat * Math.cos(a), seat * Math.sin(a)]; });
  const lip = arc[0][0];
  c.add(prism([[0, -19], [lip, -19], ...arc, [lip, 19], [0, 19]], -33, -19, 0.8, (x, y, z) => [x, y, AXIS.z + z]), 'base', 'base', 'bracket', undefined, { sub: 'b-cradle' });
  c.add(arcBar(-32.6, -19.4, M.can.r + 0.03, seat - 0.03, 180 - edge + 1, 180 + edge - 1, 0.25, 4), 'base', 'base', 'rubber', ax(), { sub: 'b-cradle' });
}
