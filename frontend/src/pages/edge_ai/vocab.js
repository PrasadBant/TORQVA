// Edge Neural AI: the shared vocabulary, wording and small helpers (see docs/architecture/EDGE_AI_API.md).
// The words here are the product language. The score is "unfamiliarity versus a healthy reference": never a probability, never a percentage chance of a fault.

export const SOURCE = {
  esp32s3: { label: 'Running on the ESP32-S3', short: 'ESP32-S3', tone: 'device' },
  host_firmware_c: { label: 'Firmware code on the host (not the ESP32-S3)', short: 'Firmware code, host', tone: 'host' },
  host_python: { label: 'Host model (laptop)', short: 'Host model', tone: 'host' },
  simulated_input: { label: 'Simulated input, host model', short: 'Simulated input', tone: 'host' },
  unavailable: { label: 'Not available', short: 'Not available', tone: 'off' },
};
export const sourceOf = (k) => SOURCE[k] || SOURCE.unavailable;

// state_code -> wording. Abstention states are never drawn as healthy.
export const STATES = {
  0: { key: 'UNAVAILABLE', label: 'Unavailable', note: 'No usable result for this window.', tone: 'off', abstain: true },
  1: { key: 'NOT_RUNNING', label: 'Not running', note: 'Motor stopped or below 150 RPM. The model abstains: this is not a healthy result.', tone: 'off', abstain: true },
  2: { key: 'NORMAL', label: 'Normal', note: 'The sound matches the healthy reference for this speed.', tone: 'ok', abstain: false },
  3: { key: 'SUSPECT', label: 'Suspect', note: 'One window is above the healthy reference and it has not persisted yet.', tone: 'warn', abstain: false },
  4: { key: 'ANOMALY', label: 'Anomaly', note: 'At least 4 consecutive windows are above the healthy reference. This is unfamiliar sound, not a confirmed fault.', tone: 'crit', abstain: false },
};
const BY_KEY = Object.fromEntries(Object.values(STATES).map((s) => [s.key, s]));
export const stateOf = (state, code) => (Number.isInteger(code) && STATES[code]) || BY_KEY[state] || STATES[0];

export const QUALITY = {
  OK: { label: 'Usable', ok: true },
  NO_SIGNAL: { label: 'No signal: window rejected', ok: false },
  CLIPPED: { label: 'Clipped: window rejected', ok: false },
  NO_SPEED_CONTEXT: { label: 'No speed context: window rejected', ok: false },
  MOTOR_STOPPED: { label: 'Motor stopped: model abstains', ok: false },
  BAD_FEATURES: { label: 'Invalid features: window rejected', ok: false },
};
export const qualityOf = (q) => QUALITY[q] || { label: q ? String(q) : 'Not reported', ok: false };

export const SEVERITY = ['None', 'Mild (1 to 2 times the reference)', 'Moderate (2 to 4 times the reference)', 'Strong (4 times the reference or more)'];
export const severityOf = (n) => (Number.isInteger(n) && SEVERITY[n]) || 'Not reported';

export const STAGE = {
  synthetic_prototype: 'Synthetic prototype, not physically validated',
  simulation_reference: 'Simulation reference, host only',
};
export const stageOf = (s) => STAGE[s] || (s ? String(s).replaceAll('_', ' ') : 'Not reported');

export const MODELS = [
  { version: 'ea-0.1.0', name: 'Firmware reference', blurb: 'The model compiled into the firmware. Trained on synthetic acoustic sessions.' },
  { version: 'ea-sim-0.1.0', name: 'Simulation reference', blurb: 'Host-only model used in Simulation mode. Trained on simulator windows. Not in the firmware.' },
];

export const LIFECYCLE_LABEL = {
  development_prototype: 'Development prototype',
  synthetic_trained: 'Synthetic-trained',
  validated: 'Validated',
  exported_artifact: 'Exported artifact',
  firmware_integrated: 'Firmware-integrated',
  physically_deployed: 'Physically deployed',
};

export const FEATURE_NAMES = ['dbfs', 'crest', 'zcr', 'kurtosis', 'centroid_hz', 'flatness', 'entropy', 'rolloff_hz',
  ...Array.from({ length: 14 }, (_, i) => `band${i}_db`)];

export const METHOD_LABEL = {
  fixed_threshold: ['Fixed threshold', 'one global level and crest limit'],
  regime_level_crest: ['Speed-aware level and crest', 'level and crest limits per speed regime'],
  statistical_acoustic: ['Statistical acoustic', 'per-regime Mahalanobis distance on the same 22 features'],
  vibration_statistical: ['Vibration statistical', 'vibration input is SYNTHETIC'],
  context_electrical_thermal: ['Electrical and thermal context', 'current and temperature inputs are SYNTHETIC'],
  neural_fp32: ['Neural FP32', 'reference precision'],
  neural_int8: ['Neural INT8', 'the embedded format'],
  fusion_acoustic_vibration: ['Fusion: acoustic + vibration', 'vibration input is SYNTHETIC'],
  fusion_multisensor: ['Fusion: multi-sensor', 'vibration, current and temperature inputs are SYNTHETIC'],
};
export const methodName = (k) => (METHOD_LABEL[k] ? METHOD_LABEL[k][0] : String(k).replaceAll('_', ' '));
export const methodNote = (k) => (METHOD_LABEL[k] ? METHOD_LABEL[k][1] : '');

export const ORIGIN_LABEL = { synthetic: 'SYNTHETIC', simulation: 'SIMULATION', physical: 'PHYSICAL' };

export const num = (v) => typeof v === 'number' && Number.isFinite(v);
export const f = (v, d = 2) => (num(v) ? v.toFixed(d) : '—');
export const int = (v) => (num(v) ? Math.round(v).toLocaleString('en-US') : '—');
export const bytes = (v) => (num(v) ? `${Math.round(v).toLocaleString('en-US')} B` : '—');
export const ms = (v) => (num(v) ? `${v < 1 ? v.toFixed(3) : v.toFixed(2)} ms` : '—');
export const hz = (v) => (num(v) ? (Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(2)} kHz` : `${v.toFixed(0)} Hz`) : '—');
export const hzTick = (v) => (num(v) ? (Math.abs(v) >= 1000 ? `${+(v / 1000).toFixed(1)}k` : `${Math.round(v)}`) : '');

/** Group consecutive history rows that share a state into segments: [{code, from, to, n}]. */
export function segments(rows) {
  const out = [];
  rows.forEach((r) => {
    const code = Number.isInteger(r.state_code) ? r.state_code : stateOf(r.state).abstain ? 0 : 2;
    const last = out[out.length - 1];
    if (last && last.code === code) { last.to = r.t; last.n += 1; } else out.push({ code, from: r.t, to: r.t, n: 1 });
  });
  return out;
}

/** state_code for a state name (UNAVAILABLE when unknown). */
export const codeOf = (state) => Number(Object.keys(STATES).find((k) => STATES[k].key === state) ?? 0);
