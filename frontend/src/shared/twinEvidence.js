// Digital Twin: read-only association of diagnostic evidence with the component whose SENSOR reported it. Pure mapping plus one slow, read-only poll.
//
// What an association means: "this component's measurement is named by the evidence". It never means the component is faulty. An abnormal vibration reading
// highlights the accelerometer because that is where the reading is observed; the cause may be the rotor, the mounting or the load. Four kinds are kept apart:
//   measured    - an anomaly finding names the signal (an abnormality in the reading, from Anomaly Detection)
//   predicted   - a forecast warning names the signal (a risk with uncertainty, from Failure Prediction; not a failure)
//   suspected / supported / confirmed / contradicted - the status the Diagnostic Investigation engine gave a hypothesis whose evidence names the signal
// A finding that names no signal, or only signals with no component of this rig, is NOT attached to any part; it stays in the general summary.
// The engines are not modified; their own words (status, severity, title) are repeated, never upgraded.
import { useEffect, useState } from 'react';
import { api } from './api.js';

/** Signal key (backend measurement id) -> the component that carries the sensor, from the hardware inventory (pinmap.h / twinParts.js). */
export const SIGNAL_PART = {
  rpm: 'hall', speed_stability: 'hall', setpoint: 'hall',
  current: 'ina', voltage: 'ina', power: 'ina', energy: 'ina',
  housing: 'temp', heating_rate: 'temp',
  acceleration: 'accel', accel_variability: 'accel', dynamic_acceleration: 'accel', vib_rms: 'accel', vib_peak: 'accel', vib_crest: 'accel', vib_dom_freq: 'accel', vib_dom_amp: 'accel',
  vib_o1: 'accel', vib_o2: 'accel', vib_o3: 'accel',
  sound_dbfs: 'mic', sound_rms: 'mic', sound_dom_freq: 'mic', sound_centroid: 'mic', sound_crest: 'mic',
  duty: 'driver',
};
export const partOfSignal = (s) => SIGNAL_PART[String(s || '')] || null;

const SENSOR = { hall: 'Hall speed sensor', ina: 'INA219', temp: 'DS18B20', accel: 'ADXL345', mic: 'INMP441', driver: 'motor driver (commanded duty)' };
const HYP_KIND = { CONFIRMED: 'confirmed', STRONGLY_SUPPORTED: 'supported', SUPPORTED: 'supported', SUSPECTED: 'suspected', CONTRADICTED: 'contradicted' };
const WARN_STATES = new Set(['newly_generated', 'active', 'increasing_concern', 'decreasing_concern']);
const note = (part) => `The ${SENSOR[part] || 'sensor'} is where this is observed or measured. It does not mean the ${SENSOR[part] || 'component'} itself is faulty.`;

/** Alerts (the twin's evidence items) from the three engines' state. Missing or malformed input yields nothing, never an error. */
export function evidenceAlerts({ anomaly, prediction, investigation } = {}) {
  const out = [];
  const add = (part, a) => { if (part && !out.some((x) => x.part === part && x.kind === a.kind && x.label === a.label)) out.push({ part, source: a.source, ...a }); };
  for (const f of (anomaly?.anomalies || []).slice(0, 8)) {
    const sigs = [...new Set([...(f.affected_signals || []), ...(f.signal ? [f.signal] : [])])];
    for (const part of new Set(sigs.map(partOfSignal).filter(Boolean))) {
      add(part, { tone: 'warn', kind: 'measured', source: 'MEASURED', label: `Measured abnormality: ${f.title || 'anomaly'}`,
        detail: `${f.summary || 'Anomaly Detection reports a deviation.'} Severity ${f.severity || 'unspecified'}. ${note(part)}` });
    }
  }
  for (const w of (prediction?.warnings || []).filter((x) => WARN_STATES.has(x.state)).slice(0, 8)) {
    const part = partOfSignal(w.signal);
    if (part) add(part, { tone: 'info', kind: 'predicted', source: 'PREDICTED', label: `Predicted risk: ${w.label || w.signal}`,
      detail: `${w.summary || 'Failure Prediction forecasts a crossing.'} A forecast with uncertainty, not a confirmed failure. ${note(part)}` });
  }
  for (const h of (investigation?.hypotheses || []).slice(0, 6)) {
    const kind = HYP_KIND[h.status];
    if (!kind) continue;                                                     // INSUFFICIENT_EVIDENCE / UNRESOLVED: nothing to show
    const sigs = [...(h.supporting_evidence || []), ...(h.contradicting_evidence || [])].map((e) => e.signal);
    for (const part of new Set(sigs.map(partOfSignal).filter(Boolean))) {
      add(part, { tone: kind === 'contradicted' ? 'info' : 'info', kind, source: 'DERIVED', label: `${h.title || h.category}: ${String(h.status).replace(/_/g, ' ').toLowerCase()}`,
        detail: `Diagnostic Investigation hypothesis (${h.qualitative_support || 'support not stated'}); this sensor's reading is part of its evidence. ${kind === 'confirmed' ? 'Confirmed by the investigation record, not by the twin.' : 'The physical fault location is not established by this.'} ${note(part)}` });
    }
  }
  return out;
}

/** Read-only poll (20 s, paused in a hidden tab) of the three engines' state for one mode; `enabled` false (replay) stops it and returns nothing. */
export function useEvidence(mode, enabled = true) {
  const [st, setSt] = useState({ mode: null, alerts: [] });
  useEffect(() => {
    if (!enabled) return undefined;
    let dead = false, timer;
    const pull = async () => {
      if (typeof document !== 'undefined' && document.hidden) { timer = setTimeout(pull, 20000); return; }
      const [a, p, i] = await Promise.all([api.anomalyState(mode), api.predState(mode), api.invState(mode)].map((q) => q.catch(() => null)));
      if (!dead) setSt({ mode, alerts: evidenceAlerts({ anomaly: a, prediction: p, investigation: i }) });
      if (!dead) timer = setTimeout(pull, 20000);
    };
    pull();
    return () => { dead = true; clearTimeout(timer); };
  }, [mode, enabled]);
  return enabled && st.mode === mode ? st.alerts : [];                      // never another mode's evidence
}
