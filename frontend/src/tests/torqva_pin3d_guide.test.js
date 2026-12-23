// @vitest-environment node
// Connection list, search, glossary, guide and diagnosis of the wiring studio. Pure data tests over the captured backend payloads (fixtures/hw_*.json).
import { describe, expect, it } from 'vitest';
import { buildSceneModel, connectionsOf, searchConnections, searchModel } from '../hardware/pin3d/scene.js';
import { GLOSSARY, termsIn } from '../hardware/pin3d/glossary.js';
import { GUIDE_STORAGE_KEY, buildGuide, loadChecklist, progress, saveChecklist } from '../hardware/pin3d/guide.js';
import { componentStatus } from '../hardware/pin3d/diagnose.js';
import { composeInventory } from '../hardware/hwUtil.js';
import pins from './fixtures/hw_pins.json';
import descriptor from './fixtures/hw_descriptor.json';
import states from './fixtures/hw_states.json';
import statesFault from './fixtures/hw_states_fault.json';

const inventory = composeInventory(descriptor, states);
const m = buildSceneModel(pins, inventory);
const W = pins.wiring;
const fake = (init = {}) => { const d = { ...init }; return { getItem: (k) => (k in d ? d[k] : null), setItem: (k, v) => { d[k] = String(v); }, d }; };

describe('the connection list', () => {
  it('has one record per firmware wire plus the documented power, ground, cable and passive records', () => {
    const by = (k) => m.connections.filter((c) => c.kind === k);
    expect(by('signal')).toHaveLength(26);
    const nonMotorMembers = W.nets.filter((n) => n.kind !== 'motor_power').reduce((a, n) => a + n.members.length, 0);
    expect(by('power').length + by('ground').length).toBe(nonMotorMembers);
    expect(by('motor_power')).toHaveLength(W.motor_power.cables.length);
    expect(by('passive')).toHaveLength(W.passives.length);
    expect(m.connections).toHaveLength(26 + nonMotorMembers + W.motor_power.cables.length + W.passives.length);
    expect(new Set(m.connections.map((c) => c.id)).size).toBe(m.connections.length);
    expect(m.undocumented).toHaveLength(W.unknowns.length);
  });

  it('copies gpio, signal, protocol and direction of every firmware record from its pins row', () => {
    m.connections.filter((c) => c.kind === 'signal').forEach((c) => {
      const r = pins.rows.find((x) => x.pin_name === c.signal && x.component === c.component);
      expect(r).toBeTruthy();
      expect(c.gpio).toBe(r.gpio); expect(c.protocol).toBe(r.protocol); expect(c.direction).toBe(r.direction);
      expect(c.source).toBe('firmware'); expect(c.from.pin).toBe(`GPIO ${r.gpio}`); expect(c.to.pin).toBe(r.pin_name);
      expect(c.verification).toBe(r.verification === 'physically_verified' ? 'physically_verified' : 'verification_required');
      expect(c.sel).toEqual({ gpio: r.gpio, component: r.component, signal: r.pin_name });
    });
  });

  it('states no voltage that is not in the source data', () => {
    const allowed = new Set([null, ...W.nets.map((n) => n.voltage)]);
    m.connections.forEach((c) => expect(allowed.has(c.voltage)).toBe(true));
    m.connections.filter((c) => c.source === 'firmware').forEach((c) => expect(c.voltage).toBeNull());
    m.connections.filter((c) => c.source === 'documented').forEach((c) => expect(c.verification).toBe('documented_not_verified'));
  });

  it('gives A3144 VCC no connection, and parts without documented power no power record', () => {
    expect(m.connections.some((c) => c.to.component === 'a3144' && c.to.pin === 'VCC')).toBe(false);
    ['a3144', 'inmp441', 'rc522', 'sh1106', 'leds', 'buzzer'].forEach((id) => {
      expect(m.connections.filter((c) => c.component === id && c.kind === 'power')).toEqual([]);
    });
    ['inmp441', 'rc522', 'sh1106', 'leds'].forEach((id) => expect(m.connections.filter((c) => c.component === id && c.kind === 'ground')).toEqual([]));
    expect(m.undocumented.find((u) => u.component === 'a3144' && u.terminal === 'VCC').text).toMatch(/NOT VERIFIED/);
    expect(m.undocumented.filter((u) => u.component === 'bts7960').map((u) => u.terminal).sort()).toEqual(['M+', 'M−'].sort());
  });

  it('finds connections by GPIO number, signal, component, pin name and protocol', () => {
    const g7 = pins.rows.filter((r) => r.gpio === 7).map((r) => r.pin_name).sort();
    ['7', 'gpio 7', 'GPIO7', 'io7'].forEach((q) => expect(searchConnections(m, q).map((c) => c.signal).sort()).toEqual(g7));
    expect(searchConnections(m, 'sda').every((c) => /sda/i.test(`${c.signal} ${c.signalName} ${c.to.pin}`) || /sda/i.test(c.from.label + c.to.label))).toBe(true);
    expect(searchConnections(m, 'sda').length).toBeGreaterThan(0);
    const ina = searchConnections(m, 'ina219');
    expect(ina.length).toBeGreaterThan(0);
    expect(ina.filter((c) => c.component === 'ina219').length).toBe(m.connections.filter((c) => c.component === 'ina219').length);   // a signal that merely names INA219 (its health LED) may match too
    expect(connectionsOf(m, 'ina219').map((c) => c.id).sort()).toEqual(expect.arrayContaining(ina.filter((c) => c.component === 'ina219').map((c) => c.id)));
    const spi = searchConnections(m, 'spi');
    expect(spi.length).toBe(m.wires.filter((w) => w.cls === 'spi').length);
    expect(spi.every((c) => c.category === 'spi')).toBe(true);
    expect(searchConnections(m, 'i2c').length).toBe(m.wires.filter((w) => w.cls === 'i2c').length);
    expect(searchConnections(m, 'pwm').length).toBeGreaterThan(0);
    expect(searchConnections(m, '1-wire').length).toBeGreaterThan(0);
    expect(searchConnections(m, 'i2s').length).toBe(m.wires.filter((w) => w.cls === 'i2s').length);
    expect(searchConnections(m, '')).toEqual([]);
  });

  it('searchModel also matches protocols and keeps its result shape', () => {
    const r = searchModel(m, 'spi', 50);
    expect(r.some((x) => x.kind === 'signal')).toBe(true);
    r.forEach((x) => expect(x).toHaveProperty('sel'));
  });
});

describe('glossary', () => {
  it('defines every required term and finds terms in text', () => {
    ['VCC', 'GND', 'SDA', 'SCL', 'I2C', 'SPI', 'MOSI', 'MISO', 'SCK', 'SS', 'RST', 'PWM', 'GPIO', 'I2S', 'BCLK', 'WS', 'DIN', 'DQ', 'PULLUP', 'PULLDOWN', 'DECOUPLING', 'EN', 'INTERRUPT', 'BREADBOARD', 'RAIL', 'JUMPER', '3V3', '24V'].forEach((k) => expect(GLOSSARY[k].text.length).toBeGreaterThan(20));
    expect(termsIn('The I²C data line (SDA) uses a pull-up')).toEqual(expect.arrayContaining(['I2C', 'SDA', 'PULLUP']));
    expect(termsIn('GPIOS and SPIN')).toEqual([]);
    expect(termsIn('')).toEqual([]);
  });
});

describe('guide', () => {
  const { steps, components } = buildGuide(m);
  it('starts with the safety step and puts the controller out of the targets and motor-side parts last', () => {
    expect(steps[0].id).toBe('safety');
    expect(steps[0].purpose).toMatch(/Disconnect the USB/);
    expect(components.map((c) => c.id)).not.toContain('esp32');
    const order = components.map((c) => c.id);
    expect(order.indexOf('ina219')).toBeLessThan(order.indexOf('bts7960'));
    expect(order.indexOf('bts7960')).toBeLessThan(order.indexOf('psu'));
    expect(new Set(steps.map((s) => s.id)).size).toBe(steps.length);
  });
  it('orders each component as intro, power/ground, signals, passives, then notes', () => {
    const own = steps.filter((s) => s.component === 'ds18b20');
    expect(own[0].kind).toBe('intro');
    const conn = own.filter((s) => s.kind === 'connection').map((s) => m.connections.find((c) => c.id === s.connectionId));
    const rank = { power: 0, ground: 0, motor_power: 0, signal: 1, passive: 2 };
    conn.forEach((c, i) => { if (i) expect(rank[c.kind]).toBeGreaterThanOrEqual(rank[conn[i - 1].kind]); });
    expect(own.map((s) => s.kind).lastIndexOf('connection')).toBeLessThan(own.map((s) => s.kind).indexOf('note') === -1 ? 1e9 : own.map((s) => s.kind).indexOf('note'));
    expect(steps.filter((s) => s.kind === 'connection')).toHaveLength(m.connections.length);
  });
  it('never tells anyone to connect A3144 VCC and quotes the unknown instead', () => {
    expect(steps.some((s) => s.kind === 'connection' && s.component === 'a3144' && /VCC/.test(s.title))).toBe(false);
    const note = steps.find((s) => s.kind === 'note' && s.component === 'a3144' && /VCC/.test(s.title));
    expect(note.purpose).toMatch(/NOT VERIFIED/);
    expect(note.verification).toBe('Not documented / not verified');
    steps.forEach((s) => expect(`${s.title} ${s.purpose} ${s.why}`).not.toMatch(/connect[^.]*a3144[^.]*3\.3\s?V/i));
  });
  it('gives requirements only from documented voltage or registry electrical text, otherwise "not recorded" (null)', () => {
    steps.filter((s) => s.kind === 'connection').forEach((s) => {
      const r = m.connections.find((c) => c.id === s.connectionId);
      const expected = [r.voltage && `${r.voltage} (documented)`, r.electrical].filter(Boolean).join(' ') || null;
      expect(s.requirements).toBe(expected);
    });
    expect(steps.find((s) => s.connectionId === 'cable:cab-psu-bts7960').caution).toMatch(/24 V motor circuit/);
  });
  it('keeps firmware and documented provenance distinct in the verification text', () => {
    const fw = steps.find((s) => s.connectionId?.startsWith('sig:'));
    const dc = steps.find((s) => s.connectionId?.startsWith('net:'));
    expect(fw.verification).toMatch(/verification required/);
    expect(dc.verification).toMatch(/Documented intent, not verified/);
  });
  it('persists the user-reported checklist, tolerates corrupt storage, and counts connection steps only', () => {
    const st = fake();
    expect(loadChecklist(st).size).toBe(0);
    const first = steps.find((s) => s.kind === 'connection').id;
    saveChecklist(st, new Set([first, 'intro:ina219']));
    expect(JSON.parse(st.d[GUIDE_STORAGE_KEY])).toContain(first);
    expect(loadChecklist(st).has(first)).toBe(true);
    expect(progress(steps, loadChecklist(st))).toEqual({ done: 1, total: m.connections.length });
    expect(loadChecklist(fake({ [GUIDE_STORAGE_KEY]: '{not json' })).size).toBe(0);
    expect(loadChecklist(fake({ [GUIDE_STORAGE_KEY]: '{"a":1}' })).size).toBe(0);
    expect(loadChecklist(null).size).toBe(0);
    expect(saveChecklist({ setItem() { throw new Error('full'); } }, new Set())).toBe(false);
  });
});

describe('diagnosis', () => {
  const comp = m.byId.ina219;
  const live = { connection: 'CONNECTED', handshake: true, telemetry_fresh: true };
  it('says disconnected without a device and does not interpret states then', () => {
    const r = componentStatus(comp, { state: 'signal_valid' }, { connection: 'DISCONNECTED', handshake: false });
    expect(r.level).toBe('disconnected'); expect(r.causes).toEqual([]);
    expect(componentStatus(comp, null, null).level).toBe('disconnected');
  });
  it('maps every state the fixtures use, and a failure lists wiring, power and device causes without naming a wire', () => {
    const inv = composeInventory(descriptor, statesFault);
    inv.items.forEach((item) => {
      const r = componentStatus(m.byId[item.id], item, live);
      expect(['ok', 'fault', 'unavailable', 'stale', 'unknown']).toContain(r.level);
      expect(`${r.label} ${r.detail} ${r.causes.join(' ')}`).not.toMatch(/\b(SDA|SCL|MOSI|MISO|GPIO\s?\d+)\b|wire is|cable is/i);
    });
    const f = componentStatus(comp, { state: 'unresponsive' }, live);
    expect(f.level).toBe('fault');
    expect(f.causes.join(' ')).toMatch(/wiring/); expect(f.causes.join(' ')).toMatch(/power/); expect(f.causes.join(' ')).toMatch(/faulty device/);
    expect(componentStatus(comp, { state: 'unavailable' }, live).level).toBe('unavailable');
    expect(componentStatus(comp, { state: 'stale' }, live).level).toBe('stale');
    expect(componentStatus(comp, { state: 'signal_valid' }, { ...live, telemetry_fresh: false }).level).toBe('stale');
    expect(componentStatus(comp, { state: 'signal_valid' }, live).level).toBe('ok');
    expect(componentStatus(comp, { state: 'configured' }, live).level).toBe('unknown');
  });
});
