// Pure helpers for the Simulation Engine V2 UI: the scenario model (docs/architecture/SIMULATION_ENGINE.md section 8), its validation, and tolerant
// readers for the backend payloads whose exact shape the contract leaves open (GET /simulation/engine, /scenarios, /samples, /jobs).
// Validation mirrors what an operator can see to be wrong before sending; the backend still decides every request.

export const ENGINES = [['bench_12v', 'Physics engine (12 V bench)', 'The DC-motor equations integrated at a fixed step, with sampled virtual sensors and a fault schedule.'],
  ['compat_24v', 'Research baseline (24 V compatibility)', 'The original first-order model. Output is bit-identical to the earlier studies; use it to reproduce them.']];
export const engineName = (mode) => (ENGINES.find((e) => e[0] === mode) || [mode, mode || '—'])[1];

// Contract section 4 (FAULT_KINDS) and section 3 (sensors): used only until GET /simulation/engine supplies the catalogue.
export const FAULT_KINDS_FALLBACK = ['rotor_imbalance', 'mechanical_looseness', 'bearing_degradation', 'excess_friction', 'mechanical_overload', 'shaft_misalignment',
  'thermal_degradation', 'cooling_degradation', 'supply_fluctuation', 'sensor_drift', 'sensor_frozen', 'sensor_dropout', 'telemetry_corruption', 'comm_latency', 'packet_loss', 'device_disconnect'];
export const SENSORS = ['hall', 'ina219', 'adxl345', 'ds18b20', 'inmp441'];
export const SENSOR_LABEL = { hall: 'A3144 Hall', ina219: 'INA219', adxl345: 'ADXL345', ds18b20: 'DS18B20', inmp441: 'INMP441', rc522: 'RC522' };
export const isSensorFault = (kind) => /^sensor_/.test(String(kind || ''));
export const COMMANDS = ['START', 'SET_PWM', 'SET_SPEED', 'SET_RAMP', 'STOP'];
export const MOUNTS = ['z_up', 'z_down', 'x_up', 'x_down', 'y_up', 'y_down'];
export const PROVENANCE = { FITTED: 'info', FIRMWARE_DERIVED: 'info', ASSUMED: 'warn', CONFIGURABLE: 'ok', REPO_DEFAULT: 'off' };
// The bench default ramp mirrors the deployed firmware (firmware/src/main.cpp sets 300 %/s); the backend range is experiments.RAMP_RANGE.
export const FIRMWARE_RAMP_PCT_PER_S = 300;
const RAMP_MIN = 0.1;
const RAMP_MAX = 1000;
export const PROVENANCE_HELP = {
  FITTED: 'Least-squares fit to the recorded rig observations. A fit to a few operating points, not a calibration.',
  FIRMWARE_DERIVED: 'Mirrors the value the deployed firmware runs with (read from the firmware source); an experiment may override it.',
  ASSUMED: 'No source in the repository. A plausible value for this motor class.',
  CONFIGURABLE: 'An experiment input you choose (supply, ambient, load, noise, seed).',
  REPO_DEFAULT: 'An existing repository constant kept as it is.',
};

const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const has = (v) => v !== '' && v !== null && v !== undefined;
const asNum = (v) => (has(v) ? Number(v) : NaN);

export function blankScenario(engine = 'bench_12v') {
  return {
    schema: 'torqva.sim.scenario/1', id: '', name: 'New scenario', description: '', template: null, engine, seed: 1, duration_s: 300,
    initial: { supply_v: 12, ambient_c: 22, load_torque_nm: 0, noise_scale: 1, mount: 'z_up', ramp_pct_per_s: FIRMWARE_RAMP_PCT_PER_S },
    stages: [{ at_s: 0, command: 'SET_SPEED', rpm: 1500 }], faults: [], comms: { latency_s: 0, loss_rate: 0 },
  };
}

/** Fill every part of a scenario the backend left out, so the editor always has something to edit. Nothing is invented beyond the blank defaults. */
export function normalizeScenario(raw) {
  const b = blankScenario(raw?.engine || 'bench_12v');
  const r = raw && typeof raw === 'object' ? raw : {};
  return {
    ...b, ...r,
    initial: { ...b.initial, ...(r.initial || {}) },
    comms: { ...b.comms, ...(r.comms || {}) },
    stages: Array.isArray(r.stages) ? r.stages.map((x) => ({ ...x })) : [],
    faults: Array.isArray(r.faults) ? r.faults.map((x) => ({ ...x })) : [],
    description: r.description || '', name: r.name || r.id || 'Scenario',
  };
}

/** Templates and saved scenarios from GET /simulation/scenarios. Accepts {templates, saved}, {scenarios}, or a flat list (an entry flagged
 *  template / builtin / kind 'template' is a template). */
export function splitScenarios(raw) {
  let templates = []; let saved = [];
  if (Array.isArray(raw)) {
    const isTpl = (x) => x.is_template === true || x.builtin === true || x.template_kind === true || x.kind === 'template' || x.source === 'template';
    templates = raw.filter(isTpl); saved = raw.filter((x) => !isTpl(x));
  } else if (raw && typeof raw === 'object') {
    templates = Array.isArray(raw.templates) ? raw.templates : [];
    saved = Array.isArray(raw.saved) ? raw.saved : Array.isArray(raw.scenarios) ? raw.scenarios : [];
  }
  return { templates, saved };
}

/** The engine descriptor (GET /simulation/engine) as the page uses it. Parameters may be a list or an object keyed by name. */
export function normalizeEngine(raw) {
  const r = raw && typeof raw === 'object' ? raw : {};
  const listOf = (v) => (Array.isArray(v) ? v : v && typeof v === 'object' ? Object.entries(v).map(([name, x]) => (x && typeof x === 'object' ? { name, ...x } : { name, value: x })) : []);
  const parameters = listOf(r.parameters).map((p) => ({ ...p, name: p.name || p.key || p.id, provenance: String(p.provenance || p.label || '').toUpperCase() }));
  const faultRaw = listOf(r.fault_catalogue || r.faults || r.fault_kinds);
  const faults = faultRaw.map((f) => (typeof f === 'string' ? { kind: f } : { ...f, kind: f.kind || f.name || f.id }));
  const sensors = listOf(r.sensor_catalogue || r.sensors).map((s) => (typeof s === 'string' ? { id: s } : { ...s, id: s.id || s.sensor || s.name }));
  const equations = (Array.isArray(r.equations) ? r.equations : r.equations && typeof r.equations === 'object' ? Object.entries(r.equations).map(([name, text]) => ({ name, text })) : [])
    .map((e) => (typeof e === 'string' ? { name: '', text: e } : { name: e.name || e.title || '', text: e.text || e.equation || e.formula || '', note: e.note || e.description || '' }));
  return { ...r, parameters, faults, sensors, equations,
    faultKinds: faults.length ? faults.map((f) => f.kind).filter(Boolean) : FAULT_KINDS_FALLBACK,
    sensorIds: sensors.length ? sensors.map((s) => s.id).filter(Boolean) : SENSORS };
}

/** Validation of a scenario draft: [{ path, msg }]. An empty list means nothing visibly wrong; the backend still validates. */
export function validateScenario(sc, { faultKinds = FAULT_KINDS_FALLBACK, sensors = SENSORS } = {}) {
  const e = []; const add = (path, msg) => e.push({ path, msg });
  if (!String(sc.name || '').trim()) add('name', 'Give the scenario a name.');
  if (!ENGINES.some((x) => x[0] === sc.engine)) add('engine', 'Choose an engine.');
  const seed = asNum(sc.seed);
  if (!(Number.isInteger(seed) && seed >= 0 && seed <= 4294967295)) add('seed', 'Seed must be a whole number from 0 to 4294967295.');
  const dur = asNum(sc.duration_s);
  if (!(isNum(dur) && dur > 0 && dur <= 86400)) add('duration_s', 'Duration must be above 0 and at most 86400 s.');
  const i = sc.initial || {};
  const rng = (path, label, v, lo, hi, unit = '') => { const x = asNum(v); if (!(isNum(x) && x >= lo && x <= hi)) add(path, `${label} must be ${lo} to ${hi}${unit}.`); };
  rng('initial.supply_v', 'Supply voltage', i.supply_v, 1, 30, ' V');
  rng('initial.ambient_c', 'Ambient temperature', i.ambient_c, -20, 60, ' °C');
  rng('initial.load_torque_nm', 'Load torque', i.load_torque_nm, 0, 0.5, ' N·m');
  rng('initial.noise_scale', 'Noise scale', i.noise_scale, 0, 5);
  rng('initial.ramp_pct_per_s', 'Ramp', i.ramp_pct_per_s, RAMP_MIN, RAMP_MAX, ' %/s');
  const stages = Array.isArray(sc.stages) ? sc.stages : [];
  let prev = -Infinity;
  stages.forEach((st, k) => {
    const p = `stages.${k}`; const n = k + 1;
    const at = asNum(st.at_s);
    if (!(isNum(at) && at >= 0)) add(`${p}.at_s`, `Stage ${n}: the time must be 0 or more.`);
    else {
      if (isNum(dur) && at > dur) add(`${p}.at_s`, `Stage ${n}: it starts at ${at} s, after the scenario ends (${dur} s).`);
      if (at < prev) add(`${p}.at_s`, `Stage ${n}: it is earlier than the stage before it. Put the stages in time order.`);
      prev = Math.max(prev, at);
    }
    const envKeys = ['load_torque_nm', 'ambient_c', 'supply_v', 'noise_scale'].filter((k2) => has(st[k2]));
    if (!st.command && !envKeys.length) add(p, `Stage ${n}: it changes nothing. Choose a command or set a condition.`);
    if (st.command && !COMMANDS.includes(st.command)) add(`${p}.command`, `Stage ${n}: unknown command ${st.command}.`);
    if (st.command === 'START' || st.command === 'SET_PWM') { const x = asNum(st.duty_pct); if (!(isNum(x) && x >= 0 && x <= 100)) add(`${p}.duty_pct`, `Stage ${n}: ${st.command} needs a duty from 0 to 100 %.`); }
    if (st.command === 'SET_SPEED') { const x = asNum(st.rpm); if (!(isNum(x) && x > 0 && x <= 3000)) add(`${p}.rpm`, `Stage ${n}: SET_SPEED needs a speed above 0 and at most 3000 rpm.`); }
    if (st.command === 'SET_RAMP') for (const f of ['ramp_up', 'ramp_down']) { const x = asNum(st[f]); if (!(isNum(x) && x >= RAMP_MIN && x <= RAMP_MAX)) add(`${p}.${f}`, `Stage ${n}: ${f.replace('_', ' ')} must be from ${RAMP_MIN} to ${RAMP_MAX} %/s.`); }
    for (const [f, lo, hi, lab] of [['load_torque_nm', 0, 0.5, 'load torque'], ['noise_scale', 0, 5, 'noise scale'], ['supply_v', 1, 30, 'supply voltage'], ['ambient_c', -20, 60, 'ambient temperature']]) {
      if (has(st[f])) { const x = asNum(st[f]); if (!(isNum(x) && x >= lo && x <= hi)) add(`${p}.${f}`, `Stage ${n}: ${lab} must be ${lo} to ${hi}.`); }
    }
  });
  (Array.isArray(sc.faults) ? sc.faults : []).forEach((f, k) => {
    const p = `faults.${k}`; const n = k + 1;
    if (!faultKinds.includes(f.kind)) add(`${p}.kind`, `Fault ${n}: choose a fault kind from the catalogue.`);
    const sev = asNum(f.severity);
    if (!(isNum(sev) && sev > 0 && sev <= 1)) add(`${p}.severity`, `Fault ${n}: severity must be above 0 and at most 1.`);
    const st = asNum(f.start_s);
    if (!(isNum(st) && st >= 0)) add(`${p}.start_s`, `Fault ${n}: the start time must be 0 or more.`);
    else if (isNum(dur) && st > dur) add(`${p}.start_s`, `Fault ${n}: it starts after the scenario ends.`);
    if (has(f.duration_s) && !(asNum(f.duration_s) > 0)) add(`${p}.duration_s`, `Fault ${n}: the duration must be above 0, or empty for "until removed".`);
    if (has(f.ramp_s) && !(asNum(f.ramp_s) >= 0)) add(`${p}.ramp_s`, `Fault ${n}: the ramp must be 0 or more.`);
    if (has(f.intermittent_period_s)) {
      if (!(asNum(f.intermittent_period_s) > 0)) add(`${p}.intermittent_period_s`, `Fault ${n}: the intermittent period must be above 0, or empty.`);
      const du = asNum(f.intermittent_duty);
      if (has(f.intermittent_duty) && !(du > 0 && du < 1)) add(`${p}.intermittent_duty`, `Fault ${n}: the intermittent duty must be between 0 and 1.`);
    }
    if (isSensorFault(f.kind) && !sensors.includes(f.sensor)) add(`${p}.sensor`, `Fault ${n}: ${String(f.kind).replace('_', ' ')} needs the sensor it affects.`);
  });
  const c = sc.comms || {};
  if (has(c.latency_s) && !(asNum(c.latency_s) >= 0)) add('comms.latency_s', 'Link latency must be 0 or more seconds.');
  if (has(c.loss_rate) && !(asNum(c.loss_rate) >= 0 && asNum(c.loss_rate) <= 1)) add('comms.loss_rate', 'Packet loss must be between 0 and 1.');
  return e;
}

/** The scenario as it is sent: numeric text becomes numbers, empty optional fields are left out (so "until removed" stays null/absent). */
export function scenarioBody(sc) {
  const num = (v) => (has(v) ? Number(v) : v);
  const stage = (s) => {
    const o = {};
    for (const [k, v] of Object.entries(s)) if (has(v)) o[k] = ['command'].includes(k) ? v : num(v);
    return o;
  };
  const fault = (f) => {
    const o = {};
    for (const [k, v] of Object.entries(f)) { if (k === 'params' || k === 'id' || k === 'level') continue; if (has(v)) o[k] = ['kind', 'sensor'].includes(k) ? v : num(v); }
    if (f.params && Object.keys(f.params).length) o.params = f.params;
    return o;
  };
  return {
    schema: sc.schema || 'torqva.sim.scenario/1', ...(sc.id ? { id: sc.id } : {}), name: String(sc.name || '').trim(), description: sc.description || '', template: sc.template ?? null,
    engine: sc.engine, seed: Number(sc.seed), duration_s: Number(sc.duration_s),
    initial: { ...Object.fromEntries(Object.entries(sc.initial || {}).map(([k, v]) => [k, k === 'mount' ? v : num(v)])) },
    stages: (sc.stages || []).map(stage), faults: (sc.faults || []).map(fault),
    comms: { latency_s: Number(sc.comms?.latency_s || 0), loss_rate: Number(sc.comms?.loss_rate || 0) },
  };
}

/** High-rate samples (GET /simulation/samples) as [{t, x, y, z}], decimated to at most `max` points. Tolerates {samples:[{t,x,y,z}]}, rows of
 *  [t, x, y, z], or columns {t|rate_hz, x, y, z}. Returns [] when nothing usable arrived. */
export function readAccelSamples(raw, max = 4000) {
  if (!raw) return [];
  let body = Array.isArray(raw) ? { samples: raw } : raw;
  // GET /simulation/samples?sensor=adxl345 answers {samples: {adxl345: {fs, t0, x: [...], y: [...], z: [...]}}}.
  if (body.samples && !Array.isArray(body.samples) && typeof body.samples === 'object') body = body.samples.adxl345 || body.samples;
  let rows = [];
  const fs = isNum(body.rate_hz) ? body.rate_hz : isNum(body.fs) ? body.fs : isNum(body.sample_rate_hz) ? body.sample_rate_hz : null;
  const t0 = isNum(body.t0) ? body.t0 : isNum(body.t_start) ? body.t_start : 0;
  if (Array.isArray(body.samples)) {
    rows = body.samples.map((s, i) => {
      if (Array.isArray(s)) return s.length >= 4 ? { t: s[0], x: s[1], y: s[2], z: s[3] } : { t: fs ? t0 + i / fs : i, x: s[0], y: s[1], z: s[2] };
      const t = isNum(s.t) ? s.t : fs ? t0 + i / fs : i;
      return { t, x: s.x ?? s.ax ?? s.accel_x, y: s.y ?? s.ay ?? s.accel_y, z: s.z ?? s.az ?? s.accel_z };
    });
  } else if (Array.isArray(body.x) || Array.isArray(body.z)) {
    const n = Math.max(body.x?.length || 0, body.y?.length || 0, body.z?.length || 0);
    const tt = Array.isArray(body.t) ? body.t : null;
    rows = Array.from({ length: n }, (_, i) => ({ t: tt ? tt[i] : fs ? t0 + i / fs : i, x: body.x?.[i], y: body.y?.[i], z: body.z?.[i] }));
  }
  rows = rows.filter((r) => isNum(r.t)).map((r) => ({ t: r.t, x: isNum(r.x) ? r.x : null, y: isNum(r.y) ? r.y : null, z: isNum(r.z) ? r.z : null }));
  if (rows.length <= max) return rows;
  const step = rows.length / max;
  return Array.from({ length: max }, (_, i) => rows[Math.floor(i * step)]);      // render decimated data only; the full record stays on the backend
}
