// @vitest-environment node
// Digital Twin hardware upgrade (software only): component inventory, pin map against the firmware header, indicator and RFID semantics, motion state,
// replay mapping (old and new recording schemas), simulation honesty, and the read-only guarantee of the new modules.
import { describe, expect, it } from 'vitest';
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';

const dir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const root = path.resolve(dir, '..', '..');
const { COMPONENTS, COMPONENT, PINS, LED_ORDER, EXPLODE, KEY_PRESENT } = await import('../shared/twinParts.js');
const { physHardware, simHardware, motionState, keyTone, rfidEventLine } = await import('../shared/twinHardware.js');
const { rowAt, replaySnap, replayModel, rfidEvents } = await import('../shared/twinReplay.js');
const { physTwin } = await import('../pages/physical/twin.jsx');
const { buildRig, LED_MATS } = await import('../shared/twin3d/assembly.js');

const NOW = 1_800_000_000;
const val = (value, extra = {}) => ({ value, valid: true, stale: false, origin: 'device_measurement', received_unix: NOW, ...extra });
const snap = (over = {}) => ({
  connection: 'CONNECTED', handshake: true, origin: 'physical_device', telemetry_fresh: true, last_rx_unix: NOW, drive: 'OPEN_LOOP', device_id: 'RIG-1', firmware: '3.2.6',
  values: { rpm: val(1200), setpoint: val(1500, { origin: 'device_command_state' }), current: val(1.2), voltage: val(24), power: val(28.8), housing: val(31), duty: val(40),
    vibration: val(0.05, { origin: 'derived_on_device_from_fifo' }), acceleration: { ...val(1.0), x_g: 0.1, y_g: 0.2, z_g: 0.97 } },
  audio: { valid: true, dbfs: -42.1, rms: 0.006, peak: 0.05, crest_factor: 4.1, dominant_hz: 120, spectral_centroid_hz: 900, band_low_pct: 30, band_mid_pct: 60, band_high_pct: 10, clipping: false, quality: 1, stale: false, received_unix: NOW },
  vib: { valid: true, rms_g: 0.05, fs_hz: 400, samples: 256, overruns: 0, stale: false, spectrum: { first_hz: 2, step_hz: 2, rms_mg: [1, 5, 2] }, orders: { o1: 0.01, o2: 0.005, o3: null } },
  sensor_health_leds: [1, 1, 0, 1, 1], hw_state: { received_unix: NOW }, rfid: { health: 1, events: [], keys: { count: 2, enrolling: false, stale: false } }, ...over,
});

describe('component inventory', () => {
  it('has every installed component exactly once, with metadata', () => {
    const ids = COMPONENTS.map((c) => c.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const id of ['hall', 'temp', 'accel', 'ina', 'driver', 'controller', 'oled', 'leds', 'buzzer', 'rfid', 'rfidKey', 'mic', 'motor', 'shaft', 'base', 'psu', 'harness']) expect(COMPONENT[id], id).toBeTruthy();
    for (const c of COMPONENTS) { expect(c.name && c.part && c.role && c.placement && c.anchor && c.node, c.id).toBeTruthy(); expect(EXPLODE[c.node], `${c.id} node ${c.node}`).toBeTruthy(); }
    expect(Math.hypot(...KEY_PRESENT)).toBeGreaterThan(0);
  });

  it('every pin in the twin metadata equals the firmware header (pinmap.h), and the header has no pin the twin omits', () => {
    const h = fs.readFileSync(path.join(root, 'firmware/lib/torqva_core/drivers/pinmap.h'), 'utf8');
    const fw = Object.fromEntries([...h.matchAll(/constexpr int (\w+)\s*=\s*(\d+)\s*;/g)].map((m) => [m[1], Number(m[2])]));
    const twin = Object.fromEntries(Object.values(PINS).flat().map(([n, g]) => [n, g]));
    for (const [n, g] of Object.entries(twin)) expect(fw[n], `${n} in pinmap.h`).toBe(g);
    // the prompt's reference table, checked against the header as well (the twin must not follow an outdated table)
    const ref = { R_EN: 18, L_EN: 21, RPWM: 38, LPWM: 39, HALL_INPUT: 9, INA_SDA: 7, INA_SCL: 8, TEMP_DATA: 6, ADXL_SDA: 16, ADXL_SCL: 17, OLED_SDA: 4, OLED_SCL: 5, LED_MOTOR: 10, LED_TEMP: 11, LED_ACCEL: 12, LED_INA: 13, LED_MIC: 42,
      BUZZER: 14, RFID_SS: 1, RFID_SCK: 2, RFID_MOSI: 3, RFID_MISO: 40, RFID_RST: 41, MIC_BCLK: 47, MIC_WS: 48, MIC_DIN: 46 };
    for (const [n, g] of Object.entries(ref)) { expect(fw[n], n).toBe(g); expect(twin[n], `twin ${n}`).toBe(g); }
  });

  it('the 3D rig contains the RC522, key, INMP441, five individually lit LEDs, buzzer and OLED, each once', () => {
    const rig = buildRig();
    const parts = new Set(rig.meshes.map((m) => m.userData.part));
    for (const id of ['rfid', 'rfidKey', 'mic', 'leds', 'buzzer', 'oled']) expect(parts.has(id), id).toBe(true);
    const ledMats = rig.meshes.filter((m) => m.userData.part === 'leds' && LED_MATS.includes(m.userData.mat)).map((m) => m.userData.mat);
    expect(new Set(ledMats).size).toBe(5);
    expect(LED_ORDER.map(([m]) => m)).toEqual(LED_MATS);                                          // LED1..LED5 order = firmware order
    for (const c of COMPONENTS) expect(parts.has(c.id), c.id).toBe(true);
    rig.dispose();
  });
});

describe('indicators and RFID', () => {
  const ctx = (s, o = {}) => ({ handshake: true, fresh: true, physical: true, now: NOW, vals: s.values, read: () => ({}), ...o });
  it('lights an LED only from the reported state; stale or missing state is unknown, never "off" or "on"', () => {
    const on = physHardware(snap(), ctx(snap())).indicators.leds;
    expect(LED_MATS.map((m) => on[m])).toEqual(['on', 'on', 'off', 'on', 'on']);
    const stale = physHardware(snap(), ctx(snap(), { fresh: false })).indicators.leds;
    expect(Object.values(stale)).toEqual(Array(5).fill('unknown'));
    const none = physHardware(snap({ sensor_health_leds: null }), ctx(snap())).indicators.leds;
    expect(Object.values(none)).toEqual(Array(5).fill('unknown'));
    const off = physHardware({ connection: 'DISCONNECTED', handshake: false, values: {} }, ctx({ values: {} }, { handshake: false })).indicators.leds;
    expect(Object.values(off)).toEqual(Array(5).fill('unknown'));
    const faulted = physHardware(snap({ sensor_health_leds: [1, 2, 1, 2, 1] }), ctx(snap())).indicators.leds;
    expect(LED_MATS.map((m) => faulted[m])).toEqual(['on', 'off', 'on', 'off', 'on']);
  });

  it('moves the key only for a recent reported RFID event, with the tone of the event; an old event leaves it at rest', () => {
    const ev = (o) => ({ event: 'TAP', action: 'START', authorized: true, tag_hash: 'a1b2c3d4e5', reason: 'ok', target_rpm: 1500, received_unix: NOW - 2, ...o });
    expect(keyTone(ev(), NOW)).toBe('ok');
    expect(keyTone(ev({ action: 'STOP', target_rpm: 0 }), NOW)).toBe('ok');
    expect(keyTone(ev({ action: 'DENIED', authorized: false }), NOW)).toBe('crit');
    expect(keyTone(ev({ event: 'ENROL' }), NOW)).toBe('info');
    expect(keyTone(ev({ received_unix: NOW - 60 }), NOW)).toBeNull();
    expect(keyTone(null, NOW)).toBeNull();
    const s = snap({ rfid: { health: 1, events: [ev()], keys: null } });
    const hw = physHardware(s, ctx(s));
    expect(hw.indicators.key).toBe('ok');
    expect(hw.indicators.keyNote).toMatch(/not known/);
    expect(rfidEventLine(ev(), NOW)).toMatch(/requested 1500 rpm/);
    const nonPhysical = physHardware(s, ctx(s, { physical: false }));
    expect(nonPhysical.indicators.key).toBeNull();                                              // a board in firmware-simulation mode is not a physical key event
  });

  it('a key event is shown pseudonymised and never carries a command', () => {
    const src = fs.readFileSync(path.join(dir, 'shared/twinHardware.js'), 'utf8');
    expect(src).not.toMatch(/api\./);
    expect(rfidEventLine({ event: 'TAP', action: 'START', authorized: true, tag_hash: 'deadbeefcafe1234', received_unix: NOW }, NOW)).toContain('deadbeef');
    expect(rfidEventLine({ event: 'TAP', action: 'START', authorized: true, tag_hash: 'deadbeefcafe1234', received_unix: NOW }, NOW)).not.toContain('cafe1234');
  });
});

describe('microphone honesty', () => {
  it('labels the level as uncalibrated dBFS, never dB SPL, and flags clipping', () => {
    const s = snap();
    const mic = physHardware(s, { handshake: true, fresh: true, physical: true, now: NOW, vals: s.values, read: () => ({}) }).parts.find((p) => p.id === 'mic');
    const lvl = mic.readings.find((r) => r.key === 'sound_dbfs');
    expect(lvl.unit).toBe('dBFS'); expect(lvl.label).toMatch(/uncalibrated/i); expect(lvl.note).toMatch(/NOT sound pressure/);
    expect(mic.readings.every((r) => !/SPL/i.test(`${r.label} ${r.unit}`))).toBe(true);        // no reading is presented as sound pressure level
    const c = snap(); c.audio.clipping = true;
    const clipped = physHardware(c, { handshake: true, fresh: true, physical: true, now: NOW, vals: c.values, read: () => ({}) }).parts.find((p) => p.id === 'mic');
    expect(clipped.notes.join(' ')).toMatch(/CLIPPING/); expect(clipped.tone).toBe('warn');
  });
  it('an invalid or absent microphone frame is invalid / unavailable, not zero', () => {
    const s = snap(); s.audio = { ...s.audio, valid: false, dbfs: null, rms: null };
    const mic = physHardware(s, { handshake: true, fresh: true, physical: true, now: NOW, vals: s.values, read: () => ({}) }).parts.find((p) => p.id === 'mic');
    expect(mic.readings.find((r) => r.key === 'sound_dbfs')).toMatchObject({ value: null, status: expect.stringMatching(/invalid|unavailable/) });
    const n = snap({ audio: null });
    const none = physHardware(n, { handshake: true, fresh: true, physical: true, now: NOW, vals: n.values, read: () => ({}) }).parts.find((p) => p.id === 'mic');
    expect(none.readings.every((r) => r.status === 'unavailable' && r.value === null)).toBe(true);
    const valsOnly = snap({ audio: null, values: { ...snap().values, sound_dbfs: val(-38.5) } });
    const recovered = physHardware(valsOnly, { handshake: true, fresh: true, physical: true, now: NOW, vals: valsOnly.values, read: () => ({}) }).parts.find((p) => p.id === 'mic');
    expect(recovered.readings.find((r) => r.key === 'sound_dbfs')).toMatchObject({ value: -38.5, status: 'ok' });
  });
});

describe('Digital Twin sensor sync and recovery', () => {
  it('treats stale valid readings as stale (not invalid) and keeps ADXL345 ok when 5Hz accel is live before FIFO vib window', () => {
    const base = snap();
    const accelOnly = physTwin({
      ...base,
      vib: null,
      values: { ...base.values, vibration: { value: null, valid: false, stale: false, origin: 'unavailable' } },
    });
    const accelPart = accelOnly.parts.find((p) => p.id === 'accel');
    expect(accelPart.readings.find((r) => r.key === 'acceleration').status).toBe('ok');
    expect(accelPart.readings.find((r) => r.key === 'vibration').optional).toBe(true);

    const staleSnap = physTwin({
      ...base,
      values: { ...base.values, current: { value: 1.4, valid: false, stale: true, origin: 'device_measurement', received_unix: NOW - 10 } },
    });
    expect(staleSnap.parts.find((p) => p.id === 'ina').readings.find((r) => r.key === 'current')).toMatchObject({ value: 1.4, status: 'stale' });
  });
});

describe('motion state and requested vs measured speed', () => {
  it('turns only on a fresh valid measured speed, stops only on a fresh valid low one, and is UNKNOWN otherwise', () => {
    const r = (v, o = {}) => ({ value: v, valid: true, stale: false, ...o });
    const m = (rpmRecord, o = {}) => motionState({ rpmRecord, fresh: true, physical: true, handshake: true, ...o });
    expect(m(r(1200))).toBe('turning'); expect(m(r(10))).toBe('stopped');
    expect(m(r(1200, { stale: true }))).toBe('unknown'); expect(m(r(1200, { valid: false }))).toBe('unknown'); expect(m(undefined)).toBe('unknown');
    expect(m(r(1200), { fresh: false })).toBe('unknown'); expect(m(r(1200), { handshake: false })).toBe('unknown'); expect(m(r(1200), { physical: false })).toBe('unknown');
  });
  it('the requested speed never turns the shaft: a setpoint without measured speed leaves the motion unknown', () => {
    const s = snap(); s.values.rpm = { value: null, valid: false, stale: false, origin: 'unavailable' };
    const model = physTwin(s);
    expect(model.motion).toMatchObject({ spinning: false, known: false, state: 'unknown', rpm: null, requested: 1500 });
    const ok = physTwin(snap());
    expect(ok.motion).toMatchObject({ spinning: true, known: true, rpm: 1200, requested: 1500 });
    const stale = physTwin(snap({ telemetry_fresh: false }));
    expect(stale.motion.known).toBe(false); expect(stale.motion.note).toMatch(/not confirmed stopped/);
    const gone = physTwin({ connection: 'DISCONNECTED', handshake: false, values: {} });
    expect(gone.motion.known).toBe(false); expect(gone.motion.spinning).toBe(false);
  });
  it('the physical accelerometer reports device-computed vibration, raw axes, spectrum and orders, and never a displacement', () => {
    const model = physTwin(snap());
    const a = model.parts.find((p) => p.id === 'accel');
    const keys = a.readings.map((r) => r.key);
    for (const k of ['vibration', 'vib_peak', 'vib_crest', 'vib_dom_freq', 'acceleration', 'accel_x', 'accel_y', 'accel_z']) expect(keys, k).toContain(k);
    expect(a.spectrum.rms_mg).toEqual([1, 5, 2]); expect(a.orders.o1).toBe(0.01);
    expect(JSON.stringify(a)).not.toMatch(/displacement(?! )/i === null ? '' : /mm\b/);
    expect(model.parts.map((p) => p.id)).toEqual(expect.arrayContaining(['rfid', 'mic', 'leds', 'oled', 'buzzer']));
    expect(model.kpis.some(([p, k]) => p === 'accel' && k === 'vibration')).toBe(true);
  });
});

describe('simulation does not invent the new hardware', () => {
  it('has no value for the microphone, RFID reader or LEDs, and no indicator is lit', () => {
    const h = simHardware();
    for (const id of ['rfid', 'mic', 'leds']) expect(h.parts.find((p) => p.id === id).readings.every((r) => r.value === null && r.status === 'unavailable')).toBe(true);
    expect(Object.values(h.indicators.leds)).toEqual(Array(5).fill('unknown')); expect(h.indicators.key).toBeNull();
  });
});

describe('historical replay', () => {
  const NOW = Date.now() / 1000;                                                                  // the mapping compares event times with the real clock
  const header = ['time_s', 'rpm[rpm]', 'rpm_valid', 'current[A]', 'current_valid', 'voltage[V]', 'voltage_valid', 'power[W]', 'power_valid', 'housing_temp[C]', 'housing_temp_valid', 'duty[%]', 'duty_valid'];
  const v1 = { session: 'S1', mode: 'PHYSICAL', schema: 'torqva-csv-v1', columns: header, rows: [[0, 100, 1, 1, 1, 24, 1, 24, 1, 30, 1, 10, 1], [1, 1200, 1, 1.2, 1, 24, 1, 28.8, 1, 31, 1, 40, 1], [2, null, 0, 1.2, 1, 24, 1, 28.8, 1, 31, 1, 40, 1]],
    samples_total: 3, thinned_every: 1, events: [{ time_s: 1, type: 'RFID_LOCAL_ACTION', details: 'TAP act=START rsn=ok tag=abcdef0123456789' }, { time_s: 1.5, type: 'DRIVE_COMMAND', details: 'x' }] };
  it('finds the row at a time and never looks ahead', () => {
    expect(rowAt(v1.rows, -5)).toBe(0); expect(rowAt(v1.rows, 0.99)).toBe(0); expect(rowAt(v1.rows, 1)).toBe(1); expect(rowAt(v1.rows, 99)).toBe(2); expect(rowAt([], 1)).toBe(-1);
  });
  it('an old schema without microphone or vibration columns leaves those parts UNAVAILABLE (nothing filled in)', () => {
    const s = replaySnap(v1, 1.2, NOW);
    expect(s.audio).toBeNull(); expect(s.vib).toBeNull(); expect(s.sensor_health_leds).toBeNull();
    const model = replayModel(physTwin(s), v1, s, 2);
    expect(model.replay).toBe(true); expect(model.sourceTag).toBe('HISTORICAL'); expect(model.state.label).toBe('HISTORICAL REPLAY');
    const mic = model.parts.find((p) => p.id === 'mic');
    expect(mic.readings.every((r) => r.value === null && r.status === 'unavailable')).toBe(true);
    const hall = model.parts.find((p) => p.id === 'hall');
    expect(hall.readings.find((r) => r.key === 'rpm')).toMatchObject({ value: 1200, status: 'ok' });
    expect(hall.readings.find((r) => r.key === 'rpm').observed).toMatch(/recorded at t = 1\.0 s/);
    expect(model.motion).toMatchObject({ spinning: true, known: true, rpm: 1200 });
    expect(Object.values(model.indicators.leds)).toEqual(Array(5).fill('unknown'));
  });
  it('a recorded invalid speed makes the motion unknown (not stopped) and shows the value unavailable', () => {
    const s = replaySnap(v1, 2.5, NOW);
    const model = replayModel(physTwin(s), v1, s, 2);
    expect(model.motion).toMatchObject({ spinning: false, known: false, state: 'unknown' });
    expect(model.parts.find((p) => p.id === 'hall').readings.find((r) => r.key === 'rpm').value).toBeNull();
  });
  it('recorded RFID events are read from the events and move the key only around their own time', () => {
    expect(rfidEvents(v1.events)).toHaveLength(1);
    const near = replaySnap(v1, 1.5, NOW); const model = replayModel(physTwin(near), v1, near, 2);
    expect(model.indicators.key).toBe('ok');
    const before = replaySnap(v1, 0.5, NOW); expect(replayModel(physTwin(before), v1, before, 2).indicators.key).toBeNull();
    const later = replaySnap({ ...v1, rows: [...v1.rows, [30, 5, 1, 1, 1, 24, 1, 24, 1, 30, 1, 10, 1]] }, 30, NOW); expect(replayModel(physTwin(later), v1, later, 30).indicators.key).toBeNull();
  });
  it('a newer schema with microphone and vibration columns maps them', () => {
    const cols = [...header, 'vib_rms[g]', 'vib_rms_valid', 'sound_dbfs[dBFS]', 'sound_rms', 'sound_dom_freq[Hz]', 'sound_centroid[Hz]', 'sound_valid', 'accel_x[g]', 'accel_y[g]', 'accel_z[g]', 'accel_mag[g]', 'accel_valid'];
    const d = { ...v1, schema: 'torqva-csv-v2', columns: cols, rows: [[1, 1200, 1, 1.2, 1, 24, 1, 28.8, 1, 31, 1, 40, 1, 0.07, 1, -40, 0.01, 150, 800, 1, 0.1, 0.2, 0.97, 1.0, 1]] };
    const s = replaySnap(d, 1, NOW);
    expect(s.audio).toMatchObject({ valid: true, dbfs: -40, dominant_hz: 150 }); expect(s.vib).toMatchObject({ valid: true, rms_g: 0.07 });
    const model = physTwin(s);
    expect(model.parts.find((p) => p.id === 'mic').readings.find((r) => r.key === 'sound_dbfs').value).toBe(-40);
    expect(model.parts.find((p) => p.id === 'accel').readings.find((r) => r.key === 'accel_z').value).toBe(0.97);
  });
});

describe('the twin stays read-only', () => {
  it('no new module imports a command API or issues a write', () => {
    for (const f of ['shared/twinHardware.js', 'shared/twinPhysMap.js', 'shared/twinReplay.js', 'shared/twinReplayBar.jsx', 'shared/twin3d/engine.js', 'shared/twin3d/viewport.jsx', 'shared/twin3d/assembly.js']) {
      const src = fs.readFileSync(path.join(dir, f), 'utf8');
      expect(src, f).not.toMatch(/api\.(deviceCommand|start|step|stop|approve|reject|resetEstop|deviceConnect|deviceDisconnect|commissioning\w*|rfid\w*|motor\w*|setpoint\w*)\b/);
      expect(src, f).not.toMatch(/method:\s*['"](POST|PUT|DELETE)/);
      expect(src, f).not.toMatch(/AudioContext|new Audio\(|\.play\(\)/);                          // no browser sound: the buzzer is visual only
    }
    const bar = fs.readFileSync(path.join(dir, 'shared/twinReplayBar.jsx'), 'utf8');
    expect([...bar.matchAll(/[^\w.]api\.(\w+)\(/g)].map((m) => m[1]).sort()).toEqual(['recordingRows', 'recordingSessions']);
  });
});

describe('Digital Twin parity with the Live Monitor (per-channel staleness)', () => {
  const slow = (v, extra = {}) => ({ value: v, valid: true, stale: false, origin: 'device_measurement', received_unix: NOW, ...extra });
  const mk = (over = {}) => snap({ values: { ...snap().values, sound_dbfs: slow(-30), vib_rms: slow(0.02), vib_peak: slow(0.04), vib_crest: slow(2), vib_dom_freq: slow(100), accel_x: slow(0.1), accel_y: slow(0.2), accel_z: slow(0.97), ...over.values }, ...over.top });
  const r = (m, part, key) => m.parts.find((p) => p.id === part).readings.find((x) => x.key === key);
  it('a gap in the fast frames stales speed/current but not the slow channels the backend still reports as valid', () => {
    const base = mk();
    const fast = { rpm: { ...base.values.rpm, stale: true }, current: { ...base.values.current, stale: true }, voltage: { ...base.values.voltage, stale: true } };
    const m = physTwin({ ...base, telemetry_fresh: false, values: { ...base.values, ...fast } });
    expect(r(m, 'hall', 'rpm').status).toBe('stale');
    expect(r(m, 'ina', 'voltage').status).toBe('stale');
    expect(r(m, 'temp', 'housing').status).toBe('ok');
    expect(r(m, 'mic', 'sound_dbfs').status).toBe('ok');
    expect(r(m, 'accel', 'vib_peak').status).toBe('ok');
    expect(m.parts.find((p) => p.id === 'rfid').readings[0].status).toBe('ok');
  });
  it('an unreachable backend stales every channel, slow ones included', () => {
    const m = physTwin(mk(), { unreachable: true });
    for (const [p, k] of [['hall', 'rpm'], ['temp', 'housing'], ['mic', 'sound_dbfs'], ['accel', 'vib_peak']]) expect(r(m, p, k).status, k).toBe('stale');
  });
  it('the microphone shows the same record the Live Monitor shows (values.sound_dbfs), including its own stale flag', () => {
    const m = physTwin(mk({ values: { sound_dbfs: slow(-33, { stale: true }) } }));
    expect(r(m, 'mic', 'sound_dbfs')).toMatchObject({ value: -33, status: 'stale' });
  });
  it('the 3D layer status of a part follows its worst reading, as its tone does', async () => {
    const { twinItems } = await import('../shared/twin.jsx');
    const { layerStatus } = await import('../shared/twin3d/viewport.jsx');
    const m = physTwin(mk({ values: { vib_peak: slow(null, { valid: false }) } }));
    const it = twinItems(m).find((i) => i.id === 'accel');
    expect(it.tone).toBe('crit'); expect(layerStatus(it)).toBe('invalid');
    const okItem = twinItems(physTwin(mk())).find((i) => i.id === 'accel');
    expect(okItem.tone).toBe('ok'); expect(layerStatus(okItem)).toBe('derived');
  });
  it('carries no ambient temperature reading', () => {
    const m = physTwin(mk());
    expect(m.parts.flatMap((p) => p.readings).some((x) => /ambient/i.test(`${x.key} ${x.label}`))).toBe(false);
  });
});
