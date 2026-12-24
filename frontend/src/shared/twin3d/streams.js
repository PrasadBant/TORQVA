// Moving markers for explanations: beads that show where current goes and arrows for field, push and rotation. They are drawn over the model and are never a
// reading. Two users: the "How it works" tour (demoStreams: always an illustration at a made-up speed) and the electrical-flow overlay (flowStreams: follows
// the reported supply current, and only in the wires whose current the INA219 measures). All markers of one shape are one instanced mesh.
import { CatmullRomCurve3, Color, ConeGeometry, CylinderGeometry, DynamicDrawUsage, Group, InstancedMesh, Matrix4, MeshBasicMaterial, Quaternion, SphereGeometry, Vector3 } from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { AXIS } from '../twinParts.js';
import { COIL_LOOP, POWER_WIRES } from './wires.js';

/** What each marker colour means; the page's legend prints the same table. */
export const STREAM_COLORS = { current: '#f59e0b', field: '#4f7df3', force: '#16a34a', turn: '#db2777', still: '#8a919b' };
export const STREAM_LABEL = { current: 'Electric current', field: 'Magnetic field', force: 'Push on the coils', turn: 'Direction of rotation' };

// Directions of the drawn motor. They hold together by the force law F = I x B; streams.test checks it. The real motor's direction depends on how it is wired.
export const FIELD_DIR = [0, -1, 0];                                    // from the magnet above the shaft (drawn as north) to the one below
export const CURRENT_TOP = [-1, 0, 0];                                  // in the coil sides above the shaft; below it the current runs the other way
export const TURN_AXIS = [1, 0, 0];                                     // the drawn shaft turns this way round (a growing angle about x)
/** Drawn turning speed of the tour (radians per second): slow enough to follow, not the speed of any motor. */
export const DEMO_TURN = 1.1;

const Y = AXIS.y, Z = AXIS.z;
const line = (...pts) => pts;
/** An arc round the shaft axis at x, following the drawn direction of rotation. a0, a1 in degrees from +y towards +z. */
const arc = (x, r, a0, a1, n = 24) => Array.from({ length: n + 1 }, (_, i) => { const a = ((a0 + ((a1 - a0) * i) / n) * Math.PI) / 180; return [x, Y + r * Math.cos(a), Z + r * Math.sin(a)]; });
const wires = (...names) => POWER_WIRES.filter((w) => names.includes(w.path));
const bead = (pts, o = {}) => ({ shape: 'bead', color: 'current', size: 2.1, gap: 13, speed: 26, pts, ...o });
const arrow = (pts, color, o = {}) => ({ shape: 'arrow', color, size: 5, gap: 9, speed: 7, over: true, pts, ...o });
const field = (xs, zs) => xs.flatMap((x) => zs.map((z) => arrow(line([x, Y + 19, Z + z], [x, Y - 19, Z + z]), 'field', { gap: 12.6 })));
const loop = () => bead(COIL_LOOP, { over: true, size: 0.95, gap: 6, speed: 13 });
const push = () => [-4, 7, 18].flatMap((x) => [arrow(line([x, Y + 12.5, Z - 7], [x, Y + 12.5, Z + 9]), 'force', { size: 7.5, gap: 40, speed: 6 }), arrow(line([x, Y - 12.5, Z + 7], [x, Y - 12.5, Z - 9]), 'force', { size: 7.5, gap: 40, speed: 6 })]);

/** The scenes of the tour: { streams, turn } */
export const DEMOS = {
  supply: () => ({ streams: wires('supply', 'return').map((w) => bead(w.pts)) }),
  motor: () => ({ streams: wires('supply', 'return', 'motor+', 'motor-').map((w) => bead(w.pts)) }),
  contact: () => ({ streams: [loop()] }),
  field: () => ({ streams: field([-6, 5, 16], [-9, 0, 9]) }),
  force: () => ({ streams: [loop(), ...field([1, 12], [-13, 13]), ...push()] }),
  commutate: () => ({ streams: [loop(), ...push()], turn: true }),
  rotate: () => ({ streams: [44, -45].map((x) => arrow(arc(x, 10, 0, 360), 'turn', { size: 7, gap: 20.9, speed: 11 })), turn: true }),       // round both ends of the shaft, so one is seen from any side
  output: () => ({ streams: [arrow(arc(47, 45, 200, 340), 'turn', { size: 9, gap: 26, speed: 40, over: false })], turn: true }),
};
export const demoColors = (name) => [...new Set(DEMOS[name]().streams.map((s) => s.color))];

/**
 * Electrical flow from the page's own reading. amps null: nothing is drawn. The beads run in the supply wires only; the motor leads get still grey beads, because
 * their current is not measured. moving false (stale reading): the beads stay where they are and lose their colour.
 */
export function flowStreams(amps, moving) {
  if (amps === null) return [];
  const speed = moving && Math.abs(amps) >= 0.02 ? Math.sign(amps) * (8 + (60 * Math.abs(amps)) / (Math.abs(amps) + 2)) : 0;
  return [...wires('supply', 'return').map((w) => bead(w.pts, { speed, color: moving ? 'current' : 'still' })), ...wires('motor+', 'motor-').map((w) => bead(w.pts, { speed: 0, color: 'still', size: 1.7, gap: 20 }))];
}

const UP = new Vector3(0, 1, 0);
export class Streams {
  constructor() { this.group = new Group(); this.group.name = 'streams'; this.meshes = []; this.list = []; this.phase = 0; this._m = new Matrix4(); this._q = new Quaternion(); this._s = new Vector3(); this._p = new Vector3(); this._t = new Vector3(); }
  /** Replace what is drawn. Keeps the phase, so a new value of the same overlay does not make the beads jump. */
  set(list) {
    this.clear();
    this.list = list.map((s) => { const curve = new CatmullRomCurve3(s.pts.map((p) => new Vector3(...p)), false, 'centripetal'); curve.arcLengthDivisions = 120; const length = curve.getLength(); return { ...s, curve, length, n: Math.max(1, Math.floor(length / s.gap)) }; });
    const groups = new Map();
    for (const s of this.list) { const k = `${s.shape}|${s.over ? 1 : 0}`; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(s); }
    for (const [k, streams] of groups) {
      const [shape, over] = k.split('|');
      const geo = shape === 'bead' ? new SphereGeometry(1, 14, 10) : mergeGeometries([new ConeGeometry(0.3, 0.45, 14).translate(0, 0.275, 0), new CylinderGeometry(0.11, 0.11, 0.55, 10).translate(0, -0.225, 0)]);
      // `over`: drawn on top of the parts, for what happens inside the motor
      const mat = new MeshBasicMaterial(over === '1' ? { depthTest: false, depthWrite: false, transparent: true, opacity: 0.94 } : {});
      const mesh = new InstancedMesh(geo, mat, streams.reduce((n, s) => n + s.n, 0));
      mesh.instanceMatrix.setUsage(DynamicDrawUsage); mesh.frustumCulled = false; mesh.renderOrder = 5; mesh.raycast = () => {}; mesh.userData = { streams };
      let i = 0; const c = new Color();
      for (const s of streams) for (let j = 0; j < s.n; j++) mesh.setColorAt(i++, c.set(STREAM_COLORS[s.color]));
      this.meshes.push(mesh); this.group.add(mesh);
    }
    this.place();
  }
  get moving() { return this.list.some((s) => s.speed); }
  step(dt) { this.phase += dt; this.place(); }
  place() {
    for (const mesh of this.meshes) {
      let i = 0;
      for (const s of mesh.userData.streams) for (let j = 0; j < s.n; j++) {
        const f = (((j + 0.5) / s.n + (this.phase * s.speed) / s.length) % 1 + 1) % 1;
        s.curve.getPointAt(f, this._p); s.curve.getTangentAt(f, this._t);
        const end = Math.min(1, Math.min(f, 1 - f) * s.length / (s.size * 0.8) + 0.15);              // grow in and out at the two ends instead of popping
        mesh.setMatrixAt(i++, this._m.compose(this._p, this._q.setFromUnitVectors(UP, this._t), this._s.setScalar(s.size * end)));
      }
      mesh.instanceMatrix.needsUpdate = true;
    }
  }
  clear() { for (const m of this.meshes) { m.geometry.dispose(); m.material.dispose(); m.dispose(); } this.group.clear(); this.meshes = []; this.list = []; }
}
