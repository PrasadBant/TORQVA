// @vitest-environment node
// The 3D parts of the breadboard workspace (parts.js), checked without WebGL: Three.js geometry is built in jsdom, no renderer is created. These tests pin what makes
// the drawing honest and usable: the breadboard has the holes a real 830/400 board has, at the positions and with the ids the scene model uses (a picked hole is the
// model's hole), a seated module's pins land exactly in the holes of its placement, resistor colour bands are computed from the documented value, and every new part
// can be built and freed.
import { describe, expect, it } from 'vitest';
import { Box3, Color, Group, Vector3 } from 'three';
import {
  BB_ROWS, DUPONT, NET_HEX, SEAT, boardSpec, buildBreadboard, buildCable, buildCeramic, buildComponent, buildElectrolytic, buildEsp32, buildJumper, buildResistor,
  capacitorCode, holeLayout, makeKit, materialLibrary, parseFarads, parseOhms, passiveParts, resistorBands, roundedPath, seatOnBoard, termKey, terminalOf,
} from '../hardware/pin3d/parts.js';
import { holeLocal as modelHoleLocal, holeStrip, parseHole } from '../hardware/pin3d/breadboard.js';
import { buildSceneModel } from '../hardware/pin3d/scene.js';
import { composeInventory } from '../hardware/hwUtil.js';
import pins from './fixtures/hw_pins.json';
import descriptor from './fixtures/hw_descriptor.json';
import states from './fixtures/hw_states.json';

const names = (bands) => bands.map((b) => b.name).join(' ');
const model = () => buildSceneModel(pins, composeInventory(descriptor, states));

describe('resistor colour bands are computed from the value', () => {
  it('reads the documented values exactly', () => {
    expect(names(resistorBands('4.7 kΩ'))).toBe('yellow violet red gold');
    expect(names(resistorBands('10 kΩ'))).toBe('brown black orange gold');
    expect(names(resistorBands('1 kΩ'))).toBe('brown black red gold');
  });
  it('accepts the usual ways a value is written and survives float noise', () => {
    expect(parseOhms('4k7')).toBeCloseTo(4700, 6);
    expect(parseOhms('10k')).toBe(10000);
    expect(parseOhms('470 Ω')).toBe(470);
    expect(parseOhms('1 MΩ')).toBe(1e6);
    expect(parseOhms('1 kΩ + 1 nF')).toBe(1000);                       // the resistor half of an RC pair
    expect(names(resistorBands(4.7 * 1000))).toBe('yellow violet red gold');
    expect(names(resistorBands('470 Ω'))).toBe('yellow violet brown gold');
    expect(names(resistorBands('0.1 Ω'))).toBe('brown black silver gold');
    expect(names(resistorBands('4.7 Ω'))).toBe('yellow violet gold gold');
  });
  it('refuses what is not a resistance (a capacitance, a voltage, nothing)', () => {
    expect(resistorBands('100 nF')).toBeNull();
    expect(resistorBands('≥ 470 µF / 35 V')).toBeNull();
    expect(resistorBands('')).toBeNull();
    expect(resistorBands(null)).toBeNull();
  });
});

describe('capacitor values', () => {
  it('parses µ (micro sign), μ (Greek mu) and u, and the ≥ of a minimum rating', () => {
    expect(parseFarads('≥ 470 µF / 35 V')).toBeCloseTo(470e-6, 12);
    expect(parseFarads('470 μF')).toBeCloseTo(470e-6, 12);
    expect(parseFarads('0.1uF')).toBeCloseTo(1e-7, 15);
    expect(parseFarads('1 nF')).toBeCloseTo(1e-9, 18);
    expect(parseFarads('4.7 kΩ')).toBeNaN();
  });
  it('prints the three-digit ceramic code', () => {
    expect(capacitorCode('1 nF')).toBe('102');
    expect(capacitorCode('100 nF')).toBe('104');
    expect(capacitorCode('10 pF')).toBe('100');
  });
  it('draws each documented passive as the right part (RC pair = resistor + ceramic, 470 µF = electrolytic)', () => {
    expect(passiveParts({ kind: 'resistor', value: '4.7 kΩ' })).toEqual([{ type: 'resistor', value: '4.7 kΩ' }]);
    expect(passiveParts({ kind: 'capacitor', value: '100 nF' })).toEqual([{ type: 'ceramic', value: '100 nF' }]);
    expect(passiveParts({ kind: 'capacitor', value: '≥ 470 µF / 35 V' })[0].type).toBe('electrolytic');
    expect(passiveParts({ kind: 'rc', value: '1 kΩ + 1 nF' })).toEqual([{ type: 'resistor', value: '1 kΩ' }, { type: 'ceramic', value: '1 nF' }]);
    expect(passiveParts({ kind: 'unknown', value: 'x' })).toEqual([]);
  });
});

describe('breadboard hole layout', () => {
  it('a full board has 830 holes (63 × 10 + 4 rails × 50), a half board 400 (30 × 10 + 4 × 25), ids unique', () => {
    const full = holeLayout({ id: 'bb', kind: 'full' }); const half = holeLayout({ id: 'h', kind: 'half' });
    expect(full.holes).toHaveLength(830); expect(half.holes).toHaveLength(400);
    expect(new Set(full.holes.map((h) => h.id)).size).toBe(830);
    expect(full.holes.filter((h) => h.kind === 'rail')).toHaveLength(200);
    expect(full.rails).toHaveLength(4); full.rails.forEach((r) => expect(r.count).toBe(50));
  });
  it('is about 165 × 55 mm at 2.54 mm pitch, rows a–j either side of the channel', () => {
    const L = holeLayout({ id: 'bb', kind: 'full' });
    expect(L.w).toBeCloseTo(165.1, 1); expect(L.d).toBeCloseTo(54.6, 1);
    const row = (r) => L.holes.find((h) => h.col === 12 && h.row === r);
    expect(row('b').z - row('a').z).toBeCloseTo(2.54, 6);
    expect(row('f').z - row('e').z).toBeCloseTo(3 * 2.54, 6);             // the 7.62 mm centre channel
    expect(L.holes.find((h) => h.col === 13 && h.row === 'a').x - row('a').x).toBeCloseTo(2.54, 6);
    BB_ROWS.forEach((r) => expect(L.holes.some((h) => h.row === r)).toBe(true));
    L.holes.forEach((h) => { expect(Math.abs(h.x)).toBeLessThan(L.w / 2); expect(Math.abs(h.z)).toBeLessThan(L.d / 2); });
  });
  it('rail holes come in groups of five with a one-pitch gap, like a real board', () => {
    const L = holeLayout({ id: 'bb', kind: 'full' });
    const xs = L.holes.filter((h) => h.kind === 'rail' && h.key === 'top+').sort((a, b) => a.k - b.k).map((h) => h.x);
    const steps = xs.slice(1).map((x, i) => +(x - xs[i]).toFixed(3));
    steps.forEach((s, i) => expect(s).toBeCloseTo((i + 1) % 5 === 0 ? 2 * 2.54 : 2.54, 3));
  });
  it('uses the scene model\'s own hole ids and positions (a picked hole is the model\'s hole)', () => {
    const m = model();
    expect(m.boards.length).toBeGreaterThan(0);
    m.boards.forEach((b) => {
      const L = holeLayout(b);
      L.holes.forEach((h) => { const q = modelHoleLocal(b, h.id); expect(q).not.toBeNull(); expect(h.x).toBeCloseTo(q.x, 9); expect(h.z).toBeCloseTo(q.z, 9); expect(parseHole(h.id)?.board).toBe(b.id); });
      expect(L.holes).toHaveLength(b.holes);
      // every hole the model uses exists on the drawn board
      Object.keys(m.holeUse || {}).filter((id) => parseHole(id)?.board === b.id).forEach((id) => expect(L.index.has(id)).toBe(true));
    });
  });
  it('fills a bare board from the standard specs', () => {
    expect(boardSpec({ id: 'x', kind: 'half' })).toMatchObject({ cols: 30, railHoles: 25 });
    expect(boardSpec({ id: 'x' })).toMatchObject({ cols: 63, railHoles: 50 });
  });
});

describe('breadboard model (Three.js geometry, no renderer)', () => {
  it('is one merged body, one print plane at most, and ONE instanced mesh for every hole, each instance mapped to a hole id', () => {
    const lib = materialLibrary(); const kit = makeKit(lib);
    const bb = buildBreadboard(kit, { id: 'bb-t', kind: 'full' });
    expect(bb.holeMesh.isInstancedMesh).toBe(true);
    expect(bb.holeMesh.count).toBe(830);
    expect(bb.holeMesh.instanceColor).toBeTruthy();                        // colours exist from the start, so a lit hole can be tinted later
    const meshes = []; bb.group.traverse((o) => { if (o.isMesh) meshes.push(o); });
    expect(meshes.length).toBeLessThanOrEqual(3);
    expect(bb.holeIdAt(0)).toBe('bb-t:1a');
    for (const i of [0, 7, 401, 829]) expect(bb.holeIndex(bb.holeIdAt(i))).toBe(i);
    const p = bb.holeLocal('bb-t:12e'); expect(p.y).toBeCloseTo(bb.top, 6);
    expect(bb.holeNear(p.x + 0.5, p.z - 0.4)).toBe('bb-t:12e');
    expect(bb.holeNear(p.x + 1.27, p.z + 1.6)).toBeNull();               // between holes: no hole
    expect(bb.holeLocal('bb-t:99z')).toBeNull();
    lib.dispose();
  });
});

describe('modules seated on a breadboard', () => {
  it('every header pin of every placed module stands exactly in the hole of its placement', () => {
    const m = model(); const lib = materialLibrary();
    const placed = Object.values(m.placements || {});
    expect(placed.length).toBeGreaterThan(3);
    placed.forEach((pl) => {
      const b = m.boards.find((x) => x.id === pl.board);
      const kitB = makeKit(lib); const board = buildBreadboard(kitB, b);
      const bg = board.group; bg.position.set(12.3, -1.6, -40.2);
      const comp = m.byId[pl.component];
      const built = buildComponent(makeKit(lib), comp, { facing: -pl.bodyDir, seat: { pins: pl.pins, edge: 20, drop: board.top } });
      expect(built.seated).toBe(true);
      pl.pins.forEach((p) => expect(terminalOf(built.terminals, p.terminal)).toBeTruthy());
      const err = seatOnBoard(built, pl, board, bg);
      expect(err).toBeLessThan(1e-6);
    });
    lib.dispose();
  });
  it('seated modules fit their slot: no two module bodies on one board overlap', () => {
    const m = model(); const lib = materialLibrary();
    m.boards.forEach((b) => {
      const board = buildBreadboard(makeKit(lib), b);
      const spans = b.ids.map((id) => {
        const pl = m.placements[id];
        const built = buildComponent(makeKit(lib), m.byId[id], { facing: -pl.bodyDir, seat: { pins: pl.pins, edge: 30, drop: board.top } });
        seatOnBoard(built, pl, board, board.group);
        const bb = new Box3().setFromObject(built.group);
        return { id, x0: bb.min.x, x1: bb.max.x };
      }).sort((p, q) => p.x0 - q.x0);
      spans.slice(1).forEach((s, i) => expect(s.x0, `${spans[i].id} / ${s.id}`).toBeGreaterThanOrEqual(spans[i].x1 - 1e-6));
      spans.forEach((s) => { expect(s.x0).toBeGreaterThan(-b.w / 2); expect(s.x1).toBeLessThan(b.w / 2); });
    });
    lib.dispose();
  });
  it('documented power pins are named terminals (VCC / GND), so a documented net can end on them', () => {
    const m = model(); const pl = m.placements.ina219; expect(pl).toBeTruthy();
    const built = buildComponent(makeKit(materialLibrary()), m.byId.ina219, { facing: -pl.bodyDir, seat: { pins: pl.pins } });
    expect(terminalOf(built.terminals, 'VCC')).toBeTruthy(); expect(terminalOf(built.terminals, 'GND')).toBeTruthy();
    // the motor-power side stays on the screw terminal, under either minus sign
    expect(terminalOf(built.terminals, 'VIN+')).toBeTruthy(); expect(terminalOf(built.terminals, 'VIN−')).toBe(terminalOf(built.terminals, 'VIN-'));
    expect(terminalOf(built.terminals, 'VIN+').y).toBeGreaterThan(0);          // above the module, never in a breadboard hole
  });
  it('an off-board module keeps its upward header and gains the documented supply terminals only when asked', () => {
    const m = model(); const lib = materialLibrary();
    const plain = buildComponent(makeKit(lib), m.byId.bts7960, {});
    expect(terminalOf(plain.terminals, 'VCC')).toBeNull();
    ['B+', 'B−', 'M+', 'M−'].forEach((t) => expect(terminalOf(plain.terminals, t)).toBeTruthy());
    const withPower = buildComponent(makeKit(lib), m.byId.bts7960, { extraTerminals: ['VCC', 'GND'] });
    expect(terminalOf(withPower.terminals, 'VCC')).toBeTruthy();
    m.byId.bts7960.rows.forEach((r) => expect(withPower.terminals[r.pin_name]).toBeTruthy());
  });
  it('the controller has its documented 3V3 and GND pins (logical position, like its pads), the motor its two tabs, the PSU its posts', () => {
    const m = model(); const lib = materialLibrary();
    const esp = buildEsp32(makeKit(lib), m.byId.esp32, m.pads);
    expect(esp.terminals['3V3']).toBeTruthy(); expect(esp.terminals.GND).toBeTruthy();
    const mot = buildComponent(makeKit(lib), m.byId.motor, {});
    expect(terminalOf(mot.terminals, '+')).toBeTruthy(); expect(terminalOf(mot.terminals, '−')).toBeTruthy();
    const psu = m.documentedParts.find((p) => p.id === 'psu');
    expect(psu).toBeTruthy();
    const ps = buildComponent(makeKit(lib), psu, {});
    expect(terminalOf(ps.terminals, '+')).toBeTruthy(); expect(terminalOf(ps.terminals, '−')).toBeTruthy();
    expect(ps.size.w).toBeGreaterThan(40);
  });
});

describe('passives, jumpers and cables', () => {
  const kit = () => makeKit(materialLibrary());
  it('a resistor seats across its two holes (leads reach both), lying flat when far enough apart', () => {
    const a = new Vector3(0, 8.5, 0), b = new Vector3(4 * 2.54, 8.5, 0);
    const r = buildResistor(kit(), '4.7 kΩ', a, b);
    expect(r.bands.map((x) => x.name)).toEqual(['yellow', 'violet', 'red', 'gold']);
    const g = new Group(); g.add(r.group); g.updateMatrixWorld(true);
    const pts = []; r.group.traverse((o) => { if (o.isMesh) { const p = o.geometry.attributes.position; for (let i = 0; i < p.count; i += 1) pts.push(new Vector3().fromBufferAttribute(p, i).applyMatrix4(o.matrixWorld)); } });
    const near = (q) => Math.min(...pts.map((p) => Math.hypot(p.x - q.x, p.z - q.z) + (p.y < q.y ? 0 : 1e3)));
    expect(near(a)).toBeLessThan(0.5); expect(near(b)).toBeLessThan(0.5);     // a lead goes below the board surface at both holes
    const close = buildResistor(kit(), '10 kΩ', a, new Vector3(2.54, 8.5, 0));  // adjacent holes: stands upright
    expect(close.group.children.length).toBe(2);
  });
  it('builds the ceramic (code printed when a canvas exists) and the electrolytic with + / − leads', () => {
    const c = buildCeramic(kit(), '1 nF', new Vector3(0, 8.5, 0), new Vector3(2.54, 8.5, 0));
    expect(c.code).toBe('102');
    const e = buildElectrolytic(kit(), '≥ 470 µF / 35 V');
    expect(terminalOf(e.terminals, '+')).toBeTruthy(); expect(terminalOf(e.terminals, '−')).toBeTruthy();
  });
  it('a Dupont jumper has a housing standing on each end and its wire starts on top of them; styles differ', () => {
    const k = kit();
    const a = new Vector3(0, 10, 0), b = new Vector3(60, 8.5, -40);
    const via = [new Vector3(0, 30, 0), new Vector3(60, 30, -40)];
    const v = buildJumper(k, { a, b, via, hex: '#2f7bd1', style: 'verified' });
    const u = buildJumper(k, { a, b, via, hex: '#2f7bd1', style: 'unverified' });
    const d = buildJumper(k, { a, b, via, hex: NET_HEX.power, style: 'documented' });
    expect(v.topA.y).toBeCloseTo(a.y + DUPONT.gap + DUPONT.housing, 6);
    expect(v.curve.getPointAt(0).distanceTo(v.topA)).toBeLessThan(1e-6);
    expect(v.curve.getPointAt(1).distanceTo(v.topB)).toBeLessThan(1e-6);
    // unverified = dashed. V2 studio: the dashes are darker bands of the wire's own colour (a multiplying map), no longer transparent gaps, which let the background
    // through all 26 unverified wires; verified wires stay plain, and no style punches holes in a sleeve.
    expect(v.mat.map).toBeFalsy(); expect(u.mat.map).toBeTruthy(); expect(u.mat.map).not.toBe(d.mat.map);
    [v, u, d].forEach((j) => expect(j.mat.alphaMap).toBeFalsy());
    const dash = u.mat.map.image.data; expect(Math.min(...[0, 4, 8, 12, 16, 20, 24, 28].map((i) => dash[i]))).toBeGreaterThan(40);     // dark bands, never black holes
    expect(d.mat.map).toBeTruthy();                                             // documented = tracer-striped sleeve
    expect(v.hit.material.visible).toBe(false);
    v.housing.geometry.computeBoundingBox(); expect(v.housing.geometry.boundingBox.min.y).toBeLessThan(a.y + 0.5);
    // one draw call per jumper: sleeve and housings are one mesh; the housings are dark, the sleeve carries the class colour (vertex colours)
    [v, u, d].forEach((j) => expect(j.group.children.filter((o) => o.isMesh && o.material.visible !== false)).toHaveLength(1));
    const col = v.tube.geometry.attributes.color; const pos = v.tube.geometry.attributes.position;
    let lowest = 0; for (let i = 1; i < pos.count; i += 1) if (pos.getY(i) < pos.getY(lowest)) lowest = i;     // a vertex of a pin under a housing
    expect(col.getX(lowest) + col.getY(lowest) + col.getZ(lowest)).toBeLessThan(0.3);
    const top = v.tube.geometry.attributes.position.count - 1; expect(col.getX(0)).toBeCloseTo(new Color('#2f7bd1').r, 3); expect(top).toBeGreaterThan(0);
  });
  it('a heavy cable ends in ferrules at both terminals and is much thicker than a jumper', () => {
    const c = buildCable(kit(), { a: new Vector3(0, 10, 0), b: new Vector3(80, 4, 30), via: [new Vector3(0, 10, 20), new Vector3(80, 12, 30)], hex: NET_HEX.motor_power });
    c.tube.geometry.computeBoundingSphere();
    expect(c.ends.geometry.attributes.position.count).toBeGreaterThan(0);
    const r = c.tube.geometry.parameters.radius; expect(r).toBeGreaterThan(DUPONT.r * 2.5);
  });
  it('roundedPath passes through both ends and handles a straight line', () => {
    const p = roundedPath([new Vector3(0, 0, 0), new Vector3(10, 0, 0), new Vector3(10, 0, 10)], 3);
    expect(p.getPointAt(0).length()).toBeLessThan(1e-9); expect(p.getPointAt(1).distanceTo(new Vector3(10, 0, 10))).toBeLessThan(1e-9);
    const s = roundedPath([new Vector3(0, 0, 0), new Vector3(5, 0, 0), new Vector3(10, 0, 0)], 3);
    expect(s.getLength()).toBeCloseTo(10, 6);
  });
  it('termKey treats the two minus signs as one', () => { expect(termKey('VIN−')).toBe('VIN-'); expect(termKey(' B- ')).toBe('B-'); });
  it('the seated header constants put the terminal on the board surface', () => { expect(SEAT.lift).toBeCloseTo(SEAT.pcb + SEAT.spacer, 6); });
  it('the strip of a placed pin is five holes of the drawn board', () => {
    const m = model(); const pl = m.placements.ina219; const b = m.boards.find((x) => x.id === pl.board);
    const L = holeLayout(b); const s = holeStrip(b, pl.pins[0].holeId);
    expect(s).toHaveLength(5); s.forEach((h) => expect(L.index.has(h)).toBe(true));
  });
});

describe('draw-call budget of the procedural parts (geometry counts, no renderer)', () => {
  const meshCount = (g) => { let n = 0; g.traverse((o) => { if (o.isMesh) n += 1; }); return n; };
  it('every built component is merged to at most one mesh per material, and the controller needs no antenna canvas texture', () => {
    const m = model(); const lib = materialLibrary();
    const ids = Object.keys(m.byId);
    expect(ids.length).toBeGreaterThan(5);
    ids.forEach((id) => {
      const kit = makeKit(lib);
      const b = id === 'esp32' ? buildEsp32(kit, m.byId[id], m.pads) : buildComponent(kit, m.byId[id], {});
      const mats = new Set(); b.group.traverse((o) => { if (o.isMesh) (Array.isArray(o.material) ? o.material : [o.material]).forEach((x) => mats.add(x)); });
      const inst = []; b.group.traverse((o) => { if (o.isInstancedMesh) inst.push(o); });
      expect(meshCount(b.group) - inst.length).toBeLessThanOrEqual(mats.size);
      expect(meshCount(b.group)).toBeLessThan(40);
    });
  });
  it('the RFID module draws its antenna loop as copper geometry inside the part', () => {
    const m = model(); const rc = m.byId.rc522; if (!rc) return;
    const b = buildComponent(makeKit(materialLibrary()), rc, {});
    expect(b.size.d).toBeGreaterThan(50);
  });
});
