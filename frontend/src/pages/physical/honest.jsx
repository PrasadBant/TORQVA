// Honest physical specialist pages (until each intelligence page is redesigned in its own phase).
// They replace pages that showed a hand-written anomaly score, invented fault probabilities, thermal "predictions", recommendations, a seeded
// "VALIDATED" reference and recovery verdicts computed from default values (0 rpm, 12 V, 25 °C). Everything here comes from the shared backend:
// GET /diagnostics/overview (readiness and measurements), /evaluation/physical, /recovery/physical and /attestation/physical/references.
import React, { useCallback, useEffect, useState } from 'react';
import { Activity, AlertTriangle, ArrowRight, Brain, CheckCircle2, Clock, FlaskConical, ListChecks, Loader2, Microscope, ShieldCheck, TestTube2, LineChart, XCircle } from 'lucide-react';
import { api, ApiError } from '../../shared/api.js';
import { Card, Empty, ErrorBox, PageHead, Pill, canControl, fmt } from '../../components/components.jsx';
import { AskCopilot } from '../../shared/copilot/Copilot.jsx';
import { visibleInterval } from '../../shared/visiblePoll.js';

const errText = (e) => (e instanceof ApiError ? e.message : String(e?.message || e));
const READY_TONE = { ANALYSIS_AVAILABLE: 'ok', REFERENCE_VALIDATED: 'ok', COLLECTING_DATA: 'info', LEARNING_CANDIDATE: 'info', LIMITED: 'warn', INSUFFICIENT_EVIDENCE: 'wait',
  REFERENCE_UNAVAILABLE: 'wait', MODEL_VALIDATION_REQUIRED: 'warn', WAITING_FOR_TELEMETRY: 'off' };
const lower = (s) => String(s || '').replaceAll('_', ' ').toLowerCase();

/** Polls a backend read every `ms`. */
function usePoll(fn, ms = 4000, valid = () => true) {
  const [state, set] = useState({ data: null, error: null });
  const load = useCallback(() => fn().then((data) => {
    if (!data || typeof data !== 'object' || !valid(data)) throw new Error('The backend answered without the expected data (is it older than this page?)');
    set({ data, error: null });
  }).catch((error) => set((s) => ({ data: s.data, error }))), [fn]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); return visibleInterval(load, ms); }, [load, ms]);
  return [state, load];
}

const CAP = {
  diagnostics: { title: 'Anomaly Detection', icon: Microscope, key: 'detection', needs: ['A healthy reference captured from this motor and validated on held-out data (Continuous Intelligence).',
    'A detector that compares live measurements with that reference, validated on labelled physical runs.', 'Vibration features need a vibration measurement; the firmware reports only acceleration magnitude.'] },
  predictions: { title: 'Failure Prediction', icon: LineChart, key: 'prediction', needs: ['A prediction model fitted and validated on physical runs of this motor, with calibrated uncertainty.',
    'Recorded physical sessions with known outcomes to evaluate it against.'] },
  interventions: { title: 'Action Recommendations', icon: ListChecks, key: 'recommendation', needs: ['Validated detection and prediction for this motor: a recommendation is only as good as the evidence behind it.',
    'Until then, the operator decides; record decisions and interventions on the incident in Diagnostic Workflow.'] },
  tests: { title: 'Diagnostic Investigation', icon: TestTube2, key: 'investigation', needs: ['An open incident to investigate (Diagnostic Workflow lists them).',
    'Active tests drive the motor; they live in Diagnostic Workflow → Active diagnostic tests, separate from passive analysis, and are subject to the motor-safety open items.'] },
};

function MeasuredValues({ values }) {
  const rows = Object.values(values || {}).filter((m) => m && m.key && ['rpm', 'current', 'voltage', 'housing', 'power', 'acceleration', 'duty'].includes(m.key));
  if (!rows.length) return <Empty>No measurements: the physical device is not sending fresh telemetry.</Empty>;
  return (
    <div className="tq-table-wrap"><table className="tq-table tq-small" data-testid="phys-honest-values"><caption className="tq-sr">Latest values with their source</caption>
      <thead><tr><th scope="col">Signal</th><th scope="col">Value</th><th scope="col">Source</th></tr></thead>
      <tbody>{rows.map((m) => (
        <tr key={m.key}><th scope="row">{m.label}</th><td className="tq-num">{m.value == null ? '—' : `${fmt(m.value, Math.abs(m.value) >= 100 ? 0 : 2)} ${m.unit}`}</td>
          <td><span className={`tq-dg-src tone-${m.source === 'MEASURED' ? 'ok' : m.source === 'DERIVED' ? 'info' : m.source === 'COMMANDED' ? 'wait' : 'off'}`}>{lower(m.source)}</span>
            {m.reason && <span className="tq-muted"> — {m.reason}</span>}</td></tr>))}</tbody></table></div>
  );
}

export function PhysicalCapabilityPage({ kind, go }) {
  const c = CAP[kind];
  const fetcher = useCallback(() => api.dgOverview('PHYSICAL'), []);
  const [{ data: ov, error }] = usePoll(fetcher, 5000, (x) => Array.isArray(x.readiness));
  const r = ov?.readiness?.find((x) => x.key === c.key);
  const Icon = c.icon;
  return (
    <>
      <PageHead title={c.title} sub="Physical mode · shown honestly until this page is redesigned in its own phase"
        right={r && <Pill tone={READY_TONE[r.state] || 'info'}>{lower(r.state)}</Pill>} />
      <div className="tq-stack" data-testid={`phys-honest-${kind}`}>
        <ErrorBox error={error} />
        <Card title="What this page can say about the physical motor" icon={Icon}
          right={<AskCopilot selection={{ kind: 'readiness', label: c.title, headline: r ? lower(r.state) : 'unknown', detail: r?.detail }} question={`Why is ${c.title} limited, and what is needed?`} />}>
          {!ov && !error ? <Empty loading>Loading readiness…</Empty> : (
            <>
              <p className="tq-dg-sit-what" data-testid="phys-honest-state">{r ? `${c.title}: ${lower(r.state)}` : 'Readiness unknown'}</p>
              <p>{r?.detail || 'The backend did not report readiness for this capability.'}</p>
              <p className="tq-small tq-muted">No anomaly score, fault probability, prediction or recommendation is shown for the physical motor until a model has been validated on its own data. Earlier versions of this page showed values computed by a hand-written heuristic with fixed thresholds and default readings; they were not evidence.</p>
            </>)}
        </Card>
        <div className="tq-dg-split">
          <Card title="What is needed" icon={ListChecks}>
            <ul className="tq-list tq-small">{c.needs.map((n) => <li key={n}>{n}</li>)}</ul>
            <span className="tq-row tq-mt">
              <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('workflow')}><ArrowRight size={13} aria-hidden="true" />Diagnostic Workflow</button>
              <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('learning')}><Brain size={13} aria-hidden="true" />Healthy references</button>
            </span>
          </Card>
          <Card title="Latest measurements" icon={Activity} sub={ov?.measurements?.state_label || ''}>
            <MeasuredValues values={ov?.measurements?.values} />
          </Card>
        </div>
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ Performance Evaluation: measured statistics only */
function StatRow({ label, s, unit, digits = 2 }) {
  return (
    <tr><th scope="row">{label}</th>
      {s ? <><td className="tq-num">{fmt(s.mean, digits)} {unit}</td><td className="tq-num">{fmt(s.std, digits)}</td><td className="tq-num">{fmt(s.min, digits)}–{fmt(s.max, digits)}</td><td className="tq-num">{s.n}</td></>
        : <td colSpan={4} className="tq-muted">no valid measurement</td>}</tr>
  );
}
export function PhysicalEvaluationHonest({ embedded = false }) {
  const fetcher = useCallback(() => api.evaluationPhysical(), []);
  const [{ data: d, error }] = usePoll(fetcher, 5000, (x) => x.speed && x.electrical && x.thermal && x.detector && x.benchmark);
  return (
    <>
      {!embedded && <PageHead title="Performance Evaluation" sub="Physical mode · measured statistics from the in-memory history" right={d && <Pill tone={d.live ? 'ok' : 'off'}>{d.live ? 'live' : 'not live'}</Pill>} />}
      <div className="tq-stack" data-testid="phys-honest-evaluation">
        <ErrorBox error={error} />
        {!d ? <Empty loading={!error}>Loading…</Empty> : (<>
          <Card title="Measured statistics" icon={Activity} sub={d.basis}>
            {!d.sample_count ? <Empty>{d.reason || 'No telemetry has been received.'}</Empty> : (
              <div className="tq-table-wrap"><table className="tq-table tq-small"><caption className="tq-sr">Measured statistics</caption>
                <thead><tr><th scope="col">Signal</th><th scope="col">Mean</th><th scope="col">Std</th><th scope="col">Range</th><th scope="col">Samples</th></tr></thead>
                <tbody>
                  <StatRow label="Shaft speed" s={d.speed.measured} unit="rpm" digits={0} />
                  <StatRow label="Shaft speed while driven" s={d.speed.while_driven} unit="rpm" digits={0} />
                  <StatRow label="Motor current" s={d.electrical.current_a} unit="A" digits={3} />
                  <StatRow label="Bus voltage" s={d.electrical.bus_voltage_v} unit="V" />
                  <StatRow label="Electrical power (V × I)" s={d.electrical.power_w} unit="W" />
                  <StatRow label="Housing temperature" s={d.thermal.housing_c} unit="°C" digits={1} />
                </tbody></table></div>)}
          </Card>
          <div className="tq-dg-split">
            <Card title="Link and data validity" icon={Clock}>
              <dl className="tq-kv tq-small">{Object.entries(d.link || {}).map(([k, v]) => <React.Fragment key={k}><dt>{lower(k)}</dt><dd className="tq-num">{v ?? '—'}</dd></React.Fragment>)}
                {Object.entries(d.validity || {}).map(([k, v]) => <React.Fragment key={`v${k}`}><dt>{k} valid</dt><dd className="tq-num">{v == null ? '—' : `${Math.round(v * 100)} %`}</dd></React.Fragment>)}</dl>
            </Card>
            <Card title="Not available yet" icon={AlertTriangle}>
              <ul className="tq-list tq-small"><li><strong>Anomaly detector:</strong> {d.detector.reason}.</li><li><strong>Benchmark:</strong> {d.benchmark.reason}.</li>
                <li><strong>Vibration RMS:</strong> {d.motion?.vibration_rms?.reason || 'not measured'}.</li></ul>
            </Card>
          </div>
        </>)}
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ Recovery Verification: measured before/after, no verdict */
export function PhysicalRecoveryHonest({ role, go }) {
  const fetcher = useCallback(() => api.recoveryPhysical(), []);
  const [{ data: d, error }, reload] = usePoll(fetcher, 5000, (x) => Array.isArray(x.cases));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const review = async () => { setBusy(true); setErr(null); try { await api.recoveryVerifyPhysical(); await reload(); } catch (e) { setErr(errText(e)); } finally { setBusy(false); } };
  return (
    <>
      <PageHead title="Recovery Verification" sub="Physical mode · measured evidence around recorded interventions; no verdict is computed yet"
        right={d && <Pill tone={d.state === 'EVIDENCE_AVAILABLE' ? 'info' : 'off'}>{lower(d.state)}</Pill>} />
      <div className="tq-stack" data-testid="phys-honest-recovery">
        <ErrorBox error={error} />{err && <p className="tq-callout crit" role="alert">{err}</p>}
        {!d ? <Empty loading={!error}>Loading…</Empty> : (
          <Card title="Interventions and their measured before/after windows" icon={ShieldCheck} sub={d.reason}
            right={canControl(role) && d.cases.length > 0 && <button type="button" className="tq-btn tq-btn-sm" onClick={review} disabled={busy}>{busy ? <Loader2 size={13} className="tq-spin" /> : <CheckCircle2 size={13} />}Record evidence on the incidents</button>}>
            {!d.cases.length ? <Empty action={<button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('workflow')}>Open Diagnostic Workflow</button>}>
              No intervention is recorded. Record one on an incident (Diagnostic Workflow → incident → Intervention performed) to compare measurements before and after it.</Empty> : (
              d.cases.map((c) => (
                <section key={c.intervention.id} className="tq-dg-histres">
                  <p className="tq-dg-histbanner"><strong>{c.incident}</strong> {c.title} · intervention by {c.intervention.by}: “{c.intervention.text}”</p>
                  {c.comparison ? (
                    <div className="tq-table-wrap"><table className="tq-table tq-small"><caption className="tq-sr">Before and after</caption>
                      <thead><tr><th scope="col">Signal</th><th scope="col">Before (mean)</th><th scope="col">After (mean)</th></tr></thead>
                      <tbody>{Object.entries(c.comparison).map(([k, v]) => <tr key={k}><th scope="row">{k}</th><td className="tq-num">{v.before ? fmt(v.before.mean, 3) : '—'}</td><td className="tq-num">{v.after ? fmt(v.after.mean, 3) : '—'}</td></tr>)}</tbody></table></div>)
                    : <p className="tq-small tq-muted">{c.evidence_note}</p>}
                  <p className="tq-small tq-muted">{c.verdict_reason}.</p>
                </section>)))}
          </Card>)}
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ Continuous Intelligence: healthy-reference readiness and lifecycle */
const REF_STEPS = ['NO_REFERENCE', 'COLLECTING', 'CANDIDATE_PREPARED', 'UNDER_EVALUATION', 'VALIDATED', 'ACTIVE'];
const CAND_TONE = { CANDIDATE_PREPARED: 'info', UNDER_EVALUATION: 'wait', VALIDATED: 'ok', ACTIVE: 'ok', REJECTED: 'crit', REVOKED: 'off', SUPERSEDED: 'off' };
export function PhysicalReferencesHonest({ role, embedded = false }) {
  const ctl = canControl(role);
  const fetcher = useCallback(() => api.attPhysicalReferences(), []);
  const [{ data: d, error }, reload] = usePoll(fetcher, 5000, (x) => x.readiness && Array.isArray(x.candidates) && x.gates);
  const [busy, setBusy] = useState(null);
  const [err, setErr] = useState(null);
  const [confirmActivate, setConfirmActivate] = useState(null);
  const act = async (k, fn) => { setBusy(k); setErr(null); try { await fn(); await reload(); } catch (e) { setErr(errText(e)); } finally { setBusy(null); } };
  const state = d?.readiness?.state;
  const idx = REF_STEPS.indexOf(state);
  return (
    <>
      {!embedded && <PageHead title="Continuous Intelligence" sub="Physical mode · healthy references captured from this motor" right={d && <Pill tone={state === 'ACTIVE' ? 'ok' : 'wait'}>{lower(state)}</Pill>} />}
      <div className="tq-stack" data-testid="phys-honest-learning">
        <ErrorBox error={error} />{err && <p className="tq-callout crit" role="alert">{err}</p>}
        {!d ? <Empty loading={!error}>Loading…</Empty> : (<>
          <Card title="Reference readiness" icon={Brain} sub={d.readiness.detail}
            right={ctl && <span className="tq-row">
              {d.collecting ? <button type="button" className="tq-btn tq-btn-sm tq-primary" disabled={!!busy} onClick={() => act('end', () => api.attPhysicalWarmupEnd())}>Capture collected window</button>
                : <button type="button" className="tq-btn tq-btn-sm" disabled={!!busy} onClick={() => act('start', () => api.attPhysicalWarmupStart({ note: 'collect steady operation' }))}>Start collecting</button>}</span>}>
            <ol className="tq-dg-inc-track" aria-label="Reference lifecycle" data-testid="ref-steps">
              {REF_STEPS.map((s, i) => <li key={s} className={i < idx ? 'is-past' : i === idx ? 'is-now' : ''}>{lower(s)}</li>)}</ol>
            <p className="tq-small tq-muted">A candidate needs measured data only, from a physical device, at least {d.gates.min_duration_s} s and {d.gates.min_samples} samples, a driven and turning shaft, speed variation within {d.gates.max_rpm_cv_pct} %, and no incident or trip. Validation compares the last 30 % of the window with the first 70 % (and rejects drift); activation needs a named operator. Test fixtures, firmware simulation, stale or missing data never qualify.</p>
          </Card>
          <Card title="Candidates" icon={FlaskConical} sub={`${d.candidates.length} recorded · rejected candidates are kept with their reasons`}>
            {!d.candidates.length ? <Empty>No candidate has been captured from this motor. Run the motor steadily (when powered testing is allowed), start collecting, then capture.</Empty> : (
              <ul className="tq-dg-ev">{d.candidates.map((c) => (
                <li key={c.id}><details>
                  <summary><Pill tone={CAND_TONE[c.state] || 'info'}>{lower(c.state)}</Pill> <span><strong>{c.id}</strong>{c.version ? ` · version ${c.version}` : ''} · {c.device_id || 'no device'} · by {c.created_by}</span></summary>
                  <div className="tq-dg-ev-body">
                    <ul className="tq-list tq-small">{c.eligibility.checks.map((k) => <li key={k.id}>{k.passed ? <CheckCircle2 size={12} className="tq-ok-ic" /> : <XCircle size={12} className="tq-crit-ic" />} <strong>{k.id} {k.name}:</strong> {k.detail}</li>)}</ul>
                    {c.validation && <p className="tq-small">Held-out validation by {c.validation.by}: {c.validation.detail}.</p>}
                    {c.rejected_because && <p className="tq-small tq-muted">Rejected because: {c.rejected_because.join('; ')}.</p>}
                    {ctl && <span className="tq-row">
                      {c.state === 'CANDIDATE_PREPARED' && <button type="button" className="tq-btn tq-btn-sm" disabled={!!busy} onClick={() => act(c.id, () => api.attPhysicalAttest(c.id, {}))}>Evaluate on held-out data</button>}
                      {c.state === 'VALIDATED' && (
                        confirmActivate === c.id ? (
                          <>
                            <button type="button" className="tq-btn tq-btn-sm tq-primary" disabled={!!busy} onClick={() => { setConfirmActivate(null); act(c.id, () => api.attPhysicalActivate(c.version, 'activated from Continuous Intelligence')); }}>Confirm activate</button>
                            <button type="button" className="tq-btn tq-btn-sm" disabled={!!busy} onClick={() => setConfirmActivate(null)}>Cancel</button>
                          </>
                        ) : (
                          <button type="button" className="tq-btn tq-btn-sm tq-primary" disabled={!!busy} onClick={() => setConfirmActivate(c.id)}>Activate</button>
                        )
                      )}
                      {['CANDIDATE_PREPARED', 'VALIDATED'].includes(c.state) && <button type="button" className="tq-btn tq-btn-sm" disabled={!!busy} onClick={() => act(c.id, () => api.attPhysicalReject(c.id, { reason: 'rejected by the operator' }))}>Reject</button>}
                      {c.state === 'ACTIVE' && <button type="button" className="tq-btn tq-btn-sm" disabled={!!busy} onClick={() => act(c.id, () => api.attPhysicalRevoke(c.id, { reason: 'revoked by the operator' }))}>Revoke</button>}
                    </span>}
                  </div></details></li>))}</ul>)}
          </Card>
        </>)}
      </div>
    </>
  );
}
