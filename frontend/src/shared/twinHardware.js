// Digital Twin: the parts added for the current hardware (RC522 reader and key, INMP441 microphone, five status LEDs, buzzer, OLED) and the drive-motion state,
// mapped from what the backend reports. Pure functions, no fetching and no command API. A value is shown only as the device reported it: a missing, invalid or
// stale value stays marked as such, and nothing here is estimated, interpolated or invented.
//
// Sources (backend/torqva/telemetry/device_state.py snapshot): snap.audio (INMP441 feature summary, uncalibrated dBFS), snap.vib (ADXL345 vibration window computed on
// the device), snap.sensor_health_leds (LED1..LED5), snap.rfid ({ health, events[], keys }), snap.values (per-signal records with valid / stale / origin).
import { LED_ORDER } from './twinParts.js';

const finite = (v) => typeof v === 'number' && Number.isFinite(v);
const RFID_RECENT_S = 6;           // how long a reported RFID event keeps the key at the reader

/** Reading helper for values that live outside snap.values (audio / vib records carry their own `valid` and `stale`). */
export function rec({ key, label, unit, digits = 2, value, valid = true, stale = false, handshake, fresh, prov = 'MEASURED', note = null, observed = null, trend = false, extra = {} }) {
  let status;
  if (!handshake) status = 'unavailable';
  else if ((stale || !fresh) && finite(value)) status = 'stale';
  else if (value === null || value === undefined) status = valid === false ? 'invalid' : 'unavailable';
  else if (!finite(value) || valid === false) status = 'invalid';
  else status = 'ok';
  return { key, label, unit, digits, value: handshake && finite(value) ? value : null, status, prov, observed: observed || (handshake ? 'from the last frame' : '—'), trend, note: status === 'stale' ? 'Telemetry is stale: this is the last value received, not a live one.' : note, ...extra };
}

/** The status a reading has when the source simply does not provide it (never a number). */
export const notModelled = (key, label, unit, why) => ({ key, label, unit, digits: 0, value: null, status: 'unavailable', prov: 'SIMULATED', observed: '—', trend: false, note: why });

/** Motion state of the shaft: 'turning' | 'stopped' (both from a fresh valid measured speed) | 'unknown' (anything else: never assumed stopped). */
export function motionState({ rpmRecord, fresh, physical, handshake }) {
  const ok = !!(physical && handshake && fresh && rpmRecord && rpmRecord.valid && !rpmRecord.stale && finite(rpmRecord.value));
  if (!ok) return 'unknown';
  return rpmRecord.value > 50 ? 'turning' : 'stopped';
}

const READER = { 1: ['READER ONLINE', 'ok'], 2: ['READER NOT DETECTED', 'crit'] };
const ago = (unix, now) => (unix ? `${Math.max(0, now - unix).toFixed(1)} s ago` : 'never');

/** Describe the most recent RFID events; the tag is already a pseudonymous hash from the firmware (never a raw UID). */
export function rfidEventLine(ev, now) {
  if (!ev) return 'No RFID event has been reported.';
  const who = ev.tag_hash ? `key ${String(ev.tag_hash).slice(0, 8)}` : 'a key';
  const auth = ev.authorized ? 'registered' : 'NOT registered';
  const act = ev.action && ev.action !== 'NONE' ? `, action ${ev.action}` : '';
  const rpm = finite(ev.target_rpm) && ev.action === 'START' ? `, requested ${ev.target_rpm} rpm` : '';
  return `${ev.event || 'EVENT'}: ${who} (${auth})${act}${rpm}${ev.reason ? `, ${String(ev.reason).toLowerCase()}` : ''} (${ago(ev.received_unix, now)})`;
}

/** Engine tone for the key at the reader while a reported event is recent (null: the key stays at rest). */
export function keyTone(ev, now) {
  if (!ev || !finite(ev.received_unix) || now - ev.received_unix > RFID_RECENT_S) return null;
  if (/ENR/i.test(ev.event || '')) return 'info';
  if (ev.action === 'DENIED' || ev.authorized === false) return 'crit';
  return 'ok';
}

/**
 * Parts and indicator state for the physical device. `ctx`: { handshake, fresh, physical, vals, now, read }, where `read` is physTwin's reader for snap.values entries,
 * so the status rules (unavailable / invalid / stale / ok) are the same for every part.
 */
export function physHardware(snap, ctx) {
  const { handshake, fresh, physical, now, vals = {} } = ctx;
  const linkUp = ctx.linkUp ?? fresh;           // slow channels (INMP441, key list) carry their own stale clock; only a lost backend link stales them here
  const aud = handshake ? snap.audio : null;
  const prov = physical ? 'MEASURED' : 'SIMULATED';
  const audioRec = (key, label, unit, digits, field, extra = {}) => {
    const vObj = vals[key];
    if (vObj && vObj.origin !== 'unavailable') {          // the per-signal record is what the Live Monitor shows: same value, validity and 5 s stale clock
      return rec({ key, label, unit, digits, value: vObj.value, valid: vObj.valid, stale: !!vObj.stale, handshake, fresh: linkUp, prov,
        observed: ago(vObj.received_unix, now), note: vObj.note || null, ...extra });
    }
    if (aud) {
      return rec({ key, label, unit, digits, value: aud[field], valid: aud.valid, stale: !!aud.stale, handshake: handshake && !!aud, fresh: linkUp, prov,
        observed: ago(aud.received_unix, now), note: null, ...extra });
    }
    return rec({ key, label, unit, digits, value: null, valid: true, stale: false, handshake: false, fresh: linkUp, prov,
      observed: handshake ? 'not received' : '—', note: handshake ? 'The device has not reported microphone data.' : 'Hardware not connected: no reading.', ...extra });
  };
  const clipping = !!(aud && aud.valid && aud.clipping);
  const micOkVal = !!(aud?.valid || (vals.sound_dbfs?.valid && !vals.sound_dbfs?.stale));
  const mic = {
    id: 'mic', name: 'Microphone', short: 'Sound · INMP441', part: 'INMP441 I²S MEMS microphone', iface: 'I²S (BCLK 47, WS 48, SD 46)',
    readings: [
      audioRec('sound_dbfs', 'Relative sound level (uncalibrated dBFS)', 'dBFS', 1, 'dbfs', { trend: handshake, note: 'Relative to digital full scale. NOT sound pressure level: the microphone is not calibrated, so this is not dB SPL.' }),
      audioRec('sound_rms', 'Acoustic RMS (full-scale fraction)', '', 4, 'rms'),
      audioRec('sound_peak', 'Peak amplitude (full-scale fraction)', '', 3, 'peak'),
      audioRec('sound_crest', 'Crest factor', '', 2, 'crest_factor'),
      audioRec('sound_dom_freq', 'Dominant frequency', 'Hz', 0, 'dominant_hz'),
      audioRec('sound_centroid', 'Spectral centroid', 'Hz', 0, 'spectral_centroid_hz'),
    ],
    notes: [
      aud && aud.valid ? `Band energy: low ${finite(aud.band_low_pct) ? aud.band_low_pct.toFixed(0) : '—'} % · mid ${finite(aud.band_mid_pct) ? aud.band_mid_pct.toFixed(0) : '—'} % · high ${finite(aud.band_high_pct) ? aud.band_high_pct.toFixed(0) : '—'} % (firmware band split).` : 'No band energies: no valid microphone frame.',
      clipping ? 'CLIPPING: the input reached full scale, so the level and spectrum are not reliable.' : 'No clipping reported.',
      aud ? `Measurement quality flag from the firmware: ${aud.quality ?? '—'}.` : 'Measurement quality is reported by the firmware with each microphone frame.',
    ],
    tone: !handshake ? 'off' : (!aud && !micOkVal) ? 'off' : clipping ? 'warn' : undefined,
  };

  const events = handshake ? (snap.rfid?.events || []) : [];
  const last = events[events.length - 1];
  const health = handshake ? snap.rfid?.health : null;
  const [readerWord, readerTone] = READER[health] || ['READER UNKNOWN', 'off'];
  const keys = handshake ? snap.rfid?.keys : null;
  const rfid = {
    id: 'rfid', name: 'RFID reader', short: 'RFID · RC522', part: 'RC522 RFID reader (SPI)', iface: 'SPI (SS 1, SCK 2, MOSI 3, MISO 40, RST 41)',
    readings: [rec({ key: 'rfid_keys', label: 'Registered keys', unit: 'keys', digits: 0, value: keys ? keys.count : null, stale: !!(keys?.stale && health !== 1), handshake: handshake && !!keys, fresh: linkUp, prov: 'DEVICE',
      observed: keys ? 'from the key list report' : 'not reported', note: keys ? (keys.enrolling ? 'Enrolment window OPEN: the next key presented is registered.' : 'Enrolment window closed.') : 'The device has not reported its key list.' })],
    notes: [`Reader: ${readerWord}.`, `Last event: ${rfidEventLine(last, now)}`,
      'A registered key starts the motor at the 1500 RPM default or stops it; this twin only displays the event and never sends one. Keys are shown as the firmware\'s pseudonymous hash.'],
    tone: !handshake ? 'off' : readerTone === 'ok' ? (linkUp ? 'ok' : 'warn') : readerTone,
  };

  const ledRaw = handshake && Array.isArray(snap.sensor_health_leds) ? snap.sensor_health_leds : null;
  const leds = {};
  LED_ORDER.forEach(([mat], i) => { leds[mat] = ledRaw && fresh && physical ? (ledRaw[i] === 1 ? 'on' : 'off') : 'unknown'; });
  const lit = ledRaw ? ledRaw.filter((x) => x === 1).length : null;
  const ledPart = {
    id: 'leds', name: 'Sensor status LEDs', short: 'LEDs · 5', part: 'Five sensor-health LEDs (GPIO 10, 11, 12, 13, 42)', iface: 'GPIO 10, 11, 12, 13, 42',
    readings: [rec({ key: 'leds_on', label: 'Sensor-health LEDs lit', unit: 'of 5', digits: 0, value: lit, handshake: handshake && !!ledRaw, fresh, prov: 'DEVICE', observed: ledRaw ? ago(snap.hw_state?.received_unix, now) : 'not reported',
      note: ledRaw ? 'Reported by the firmware (hw frame). Lit = that sensor reported healthy.' : 'The device has not reported its LED states, so the LEDs are drawn unlit (state unknown, not "off").' })],
    notes: LED_ORDER.map(([mat, name, , what]) => `${name} ${what}: ${leds[mat] === 'on' ? 'lit' : leds[mat] === 'off' ? 'not lit' : 'unknown'}`),
  };

  const oled = {
    id: 'oled', name: 'OLED display', short: 'OLED · SH1106', part: 'SH1106 128×64 OLED', iface: 'Software I²C (SDA 4, SCL 5)', tone: 'off', summary: 'reconstructed', readings: [],
    notes: ['The firmware does not transmit the screen contents. This is a RECONSTRUCTION from telemetry, not the real screen:',
      handshake ? `Drive ${snap.drive || 'unknown'} · measured speed ${finite(ctx.vals.rpm?.value) && ctx.vals.rpm.valid ? `${Math.round(ctx.vals.rpm.value)} rpm` : 'unavailable'} · sensors lit ${lit ?? '—'} of 5` : 'Hardware not connected: nothing to reconstruct.'],
  };
  const buzzer = {
    id: 'buzzer', name: 'Buzzer', short: 'Buzzer', part: 'Sensor-fault buzzer (GPIO 14)', iface: 'GPIO 14', tone: 'off', summary: 'state not reported', readings: [],
    notes: ['The firmware does not report whether the buzzer is sounding, so the twin shows no state for it. The twin never plays sound.'],
  };

  const ev = events[events.length - 1];
  const tone = handshake && physical ? keyTone(ev, now) : null;
  const indicators = { leds, key: tone, keyNote: tone ? `RFID event reported: ${rfidEventLine(ev, now)} The key is drawn at the reader for this event only; its real position is not known.` : null };
  return { parts: [rfid, mic, ledPart, oled, buzzer], indicators };
}

/**
 * Simulated hardware peripherals for Digital Twin in Simulation mode.
 * When called with no arguments (or before a simulation has started), returns unavailable/unknown placeholders
 * so existing callers and tests without simulated peripheral payloads behave identically.
 * Every simulated channel is explicitly tagged `prov: 'SIMULATED'` (never `MEASURED`).
 */
export function simHardware(st = null, { stale = false } = {}) {
  const hw = st && st.t !== undefined && st.t !== null ? st.sim_hardware : null;
  if (!hw) {
    const no = (id, name, short, part, iface, what) => ({
      id, name, short, part, iface, tone: 'off', summary: 'not simulated',
      readings: [notModelled(`${id}_na`, what, '', 'The software simulator does not model this component, so there is no simulated value. Nothing is invented for it.')],
      notes: ['Simulation mode has no data for this component.'],
    });
    const parts = [
      no('rfid', 'RFID reader', 'RFID · RC522', 'RC522 RFID reader (SPI)', 'SPI (SS 1, SCK 2, MOSI 3, MISO 40, RST 41)', 'RFID events'),
      no('mic', 'Microphone', 'Sound · INMP441', 'INMP441 I²S MEMS microphone', 'I²S (BCLK 47, WS 48, SD 46)', 'Acoustic level'),
      no('leds', 'Sensor status LEDs', 'LEDs · 5', 'Five sensor-health LEDs', 'GPIO 10, 11, 12, 13, 42', 'LED states'),
      { id: 'oled', name: 'OLED display', short: 'OLED · SH1106', part: 'SH1106 128×64 OLED', iface: 'Software I²C (SDA 4, SCL 5)', tone: 'off', summary: 'not simulated', readings: [], notes: ['Simulation mode has no board and no display.'] },
      { id: 'buzzer', name: 'Buzzer', short: 'Buzzer', part: 'Sensor-fault buzzer (GPIO 14)', iface: 'GPIO 14', tone: 'off', summary: 'not simulated', readings: [], notes: ['Simulation mode has no buzzer state.'] },
    ];
    return { parts, indicators: { leds: Object.fromEntries(LED_ORDER.map(([m]) => [m, 'unknown'])), key: null, keyNote: null } };
  }

  const w = st.last_window || {};
  const when = finite(w.t) ? `simulation t = ${w.t.toFixed(0)} s` : `simulation t = ${Number(st.t).toFixed(0)} s`;
  const now = Date.now() / 1000;
  const simRec = (key, label, unit, digits, value, valid = true, note = null, extra = {}) => {
    const ok = valid !== false && finite(value);
    const status = !ok ? (valid === false ? 'invalid' : 'unavailable') : stale ? 'stale' : 'ok';
    return {
      key, label, unit, digits,
      value: valid !== false && finite(value) ? value : null,
      status, prov: 'SIMULATED', observed: when, trend: true,
      note: stale ? 'Telemetry is stale: this is the last simulated value received.' : note,
      ...extra,
    };
  };

  // Simulated INMP441 microphone (uncalibrated dBFS, NEVER dB SPL)
  const sndOk = w.valid !== false && w.sound_valid !== false;
  const clipping = !!(sndOk && w.sound_clipping);
  const mic = {
    id: 'mic', name: 'Microphone', short: 'Sound · INMP441', part: 'INMP441 I²S MEMS microphone (SIMULATED)',
    iface: 'Simulated I²S acoustic model (software only)',
    readings: [
      simRec('sound_dbfs', 'Relative sound level (uncalibrated dBFS, SIMULATED)', 'dBFS', 1, w.sound_dbfs, sndOk,
        'SIMULATED · Relative to digital full scale. NOT sound pressure level (not dB SPL).'),
      simRec('sound_rms', 'Acoustic RMS (full-scale fraction, SIMULATED)', '', 4, w.sound_rms, sndOk),
      simRec('sound_peak', 'Peak amplitude (full-scale fraction, SIMULATED)', '', 3, w.sound_peak, sndOk),
      simRec('sound_crest', 'Crest factor (SIMULATED)', '', 2, w.sound_crest, sndOk),
      simRec('sound_dom_freq', 'Dominant frequency (SIMULATED)', 'Hz', 0, w.sound_dom_freq, sndOk),
      simRec('sound_centroid', 'Spectral centroid (SIMULATED)', 'Hz', 0, w.sound_centroid, sndOk),
    ],
    notes: [
      sndOk ? `SIMULATED band energy: low ${finite(w.sound_band_low_pct) ? w.sound_band_low_pct.toFixed(0) : '—'} % · mid ${finite(w.sound_band_mid_pct) ? w.sound_band_mid_pct.toFixed(0) : '—'} % · high ${finite(w.sound_band_high_pct) ? w.sound_band_high_pct.toFixed(0) : '—'} %.`
        : 'SIMULATED microphone dropout / invalid frame: acoustic readings marked invalid.',
      clipping ? 'CLIPPING (SIMULATED): simulated acoustic input reached full scale (peak >= 1.0).' : 'No simulated clipping.',
      `SIMULATED quality flag: ${w.sound_quality || 'SIMULATED_NOMINAL'}.`,
    ],
    tone: stale ? 'warn' : !sndOk ? 'crit' : clipping ? 'warn' : 'ok',
  };

  // Simulated RC522 RFID reader
  const events = hw.rfid?.events || [];
  const lastEv = events[events.length - 1] || null;
  const keys = hw.rfid?.keys || { count: 1, enrolling: false };
  const rfid = {
    id: 'rfid', name: 'RFID reader', short: 'RFID · RC522', part: 'RC522 RFID reader (SIMULATED)',
    iface: 'Simulated virtual RFID bus (isolated from hardware)',
    readings: [simRec('rfid_keys', 'Simulated registered keys', 'keys', 0, keys.count, true, 'SIMULATED virtual key store; isolated from physical RC522.')],
    notes: [
      `Reader: ${hw.rfid?.reader_status || 'SIMULATED_ONLINE'} (SIMULATED).`,
      `Last event: ${rfidEventLine(lastEv, now)}`,
      'SIMULATED virtual key: registered tap toggles STOP / 1500 RPM; unregistered tap logs DENIED without moving motor.',
    ],
    tone: stale ? 'warn' : lastEv?.action === 'DENIED' ? 'crit' : 'ok',
  };

  // Simulated 5 sensor-health LEDs
  const ledRaw = Array.isArray(hw.sensor_health_leds) ? hw.sensor_health_leds : null;
  const leds = {};
  LED_ORDER.forEach(([mat], i) => { leds[mat] = ledRaw && !stale ? (ledRaw[i] ? 'on' : 'off') : 'unknown'; });
  const lit = ledRaw ? ledRaw.filter(Boolean).length : null;
  const ledPart = {
    id: 'leds', name: 'Sensor status LEDs', short: 'LEDs · 5', part: 'Five sensor-health LEDs (SIMULATED)',
    iface: 'Simulated sensor-health indicators',
    readings: [simRec('leds_on', 'Simulated sensor-health LEDs lit', 'of 5', 0, lit, true, 'SIMULATED: lit = simulated sensor channel healthy.')],
    notes: LED_ORDER.map(([mat, name, , what]) => `${name} ${what}: ${leds[mat] === 'on' ? 'lit (SIMULATED)' : leds[mat] === 'off' ? 'not lit (SIMULATED)' : 'unknown'}`),
    tone: stale ? 'warn' : lit !== null && lit < 5 ? 'warn' : 'ok',
  };

  // Reconstructed simulated SH1106 OLED
  const oledLines = Array.isArray(hw.oled?.lines) ? hw.oled.lines : [];
  const oled = {
    id: 'oled', name: 'OLED display', short: 'OLED · SH1106', part: 'SH1106 128×64 OLED (SIMULATED)',
    iface: 'Simulated display reconstruction', tone: stale ? 'warn' : 'ok', summary: 'SIMULATED', readings: [],
    notes: ['SIMULATED display reconstruction (software only; never touches physical OLED):', ...oledLines],
  };

  // Simulated buzzer (JSON state only, never plays audio)
  const bz = hw.buzzer || { active: false, pattern: 'NONE', reason: 'idle' };
  const buzzer = {
    id: 'buzzer', name: 'Buzzer', short: 'Buzzer', part: 'Sensor-fault buzzer (SIMULATED)',
    iface: 'Simulated alert state only', tone: bz.active ? 'warn' : 'off',
    summary: bz.active ? `SIMULATED ${bz.pattern || 'ACTIVE'}` : 'SIMULATED IDLE', readings: [],
    notes: [`SIMULATED buzzer state: ${bz.active ? `${bz.pattern} (${bz.reason})` : 'idle'}. Visual only — never plays audio.`],
  };

  const kTone = !stale ? keyTone(lastEv, now) : null;
  const indicators = {
    leds,
    key: kTone,
    keyNote: kTone ? `SIMULATED RFID event: ${rfidEventLine(lastEv, now)}` : null,
  };
  return { parts: [rfid, mic, ledPart, oled, buzzer], indicators };
}
