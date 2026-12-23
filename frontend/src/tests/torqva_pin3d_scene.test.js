// @vitest-environment node
// The 3D Pin Mapping scene model: pure data in, pure data out (no Three.js, no DOM). These tests pin the properties the 3D view must never lose:
// everything derives from the pins payload, unverified wiring is never reported as verified, nothing is invented for what the firmware does not record, and one
// selection means the same thing to the 3D view, the wiring diagram and the table.
import { describe, expect, it } from 'vitest';
import { FILTERS, MODES, MODE_KEYS, isWiringMode, buildSceneModel, describeSelection, itemShown, modeAfterSelection, resolveSelection, searchModel, wireShown, wireVisible } from '../hardware/pin3d/scene.js';
import { WORKSPACE, layoutWorkspace } from '../hardware/pin3d/breadboard.js';
import { composeInventory } from '../hardware/hwUtil.js';
import pins from './fixtures/hw_pins.json';
import descriptor from './fixtures/hw_descriptor.json';
import states from './fixtures/hw_states.json';
import statesGood from './fixtures/hw_states_good.json';
import statesFault from './fixtures/hw_states_fault.json';
import statesStale from './fixtures/hw_states_stale.json';

const inventory = composeInventory(descriptor, states);
const build = (inv = inventory, p = pins) => buildSceneModel(p, inv);

describe('scene model from the registry data', () => {
  it('draws exactly one wire per pin row that has a GPIO, and no more', () => {
    const m = build();
    expect(m.wires).toHaveLength(pins.rows.filter((r) => r.gpio != null).length);
    expect(new Set(m.wires.map((w) => w.id)).size).toBe(m.wires.length);
    m.wires.forEach((w) => { expect(pins.rows.some((r) => r.pin_name === w.pinName && r.gpio === w.gpio && r.component === w.component)).toBe(true); });
  });

  it('puts a pad on the board for every GPIO a wire reaches, and never for flash or PSRAM GPIOs', () => {
    const m = build();
    const padGpios = new Set(m.pads.map((p) => p.gpio));
    m.wires.forEach((w) => expect(padGpios.has(w.gpio)).toBe(true));
    pins.gpios.filter((g) => g.state === 'reserved' && /flash|psram|not present|outside/i.test(g.reason || '')).forEach((g) => expect(padGpios.has(g.gpio)).toBe(false));
  });

  it('groups the pads of each row by the part they serve, a part\'s pads side by side: a logical layout, never a header drawing', () => {
    const m = build();
    [0, 1].forEach((row) => {
      const served = m.pads.filter((p) => p.row === row && p.users.length).sort((a, b) => a.col - b.col).map((p) => p.users[0].component);
      expect(served.length).toBeGreaterThan(0);
      served.forEach((c, i) => { if (i && c !== served[i - 1]) expect(served.slice(0, i - 1).includes(c)).toBe(false); });   // a part never reappears after another part
      m.pads.filter((p) => p.row === row).forEach((p, i, all) => expect(new Set(all.map((x) => x.col)).size).toBe(all.length));
    });
    expect(m.board.devBoard.status).toBe('NOT_VERIFIED');
  });

  it('puts the sensors behind the controller and every other part in front of it, from the registry groups', () => {
    const m = build();
    m.components.filter((c) => c.group === 'Sensors').forEach((c) => expect(c.side).toBe('back'));
    m.components.filter((c) => c.group !== 'Sensors' && c.group !== 'Controller').forEach((c) => expect(c.side).toBe('front'));
    m.wires.forEach((w) => { const pad = m.pads.find((p) => p.gpio === w.gpio); expect(pad.row).toBe(m.byId[w.component].side === 'back' ? 0 : 1); });
    expect(m.bays.map((b) => b.label)).toEqual(['Controller', 'Motor and driver', 'Measurement sensors', 'Peripherals']);
  });

  it('never reports a wire as verified unless the registry says physically_verified', () => {
    const m = build();
    expect(m.counts.verifiedWires).toBe(pins.rows.filter((r) => r.verification === 'physically_verified').length);
    const flipped = { ...pins, rows: pins.rows.map((r, i) => (i === 0 ? { ...r, verification: 'physically_verified' } : r)) };
    const m2 = build(inventory, flipped);
    expect(m2.counts.verifiedWires).toBe(1);
    expect(m2.wires.filter((w) => w.verified)).toHaveLength(1);
  });

  // Changed (AGENTS.md rule 4, contract D2): the old test "does not invent power, ground or motor-power wiring" pinned "nothing is drawn for power". The design changed
  // deliberately: documented power wiring is now a second source, drawn separately. What stays true is pinned unchanged: the firmware records none, and no firmware
  // signal wire ever shows under the power filter.
  it('never turns a firmware signal wire into a power connection, and keeps the firmware and the documented power sources apart', () => {
    const m = build();
    expect(m.powerGround.recorded).toBe(false);
    expect(m.wires.every((w) => ['pwm', 'pulse', 'i2c', 'onewire', 'i2s', 'spi', 'out', 'indicator', 'gpio'].some((c) => String(w.cls).includes(c)) || w.cls)).toBe(true);
    FILTERS.filter((f) => f.key === 'power' || f.key === 'documented').forEach((f) => m.wires.forEach((w) => expect(wireVisible(m, w, f.key, null)).toBe(false)));
    m.jumpers.filter((j) => j.kind === 'signal').forEach((j) => ['power', 'documented'].forEach((f) => expect(itemShown(m, j, 'realistic', f, null)).toBe(false)));
    m.jumpers.filter((j) => j.kind !== 'signal').forEach((j) => { expect(j.documented).toBe(true); expect(j.verified).toBe(false); expect(j.wire).toBeUndefined(); });
  });

  it('states both facts: the firmware records no power wiring, and what is drawn for it is documented intent, not verified on the rig', () => {
    const m = build();
    expect(pins.wiring?.status).toBe('documented_not_verified');
    expect(m.powerGround).toMatchObject({ recorded: false, documented: true });
    expect(m.powerGround.text).toMatch(/firmware records no power or ground connection/);
    expect(m.powerGround.text).toMatch(/documented intent \(docs\), not verified on the rig/);
    const { wiring, ...bare } = pins;
    const m0 = buildSceneModel(bare, inventory);
    expect(m0.powerGround).toMatchObject({ recorded: false, documented: false });
    expect(m0.powerGround.text).toMatch(/not recorded by the firmware, so none is drawn/);
    expect(m0.jumpers.filter((j) => j.kind !== 'signal')).toEqual([]);
  });

  it('the power filter shows the documented power / ground jumpers and the motor-power cables, never a passive and never a firmware wire', () => {
    const m = build();
    const power = m.jumpers.filter((j) => j.kind === 'power' || j.kind === 'ground');
    expect(power.length).toBeGreaterThan(0);
    expect(m.cables.length).toBeGreaterThan(0);
    power.forEach((j) => expect(itemShown(m, j, 'realistic', 'power', null)).toBe(true));
    m.cables.forEach((c) => expect(itemShown(m, c, 'realistic', 'power', null)).toBe(true));
    m.passives.forEach((p) => { expect(itemShown(m, p, 'realistic', 'power', null)).toBe(false); expect(itemShown(m, p, 'realistic', 'documented', null)).toBe(true); });
    [...power, ...m.cables, ...m.passives].forEach((x) => expect(itemShown(m, x, 'inspect', 'all', null)).toBe(false));
  });

  it('keeps a registry component with no pins (the motor) as a part with no wires', () => {
    const m = build();
    const motor = m.components.find((c) => c.id === 'motor');
    expect(motor).toBeTruthy();
    expect(motor.wired).toBe(false);
    expect(m.wires.some((w) => w.component === 'motor')).toBe(false);
  });

  it('marks a GPIO shared by several signals as shared', () => {
    const rows = [...pins.rows, { ...pins.rows[0], pin_name: 'EXTRA', signal: 'EXTRA', component: pins.rows[1].component }];
    const m = build(inventory, { ...pins, rows });
    expect(m.wires.filter((w) => w.gpio === pins.rows[0].gpio).every((w) => w.shared)).toBe(true);
  });

  it('tolerates a pins payload with nothing in it', () => {
    const m = buildSceneModel({}, null);
    expect(m.wires).toEqual([]); expect(m.pads).toEqual([]); expect(m.components).toEqual([]);
  });

  it('puts a component the registry adds later in the bay of its group, with its own registry text', () => {
    const inv = { ...inventory, items: [...inventory.items, { id: 'newsensor', name: 'New sensor', short: 'New', group: 'Sensors', detail: 'A sensor that does not exist yet. More text.', state: 'configured' }] };
    const m = build(inv);
    const c = m.byId.newsensor;
    expect(c.side).toBe('back');
    expect(m.bays.find((b) => b.key === 'Sensors').ids).toContain('newsensor');
    expect(c.beginner).toBe('A sensor that does not exist yet.');
    const lay = layoutWorkspace(m, Object.fromEntries(m.components.map((x) => [x.id, { w: 30, d: 20 }])));
    expect(lay.pos.newsensor.every(Number.isFinite)).toBe(true);
    expect(m.placements.newsensor.board).toBe('bb-sensors');                 // it stands on the sensor breadboard, with no header pin (it has no rows)
    expect(m.placements.newsensor.pins).toEqual([]);
  });

  it('uses the same bays without the inventory (it has not loaded yet), so the bench does not jump when it arrives', () => {
    const noInv = build(null);
    expect(noInv.byId.a3144.side).toBe('back');
    expect(noInv.byId.rc522.side).toBe('front');
  });
});

// Rewritten (contract D3, No-Legacy): the bench-plate layout (layoutBench, BENCH plates) was replaced by the breadboard workspace (layoutWorkspace). The properties the
// old tests pinned are kept for the new layout: every part has a finite place, the controller is in the middle, sensors behind, the rest in front, nothing overlaps,
// a jumper corridor between the controller and each side, and the same input gives the same layout.
describe('the workspace layout', () => {
  const m = build();
  const sizes = { esp32: { w: 112, d: 45 }, motor: { w: 92, d: 44 }, bts7960: { w: 50, d: 50 }, psu: { w: 60, d: 40 }, a3144: { w: 32, d: 13 }, ina219: { w: 26, d: 23 }, ds18b20: { w: 82, d: 8 }, adxl345: { w: 21, d: 16 }, inmp441: { w: 15, d: 15 }, rc522: { w: 40, d: 60 }, sh1106: { w: 36, d: 34 }, leds: { w: 53, d: 18 }, buzzer: { w: 12, d: 12 } };
  const lay = layoutWorkspace(m, sizes);
  const rectOf = (r) => ({ x0: r.cx - r.w / 2, x1: r.cx + r.w / 2, z0: r.cz - r.d / 2, z1: r.cz + r.d / 2 });
  const part = (id) => ({ x0: lay.pos[id][0] - sizes[id].w / 2, x1: lay.pos[id][0] + sizes[id].w / 2, z0: lay.pos[id][1] - sizes[id].d / 2, z1: lay.pos[id][1] + sizes[id].d / 2 });
  const overlap = (p, q) => p.x0 < q.x1 && p.x1 > q.x0 && p.z0 < q.z1 && p.z1 > q.z0;
  const zone = (key) => lay.zones.find((z) => z.key === key);
  it('gives every part a finite place and puts the controller in the middle on its own plate', () => {
    [...m.components, ...m.documentedParts].forEach((c) => expect(lay.pos[c.id].every(Number.isFinite), c.id).toBe(true));
    expect(lay.pos.esp32).toEqual([0, 0]);
    expect(zone('controller')).toMatchObject({ cx: 0, cz: 0, ids: ['esp32'] });
  });
  it('puts the sensor breadboard behind the controller and the peripheral breadboard in front, with a jumper corridor between', () => {
    const back = rectOf(lay.boards['bb-sensors']); const front = rectOf(lay.boards['bb-peripherals']);
    expect(back.z1).toBeLessThan(-sizes.esp32.d / 2 - WORKSPACE.corridorMin + 1e-9);
    expect(front.z0).toBeGreaterThan(sizes.esp32.d / 2 + WORKSPACE.corridorMin - 1e-9);
    m.components.filter((c) => c.side === 'back').forEach((c) => expect(lay.pos[c.id][1]).toBeLessThan(-sizes.esp32.d / 2));
    m.components.filter((c) => c.side === 'front' && c.group === 'Peripherals').forEach((c) => expect(lay.pos[c.id][1]).toBeGreaterThan(sizes.esp32.d / 2));
    expect(lay.corridor.front.far - lay.corridor.front.near).toBeGreaterThanOrEqual(WORKSPACE.corridorMin);
    expect(lay.corridor.front.tracks).toBe(m.jumpers.filter((j) => j.board === 'bb-peripherals' && (j.from.gpio != null || j.from.component)).length);
  });
  it('stands every breadboard module on its board, and keeps the motor, driver and PSU in their own Motor power zone, never on a breadboard', () => {
    m.boards.forEach((b) => b.ids.forEach((id) => { const r = rectOf(lay.boards[b.id]); const [x, z] = lay.pos[id]; expect(x > r.x0 && x < r.x1 && z > r.z0 && z < r.z1, id).toBe(true); }));
    const mz = zone('motor_power');
    expect([...mz.ids].sort()).toEqual(['bts7960', 'motor', 'psu']);
    mz.ids.forEach((id) => {
      const p = part(id); const r = rectOf(mz);
      expect(p.x0 >= r.x0 - 1e-9 && p.x1 <= r.x1 + 1e-9 && p.z0 >= r.z0 - 1e-9 && p.z1 <= r.z1 + 1e-9, `${id} inside the zone`).toBe(true);
      Object.values(lay.boards).forEach((b) => expect(overlap(p, rectOf(b)), `${id} on a board`).toBe(false));
    });
    mz.ids.forEach((a, i) => mz.ids.slice(i + 1).forEach((b) => expect(overlap(part(a), part(b)), `${a} overlaps ${b}`).toBe(false)));
    Object.values(lay.anchors).forEach(([x, z]) => { const r = rectOf(mz); expect(x > r.x0 && x < r.x1 && z > r.z0 && z < r.z1).toBe(true); });
  });
  it('gives every breadboard module its own slot of columns: slots never overlap and stay on the board (module bodies are drawn within their slot)', () => {
    m.boards.forEach((b) => {
      const slots = b.ids.map((id) => m.placements[id].slot).sort((p, q) => p.col0 - q.col0);
      slots.forEach((s, i) => { expect(s.col0).toBeGreaterThanOrEqual(1); expect(s.col1).toBeLessThanOrEqual(b.cols); if (i) expect(s.col0).toBeGreaterThan(slots[i - 1].col1); });
      b.ids.forEach((id) => { const pl = m.placements[id]; if (pl.pins.length) { expect(pl.col).toBeGreaterThanOrEqual(pl.slot.col0); expect(pl.col + pl.pins.length - 1).toBeLessThanOrEqual(pl.slot.col1); } });
    });
  });
  it('never lets a board, the controller plate or the motor zone overlap another', () => {
    const rects = [...lay.zones.map(rectOf), ...Object.values(lay.boards).map(rectOf)];
    rects.forEach((p, i) => rects.slice(i + 1).forEach((q) => expect(overlap(p, q)).toBe(false)));
    rects.forEach((r) => { expect(r.x0).toBeGreaterThanOrEqual(lay.bounds.minX); expect(r.x1).toBeLessThanOrEqual(lay.bounds.maxX); expect(r.z0).toBeGreaterThanOrEqual(lay.bounds.minZ); expect(r.z1).toBeLessThanOrEqual(lay.bounds.maxZ); });
  });
  it('is stable: the same input gives the same workspace', () => { expect(layoutWorkspace(m, sizes)).toEqual(lay); });
});

describe('viewing modes', () => {
  const m = build();
  const partSel = { component: 'ina219' };
  const shown = (mode, sel, f = 'all') => m.wires.filter((w) => wireShown(m, w, mode, f, sel)).map((w) => w.id);
  // Changed (AGENTS.md rule 4): the old three-mode design (overview drew no wiring, 'full' drew everything) is replaced by five modes per the V2 studio spec. Overview
  // now draws every connection like the old 'full'; what is pinned unchanged is the Inspect rule (only what the selection touches) and the filter semantics.
  it('offers five modes, Overview first, and exports their keys', () => {
    expect(MODES.map((x) => x.key)).toEqual(['overview', 'beginner', 'realistic', 'inspect', 'engineering']);
    expect(MODE_KEYS).toEqual(MODES.map((x) => x.key));
    expect(MODE_KEYS.filter(isWiringMode)).toEqual(['overview', 'beginner', 'realistic', 'engineering']);
    expect(isWiringMode('inspect')).toBe(false);
    expect(isWiringMode('full')).toBe(false);
  });
  it('Inspect draws only the selected part\'s wires, one wire for a wire, and every wire on a pin for a pin', () => {
    expect(shown('inspect', null)).toEqual([]);
    expect(shown('inspect', partSel).sort()).toEqual(m.wires.filter((w) => w.component === 'ina219').map((w) => w.id).sort());
    const w = m.wires[0];
    expect(shown('inspect', { gpio: w.gpio, component: w.component, signal: w.pinName })).toEqual([w.id]);
    expect(shown('inspect', { gpio: w.gpio, component: w.component })).toEqual(m.wires.filter((x) => x.gpio === w.gpio).map((x) => x.id));
  });
  it('Inspect of the controller lights its pads and partners but draws no wire (that is a wiring mode)', () => {
    expect(shown('inspect', { component: 'esp32' })).toEqual([]);
    expect(resolveSelection(m, { component: 'esp32' }).pads.size).toBe(m.wires.length);
  });
  it('every wiring mode draws every configured wire, filters apply, and the selection changes nothing but emphasis', () => {
    ['overview', 'beginner', 'realistic', 'engineering'].forEach((mode) => {
      expect(shown(mode, null)).toHaveLength(26);
      expect(shown(mode, partSel)).toHaveLength(26);
      expect(shown(mode, null, 'sensors').length).toBeLessThan(26);
      expect(shown(mode, null, 'power')).toEqual([]);
    });
  });
  it('choosing something in Realistic 3D or Overview opens Inspect, clearing in Inspect returns to Overview, Beginner and Engineering stay', () => {
    expect(modeAfterSelection('overview', true)).toBe('inspect');
    expect(modeAfterSelection('realistic', true)).toBe('inspect');
    expect(modeAfterSelection('inspect', false)).toBe('overview');
    ['beginner', 'engineering'].forEach((k) => { expect(modeAfterSelection(k, true)).toBe(k); expect(modeAfterSelection(k, false)).toBe(k); });
    expect(modeAfterSelection('overview', false)).toBe('overview');
    expect(modeAfterSelection('realistic', false)).toBe('realistic');
    expect(modeAfterSelection('inspect', true)).toBe('inspect');
  });
  it('never turns a configured wire into a verified one by showing it', () => { m.wires.forEach((w) => expect(w.verified).toBe(false)); });
});

describe('selection is one shared meaning', () => {
  const m = build();
  const w = m.wires[0];

  it('a wire selects itself, its pad and its component', () => {
    const r = resolveSelection(m, { gpio: w.gpio, component: w.component, signal: w.pinName });
    expect(r.kind).toBe('wire');
    expect([...r.wires]).toEqual([w.id]); expect([...r.pads]).toEqual([w.gpio]); expect([...r.components]).toEqual([w.component]);
  });

  it('a pin selects every wire on that GPIO and the parts they go to', () => {
    const r = resolveSelection(m, { gpio: w.gpio });
    expect(r.kind).toBe('pin');
    expect(r.wires.size).toBe(m.wires.filter((x) => x.gpio === w.gpio).length);
  });

  it('a pad chosen on the board or the GPIO grid ({ gpio, component }, no signal) is a pin selection, not a component selection', () => {
    const r = resolveSelection(m, { gpio: w.gpio, component: w.component });
    expect(r.kind).toBe('pin');
    expect(describeSelection(m, { gpio: w.gpio, component: w.component }).kind).toBe('pin');
  });

  it('a component selects all of its wires and the pads they reach', () => {
    const r = resolveSelection(m, { component: w.component });
    expect(r.wires.size).toBe(m.wires.filter((x) => x.component === w.component).length);
    expect(r.pads.size).toBeGreaterThan(0);
  });

  it('the controller is related to every wire', () => {
    const ctl = m.components.find((c) => c.group === 'Controller' || c.kind === 'controller');
    const r = resolveSelection(m, { component: ctl.id });
    expect(r.wires.size).toBe(m.wires.length);
  });

  it('a selection of something that is not in the model selects nothing', () => {
    expect(resolveSelection(m, { gpio: 999 }).any).toBe(true);   // an unassigned GPIO is still a valid pin selection (it shows as unassigned)
    expect(resolveSelection(m, { component: 'nope' }).any).toBe(false);
    expect(resolveSelection(m, { signal: 'NOPE', gpio: 1 }).any).toBe(false);
    expect(resolveSelection(m, null).any).toBe(false);
    expect(describeSelection(m, null)).toBeNull();
  });

  it('the filters partition the wires by what the registry says, and "selected only" follows the selection', () => {
    const shown = (f, sel) => m.wires.filter((x) => wireVisible(m, x, f, sel)).length;
    expect(shown('all', null)).toBe(m.wires.length);
    expect(shown('power', null)).toBe(0);
    expect(shown('selected', null)).toBe(0);
    expect(shown('selected', { component: w.component })).toBe(m.wires.filter((x) => x.component === w.component).length);
    expect(shown('sensors', null) + shown('motor', null) + shown('peripherals', null)).toBeLessThanOrEqual(m.wires.length);
    expect(shown('buses', null)).toBe(m.wires.filter((x) => ['i2c', 'spi', 'i2s', 'onewire'].includes(x.cls)).length);
  });
});

describe('search', () => {
  const m = build();
  it('finds a component by name, a GPIO by number and a signal by name', () => {
    expect(searchModel(m, 'ina').some((r) => r.sel?.component === 'ina219')).toBe(true);
    expect(searchModel(m, 'GPIO 18')[0].sel.gpio).toBe(18);
    expect(searchModel(m, '18')[0].kind).toBe('pin');
    expect(searchModel(m, 'r_en').some((r) => r.kind === 'signal')).toBe(true);
  });
  it('finds nothing for an empty or unknown query and caps the result list', () => {
    expect(searchModel(m, '')).toEqual([]);
    expect(searchModel(m, 'zzzz-nothing')).toEqual([]);
    expect(searchModel(m, 'o', 3).length).toBeLessThanOrEqual(3);
  });
});

describe('what the panel states', () => {
  it('describes a component with its wires, and a pin with the parts on it', () => {
    const m = build();
    const d = describeSelection(m, { component: 'bts7960' });
    expect(d.kind).toBe('component'); expect(d.wires.length).toBe(m.wires.filter((x) => x.component === 'bts7960').length);
    const p = describeSelection(m, { gpio: m.wires[0].gpio });
    expect(p.kind).toBe('pin'); expect(p.components.length).toBeGreaterThan(0);
  });
});

describe('availability states reach the model and nothing is removed for being unresponsive', () => {
  // Captured from the backend: no device (states), a handshaken device (good), an INA219 fault (fault), a silent board (stale).
  const variants = { 'no device': states, 'responding device': statesGood, 'INA219 fault': statesFault, 'silent board': statesStale };
  const model = (st) => buildSceneModel(pins, composeInventory(descriptor, st));

  it.each(Object.keys(variants))('keeps all 12 parts and all 26 wires with %s', (name) => {
    const m = model(variants[name]);
    expect(m.components).toHaveLength(12);
    expect(m.wires).toHaveLength(26);
  });

  it('shows what the registry says: no device = unavailable / configured; responding = ok; fault = critical; silent = stale warning', () => {
    const none = model(states).byId, good = model(statesGood).byId, fault = model(statesFault).byId, stale = model(statesStale).byId;
    expect([none.ina219.state, none.ina219.tone]).toEqual(['unavailable', 'off']);
    expect([none.bts7960.state, none.bts7960.tone]).toEqual(['configured', 'info']);
    expect([good.ina219.state, good.ina219.tone]).toEqual(['responding', 'ok']);
    expect([good.a3144.state, good.a3144.tone]).toEqual(['signal_valid', 'ok']);
    expect([good.rc522.state, good.rc522.tone]).toEqual(['detected', 'ok']);
    expect([fault.ina219.state, fault.ina219.tone]).toEqual(['invalid_readings', 'crit']);
    expect(fault.a3144.tone).toBe('ok');                                  // one part's fault does not colour its neighbours
    expect([stale.a3144.state, stale.a3144.tone]).toEqual(['stale', 'warn']);
  });

  it('a configured pin is never presented as a working part: configured stays "info", never "ok"', () => {
    Object.values(variants).forEach((st) => { const m = model(st); m.components.filter((c) => c.state === 'configured').forEach((c) => expect(c.tone).toBe('info')); });
  });

  it('an unidentified part is a warning and a part the registry has not classified is "off" (unknown is never green)', () => {
    const inv = composeInventory(descriptor, statesGood);
    const odd = { ...inv, items: inv.items.map((i) => (i.id === 'adxl345' ? { ...i, state: 'unidentified' } : i.id === 'ds18b20' ? { ...i, state: 'something_new' } : i)) };
    const m = buildSceneModel(pins, odd);
    expect(m.byId.adxl345.tone).toBe('warn');
    expect(m.byId.ds18b20.tone).toBe('off');
  });

  it('physical verification is carried from the registry per part and is separate from the live state (synthetic: no part is verified on the real rig)', () => {
    const inv = composeInventory(descriptor, statesGood);
    const v = { ...inv, items: inv.items.map((i) => (i.id === 'ina219' ? { ...i, verification: { ...(i.verification || {}), status: 'physically_verified' } } : i)) };
    const m = buildSceneModel(pins, v);
    expect(m.byId.ina219.verification).toBe('physically_verified');
    expect(m.byId.a3144.verification).toBe('verification_required');
  });
});
