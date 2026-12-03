// Edge neural evidence: ONE shared, read-only, advisory component shown on the eight intelligence pages.
// It never changes a host page, a score or a decision. It fails soft (absent/unavailable evidence is one muted line) and an error boundary
// contains any render fault. Wording follows docs/architecture/EDGE_AI_API.md: the score is unfamiliarity versus a healthy reference, never
// a probability; abstention is never healthy or recovered; host and simulated results never carry an ESP32 label.
import React, { useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, CircleSlash, HelpCircle, MinusCircle, ArrowRight } from 'lucide-react';
import { api } from './api.js';
import '../app/styles/edge_evidence.css';

export const SOURCE_WORDING = {
  esp32s3: 'Running on the ESP32-S3',
  host_firmware_c: 'Firmware code on the host (not the ESP32-S3)',
  host_python: 'Host model (laptop)',
  simulated_input: 'Simulated input, host model',
  unavailable: 'Not available',
};
export const STATE_WORDING = {
  0: { text: 'Unavailable', icon: HelpCircle, cls: '' },
  1: { text: 'Not running (model abstains)', icon: CircleSlash, cls: '' },
  2: { text: 'Normal', icon: CheckCircle2, cls: 'is-normal' },
  3: { text: 'Suspect', icon: AlertTriangle, cls: 'is-suspect' },
  4: { text: 'Anomaly', icon: AlertTriangle, cls: 'is-anomaly' },
};
export const METHOD_LABEL = {
  fixed_threshold: 'Fixed threshold',
  regime_level_crest: 'Speed-aware level + crest',
  statistical_acoustic: 'Statistical acoustic',
  neural_int8: 'Neural INT8',
  fusion_multisensor: 'Multisensor fusion',
};
export const NEURAL_LABEL = 'Neural acoustic (unfamiliarity vs healthy reference)';
const POLL_MS = 5000;

export const sourceWording = (s) => SOURCE_WORDING[s] || SOURCE_WORDING.unavailable;
export const stateWording = (code) => STATE_WORDING[code] || STATE_WORDING[0];
export const fmtScore = (v) => (typeof v === 'number' && Number.isFinite(v) ? v.toFixed(2) : 'n/a');
const pct3 = (v) => (typeof v === 'number' && Number.isFinite(v) ? v.toFixed(3) : 'n/a');
const hasScore = (ev) => !!ev && ev.state_code >= 2 && typeof ev.score === 'number';

/** Poll a fetcher; never throws; stops on unmount. Returns {status:'loading'|'ok'|'unavailable', data, reason}. */
export function useEdgeData(fetcher, deps, poll = POLL_MS) {
  const [st, setSt] = useState({ status: 'loading', data: null, reason: '' });
  const ref = useRef(fetcher);
  ref.current = fetcher;
  useEffect(() => {
    let alive = true;
    let timer = null;
    const run = async () => {
      try {
        const fn = ref.current;
        if (typeof fn !== 'function') throw new Error('Edge AI client not present');
        const r = await fn();
        if (!alive) return;
        if (r && r.available !== false) setSt({ status: 'ok', data: r, reason: '' });
        else setSt({ status: 'unavailable', data: null, reason: (r && r.reason) || 'no reason given' });
      } catch (e) {
        if (alive) setSt({ status: 'unavailable', data: null, reason: String((e && e.message) || e || 'request failed') });
      }
    };
    run();
    let onVis = null;
    if (poll) {
      timer = setInterval(() => {
        if (typeof document !== 'undefined' && document.hidden) return;
        run();
      }, poll);
      onVis = () => {
        if (typeof document !== 'undefined' && !document.hidden) run();
      };
      if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVis);
    }
    return () => {
      alive = false;
      if (timer) clearInterval(timer);
      if (onVis && typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVis);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return st;
}

export class EdgeEvidenceBoundary extends React.Component {
  constructor(props) { super(props); this.state = { failed: false }; }
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch() { /* contained: the host page is unaffected */ }
  render() {
    if (this.state.failed) {
      return <div className="tq-ee" data-testid="edge-evidence-failed"><span className="tq-ee-muted" title="The evidence panel hit an internal error and was hidden.">Edge neural monitor: not reporting</span></div>;
    }
    return this.props.children;
  }
}

function Quiet({ reason, variant }) {
  return (
    <div className="tq-ee" data-testid="edge-evidence" data-variant={variant} data-available="false">
      <span className="tq-ee-muted" title={reason || undefined}><MinusCircle size={12} aria-hidden="true" /> Edge neural monitor: not reporting</span>
    </div>
  );
}

function StateBadge({ ev }) {
  const w = stateWording(ev.state_code);
  const Icon = w.icon;
  return <span className="tq-ee-state"><Icon size={14} aria-hidden="true" />{w.text}</span>;
}

function ScoreText({ ev }) {
  if (!hasScore(ev)) return <span className="tq-ee-score">no score (model abstains or input unusable)</span>;
  return <span className="tq-ee-score" title="Normalised score: 1.0 is the healthy-reference limit for this speed. It is not a probability.">score {fmtScore(ev.score)} (1.0 = healthy-reference limit)</span>;
}

function Corroboration({ ev }) {
  const inc = ev?.corroboration?.open_incidents || [];
  return (
    <div className="tq-ee-corr" data-testid="edge-corroboration">
      <h4>Other open incidents (shown separately, not merged into any score)</h4>
      {inc.length ? (
        <ul>{inc.map((i, k) => <li key={`${i.signature || k}`}>{i.title || i.signature}{i.severity ? ` (${i.severity})` : ''}</li>)}</ul>
      ) : <span>None open.</span>}
      {ev?.corroboration?.note && <p className="tq-ee-note">{ev.corroboration.note}</p>}
    </div>
  );
}

function Limits({ ev }) {
  const l = ev.limitations || [];
  if (!l.length) return null;
  return <details><summary>Limitations</summary><ul className="tq-ee-lims">{l.map((x, i) => <li key={i}>{x}</li>)}</ul></details>;
}

const FRAMING_NOTE = {
  anomaly: 'A different method from the statistical and engineering scores on this page: it listens for sound unfamiliar to the healthy reference. Where evidence is correlated it is shown beside, not added, so nothing is double counted. Existing numbers are unchanged.',
  investigation: 'Supporting / contextual evidence only. An acoustic anomaly alone never confirms a fault, and this panel names no fault or location.',
  workflow: 'Contextual evidence from the edge neural monitor. It does not change the assessment below.',
};

function Panel({ ev, framing, mode }) {
  const w = stateWording(ev.state_code);
  return (
    <div className={`tq-ee-box ${w.cls}`} data-testid="edge-evidence" data-variant="panel" data-available="true">
      <div className="tq-ee-head">
        <span className="tq-ee-title">{framing === 'anomaly' ? NEURAL_LABEL : 'Edge neural monitor (advisory)'}</span>
        <StateBadge ev={ev} />
        <ScoreText ev={ev} />
        <span className="tq-ee-src" data-testid="edge-source">{sourceWording(ev.source)}</span>
      </div>
      <div className="tq-ee-split">
        <div>
          <p className="tq-ee-statement" data-testid="edge-statement">{ev.statement}</p>
          {FRAMING_NOTE[framing] && <p className="tq-ee-note">{FRAMING_NOTE[framing]}</p>}
          <p className="tq-ee-note">{mode === 'SIMULATION' ? 'Simulation mode: simulated input, never evidence about the real motor.' : 'Physical mode: shown only as reported by the link.'}</p>
          <Limits ev={ev} />
        </div>
        <Corroboration ev={ev} />
      </div>
    </div>
  );
}

function Chip({ ev, variant }) {
  return (
    <div className="tq-ee" data-testid="edge-evidence" data-variant={variant} data-available="true">
      <span className="tq-ee-chip">
        <span className="tq-ee-title">Edge neural context</span>
        <StateBadge ev={ev} />
        <ScoreText ev={ev} />
        <span className="tq-ee-src">{sourceWording(ev.source)}</span>
      </span>
      <p className="tq-ee-note" data-testid="edge-statement">{ev.statement} Evidence context only: it adds no recommendation and triggers no action.</p>
    </div>
  );
}

export function Sparkline({ rows }) {
  const pts = (rows || []).filter((r) => typeof r.score === 'number' && r.state_code >= 2);
  if (pts.length < 2) return <p className="tq-ee-note">Not enough scored windows for a trend yet.</p>;
  const max = Math.max(1.2, ...pts.map((p) => p.score));
  const W = 200; const H = 50;
  const xy = pts.map((p, i) => `${((i / (pts.length - 1)) * W).toFixed(1)},${(H - (p.score / max) * (H - 4) - 2).toFixed(1)}`).join(' ');
  const ly = (H - (1 / max) * (H - 4) - 2).toFixed(1);
  const last = pts[pts.length - 1].score;
  return (
    <div>
      <svg className="tq-ee-spark" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img"
        aria-label={`Neural score trend over ${pts.length} windows, latest ${fmtScore(last)}, healthy-reference limit 1.0`}>
        <line x1="0" x2={W} y1={ly} y2={ly} />
        <polyline points={xy} />
      </svg>
      <span className="tq-ee-note">{pts.length} scored windows, latest {fmtScore(last)}; dashed line = healthy-reference limit (1.0).</span>
    </div>
  );
}

function Trend({ ev, mode }) {
  const hist = useEdgeData(() => api.edgeHistory(mode, 240), [mode]);
  const rows = hist.status === 'ok' ? hist.data.rows : [];
  return (
    <div className={`tq-ee-box ${stateWording(ev.state_code).cls}`} data-testid="edge-evidence" data-variant="trend" data-available="true">
      <div className="tq-ee-head">
        <span className="tq-ee-title">Neural acoustic score trend</span>
        <span className="tq-ee-src">context only: not used in the forecast</span>
        <span className="tq-ee-src">{sourceWording(ev.source)}</span>
      </div>
      {hist.status === 'ok' ? <Sparkline rows={rows} /> : <span className="tq-ee-muted" title={hist.reason}>Trend not reporting</span>}
      <p className="tq-ee-note" data-testid="edge-statement">{ev.statement}</p>
      <p className="tq-ee-note">This trend is context only: it is not an input to the forecast and implies no remaining useful life or failure date.</p>
    </div>
  );
}

function Recovery({ ev, comparison }) {
  const srcCmp = comparison || ev.comparison;
  const cmp = srcCmp && typeof srcCmp.before === 'number' && typeof srcCmp.after === 'number' ? srcCmp : null;
  const abst = ev.state_code <= 1 || srcCmp?.verdict === 'not_assessable';
  const notCmp = srcCmp?.verdict === 'not_comparable';
  return (
    <div className="tq-ee-box" data-testid="edge-evidence" data-variant="recovery" data-available="true">
      <div className="tq-ee-head">
        <span className="tq-ee-title">Neural acoustic score, before vs after</span>
        <span className="tq-ee-src">{sourceWording(ev.source)}</span>
      </div>
      {cmp && !abst && !notCmp ? (
        <div className="tq-ee-compare">
          <div><b>Before</b>{fmtScore(cmp.before)}</div>
          <div><b>After</b>{fmtScore(cmp.after)}</div>
        </div>
      ) : (
        <p className="tq-ee-statement" data-testid="edge-not-assessable"><MinusCircle size={13} aria-hidden="true" /> Not assessable: {abst ? 'the model is abstaining or has no usable input. ' : 'the backend gives no comparable before/after neural score for this intervention. '}A stopped motor or unusable input is not recovery.</p>
      )}
      <p className="tq-ee-note" data-testid="edge-statement">{ev.statement}</p>
      <p className="tq-ee-note">Supporting context only; it does not change the recovery verdict.</p>
    </div>
  );
}

const STAGE_ORDER = ['development_prototype', 'synthetic_trained', 'validated', 'exported_artifact', 'firmware_integrated', 'physically_deployed'];

function Models({ go }) {
  const m = useEdgeData(() => api.edgeModels(), [], 0);
  if (m.status === 'loading') return null;
  if (m.status !== 'ok') return <Quiet reason={m.reason} variant="models" />;
  const deployed = m.data.physically_deployed_versions || [];
  const models = m.data.models || [];
  return (
    <div className="tq-ee-box" data-testid="edge-evidence" data-variant="models" data-available="true">
      <div className="tq-ee-head"><span className="tq-ee-title">Neural model candidates</span></div>
      <div className="tq-ee-models">
        {models.map((x) => {
          const th = x.thresholds || {};
          const phys = deployed.includes(x.version);
          const life = x.lifecycle || [];
          return (
            <div className="tq-ee-model" key={x.version} data-testid={`edge-model-${x.version}`}>
              <b>{x.version}</b>
              <span>Stage: {String(x.stage || 'unknown').replace(/_/g, ' ')}</span>
              <span>Dataset origin: {x.dataset_origin || 'unknown'}</span>
              <span>Thresholds: per-speed-regime{typeof th.quantile === 'number' ? `, healthy quantile ${th.quantile}` : ''}{Array.isArray(th.regimes_rpm) ? `, ${th.regimes_rpm.length} regime bounds` : ''}, derived from the {x.dataset_origin || 'recorded'} healthy data</span>
              <span>{phys ? 'Physically deployed: yes' : 'Physically deployed: no'}</span>
              <ul className="tq-ee-stages" aria-label="Lifecycle stages">
                {life.map((s) => (
                  <li key={s.stage} title={s.note || undefined}>
                    {s.reached ? <CheckCircle2 size={12} aria-hidden="true" /> : <MinusCircle size={12} aria-hidden="true" />}
                    {String(s.stage).replace(/_/g, ' ')}: {s.reached ? 'reached' : 'not reached'}
                  </li>
                ))}
              </ul>
            </div>
          );
        })}
        {!models.length && <span className="tq-ee-muted">No model metadata reported.</span>}
      </div>
      <p className="tq-ee-note" data-testid="edge-models-future">Champion-challenger comparison, versioning and rollback are prepared for the future physical-data workflow. No physical retraining or deployment has happened, and nothing here activates a model.</p>
      {typeof go === 'function' && <button type="button" className="tq-ee-link" onClick={() => go('edgeai')} data-testid="edge-open-page">Open Edge Neural AI <ArrowRight size={12} aria-hidden="true" /></button>}
    </div>
  );
}

const EVAL_METHODS = ['fixed_threshold', 'regime_level_crest', 'statistical_acoustic', 'neural_int8', 'fusion_multisensor'];

function Evaluation({ go }) {
  const e = useEdgeData(() => api.edgeEvaluation('ea-0.1.0'), [], 0);
  if (e.status === 'loading') return null;
  const split = e.status === 'ok' ? e.data.splits?.test_main : null;
  if (!split || !split.methods) return <Quiet reason={e.reason || 'no test_main split reported'} variant="evaluation" />;
  return (
    <div className="tq-ee-box" data-testid="edge-evidence" data-variant="evaluation" data-available="true">
      <div className="tq-ee-head">
        <span className="tq-ee-title">Edge neural vs conventional (test_main split)</span>
        <span className="tq-ee-src" data-testid="edge-eval-origin">SYNTHETIC</span>
      </div>
      <div className="tq-ee-scroll">
        <table className="tq-ee-table">
          <caption className="tq-sr">Edge neural versus conventional methods on the synthetic test_main split</caption>
          <thead><tr><th scope="col">Method</th><th scope="col">AUROC</th><th scope="col">Recall</th><th scope="col">F1</th><th scope="col">False-positive rate</th></tr></thead>
          <tbody>
            {EVAL_METHODS.filter((k) => split.methods[k]?.overall).map((k) => {
              const o = split.methods[k].overall;
              return <tr key={k} className={k === 'neural_int8' ? 'is-neural' : ''}><td>{METHOD_LABEL[k]}</td><td>{pct3(o.auroc)}</td><td>{pct3(o.recall)}</td><td>{pct3(o.f1)}</td><td>{pct3(o.false_positive_rate)}</td></tr>;
            })}
          </tbody>
        </table>
      </div>
      <p className="tq-ee-note">Origin: {split.origin || e.data.origin || 'synthetic'}; {split.sessions ?? 'n/a'} sessions, {split.windows ?? 'n/a'} windows. This is synthetic data and is not accuracy on the real motor. Vibration, current and temperature inputs are synthetic in this evaluation. It does not replace any benchmark on this page.</p>
      {typeof go === 'function' && <button type="button" className="tq-ee-link" onClick={() => go('edgeai')} data-testid="edge-open-page">Open Edge Neural AI <ArrowRight size={12} aria-hidden="true" /></button>}
    </div>
  );
}

function Inner({ mode, variant, framing, comparison, go }) {
  const needsEvidence = !['models', 'evaluation'].includes(variant);
  const ev = useEdgeData(needsEvidence ? () => api.edgeEvidence(mode) : () => Promise.resolve({ available: false }), [mode, needsEvidence]);
  if (variant === 'models') return <Models go={go} />;
  if (variant === 'evaluation') return <Evaluation go={go} />;
  if (ev.status === 'loading') return null;
  if (ev.status !== 'ok') return <Quiet reason={ev.reason} variant={variant} />;
  const d = ev.data;
  if (variant === 'chip') return <div className="tq-ee"><Chip ev={d} variant="chip" /></div>;
  if (variant === 'trend') return <div className="tq-ee"><Trend ev={d} mode={mode} /></div>;
  if (variant === 'recovery') return <div className="tq-ee"><Recovery ev={d} comparison={comparison} /></div>;
  return <div className="tq-ee"><Panel ev={d} framing={framing} mode={mode} /></div>;
}

export default function EdgeEvidence({ mode = 'PHYSICAL', variant = 'panel', framing, comparison, go }) {
  return (
    <EdgeEvidenceBoundary>
      <Inner mode={mode} variant={variant} framing={framing} comparison={comparison} go={go} />
    </EdgeEvidenceBoundary>
  );
}
