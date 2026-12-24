// Digital Twin, simulation mode: maps the simulator API (/status and /telemetry, already polled by TorqvaApp) onto the shared twin workspace.
// Nothing is generated here: every value is the simulator's own, tagged SIMULATED. The only number computed in the browser is power = V x I of the same
// simulated window, tagged DERIVED and used for display only. The page sends no command; scenarios are started in Scenario Studio.
import React, { useEffect, useState } from 'react';
import { DigitalTwin, TwinUnavailable } from '../../shared/twin.jsx';
import { api } from '../../shared/api.js';
import { fmt, stateTone, title } from '../../components/components.jsx';
import { simHardware } from '../../shared/twinHardware.js';
import { physTwin } from '../../shared/twinPhysMap.js';

const finite = (v) => typeof v === 'number' && Number.isFinite(v);
// The simulated device's e-stop reasons (simdevice._check_safety) and the sensor whose simulated reading tripped it.
const SIM_TRIP_PART = { TEMP_STOP: 'temp', OVER_CURRENT_INSTANT: 'ina', VOLTAGE: 'ina', HEARTBEAT_LOST: 'controller' };
// Where the simulator applies each injectable fault (sim.py): the component the scenario's ground truth refers to.
const FAULT_PART = { imbalance: ['shaft', 'mass imbalance on the rotating disc'], looseness: ['base', 'loose mounting'], overload: ['shaft', 'extra load on the output'],
  cooling_failure: ['motor', 'reduced cooling of the motor'], supply_voltage: ['psu', 'a supply-voltage fault'], sensor_fault: ['accel', 'noise on the vibration channels'],
  // Simulation Engine V2 fault kinds (SIMULATION_ENGINE.md section 4). The sensor faults follow the sensor they act on (SENSOR_PART).
  rotor_imbalance: ['shaft', 'mass imbalance on the rotating disc'], mechanical_looseness: ['base', 'loose mounting'], bearing_degradation: ['shaft', 'bearing wear'],
  excess_friction: ['shaft', 'extra friction'], mechanical_overload: ['shaft', 'extra load on the output'], shaft_misalignment: ['shaft', 'shaft misalignment'],
  thermal_degradation: ['motor', 'rising winding resistance'], cooling_degradation: ['motor', 'reduced cooling of the motor'], supply_fluctuation: ['psu', 'supply sag and ripple'],
  sensor_drift: ['accel', 'a drifting sensor'], sensor_frozen: ['accel', 'a frozen sensor'], sensor_dropout: ['accel', 'a sensor that returns nothing'],
  telemetry_corruption: ['controller', 'corrupted telemetry on the link'], comm_latency: ['controller', 'late telemetry on the link'], packet_loss: ['controller', 'lost telemetry on the link'],
  device_disconnect: ['controller', 'a disconnected device'] };
const SENSOR_PART = { hall: 'hall', ina219: 'ina', adxl345: 'accel', ds18b20: 'temp', inmp441: 'mic' };
/** The part an active ground-truth fault applies to: a sensor fault follows its sensor (from the fault's own record or the schedule), every other kind has one part. */
export function faultPart(f, schedule = []) {
  const base = FAULT_PART[f?.kind] || FAULT_PART[f?.hypothesis];
  if (!base) return null;
  const sensor = f.sensor || (Array.isArray(schedule) ? schedule.find((x) => x.id && x.id === f.id)?.sensor : null);
  return { part: /^sensor_/.test(f.kind || '') && SENSOR_PART[sensor] ? SENSOR_PART[sensor] : base[0], what: base[1] };
}
// "View details" for each component: the page that shows its data. Sensors and the driver -> the simulated telemetry; the controller is the simulator
// itself -> Scenario Studio; mechanical and power parts carry the scenario's fault and TORQVA's diagnosis -> AI Diagnostics.
const LINKS = { hall: ['live', 'Live Monitor'], temp: ['live', 'Live Monitor'], ina: ['live', 'Live Monitor'], accel: ['live', 'Live Monitor'], driver: ['live', 'Live Monitor'],
  controller: ['scenario', 'Scenario Studio'], rfid: ['scenario', 'Scenario Studio'], rfidKey: ['scenario', 'Scenario Studio'], mic: ['scenario', 'Scenario Studio'], leds: ['scenario', 'Scenario Studio'], oled: ['scenario', 'Scenario Studio'], buzzer: ['scenario', 'Scenario Studio'], motor: ['diagnostics', 'Anomaly Detection'], shaft: ['diagnostics', 'Anomaly Detection'], base: ['diagnostics', 'Anomaly Detection'],
  psu: ['diagnostics', 'Anomaly Detection'], harness: ['live', 'Live Monitor'] };

/** Pure mapping, exported for tests. `running` = the backend clock is advancing simulation time; `stale` = the backend stopped answering. */
export function simTwin(d, { running = false, stale = false } = {}) {
  const st = d?.status;
  if (!st) return { source: 'SIMULATION', loading: !stale, ...(stale ? noData('Backend unreachable', 'No simulator state has been received.') : {}) };
  const hasRun = st.t !== undefined && st.t !== null;
  const w = hasRun ? st.last_window : null;
  const samples = d?.telemetry?.samples || [];
  const last = samples[samples.length - 1];
  const when = w ? `simulation t = ${fmt(w.t, 0)} s` : '—';
  const status = (v) => (!hasRun || !w ? 'unavailable' : w.valid === false ? 'invalid' : !finite(v) ? 'unavailable' : stale ? 'stale' : 'ok');
  const why = !hasRun ? 'No simulation has been started.' : !w ? 'The simulation has produced no window yet.' : w.valid === false ? 'The simulator marked this window invalid.' : stale ? 'The backend stopped answering: this is the last value received, not the current one.' : null;
  const rd = (key, label, unit, digits, value, extra = {}) => ({ key, label, unit, digits, value: finite(value) ? value : null, status: status(value), prov: 'SIMULATED', observed: when, trend: hasRun, note: why, ...extra });

  const V = w?.voltage, I = w?.current;
  const power = finite(V) && finite(I) ? V * I : null;
  const sp = st.device?.setpoint_rpm;
  const accelReadings = [rd('vib_rms', 'Vibration RMS (simulated)', 'g', 3, w?.vib_rms)];
  if (w && (finite(w.vib_peak) || finite(w.v1x) || finite(w.accel_z))) {
    if (finite(w.vib_peak)) accelReadings.push(rd('vib_peak', 'Peak vibration (simulated)', 'g', 3, w.vib_peak));
    if (finite(w.vib_crest)) accelReadings.push(rd('vib_crest', 'Crest factor (simulated)', '', 2, w.vib_crest));
    if (finite(w.vib_dom_freq)) accelReadings.push(rd('vib_dom_freq', 'Dominant frequency (simulated)', 'Hz', 1, w.vib_dom_freq));
    if (finite(w.v1x)) accelReadings.push(rd('v1x', '1× shaft order (simulated)', 'g', 4, w.v1x));
    if (finite(w.v2x)) accelReadings.push(rd('v2x', '2× harmonic (simulated)', 'g', 4, w.v2x));
    if (finite(w.v3x)) accelReadings.push(rd('v3x', '3× harmonic (simulated)', 'g', 4, w.v3x));
    if (finite(w.vhf)) accelReadings.push(rd('vhf', 'Broadband VHF (simulated)', 'g', 4, w.vhf));
    if (finite(w.dyn_accel)) accelReadings.push(rd('dyn_accel', 'Dynamic acceleration (simulated)', 'g', 3, w.dyn_accel));
    if (finite(w.accel_mag)) accelReadings.push(rd('accel_mag', 'Acceleration magnitude (simulated)', 'g', 3, w.accel_mag));
    if (finite(w.accel_x)) accelReadings.push(rd('accel_x', 'X axis (simulated)', 'g', 3, w.accel_x));
    if (finite(w.accel_y)) accelReadings.push(rd('accel_y', 'Y axis (simulated)', 'g', 3, w.accel_y));
    if (finite(w.accel_z)) accelReadings.push(rd('accel_z', 'Z axis (simulated)', 'g', 3, w.accel_z));
  }
  const tempReadings = [rd('housing', 'Housing temperature', '°C', 1, w?.housing)];

  const parts = [
    { id: 'hall', name: 'Speed sensor', short: 'Speed · Hall', part: 'A3144 Hall-effect sensor', iface: 'Simulated speed channel',
      readings: [rd('rpm', 'Shaft speed', 'rpm', 0, w?.rpm), rd('setpoint', 'Setpoint (command)', 'rpm', 0, sp, { trend: false, observed: 'commanded value, not a measurement' })],
      notes: ['The simulated speed includes Hall pulse quantization and noise; the setpoint is what the simulated controller was asked for.'] },
    { id: 'temp', name: 'Housing temperature', short: 'Temp · DS18B20', part: 'DS18B20 one-wire probe', iface: 'Simulated thermal RC channel',
      readings: tempReadings,
      notes: ['Simulated RC thermal model (copper + friction heating, cooling).'] },
    { id: 'ina', name: 'Voltage and current', short: 'Power · INA219', part: 'INA219 current / voltage monitor', iface: 'Simulated electrical channels',
      readings: [rd('voltage', 'DC bus voltage', 'V', 2, V), rd('current', 'Current', 'A', 3, I),
        { ...rd('power', 'Power (V × I)', 'W', 1, power), prov: 'DERIVED', status: status(V) === 'ok' && status(I) === 'ok' ? 'ok' : status(power), note: why || 'Voltage × current of the same simulated window, computed for display only.' }] },
    { id: 'accel', name: 'Vibration', short: 'Vibration · ADXL345', part: 'ADXL345 accelerometer position', iface: 'Simulated 800 Hz 3-axis / order vibration channel',
      readings: accelReadings,
      ...(w && finite(w.v1x) ? { orders: { o1: w.v1x, o2: w.v2x, o3: w.v3x } } : {}),
      // Only the physics engine's spectrum is frequency bands (8 x 50 Hz from 0 Hz, computed from the 800 Hz samples). The research baseline's
      // 8 values are order components (floor, 1x, 2x, 3x, ...), not frequency bins, so they are not drawn as a spectrum.
      ...(w && st.engine?.mode === 'bench_12v' && Array.isArray(w.vib_spectrum) && w.vib_spectrum.length ? { spectrum: { first_hz: 0, step_hz: 50, rms_mg: w.vib_spectrum.map((x) => x * 1000) } } : {}),
      notes: ['SIMULATED ADXL345 vibration model (1×/2×/3× orders, VHF, crest factor, 3-axis + 1 g Z gravity).'] },
    { id: 'driver', name: 'Motor driver', short: 'Drive · BTS7960', part: 'BTS7960 / IBT-2 driver', iface: 'Simulated PI drive command',
      readings: [rd('duty', 'Drive duty', '%', 1, w?.duty)],
      notes: ['Duty is the simulated PI controller output (clamped 0–100%), not a hardware measurement.'] },
    { id: 'controller', name: 'Controller', short: 'Controller · ESP32-S3', part: 'ESP32-S3 with SH1106 OLED', iface: 'Not used: the software simulator replaces the board',
      tone: stale ? 'warn' : hasRun ? 'ok' : 'off', summary: stale ? 'backend unreachable' : hasRun ? 'software simulator' : 'no simulation', readings: [],
      notes: ['In simulation mode no physical board is involved; the backend\'s simulator produces every value (provenance SIMULATED).'] },
  ];
  const hw = simHardware(hasRun ? st : null, { stale });
  parts.push(...hw.parts);

  const rpm = w?.rpm;
  const spinning = !!(hasRun && running && !stale && w && w.valid !== false && finite(rpm) && rpm > 5);
  const motion = {
    spinning, rpm: spinning ? rpm : null, known: hasRun && !stale && !!w && w.valid !== false && finite(rpm), state: spinning ? 'turning' : 'stopped',
    requested: finite(sp) ? sp : null,
    note: !hasRun ? 'The shaft is still because no simulation is running.' : stale ? 'The shaft is still because the backend is not answering.' : !running ? 'The shaft is still because simulation time is paused.'
      : spinning ? 'The shaft turns because the simulator reports a valid, non-zero speed.' : 'The shaft is still because the simulated speed is zero or not valid.',
  };

  const inc = st.incident;
  const state = stale ? { tone: 'crit', label: 'BACKEND UNREACHABLE', detail: hasRun ? `Simulator state unknown. The values shown are the last ones received (${when}), not current.` : 'Simulator state unknown.' }
    : !hasRun ? { tone: 'off', label: 'NO SIMULATION RUNNING', detail: 'Start a scenario in Scenario Studio.' }
    : inc ? { tone: stateTone(inc.state), label: `INCIDENT ${inc.id}: ${title(inc.state)}`, detail: 'An open incident in the simulated pipeline.' }
    : !finite(rpm) ? { tone: 'off', label: 'SPEED UNAVAILABLE', detail: why }
    : (sp ?? 0) <= 0 ? (rpm > 5 ? { tone: 'info', label: 'COASTING DOWN', detail: `${fmt(rpm, 0)} rpm, setpoint 0` } : { tone: 'off', label: 'STOPPED', detail: 'Simulated motor at rest.' })
    : { tone: 'ok', label: 'RUNNING', detail: `${fmt(rpm, 0)} rpm at setpoint ${fmt(sp, 0)} rpm` };

  const sc = st.scenario || {};
  // TORQVA's latest hypothesis ranking for the open incident (pipeline log). It is listed in the Component Info panel of the part where the simulator
  // models each fault (FAULT_PART, from sim.py), and is never drawn on the model: a ranking is not a located finding and is not ground truth.
  const hy = hasRun && inc ? [...(d?.log || [])].reverse().find((l) => l.kind === 'hypotheses' && l.incident === inc.id) : null;
  const hypotheses = !stale && hy?.ranked ? hy.ranked.filter(([f, p]) => FAULT_PART[f] && finite(p) && p >= 0.005)   // below 1 % the full ranking stays on Anomaly Detection
   
    .map(([f, p]) => ({ part: FAULT_PART[f][0], fault: f, p, label: hy.label, where: FAULT_PART[f][1], incident: inc.id })) : [];
  const findings = [];
  if (hasRun) {
    if (last) findings.push({ tone: last.score_status === 'OK' ? (last.score != null && last.score > 1 ? 'warn' : 'ok') : 'info', label: `Anomaly severity: ${last.score == null ? title(last.score_status) : `${fmt(last.score, 2)} × threshold`}`,
      detail: last.score == null ? 'This window was not scored.' : 'Ratio to the learned threshold (1 = threshold).', go: ['diagnostics', 'Anomaly Detection'] });
    findings.push(inc ? { tone: stateTone(inc.state), label: `Incident ${inc.id}: ${title(inc.state)}`, detail: `${Number.isFinite(inc.tests_run) ? inc.tests_run : 0} diagnostic test(s) run`, go: ['diagnostics', 'Anomaly Detection'] }
      : { tone: 'ok', label: 'No open incident', detail: `${st.closed_incidents || 0} closed in this run` });
    if (st.pending_approval) findings.push({ tone: 'wait', label: `Awaiting approval: ${title(st.pending_approval.action)}`, detail: st.pending_approval.rationale, go: ['interventions', 'Action Recommendations'] });
    // TORQVA's own diagnosis, kept apart from the scenario's ground truth: a system-level ranking, so it marks no part on the model.
    if (hy?.ranked?.length) findings.push({ tone: hy.label === 'confident' ? 'warn' : 'info', label: `TORQVA diagnosis: ${title(hy.ranked[0][0])} ${fmt(hy.ranked[0][1] * 100, 0)}% (${hy.label})`,
      detail: 'Ranked by the hypothesis stage from the simulated evidence. It is the AI output, not the scenario ground truth.', go: ['diagnostics', 'Anomaly Detection'] });
    findings.push({ tone: 'info', label: `Failure Prediction: ${st.models?.c2_label || 'unknown'}`, go: ['predictions', 'Failure Prediction'] });
  }
  const facts = [
    ['Origin', 'Backend software simulator (deterministic; seeded)'],
    ['Scenario', !hasRun ? 'none' : sc.name ? sc.name : sc.fault ? `${title(sc.fault)} at severity ${fmt(sc.severity, 2)}, scheduled from t = ${sc.inject_after_s} s${sc.clears_below_rpm ? ` (the simulator clears it below ${sc.clears_below_rpm} rpm)` : ''}` : 'healthy run (no fault scheduled)'],
    ['Seed', hasRun && sc.seed !== undefined ? String(sc.seed) : '—'],
    ['Scenario ground truth', 'Shown because this is a simulation; it is not a diagnosis.'],
    ['Engine', st.engine ? `${st.engine.label || st.engine.mode}${st.engine.version ? ` v${st.engine.version}` : ''}` : 'not reported'],
    ['Telemetry window', `${samples.length} sample(s), 1 per simulated second`],
  ];

  // Component-level evidence only: a simulated trip names the sensor whose reading tripped it, and the scenario's injected fault is ground truth
  // the simulation itself defines. An invalid window is system-wide, so it marks no single part. Nothing is inferred from scores or hypotheses.
  const alerts = [];
  const gtFaults = Array.isArray(st.ground_truth?.active_faults) ? st.ground_truth.active_faults.filter((f) => finite(f.level) ? f.level > 0 : true) : [];
  if (hasRun && !stale && gtFaults.length) {
    // Engine V2: the simulator's ground truth names every fault active in this window. Shown because this is a simulation; it is not a diagnosis.
    for (const f of gtFaults) {
      const fp = faultPart(f, st.faults);
      if (fp) alerts.push({ part: fp.part, tone: 'sim', kind: 'truth', label: `Active fault: ${title(f.kind)}`,
        detail: `The simulator's ground truth has ${fp.what} at level ${finite(f.level) ? fmt(f.level, 2) : '—'} in this window. Shown because this is a simulation; TORQVA did not detect or diagnose it.` });
    }
  } else if (hasRun && !stale) {
    const fp = sc.fault && FAULT_PART[sc.fault];
    if (fp && finite(st.t) && finite(sc.inject_after_s) && st.t >= sc.inject_after_s) alerts.push({ part: fp[0], tone: 'sim', kind: 'truth', label: `Injected fault: ${title(sc.fault)}`,
      detail: `The scenario injects ${fp[1]} at severity ${fmt(sc.severity, 2)} from t = ${sc.inject_after_s} s${sc.clears_below_rpm ? ` (the simulator clears it below ${sc.clears_below_rpm} rpm)` : ''}. Shown because this is a simulation; TORQVA did not detect or diagnose it.` });
  }

  return {
    source: 'SIMULATION', loading: false, state, sourceTag: stale ? 'STALE' : hasRun ? 'SIMULATED' : 'UNKNOWN', hypotheses, links: LINKS,
    clock: !hasRun ? { tone: 'off', label: 'not started' } : running ? { tone: 'ok', label: finite(st.clock?.rate) && st.clock.rate > 0 ? `advancing at ${st.clock.rate}x` : st.clock?.rate === 0 ? 'advancing (max rate)' : 'advancing' } : { tone: 'wait', label: 'paused' },
    connection: stale ? { tone: 'crit', label: 'backend unreachable' } : { tone: 'ok', label: 'backend connected' },
    freshness: stale ? (hasRun && w ? 'stale' : 'none') : hasRun && w ? 'live' : 'none',
    updated: stale ? `${when} (stale)` : when,
    motion, parts, findings, facts, alerts, indicators: hw.indicators,
    kpis: [['hall', 'rpm'], ['temp', 'housing'], ['ina', 'voltage'], ['ina', 'current'], ['ina', 'power'], ['accel', 'vib_rms'], ['driver', 'duty']],
  };
}

function noData(label, detail) {
  return { loading: false, sourceTag: 'UNKNOWN', state: { tone: 'crit', label: label.toUpperCase(), detail }, clock: null, connection: { tone: 'crit', label: 'backend unreachable' }, freshness: 'none', updated: 'never',
    motion: { spinning: false, rpm: null, note: 'The shaft is still because there is no data.' }, parts: [], findings: [], facts: [], kpis: [], alerts: [], hypotheses: [], links: {} };
}

/** While no simulator state has arrived, probe the status route so an API failure (HTTP 500) is reported instead of "Loading" forever. Read-only GET. */
function useStatusProbe(waiting) {
  const [err, setErr] = useState(null);
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!waiting) { setErr(null); return undefined; }
    let live = true;
    api.status().then(() => { if (live) setErr(null); }).catch((e) => { if (live) setErr(e); });
    const t = setInterval(() => setN((x) => x + 1), 5000);        // re-check while waiting
    return () => { live = false; clearInterval(t); };
  }, [waiting, n]);
  return [err, () => { setErr(null); setN((x) => x + 1); }];
}

export function SimTwinPage({ d, running, stale, go }) {
  const waiting = !d?.status && !stale;
  const [probeErr, retry] = useStatusProbe(waiting);
  if (waiting && probeErr) return <TwinUnavailable error={probeErr} onRetry={retry} />;
  const model = simTwin(d, { running, stale });
  return <DigitalTwin model={model} go={go} replay={{ mode: 'SIMULATION', map: (snap) => physTwin(snap) }}
    aside={<p className="tq-muted tq-tw-aside">Read-only. Runs are controlled in <span className="tq-tw-nowrap"><button type="button" className="tq-linkbtn" onClick={() => go('scenario')}>Scenario Studio</button>.</span></p>} />;
}
