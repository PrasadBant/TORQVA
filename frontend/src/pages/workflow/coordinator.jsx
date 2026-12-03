// Diagnostic Workflow (Page 1): the diagnostic coordinator. It answers "what is happening with the motor overall, what evidence is available, and
// what should I investigate next?" from GET /diagnostics/overview, which aggregates the shared measurements, the incident registry and the
// specialist pages' existing results. Nothing on this page operates the motor: Analyze Now and historical diagnosis are passive. The existing
// diagnostic test workflow (which can drive the motor) is kept, separately, in "Active diagnostic tests" at the bottom.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AcousticLevelsNote from '../../shared/AcousticLevelsNote.jsx';
import EdgeEvidence from '../../shared/EdgeEvidence.jsx';
import {
  Activity, AlertTriangle, ArrowRight, Brain, CheckCircle2, ChevronRight, Clock, Download, FileText, FlaskConical, History, LineChart, ListChecks,
  Loader2, Microscope, PlayCircle, RefreshCw, Search, ShieldCheck, Stethoscope, TestTube2, Workflow, Wrench, XCircle,
} from 'lucide-react';
import { api, ApiError } from '../../shared/api.js';
import { Card, Empty, ErrorBox, PageHead, Pill, TabPanel, Tabs, canControl, fmt, title } from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { DiagnosticTimeline } from '../../shared/viz/charts.jsx';
import {
  AdvancedDisclosure,
  ConclusionBanner,
  TermHelp,
  ChartGuide,
  RelatedPagesBar,
  useAnalysisContext,
} from '../../shared/IntelligenceWorkspace.jsx';
import { WorkflowPage } from './workflow.jsx';

const LIFE_ICON = { collect: Activity, detect: Microscope, predict: LineChart, investigate: TestTube2, recommend: ListChecks, intervene: Wrench, verify: ShieldCheck, learn: Brain };
const LIFE_TEXT = { active: 'active', available: 'available', limited: 'limited', waiting: 'waiting', not_started: 'not started', complete: 'complete' };
const READY_TONE = {
  ANALYSIS_AVAILABLE: 'ok', REFERENCE_VALIDATED: 'ok', COLLECTING_DATA: 'info', LEARNING_CANDIDATE: 'info', LIMITED: 'warn', INSUFFICIENT_EVIDENCE: 'wait',
  REFERENCE_UNAVAILABLE: 'wait', MODEL_VALIDATION_REQUIRED: 'warn', WAITING_FOR_TELEMETRY: 'off',
};
const READY_TEXT = {
  ANALYSIS_AVAILABLE: 'Analysis available', REFERENCE_VALIDATED: 'Reference validated', COLLECTING_DATA: 'Collecting data', LEARNING_CANDIDATE: 'Learning candidate reference',
  LIMITED: 'Limited by missing measurements', INSUFFICIENT_EVIDENCE: 'Insufficient evidence', REFERENCE_UNAVAILABLE: 'Reference unavailable',
  MODEL_VALIDATION_REQUIRED: 'Model validation required', WAITING_FOR_TELEMETRY: 'Waiting for telemetry',
};
const STATE_TONE = { DETECTED: 'crit', UNDER_INVESTIGATION: 'warn', RECOMMENDATION_AVAILABLE: 'info', ACTION_RECORDED: 'info', RECOVERY_MONITORING: 'wait', RECOVERED: 'ok', UNRESOLVED: 'crit', INCONCLUSIVE: 'warn' };
const LIFECYCLE = ['DETECTED', 'UNDER_INVESTIGATION', 'RECOMMENDATION_AVAILABLE', 'ACTION_RECORDED', 'RECOVERY_MONITORING', 'RECOVERED', 'UNRESOLVED', 'INCONCLUSIVE'];
const SRC_TONE = { MEASURED: 'ok', DERIVED: 'info', ESTIMATED: 'warn', COMMANDED: 'wait', SIMULATED: 'sim', STALE: 'warn', UNAVAILABLE: 'off', PREDICTED: 'info' };
const EVENT_GROUP = {
  detected: 'detection', observed_again: 'detection', condition_not_observed: 'detection', evidence_updated: 'evidence', state_changed: 'lifecycle', linked: 'lifecycle',
  reopened: 'lifecycle', closed: 'lifecycle', operator_observation: 'operator', operator_decision: 'operator', operator_intervention: 'operator', telemetry_lost: 'telemetry',
};
const GROUPS = [['all', 'All'], ['detection', 'Detection'], ['evidence', 'Evidence'], ['lifecycle', 'Lifecycle'], ['operator', 'Operator'], ['telemetry', 'Telemetry']];
const PAGE_NAME = { live: 'Live Monitor', diagnostics: 'Anomaly Detection', predictions: 'Failure Prediction', interventions: 'Action Recommendations', tests: 'Diagnostic Investigation',
  recovery: 'Recovery Verification', learning: 'Continuous Intelligence', evaluation: 'Performance Evaluation', device: 'Hardware Manager', scenario: 'Scenario Studio' };
const MIN_GAP_MS = 2000;
const bannerTone = (t) => (t === 'ok' || t === 'warn' || t === 'crit' || t === 'info' ? t : t === 'wait' ? 'info' : 'neutral');

const errText = (e) => (e instanceof ApiError ? e.message : String(e?.message || e));
const clock = (ts) => (ts ? new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—');
const day = (ts) => (ts ? new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—');
export function ago(ts, now = Date.now() / 1000) {
  if (!ts) return 'never';
  const s = Math.max(0, Math.round(now - ts));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
const lower = (s) => title(s).toLowerCase();
const reveal = (id) => { try { document.getElementById(id)?.scrollIntoView?.({ behavior: 'smooth', block: 'start' }); } catch { /* not supported */ } };

function Src({ kind }) {
  if (!kind) return null;
  return <span className={`tq-dg-src tone-${SRC_TONE[kind] || 'info'}`} title={`Source: ${kind.toLowerCase()}`}>{kind.toLowerCase()}</span>;
}

/** Re-runs `fn` when `tick` changes, at most every MIN_GAP_MS; no timer of its own while `tick` is still. */
function useThrottledOn(tick, fn) {
  const last = useRef(0);
  useEffect(() => {
    if (tick === undefined) return undefined;
    const id = setTimeout(() => { last.current = Date.now(); fn(); }, Math.max(0, MIN_GAP_MS - (Date.now() - last.current)));
    return () => clearTimeout(id);
  }, [tick, fn]);
}

export function DiagnosticWorkflowPage({ mode = 'SIMULATION', d, role, stale, go, stream }) {
  const physical = mode === 'PHYSICAL';
  const cp = useCopilot();
  const [ctx, setCtx] = useAnalysisContext(mode);
  const [viewTab, setViewTab] = useState('overview');
  const [ov, setOv] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [assess, setAssess] = useState(null);
  const [sel, setSel] = useState(null);
  const [incident, setIncident] = useState(null);
  const [timeline, setTimeline] = useState([]);
  const [focusEv, setFocusEv] = useState(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const load = useCallback(async () => {
    try {
      const o = await api.dgOverview(mode);
      if (!o || typeof o !== 'object' || !o.condition || !Array.isArray(o.readiness)) throw new Error('The backend answered without a diagnostic overview (is it older than this page?)');
      if (alive.current) { setOv(o); setErr(null); }
    } catch (e) { if (alive.current) setErr(e); }
  }, [mode]);
  useEffect(() => { setOv(null); setSel(null); setIncident(null); setAssess(null); load(); }, [mode, load]);
  // Live mode: refresh when the shared device stream (physical) or the simulation clock (simulation) moves. No extra connection is opened.
  const tick = physical ? stream?.snap?.last_rx_unix ?? stream?.snap?.connection : d?.status?.t;
  useThrottledOn(tick, load);
  useEffect(() => { const id = setInterval(load, 10000); return () => clearInterval(id); }, [load]);     // also catches a link that went quiet

  const incidents = ov?.incidents || [];
  const openInc = useMemo(() => incidents.filter((i) => i.open), [incidents]);
  const ctxIncMatch = ctx?.incidentId && incidents.some((i) => i.id === ctx.incidentId) ? ctx.incidentId : null;
  const selected = sel && incidents.some((i) => i.id === sel) ? sel : (ctxIncMatch || openInc[0]?.id || null);
  const stamp = incidents.find((i) => i.id === selected)?.updated_at;

  const selectIncident = useCallback((id) => {
    setSel(id);
    if (id && ctx?.incidentId !== id) setCtx({ incidentId: id, sourcePage: 'workflow' });
  }, [mode, ctx?.incidentId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (selected && !ctx?.incidentId) {
      setCtx({ incidentId: selected, sourcePage: 'workflow' });
    }
  }, [mode, selected, ctx?.incidentId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!selected) { setIncident(null); return; }
    let ok = true;
    api.dgIncident(mode, selected).then((x) => ok && setIncident(x?.id ? { evidence: [], events: [], notes: [], ...x } : null)).catch(() => ok && setIncident(null));
    cp?.setFocus?.((f) => (f.incident === selected ? f : { incident: selected, evidence: null, selection: null }));
    return () => { ok = false; };
  }, [mode, selected, stamp]); // eslint-disable-line react-hooks/exhaustive-deps
  const tlStamp = incidents.map((i) => i.updated_at).join(',');
  useEffect(() => { let ok = true; api.dgTimeline(mode).then((x) => ok && setTimeline(x)).catch(() => {}); return () => { ok = false; }; }, [mode, tlStamp]);

  const analyze = async () => {
    if (busy) return;
    setBusy('analyze'); setErr(null);
    try { const r = await api.dgAnalyze(mode); if (alive.current) { setAssess(r.assessment); if (r.overview?.condition) setOv(r.overview); } } catch (e) { if (alive.current) setErr(e); }
    finally { if (alive.current) setBusy(null); }
  };
  const act = (a) => {
    if (!a) return;
    if (a.type === 'navigate') go?.(a.page);
    else if (a.type === 'analyze') analyze();
    else if (a.type === 'history') { setViewTab('overview'); setTimeout(() => reveal('dg-history'), 30); }
    else if (a.type === 'incident') { setViewTab('overview'); selectIncident(a.id); setTimeout(() => reveal('dg-incident'), 30); }
  };
  const openEvidence = (iid, eid) => { setViewTab('overview'); selectIncident(iid); setFocusEv(eid); setTimeout(() => reveal('dg-incident'), 30); };

  const readyList = ov?.readiness || [];
  const availStages = readyList.filter((r) => ['ANALYSIS_AVAILABLE', 'REFERENCE_VALIDATED'].includes(r.state)).length;
  const measVals = Object.values(ov?.measurements?.values || {});
  const measuredCount = measVals.filter((m) => m && m.value != null && m.source !== 'UNAVAILABLE').length;
  const measRows = measVals.filter((m) => m && m.key);
  const primaryStep = ov?.next_steps?.[0] || null;
  const sit = ov?.situation || {};
  const conclActionLabel = primaryStep?.action?.type === 'navigate'
    ? `Open ${PAGE_NAME[primaryStep.action.page] || primaryStep.action.page}`
    : selected
      ? `Inspect ${selected}`
      : (primaryStep ? primaryStep.label : undefined);
  const handleConclAction = primaryStep?.action?.type === 'navigate'
    ? () => act(primaryStep.action)
    : selected
      ? () => reveal('dg-incident')
      : (primaryStep ? () => act(primaryStep.action) : undefined);

  return (
    <>
      <PageHead title="Diagnostic Workflow" sub="Overall motor condition, top findings, readiness, and recommended next actions."
        right={<span className="tq-dg-head-actions">
          <button type="button" className="tq-btn" onClick={() => {
            setViewTab('overview');
            setTimeout(() => {
              const el = document.querySelector('[data-testid="dg-history-disclosure"]');
              if (el) el.open = true;
              reveal('dg-history');
            }, 30);
          }} data-testid="dg-history-btn"><History size={14} aria-hidden="true" />History</button>
          <button type="button" className="tq-btn tq-primary" onClick={analyze} disabled={!!busy} data-testid="dg-analyze" aria-describedby="dg-analyze-note">
            {busy === 'analyze' ? <Loader2 size={14} className="tq-spin" aria-hidden="true" /> : <Stethoscope size={14} aria-hidden="true" />}{busy === 'analyze' ? 'Analyzing…' : 'Analyze now'}</button>
          <span id="dg-analyze-note" className="tq-sr">Analyze now is passive: it reads the current evidence and never operates the motor.</span></span>} />
      <div className="tq-dg" data-testid="dg-page" data-mode={mode}>
        <Tabs
          label="Diagnostic Workflow workspace views"
          idBase="dg-view"
          value={viewTab}
          onChange={setViewTab}
          tabs={[
            { key: 'overview', label: 'Overview', icon: Stethoscope },
            { key: 'run_test', label: 'Run active test', icon: FlaskConical },
          ]}
        />

        {viewTab === 'overview' && (
          <TabPanel tab="overview" idBase="dg-view">
            <div className="tq-dg">
              <ErrorBox error={err} />
              {!ov && !err ? <Overview loading /> : ov && (<>
                <ConclusionBanner
                  tone={bannerTone(ov.condition?.tone)}
                  headline={ov.condition?.label || 'Diagnostic overview'}
                  what={<span data-testid="dg-what">{sit.what || ov.condition?.explanation || 'Monitoring active telemetry.'}</span>}
                  why={sit.why || ov.condition?.explanation || 'Aggregating live telemetry, incidents, and specialist readiness.'}
                  reliability={`${physical ? 'Physical device telemetry (HW only, never simulated)' : 'Simulation telemetry (simulated signals only, not hardware evidence)'} · ${availStages} of ${readyList.length} stages available · ${measuredCount} live channel(s) reporting`}
                  next={sit.next || primaryStep?.label || 'Review important findings and recommended steps below.'}
                  actionLabel={conclActionLabel}
                  onAction={handleConclAction}
                  extra={(
                    <span className="tq-row">
                      <TermHelp term="operating_regime" label="Regime" />
                      <TermHelp term="reference_calibration" label="Reference" />
                      <AskCopilot selection={{ kind: 'situation', label: 'Current situation', headline: sit.what, summary: sit.why }} question="Explain the current situation in plain language" testid="dg-ask-situation" />
                    </span>
                  )}
                  testId="dg-conclusion"
                />
                {physical && <AcousticLevelsNote mode="PHYSICAL" context="workflow" />}
                <EdgeEvidence mode={mode} variant="chip" framing="workflow" />
                <Overview ov={ov} physical={physical} measuredCount={measuredCount} primaryStep={primaryStep} />
                {assess && <AssessmentResult a={assess} onClose={() => setAssess(null)} />}
                <div className="tq-dg-split">
                  <Findings items={ov.findings} go={go} onIncident={(id) => act({ type: 'incident', id })} />
                  <NextSteps steps={ov.next_steps} act={act} busy={busy} />
                </div>
                <IncidentWorkspace mode={mode} role={role} open={openInc} all={incidents} selected={selected} setSel={selectIncident} incident={incident} setIncident={setIncident}
                  go={go} focusEv={focusEv} onChanged={load} />
                <AdvancedDisclosure
                  title="Historical sessions & incident archive"
                  summary={`${incidents.length} incident(s) archived · historical session analysis`}
                  testId="dg-history-disclosure"
                >
                  <HistorySection mode={mode} incidents={incidents} onSelect={(id) => { selectIncident(id); reveal('dg-incident'); }}
                    ctxSessionId={ctx?.sessionId} onSessionChange={(nextSid) => { if (ctx?.sessionId !== (nextSid || null)) setCtx({ sessionId: nextSid || null, sourcePage: 'workflow' }); }} />
                </AdvancedDisclosure>
                <AdvancedDisclosure
                  title="Technical workflow stages, live measurements & provenance"
                  summary={`${measRows.length} signal(s) · ${(ov.lifecycle || []).length} workflow stages`}
                  testId="dg-tech"
                >
                  <TechnicalProvenance ov={ov} physical={physical} />
                  <Lifecycle steps={ov.lifecycle} go={go} />
                  <IntelligenceSummary learning={ov.learning} evaluation={ov.evaluation} go={go} />
                </AdvancedDisclosure>
                <AdvancedDisclosure
                  title="Diagnostic event timeline & audit log"
                  summary={`${timeline.length} recorded event(s)`}
                  testId="dg-timeline-disclosure"
                >
                  <Timeline events={timeline} onOpen={openEvidence} />
                </AdvancedDisclosure>
                <RelatedPagesBar
                  mode={mode}
                  currentRoute="workflow"
                  go={go}
                  maxLinks={2}
                  links={[
                    { route: 'diagnostics', label: 'Anomaly Detection', primary: true },
                    { route: 'predictions', label: 'Failure Prediction' },
                  ]}
                />
              </>)}
            </div>
          </TabPanel>
        )}

        {viewTab === 'run_test' && (
          <TabPanel tab="run_test" idBase="dg-view">
            <ActiveTests mode={mode} d={d} role={role} stale={stale} go={go} physical={physical} />
          </TabPanel>
        )}
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ Section 2: overview indicators */
function Overview({ ov, loading, physical, measuredCount = 0, primaryStep = null }) {
  if (loading) return <div className="tq-dg-strip is-loading" aria-busy="true" data-testid="dg-strip">{[0, 1, 2, 3].map((i) => <div key={i} className="tq-dg-tile tq-skel" />)}</div>;
  const ready = ov.readiness || [];
  const avail = ready.filter((r) => ['ANALYSIS_AVAILABLE', 'REFERENCE_VALIDATED'].includes(r.state)).length;
  const la = ov.last_assessment;
  const evCount = ov.situation?.evidence?.length || 0;
  return (
    <section className="tq-dg-strip" aria-label="Diagnostic overview" data-testid="dg-strip">
      <div className={`tq-dg-tile tone-${ov.condition.tone}`} data-testid="dg-condition" data-state={ov.condition.state}>
        <span className="tq-dg-tile-k">Condition</span>
        <strong className="tq-dg-tile-v">{ov.condition.label}</strong>
        <span className="tq-dg-tile-s">{physical ? 'Physical device telemetry' : 'Simulated telemetry'}</span>
      </div>
      <div className={`tq-dg-tile tone-${ov.active_incidents ? 'warn' : 'ok'}`} data-testid="dg-active">
        <span className="tq-dg-tile-k">Confidence &amp; active incidents</span>
        <strong className="tq-dg-tile-v tq-num">{ov.active_incidents}</strong>
        <span className="tq-dg-tile-s">
          {(ov.incidents || []).length} recorded · {evCount ? `${evCount} supporting check(s)` : `${measuredCount} live channel(s)`}
        </span>
      </div>
      <div className="tq-dg-tile" data-testid="dg-readiness">
        <span className="tq-dg-tile-k">Readiness / Active checks</span>
        <strong className="tq-dg-tile-v"><span className="tq-num">{avail}</span><span className="tq-dg-of"> of {ready.length} available</span></strong>
        <span className="tq-dg-ready-bar" role="img" aria-label={ready.map((r) => `${r.label}: ${READY_TEXT[r.state] || lower(r.state)}`).join('; ')}>
          {ready.map((r) => <span key={r.key} className={`tone-${READY_TONE[r.state] || 'info'}`} title={`${r.label}: ${READY_TEXT[r.state] || lower(r.state)}`} />)}</span>
      </div>
      <div className="tq-dg-tile" data-testid="dg-last">
        <span className="tq-dg-tile-k">Recommended next action</span>
        <strong className={`tq-dg-tile-v ${primaryStep ? 'is-action' : ''}`}>{primaryStep ? primaryStep.label : (la ? ago(la.at) : 'Monitor telemetry')}</strong>
        <span className="tq-dg-tile-s">{la ? `Last assessment ${ago(la.at)} (${la.kind === 'historical' ? `session ${la.session}` : 'manual'})` : 'Passive monitoring active · Analyze now records a snapshot'}</span>
      </div>
    </section>
  );
}

function AssessmentResult({ a, onClose }) {
  return (
    <section className="tq-dg-assess" data-testid="dg-assessment" aria-label="Assessment result">
      <header><CheckCircle2 size={16} aria-hidden="true" /><strong>Assessment {a.id}</strong><span className="tq-muted tq-small">{clock(a.at)} · {a.requested_by}</span>
        <span className="tq-grow" /><button type="button" className="tq-cp-icon" onClick={onClose} aria-label="Dismiss assessment"><XCircle size={15} /></button></header>
      <ol className="tq-dg-stages">
        {(a.stages || []).map((s) => (
          <li key={s.stage} className={`is-${s.status}`}><span className="tq-dg-stage-dot" aria-hidden="true" /><strong>{s.stage}</strong>
            <span className="tq-muted tq-small">{s.detail}</span><span className="tq-num tq-muted tq-small">{Math.max(0, Math.round((s.finished_at - s.started_at) * 1000))} ms</span></li>))}
      </ol>
      {a.unavailable?.length > 0 && <p className="tq-small tq-muted">Not available in this assessment: {a.unavailable.join(', ')}.</p>}
    </section>
  );
}

/* ------------------------------------------------------------------ Section 3: technical measurements & provenance (in AdvancedDisclosure) */
function TechnicalProvenance({ ov, physical }) {
  const s = ov.situation || {};
  const vals = ov.measurements?.values || {};
  const rows = Object.values(vals).filter((m) => m && m.key);
  const rpmV = vals.rpm?.value;
  const vibV = vals.vib_rms?.value;
  const vibHz = vals.vib_dom_freq?.value;
  const vibO1 = vals.vib_o1?.value;
  const micV = vals.sound_dbfs?.value;
  const micHz = vals.sound_dom_freq?.value;
  const speedBand = typeof rpmV === 'number'
    ? (rpmV > 3000
      ? 'Overspeed (> 3000 rpm nominal envelope)'
      : rpmV > 2400
        ? 'Extended high speed (2400–3000 rpm extended, 0–3000 rpm nominal)'
        : rpmV >= 2000
          ? 'High speed (2000–2400 rpm regular, 0–3000 rpm nominal)'
          : rpmV >= 1000
            ? 'Medium speed (1000–2000 rpm regular, 0–3000 rpm nominal)'
            : rpmV > 0
              ? 'Low speed (< 1000 rpm regular, 0–3000 rpm nominal)'
              : 'Idle (0–2400 rpm regular / 0–3000 rpm nominal)')
    : null;
  const shWarnings = ov.measurements?.sensor_health?.warnings || [];
  const audioClip = Boolean(ov.measurements?.audio?.clipping || vals.sound_dbfs?.clipping);
  const vibOverruns = Number(ov.measurements?.vib?.overruns || vals.vib_rms?.overruns || 0);
  return (
    <div className="tq-ux-compact-band">
      {s.evidence?.length > 0 && (
        <div className="tq-dg-sit-ev">
          <span className="tq-dg-label">Supporting evidence</span>
          <ul>{s.evidence.map((e) => <li key={e}>{e}</li>)}</ul>
        </div>
      )}
      {physical && (shWarnings.length > 0 || audioClip || vibOverruns > 0) && (
        <div className="tq-an2-chips" data-testid="dg-sensor-health-chips">
          {shWarnings.map((w, idx) => (
            <span key={`${w.sensor || 'sh'}-${idx}`} className="tq-an2-chip is-missing">
              <Pill tone={w.severity === 'critical' ? 'crit' : 'warn'}>{w.label || w.sensor || 'Sensor'}</Pill> {w.message}
            </span>
          ))}
          {audioClip && <span className="tq-an2-chip is-missing"><Pill tone="warn">INMP441 clipped</Pill> Saturation detected</span>}
          {vibOverruns > 0 && <span className="tq-an2-chip is-missing"><Pill tone="warn">ADXL345 FIFO overrun</Pill> {vibOverruns} overrun(s)</span>}
        </div>
      )}
      {(speedBand || vibV != null || micV != null) && (
        <p className="tq-small tq-muted" data-testid="dg-sensor-context">
          {[
            speedBand,
            vibV != null ? `400 Hz ADXL345 FIFO: ${fmt(vibV, 4)} g${vibHz != null ? ` @ ${fmt(vibHz, 1)} Hz` : ''}${vibO1 != null ? ` · 1× ${fmt(vibO1, 4)} g` : ''}` : null,
            micV != null ? `INMP441 acoustic (uncalibrated): ${fmt(micV, 1)} dBFS${micHz != null ? ` @ ${fmt(micHz, 0)} Hz` : ''}` : null,
          ].filter(Boolean).join(' · ')}
        </p>
      )}
      {s.limitations?.length > 0 && <p className="tq-dg-limits"><AlertTriangle size={13} aria-hidden="true" /> {s.limitations.join(' · ')}</p>}
      {!rows.length ? <Empty>{ov.measurements?.reason || 'No measurements.'}</Empty> : (
        <div className="tq-table-wrap"><table className="tq-table tq-small tq-dg-meas" data-testid="dg-measurements"><caption className="tq-sr">Normalised measurements</caption>
          <thead><tr><th scope="col">Signal</th><th scope="col">Value</th><th scope="col">Source</th><th scope="col">Age</th><th scope="col">Method or reason</th></tr></thead>
          <tbody>{rows.map((m) => (
            <tr key={m.key} data-source={m.source}><th scope="row">{m.label}</th>
              <td className="tq-num">{m.value == null ? '—' : `${fmt(m.value, Math.abs(m.value) >= 100 ? 0 : Math.abs(m.value) >= 1 ? 2 : 3)} ${m.unit}`}{m.uncertainty?.value != null ? <span className="tq-muted"> ± {fmt(m.uncertainty.value, 3)}</span> : null}</td>
              <td><Src kind={m.source} /></td><td className="tq-num tq-muted">{m.age_s == null ? '—' : `${fmt(m.age_s, 1)} s`}</td>
              <td className="tq-muted">{m.reason || m.method || m.note || ''}{m.fallback && !m.fallback.available ? ` — no fallback: ${m.fallback.reason}` : ''}</td></tr>))}</tbody></table></div>)}
      {physical && ov.measurements?.firmware?.available && (
        <p className="tq-small tq-muted tq-mt">Device status frame: state {ov.measurements.firmware.state}{ov.measurements.firmware.reason ? ` (${ov.measurements.firmware.reason})` : ''} · drive {ov.measurements.firmware.drive || '—'} · firmware {ov.measurements.firmware.firmware || '—'}</p>)}
    </div>
  );
}

/* ------------------------------------------------------------------ Section 4: interactive lifecycle */
function Lifecycle({ steps = [], go }) {
  return (
    <section className="tq-card tq-dg-life" aria-labelledby="dg-life-h" data-testid="dg-lifecycle">
      <header className="tq-dg-life-head"><h3 id="dg-life-h">Diagnostic lifecycle</h3>
        <span className="tq-muted tq-small">Each stage shows its real state. Stages are independent: open any of them directly.</span></header>
      <ol className="tq-dg-life-row">
        {steps.map((s, i) => {
          const I = LIFE_ICON[s.key] || Workflow;
          return (
            <li key={s.key} className={`tq-dg-node is-${s.state}`} style={{ '--i': i }} data-stage={s.key} data-state={s.state}>
              <button type="button" onClick={() => go?.(s.page)} aria-label={`${s.label}: ${LIFE_TEXT[s.state] || s.state}. Open ${PAGE_NAME[s.page] || s.page}`} title={s.detail || ''}>
                <span className="tq-dg-node-ic" aria-hidden="true"><I size={16} /></span>
                <span className="tq-dg-node-l">{s.label}</span>
                <span className="tq-dg-node-s">{LIFE_TEXT[s.state] || s.state}</span>
              </button>
              <p className="tq-dg-node-d">{s.detail}</p>
            </li>);
        })}
      </ol>
    </section>
  );
}

/* ------------------------------------------------------------------ Page 7 and Page 8 summaries (owned and calculated there; shown here, never recalculated) */
function IntelligenceSummary({ learning: L, evaluation: E, go }) {
  if (!L && !E) return null;
  const al = L?.active_model;
  const cal = L?.calibration_readiness;
  const calLabel = typeof cal === 'string' ? title(cal) : (cal?.label || (cal?.state ? title(cal.state) : null));
  const calDetail = typeof cal === 'object' && cal !== null ? cal.detail : null;
  return (
    <Card title="Learning and evaluation" icon={Microscope} testid="dg-intel" sub="Summaries from Continuous Intelligence and Performance Evaluation.">
      <div className="tq-dg-intel">
        {L && (
          <article className="tq-dg-intelcard tone-info" data-testid="dg-intel-learning">
            <div className="tq-dg-intelbody">
              <span className="tq-dg-label">Continuous Intelligence · {L.scope === 'PHYSICAL' ? 'physical' : 'simulation research'}</span>
              <strong>{title(L.readiness)}{al ? ` · active ${al.id} (v${al.version})` : ' · no active model'}</strong>
              <p>{L.eligible_sessions} of {L.required_sessions} qualifying recordings{L.scope === 'PHYSICAL' ? ` · ${L.verified_physical_sessions} verified physical` : ''}
                {L.latest_candidate ? ` · latest candidate ${L.latest_candidate.id} ${title(L.latest_candidate.state).toLowerCase()}` : ''}
                {L.latest_activation ? ` · last ${title(L.latest_activation.event).toLowerCase()} ${ago(L.latest_activation.at)}` : ''}
                {L.drift ? ` · drift ${title(L.drift).toLowerCase()}` : ''}</p>
              {calLabel && (
                <p className="tq-small tq-muted" data-testid="dg-intel-calibration" aria-label={`Physical calibration readiness: ${calLabel}`}>
                  Calibration readiness: <strong>{calLabel}</strong>{calDetail ? ` — ${calDetail}` : ''}
                </p>
              )}
              <span className="tq-dg-find-act"><button type="button" className="tq-linkbtn" onClick={() => go?.('learning')} data-testid="dg-intel-learning-link">Continuous Intelligence<ChevronRight size={13} aria-hidden="true" /></button></span>
            </div>
          </article>)}
        {E && (
          <article className="tq-dg-intelcard tone-info" data-testid="dg-intel-eval">
            <div className="tq-dg-intelbody">
              <span className="tq-dg-label">Performance Evaluation</span>
              <strong>{E.status === 'NO_RUN' ? 'No benchmark run yet' : E.status === 'RUNNING' ? `Benchmark ${E.running} running` : `Latest run ${E.latest.id}`}</strong>
              <p>{E.latest?.headline || 'Physical accuracy is unavailable until verified physical recordings exist.'}</p>
              <span className="tq-dg-find-act"><button type="button" className="tq-linkbtn" onClick={() => go?.('evaluation')} data-testid="dg-intel-eval-link">Performance Evaluation<ChevronRight size={13} aria-hidden="true" /></button></span>
            </div>
          </article>)}
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------------ Sections 5 and 6: findings and next steps */
const FIND_ICON = { detection: Microscope, prediction: LineChart, investigation: TestTube2, recommendation: ListChecks, recovery: ShieldCheck };
function Findings({ items = [], go, onIncident }) {
  return (
    <Card title="Important findings" icon={Microscope} testid="dg-findings" sub="Concise summaries; each opens its authoritative page."
      right={<TermHelp term="root_cause" label="Root-cause ranking" />}>
      <div className="tq-dg-finds">
        {items.map((f) => {
          const I = FIND_ICON[f.key] || Microscope;
          return (
            <article key={f.key} className={`tq-dg-find tone-${f.tone}`} data-testid={`dg-find-${f.key}`}>
              <span className="tq-dg-find-ic" aria-hidden="true"><I size={15} /></span>
              <div className="tq-dg-find-body">
                <span className="tq-dg-label">{f.label} <Src kind={f.source} />{f.status && <span className="tq-dg-find-st">{String(f.status).toLowerCase()}</span>}</span>
                <strong>{f.headline}</strong>
                {f.detail && <p>{f.detail}</p>}
                <span className="tq-dg-find-act">
                  <button type="button" className="tq-linkbtn" onClick={() => go?.(f.page)}>{PAGE_NAME[f.page] || f.page}<ChevronRight size={13} aria-hidden="true" /></button>
                  {f.incident && <button type="button" className="tq-linkbtn" onClick={() => onIncident(f.incident)}>{f.incident}</button>}
                  <AskCopilot className="tq-linkbtn tq-cp-ask" label="Ask" incident={f.incident} selection={{ kind: 'finding', label: f.label, headline: f.headline, detail: f.detail, source: f.source, page: f.page }} />
                </span>
              </div>
            </article>);
        })}
      </div>
    </Card>
  );
}

const STEP_ICON = { navigate: ArrowRight, analyze: Stethoscope, history: History, incident: AlertTriangle };
function NextSteps({ steps = [], act, busy }) {
  return (
    <Card title="Recommended next steps" icon={ArrowRight} testid="dg-next" sub="Generated from the current evidence. None of them operates the motor.">
      {!steps.length ? <Empty>No step is suggested by the current evidence.</Empty> : (
        <ul className="tq-dg-steps">
          {steps.map((s) => {
            const I = STEP_ICON[s.action?.type] || ArrowRight;
            return (
              <li key={s.id}>
                <button type="button" className="tq-dg-step" onClick={() => act(s.action)} disabled={s.action?.type === 'analyze' && !!busy} data-testid={`dg-step-${s.id}`}>
                  <span className="tq-dg-step-ic" aria-hidden="true"><I size={15} /></span>
                  <span className="tq-dg-step-t"><strong>{s.label}</strong><span>{s.why}</span></span>
                  <span className="tq-dg-step-go">{s.action?.type === 'navigate' ? PAGE_NAME[s.action.page] || s.action.page : s.action?.type === 'analyze' ? 'Run' : 'Open'}<ChevronRight size={13} aria-hidden="true" /></span>
                </button>
              </li>);
          })}
        </ul>)}
    </Card>
  );
}

/* ------------------------------------------------------------------ Section 7: active incident workspace */
function IncidentWorkspace({ mode, role, open, all, selected, setSel, incident, setIncident, go, focusEv, onChanged }) {
  const ctl = canControl(role);
  const [note, setNote] = useState({ kind: 'observation', text: '' });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [reason, setReason] = useState('');
  const pick = open.length ? open : all.slice(0, 6);
  const submit = async (fn) => {
    setBusy(true); setErr(null);
    try { const x = await fn(); if (x?.id) setIncident({ evidence: [], events: [], notes: [], ...x }); onChanged?.(); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  const exportJson = () => {
    if (!incident) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(incident, null, 2)], { type: 'application/json' }));
    const a = document.createElement('a'); a.href = url; a.download = `${incident.id}.json`; a.click(); setTimeout(() => URL.revokeObjectURL(url), 5000);
  };
  const stageIdx = incident ? LIFECYCLE.indexOf(incident.state) : -1;
  return (
    <Card title="Active incident workspace" icon={AlertTriangle} id="dg-incident" testid="dg-incident"
      sub={open.length ? `${open.length} open incident${open.length === 1 ? '' : 's'} · one incident id is used across every page` : 'No open incident. Recent incidents are listed for review.'}>
      {!pick.length ? <Empty>No incident has been recorded in {mode.toLowerCase()} mode. Rule checks run about once a second while telemetry is live.</Empty> : (
        <div className="tq-dg-inc">
          <ul className="tq-dg-inc-list" role="listbox" aria-label="Incidents">
            {pick.map((i) => (
              <li key={i.id} role="option" aria-selected={i.id === selected}>
                <button type="button" className={`tq-dg-inc-item ${i.id === selected ? 'is-on' : ''}`} onClick={() => setSel(i.id)} data-testid={`dg-inc-${i.id}`}>
                  <span className={`tq-dg-sev tone-${i.severity}`} aria-hidden="true" />
                  <span className="tq-dg-inc-t"><strong>{i.title}</strong><span className="tq-num">{i.id} · {ago(i.updated_at)}</span></span>
                  <Pill tone={STATE_TONE[i.state] || 'info'}>{lower(i.state)}</Pill>
                </button></li>))}
          </ul>
          {!incident ? <Empty loading>Loading the incident…</Empty> : (
            <div className="tq-dg-inc-detail" data-testid="dg-inc-detail" data-incident={incident.id}>
              <header className="tq-dg-inc-head">
                <div><h4>{incident.title}</h4>
                  <p className="tq-muted tq-small tq-num">{incident.id} · opened {day(incident.opened_at)} · updated {ago(incident.updated_at)}{incident.device_id ? ` · ${incident.device_id}` : ''}{incident.session ? ` · session ${incident.session}` : ''}</p></div>
                <span className="tq-row"><Pill tone={STATE_TONE[incident.state] || 'info'}>{lower(incident.state)}</Pill>
                  {incident.condition_active ? <Pill tone={incident.severity === 'crit' ? 'crit' : 'warn'}>observed now</Pill> : <Pill tone="off">not observed now</Pill>}
                  {!incident.open && <Pill tone="off">closed</Pill>}</span>
              </header>
              <p className="tq-dg-inc-sum">{incident.summary}</p>
              <ol className="tq-dg-inc-track" aria-label="Lifecycle position (informational)">
                {LIFECYCLE.slice(0, 6).map((s, i) => <li key={s} className={i < stageIdx ? 'is-past' : i === stageIdx ? 'is-now' : ''}>{lower(s)}</li>)}
                {['UNRESOLVED', 'INCONCLUSIVE'].includes(incident.state) && <li className="is-now">{lower(incident.state)}</li>}
              </ol>
              <div className="tq-dg-inc-grid">
                <section aria-labelledby="dg-ev-h"><h5 id="dg-ev-h" className="tq-dg-label">Linked evidence ({incident.evidence.length})</h5>
                  <ul className="tq-dg-ev">{[...incident.evidence].reverse().map((e) => (
                    <li key={e.id} className={focusEv === e.id ? 'is-focus' : ''}>
                      <details open={focusEv === e.id}>
                        <summary><Src kind={e.source} /> <span>{e.summary}</span> <span className="tq-muted tq-small tq-num">{clock(e.at)}</span></summary>
                        <div className="tq-dg-ev-body">
                          {e.rule && <p className="tq-small"><span className="tq-muted">Rule </span>{e.rule}</p>}
                          <pre className="tq-dg-json">{JSON.stringify(e.data ?? {}, null, 1)}</pre>
                          <AskCopilot incident={incident.id} evidence={e.id} label="Ask Copilot about this evidence" />
                        </div>
                      </details></li>))}</ul></section>
                <section aria-labelledby="dg-notes-h"><h5 id="dg-notes-h" className="tq-dg-label">Operator decisions and notes ({incident.notes.length})</h5>
                  {incident.notes.length ? <ul className="tq-dg-notes">{[...incident.notes].reverse().map((n) => <li key={n.id}><Pill tone={n.kind === 'intervention' ? 'info' : 'off'}>{n.kind}</Pill> {n.text} <span className="tq-muted tq-small">— {n.by}, {ago(n.at)}</span></li>)}</ul>
                    : <p className="tq-muted tq-small">No decision recorded.</p>}
                  {ctl ? (
                    <form className="tq-dg-note-form" onSubmit={(e) => { e.preventDefault(); if (note.text.trim()) submit(() => api.dgNote(mode, incident.id, note.kind, note.text)).then(() => setNote({ kind: note.kind, text: '' })); }}>
                      <select value={note.kind} onChange={(e) => setNote({ ...note, kind: e.target.value })} aria-label="Note type">
                        <option value="observation">Observation</option><option value="decision">Decision</option><option value="intervention">Intervention performed</option></select>
                      <input value={note.text} onChange={(e) => setNote({ ...note, text: e.target.value })} maxLength={2000} placeholder="Record what you observed, decided or did" aria-label="Note text" />
                      <button type="submit" className="tq-btn" disabled={busy || !note.text.trim()}>Record</button>
                    </form>) : <p className="tq-muted tq-small">Recording decisions needs the operator or admin role.</p>}
                  {err && <p className="tq-callout crit tq-small" role="alert">{err}</p>}
                </section>
              </div>
              <footer className="tq-dg-inc-foot">
                <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('tests')}><TestTube2 size={13} aria-hidden="true" />Investigate</button>
                <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('interventions')}><ListChecks size={13} aria-hidden="true" />Corrective options</button>
                <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('recovery')}><ShieldCheck size={13} aria-hidden="true" />Recovery</button>
                <AskCopilot incident={incident.id} label="Ask Copilot" testid="dg-ask-incident" />
                <span className="tq-grow" />
                <button type="button" className="tq-btn tq-btn-sm" onClick={exportJson} data-testid="dg-export"><Download size={13} aria-hidden="true" />Export record</button>
                {incident.session && mode === 'PHYSICAL' && <button type="button" className="tq-btn tq-btn-sm" onClick={() => api.openSessionReport(incident.session).catch((e) => setErr(errText(e)))}><FileText size={13} aria-hidden="true" />Session report</button>}
                {ctl && (incident.open
                  ? <span className="tq-dg-close"><input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason to close" aria-label="Reason to close the incident" maxLength={500} />
                    <button type="button" className="tq-btn tq-btn-sm" disabled={busy || !reason.trim()} onClick={() => submit(() => api.dgClose(mode, incident.id, reason)).then(() => setReason(''))}>Close</button></span>
                  : <button type="button" className="tq-btn tq-btn-sm" disabled={busy} onClick={() => submit(() => api.dgReopen(mode, incident.id, 'reopened from the Diagnostic Workflow'))}>Reopen</button>)}
              </footer>
            </div>)}
        </div>)}
    </Card>
  );
}

/* ------------------------------------------------------------------ Section 8: timeline */
function Timeline({ events = [], onOpen }) {
  const cp = useCopilot();
  const [group, setGroup] = useState('all');
  const [open, setOpen] = useState(null);
  const [n, setN] = useState(12);
  const shown = events.filter((e) => group === 'all' || (EVENT_GROUP[e.kind] || 'lifecycle') === group);
  const counts = Object.fromEntries(GROUPS.map(([g]) => [g, g === 'all' ? events.length : events.filter((e) => (EVENT_GROUP[e.kind] || 'lifecycle') === g).length]));
  return (
    <Card title="Diagnostic timeline" icon={Clock} testid="dg-timeline" sub="Recorded events with their timestamps and evidence references.">
      <div className="tq-seg tq-dg-filter" role="group" aria-label="Filter events">
        {GROUPS.map(([g, l]) => <button key={g} type="button" className="tq-btn" aria-pressed={group === g} onClick={() => { setGroup(g); setN(12); }} disabled={!counts[g] && g !== 'all'}>{l} <span className="tq-num tq-muted">{counts[g]}</span></button>)}
      </div>
      {shown.length > 1 && <details className="tq-dg-tl-chart"><summary>Explore timeline chart</summary>
        <DiagnosticTimeline title="Incident event sequence" description="Actual incident-registry timestamps; vertical position separates overlapping events and is not a measurement."
          events={shown.map((e, i) => ({ ...e, t: e.at, label: e.summary, lane: i % 3 }))}
          onSelect={(e) => { if (e.evidence_ref) onOpen(e.incident, e.evidence_ref); }}
          askCopilot={(selection) => cp?.ask?.({ incident: selection?.incident, evidence: selection?.evidence_ref, selection }, 'Explain the selected timeline evidence')} />
        <ChartGuide
          shows="Chronological sequence of recorded detection, evidence, lifecycle, and operator events."
          howToRead="Hover or click any event marker to inspect its timestamp and jump directly to linked evidence."
          reading={`${shown.length} event(s) shown in the active filter (${group}).`}
          limitations="Vertical lanes only separate overlapping timestamps and do not encode severity or signal magnitude."
          onExplain={cp ? () => cp.ask({ selection: { kind: 'timeline_chart', label: 'Diagnostic timeline', summary: `${shown.length} recorded events` } }, 'Explain the diagnostic event timeline.') : undefined}
        />
      </details>}
      {!shown.length ? <Empty>No event recorded{group !== 'all' ? ' in this group' : ''}.</Empty> : (
        <ol className="tq-dg-tl" data-testid="dg-tl">
          {shown.slice(0, n).map((e) => (
            <li key={e.id} className={`g-${EVENT_GROUP[e.kind] || 'lifecycle'} ${open === e.id ? 'is-open' : ''}`}>
              <span className="tq-dg-tl-dot" aria-hidden="true" />
              <button type="button" className="tq-dg-tl-row" aria-expanded={open === e.id} onClick={() => setOpen(open === e.id ? null : e.id)}>
                <span className="tq-num tq-dg-tl-time">{clock(e.at)}</span>
                <span className="tq-dg-tl-text"><strong>{e.summary}</strong><span className="tq-muted tq-small">{e.incident} · {lower(e.kind)}{e.by ? ` · ${e.by}` : ''}</span></span>
              </button>
              {open === e.id && (
                <div className="tq-dg-tl-more">
                  <span className="tq-small tq-muted">{day(e.at)} · {e.incident_title}</span>
                  {e.evidence_ref && <button type="button" className="tq-linkbtn" onClick={() => onOpen(e.incident, e.evidence_ref)}>Open evidence {e.evidence_ref.split('-').pop()}</button>}
                  <AskCopilot className="tq-linkbtn tq-cp-ask" label="Ask Copilot" incident={e.incident} evidence={e.evidence_ref?.includes('-EV') ? e.evidence_ref : undefined}
                    selection={!e.evidence_ref?.includes('-EV') ? { kind: 'timeline_event', label: lower(e.kind), summary: e.summary, at: e.at } : undefined} />
                </div>)}
            </li>))}
        </ol>)}
      {shown.length > n && <button type="button" className="tq-btn tq-btn-sm tq-mt" onClick={() => setN(n + 20)}>Show {Math.min(20, shown.length - n)} more</button>}
    </Card>
  );
}

/* ------------------------------------------------------------------ Section 9: incidents, history and reports */
function HistorySection({ mode, incidents, onSelect, ctxSessionId, onSessionChange }) {
  const [q, setQ] = useState('');
  const [state, setState] = useState('');
  const [rows, setRows] = useState(null);
  const [sessions, setSessions] = useState(null);
  const [sid, setSid] = useState('');
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  useEffect(() => { let ok = true; const id = setTimeout(() => api.dgIncidents(mode, { q, state }).then((x) => ok && setRows(x)).catch(() => ok && setRows([])), 200); return () => { ok = false; clearTimeout(id); }; }, [mode, q, state, incidents.length]);
  useEffect(() => {
    let ok = true;
    api.dgSessions(mode).then((x) => {
      if (!ok) return;
      setSessions(x);
      if (ctxSessionId && Array.isArray(x) && x.some((s) => s.id === ctxSessionId)) {
        setSid((prev) => prev || ctxSessionId);
      }
    }).catch((e) => ok && (setSessions([]), setErr(errText(e))));
    return () => { ok = false; };
  }, [mode]); // eslint-disable-line react-hooks/exhaustive-deps
  const dist = useMemo(() => { const c = {}; (rows || []).forEach((r) => { c[r.state] = (c[r.state] || 0) + 1; }); return LIFECYCLE.filter((s) => c[s]).map((s) => [s, c[s]]); }, [rows]);
  const total = dist.reduce((a, [, v]) => a + v, 0);
  const run = async () => {
    if (!sid) return;
    onSessionChange?.(sid);
    setBusy(true); setErr(null);
    try { setRes(await api.dgAnalyzeSession(mode, sid)); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <Card title="Incidents, history and reports" icon={History} id="dg-history" testid="dg-history">
      <div className="tq-dg-hist">
        <section aria-labelledby="dg-incs-h">
          <h4 id="dg-incs-h" className="tq-dg-label">Incident history</h4>
          {total > 0 && (
            <div className="tq-dg-dist" role="img" aria-label={`Incident outcomes: ${dist.map(([s, v]) => `${lower(s)} ${v}`).join(', ')}`} data-testid="dg-dist">
              {dist.map(([s, v]) => <span key={s} className={`tone-${STATE_TONE[s] || 'info'}`} style={{ flexGrow: v }} title={`${lower(s)}: ${v}`} />)}
            </div>)}
          {total > 0 && <p className="tq-dg-dist-legend">{dist.map(([s, v]) => <span key={s}><i className={`tone-${STATE_TONE[s] || 'info'}`} aria-hidden="true" />{lower(s)} <span className="tq-num">{v}</span></span>)}</p>}
          <div className="tq-dg-search">
            <label className="tq-dg-q"><Search size={13} aria-hidden="true" /><input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search id, title or summary" aria-label="Search incidents" /></label>
            <select value={state} onChange={(e) => setState(e.target.value)} aria-label="Filter by state"><option value="">Every state</option>{LIFECYCLE.map((s) => <option key={s} value={s}>{lower(s)}</option>)}</select>
          </div>
          {rows == null ? <Empty loading>Loading…</Empty> : !rows.length ? <Empty>No incident matches.</Empty> : (
            <div className="tq-table-wrap tq-dg-inctable"><table className="tq-table tq-small" data-testid="dg-inc-table"><caption className="tq-sr">Incidents</caption>
              <thead><tr><th scope="col">Incident</th><th scope="col">State</th><th scope="col">Opened</th><th scope="col">Evidence</th></tr></thead>
              <tbody>{rows.map((r) => (
                <tr key={r.id}><th scope="row"><button type="button" className="tq-linkbtn" onClick={() => onSelect(r.id)}>{r.id}</button><div className="tq-muted">{r.title}</div></th>
                  <td><Pill tone={STATE_TONE[r.state] || 'info'}>{lower(r.state)}</Pill>{!r.open && <span className="tq-muted"> · closed</span>}</td>
                  <td className="tq-num">{day(r.opened_at)}</td><td className="tq-num">{r.n_evidence}</td></tr>))}</tbody></table></div>)}
        </section>
        <section aria-labelledby="dg-hd-h">
          <h4 id="dg-hd-h" className="tq-dg-label">Historical diagnosis</h4>
          <p className="tq-small tq-muted">Diagnose a recorded session from its own readings. Historical analysis never uses live data and never operates the motor.</p>
          <div className="tq-dg-search">
            <select value={sid} onChange={(e) => { const next = e.target.value; setSid(next); setRes(null); onSessionChange?.(next); }} aria-label="Recorded session" data-testid="dg-session-select">
              <option value="">{sessions == null ? 'Loading sessions…' : sessions.length ? 'Choose a recorded session' : 'No recorded session'}</option>
              {(sessions || []).map((s) => <option key={s.id} value={s.id}>{s.id} · {s.duration_s != null ? `${fmt(s.duration_s, 0)} s` : 'active'} · {s.readings ?? '?'} readings</option>)}
            </select>
            <button type="button" className="tq-btn" onClick={run} disabled={!sid || busy} data-testid="dg-session-run">{busy ? <Loader2 size={14} className="tq-spin" aria-hidden="true" /> : <PlayCircle size={14} aria-hidden="true" />}Diagnose session</button>
          </div>
          {err && <p className="tq-callout crit tq-small" role="alert">{err}</p>}
          {res && <HistoricalResult r={res} mode={mode} onErr={setErr} />}
        </section>
      </div>
    </Card>
  );
}

function HistoricalResult({ r, mode, onErr }) {
  const sig = r.signals || {};
  return (
    <div className="tq-dg-histres" data-testid="dg-hist-result">
      <p className="tq-dg-histbanner"><History size={14} aria-hidden="true" /> Historical analysis of session <strong>{r.session}</strong> · {r.samples} samples over {fmt(r.duration_s, 0)} s · <Src kind={r.source} /></p>
      <ul className="tq-dg-histfind">{(r.findings || []).map((f, i) => <li key={i} className={`tone-${f.tone}`}>{f.summary}</li>)}</ul>
      <div className="tq-dg-valid" role="table" aria-label="Valid fraction per signal">
        {Object.entries(sig).map(([k, s]) => (
          <div key={k} role="row" className="tq-dg-valid-row"><span role="cell">{k}</span>
            <span role="cell" className="tq-dg-valid-bar"><i style={{ width: `${Math.round(100 * (s.valid_fraction || 0))}%` }} /></span>
            <span role="cell" className="tq-num tq-muted">{Math.round(100 * (s.valid_fraction || 0))} % valid{s.min != null ? ` · ${fmt(s.min, 2)}–${fmt(s.max, 2)}` : ''}</span></div>))}
      </div>
      {r.derived && <p className="tq-small tq-muted">Energy {r.derived.energy_j != null ? `${fmt(r.derived.energy_j, 1)} J over ${fmt(r.derived.energy_covered_s, 0)} s covered` : 'not computable'} · heating rate {r.derived.heating_rate_c_per_min != null ? `${fmt(r.derived.heating_rate_c_per_min, 3)} ± ${fmt(r.derived.heating_rate_stderr, 3)} °C/min` : (r.derived.heating_rate_reason || 'not computable')}</p>}
      <p className="tq-small tq-muted">{r.basis}.</p>
      <span className="tq-row">
        {mode === 'PHYSICAL' && <button type="button" className="tq-btn tq-btn-sm" onClick={() => api.openSessionReport(r.session).catch((e) => onErr(errText(e)))}><FileText size={13} aria-hidden="true" />Open session report</button>}
        <AskCopilot selection={{ kind: 'historical_assessment', label: `Session ${r.session}`, summary: (r.findings || []).map((f) => f.summary).join('; ') }} question="Explain this historical session analysis" />
      </span>
    </div>
  );
}

/* ------------------------------------------------------------------ the existing diagnostic test workflow, kept separate from passive analysis */
function ActiveTests({ mode, d, role, stale, go, physical }) {
  return (
    <section className="tq-dg-active" aria-labelledby="dg-active-h" data-testid="dg-active-tests">
      <div className="tq-dg-active-head">
        <h3 id="dg-active-h"><FlaskConical size={15} aria-hidden="true" /> Active diagnostic test runner</h3>
        <span className="tq-muted tq-small">{physical ? 'Drives the motor · separate from passive analysis' : 'Runs on an isolated copy of the simulator'}</span>
      </div>
      {physical && (
        <p className="tq-callout warn tq-small" role="note" data-testid="dg-safety-note"><AlertTriangle size={14} aria-hidden="true" /> Active tests command the physical motor under
          direct operator control, exactly like Motor Control: the test sends SET_SPEED and STOP, checks each against the device&apos;s answer, ends if you take over, and never retries.
          Per the firmware source, a host-commanded drive stops and latches HEARTBEAT_LOST after 2 s without a heartbeat (not verified on the deployed board).
          Passive overview analysis never needs this runner.</p>)}
      <WorkflowPage mode={mode} d={d} role={role} stale={stale} go={go} embedded />
    </section>
  );
}

export default DiagnosticWorkflowPage;
