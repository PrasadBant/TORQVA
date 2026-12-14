// Page 7 — Continuous Intelligence. Evidence qualification, session-split datasets, bounded training jobs, model governance, drift.
// Every number comes from /continuous/state; nothing here is invented. Models are never activated automatically.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AcousticLevelsNote from '../../shared/AcousticLevelsNote.jsx';
import {
  Activity, ArrowRight, Boxes, Brain, CheckCircle2, CircleDashed, CircleDot, Database, FlaskConical, History, Layers, ListChecks, Loader2, RefreshCw, RotateCcw, ShieldCheck, Sparkles, XCircle,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import {
  AlertPanel, Card, DataTable, Disclosure, Empty, ErrorBox, PageHead, Pill, ProvBadge, TabPanel, Tabs, canControl, fmt, title,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { BenchmarkChart } from '../../shared/viz/charts.jsx';
import {
  AdvancedDisclosure,
  AnalysisStatePanel,
  AnalysisStatusBar,
  ChartGuide,
  GuidedNextStep,
  TermHelp,
  WorkspaceSection,
  useAnalysisContext,
  useGuidedAnalysis,
} from '../../shared/IntelligenceWorkspace.jsx';
import { Assessment, EngineeringSection, Matrix, Measure, MeasureGrid } from '../../shared/v2/blocks.jsx';
import '../../app/styles/learning.css';

const READY_TONE = { ACTIVE_MODEL: 'ok', READY_TO_TRAIN: 'info', CANDIDATES_ONLY: 'warn', INSUFFICIENT_EVIDENCE: 'off' };
const MODEL_TONE = { ACTIVE: 'ok', VALIDATED: 'info', SUPERSEDED: 'off', REJECTED: 'crit' };
const JOB_TONE = { COMPLETED: 'ok', RUNNING: 'info', QUEUED: 'info', FAILED: 'crit', CANCELLED: 'off', INSUFFICIENT_DATA: 'warn' };
const DRIFT_TONE = { STABLE: 'ok', MODERATE: 'warn', SIGNIFICANT: 'crit', UNAVAILABLE: 'off', INSUFFICIENT_LIVE_DATA: 'off' };
const TASKS = [['healthy_reference', 'Healthy reference'], ['anomaly_model', 'Anomaly model'], ['forecast_calibration', 'Forecast calibration'], ['fault_model', 'Fault model'], ['recommendation_outcomes', 'Recommendation outcomes']];
const MIN_GAP_MS = 2500;
const pct1 = (v) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? '—' : `${(Number(v) * 100).toFixed(1)} %`);
const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—');
const dlPdf = (out) => { const bin = atob(out.pdf_base64); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i += 1) u[i] = bin.charCodeAt(i); const url = URL.createObjectURL(new Blob([u], { type: 'application/pdf' })); const a = document.createElement('a'); a.href = url; a.download = out.filename || 'torqva-continuous-intelligence.pdf'; a.click(); URL.revokeObjectURL(url); };
const dl = (name, text, type) => { const u = URL.createObjectURL(new Blob([text], { type })); const a = document.createElement('a'); a.href = u; a.download = name; a.click(); URL.revokeObjectURL(u); };

const STATISTICAL_FAMILIES = new Set(['robust_reference', 'healthy_reference']);
const isStatisticalFamily = (family) => STATISTICAL_FAMILIES.has(String(family || '').toLowerCase());

/** Builds the non-blocking 5-stage learning flow & readiness summary strictly from live backend state. */
function buildLearningFlow({
  state, physical, eligible, need, recordedCount, rawSessions, datasetsCount, jobs, running, models, active, sel, drift,
}) {
  const recCount = recordedCount ?? rawSessions.length;
  const comparedModel = (sel?.holdout ? sel : models.find((m) => m.holdout)) || null;
  const promotableModel = models.find(
    (m) => m.state !== 'ACTIVE' && m.state !== 'REJECTED' && m.holdout && ['CHALLENGER_BETTER', 'ELIGIBLE_NO_CHAMPION'].includes(m.holdout.verdict),
  ) || null;
  const uncomparedModel = models.find((m) => !m.holdout && m.state === 'VALIDATED') || null;
  const pendingCalibration = (state?.calibration_plan?.tasks || []).filter(
    (t) => !t.ready && t.status !== 'ACTIVE' && t.status !== 'VALIDATED',
  );

  const stages = [
    {
      id: 'select',
      label: '1. Select recording',
      tab: 'learning',
      targetId: 'p7-sec-sessions',
      tabLabel: 'Learning & Calibration',
      status: recCount > 0 ? 'done' : 'active',
      meta: `${recCount} recorded`,
    },
    {
      id: 'suitability',
      label: '2. Check suitability',
      tab: 'overview',
      targetId: 'p7-sec-funnel',
      tabLabel: 'Overview & Readiness',
      status: eligible >= need ? 'done' : (recCount > 0 ? 'active' : 'pending'),
      meta: `${eligible} / ${need} eligible`,
    },
    {
      id: 'prepare',
      label: '3. Prepare learning',
      tab: 'learning',
      targetId: 'p7-sec-prepare',
      tabLabel: 'Learning & Calibration',
      status: running ? 'active' : (models.length > 0 || datasetsCount > 0 ? 'done' : (eligible >= need ? 'active' : 'pending')),
      meta: running
        ? 'Training running'
        : (datasetsCount > 0 || jobs.length > 0
          ? `${datasetsCount} dataset${datasetsCount === 1 ? '' : 's'} · ${jobs.length} job${jobs.length === 1 ? '' : 's'}`
          : (eligible >= need ? 'Ready to build' : `Needs ${need} eligible`)),
    },
    {
      id: 'validate',
      label: '4. Validate results',
      tab: 'models',
      targetId: 'p7-sec-validation',
      tabLabel: 'Models & Validation',
      status: comparedModel?.holdout ? 'done' : (models.length > 0 ? 'active' : 'pending'),
      meta: comparedModel?.holdout
        ? title(comparedModel.holdout.verdict)
        : (models.length > 0 ? `${models.length} candidate${models.length === 1 ? '' : 's'} to compare` : 'No candidates yet'),
    },
    {
      id: 'manage',
      label: '5. Manage model',
      tab: 'models',
      targetId: 'p7-sec-registry',
      tabLabel: 'Models & Validation',
      status: active ? 'done' : (promotableModel ? 'active' : 'pending'),
      meta: active ? `Active: ${active.id}` : (promotableModel ? 'Ready to activate' : 'Active: None'),
    },
  ];

  let whatNext;
  if (!state) {
    whatNext = {
      text: 'Loading qualification funnel, datasets, and model registry state from backend.',
      actionLabel: null,
      tab: 'overview',
      targetId: 'p7-sec-funnel',
    };
  } else if (running) {
    whatNext = {
      text: 'Candidate training is running — inspect job progress or cancel in Learning & Calibration.',
      actionLabel: 'Inspect training job',
      tab: 'learning',
      targetId: 'p7-sec-prepare',
    };
  } else if (eligible < need) {
    whatNext = recCount > 0
      ? {
        text: physical
          ? `Inspect why ${recCount} stored recording${recCount === 1 ? ' was' : 's were'} excluded in Recordings & qualification, or capture ${need - eligible} more verified driven recording${need - eligible === 1 ? '' : 's'}.`
          : `Inspect recording suitability (${eligible}/${need} eligible) and add ${need - eligible} more clean simulation run${need - eligible === 1 ? '' : 's'}.`,
        actionLabel: 'Inspect recordings',
        tab: 'learning',
        targetId: 'p7-sec-sessions',
      }
      : {
        text: physical
          ? `Capture at least ${need} verified, steady, driven physical recordings and inspect suitability rules.`
          : `Record at least ${need} clean simulation runs before preparing a dataset.`,
        actionLabel: 'Check suitability rules',
        tab: 'overview',
        targetId: 'p7-sec-funnel',
      };
  } else if (datasetsCount === 0 && models.length === 0) {
    whatNext = {
      text: 'Build a session-split dataset and train a candidate model in Learning & Calibration.',
      actionLabel: 'Build dataset & train',
      tab: 'learning',
      targetId: 'p7-sec-prepare',
    };
  } else if (models.length === 0) {
    whatNext = {
      text: 'Dataset ready — queue a bounded candidate training job in Learning & Calibration.',
      actionLabel: 'Train candidate',
      tab: 'learning',
      targetId: 'p7-sec-prepare',
    };
  } else if (uncomparedModel) {
    whatNext = {
      text: `Open ${uncomparedModel.id} in Models & Validation and run Compare with champion on held-out data.`,
      actionLabel: 'Compare champion',
      tab: 'models',
      targetId: 'p7-sec-validation',
    };
  } else if (!active && promotableModel) {
    whatNext = {
      text: `${promotableModel.id} passed holdout comparison — review validation checks and manually confirm Activate.`,
      actionLabel: 'Review & activate',
      tab: 'models',
      targetId: 'p7-sec-registry',
    };
  } else if (active) {
    whatNext = {
      text: 'Monitor drift and operating context, or compare a new challenger before manual activation.',
      actionLabel: 'Manage active model',
      tab: 'models',
      targetId: 'p7-sec-registry',
    };
  } else {
    whatNext = {
      text: 'Review validation criteria, holdout verdicts, and statistical reference attestation in Models & Validation.',
      actionLabel: 'Open Models & Validation',
      tab: 'models',
      targetId: 'p7-sec-validation',
    };
  }

  const completedItems = [
    `Recordings: ${eligible} / ${need} eligible (${recCount} recorded)`,
    `Datasets: ${datasetsCount}`,
    `Trained models: ${models.length}`,
    `Champion comparison: ${comparedModel?.holdout?.verdict ? title(comparedModel.holdout.verdict) : 'Not run'}`,
  ];

  const unavailableItems = [];
  if (!active) unavailableItems.push('Active model: None');
  const recallStatus = (sel || active || models[0])?.validation?.detection_recall?.status;
  if (recallStatus === 'UNAVAILABLE' || !models.length || (state?.families || []).some((f) => !f.supported)) {
    unavailableItems.push('Detection recall: UNAVAILABLE');
  }
  if (pendingCalibration.length > 0) {
    unavailableItems.push(`${physical ? 'Physical calibration' : 'Calibration'} prerequisites pending (${pendingCalibration.length})`);
  } else if (physical && eligible < need) {
    unavailableItems.push('Physical calibration prerequisites pending');
  }
  if (state?.forecast_calibration?.status === 'UNAVAILABLE') {
    unavailableItems.push('Forecast calibration: UNAVAILABLE');
  }
  if (['UNAVAILABLE', 'INSUFFICIENT_LIVE_DATA'].includes(drift.status || 'UNAVAILABLE')) {
    unavailableItems.push(`Drift monitoring: ${title(drift.status || 'UNAVAILABLE')}`);
  }

  return { stages, whatNext, completedItems, unavailableItems };
}

export function ContinuousIntelligencePage({ mode = 'PHYSICAL', role = 'viewer', go, stale = false, banner = null, legacyNode = null }) {
  const physical = mode === 'PHYSICAL';
  const ctl = canControl(role);
  const cp = useCopilot();
  const [tab, setTab] = useState('overview');
  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [selModel, setSelModel] = useState(null);
  const [selSession, setSelSession] = useState(null);
  const [filter, setFilter] = useState('');
  const [notice, setNotice] = useState(null);
  const [confirmAction, setConfirmAction] = useState(null);
  const [jumpTarget, setJumpTarget] = useState(null);
  const [analysisCtx, setAnalysisCtx] = useAnalysisContext(mode);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  useEffect(() => {
    setSelModel(null);
    setSelSession(null);
    setConfirmAction(null);
    setNotice(null);
  }, [mode]);

  const jumpTo = useCallback((nextTab, targetId) => {
    setTab(nextTab);
    setJumpTarget(targetId ? { id: targetId, ts: Date.now() } : null);
  }, []);

  useEffect(() => {
    if (!jumpTarget?.id) return;
    const el = document.getElementById(jumpTarget.id);
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, [tab, jumpTarget]);

  const load = useCallback(async () => {
    try { const s = await api.continuousState(mode); if (alive.current) { setState(s); setErr(null); } } catch (e) { if (alive.current) setErr(e); }
  }, [mode]);
  useEffect(() => { load(); }, [load]);

  const jobs = state?.jobs || [];
  const running = jobs.some((j) => j.status === 'RUNNING' || j.status === 'QUEUED');
  const lastLoad = useRef(0);
  useEffect(() => {
    const id = setInterval(() => { if (Date.now() - lastLoad.current > MIN_GAP_MS) { lastLoad.current = Date.now(); load(); } }, running ? 1000 : 8000);
    return () => clearInterval(id);
  }, [load, running]);

  const act = async (key, fn, okMsg) => {
    if (!ctl) return;
    setBusy(key); setNotice(null);
    try {
      const out = await fn();
      if (out?.status === 'INSUFFICIENT_EVIDENCE' || out?.status === 'INSUFFICIENT_DATA') setNotice({ tone: 'warn', text: out.message || out.error || 'Not enough qualified evidence.' });
      else if (out?.status === 'FAILED') setNotice({ tone: 'crit', text: out.error || 'The action failed.' });
      else if (okMsg) setNotice({ tone: 'ok', text: okMsg });
      await load();
    } catch (e) { if (alive.current) setErr(e); } finally { if (alive.current) setBusy(null); }
  };

  const learnCb = useCallback(async ({ setPhase }) => {
    setPhase('collecting');
    let latest;
    let assessOut = null;
    if (ctl) {
      setPhase('analysing');
      const res = await api.continuousLearn(mode, {
        ...(analysisCtx?.incidentId ? { incident_id: analysisCtx.incidentId } : {}),
      });
      if (!res || typeof res !== 'object' || !res.state) {
        throw new Error('The backend returned an incomplete continuous learning response.');
      }
      latest = res.state;
      assessOut = res.assessment || latest.latest_assessment || null;
    } else {
      latest = await api.continuousState(mode);
    }
    if (!latest || typeof latest !== 'object' || !latest.readiness) {
      throw new Error('The backend returned an incomplete continuous intelligence state.');
    }
    if (alive.current) { setState(latest); setErr(null); }

    const qInfo = latest.qualification || {};
    const funnelInfo = qInfo.funnel || [];
    const elCount = funnelInfo.find((f) => f.stage?.startsWith('Eligible'))?.count ?? 0;
    const reqNeed = latest.policy?.min_sessions ?? 4;
    const handoversList = qInfo.handovers || [];
    const patRows = latest.observed_patterns?.driven_rows ?? 0;
    const outcomeMsg = assessOut?.summary
      || (elCount < reqNeed
        ? `Assessed ${qInfo.sessions?.length ?? 0} recording(s) (${elCount}/${reqNeed} qualifying) and ${patRows} driven pattern row(s). Only verified, steady, non-duplicate recordings qualify for model training.`
        : `Assessed ${elCount}/${reqNeed} qualifying recordings.`);

    if (alive.current) {
      setNotice({
        tone: elCount >= reqNeed ? 'ok' : (!ctl ? 'info' : 'warn'),
        text: !ctl ? 'Refreshed continuous intelligence records (operator role required to execute learning jobs).' : outcomeMsg,
      });
    }

    setAnalysisCtx({
      sourcePage: 'learning',
      ...(latest.active_model?.id ? { focusLabel: `Active model ${latest.active_model.id}` } : {}),
    });

    return {
      status: elCount < reqNeed ? 'insufficient' : 'completed',
      outcome: assessOut?.action_taken || latest.readiness?.state || null,
      summary: outcomeMsg || `${elCount}/${reqNeed} qualifying · ${handoversList.length} handover(s)`,
      source: mode === 'PHYSICAL' ? 'MEASURED' : 'SIMULATED',
    };
  }, [mode, ctl, analysisCtx?.incidentId, setAnalysisCtx]);

  const guided = useGuidedAnalysis({ mode, stageKey: 'continuousIntelligence', onRun: learnCb });

  const learnNow = async () => {
    if (busy || guided.isRunning) return;
    setBusy('learn'); setNotice(null);
    try {
      await guided.run();
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const ask = (kind, question) => (cp ? (s) => cp.ask({ selection: { ...s, kind, page: 'learning', label: s?.label || `${s?.row ?? ''} ${s?.column ?? ''}`.trim() } }, question) : undefined);

  const failedNoState = Boolean(err && !state);   // the state never loaded: derived counts (0 / 4) would be invented, so they are not shown
  const readiness = state?.readiness || { state: 'INSUFFICIENT_EVIDENCE', detail: 'Loading…' };
  const q = state?.qualification;
  const funnel = q?.funnel || [];
  const eligible = funnel.find((f) => f.stage.startsWith('Eligible'))?.count ?? 0;
  const need = state?.policy?.min_sessions ?? 4;
  const models = state?.models || [];
  const active = state?.active_model;
  const drift = state?.drift || {};
  const sel = models.find((m) => m.id === selModel) || null;
  const rawSessions = q?.sessions || [];
  const sessions = useMemo(
    () => rawSessions.filter((s) => !filter || s.session.toLowerCase().includes(filter.toLowerCase()) || s.class.toLowerCase().includes(filter.toLowerCase())),
    [rawSessions, filter],
  );

  // Dynamic physical recording counts (never hardcoded).
  const recordedCount = funnel.find((f) => f.stage?.startsWith('Recorded'))?.count ?? (rawSessions.length || null);
  const stationaryCount = rawSessions.filter((s) => (
    s?.quality?.driven_rows === 0
    || s?.quality?.driven_fraction === 0
    || (s?.tasks?.healthy_reference?.reasons || []).some((r) => /stationary/i.test(r))
  )).length;
  const storedPhysLabel = stationaryCount > 0
    ? `${stationaryCount} stationary physical recording${stationaryCount === 1 ? '' : 's'}`
    : (recordedCount != null && recordedCount > 0
      ? `${recordedCount} stored physical recording${recordedCount === 1 ? '' : 's'}`
      : 'stored physical recordings');

  const tabs = [
    { key: 'overview', label: 'Overview & Readiness', icon: Brain },
    { key: 'learning', label: 'Learning & Calibration', icon: Database, count: jobs.length || rawSessions.length || undefined },
    { key: 'models', label: 'Models & Validation', icon: Boxes, count: models.length || undefined },
    { key: 'history', label: 'History & Advanced', icon: History, count: state?.history?.length || undefined },
  ];

  const summary = physical
    ? (eligible >= need ? `${eligible} verified physical recordings qualify; a candidate model can be prepared and validated before anything is activated.`
      : `Physical learning is waiting for verified evidence: ${eligible} of ${need} qualifying recordings. Nothing is learned from unverified, test-generated or simulated recordings.`)
    : `Simulation research only: ${eligible} clean simulation recordings qualify. Results here say nothing about the physical motor.`;

  const conclusionTone = active ? 'ok' : (eligible >= need ? 'info' : 'warn');
  const conclusionHeadline = physical
    ? (active ? `Active physical reference model: ${active.id}` : (eligible >= need ? `${eligible} qualifying physical recordings ready` : `Physical learning waiting for driven evidence (${eligible}/${need})`))
    : (active ? `Simulation research model active: ${active.id}` : `Simulation research workspace (${eligible}/${need} qualifying runs)`);
  const conclusionWhy = physical
    ? 'Only verified, steady, driven physical recordings can update healthy baselines; unverified or stationary runs cannot validate moving-motor intelligence.'
    : 'Simulation datasets let engineers evaluate session splits and champion-challenger gating safely without affecting the physical motor.';
  const conclusionReliability = physical
    ? (eligible >= need
      ? `${eligible} verified physical recordings qualify for training. Stationary or unverified runs remain excluded from driven-motor calibration (${storedPhysLabel}).`
      : `Uncalibrated for driven motor: ${storedPhysLabel} do not validate moving-motor baselines (${eligible} of ${need} driven physical recordings qualify).`)
    : `Simulation-only provenance (${eligible} qualifying runs); results never transfer as physical motor validation.`;
  const conclusionNext = physical
    ? (active ? 'Monitor drift and compare any new challenger before manual activation.' : (eligible >= need ? 'Open Learning & Calibration to build a session-split dataset and train a candidate.' : `Capture at least ${need} verified, steady, driven physical recordings before building a dataset.`))
    : (active ? 'Inspect drift and holdout checks, or compare a new candidate.' : 'Build a session-split dataset or review candidate validation and attestation in Models & Validation.');

  // What the recordings are, by the classes the backend assigns. Counts are the backend's; the rules are the recording policy (intelligence/recordings.py).
  const classCounts = q?.class_counts || {};
  const handovers = q?.handovers || [];
  const CLASS_ROWS = [
    ['VERIFIED_PHYSICAL', 'Verified physical', 'Yes', 'ok', 'Device identity, checksums and calibration context are recorded. This is the only class that can train physical models.'],
    ['PHYSICAL_UNVERIFIED', 'Physical, not verified', 'No', 'warn', 'Labelled physical, but nothing records which device produced it. It is never treated as verified physical data.'],
    ['TEST_GENERATED_PHYSICAL', 'Test-generated', 'No', 'warn', 'Written by a test run, not by the motor.'],
    ['SIMULATION', 'Simulation', 'Simulation research only', 'accent', 'Simulated data. It never counts as evidence about the physical motor.'],
    ['DEVELOPMENT_RUN', 'Development run', 'No', 'warn', 'Created while the system was being built or reviewed.'],
    ['UNKNOWN', 'Unknown', 'No', 'warn', 'Missing, unreadable or unrecognised.'],
  ];
  const evidenceRows = [
    ...CLASS_ROWS.map(([k, label, may, tone, why]) => ({
      key: k, label,
      cells: [
        { text: String(classCounts[k] ?? 0), tone: (classCounts[k] ?? 0) > 0 && k === 'VERIFIED_PHYSICAL' ? 'ok' : 'none', detail: `${classCounts[k] ?? 0} recording(s) are classed ${label.toLowerCase()}. ${why}` },
        { text: may, tone, detail: why },
      ],
    })),
    {
      key: 'RECOVERY_HANDOVERS', label: 'Recovery handovers',
      cells: [
        { text: String(handovers.length), tone: 'none', detail: `${handovers.length} outcome(s) were handed over by Recovery Verification.` },
        { text: 'Reviewed one by one', tone: 'accent', detail: 'A recovery outcome becomes learning evidence only if Recovery Verification marks it eligible. An unverified or operator-reported outcome is never promoted automatically.' },
      ],
    },
  ];
  const taskRows = Object.values(state?.task_readiness || {}).map((t) => ({
    key: t.task, label: t.title || title(t.task),
    cells: [
      { text: t.ready ? 'Ready' : title(String(t.status || 'unavailable').toLowerCase()), tone: t.ready ? 'ok' : 'warn', detail: t.note || '' },
      { text: `${t.eligible_count ?? 0} / ${t.required_count ?? '?'}`, tone: 'none', detail: `${t.eligible_count ?? 0} qualifying session(s) of ${t.required_count ?? 'an unknown number'} needed.` },
      { text: (t.blocking_prerequisites || [])[0] || 'Nothing blocks it', tone: (t.blocking_prerequisites || []).length ? 'warn' : 'ok', detail: (t.blocking_prerequisites || []).join('. ') || 'All prerequisites are met.' },
    ],
  }));

  const flow = useMemo(() => buildLearningFlow({
    state,
    physical,
    eligible,
    need,
    recordedCount,
    rawSessions,
    datasetsCount: (state?.datasets || []).length,
    jobs,
    running,
    models,
    active,
    sel,
    drift,
  }), [state, physical, eligible, need, recordedCount, rawSessions, jobs, running, models, active, sel, drift]);

  return (
    <>
      <PageHead
        title="Continuous Intelligence"
        sub="Review what TORQVA learned and what evidence is still needed."
        right={(
          <div className="tq-p7-head-actions">
            <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
            <button type="button" className="tq-btn tq-primary" onClick={learnNow} disabled={busy === 'learn' || guided.isRunning} data-testid="p7-learn-now">
              {busy === 'learn' || guided.isRunning ? <Loader2 size={14} className="tq-spin" /> : <Brain size={14} />}
              {busy === 'learn' || guided.isRunning ? 'Learning…' : 'Learn from Results'}
            </button>
            <button type="button" className="tq-btn" onClick={load} data-testid="p7-refresh"><RefreshCw size={14} /> Refresh</button>
            {cp && <AskCopilot selection={{ kind: 'page', page: 'learning', label: 'Continuous Intelligence overview', summary }} label="Ask Copilot" testid="p7-ask-page" />}
          </div>
        )}
      />
      <div className="tq-p7 dv2" data-testid="learning-page" data-mode={mode}>
        <AnalysisStatusBar
          status={guided.status}
          durationMs={guided.durationMs}
          completedAt={guided.completedAt}
          source={physical ? 'Verified physical recordings' : 'Simulation research datasets'}
          dataQuality={state ? `${eligible}/${need} qualifying · ${handovers.length} handover(s)` : null}
          contextLabel={active ? `Active ${active.id}` : (analysisCtx?.incidentId ? `Incident ${analysisCtx.incidentId}` : null)}
          error={guided.error}
          onCancel={guided.cancel}
          onAnalyzeAgain={learnNow}
        />
        {banner}
        {err && !state && <ErrorBox title="Continuous Intelligence backend error" error={err} />}
        {stale && <AlertPanel tone="warn" title="Backend telemetry stalled">Showing the last captured learning state.</AlertPanel>}
        {!failedNoState && <Assessment tone={conclusionTone} state={readiness.state} testid="p7-conclusion" title={conclusionHeadline}>
          {summary} {conclusionNext} <span className="dv2-note">Models never activate automatically; review candidates in Technical Evidence.</span>
        </Assessment>}
        {notice && <AlertPanel tone={notice.tone} title={notice.tone === 'ok' ? 'Done' : 'Notice'} testid="p7-notice">{notice.text}</AlertPanel>}

        {!failedNoState && <MeasureGrid cols={4} label="Continuous intelligence summary">
          <Measure testid="p7-tile-ready" label="Learning readiness" value={title(readiness.state)} tone={READY_TONE[readiness.state] === 'ok' ? 'ok' : undefined} note={readiness.detail} />
          <Measure testid="p7-tile-eligible" label="Qualifying recordings" value={`${eligible} / ${need}`} tone={eligible >= need ? 'ok' : undefined} note={physical ? 'verified physical, measured, steady, unique' : 'clean simulation runs'} />
          <Measure testid="p7-tile-active" label="Active reference model" value={active ? active.id : 'None'} tone={active ? 'ok' : undefined} note={active ? `validation false-alarm ${pct1(active.validation?.false_alarm?.rate)}` : 'No model has been activated'} />
          <Measure testid="p7-tile-drift" label="Drift" value={title(drift.status || 'UNAVAILABLE')} tone={DRIFT_TONE[drift.status] === 'warn' || DRIFT_TONE[drift.status] === 'crit' ? DRIFT_TONE[drift.status] : undefined} note={drift.psi != null ? `PSI ${drift.psi}` : (drift.reason || 'Not available')} />
        </MeasureGrid>}

        {(state?.observed_patterns || state?.reference_profiles || state?.fault_experiences?.length > 0) && (
          <div className="tq-p7-grid2" style={{ marginTop: 6 }} data-testid="p7-partial-insights">
            <Card
              title="Observed healthy operating patterns"
              icon={Activity}
              sub={state?.observed_patterns?.note || 'Operating-pattern summary from valid driven sessions'}
              testid="p7-patterns"
              right={state?.reference_profiles?.readiness?.state ? <Pill tone={state.reference_profiles.readiness.state === 'ACTIVE' ? 'ok' : 'info'}>{title(state.reference_profiles.readiness.state)}</Pill> : null}
            >
              {(state?.observed_patterns?.bins || []).length === 0 ? (
                <Empty>No valid driven operating bins (&gt;100 rpm) observed yet for this mode.</Empty>
              ) : (
                <DataTable
                  caption="Observed speed-bin operating patterns"
                  rowKey={(r) => r.speed_bin}
                  rows={state.observed_patterns.bins}
                  columns={[
                    { key: 'speed_bin', label: 'Speed bin' },
                    { key: 'sample_count', label: 'Rows' },
                    { key: 'median_rpm', label: 'RPM', render: (r) => (r.median_rpm != null ? `${r.median_rpm}` : '—') },
                    { key: 'median_current_a', label: 'Current', render: (r) => (r.median_current_a != null ? `${r.median_current_a} A` : '—') },
                    { key: 'median_voltage_v', label: 'Voltage', render: (r) => (r.median_voltage_v != null ? `${r.median_voltage_v} V` : '—') },
                    { key: 'median_housing_c', label: 'Temp', render: (r) => (r.median_housing_c != null ? `${r.median_housing_c} °C` : '—') },
                  ]}
                />
              )}
              {(state?.reference_profiles?.profiles || []).length > 0 && (
                <p className="tq-small tq-muted" data-testid="p7-refs" style={{ marginTop: 8 }}>
                  <strong>Existing reference profiles:</strong>{' '}
                  {state.reference_profiles.profiles.map((rp) => `${rp.id} (${title(rp.state)})`).join(' · ')}
                </p>
              )}
            </Card>

            <Card
              title="Recorded fault & recovery experiences"
              icon={ListChecks}
              sub="Incidents & recovery verification outcomes"
              testid="p7-experiences"
            >
              {!(state?.fault_experiences || []).length ? (
                <Empty>No recorded incidents or recovery handovers yet.</Empty>
              ) : (
                <DataTable
                  caption="Fault and recovery experiences"
                  rowKey={(r) => `${r.kind}-${r.id}`}
                  rows={state.fault_experiences}
                  maxRows={6}
                  columns={[
                    { key: 'id', label: 'Record', render: (r) => <><strong>{r.id}</strong> · <small className="tq-muted">{title(r.kind)}</small></> },
                    { key: 'state', label: 'Status', render: (r) => <Pill tone={r.eligible_for_fault_training ? 'ok' : 'info'}>{title(r.state || 'recorded')}</Pill> },
                    { key: 'note', label: 'Details', render: (r) => <span className="tq-small">{String(r.note || r.title || '—').slice(0, 80)}</span> },
                  ]}
                />
              )}
            </Card>
          </div>
        )}

        {go && !failedNoState && (
          <GuidedNextStep
            eyebrow={guided.status === 'insufficient' ? 'Waiting for qualified evidence' : (active ? 'Reference model active' : 'Next step')}
            tone={conclusionTone === 'ok' ? 'ok' : (eligible >= need ? 'info' : 'warn')}
            title="Continue to Performance Evaluation"
            why={eligible >= need
              ? `${eligible} qualifying recording(s) and ${models.length} model version(s) ready for benchmark comparison on Performance Evaluation.`
              : `Only ${eligible} of ${need} qualifying recordings exist right now. You can still inspect Performance Evaluation baselines and limitations.`}
            continueLabel="Continue to Performance Evaluation"
            continueTestId="p7-next"
            onContinue={() => {
              setAnalysisCtx({ sourcePage: 'learning' });
              go('evaluation');
            }}
            prevLabel="Recovery Verification"
            onPrev={() => go('recovery')}
            onAnalyzeAgain={learnNow}
            analyzeAgainDisabled={busy === 'learn' || guided.isRunning}
          />
        )}

        <EngineeringSection sub="Recording classes, task readiness matrices, datasets, candidate models, drift, calibration and full history.">
        {physical && <AcousticLevelsNote mode={mode} context="learning" coverage={state?.calibration_plan?.channel_coverage} />}
        <Matrix testid="p7-evidence-matrix" title="What the recordings are" sub="Each recording has exactly one class. Only verified physical recordings can train physical models. Select a cell to read why."
          corner="Class" columns={['Recordings', 'May train physical models']} rows={evidenceRows}
          legend={[['ok', 'Verified'], ['warn', 'Excluded'], ['accent', 'Research or case by case']]} />
        <Matrix testid="p7-task-matrix" title="What the system may learn next" sub="Each learning task, how much qualifying evidence it has, and what blocks it."
          corner="Learning task" columns={['Status', 'Qualifying / needed', 'What blocks it']} rows={taskRows}
          legend={[['ok', 'Ready or met'], ['warn', 'Blocked']]} emptyText="The backend has not reported any learning tasks yet." />
        <section className="tq-p7-flow" aria-label="Learning flow and readiness" data-testid="p7-flow-strip">
          <div className="tq-p7-flow-head">
            <span className="tq-p7-flow-eyebrow">Learning workflow</span>
            <span className="tq-muted">Non-blocking — jump directly to any stage or workspace tab</span>
          </div>
          <nav className="tq-p7-flow-steps" aria-label="Learning workflow stages">
            {flow.stages.map((st) => {
              const Icon = st.status === 'done' ? CheckCircle2 : (st.status === 'active' ? CircleDot : CircleDashed);
              const isCurrentTab = tab === st.tab;
              return (
                <button
                  key={st.id}
                  type="button"
                  className={`tq-p7-flow-step is-${st.status} ${isCurrentTab ? 'is-current-tab' : ''}`.trim()}
                  onClick={() => jumpTo(st.tab, st.targetId)}
                  data-testid={`p7-stage-${st.id}`}
                >
                  <span className="tq-p7-flow-step-top">
                    <Icon size={14} aria-hidden="true" />
                    <strong>{st.label}</strong>
                  </span>
                  <span className="tq-p7-flow-step-meta">{st.meta}</span>
                  <span className="tq-p7-flow-step-tab">{st.tabLabel}</span>
                </button>
              );
            })}
          </nav>
          <div className="tq-p7-flow-grid">
            <div className="tq-p7-flow-col" data-testid="p7-flow-next">
              <span className="tq-p7-flow-k">What to do next</span>
              <p className="tq-p7-flow-v">{flow.whatNext.text}</p>
              {flow.whatNext.actionLabel && (
                <button
                  type="button"
                  className="tq-btn tq-btn-sm"
                  onClick={() => jumpTo(flow.whatNext.tab, flow.whatNext.targetId)}
                  data-testid="p7-flow-next-btn"
                >
                  {flow.whatNext.actionLabel} <ArrowRight size={12} aria-hidden="true" />
                </button>
              )}
            </div>
            <div className="tq-p7-flow-col" data-testid="p7-flow-completed">
              <span className="tq-p7-flow-k">Completed</span>
              <ul className="tq-p7-flow-list">
                {flow.completedItems.map((item) => <li key={item}>{item}</li>)}
              </ul>
            </div>
            <div className="tq-p7-flow-col" data-testid="p7-flow-unavailable">
              <span className="tq-p7-flow-k">Unavailable</span>
              {flow.unavailableItems.length === 0 ? (
                <p className="tq-muted">All primary readiness metrics available.</p>
              ) : (
                <ul className="tq-p7-flow-list">
                  {flow.unavailableItems.map((item) => <li key={item}>{item}</li>)}
                </ul>
              )}
            </div>
          </div>
        </section>

        {!state && !err && (
          <AnalysisStatePanel
            kind="loading"
            title="Loading Continuous Intelligence state"
            detail="Fetching qualification counts, model registry, and drift status."
          />
        )}

        <Tabs tabs={tabs} value={tab} onChange={setTab} label="Continuous intelligence sections" idBase="p7" />

        <TabPanel tab={tab} idBase="p7">
          {tab === 'overview' && (
            <div className="tq-p7-stack">
              <div className="tq-p7-grid2">
                <Card title="What has been learned" icon={Brain} testid="p7-summary">
                  <p className="tq-p7-what" data-testid="p7-what">{summary}</p>
                  <ul className="tq-p7-limits" data-testid="p7-limits">{(state?.limitations || []).map((l) => <li key={l}>{l}</li>)}</ul>
                  <AdvancedDisclosure title="Qualification rules, key terms & session-split protocol" summary={state?.policy?.version ? `Policy ${state.policy.version}` : undefined} testId="p7-split-disclosure">
                    <div className="tq-p7-actions" aria-label="Key learning terms">
                      <TermHelp term="reference_calibration" label="Healthy reference calibration" />
                      <TermHelp term="champion_challenger" label="Champion-challenger promotion" />
                      <TermHelp term="abstention" label="Safe abstention" />
                    </div>
                    <p className="tq-muted">A recording becomes learning evidence only if it is verified, fully measured, steady, driven and not a duplicate. A model trained on it is validated on whole recordings it never saw, compared with the current model, and only then can an operator activate it.</p>
                    <p className="tq-muted">Splits are session-level (train / calibration / validation / holdout). Bin edges, medians and MAD are fitted on train only; the alarm threshold is calibrated on calibration only; validation gates the candidate; holdout is evaluated once for champion vs challenger. Policy {state?.policy?.version || '—'}.</p>
                  </AdvancedDisclosure>
                </Card>

                <Card id="p7-sec-funnel" title="Evidence qualification funnel" icon={ListChecks} testid="p7-funnel-card">
                  <BenchmarkChart title="Recordings at each stage" digits={0} items={funnel.map((f) => ({ label: f.stage, value: f.count, kind: 'p7_stage', detail: f.detail }))} unit="" askCopilot={ask('p7_stage', 'Explain this stage of the evidence funnel.')}
                    onSelect={(i) => setSelSession({ kind: 'p7_stage', label: i.label, detail: i.detail })} />
                  <ChartGuide
                    title="How to read the evidence qualification funnel"
                    shows="Number of stored recordings passing each provenance, quality, and de-duplication gate."
                    howToRead="Bars step down from all recorded sessions to those eligible for reference learning. Click any stage bar for details."
                    reading={`${eligible} of ${need} required recordings currently qualify`}
                    limitations="Stationary, unverified, or test-generated recordings are excluded from learning."
                    onExplain={ask('p7_stage', 'Explain the evidence qualification funnel.')}
                  />
                  {selSession?.kind === 'p7_stage' && <p className="tq-p7-detail" data-testid="p7-stage-detail">{selSession.label}: {selSession.detail}</p>}
                </Card>
              </div>

              <div className="tq-p7-grid2">
                <Card title="Data drift" icon={Activity} testid="p7-drift-card">
                  <p><Pill tone={DRIFT_TONE[drift.status] || 'off'}>{title(drift.status || 'UNAVAILABLE')}</Pill> <span data-testid="p7-drift-status">{drift.reason || drift.suggestion}</span></p>
                  {drift.psi != null && <p className="tq-p7-what">PSI {drift.psi} <small className="tq-muted">(moderate ≥ {drift.thresholds?.psi_moderate}, significant ≥ {drift.thresholds?.psi_significant})</small></p>}
                  <p className="tq-muted">Method: {drift.method || '—'}. Drift is reported, never acted on: it does not change the active model or any reference.</p>
                  {drift.suggestion && <p>{drift.suggestion}</p>}
                </Card>
                <Card title="Operating context" icon={Layers} testid="p7-context-card">
                  {drift.operating_context ? (
                    <>
                      <BenchmarkChart title="Driven rows by familiarity" digits={0} items={[{ label: 'Familiar speed bins', value: drift.operating_context.familiar_rows }, { label: 'Unfamiliar speed bins', value: drift.operating_context.unfamiliar_rows }]} />
                      <ChartGuide
                        title="How to read operating context"
                        shows="Count of live driven rows falling inside vs outside the active model's trained speed bins."
                        howToRead="High unfamiliar counts indicate the motor is running at new speeds rather than necessarily degrading."
                        reading={`${drift.operating_context.familiar_rows ?? 0} familiar vs ${drift.operating_context.unfamiliar_rows ?? 0} unfamiliar rows`}
                        limitations="Requires an active reference model and live driven telemetry; never alters the active model."
                        onExplain={ask('p7_context', 'Explain familiar vs unfamiliar speed bins.')}
                      />
                    </>
                  ) : <Empty>Needs an active model and live driven telemetry.</Empty>}
                  <p className="tq-muted">A different speed or demand is a change of operating context, not degradation, so unfamiliar bins are counted apart from drift.</p>
                </Card>
              </div>

              <Card
                title="Learning tracks & supported model families"
                sub="Statistical speed-bin reference learning and neural / candidate model training are tracked separately."
                icon={Layers}
                testid="p7-families"
              >
                <ul className="tq-p7-fam">
                  {(state?.families || []).map((f) => {
                    const statTrack = isStatisticalFamily(f.family);
                    return (
                      <li key={f.family}>
                        <span>
                          <span className="tq-p7-track-meta">
                            <strong>{title(f.family)}</strong>
                            <Pill tone={statTrack ? 'ok' : 'info'}>
                              {statTrack ? 'Statistical reference learning' : 'Neural / candidate model training'}
                            </Pill>
                          </span>
                          <small>
                            {statTrack
                              ? 'Speed-bin medians/MAD healthy reference & warm-up attestation'
                              : 'Dataset split → candidate training → champion-challenger holdout gate'}
                            {' · '}
                            {f.supported ? f.description : f.reason}
                          </small>
                        </span>
                        <Pill tone={f.supported ? 'ok' : 'off'}>{f.supported ? 'Supported' : 'Unavailable'}</Pill>
                      </li>
                    );
                  })}
                </ul>
                {((state?.families || []).some((f) => f.readiness) || state?.calibration_plan?.tasks?.length > 0) && (
                  <AdvancedDisclosure
                    title="Detailed family readiness & calibration prerequisites"
                    summary={state?.calibration_plan?.tasks?.length ? `${state.calibration_plan.tasks.length} tracked tasks` : undefined}
                    testId="p7-calibration-disclosure"
                  >
                    {(state?.families || []).some((f) => f.readiness) && (
                      <ul className="tq-p7-fam">
                        {(state?.families || []).filter((f) => f.readiness).map((f) => (
                          <li key={`r-${f.family}`}>
                            <span>
                              <strong>{title(f.family)} readiness</strong>
                              <small data-testid={`p7-ready-${f.family}`}>
                                Evidence: {Object.entries(f.readiness).filter(([, v]) => typeof v === 'number').map(([k, v]) => `${title(k)} ${v}`).join(' · ')} — needs {f.readiness.needed}
                              </small>
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                    {state?.calibration_plan?.tasks?.length > 0 && (
                      <div data-testid="p7-calibration-plan" className="tq-p7-stack">
                        {state.calibration_plan.channel_coverage && (
                          <p className="tq-muted" data-testid="p7-channel-coverage">
                            Optional channel coverage: {state.calibration_plan.channel_coverage.with_vib_rms ?? 0}/{state.calibration_plan.channel_coverage.total_sessions ?? 0} sessions with vibration RMS · {state.calibration_plan.channel_coverage.with_acoustic ?? 0}/{state.calibration_plan.channel_coverage.total_sessions ?? 0} with INMP441 acoustic
                            {state.calibration_plan.channel_coverage.max_rpm_observed != null ? ` · max ${fmt(state.calibration_plan.channel_coverage.max_rpm_observed, 0)} rpm` : ''}.
                          </p>
                        )}
                        <ul className="tq-p7-fam">
                          {state.calibration_plan.tasks.map((t) => (
                            <li key={t.task} data-testid={`p7-task-${t.task}`}>
                              <span>
                                <strong>{t.title || title(t.task)}</strong>
                                <small>
                                  {t.eligible_count} / {t.required_count} eligible
                                  {t.verified_residuals != null ? ` · Page 3 residuals: ${t.verified_residuals}` : ''}
                                  {t.blocking_prerequisites?.length ? ` · Blocked by: ${t.blocking_prerequisites.join('; ')}` : ''}
                                </small>
                              </span>
                              <Pill tone={t.ready || t.status === 'ACTIVE' || t.status === 'VALIDATED' ? 'ok' : 'off'}>{title(t.status)}</Pill>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </AdvancedDisclosure>
                )}
              </Card>

              <AlertPanel tone={physical ? 'info' : 'sim'} icon={physical ? ShieldCheck : FlaskConical} title={physical ? 'Learning from verified physical evidence only' : 'Simulation research — never physical proof'}>
                {physical
                  ? 'Recordings are qualified by provenance, quality and uniqueness. A model is only a candidate until it passes held-out validation and a champion comparison, and activating one never changes motor protection, firmware or manual control.'
                  : 'Simulation learning is labelled research evidence. It cannot activate physical intelligence and is never reported as hardware validation.'}
              </AlertPanel>
            </div>
          )}

          {tab === 'learning' && (
            <div className="tq-p7-stack">
              <WorkspaceSection
                id="p7-sec-prepare"
                stepLabel="Neural / candidate model training"
                title="Dataset Split & Candidate Model Training"
                badge={<Pill tone="info">Neural / Candidate Model Training</Pill>}
                summary="Dataset split → candidate training → champion-challenger holdout gate. Separate from statistical speed-bin medians/MAD reference attestation."
                testId="p7-neural-learning-section"
              >
                <div className="tq-p7-stack">
                  <Card title="Build a dataset and train a candidate" icon={Database} testid="p7-train-card">
                    <p className="tq-muted">A dataset needs at least {need} qualifying recordings so that train, calibration, validation and holdout each hold a whole recording. Training runs as one bounded, cancellable job and never activates a model.</p>
                    <div className="tq-p7-actions">
                      <button type="button" className="tq-btn" disabled={!ctl || busy === 'ds'} onClick={() => act('ds', () => api.continuousDataset(mode, { task: 'healthy_reference' }), 'Dataset built from qualified recordings.')} data-testid="p7-build-dataset">
                        {busy === 'ds' ? <Loader2 size={14} className="tq-spin" /> : <Database size={14} />} Build dataset</button>
                      <button type="button" className="tq-btn tq-primary" disabled={!ctl || busy === 'train' || running} onClick={() => act('train', () => api.continuousTrain(mode, {}), 'Training job queued.')} data-testid="p7-train">
                        {busy === 'train' ? <Loader2 size={14} className="tq-spin" /> : <Sparkles size={14} />} Train candidate</button>
                      {!ctl && <span className="tq-muted">Operator role required.</span>}
                    </div>
                  </Card>
                  <Card title="Datasets" icon={Database} testid="p7-datasets">
                    {(state?.datasets || []).length === 0 ? <Empty>No dataset yet. {eligible < need ? `Only ${eligible} of ${need} qualifying recordings exist.` : 'Build one above.'}</Empty> : (
                      <DataTable caption="Datasets" rowKey={(r) => r.id} rows={state.datasets} columns={[
                        { key: 'id', label: 'Dataset' }, { key: 'scope', label: 'Scope', render: (r) => title(r.scope) },
                        { key: 'sessions', label: 'Recordings', render: (r) => r.sessions.length },
                        { key: 'split', label: 'Train / cal / val / holdout', render: (r) => ['train', 'calibration', 'validation', 'holdout'].map((k) => Object.values(r.split_manifest).filter((v) => v === k).length).join(' / ') },
                        { key: 'fp', label: 'Fingerprint', render: (r) => r.content_fingerprint.slice(0, 10) }]} />)}
                    {state?.datasets?.[0] && (
                      <AdvancedDisclosure title="Latest split manifest" summary={state.datasets[0].id} testId="p7-split-manifest">
                        <pre className="tq-p7-pre">{JSON.stringify(state.datasets[0].split_manifest, null, 1)}</pre>
                      </AdvancedDisclosure>
                    )}
                  </Card>
                  <Card title="Training jobs" icon={Loader2} testid="p7-jobs">
                    {jobs.length === 0 ? <Empty>No training job has run.</Empty> : (
                      <ul className="tq-p7-jobs">{jobs.slice(0, 8).map((j) => (
                        <li key={j.id} data-testid={`p7-job-${j.id}`}>
                          <div className="tq-p7-job-head"><strong>{j.id}</strong><Pill tone={JOB_TONE[j.status] || 'info'}>{title(j.status)}</Pill><span className="tq-muted">{j.phase} · {when(j.created_at)}</span>
                            {(j.status === 'RUNNING' || j.status === 'QUEUED') && ctl && <button type="button" className="tq-btn tq-btn-sm" onClick={() => act(`c-${j.id}`, () => api.continuousCancel(mode, j.id), 'Cancellation requested.')} data-testid="p7-cancel">Cancel</button>}</div>
                          <div className="tq-p7-bar" role="progressbar" aria-valuenow={Math.round(j.progress * 100)} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${Math.round(j.progress * 100)}%` }} /></div>
                          {j.error && <p className="tq-muted">{j.error}</p>}
                          {j.model_id && <p className="tq-muted">Result: {j.model_id} ({title(j.result_state || '')})</p>}
                        </li>))}</ul>)}
                  </Card>
                </div>
              </WorkspaceSection>

              <WorkspaceSection
                id="p7-sec-sessions"
                stepLabel="Evidence qualification"
                title="Recordings & Suitability Check"
                badge={<Pill tone="info">Evidence Qualification</Pill>}
                summary="Select any recording to inspect per-task qualification checks across statistical reference learning and candidate model training."
                testId="p7-sessions-section"
              >
                <div className="tq-p7-stack">
                  <Card title="Recordings & qualification" icon={ListChecks} testid="p7-sessions"
                    right={<input className="tq-input" placeholder="Filter sessions or class" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter sessions" data-testid="p7-filter" />}>
                    <DataTable caption="Recordings and qualification" rowKey={(r) => r.session} rows={sessions} empty="No recordings for this mode." maxRows={40} columns={[
                      { key: 'session', label: 'Session', render: (r) => <button type="button" className="tq-linkbtn" onClick={() => { setSelSession({ kind: 'p7_session', label: r.session, session: r.session, task: 'healthy_reference' }); setAnalysisCtx({ sessionId: r.session, focusLabel: r.session, sourcePage: 'learning' }); }}>{r.session}</button> },
                      { key: 'class', label: 'Class', render: (r) => <Pill tone={r.class === 'VERIFIED_PHYSICAL' || r.class === 'SIMULATION' ? 'ok' : 'off'}>{title(r.class)}</Pill> },
                      { key: 'duration_s', label: 'Duration', render: (r) => `${fmt(r.duration_s, 0)} s` },
                      { key: 'valid', label: 'Measured', render: (r) => pct1(r.quality.valid_fraction) },
                      { key: 'cv', label: 'Speed CV', render: (r) => (r.quality.rpm_cv_pct == null ? '—' : `${r.quality.rpm_cv_pct} %`) },
                      { key: 'channels', label: 'Channels', render: (r) => {
                        const ch = [];
                        if (r.quality?.has_vib_rms) ch.push('Vib');
                        if (r.quality?.has_acoustic) ch.push('Mic');
                        if (r.quality?.max_rpm != null) ch.push(`${fmt(r.quality.max_rpm, 0)} rpm`);
                        return ch.length ? ch.join(' · ') : 'Core only';
                      } },
                      { key: 'dup', label: 'Duplicate', render: (r) => (r.duplicate_of ? `of ${r.duplicate_of}` : '—') },
                      { key: 'ok', label: 'Reference learning', render: (r) => <Pill tone={r.tasks.healthy_reference.eligible ? 'ok' : 'off'}>{r.tasks.healthy_reference.eligible ? 'Eligible' : 'No'}</Pill> },
                    ]} />
                  </Card>
                  {selSession?.session && (() => {
                    const s = rawSessions.find((x) => x.session === selSession.session);
                    const activeTask = selSession.task || 'healthy_reference';
                    const t = s?.tasks?.[activeTask];
                    return s ? (
                      <Card title={`Qualification detail: ${s.session}`} icon={CheckCircle2} testid="p7-why">
                        <div className="tq-p7-actions" role="group" aria-label="Inspect task eligibility">
                          {TASKS.map(([k, l]) => (
                            <button key={k} type="button" className={`tq-btn tq-btn-sm ${activeTask === k ? 'tq-primary' : ''}`}
                              onClick={() => setSelSession({ ...selSession, task: k })}>
                              {l} ({s.tasks?.[k]?.eligible ? 'Eligible' : 'No'})
                            </button>
                          ))}
                        </div>
                        {t && (
                          <>
                            <p className="tq-mt"><Pill tone={t.eligible ? 'ok' : 'warn'}>{t.eligible ? 'Eligible' : 'Not eligible'}</Pill> <span className="tq-muted">{title(activeTask)} · class {title(s.class)} · scope {t.scope}</span></p>
                            <ul className="tq-p7-limits">{t.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
                          </>
                        )}
                        {cp && <AskCopilot selection={{ kind: 'p7_session', label: s.session, session: s.session }} label="Why was this rejected?" testid="p7-ask-session" />}
                      </Card>) : null;
                  })()}
                  <Card title="Recovery handovers from Page 6" icon={Layers} testid="p7-handovers">
                    {(q?.handovers || []).length === 0 ? <Empty>No recovery handovers yet. Page 6 produces them after an intervention is verified.</Empty> : (
                      <DataTable caption="Recovery handovers" rowKey={(r) => r.recovery_id} columns={[
                        { key: 'recovery_id', label: 'Recovery' }, { key: 'verdict', label: 'Verdict', render: (r) => title(r.verdict) },
                        { key: 'phys', label: 'Physical training', render: (r) => (r.p7.eligible_for_physical_model_training ? 'eligible' : 'not eligible') },
                        { key: 'why', label: 'Reason', render: (r) => r.reasons[0] }]} rows={q.handovers} />)}
                  </Card>
                </div>
              </WorkspaceSection>
            </div>
          )}

          {tab === 'models' && (
            <div className="tq-p7-stack">
              <WorkspaceSection
                id="p7-sec-validation"
                stepLabel="Neural / candidate model training"
                title="Candidate Model Validation & Champion-Challenger Gate"
                badge={<Pill tone="info">Neural / Candidate Model Training</Pill>}
                summary="Dataset split → candidate training → held-out validation & champion-challenger gate. All activations and rollbacks require two-step operator confirmation."
                testId="p7-candidate-models-section"
              >
                <div className="tq-p7-grid2">
                  <Card id="p7-sec-registry" title="Model registry" icon={Boxes} testid="p7-models-card"
                    right={ctl && active ? (
                      confirmAction?.type === 'rollback' ? (
                        <span className="tq-p7-actions">
                          <button type="button" className="tq-btn tq-btn-sm tq-danger" disabled={busy === 'rb'} onClick={() => { setConfirmAction(null); act('rb', () => api.continuousRollback(mode, { reason: 'operator rollback' }), 'Rolled back to the previous version.'); }} data-testid="p7-confirm-rollback">Confirm rollback</button>
                          <button type="button" className="tq-btn tq-btn-sm" disabled={busy === 'rb'} onClick={() => setConfirmAction(null)} data-testid="p7-cancel-confirm">Cancel</button>
                        </span>
                      ) : (
                        <button type="button" className="tq-btn tq-btn-sm" disabled={busy === 'rb'} onClick={() => setConfirmAction({ type: 'rollback' })} data-testid="p7-rollback"><RotateCcw size={13} /> Roll back</button>
                      )
                    ) : null}>
                    {models.length === 0 ? <Empty>No model exists. Candidates appear here after a training job completes.</Empty> : (
                      <ul className="tq-p7-models">{models.map((m) => (
                        <li key={m.id}><button type="button" className={`tq-p7-model ${selModel === m.id ? 'is-selected' : ''}`} onClick={() => { setSelModel(m.id); setConfirmAction(null); setAnalysisCtx({ focusLabel: `Model ${m.id}`, sourcePage: 'learning' }); }} data-testid={`p7-model-${m.id}`}>
                          <span><strong>{m.id}</strong><small>v{m.version} · {title(m.family)} · {when(m.created_at)}</small></span><Pill tone={MODEL_TONE[m.state] || 'info'}>{title(m.state)}</Pill></button></li>))}</ul>)}
                  </Card>
                  <Card title={sel ? `${sel.id} — validation and comparison` : 'Select a model'} icon={ShieldCheck} testid="p7-model-detail">
                    {!sel ? <Empty>Select a model to see its validation, champion comparison and actions.</Empty> : (
                      <>
                        <div className="tq-p7-actions"><TermHelp term="champion_challenger" label="Champion-challenger promotion" /></div>
                        <ul className="tq-p7-crit">{sel.validation.criteria.map((c) => <li key={c.id}>{c.passed ? <CheckCircle2 size={14} className="ok" /> : <XCircle size={14} className="bad" />}<span><strong>{c.id} {c.name}</strong><small>{c.detail}</small></span></li>)}</ul>
                        <p className="tq-muted" data-testid="p7-recall-unavail">Detection recall: {sel.validation.detection_recall.status} — {sel.validation.detection_recall.reason}</p>
                        {sel.holdout ? (
                          <div className="tq-p7-cmp" data-testid="p7-compare">
                            <p><Pill tone={sel.holdout.verdict === 'CHAMPION_RETAINED' || sel.holdout.verdict === 'NOT_ELIGIBLE' || sel.holdout.verdict === 'INSUFFICIENT_EVIDENCE' ? 'warn' : 'ok'}>{title(sel.holdout.verdict)}</Pill> {sel.holdout.reason}</p>
                            <BenchmarkChart title="Holdout false-alarm rate (lower is better)" unit="" items={[{ label: `Challenger ${sel.id}`, value: sel.holdout.challenger.false_alarm.rate }, ...(sel.holdout.champion ? [{ label: `Champion ${sel.holdout.champion.model}`, value: sel.holdout.champion.false_alarm.rate }] : [])]} />
                            <ul className="tq-p7-crit">{sel.holdout.checks.map((c) => <li key={c.id}>{c.passed ? <CheckCircle2 size={14} className="ok" /> : <XCircle size={14} className="bad" />}<span><strong>{c.id} {c.name}</strong><small>{c.detail}</small></span></li>)}</ul>
                            <p className="tq-muted">Holdout: {sel.holdout.holdout_sessions} recording(s), {sel.holdout.holdout_rows} rows. Evaluated once. Agreement between models is not ground truth.</p>
                          </div>) : <p className="tq-muted">No champion comparison yet. It uses the holdout recordings, once.</p>}
                        <div className="tq-p7-actions">
                          <button type="button" className="tq-btn" disabled={!ctl || busy === 'cmp' || !!sel.holdout} onClick={() => act('cmp', () => api.continuousCompare(mode, sel.id), 'Champion comparison complete.')} data-testid="p7-compare-btn">Compare with champion</button>
                          <button type="button" className="tq-btn" disabled={!ctl || busy === 'sh'} onClick={() => act('sh', () => api.continuousShadow(mode, sel.id), 'Passive shadow evaluation recorded.')} data-testid="p7-shadow-btn">Shadow evaluate</button>
                          {confirmAction?.type === 'activate' && confirmAction.id === sel.id ? (
                            <>
                              <button type="button" className="tq-btn tq-primary" disabled={!ctl || busy === 'act'} onClick={() => { setConfirmAction(null); act('act', () => api.continuousActivate(mode, sel.id, { reason: 'operator activation' }), 'Model activated.'); }} data-testid="p7-confirm-activate">Confirm activate</button>
                              <button type="button" className="tq-btn" disabled={busy === 'act'} onClick={() => setConfirmAction(null)} data-testid="p7-cancel-confirm">Cancel</button>
                            </>
                          ) : (
                            <button type="button" className="tq-btn tq-primary" disabled={!ctl || busy === 'act' || sel.state === 'ACTIVE' || sel.state === 'REJECTED' || !sel.holdout || !['CHALLENGER_BETTER', 'ELIGIBLE_NO_CHAMPION'].includes(sel.holdout.verdict)} onClick={() => setConfirmAction({ type: 'activate', id: sel.id })} data-testid="p7-activate-btn">Activate</button>
                          )}
                          <button type="button" className="tq-btn" disabled={!ctl || busy === 'rej' || sel.state === 'ACTIVE'} onClick={() => act('rej', () => api.continuousReject(mode, sel.id, { reason: 'operator rejected' }), 'Model rejected.')} data-testid="p7-reject-btn">Reject</button>
                          {cp && <AskCopilot selection={{ kind: 'p7_model', label: sel.id, id: sel.id }} label="Compare champion and challenger" testid="p7-ask-model" />}
                        </div>
                        {!ctl && <p className="tq-muted">Operator role required to compare, activate or reject.</p>}
                        <Disclosure summary="Limitations of this model"><ul className="tq-p7-limits">{sel.limitations.map((l) => <li key={l}>{l}</li>)}</ul></Disclosure>
                        <AdvancedDisclosure title="Artifact & dataset manifest" summary={sel.dataset_id} testId="p7-artifact-disclosure">
                          <p className="tq-muted" data-testid="p7-artifact">Artifact {sel.artifact.digest?.slice(0, 16)} · threshold z {sel.artifact.threshold_z?.toFixed?.(2)} · dataset {sel.dataset_id} ({sel.dataset_fingerprint?.slice(0, 10)})</p>
                        </AdvancedDisclosure>
                      </>)}
                  </Card>
                  <Card title="Operating-condition coverage of the selected or active model" icon={Layers} testid="p7-coverage">
                    {(sel || active)?.artifact?.bin_rows ? (
                      <BenchmarkChart title="Training rows per speed bin" digits={0} items={Object.entries((sel || active).artifact.bin_rows).map(([b, n]) => ({ label: `${Number(b) * ((sel || active).artifact.bin_rpm || 250)}–${(Number(b) + 1) * ((sel || active).artifact.bin_rpm || 250)} rpm`, value: n }))} />
                    ) : <Empty>No model selected.</Empty>}
                  </Card>
                  <Card title="Shadow evaluations" icon={Activity} testid="p7-shadow">
                    {(state?.shadow || []).length === 0 ? <Empty>No shadow evaluation yet. It scores the same live data with a candidate and the active model, passively.</Empty> : (
                      <DataTable caption="Shadow evaluations" rowKey={(r) => r.id} rows={state.shadow} columns={[
                        { key: 'id', label: 'Run' }, { key: 'candidate', label: 'Candidate' }, { key: 'status', label: 'Status', render: (r) => title(r.status) },
                        { key: 'agreement', label: 'Agreement', render: (r) => pct1(r.agreement) }, { key: 'comparable_rows', label: 'Rows' }]} />)}
                  </Card>
                </div>
              </WorkspaceSection>
              {legacyNode && (
                <WorkspaceSection
                  id="p7-reference-attestation"
                  stepLabel="Statistical reference learning"
                  title={physical ? 'Physical Statistical Reference Capture & Attestation' : 'Simulation Warm-up Attestation & Statistical Reference'}
                  badge={<Pill tone="ok">Statistical Reference Learning</Pill>}
                  helpTerm="champion_challenger"
                  summary={physical
                    ? 'Speed-bin medians/MAD healthy reference: capture and validate steady physical warm-up windows before manual activation. Separate from neural / candidate model training.'
                    : 'Speed-bin medians/MAD healthy reference & warm-up attestation: attest recorded simulation warm-up sessions, manage reference versions, and inspect the run learning dataset. Separate from neural / candidate model training.'}
                  testId="p7-attestation-section"
                >
                  {legacyNode}
                </WorkspaceSection>
              )}
            </div>
          )}

          {tab === 'history' && (
            <div className="tq-p7-stack">
              <div className="tq-p7-grid2">
                <Card title="Learning and activation history" icon={History} testid="p7-history">
                  {(state?.history || []).length === 0 ? <Empty>No learning events yet.</Empty> : (
                    <ul className="tq-p7-hist">{state.history.slice(0, 40).map((h, i) => <li key={`${h.at}-${i}`}><strong>{title(h.event)}</strong><span>{h.by}</span><small>{when(h.at)}</small></li>)}</ul>)}
                </Card>
                <Card title="Qualified knowledge" icon={Brain} testid="p7-knowledge">
                  <p className="tq-muted">Only validated model reports and qualified, non-duplicate recovery outcomes can become retrievable knowledge. Operator notes and model text cannot. This is retrieval material, not training.</p>
                  {(state?.knowledge || []).length === 0 ? <Empty>No qualified knowledge published.</Empty> : <ul className="tq-p7-hist">{state.knowledge.map((k) => <li key={k.id} data-testid={`p7-kb-${k.id}`}><strong>{k.title}</strong><span>{k.status === 'REVOKED' ? 'REVOKED' : `${k.reliability} · v${k.version || 1}`}</span><small>{k.summary}{ctl && k.status !== 'REVOKED' ? <> · <button type="button" className="tq-linkbtn" onClick={() => act(`kr-${k.id}`, () => api.continuousKnowledgeRevoke(mode, k.id, { reason: 'operator revoked' }), 'Knowledge entry revoked; it is no longer retrievable.')} data-testid={`p7-kb-revoke-${k.id}`}>Revoke</button></> : null}</small></li>)}</ul>}
                  {ctl && models[0] && <button type="button" className="tq-btn" disabled={busy === 'kb'} onClick={() => act('kb', () => api.continuousKnowledge(mode, { kind: 'model_validation', ref: (sel || models[0]).id }), 'Validation report published as knowledge.')} data-testid="p7-publish-kb">Publish {(sel || models[0]).id} validation report</button>}
                </Card>
              </div>
              <AdvancedDisclosure title="Governance policy, calibration metadata & full lineage" summary={state?.policy?.version ? `Policy ${state.policy.version} · ${state.engine}` : undefined} testId="p7-advanced-disclosure">
                <p className="tq-muted">Engine {state?.engine || '—'} · Policy {state?.policy?.version || '—'} · Minimum qualifying recordings {need} · Generated {when(state?.generated_at)}.</p>
                {state?.datasets?.[0] && (
                  <AdvancedDisclosure title="Latest dataset split manifest" summary={state.datasets[0].id} testId="p7-history-manifest">
                    <pre className="tq-p7-pre">{JSON.stringify(state.datasets[0].split_manifest, null, 1)}</pre>
                  </AdvancedDisclosure>
                )}
              </AdvancedDisclosure>
            </div>
          )}
        </TabPanel>

        </EngineeringSection>

        {state && <p className="tq-muted tq-p7-foot">Policy {state.policy?.version} · engine {state.engine} · generated {when(state.generated_at)} · <button type="button" className="tq-linkbtn" onClick={() => dl(`torqva-p7-${mode.toLowerCase()}.json`, JSON.stringify(state, null, 2), 'application/json')} data-testid="p7-export">export state JSON</button> · <button type="button" className="tq-linkbtn" onClick={async () => { try { dlPdf(await api.continuousReport(mode, 'pdf')); } catch (e) { setErr(e); } }} data-testid="p7-export-pdf">report PDF</button></p>}
      </div>
    </>
  );
}
