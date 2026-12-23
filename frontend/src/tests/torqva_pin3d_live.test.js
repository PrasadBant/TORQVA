// @vitest-environment node
// Live layer of the Pin Mapping workspace (pin3d/live.js): the connection indicator and the sensor chips. Pure functions, tested without React or WebGL.
// The inventory items are composed from the captured backend payloads (fixtures/hw_descriptor.json + hw_states_good.json), so the measurement shapes are real.
import { describe, it, expect, vi } from 'vitest';
import descriptor from './fixtures/hw_descriptor.json';
import statesGood from './fixtures/hw_states_good.json';
import { composeInventory } from '../hardware/hwUtil.js';
import { connectionIndicator, liveChips, fmtReading, readingOf, relTime, createThrottle, isSimulated } from '../hardware/pin3d/live.js';

const inv = composeInventory(descriptor, statesGood);
const LIVE = { connection: 'CONNECTED', handshake: true, origin: 'physical_device', telemetry_fresh: true };
const NOW = Date.parse('2026-12-11T12:00:00Z');

describe('connectionIndicator', () => {
  it('live: handshake and fresh telemetry', () => {
    const c = connectionIndicator({ snap: LIVE, now: NOW });
    expect(c).toMatchObject({ key: 'live', tone: 'ok', text: 'Live · telemetry fresh' });
    expect(c.glyph).toBeTruthy();
  });
  it('stale: handshake without fresh telemetry', () => {
    expect(connectionIndicator({ snap: { ...LIVE, telemetry_fresh: false }, now: NOW })).toMatchObject({ key: 'stale', tone: 'warn', text: 'Device connected · telemetry stale' });
  });
  it('no device: no handshake, or no snapshot at all', () => {
    for (const snap of [null, { connection: 'DISCONNECTED', handshake: false, telemetry_fresh: false }]) {
      expect(connectionIndicator({ snap, now: NOW })).toMatchObject({ key: 'nodevice', tone: 'off', text: 'No device · source configuration only' });
    }
  });
  it('simulation: a handshaken board in firmware-simulation mode, or a snapshot that says simulated', () => {
    expect(connectionIndicator({ snap: { ...LIVE, origin: 'device_firmware_simulation' }, now: NOW })).toMatchObject({ key: 'sim', text: 'Simulation · simulated values' });
    expect(connectionIndicator({ snap: { ...LIVE, simulated: true }, now: NOW }).key).toBe('sim');
    expect(connectionIndicator({ snap: LIVE, sim: true, now: NOW }).key).toBe('sim');
    expect(isSimulated({ handshake: false, origin: 'device_firmware_simulation' })).toBe(false);          // no handshake: no values at all, so "no device", not "simulated"
  });
  it('backend unreachable with a cached table names the age of the cache, and wins over the device state', () => {
    const c = connectionIndicator({ snap: LIVE, pinsError: new Error('Failed to fetch'), cache: { saved_at: NOW - 3 * 60000 }, now: NOW });
    expect(c).toMatchObject({ key: 'unreachable', tone: 'crit', text: 'Backend unreachable · pin table cached 3 min ago' });
    expect(connectionIndicator({ snap: null, unreachable: true, cache: { saved_at: NOW - 2000 }, now: NOW }).text).toBe('Backend unreachable · pin table cached just now');
  });
  it('backend unreachable and nothing cached', () => {
    expect(connectionIndicator({ pinsError: new Error('x'), cache: null, now: NOW })).toMatchObject({ key: 'unreachable', text: 'Backend unreachable · no pin table yet' });
  });
});

describe('formatting', () => {
  it('uses the digits of each unit', () => {
    expect(fmtReading(1234.56, 'rpm')).toBe('1235 rpm');
    expect(fmtReading(24.1234, 'V')).toBe('24.12 V');
    expect(fmtReading(1.005, 'A')).toMatch(/^1\.0\d A$/);
    expect(fmtReading(31.26, '°C')).toBe('31.3 °C');
    expect(fmtReading(0.01234, 'g')).toBe('0.012 g');
    expect(fmtReading(-42.25, 'dBFS')).toBe('-42.3 dBFS');
  });
  it('never turns a missing value into a number', () => {
    for (const v of [null, undefined, NaN, Infinity, '']) expect(fmtReading(v, 'V')).toBe('—');
  });
  it('relative time', () => {
    expect(relTime(NOW - 30000, NOW)).toBe('30 s ago');
    expect(relTime(NOW - 2 * 3600000, NOW)).toBe('2 h ago');
    expect(relTime(NOW - 3 * 86400000, NOW)).toBe('3 d ago');
    expect(relTime(null, NOW)).toBeNull();
  });
});

describe('readingOf and liveChips', () => {
  const values = {
    rpm: { value: 1480.4, valid: true }, voltage: { value: 24.0567, valid: true }, current: { value: 1.234, valid: true }, power: { value: 29.7, valid: true },
    housing: { value: 31.26, valid: true, stale: true }, acceleration: { value: 1.00012, valid: true }, microphone: { value: -40.04, valid: true },
  };
  const snap = { ...LIVE, values };

  it('builds one chip per sensor with a valid reading, formatted per unit; power (computed) is left out of the INA219 chip', () => {
    const chips = liveChips(null, inv, snap);
    expect(chips.a3144.text).toBe('1480 rpm');
    expect(chips.ina219.text).toBe('24.06 V · 1.23 A');
    expect(chips.ina219.title).toMatch(/Motor power 29\.7 W/);                     // the full set stays in the title, with provenance
    expect(chips.ina219.title).toMatch(/MEASURED/);
    expect(chips.adxl345.text).toBe('1.000 g');
    expect(chips.inmp441.text).toBe('-40.0 dBFS');
    for (const c of Object.values(chips)) { expect(['ok', 'warn', 'crit', 'off', 'info']).toContain(c.tone); expect(typeof c.stale).toBe('boolean'); }
  });
  it('a stale reading is flagged STALE and warns', () => {
    const chips = liveChips(null, inv, snap);
    expect(chips.ds18b20).toMatchObject({ text: '31.3 °C · STALE', stale: true, tone: 'warn' });
  });
  it('components without a valid reading get no chip: invalid, unavailable, non-finite or missing values never become a number', () => {
    const bad = { ...LIVE, values: { rpm: { value: 0, valid: false }, voltage: { value: null, valid: true }, current: { value: NaN, valid: true }, housing: { value: 'x', valid: true } } };
    const chips = liveChips(null, inv, bad);
    expect(chips).toEqual({});
    expect(liveChips(null, inv, { values: {} })).toEqual({});
    expect(liveChips(null, null, snap)).toEqual({});
    // The inventory says the vibration RMS is unavailable: even a finite stream value is not shown.
    const m = inv.items.find((i) => i.id === 'adxl345').measurements.find((x) => x.signal === 'vibration_rms');
    expect(m.status).toBe('unavailable');
    expect(readingOf(m, { values: { vibration_rms: { value: 0.2, valid: true } } })).toBeNull();
  });
  it('the scene model limits the chips to drawn components', () => {
    const chips = liveChips({ byId: { a3144: {} } }, inv, snap);
    expect(Object.keys(chips)).toEqual(['a3144']);
  });
});

describe('createThrottle', () => {
  it('passes at most one update per window and always delivers the latest', () => {
    let t = 0; const timers = []; const out = [];
    const th = createThrottle((v) => out.push(v), 250, { clock: () => t, timers: { set: (f, ms) => { timers.push({ f, at: t + ms }); return timers.length; }, clear: () => {} } });
    th.push(1);                       // first: immediate
    t = 50; th.push(2); t = 100; th.push(3);
    expect(out).toEqual([1]);
    t = 250; timers.shift().f();       // the window ends: the latest value arrives
    expect(out).toEqual([1, 3]);
    t = 600; th.push(4);
    expect(out).toEqual([1, 3, 4]);
  });
  it('cancel drops a pending update', () => {
    vi.useFakeTimers();
    const out = []; const th = createThrottle((v) => out.push(v), 250);
    th.push('a'); th.push('b'); th.cancel(); vi.advanceTimersByTime(500);
    expect(out).toEqual(['a']);
    vi.useRealTimers();
  });
});
