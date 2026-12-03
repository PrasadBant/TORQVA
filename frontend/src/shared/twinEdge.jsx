// Digital Twin: the "Edge Neural AI" section of the INMP441 microphone panel. Read-only and advisory (GET /edge-ai/overview and /edge-ai/evidence).
//
// It adds information to the panel and never changes the scene: no geometry, material, light, camera or control is touched, and no alert / status tone is
// produced from it (the microphone panel is open, and so selected, whenever this polls; the selection outline already carries that state).
// Wording follows docs/architecture/EDGE_AI_API.md: the score is unfamiliarity against the healthy reference (1.0), never a probability or a percentage;
// an abstention is "no result", never healthy; a host or simulated result never carries an ESP32 label; no fault is confirmed and no location is named.
// Polled every 4 s only while mounted (the panel open), paused in a hidden tab, stopped on unmount. Any failure leaves the panel as it was.
import React, { useEffect, useState } from 'react';
import { Brain } from 'lucide-react';
import { Pill } from '../components/components.jsx';
import { api } from './api.js';

const POLL_MS = 4000;

/** The contract's exact wording per execution source. */
export const SOURCE_LABEL = {
  esp32s3: 'Running on the ESP32-S3',
  host_firmware_c: 'Firmware code on the host (not the ESP32-S3)',
  host_python: 'Host model (laptop)',
  simulated_input: 'Simulated input, host model',
  unavailable: 'Not available',
};
const SOURCE_TONE = { esp32s3: 'ok', host_firmware_c: 'info', host_python: 'info', simulated_input: 'info', unavailable: 'off' };
const SEVERITY = ['none', 'mild (1-2x reference)', 'moderate (2-4x reference)', 'strong (4x reference or more)'];
const ABSTAIN = new Set(['UNAVAILABLE', 'NOT_RUNNING']);
const QUALITY_TEXT = {
  OK: 'OK', NO_SIGNAL: 'no signal', CLIPPED: 'clipped (too loud for the microphone)', NO_SPEED_CONTEXT: 'no speed context',
  MOTOR_STOPPED: 'motor stopped', BAD_FEATURES: 'unusable features',
};

/** What a state means, in restrained words. Abstentions are "no result". */
export function stateView(state, quality) {
  const abstain = ABSTAIN.has(state) || (quality && quality !== 'OK');
  if (abstain || !state) {
    const why = state === 'NOT_RUNNING' ? 'The motor is stopped or below 150 RPM, so the model abstains.' : 'The input is not usable, so the model abstains.';
    return { tone: 'off', label: 'No result', text: `${why} This is not a healthy result.`, abstain: true };
  }
  if (state === 'ANOMALY') return { tone: 'warn', label: 'Unfamiliar sound', text: 'Unfamiliar sound near the microphone mount, persistent over several windows. An advisory observation only.', abstain: false };
  if (state === 'SUSPECT') return { tone: 'info', label: 'Possibly unfamiliar', text: 'One window above the healthy reference, not yet persistent.', abstain: false };
  if (state === 'NORMAL') return { tone: 'ok', label: 'Matches reference', text: 'The sound matches the healthy reference for this speed.', abstain: false };
  return { tone: 'off', label: 'No result', text: 'No usable result.', abstain: true };
}

/** The backend's reason as a sentence (capitalised, ends with a full stop); the words themselves are unchanged. */
const sentence = (s) => { const t = String(s || '').trim(); return t ? `${t[0].toUpperCase()}${t.slice(1)}${/[.!?]$/.test(t) ? '' : '.'}` : ''; };
const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);

function Body({ ov, ev }) {
  const reading = ov?.reading || null;
  const available = !!(ov?.available && (ev?.available ?? true));
  if (!available) {
    const reason = ev?.reason || ov?.reason || 'Edge Neural AI is not reporting.';
    return (
      <div className="tq-tw-edge" data-testid="twin-edge-unavailable">
        <p className="tq-tw-hint tq-muted">{sentence(reason)} The microphone measurements above are unchanged.</p>
        <dl className="tq-tw-facts"><div><dt>Inference source</dt><dd><Pill tone="off">{SOURCE_LABEL.unavailable}</Pill></dd></div></dl>
      </div>
    );
  }
  const state = ev?.state || reading?.edge_anomaly_state || null;
  const quality = ev?.quality || reading?.edge_input_quality || null;
  const view = stateView(state, quality);
  const score = num(ev?.score ?? reading?.edge_anomaly_score);
  const sevCode = num(ev?.severity ?? reading?.edge_severity);
  const src = ev?.source || ov?.execution_source || reading?.edge_execution_source || 'unavailable';
  const srcLabel = SOURCE_LABEL[src] || SOURCE_LABEL.unavailable;
  const model = ev?.model_version || reading?.edge_model_version || null;
  const incidents = ev?.corroboration?.open_incidents || [];
  return (
    <div className="tq-tw-edge" data-testid="twin-edge-body" data-state={state || ''}>
      <dl className="tq-tw-facts">
        <div><dt>Inference source</dt><dd><Pill tone={SOURCE_TONE[src] || 'off'}>{srcLabel}</Pill></dd></div>
        <div><dt>Neural anomaly state</dt><dd><Pill tone={view.tone}>{view.label}</Pill></dd></div>
        <div><dt>Unfamiliarity score</dt><dd className="tq-num" data-testid="twin-edge-score">
          {view.abstain || score === null ? 'no result' : `${score.toFixed(2)} (reference 1.0; at or above 1.0 is unfamiliar)`}</dd></div>
        <div><dt>Severity</dt><dd>{view.abstain || sevCode === null ? 'no result' : SEVERITY[sevCode] || 'not reported'}</dd></div>
        <div><dt>Input quality</dt><dd>{quality ? QUALITY_TEXT[quality] || quality : 'not reported'}</dd></div>
        <div><dt>Model version</dt><dd className="tq-num">{model || 'not reported'}</dd></div>
      </dl>
      <p className="tq-tw-hint tq-muted" data-testid="twin-edge-meaning">{view.text}</p>
      {ev?.statement && <p className="tq-tw-hint" data-testid="twin-edge-statement">{ev.statement}</p>}
      {incidents.length > 0 && (
        <ul className="tq-tw-notes" data-testid="twin-edge-incidents">
          {incidents.slice(0, 4).map((i) => <li key={i.signature || i.title}>Open incident: {i.title}{i.severity ? ` (${i.severity})` : ''}</li>)}
        </ul>
      )}
      <p className="tq-tw-hint tq-muted">Advisory. The score shows how unfamiliar the sound is against the healthy reference (1.0). It does not confirm or locate a fault.</p>
    </div>
  );
}

function EdgeInner({ mode }) {
  const [st, setSt] = useState({ mode: null, ov: null, ev: null, failed: false });
  useEffect(() => {
    let dead = false, timer;
    const pull = async () => {
      if (typeof document !== 'undefined' && document.hidden) { timer = setTimeout(pull, POLL_MS); return; }
      const ask = (f) => { try { return Promise.resolve(f(mode)).catch(() => null); } catch { return Promise.resolve(null); } };
      const [ov, ev] = await Promise.all([ask(api.edgeOverview), ask(api.edgeEvidence)]);
      if (dead) return;
      setSt({ mode, ov, ev, failed: !ov && !ev });
      timer = setTimeout(pull, POLL_MS);
    };
    pull();
    return () => { dead = true; clearTimeout(timer); };
  }, [mode]);
  const cur = st.mode === mode ? st : null;                                  // never another mode's result
  return (
    <section className="tq-tw-sec" aria-labelledby="tw-edge-h" data-testid="twin-edge">
      <h4 id="tw-edge-h"><Brain size={13} aria-hidden="true" /> Edge Neural AI</h4>
      {!cur ? <p className="tq-tw-hint tq-muted">Loading Edge Neural AI.</p>
        : cur.failed ? <p className="tq-tw-hint tq-muted" data-testid="twin-edge-unavailable">Edge Neural AI could not be reached. The microphone measurements above are unchanged.</p>
          : <Body ov={cur.ov} ev={cur.ev} />}
    </section>
  );
}

/** A failure here must never take the panel down: the section simply disappears. */
export class EdgeBoundary extends React.Component {
  constructor(p) { super(p); this.state = { bad: false }; }
  static getDerivedStateFromError() { return { bad: true }; }
  componentDidCatch() { /* fail soft */ }
  render() { return this.state.bad ? null : this.props.children; }
}

/** Mounted only inside the INMP441 panel; `mode` is the twin's own source ('SIMULATION' | 'PHYSICAL'). */
export default function EdgeNeuralSection({ mode }) {
  if (mode !== 'SIMULATION' && mode !== 'PHYSICAL') return null;
  return <EdgeBoundary><EdgeInner mode={mode} /></EdgeBoundary>;
}
