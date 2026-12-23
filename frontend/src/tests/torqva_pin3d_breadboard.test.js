// @vitest-environment node
// The breadboard wiring workspace (breadboard.js + the scene model): pure data, no Three.js, no DOM. These tests pin what the workspace must never lose:
// a breadboard conducts the way a real one does (strips, channel, rails), every signal jumper is one firmware row, every power / ground jumper, passive and cable is a
// documented item with its source, nothing is connected that neither source states, motor power never touches a breadboard, and the output is deterministic.
import { describe, expect, it } from 'vitest';
import {
  BOARD_SPECS, PITCH, headerOrder, holeId, holeLocal, holeStrip, isHoleOn, layoutWorkspace, netOfHole, parseHole, placeModules, planBoards, planJumpers, resolveNet,
  stripIdOf,
} from '../hardware/pin3d/breadboard.js';
import { buildSceneModel, describeSelection, itemShown, resolveSelection, searchModel, wireShown } from '../hardware/pin3d/scene.js';
import { composeInventory } from '../hardware/hwUtil.js';
import pins from './fixtures/hw_pins.json';
import descriptor from './fixtures/hw_descriptor.json';
import states from './fixtures/hw_states.json';

const inventory = composeInventory(descriptor, states);
const { wiring: _wiring, ...bare } = pins;            // the same payload without the documented wiring (a backend that sends none)
const build = (p = pins) => buildSceneModel(p, inventory);
const W = pins.wiring;
const nrm = (t) => String(t ?? '').replace(/[−–]/g, '-').toUpperCase();
const documentedMember = (netId, component, terminal) => W.nets.some((n) => n.id === netId && n.members.some((x) => x.component === component && nrm(x.terminal) === nrm(terminal)));

describe('breadboard geometry: how a real breadboard conducts', () => {
  const m = build();
  const b = m.boards.find((x) => x.id === 'bb-sensors');

  it('is a full-size 830-point board: 63 columns × rows a–j plus four 50-hole rails; a half board is 400 points', () => {
    expect(BOARD_SPECS.full.cols * 10 + 4 * BOARD_SPECS.full.railHoles).toBe(830);
    expect(BOARD_SPECS.half.cols * 10 + 4 * BOARD_SPECS.half.railHoles).toBe(400);
    expect(BOARD_SPECS.half.cols).toBe(30);
    expect(b).toMatchObject({ kind: 'full', cols: 63, holes: 830, illustrative: true });
    expect(b.rails.map((r) => `${r.edge}${r.polarity}`).sort()).toEqual(['bottom+', 'bottom-', 'top+', 'top-']);
  });

  it('connects a–e of a column, and separately f–j: the centre channel isolates the halves and columns never connect to each other', () => {
    const top = holeStrip(b, holeId(b, 12, 'e'));
    expect(top).toEqual(['a', 'b', 'c', 'd', 'e'].map((r) => holeId(b, 12, r)));
    const bottom = holeStrip(b, holeId(b, 12, 'f'));
    expect(bottom).toEqual(['f', 'g', 'h', 'i', 'j'].map((r) => holeId(b, 12, r)));
    expect(top.some((h) => bottom.includes(h))).toBe(false);
    expect(holeStrip(b, holeId(b, 13, 'e')).includes(holeId(b, 12, 'e'))).toBe(false);
    expect(stripIdOf(holeId(b, 12, 'a'))).toBe(stripIdOf(holeId(b, 12, 'e')));
    expect(stripIdOf(holeId(b, 12, 'e'))).not.toBe(stripIdOf(holeId(b, 12, 'f')));
  });

  it('connects a whole rail end to end (modelled continuous), and the + and − rails never connect', () => {
    const plus = holeStrip(b, 'bb-sensors:rail-bottom+:0');
    expect(plus).toHaveLength(50);
    expect(plus).toContain('bb-sensors:rail-bottom+:49');
    expect(plus.some((h) => h.includes('rail-bottom-'))).toBe(false);
    expect(holeStrip(b, 'bb-sensors:rail-top+:3').includes('bb-sensors:rail-bottom+:3')).toBe(false);
  });

  it('rejects holes that are not on the board, and parses hole ids both ways', () => {
    expect(isHoleOn(b, 'bb-sensors:64a')).toBe(false);
    expect(isHoleOn(b, 'bb-sensors:rail-top+:50')).toBe(false);
    expect(isHoleOn(b, 'bb-peripherals:12e')).toBe(false);
    expect(holeStrip(b, 'nonsense')).toEqual([]);
    expect(parseHole('bb-sensors:12e')).toEqual({ board: 'bb-sensors', type: 'main', col: 12, row: 'e' });
    expect(parseHole('bb-sensors:rail-top-:7')).toMatchObject({ board: 'bb-sensors', type: 'rail', edge: 'top', polarity: '-', k: 7 });
  });

  it('puts holes on the 2.54 mm grid with a 7.62 mm centre channel and the rails outside the rows', () => {
    const a = holeLocal(b, holeId(b, 12, 'e')); const c = holeLocal(b, holeId(b, 13, 'e')); const f = holeLocal(b, holeId(b, 12, 'f'));
    expect(c.x - a.x).toBeCloseTo(PITCH, 6);
    expect(f.z - a.z).toBeCloseTo(3 * PITCH, 6);
    expect(Math.abs(holeLocal(b, 'bb-sensors:rail-top+:0').z)).toBeGreaterThan(Math.abs(holeLocal(b, holeId(b, 1, 'a')).z));
    expect(holeLocal(b, 'bb-sensors:99z')).toBeNull();
    const xs = Array.from({ length: 50 }, (_, k) => holeLocal(b, `bb-sensors:rail-top+:${k}`).x);
    xs.forEach((x) => expect(Math.abs(x)).toBeLessThan(b.w / 2));
  });
});

describe('modules on the breadboards', () => {
  const m = build();

  it('a Sensor breadboard for the Sensors group and a Peripheral breadboard for the peripherals; the controller and the motor-power parts are on neither', () => {
    expect(planBoards(m).map((b) => [b.id, b.label, b.side])).toEqual([['bb-sensors', 'Sensor breadboard', 'back'], ['bb-peripherals', 'Peripheral breadboard', 'front']]);
    m.components.forEach((c) => {
      const pl = m.placements[c.id];
      if (c.group === 'Sensors') expect(pl.board).toBe('bb-sensors');
      else if (c.group === 'Peripherals') expect(pl.board).toBe('bb-peripherals');
      else expect(pl, c.id).toBeUndefined();
    });
    m.documentedParts.forEach((p) => expect(m.placements[p.id]).toBeUndefined());
  });

  it('orders a module header as documented VCC, then GND, then the firmware rows; module straps and motor-power terminals are not header pins (D4)', () => {
    expect(headerOrder(m.byId.ina219, m).map((p) => p.terminal)).toEqual(['VCC', 'GND', 'INA_SDA', 'INA_SCL']);
    expect(headerOrder(m.byId.adxl345, m).map((p) => p.terminal)).toEqual(['VCC', 'GND', 'ADXL_SDA', 'ADXL_SCL']);
    expect(headerOrder(m.byId.rc522, m).map((p) => p.kind)).toEqual(m.byId.rc522.rows.map(() => 'signal'));
    expect(headerOrder(m.byId.rc522, m).map((p) => p.terminal)).toEqual(m.byId.rc522.rows.map((r) => r.pin_name));
  });

  it('seats every module pin in a hole of its own strip, consecutive columns in one row, no two modules on one strip, ≥ 2 free columns between modules', () => {
    const owner = {};
    m.boards.forEach((b) => {
      const spans = [];
      b.ids.forEach((id) => {
        const pl = m.placements[id];
        pl.pins.forEach((p, i) => {
          expect(isHoleOn(b, p.holeId)).toBe(true);
          expect(parseHole(p.holeId)).toMatchObject({ col: pl.col + i, row: pl.row });
          const s = stripIdOf(p.holeId);
          expect(owner[s] === undefined || owner[s] === id, `${s} shared by ${owner[s]} and ${id}`).toBe(true);
          owner[s] = id;
        });
        if (pl.pins.length) spans.push([pl.col, pl.col + pl.pins.length - 1]);
      });
      spans.sort((a, c) => a[0] - c[0]).forEach((s, i, all) => { if (i) expect(s[0] - all[i - 1][1] - 1).toBeGreaterThanOrEqual(2); });
    });
    expect(placeModules(m)).toEqual(m.placements);
  });
});

describe('jumpers: one per firmware wire, and nothing the sources do not state', () => {
  const m = build();
  const signal = m.jumpers.filter((j) => j.kind === 'signal');

  it('has exactly one signal jumper per firmware wire, ending in the strip of that wire\'s module pin', () => {
    expect(signal).toHaveLength(m.wires.length);
    m.wires.forEach((w) => {
      const js = signal.filter((j) => j.wire === w.id);
      expect(js).toHaveLength(1);
      const j = js[0]; const pl = m.placements[w.component];
      expect(j.from).toEqual({ gpio: w.gpio });
      expect(j.illustrative).toBe(true);
      if (pl) {
        const pin = pl.pins.find((p) => p.terminal === w.pinName);
        expect(stripIdOf(j.to.hole)).toBe(stripIdOf(pin.holeId));
        expect(j.to.hole).not.toBe(pin.holeId);
      } else expect(j.to).toEqual({ component: w.component, terminal: w.pinName });
    });
    expect(planJumpers(m).jumpers).toEqual(m.jumpers);
  });

  it('every signal jumper is a firmware row with a GPIO, never verified unless the registry says so', () => {
    signal.forEach((j) => {
      expect(pins.rows.some((r) => r.pin_name === j.wire && r.gpio === j.from.gpio && r.component === j.component)).toBe(true);
      expect(j.verified).toBe(pins.rows.find((r) => r.pin_name === j.wire).verification === 'physically_verified');
    });
  });

  it('every power / ground jumper and every documented net comes from the documented wiring, with its source', () => {
    const power = m.jumpers.filter((j) => j.kind !== 'signal');
    expect(power.length).toBeGreaterThan(0);
    power.forEach((j) => {
      expect(j.documented).toBe(true); expect(j.verified).toBe(false); expect(j.illustrative).toBe(true);
      expect(j.source?.path).toMatch(/^docs\//);
      const net = W.nets.find((n) => n.id === j.net);
      expect(net, j.id).toBeTruthy();
      expect(j.kind).toBe(net.kind === 'ground' ? 'ground' : 'power');
      if (j.from.component) expect(j.from).toEqual({ component: net.origin.component, terminal: net.origin.terminal });       // ESP32 3V3 / GND → rail
      else expect(documentedMember(j.net, j.component, j.terminal), `${j.component} ${j.terminal}`).toBe(true);           // rail → a documented module terminal
    });
    Object.values(m.nets).forEach((n) => {
      if (n.kind === 'signal') expect(m.wires.some((w) => `sig:${w.id}` === n.id)).toBe(true);
      else { expect(W.nets.some((x) => x.id === n.id)).toBe(true); expect(n.documented).toBe(true); expect(n.source?.path).toMatch(/^docs\//); }
    });
    m.boards.forEach((b) => b.rails.forEach((r) => { if (r.net) expect(W.nets.find((n) => n.id === r.net).kind).toMatch(/^(power|ground)$/); }));
  });

  it('leaves the A3144 VCC unconnected: the pin is drawn, nothing reaches its strip, and the panel says why', () => {
    const pin = m.placements.a3144.pins.find((p) => p.terminal === 'VCC');
    expect(pin).toMatchObject({ kind: 'power', net: null });
    expect(pin.unknown).toMatch(/NOT VERIFIED/);
    expect(netOfHole(m, pin.holeId)).toBeNull();
    const strip = holeStrip(m.boards.find((b) => b.id === 'bb-sensors'), pin.holeId);
    m.jumpers.forEach((j) => [j.from.hole, j.to.hole].forEach((h) => expect(strip.includes(h)).toBe(false)));
    m.passives.forEach((p) => (p.holes || []).forEach((h) => expect(strip.includes(h)).toBe(false)));
    expect(m.jumpers.some((j) => j.component === 'a3144' && j.terminal === 'VCC')).toBe(false);
    const d = describeSelection(m, { hole: pin.holeId });
    expect(d).toMatchObject({ kind: 'hole', net: null, illustrative: true });
    expect(d.pin).toMatchObject({ component: 'a3144', terminal: 'VCC' });
    expect(d.pin.unknown).toMatch(/NOT VERIFIED/);
    expect(m.placements.a3144.pins.find((p) => p.terminal === 'GND').net).toBe('gnd');     // its GND is documented ("Common ground") and is connected
  });

  it('never puts motor power on a breadboard: motor, driver, PSU, cables and the motor-side passives stay in the Motor power zone', () => {
    ['motor', 'bts7960', 'psu'].forEach((id) => expect(m.placements[id]).toBeUndefined());
    expect(m.nets.v24.strips).toEqual([]);
    expect(resolveNet(m, 'v24').holes).toEqual([]);
    m.cables.forEach((c) => { expect(c.type).toBe('cable'); expect(c.zone).toBe('motor_power'); expect(JSON.stringify(c)).not.toMatch(/"hole"/); expect(c.source?.path).toMatch(/^docs\//); });
    m.passives.filter((p) => p.placement !== 'breadboard').forEach((p) => { expect(p.holes).toBeNull(); expect(p.anchor).toBe(p.placement); });
    m.boards.forEach((b) => b.rails.forEach((r) => expect(r.net).not.toBe('v24')));
  });
});

describe('passives', () => {
  const m = build();
  const byId = Object.fromEntries(m.passives.map((p) => [p.id, p]));
  const sensors = () => m.boards.find((b) => b.id === 'bb-sensors');

  it('seats a passive whose two documented ends are on one breadboard across two holes, each in the strip or rail of its end', () => {
    const pu = byId['r-ds18b20-pullup'];
    expect(pu.seated).toBe(true);
    const dq = m.placements.ds18b20.pins.find((p) => p.terminal === 'TEMP_DATA');
    expect(stripIdOf(pu.holes[0])).toBe(stripIdOf(dq.holeId));
    expect(netOfHole(m, pu.holes[1])).toBe('v3v3');
    m.passives.filter((p) => p.seated).forEach((p) => { expect(p.holes).toHaveLength(2); expect(new Set(p.holes.map(stripIdOf)).size).toBe(2); p.holes.forEach((h) => expect(isHoleOn(sensors(), h) || m.boards.some((b) => isHoleOn(b, h))).toBe(true)); });
  });

  it('never invents the other end of a passive the docs give only one end for', () => {
    m.passives.forEach((p) => {
      const src = W.passives.find((x) => x.id === p.id);
      expect(p.openEnds).toBe(Math.max(0, 2 - src.ends.length));
      if (p.holes) expect(p.holes).toHaveLength(src.ends.length);
      expect(p.endNets).toHaveLength(src.ends.length);
      expect(p.documented).toBe(true); expect(p.verified).toBe(false);
    });
    const rc = byId['rc-a3144-filter'];
    expect(rc.holes).toHaveLength(1);
    expect(stripIdOf(rc.holes[0])).toBe(stripIdOf(m.placements.a3144.pinHole.HALL_INPUT));
    expect(rc.seated).toBe(false);
    expect(byId['c-bts7960-bulk']).toMatchObject({ holes: null, anchor: 'motor_power', openEnds: 1 });
  });

  it('every passive and cable carries its documented source', () => {
    [...m.passives, ...m.cables].forEach((x) => expect(x.source?.path, x.id).toMatch(/^docs\//));
  });
});

describe('nets: the complete electrical path', () => {
  const m = build();

  it('3.3 V: the ESP32 feed, the + rail, the rail jumpers and every documented member module, and no firmware wire', () => {
    const r = resolveNet(m, 'v3v3');
    expect(r.components).toEqual(expect.arrayContaining(['esp32', 'ina219', 'adxl345', 'ds18b20']));
    expect(r.components).not.toContain('a3144');
    expect(r.wires).toEqual([]); expect(r.pads).toEqual([]);
    expect(r.jumpers).toContain('j:pwr:v3v3:bb-sensors:bottom+');
    expect(r.holes).toContain('bb-sensors:rail-bottom+:0');
    expect(r.holes.filter((h) => h.includes('rail-bottom+'))).toHaveLength(50);
    expect(r.holes.some((h) => h.includes('rail-bottom-'))).toBe(false);
    expect(r.passives).toContain('r-ds18b20-pullup');
  });

  it('GND: the − rail, the A3144 ground, and the documented ground cables of the motor side', () => {
    const r = resolveNet(m, 'gnd');
    expect(r.components).toEqual(expect.arrayContaining(['esp32', 'a3144', 'ina219']));
    expect(r.cables.length).toBeGreaterThan(0);
    r.cables.forEach((id) => expect(m.cables.find((c) => c.id === id).net).toBe('gnd'));
    expect(r.holes).toContain(m.placements.a3144.pinHole.GND);
  });

  it('a signal: GPIO pad, its jumper, the strip of the module pin, the module, and the passive on that strip', () => {
    const r = resolveNet(m, 'sig:TEMP_DATA');
    expect(r.wires).toEqual(['TEMP_DATA']); expect(r.pads).toEqual([6]); expect(r.jumpers).toEqual(['j:TEMP_DATA']); expect(r.components).toEqual(['ds18b20']);
    expect(r.holes).toEqual(expect.arrayContaining(holeStrip(m.boards[0], m.placements.ds18b20.pinHole.TEMP_DATA)));
    expect(r.passives).toEqual(['r-ds18b20-pullup']);
    expect(resolveNet(m, 'nope')).toBeNull();
  });

  it('a hole on a strip with nothing on it is "no connection"', () => {
    const empty = 'bb-sensors:2a';
    expect(netOfHole(m, empty)).toBeNull();
    expect(netOfHole(m, 'bb-sensors:rail-top+:0')).toBeNull();          // the far rails carry no documented net
    expect(netOfHole(m, 'no-board:1a')).toBeNull();
    const r = resolveSelection(m, { hole: empty });
    expect(r).toMatchObject({ any: true, kind: 'hole' });
    expect(r.holes.size).toBe(5); expect(r.nets.size).toBe(0); expect(r.jumpers.size).toBe(0); expect(r.components.size).toBe(0);
    expect(describeSelection(m, { hole: empty })).toMatchObject({ kind: 'hole', net: null, pin: null, illustrative: true });
    expect(resolveSelection(m, { hole: 'bb-sensors:99a' }).any).toBe(false);
  });
});

describe('selection lights the complete path', () => {
  const m = build();
  const keys = ['components', 'wires', 'pads', 'holes', 'jumpers', 'passives', 'cables', 'nets'];
  const w = m.wires.find((x) => x.id === 'TEMP_DATA');
  const pin = m.placements.ds18b20.pins.find((p) => p.terminal === 'TEMP_DATA');

  it('always returns every set, for every kind of selection and for none', () => {
    [null, { component: 'nope' }, { gpio: 6 }, { component: 'ds18b20' }, { signal: 'TEMP_DATA', gpio: 6, component: 'ds18b20' }, { hole: pin.holeId }, { net: 'gnd' }, { passive: 'r-ds18b20-pullup' }, { cable: m.cables[0].id }, { component: 'psu' }]
      .forEach((sel) => { const r = resolveSelection(m, sel); keys.forEach((k) => expect(r[k], `${JSON.stringify(sel)} ${k}`).toBeInstanceOf(Set)); });
  });

  it('a signal wire or its GPIO also lights its jumper, its breadboard strip and the module pin', () => {
    [{ gpio: w.gpio, component: w.component, signal: w.pinName }, { gpio: w.gpio }].forEach((sel) => {
      const r = resolveSelection(m, sel);
      expect(r.jumpers.has('j:TEMP_DATA')).toBe(true);
      expect(r.holes.has(pin.holeId)).toBe(true);
      expect(r.nets.has('sig:TEMP_DATA')).toBe(true);
      expect(r.passives.has('r-ds18b20-pullup')).toBe(true);
    });
    const d = describeSelection(m, { gpio: w.gpio, component: w.component, signal: w.pinName });
    expect(d.modulePin).toMatchObject({ component: 'ds18b20', terminal: 'TEMP_DATA', hole: pin.holeId });
    expect(d.jumper.id).toBe('j:TEMP_DATA');
  });

  it('a component lights its own wires, strips, rail jumpers and their feeds, but not its neighbours on the same rail', () => {
    const r = resolveSelection(m, { component: 'ina219' });
    expect([...r.components]).toEqual(['ina219']);
    expect(r.jumpers.has('j:rail:ina219:VCC')).toBe(true);
    expect(r.jumpers.has('j:pwr:v3v3:bb-sensors:bottom+')).toBe(true);
    expect(r.jumpers.has('j:rail:adxl345:VCC')).toBe(false);
    expect(r.nets.has('v3v3') && r.nets.has('gnd')).toBe(true);
    expect([...r.cables].sort()).toEqual(m.cables.filter((c) => c.from.component === 'ina219' || c.to.component === 'ina219').map((c) => c.id).sort());
  });

  it('a hole, a net, a passive and a cable each resolve and describe', () => {
    const h = resolveSelection(m, { hole: pin.holeId });
    expect(h.nets.has('sig:TEMP_DATA')).toBe(true); expect(h.wires.has('TEMP_DATA')).toBe(true); expect(h.components.has('ds18b20')).toBe(true);
    expect(describeSelection(m, { net: 'v3v3' })).toMatchObject({ kind: 'net', net: { id: 'v3v3' } });
    const p = describeSelection(m, { passive: 'r-ds18b20-pullup' });
    expect(p.kind).toBe('passive'); expect(p.source.path).toMatch(/^docs\//);
    const c = describeSelection(m, { cable: m.cables[0].id });
    expect(c.kind).toBe('cable'); expect(c.from.id).toBe(m.cables[0].from.component);
    expect(describeSelection(m, { component: 'psu' })).toMatchObject({ kind: 'component', component: { id: 'psu', documented: true } });
    ['net', 'passive', 'cable'].forEach((k) => expect(resolveSelection(m, { [k]: 'nope' }).any).toBe(false));
  });

  it('Inspect draws the selected path\'s jumpers and documented items; signal jumpers follow their wire exactly', () => {
    const sel = { component: 'ina219' };
    m.jumpers.forEach((j) => {
      if (j.kind === 'signal') ['overview', 'beginner', 'realistic', 'engineering', 'inspect'].forEach((mode) => ['all', 'power', 'sensors', 'buses', 'documented', 'selected'].forEach((f) => expect(itemShown(m, j, mode, f, sel)).toBe(wireShown(m, m.wires.find((x) => x.id === j.wire), mode, f, sel))));
      else expect(itemShown(m, j, 'inspect', 'all', sel)).toBe(resolveSelection(m, sel).jumpers.has(j.id));
    });
    expect(m.passives.filter((p) => itemShown(m, p, 'inspect', 'all', sel)).map((p) => p.id)).toEqual(['c-ina219-decoupling']);
  });
});

describe('search', () => {
  const m = build();
  it('finds holes by id, passives by value or role, and documented nets', () => {
    const holes = searchModel(m, '12e');
    expect(holes.map((r) => r.sel.hole)).toEqual(['bb-sensors:12e', 'bb-peripherals:12e']);
    expect(holes[0].kind).toBe('hole');
    expect(searchModel(m, '4.7k').some((r) => r.sel.passive === 'r-ds18b20-pullup')).toBe(true);
    expect(searchModel(m, 'pull-up').some((r) => r.kind === 'passive')).toBe(true);
    expect(searchModel(m, 'GND').some((r) => r.sel.net === 'gnd')).toBe(true);
    expect(searchModel(m, '3.3 V').some((r) => r.sel.net === 'v3v3')).toBe(true);
    expect(searchModel(m, '24 V').some((r) => r.sel.net === 'v24')).toBe(true);
    expect(searchModel(m, '18')[0].kind).toBe('pin');
  });
});

describe('determinism, performance and a backend without documented wiring', () => {
  it('the same input gives a deep-equal model and workspace', () => {
    const a = build(); const b = build();
    ['boards', 'placements', 'jumpers', 'passives', 'cables', 'nets', 'strips', 'holeUse', 'wiring', 'documentedParts'].forEach((k) => expect(b[k], k).toEqual(a[k]));
    expect(layoutWorkspace(b, {})).toEqual(layoutWorkspace(a, {}));
  });

  it('builds fast and never materialises the holes of a board', () => {
    build();                                                           // warm up
    const t0 = performance.now(); const m = build(); const ms = performance.now() - t0;
    expect(ms).toBeLessThan(50);
    expect(Object.keys(m.holeUse).length).toBeLessThan(200);
    expect(JSON.stringify(m.boards).length).toBeLessThan(5000);
  });

  it('without pins.wiring: no power jumper, passive, cable or documented net, rails carry nothing, and every filter still works', () => {
    const m = buildSceneModel(bare, inventory);
    expect(m.wiring.status).toBe('absent');
    expect(m.jumpers.filter((j) => j.kind !== 'signal')).toEqual([]);
    expect(m.passives).toEqual([]); expect(m.cables).toEqual([]); expect(m.documentedParts).toEqual([]);
    expect(Object.values(m.nets).every((n) => n.kind === 'signal')).toBe(true);
    m.boards.forEach((b) => b.rails.forEach((r) => expect(r.net).toBeNull()));
    expect(m.jumpers.filter((j) => j.kind === 'signal')).toHaveLength(m.wires.length);
    expect(headerOrder(m.byId.ina219, m).map((p) => p.kind)).toEqual(['signal', 'signal']);
    ['all', 'power', 'sensors', 'buses', 'motor', 'peripherals', 'documented', 'selected'].forEach((f) => m.jumpers.forEach((j) => expect(typeof itemShown(m, j, 'realistic', f, null)).toBe('boolean')));
    expect(m.jumpers.filter((j) => itemShown(m, j, 'realistic', 'power', null))).toEqual([]);
    expect(m.jumpers.filter((j) => itemShown(m, j, 'realistic', 'all', null))).toHaveLength(m.wires.length);
    expect(searchModel(m, 'GND')).toEqual([]);
    const lay = layoutWorkspace(m, {});
    expect(lay.zones.find((z) => z.key === 'motor_power').ids.sort()).toEqual(['bts7960', 'motor']);
  });
});
