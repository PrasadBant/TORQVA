// Digital Twin, physical mode (mapping only; the page lives in pages/physical/twin.jsx and the replay uses this mapping too): maps the device stream (useDeviceStream: /device/status + the read-only WebSocket) onto the shared twin workspace.
// Read-only by construction: this module imports no command API and renders no control. A reading is shown only as the device reported it; a missing,
// invalid or stale reading stays marked as such. The shaft is animated only from a fresh, valid, physically measured speed.
import { fmt, title } from '../components/components.jsx';
import { plainText } from './plain.js';
import { physHardware, motionState } from './twinHardware.js';
import { getOperatingMode } from '../telemetry/devicePresentation.js';

const finite = (v) => typeof v === 'number' && Number.isFinite(v);
// Channels the backend stales with the fast-frame clock (snap.telemetry_fresh); every other channel carries its own stale flag.
const FAST = new Set(['rpm', 'current', 'voltage', 'power', 'duty', 'setpoint', 'pwm_req', 'ramp_up', 'ramp_down']);
const ago = (unix) => (unix ? `${fmt(Math.max(0, Date.now() / 1000 - unix), 1)} s ago` : 'never');
// Signals the backend keeps history for (serial_bridge.history_series); anything else has no trend.
const HISTORY = new Set(['rpm', 'current', 'voltage', 'power', 'duty', 'housing', 'acceleration', 'vibration', 'sound_dbfs']);
// Firmware trip reasons (torqva_core/safety.h TripReason) and the component whose reading or state the firmware tripped on.
// SENSOR_INVALID name no single drawn part (the latter shows up as the invalid reading itself).
const TRIP_PART = {
  OVER_CURRENT_SUSTAINED: ['ina', 'the INA219 current reading'], OVER_CURRENT_INSTANT: ['ina', 'the INA219 current reading'],
  VOLTAGE_LOW: ['ina', 'the INA219 bus-voltage reading'], VOLTAGE_HIGH: ['ina', 'the INA219 bus-voltage reading'],
  TEMP_STOP: ['temp', 'the housing temperature'], TEMP_RISE: ['temp', 'the housing temperature rise'], VIBRATION: ['accel', 'the accelerometer reading'],
  RPM_LOSS: ['hall', 'the measured speed'], HEARTBEAT_LOST: ['controller', 'the missing host heartbeat'], RESET_FAULT: ['controller', 'a controller restart'],
  OUTPUT_INIT_FAULT: ['driver', 'the motor-driver output stage'], OVERSPEED: ['hall', 'the measured speed above the overspeed limit'],
};

// "View details" for each component: the page that shows its data. Readings -> the device's Live Monitor; the controller and the motor driver (its
// output stage and drive state) -> the Device page; parts observed through the sensors -> Live Monitor.
const LINKS = { hall: ['live', 'Live Monitor'], temp: ['live', 'Live Monitor'], ina: ['live', 'Live Monitor'], accel: ['live', 'Live Monitor'], driver: ['device', 'Hardware Manager'],
  controller: ['device', 'Hardware Manager'], motor: ['live', 'Live Monitor'], shaft: ['live', 'Live Monitor'], base: ['live', 'Live Monitor'], psu: ['live', 'Live Monitor'], harness: ['device', 'Hardware Manager'],
  rfid: ['device', 'Hardware Manager'], rfidKey: ['device', 'Hardware Manager'], mic: ['live', 'Live Monitor'], leds: ['device', 'Hardware Manager'], oled: ['device', 'Hardware Manager'], buzzer: ['device', 'Hardware Manager'] };

/** Pure mapping, exported for tests. */
export function physTwin(snap, { unreachable = false } = {}) {
  if (!snap && !unreachable) return { source: 'PHYSICAL', loading: true };
  if (!snap) snap = { connection: 'UNKNOWN', handshake: false, values: {} };        // the backend never answered: nothing is known about the device
  const handshake = !!snap.handshake;
  const physical = handshake && snap.origin === 'physical_device';
  const fresh = handshake && !!snap.telemetry_fresh && !unreachable;
  const vals = snap.values || {};
  const prov = physical ? 'MEASURED' : 'SIMULATED';            // a handshaken board in firmware-simulation mode reports simulated values
  // The link is up unless the backend stopped answering. Staleness is judged per channel exactly as the backend reports it (values[k].stale, the Live Monitor's rule):
  // the fast channels (speed, current, voltage, power, drive command state) go stale with the 2 s frame clock, while the slow ones (DS18B20 housing, INMP441, ADXL345 FIFO
  // window) carry their own 5 s clock, so a short gap in the fast frames must not mark them stale here while the Live Monitor still shows them valid.
  const linkUp = handshake && !unreachable;
  const read = (key, label, unit, digits, extra = {}) => {
    const v = vals[key];
    let status, note = v?.note || null;
    const clockStale = !!v?.stale || unreachable || (!fresh && FAST.has(key));
    if (!handshake) { status = 'unavailable'; note = unreachable ? 'Backend unreachable: no reading.' : 'Hardware not connected: no reading.'; }
    else if (!v || v.origin === 'unavailable') { status = 'unavailable'; note = note || 'The device has not reported this value.'; }
    else if (clockStale && finite(v.value)) { status = 'stale'; note = 'Telemetry is stale: this is the last value received, not a live one.'; }
    else if (!v.valid || (v.value !== null && !finite(v.value))) { status = 'invalid'; note = note || 'The device marked this reading invalid.'; }
    else if (v.value === null || v.value === undefined) { status = 'unavailable'; note = note || 'No value in the last frame.'; }
    else status = 'ok';
    const rx = v?.received_unix || (v?.origin === 'device_command_state' ? snap.last_rx_unix : null);          // command-state values ride on every frame and carry no stamp of their own
    return { key, label, unit, digits, value: handshake && v && finite(v.value) ? v.value : null, status, prov: v?.origin === 'device_command_state' ? 'COMMAND' : prov,
      observed: rx ? `received ${ago(rx)}` : handshake ? 'not received' : '—', trend: handshake && HISTORY.has(key), note, ...extra };
  };

  const acc = vals.acceleration;
  const axes = acc && acc.valid && handshake ? [['x', acc.x_g], ['y', acc.y_g], ['z', acc.z_g]].filter(([, v]) => finite(v)) : [];
  const parts = [
    { id: 'hall', name: 'Speed sensor', short: 'Speed · Hall', part: 'A3144 Hall-effect sensor', iface: 'Digital interrupt (GPIO 9, unverified wiring)',
      readings: [read('rpm', 'Measured speed', 'rpm', 0), read('setpoint', 'Setpoint (device command state)', 'rpm', 0, { trend: false })],
      notes: ['The setpoint is what the firmware reports as commanded, not a measurement.'] },
    { id: 'temp', name: 'Temperature', short: 'Temp · DS18B20', part: 'DS18B20 one-wire probes', iface: '1-Wire (GPIO 6, unverified wiring)',
      readings: [read('housing', 'Housing temperature', '°C', 1)],
      notes: ['The DS18B20 reports the motor housing temperature only; the backend keeps its history.'] },
    { id: 'ina', name: 'Voltage and current', short: 'Power · INA219', part: 'INA219 current / voltage monitor', iface: 'I²C bus 1 (SDA 7, SCL 8), 0x40',
      readings: [read('voltage', 'DC bus voltage', 'V', 2), read('current', 'Current', 'A', 3), { ...read('power', 'Power (V × I, computed by the firmware)', 'W', 1), ...(vals.power && handshake ? { prov: 'DERIVED' } : {}) }],
      notes: ['Power is computed by the firmware from the INA219 voltage and current; it is valid only when both are.'] },
    { id: 'accel', name: 'Accelerometer', short: 'Accel · ADXL345', part: 'ADXL345 accelerometer', iface: 'I²C bus 0 (SDA 16, SCL 17), 0x53',
      readings: (() => {
        const accelOk = !!(acc && acc.valid && handshake);
        const vibMissing = !vals.vibration || vals.vibration.origin === 'unavailable';
        const fifoOpt = accelOk && vibMissing && !(snap.vib && snap.vib.quality >= 4);
        return [
          { ...read('vibration', 'Vibration RMS (dynamic, computed on the device)', 'g', 3, fifoOpt ? { optional: true } : {}), ...(vals.vibration && handshake && vals.vibration.valid ? { prov: 'DERIVED' } : {}) },
          read('vib_peak', 'Peak vibration', 'g', 3, { trend: false, ...(fifoOpt ? { optional: true } : {}) }),
          read('vib_crest', 'Crest factor', '', 2, { trend: false, ...(fifoOpt ? { optional: true } : {}) }),
          read('vib_dom_freq', 'Dominant frequency', 'Hz', 1, { trend: false, ...(fifoOpt ? { optional: true } : {}) }),
          read('acceleration', 'Total acceleration (incl. gravity)', 'g', 3),
          read('accel_x', 'X-axis acceleration', 'g', 3, { trend: false }),
          read('accel_y', 'Y-axis acceleration', 'g', 3, { trend: false }),
          read('accel_z', 'Z-axis acceleration', 'g', 3, { trend: false }),
        ];
      })(),
      spectrum: handshake && snap.vib && !snap.vib.stale && snap.vib.valid ? snap.vib.spectrum || null : null,
      orders: handshake && snap.vib && snap.vib.valid && !snap.vib.stale ? snap.vib.orders || null : null,
      notes: [axes.length ? `Raw axes: ${axes.map(([a, v]) => `${a} ${fmt(v, 3)} g`).join(' · ')}` : 'No raw axis values in the last accelerometer frame.',
        'Vibration RMS is the windowed RMS of the gravity-removed acceleration, computed on the device from its 400 Hz FIFO samples. The total acceleration includes gravity (about 1 g at rest).',
        snap.vib ? `Sampling: ${snap.vib.fs_hz ? `${fmt(snap.vib.fs_hz, 0)} Hz, ${snap.vib.samples ?? '—'} samples` : 'no valid window'}; FIFO overruns ${snap.vib.overruns ?? 0}${snap.vib.stale ? ' (window stale)' : ''}.` : 'No vibration window has been reported.',
        'Acceleration is not converted to displacement; any exaggerated shaking in the 3D view would be illustrative only (none is drawn).'] },
    { id: 'driver', name: 'Motor driver', short: 'Drive · BTS7960', part: 'BTS7960 / IBT-2 driver', iface: 'RPWM 38, LPWM 39, R_EN 18, L_EN 21 (unverified wiring)',
      readings: [read('duty', 'Drive duty (device command state)', '%', 1)],
      notes: [`Drive state reported by the firmware: ${handshake ? title(snap.drive) || 'unknown' : 'unknown (not connected)'}.`, 'Commands are not available on this page.'] },
    { id: 'controller', name: 'Controller', short: 'Controller · ESP32-S3', part: 'ESP32-S3 with SH1106 OLED', iface: `USB serial${snap.port ? ` (${snap.port})` : ''}`,
      tone: !handshake ? (snap.connection === 'ERROR' ? 'crit' : 'off') : fresh ? 'ok' : 'warn',
      summary: unreachable ? 'state unknown' : !handshake ? 'not connected' : fresh ? 'telemetry live' : 'telemetry stale', readings: [],
      notes: [handshake ? `Device ${snap.device_id || '—'}, firmware ${snap.firmware || '—'}, last frame ${ago(snap.last_rx_unix)}.` : (snap.autoconnect?.note || 'No TORQVA board has completed the handshake.'),
        physical ? 'The board reports physical measurements.' : handshake ? 'The firmware reports SIMULATION mode: its values are not physical measurements.' : 'No board, so no physical readings exist.'] },
  ];

  const now = Date.now() / 1000;
  const hw = physHardware(snap, { handshake, fresh, linkUp, physical, now, read, vals });
  parts.push(...hw.parts);
  const rpm = vals.rpm;
  const mstate = motionState({ rpmRecord: rpm, fresh, physical, handshake });
  const spinning = mstate === 'turning';
  const sp = vals.setpoint;
  const motion = {
    spinning, rpm: spinning ? rpm.value : null, known: mstate !== 'unknown', state: mstate,
    requested: handshake && sp && sp.valid && finite(sp.value) ? sp.value : null,       // the commanded speed: shown as such, never used to turn the shaft
    note: unreachable ? 'Shaft motion UNKNOWN (drawn frozen, not confirmed stopped): the backend is not answering.' : !handshake ? 'Shaft motion UNKNOWN (drawn frozen, not confirmed stopped): no hardware is connected.' : !physical ? 'Shaft motion UNKNOWN (drawn frozen): the firmware reports simulation mode, not physical motion.'
      : !fresh ? 'Shaft motion UNKNOWN (drawn frozen, not confirmed stopped): telemetry is stale.' : spinning ? 'The shaft turns because the device reports a fresh, valid speed above 50 rpm.'
      : mstate === 'stopped' ? 'The shaft is drawn still because the device reports a fresh, valid measured speed of 50 rpm or less.' : 'Shaft motion UNKNOWN (drawn frozen, not confirmed stopped): the measured speed is invalid or unavailable.',
  };

  const om = getOperatingMode(snap);
  const modeText = `${om.extended ? 'Extended' : 'Regular'} mode (0–${om.maxRpm} rpm, PWM up to ${om.pwmCapabilityPct}%, protection limit ${om.effectiveLimitPct}%)`;
  const opTier = snap.operating_classification?.tier;
  const opZone = snap.operating_classification?.zone_label;
  const isEstop = snap.safety_state === 'EMERGENCY_STOP';
  const isWarnSafety = snap.safety_state === 'WARNING_LIMIT' || snap.safety_state === 'WARN';
  const liveTone = (isEstop || opTier === 'CRITICAL') ? 'crit' : (isWarnSafety || opTier === 'WARNING') ? 'warn' : 'ok';
  const liveDetail = isEstop
    ? (snap.trip_reason || snap.stop_reason || 'Emergency stop protection is latched')
    : `${snap.operating_classification?.summary || 'Drive state as reported by the firmware (not measured motion)'} · ${modeText}`;
  const state = unreachable ? { tone: 'crit', label: 'BACKEND UNREACHABLE', detail: handshake ? `Device state unknown. The values shown are the last ones received (${ago(snap.last_rx_unix)}), not live.` : 'Device state unknown: the backend is not answering.' }
    : !handshake ? { tone: snap.connection === 'ERROR' ? 'crit' : 'off', label: 'HARDWARE NOT CONNECTED', detail: snap.error?.message || 'Physical readings are unavailable.' }
    : !physical ? { tone: 'warn', label: 'FIRMWARE SIMULATION MODE', detail: 'The board reports simulated values, not physical measurements.' }
    : !fresh ? { tone: 'warn', label: 'TELEMETRY STALE', detail: `Last frame ${ago(snap.last_rx_unix)}. Shown values are not live.` }
    : { tone: liveTone, label: isEstop ? 'EMERGENCY STOP' : `DRIVE ${title(snap.drive) || 'UNKNOWN'}`, detail: liveDetail };

  const layers = snap.analysis?.layers || {};
  // AI layers that report the same status and reason are listed once, by product name ("Anomaly Detection, Failure Prediction, …: Waiting …").
  const groups = [];
  Object.entries(layers).filter(([k]) => ['C1', 'C2', 'C4', 'C5'].includes(k)).forEach(([k, l]) => {
    const g = groups.find((x) => x.status === l.status && x.reason === l.reason);
    if (g) g.keys.push(k); else groups.push({ keys: [k], status: l.status, reason: l.reason });
  });
  const findings = [
    ...groups.map((g) => ({ tone: ['ACTIVE', 'AVAILABLE', 'READY', 'VERIFIED'].includes(g.status) ? 'ok' : ['PARTIALLY AVAILABLE', 'MONITORING', 'AWAITING REFERENCE', 'AWAITING INTERVENTION', 'AWAITING DATA', 'INSUFFICIENT EVIDENCE'].includes(g.status) ? 'info' : 'off', label: plainText(`${g.keys.join(', ')}: ${title(g.status)}`), detail: g.reason })),
  ];
  if (!handshake) findings.push({ tone: 'info', label: 'Connect a board', detail: 'Connection is managed in Hardware Manager.', go: ['device', 'Hardware Manager'] });
  const facts = [
    ['Origin', physical ? 'Physical device measurements (USB serial)' : handshake ? 'Board in firmware simulation mode' : 'None: no board connected'],
    ['Connection', snap.state_label || snap.connection || 'unknown'],
    ...(opTier ? [['Operating severity', opZone ? `${opTier} · ${opZone}` : opTier]] : []),
    ['Device', handshake ? `${snap.device_id || '—'} · firmware ${snap.firmware || '—'}` : '—'],
    ['Last frame', ago(snap.last_rx_unix)],
    ['Wiring', 'Intended pin map only (pinmap.h); not verified on the real rig'],
  ];
  // Component-level evidence only, and only while the device state is known: a reading the device itself marked invalid, and a latched safety trip
  // attributed to the reading it tripped on. Neither is a diagnosis of the part.
  const alerts = [];
  if (handshake && !unreachable) {
    for (const p of parts) for (const r of p.readings) if (r.status === 'invalid' && !r.optional) alerts.push({ part: p.id, tone: 'crit', kind: 'observation', label: `${r.label}: invalid`,
      detail: 'The device marked this reading invalid. The sensor, its wiring or its interface may be at fault; this is not a diagnosis.' });
  }
  return {
    source: 'PHYSICAL', loading: false, state, clock: null,
    // what the shown values are: none without a handshake (UNKNOWN), last-received (STALE), the board's own simulation (SIMULATED) or measured (PHYSICAL)
    sourceTag: !handshake ? 'UNKNOWN' : !fresh ? 'STALE' : physical ? 'PHYSICAL' : 'SIMULATED',
    hypotheses: [], links: LINKS,
    connection: unreachable ? { tone: 'crit', label: 'backend unreachable' } : !handshake ? { tone: 'off', label: 'hardware not connected' } : fresh ? { tone: 'ok', label: 'telemetry live' } : { tone: 'warn', label: 'telemetry stale' },
    freshness: !handshake ? 'none' : fresh ? 'live' : 'stale',
    updated: handshake ? ago(snap.last_rx_unix) : 'never', motion, parts, findings, facts, alerts,
    kpis: [['hall', 'rpm'], ['temp', 'housing'], ['ina', 'voltage'], ['ina', 'current'], ['ina', 'power'], ['accel', 'vibration'], ['driver', 'duty']],
    indicators: hw.indicators,
  };
}

