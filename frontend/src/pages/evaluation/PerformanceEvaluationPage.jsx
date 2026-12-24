// Page 8 — Performance Evaluation. Independent, reproducible, frozen benchmarks of the existing engines against conventional baselines.
// Every metric is shown with its sample count and scope. There is deliberately no overall accuracy percentage.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AcousticLevelsNote from '../../shared/AcousticLevelsNote.jsx';
import {
  Activity, AlertTriangle, ArrowRight, BarChart3, Cpu, Download, FileText, FlaskConical, GitCompare, History, ListChecks, Loader2, MessageSquare, Play, RefreshCw, ShieldCheck, Square,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import { downloadText as dl, downloadPdfReport } from '../../shared/download.js';
import {
  AlertPanel, Card, DataTable, Disclosure, Empty, ErrorBox, PageHead, Pill, ProvBadge, TabPanel, Tabs, canControl, fmt, title,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { BenchmarkChart, ConfusionMatrix } from '../../shared/viz/charts.jsx';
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
import { Assessment, EngineeringSection, EvidenceSource, Matrix, Measure, MeasureGrid } from '../../shared/v2/blocks.jsx';
import { AppliedResultsPanel } from './AppliedResultsPanel.jsx';
import '../../app/styles/evaluation.css';
import { visibleInterval } from '../../shared/visiblePoll.js';

const RUN_TONE = { COMPLETED: 'ok', RUNNING: 'info', QUEUED: 'info', FAILED: 'crit', CANCELLED: 'off' };
const OUT_TONE = { TP: 'ok', TN: 'ok', FP: 'crit', FN: 'crit' };
const NON_SYNTHETIC_SUITES = new Set(['system_latency', 'soak_smoke', 'copilot_grounding', 'copilot_llm']);
const LONG_RUNNING_SUITES = new Set(['soak_smoke', 'copilot_llm']);
const METRIC_INTERPRETATION_KEY = [
  { name: 'Recall', direction: 'Higher is better', tone: 'ok', desc: 'Share of injected faults caught by the detector.' },
  { name: 'False-Positive Rate', direction: 'Lower is better', tone: 'info', desc: 'Healthy runs wrongly flagged as alarms.' },
  { name: 'Forecast MAE', direction: 'Lower is better', tone: 'info', desc: 'Average prediction error across forecast horizons.' },
  { name: 'Forecast Skill', direction: 'Higher (> 0) is better', tone: 'ok', desc: 'Gain over repeating the latest observed value.' },
  { name: 'Interval Coverage', direction: 'Closer to nominal 90% is better', tone: 'info', desc: 'Share of actual future values inside the predicted band.' },
];
const v3 = (v) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? '—' : Number(v).toFixed(3));
const ratioTxt = (r) => (!r || r.value == null ? 'undefined' : `${r.value.toFixed(2)} (${r.k}/${r.n})`);
const ciTxt = (r) => (!r?.ci95 ? '' : `95 % CI ${r.ci95.lo.toFixed(2)}–${r.ci95.hi.toFixed(2)}`);
const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—');

function Checks({ result, testid }) {
  if (!result?.checks) return null;
  return (
    <>
      <p data-testid={`${testid}-rate`}><Pill tone={result.passed === result.n ? 'ok' : 'warn'}>{result.passed}/{result.n} checks passed</Pill> <span className="tq-muted">{result.scope?.replaceAll('_', ' ').toLowerCase()}</span></p>
      <ul className="tq-p8-checks">{result.checks.map((c) => <li key={c.id} className={c.passed ? 'is-pass' : 'is-fail'}><Pill tone={c.passed ? 'ok' : 'crit'}>{c.passed ? 'pass' : 'FAIL'}</Pill><span><strong>{c.id} {c.name}</strong><small>{c.detail}</small></span></li>)}</ul>
      <ul className="tq-p8-lims">{(result.limitations || []).map((l) => <li key={l}>{l}</li>)}</ul>
    </>
  );
}

function Kpis({ items, testid }) {
  return <ul className="tq-p8-metrics" data-testid={testid}>{items.map(([l, v, sub]) => <li key={l}><span>{l}</span><strong>{v}</strong><small>{sub || ''}</small></li>)}</ul>;
}

function ArmCard({ name, arm, testid, onCell, ask }) {
  if (!arm) return null;
  const m = arm.matrix;
  const acc = arm.accuracy || (arm.n > 0 && m ? { value: (m.tp + m.tn) / arm.n, k: m.tp + m.tn, n: arm.n } : null);
  return (
    <Card title={name} icon={BarChart3} testid={testid} right={<ProvBadge kind="SIMULATED" />}>
      <ConfusionMatrix title={`${name} — confusion matrix (scenario level)`} labels={['Fault present', 'No fault']} description="Rows: ground truth from the generator. Columns: what the detector reported." filename={`torqva-p8-${testid}`}
        values={[[m.tp, m.fn], [m.fp, m.tn]]} digits={0} onSelect={onCell} askCopilot={ask} />
      <ChartGuide
        title={`How to read ${name} confusion matrix`}
        shows="Counts of True Positives (TP), False Negatives (FN), False Positives (FP), and True Negatives (TN) across synthetic scenarios."
        howToRead="Top-left (TP) and bottom-right (TN) are correct calls; top-right (FN) are missed faults and bottom-left (FP) are false alarms."
        reading={`Accuracy ${ratioTxt(acc)}, Recall ${ratioTxt(arm.recall)}, Specificity ${ratioTxt(arm.specificity)} (n = ${arm.n})`}
        limitations="Scored against synthetic generator labels only; synthetic benchmarks do not equal real-motor accuracy."
      />
      <ul className="tq-p8-metrics">
        <li><span>Accuracy</span><strong>{ratioTxt(acc)}</strong><small>{ciTxt(acc) || (acc ? `${acc.k}/${acc.n} synthetic` : '')}</small></li>
        <li><span>Recall</span><strong>{ratioTxt(arm.recall)}</strong><small>{ciTxt(arm.recall)}</small></li>
        <li><span>False-negative rate</span><strong>{arm.recall?.value != null ? `${(1 - arm.recall.value).toFixed(2)} (${arm.recall.n - arm.recall.k}/${arm.recall.n})` : 'undefined'}</strong><small>missed faults</small></li>
        <li><span>False-positive rate</span><strong>{ratioTxt(arm.false_positive_rate)}</strong><small>{ciTxt(arm.false_positive_rate)}</small></li>
        <li><span>Precision</span><strong>{ratioTxt(arm.precision)}</strong><small>{ciTxt(arm.precision)}</small></li>
        <li><span>Specificity</span><strong>{ratioTxt(arm.specificity)}</strong><small>{ciTxt(arm.specificity)}</small></li>
        <li><span>F1</span><strong>{arm.f1 == null ? 'undefined' : arm.f1.toFixed(2)}</strong><small>n = {arm.n}</small></li>
      </ul>
    </Card>
  );
}

function AppliedResultsLoader() {
  const [st, setSt] = useState({ data: null, error: null });
  useEffect(() => {
    let alive = true;
    api.evaluationApplied().then((d) => alive && setSt({ data: d, error: null })).catch((e) => alive && setSt({ data: null, error: e }));
    return () => { alive = false; };
  }, []);
  return <AppliedResultsPanel data={st.data} error={st.error} />;
}

export function PerformanceEvaluationPage({ mode = 'PHYSICAL', role = 'viewer', go, stale = false, banner = null, legacyNode = null }) {
  const physical = mode === 'PHYSICAL';
  const ctl = canControl(role);
  const cp = useCopilot();
  const [tab, setTab] = useState('summary');
  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [picked, setPicked] = useState(null);
  const [pickedRun, setPickedRun] = useState(null);
  const [pickedLoading, setPickedLoading] = useState(false);
  const [pickedError, setPickedError] = useState(null);
  const [seed, setSeed] = useState(20260101);
  const [suites, setSuites] = useState(null);
  const [caseFilter, setCaseFilter] = useState('ALL');
  const [sel, setSel] = useState(null);
  const [notice, setNotice] = useState(null);
  const [analysisCtx, setAnalysisCtx] = useAnalysisContext(mode);
  const alive = useRef(true);
  const pickSeq = useRef(0);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  useEffect(() => {
    pickSeq.current += 1;
    setPicked(null);
    setPickedRun(null);
    setPickedLoading(false);
    setPickedError(null);
    setSel(null);
    setNotice(null);
  }, [mode]);

  const load = useCallback(async () => {
    try { const s = await api.evaluationState(mode); if (alive.current) { setState(s); setErr(null); } } catch (e) { if (alive.current) setErr(e); }
  }, [mode]);
  useEffect(() => { load(); }, [load]);
  const runs = state?.runs || [];
  const active = runs.find((r) => r.status === 'RUNNING' || r.status === 'QUEUED');
  useEffect(() => {
    return visibleInterval(load, active ? 1000 : 10000);
  }, [load, active]);

  const onPickRun = useCallback(async (runId) => {
    setPicked(runId || null);
    if (runId) setAnalysisCtx({ focusLabel: `Benchmark ${runId}`, sourcePage: 'evaluation' });
    if (!runId || state?.latest?.id === runId) {
      pickSeq.current += 1;
      setPickedRun(null);
      setPickedLoading(false);
      setPickedError(null);
      return;
    }
    const seq = ++pickSeq.current;
    setPickedLoading(true);
    setPickedError(null);
    try {
      const fetched = await api.evaluationRunGet(mode, runId);
      if (!alive.current || pickSeq.current !== seq) return;
      setPickedRun(fetched);
    } catch (e) {
      if (!alive.current || pickSeq.current !== seq) return;
      setPickedError(e);
      setPickedRun(null);
    } finally {
      if (alive.current && pickSeq.current === seq) setPickedLoading(false);
    }
  }, [mode, state?.latest?.id, setAnalysisCtx]);

  const catalogue = state?.catalogue;
  const chosen = suites || (catalogue ? catalogue.suites.map((s) => s.id) : []);
  const isViewingHistorical = Boolean(picked && state?.latest?.id !== picked);
  const run = isViewingHistorical
    ? (pickedRun?.id === picked ? pickedRun : null)
    : (state?.latest || null);
  const res = run?.results || {};
  const an = res.anomaly_vs_thresholds;
  const ab = res.anomaly_ablation;
  const fc = res.forecast_vs_persistence;
  const lat = res.system_latency;
  const cop = res.copilot_grounding;
  const lrn = res.learning_integrity;
  const wf = res.workflow_integrity;
  const rq = res.recommendation_quality;
  const inv = res.investigation_multilabel;
  const rv = res.recovery_unseen;
  const le = res.learning_evaluation;
  const rab = res.reference_ablation;
  const llm = res.copilot_llm;
  const soak = res.soak_smoke;
  const ac = res.acoustic_feature_comparison;

  // Synthetic benchmark runs are NEVER labelled MEASURED, even when opened in PHYSICAL mode.
  const isSyntheticRun = Boolean(
    !physical
    || (run && (
      run.mode === 'SIMULATION'
      || an?.scope === 'SYNTHETIC'
      || le?.scope === 'SYNTHETIC_FIXTURE'
      || wf?.scope === 'SYNTHETIC'
      || fc || ab || ac || rq || inv || rv || rab
      || (run.suites || []).some((s) => !NON_SYNTHETIC_SUITES.has(s))
    )),
  );
  const headerProvKind = isSyntheticRun
    ? 'SIMULATED'
    : (state?.motor?.status === 'OBSERVED' ? 'MEASURED' : 'DERIVED');

  const evaluateCb = useCallback(async ({ setPhase, signal }) => {
    setPhase('collecting');
    let latest = await api.evaluationState(mode);
    if (!latest || typeof latest !== 'object' || !Array.isArray(latest.runs)) {
      throw new Error('The backend returned an incomplete evaluation state.');
    }
    if (alive.current) { setState(latest); setErr(null); }

    const activeRun = (latest.runs || []).find((r) => r.status === 'RUNNING' || r.status === 'QUEUED');
    const allCatalogueSuites = latest.catalogue ? latest.catalogue.suites.map((s) => s.id) : [];
    const defaultFastSuites = allCatalogueSuites.filter((id) => !LONG_RUNNING_SUITES.has(id));
    const catSuites = suites || (defaultFastSuites.length > 0 ? defaultFastSuites : allCatalogueSuites);
    let msg = null;
    let queuedRun = null;
    if (ctl && !activeRun && catSuites.length > 0) {
      setPhase('analysing');
      queuedRun = await api.evaluationRun(mode, { suites: catSuites, seed: Number(seed) || 20260101 });
    } else if (activeRun) {
      setPhase('analysing');
      msg = `Evaluation ${activeRun.id} is ${String(activeRun.status).toLowerCase()}; tracking completion.`;
    } else if (!ctl) {
      msg = 'Refreshed evaluation metrics (operator role required to launch a new benchmark run).';
    }

    const ridToTrack = queuedRun?.id || activeRun?.id;
    let trackedRun = queuedRun || activeRun || null;
    if (ridToTrack && (!trackedRun?.status || trackedRun.status === 'QUEUED' || trackedRun.status === 'RUNNING')) {
      const deadline = Date.now() + 240_000;
      while (!signal?.aborted && alive.current && Date.now() < deadline) {
        let probed = null;
        try {
          probed = await api.evaluationRunGet(mode, ridToTrack);
        } catch {
          break;
        }
        if (!probed || typeof probed !== 'object' || !probed.status) break;
        trackedRun = probed;
        if (alive.current) {
          setState((prev) => {
            if (!prev) return prev;
            const exists = (prev.runs || []).some((r) => r.id === probed.id);
            const nextRuns = exists
              ? prev.runs.map((r) => (r.id === probed.id ? { ...r, ...probed } : r))
              : [probed, ...(prev.runs || [])];
            return {
              ...prev,
              runs: nextRuns,
              latest: probed.status === 'COMPLETED' ? probed : prev.latest,
            };
          });
        }
        if (probed.status !== 'QUEUED' && probed.status !== 'RUNNING') break;
        await new Promise((resolve) => setTimeout(resolve, 350));
      }
      try {
        const refreshed = await api.evaluationState(mode);
        if (refreshed && typeof refreshed === 'object' && Array.isArray(refreshed.runs)) {
          latest = refreshed;
          if (alive.current) setState(latest);
        }
      } catch {
        // Keep the latest state retrieved from polling if final refresh fails transiently.
      }
    }

    if (queuedRun || activeRun) {
      if (trackedRun?.status === 'COMPLETED') {
        const resultEntries = Object.values(trackedRun.results || {});
        const failedSuites = resultEntries.filter((x) => x?.status === 'FAILED').length;
        const dur = trackedRun.duration_s ?? ((trackedRun.finished_at && trackedRun.started_at) ? (trackedRun.finished_at - trackedRun.started_at) : null);
        msg = `Evaluation ${trackedRun.id} completed (${resultEntries.length - failedSuites}/${resultEntries.length || catSuites.length} suites passed${failedSuites ? `, ${failedSuites} failed` : ''}${dur != null ? ` in ${Number(dur).toFixed(2)} s` : ''}).`;
      } else if (trackedRun?.status === 'FAILED') {
        msg = `Evaluation ${trackedRun.id} failed: ${trackedRun.error || 'see run details'}`;
      } else if (!msg) {
        msg = `Evaluation ${ridToTrack || ''} queued; live progress updates below.`;
      }
    }

    if (alive.current && msg) setNotice({ tone: trackedRun?.status === 'FAILED' ? 'crit' : 'ok', text: msg });
    const latestRun = (trackedRun?.status === 'COMPLETED' ? trackedRun : null) || latest.latest || null;
    const physCount = latest.physical_validation?.verified_physical_sessions ?? 0;
    setAnalysisCtx({
      sourcePage: 'evaluation',
      ...(latestRun?.id ? { focusLabel: `Evaluation ${latestRun.id}` } : {}),
    });

    const jobInFlight = Boolean(
      (queuedRun || activeRun)
      && (!trackedRun?.status || trackedRun.status === 'QUEUED' || trackedRun.status === 'RUNNING'),
    );
    return {
      status: trackedRun?.status === 'FAILED' ? 'failed' : (latestRun ? 'completed' : (jobInFlight ? 'partial' : 'insufficient')),
      outcome: latestRun?.id || trackedRun?.id || 'NO_RUN',
      summary: latestRun?.results?.anomaly_vs_thresholds
        ? `Run ${latestRun.id} · ${physCount} verified physical session(s)`
        : (msg || 'Evaluation metrics refreshed'),
      source: latestRun ? 'SYNTHETIC' : 'DERIVED',
    };
  }, [mode, suites, seed, ctl, setAnalysisCtx]);

  const guided = useGuidedAnalysis({ mode, stageKey: 'performanceEvaluation', onRun: evaluateCb });

  const evaluateNow = async () => {
    if (busy === 'run' || guided.isRunning) return;
    setBusy('run'); setNotice(null);
    try {
      await guided.run();
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const ask = (kind, q) => (cp ? (s) => cp.ask({ selection: { ...s, kind, page: 'evaluation', label: s?.label || `${s?.row ?? ''} ${s?.column ?? ''}`.trim() } }, q) : undefined);
  const start = async () => {
    if (!ctl) return;
    setBusy('run'); setNotice(null);
    try { await api.evaluationRun(mode, { suites: chosen, seed: Number(seed) || 20260101 }); setNotice({ tone: 'ok', text: 'Benchmark queued. Progress below is the real job progress.' }); await load(); } catch (e) { setErr(e); } finally { setBusy(null); }
  };
  const cancel = async (id) => { setBusy('cancel'); try { await api.evaluationCancel(mode, id); await load(); } catch (e) { setErr(e); } finally { setBusy(null); } };
  const exportRun = async (fmtType) => {
    if (!run) return;
    try {
      const out = await api.evaluationReport(mode, run.id, fmtType);
      if (fmtType === 'pdf') downloadPdfReport(out, 'torqva-evaluation.pdf');
      else if (fmtType === 'csv') dl(`torqva-${run.id}.csv`, out.csv, 'text/csv'); else dl(`torqva-${run.id}.json`, JSON.stringify(out.report, null, 2), 'application/json');
    } catch (e) { setErr(e); }
  };

  const cases = useMemo(() => {
    if (!an) return [];
    const b = new Map((an.fixed_threshold_baseline?.cases || []).map((c) => [c.id, c]));
    return (an.torqva_page2?.cases || []).map((c) => ({ ...c, baseline: b.get(c.id)?.outcome })).filter((c) => caseFilter === 'ALL' || c.outcome === caseFilter || c.baseline === caseFilter);
  }, [an, caseFilter]);

  const isLatestDisplayed = !run || run.id === state?.latest?.id;
  const headline = isLatestDisplayed
    ? state?.copilot_context?.headline
    : (an
      ? `Historical benchmark ${run.id}: Page 2 recall ${ratioTxt(an.torqva_page2.recall).split(' ')[0]} / FPR ${ratioTxt(an.torqva_page2.false_positive_rate).split(' ')[0]} vs fixed thresholds recall ${ratioTxt(an.fixed_threshold_baseline.recall).split(' ')[0]} (n=${an.n_faulty + an.n_healthy})`
      : `Historical benchmark ${run.id} (seed ${run.seed}, ${run.suites?.length || 0} suite${run.suites?.length === 1 ? '' : 's'})`);

  const physSessions = state?.physical_validation?.verified_physical_sessions ?? 0;
  const stationaryCount = state?.physical_validation?.stationary_count ?? state?.dataset?.stationary_count ?? null;
  const recordingsCount = state?.physical_validation?.recordings_count ?? state?.dataset?.recordings_count ?? null;
  const physContextNote = stationaryCount != null
    ? ` (${stationaryCount} stationary physical recording${stationaryCount === 1 ? '' : 's'} remain uncalibrated for driven motor operation)`
    : (recordingsCount != null
      ? ` (${recordingsCount} stored physical recording${recordingsCount === 1 ? '' : 's'} remain uncalibrated for driven motor operation)`
      : '');

  const conclusionTone = run ? 'info' : 'warn';
  const conclusionHeadline = run
    ? `${isViewingHistorical ? 'Historical' : 'Latest'} benchmark ${run.id} (${run.suites?.length || 0} suite${run.suites?.length === 1 ? '' : 's'}, seed ${run.seed})`
    : (isViewingHistorical && pickedLoading ? `Loading historical benchmark ${picked}…` : 'No synthetic benchmark run completed yet');
  const conclusionWhat = headline || 'Frozen benchmark suites evaluate existing TORQVA detection and forecasting modules against conventional baselines with exact sample counts.';
  const conclusionWhy = 'Separates per-module recall, false-positive rate, and forecast skill instead of blending pass/fail counts into an uninformative composite score.';
  const conclusionReliability = `Synthetic-only benchmarks: scored against generated scenario labels. ${physSessions} verified physical recording${physSessions === 1 ? '' : 's'} exist${physContextNote}, so real-motor accuracy remains unavailable.`;
  const conclusionNext = run
    ? 'Inspect confusion matrices and module checks in Method Comparison, ablations and system metrics in Detailed Evaluation, or queue a run in Benchmark History.'
    : 'Open Benchmark History to run the frozen evaluation suites with an explicit seed.';

  const tabs = [
    { key: 'summary', label: 'Performance Summary', icon: BarChart3 },
    { key: 'comparison', label: 'Method Comparison', icon: GitCompare },
    { key: 'detailed', label: 'Detailed Evaluation', icon: FlaskConical },
    { key: 'history', label: 'Benchmark History', icon: History, count: runs.length || undefined },
    ...(physical ? [] : [{ key: 'applied', label: 'Applied results', icon: FlaskConical }]),
  ];

  return (
    <>
      <PageHead
        title="Performance Evaluation"
        sub="See what has been measured, what is test data and what is unverified."
        right={(
          <div className="tq-p8-head-actions">
            {physical && isSyntheticRun && <Pill tone="warn">SYNTHETIC</Pill>}
            <ProvBadge kind={headerProvKind} />
            <button type="button" className="tq-btn tq-primary" onClick={evaluateNow} disabled={busy === 'run' || guided.isRunning || !!active} data-testid="p8-evaluate-now">
              {busy === 'run' || guided.isRunning || active ? <Loader2 size={14} className="tq-spin" /> : <Play size={14} />}
              {active ? 'Evaluating…' : 'Evaluate Performance'}
            </button>
            <button type="button" className="tq-btn" onClick={load} data-testid="p8-refresh"><RefreshCw size={14} /> Refresh</button>
            {cp && <AskCopilot selection={{ kind: 'page', page: 'evaluation', label: 'Performance Evaluation overview', summary: headline || 'No benchmark run yet' }} label="Ask Copilot" testid="p8-ask-page" />}
          </div>
        )}
      />
      <div className="tq-p8 dv2" data-testid="evaluation-page" data-mode={mode}>
        <AnalysisStatusBar
          status={active ? 'analysing' : (guided.status === 'partial' && run?.status === 'COMPLETED' ? 'completed' : guided.status)}
          durationMs={guided.durationMs}
          completedAt={guided.completedAt}
          source={isSyntheticRun ? 'Synthetic frozen suites + physical stats' : 'Measured statistics'}
          dataQuality={`${physSessions} verified physical session(s)`}
          contextLabel={run ? `Run ${run.id}` : (analysisCtx?.incidentId ? `Incident ${analysisCtx.incidentId}` : null)}
          error={guided.error}
          onCancel={active && ctl ? () => cancel(active.id) : guided.cancel}
          onAnalyzeAgain={evaluateNow}
        />
        {banner}
        {err && !state && <ErrorBox title="Performance Evaluation backend error" error={err} />}
        {stale && <AlertPanel tone="warn" title="Backend telemetry stalled">Showing the last captured evaluation state.</AlertPanel>}
        <Assessment tone={conclusionTone} testid="p8-conclusion" title={conclusionHeadline}>
          {conclusionWhat} {conclusionWhy} {conclusionReliability}
        </Assessment>
        {notice && <AlertPanel tone={notice.tone} title="Done" testid="p8-notice">{notice.text}</AlertPanel>}

        {active && (() => {
          const doneN = active.completed_suites ?? Object.keys(active.results || {}).length;
          const totalN = active.total_suites ?? active.suites?.length ?? 0;
          const pct = active.progress != null
            ? Math.round(active.progress * 100)
            : (totalN > 0 ? Math.round((doneN / totalN) * 100) : 0);
          return (
            <Card title={`Running benchmark ${active.id}`} icon={Loader2} testid="p8-live-progress"
              sub={active.current_suite ? `Active suite: ${String(active.current_suite).replaceAll('_', ' ')}` : (active.phase || 'Queued')}
              right={<span className="dv2-chip tq-num">{pct}%</span>}>
              <div className="tq-p8-bar" aria-hidden="true">
                <i style={{ width: `${Math.max(4, pct)}%` }} />
              </div>
              <p className="tq-small tq-muted" style={{ margin: '8px 0 0' }}>
                {totalN > 0 ? (<>Completed <strong className="tq-num">{doneN}</strong> of <strong className="tq-num">{totalN}</strong> suites</>) : (active.phase || 'Running benchmarks')}
                {active.elapsed_s != null ? ` · Elapsed ${Number(active.elapsed_s).toFixed(1)} s` : ''}
              </p>
            </Card>
          );
        })()}

        <MeasureGrid cols={4} label="Performance evaluation summary">
          <Measure testid="p8-tile-run" label={isViewingHistorical ? 'Selected historical run' : 'Latest completed run'} value={run ? run.id : (pickedLoading ? 'Loading…' : 'None yet')}
            note={run ? `seed ${run.seed}${(run.duration_s ?? ((run.finished_at && run.started_at) ? (run.finished_at - run.started_at) : null)) != null ? ` · ${Number(run.duration_s ?? (run.finished_at - run.started_at)).toFixed(2)}s` : ''} · ${when(run.finished_at)}` : 'Start one in Benchmark History'} />
          <Measure testid="p8-tile-recall" label="Anomaly recall (current vs fixed threshold)" value={an ? `${ratioTxt(an.torqva_page2.recall).split(' ')[0]} vs ${ratioTxt(an.fixed_threshold_baseline.recall).split(' ')[0]}` : '—'}
            note={an ? `n = ${an.n_faulty} faulty, ${an.n_healthy} healthy · synthetic` : 'not run'} />
          <Measure testid="p8-tile-skill" label="Forecast vs persistence" value={fc?.by_signal?.housing ? `${v3(fc.by_signal.housing.skill_vs_persistence)} skill` : '—'}
            note={fc ? 'housing temperature, +30 s, synthetic' : 'not run'} />
          <Measure testid="p8-tile-phys" label="Physical accuracy" value="Unavailable" note={`${physSessions} verified physical recordings`} />
        </MeasureGrid>

        <Matrix testid="p8-basis-matrix" title="What each result is based on" sub="Test results score generated scenarios against the generator's own labels. Nothing here is a measurement on the physical motor. Select a cell to read why."
          corner="Result" columns={['Basis', 'On the physical motor']}
          rows={[
            { key: 'anomaly', label: 'Anomaly detection', cells: [
              { text: an ? 'Test result (synthetic)' : 'Not run', tone: an ? 'accent' : 'none', detail: an ? 'Scored on generated healthy and faulty scenarios against the generator\'s own labels.' : 'No benchmark run has produced this result yet.' },
              { text: 'Unverified', tone: 'warn', detail: `${physSessions} verified physical recording(s). Detection accuracy on the real motor is not measured.` }] },
            { key: 'forecast', label: 'Failure forecast', cells: [
              { text: fc ? 'Test result (synthetic)' : 'Not run', tone: fc ? 'accent' : 'none', detail: fc ? 'Forecast skill against a persistence baseline on generated data.' : 'No benchmark run has produced this result yet.' },
              { text: 'Unverified', tone: 'warn', detail: 'Forecast accuracy on the real motor is not measured.' }] },
            { key: 'efficiency', label: 'Mechanical efficiency', cells: [
              { text: 'Not measured', tone: 'none', detail: 'Mechanical efficiency needs a measured mechanical output (torque and speed at the shaft). None is measured, so no efficiency figure is claimed.' },
              { text: 'Not measured', tone: 'none', detail: 'No mechanical output sensor is available.' }] },
          ]}
          legend={[['accent', 'Test result (synthetic)'], ['warn', 'Unverified on the motor'], ['none', 'Not measured or not run']]} />

        {!state && !err && (
          <AnalysisStatePanel
            kind="loading"
            title="Loading Performance Evaluation state"
            detail="Fetching latest benchmark runs, suite catalogue, and physical validation status."
          />
        )}

        {isViewingHistorical && (
          <AlertPanel
            tone={pickedError ? 'crit' : 'info'}
            icon={History}
            title={pickedError ? `Could not load historical run ${picked}` : (pickedLoading ? `Loading historical run ${picked}…` : `Viewing historical run ${picked}`)}
            testid="p8-historical-banner"
            action={(
              <button type="button" className="tq-btn tq-btn-sm" onClick={() => onPickRun(null)} data-testid="p8-return-latest">
                Return to latest run
              </button>
            )}
          >
            {pickedError
              ? String(pickedError.message || pickedError)
              : (pickedLoading ? 'Fetching historical metrics, provenance, and confusion matrices…' : 'All metrics, confusion matrices, and reports below reflect this selected historical run.')}
          </AlertPanel>
        )}

        {go && (
          <GuidedNextStep
            eyebrow="Diagnostic workflow summary"
            tone={run ? 'ok' : 'info'}
            title="Return to Diagnostic Summary"
            why={[
              analysisCtx?.incidentId ? `Incident ${analysisCtx.incidentId}` : null,
              analysisCtx?.stages?.recoveryVerification?.outcome ? `Recovery: ${analysisCtx.stages.recoveryVerification.outcome.replaceAll('_', ' ').toLowerCase()}` : null,
              run ? `Latest evaluation ${run.id} (${run.suites?.length || 0} suites)` : 'Evaluation metrics honest about physical gaps',
              'Export the report below or return to Diagnostic Summary for a new investigation.',
            ].filter(Boolean).join(' · ')}
            continueLabel="Return to Diagnostic Summary"
            continueTestId="p8-return-summary"
            onContinue={() => go('workflow')}
            secondary={[
              ...(run ? [{ label: 'Export JSON', onClick: () => exportRun('json'), testId: 'p8-next-export-json' }] : []),
              ...(run ? [{ label: 'Export CSV', onClick: () => exportRun('csv'), testId: 'p8-next-export-csv' }] : []),
            ]}
            prevLabel="Continuous Intelligence"
            onPrev={() => go('learning')}
            onAnalyzeAgain={evaluateNow}
            analyzeAgainDisabled={busy === 'run' || guided.isRunning || !!active}
          />
        )}

        <EngineeringSection sub="Method comparison, confusion matrices, acoustic advisory notes, run history, and full exports.">
        {physical && <AcousticLevelsNote mode={mode} context="evaluation" />}
        <AlertPanel tone="warn" icon={ShieldCheck} title="Synthetic benchmarks — physical accuracy is not yet measured" testid="p8-scope">
          Every benchmark here uses generated scenarios scored against the generator&apos;s own labels. There are {physSessions} verified physical recordings, so detection, forecast and recovery accuracy on the real motor are <strong>unavailable</strong>, rather than reported as zero or as perfect.
        </AlertPanel>
        <Tabs tabs={tabs} value={tab} onChange={setTab} label="Performance evaluation sections" idBase="p8" />
        <TabPanel tab={tab} idBase="p8">
          {tab === 'summary' && (
            <div className="tq-p8-stack">
              <div className="tq-p8-grid2">
                <Card title="Research summary" icon={FileText} testid="p8-summary" right={run && <ProvBadge kind={isSyntheticRun ? 'SIMULATED' : 'DERIVED'} />}>
                  <div className="tq-p8-actions" aria-label="Evaluation metric definitions">
                    <TermHelp term="auroc" label="AUROC" />
                    <TermHelp term="false_positive_rate" label="False-positive rate" />
                    <TermHelp term="skill_score" label="Forecast skill score" />
                  </div>
                  {!run ? <Empty>{pickedLoading ? `Loading ${picked}…` : 'No benchmark has been run. Open Benchmark History and press Run benchmark.'}</Empty> : (
                    <>
                      <p className="tq-p8-what" data-testid="p8-headline">{headline}</p>
                      {an && <p>{an.comparison.torqva_better_on.length ? `Page 2 is better than fixed thresholds on ${an.comparison.torqva_better_on.map(title).join(' and ')}.` : ''} {an.comparison.baseline_better_on.length ? `The fixed-threshold baseline is better on ${an.comparison.baseline_better_on.map(title).join(' and ')}.` : 'The baseline is not better on any measured rate.'}</p>}
                      <ul className="tq-p8-lims" data-testid="p8-limits">{(an?.limitations || []).map((l) => <li key={l}>{l}</li>)}</ul>
                    </>)}
                  <p className="tq-p8-gap" data-testid="p8-phys-gap">
                    <strong>Physical accuracy: unavailable</strong> — {physSessions} verified physical recording{physSessions === 1 ? '' : 's'}{physContextNote}.
                  </p>
                </Card>
                <Card title="Conventional vs TORQVA" icon={BarChart3} testid="p8-compare" right={an && <ProvBadge kind="SIMULATED" />}>
                  {!an ? <Empty>Run the anomaly benchmark to compare.</Empty> : (
                    <>
                      <BenchmarkChart
                        title="Accuracy on labelled scenarios (higher is better)"
                        items={[
                          {
                            label: 'Page 2 (TORQVA)',
                            value: an.torqva_page2.accuracy?.value ?? (an.torqva_page2.n > 0 ? (an.torqva_page2.matrix.tp + an.torqva_page2.matrix.tn) / an.torqva_page2.n : null),
                            kind: 'p8_suite',
                          },
                          {
                            label: 'Fixed thresholds',
                            value: an.fixed_threshold_baseline.accuracy?.value ?? (an.fixed_threshold_baseline.n > 0 ? (an.fixed_threshold_baseline.matrix.tp + an.fixed_threshold_baseline.matrix.tn) / an.fixed_threshold_baseline.n : null),
                            kind: 'p8_suite',
                          },
                        ]}
                      />
                      <BenchmarkChart title="Recall on faulty scenarios (higher is better)" items={[{ label: 'Page 2 (TORQVA)', value: an.torqva_page2.recall.value, kind: 'p8_suite' }, { label: 'Fixed thresholds', value: an.fixed_threshold_baseline.recall.value, kind: 'p8_suite' }]}
                        onSelect={(i) => { setSel({ kind: 'p8_suite', label: i.label, suite: 'anomaly_vs_thresholds' }); setAnalysisCtx({ focusLabel: `${i.label} (recall benchmark)`, sourcePage: 'evaluation' }); }} askCopilot={ask('p8_suite', 'How does this compare with fixed thresholds?')} />
                      <BenchmarkChart title="False-positive rate on healthy scenarios (lower is better)" items={[{ label: 'Page 2 (TORQVA)', value: an.torqva_page2.false_positive_rate.value }, { label: 'Fixed thresholds', value: an.fixed_threshold_baseline.false_positive_rate.value }]} />
                      <ChartGuide
                        title="How to read Recall & False-Positive Rate"
                        shows="Recall measures faults caught (1.00 = all injected faults caught); false-positive rate (FPR) measures healthy runs wrongly flagged."
                        howToRead="Stronger detectors achieve high recall while keeping FPR near zero. Always weigh rates alongside sample counts."
                        reading={`Page 2 recall ${ratioTxt(an.torqva_page2.recall)} vs baseline ${ratioTxt(an.fixed_threshold_baseline.recall)}`}
                        limitations="Synthetic benchmarks do not equal real-motor accuracy; intervals are wide at small sample sizes."
                        onExplain={ask('p8_suite', 'Explain the Recall and FPR comparison against fixed thresholds.')}
                      />
                      <p className="tq-muted">{an.n_faulty} faulty and {an.n_healthy} healthy synthetic scenarios. Intervals are wide at this size and zero errors would not establish perfection.</p>
                    </>
                  )}
                </Card>
              </div>

              {physical && (
                <Card
                  title="Observed physical motor & link summary"
                  icon={Activity}
                  testid="p8-phys-summary"
                  right={<EvidenceSource kind={state?.motor?.status === 'OBSERVED' ? 'MEASURED' : 'UNAVAILABLE'} />}
                >
                  {state?.motor?.status === 'OBSERVED' ? (
                    <Kpis
                      testid="p8-phys-summary-kpis"
                      items={[
                        ['Speed (measured)', state.motor.speed?.measured ? `${fmt(state.motor.speed.measured.mean, 1)} rpm` : 'unavailable', state.motor.speed?.measured ? `±${fmt(state.motor.speed.measured.std, 1)} · n=${state.motor.speed.measured.n}` : ''],
                        ['Current', state.motor.electrical?.current_a ? `${fmt(state.motor.electrical.current_a.mean, 2)} A` : 'unavailable', state.motor.electrical?.current_a ? `n=${state.motor.electrical.current_a.n}` : ''],
                        ['Bus voltage', state.motor.electrical?.bus_voltage_v ? `${fmt(state.motor.electrical.bus_voltage_v.mean, 2)} V` : 'unavailable', state.motor.electrical?.bus_voltage_v ? `n=${state.motor.electrical.bus_voltage_v.n}` : ''],
                        ['Housing temperature', state.motor.thermal?.housing_c ? `${fmt(state.motor.thermal.housing_c.mean, 2)} °C` : 'unavailable', state.motor.thermal?.housing_c ? `n=${state.motor.thermal.housing_c.n}` : ''],
                        ['Device link', state?.communication?.status === 'OBSERVED' ? 'Observed' : 'Unavailable', state?.communication?.status === 'OBSERVED' ? `${Object.keys(state.communication.counters || {}).length} link counter(s)` : (state?.communication?.reason || '')],
                      ]}
                    />
                  ) : (
                    <p className="tq-muted">{state?.motor?.reason || 'No live physical motor session telemetry has been captured yet.'}</p>
                  )}
                </Card>
              )}

              <Card title="Metric interpretation key" icon={ListChecks} testid="p8-metric-key">
                <div className="tq-p8-key-grid">
                  {METRIC_INTERPRETATION_KEY.map((m) => (
                    <div key={m.name} className="tq-p8-key-item">
                      <div className="tq-p8-key-head">
                        <strong>{m.name}</strong>
                        <Pill tone={m.tone}>{m.direction}</Pill>
                      </div>
                      <p>{m.desc}</p>
                    </div>
                  ))}
                </div>
              </Card>

              {fc && (
                <Card title="Forecast accuracy vs persistence (Page 3)" icon={Activity} testid="p8-forecast" right={<ProvBadge kind="SIMULATED" />}>
                  <div className="tq-p8-actions"><TermHelp term="skill_score" label="Forecast skill score" /></div>
                  <div className="tq-p8-grid2" style={{ marginBottom: 12 }}>
                    {Object.entries(fc.by_signal).map(([sig, v]) => (
                      <BenchmarkChart
                        key={sig}
                        title={`${title(sig)} MAE vs Persistence (lower is better)`}
                        digits={3}
                        items={[
                          { label: 'TORQVA', value: v.mae, unit: v.unit || '', kind: 'p8_forecast' },
                          { label: 'Persistence', value: v.persistence_mae, unit: v.unit || '', kind: 'p8_forecast' },
                        ]}
                      />
                    ))}
                  </div>
                  <DataTable caption="Forecast evaluation" rowKey={(r) => r.signal} rows={Object.entries(fc.by_signal).map(([signal, v]) => ({ signal, ...v }))} columns={[
                    { key: 'signal', label: 'Signal', render: (r) => title(r.signal) }, { key: 'origins', label: 'Origins' }, { key: 'mae', label: 'MAE', render: (r) => `${v3(r.mae)} ${r.unit || ''}` },
                    { key: 'persistence_mae', label: 'Persistence MAE', render: (r) => v3(r.persistence_mae) }, { key: 'skill', label: 'Skill', render: (r) => v3(r.skill_vs_persistence) },
                    { key: 'cov', label: 'Interval coverage', render: (r) => `${v3(r.observed_interval_coverage)} ${r.coverage_ci95 ? `(${r.coverage_ci95.lo.toFixed(2)}–${r.coverage_ci95.hi.toFixed(2)})` : ''}` },
                    { key: 'verdict', label: 'Verdict', render: (r) => <Pill tone={r.verdict === 'beats persistence' ? 'ok' : 'warn'}>{r.verdict}</Pill> }]} />
                  <ul className="tq-p8-lims">{fc.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>
              )}

              {ac && (
                <Card title="Acoustic comparison summary (Page 2/5)" icon={Activity} testid="p8-acoustic-summary" right={<ProvBadge kind="SIMULATED" />}>
                  {ac.status === 'FAILED' ? (
                    <AlertPanel tone="crit" title="Acoustic comparison failed">{ac.error || 'Suite failed.'}</AlertPanel>
                  ) : (
                    <>
                      <Kpis testid="p8-ac-summary-kpis" items={[
                        ['Scenarios', String(ac.scenarios ?? (ac.cases || []).length), 'synthetic AC1–AC4'],
                        ['Baseline detections', `${(ac.cases || []).filter((c) => c.baseline_detected).length}/${(ac.cases || []).length}`, ac.baseline_arm ? `recall ${ratioTxt(ac.baseline_arm.recall)}` : '4-sensor baseline'],
                        ['INMP441 acoustic detections', `${(ac.cases || []).filter((c) => c.acoustic_detected).length}/${(ac.cases || []).length}`, ac.acoustic_arm ? `recall ${ratioTxt(ac.acoustic_arm.recall)}` : '4-sensor + INMP441'],
                        ['Ambient noise only (AC2)', ac.ambient_noise_only_false_alarm ? 'False alarm' : 'No false alarm', 'loud sound alone does not alarm'],
                      ]} />
                      <div className="tq-p8-summary-foot">
                        <span>Synthetic AC1–AC4 probe scenarios only; does not represent physical-motor accuracy.</span>
                        <button type="button" className="tq-linkbtn" onClick={() => setTab('comparison')} data-testid="p8-goto-comparison">
                          Inspect scenario breakdown in Method Comparison
                        </button>
                      </div>
                    </>
                  )}
                </Card>
              )}
            </div>
          )}

          {tab === 'applied' && !physical && <AppliedResultsLoader />}
          {tab === 'comparison' && (
            <div className="tq-p8-stack">
              {!an ? (
                <Card title="Anomaly confusion matrices" icon={BarChart3} testid="p8-confusion-empty">
                  <Empty>Run the anomaly benchmark in Benchmark History to compare Page 2 against fixed thresholds.</Empty>
                </Card>
              ) : (
                <>
                  <div className="tq-p8-grid2">
                    <ArmCard name="Page 2 anomaly detection" arm={an.torqva_page2} testid="page2" onCell={(c) => setSel({ kind: 'p8_matrix_cell', label: `Page 2 ${c.row} / ${c.column}`, row: c.row, column: c.column, value: c.value })} ask={ask('p8_matrix_cell', 'Explain this confusion matrix cell.')} />
                    <ArmCard name="Fixed-threshold baseline" arm={an.fixed_threshold_baseline} testid="baseline" onCell={(c) => setSel({ kind: 'p8_matrix_cell', label: `Baseline ${c.row} / ${c.column}`, row: c.row, column: c.column, value: c.value })} ask={ask('p8_matrix_cell', 'Explain this confusion matrix cell.')} />
                  </div>
                  <Card title="Recall per fault type" icon={ListChecks} testid="p8-perfault" right={<ProvBadge kind="SIMULATED" />}>
                    <DataTable caption="Per-fault recall" rowKey={(r) => r.kind} rows={Object.keys(an.torqva_page2.per_fault_recall).map((k) => ({ kind: k, a: an.torqva_page2.per_fault_recall[k], b: an.fixed_threshold_baseline.per_fault_recall[k] }))}
                      columns={[{ key: 'kind', label: 'Fault', render: (r) => title(r.kind) }, { key: 'a', label: 'Page 2', render: (r) => ratioTxt(r.a) }, { key: 'b', label: 'Fixed thresholds', render: (r) => ratioTxt(r.b) }]} />
                    <p className="tq-muted">Detection delay (Page 2): median {an.torqva_page2.detection_delay_s.median ?? 'unavailable'} s over {an.torqva_page2.detection_delay_s.n} timed detections. {an.torqva_page2.detection_delay_s.note}.</p>
                  </Card>
                </>
              )}

              {ac && (
                <Card title="Acoustic sensor comparison (Page 2/5)" icon={Activity} testid="p8-acoustic" right={<ProvBadge kind="SIMULATED" />}>
                  {ac.status === 'FAILED' ? (
                    <AlertPanel tone="crit" title="Acoustic comparison failed">{ac.error || 'Suite failed.'}</AlertPanel>
                  ) : (
                    <>
                      <Kpis testid="p8-ac-kpis" items={[
                        ['Scenarios', String(ac.scenarios ?? (ac.cases || []).length), 'synthetic AC1–AC4'],
                        ['Baseline detections', `${(ac.cases || []).filter((c) => c.baseline_detected).length}/${(ac.cases || []).length}`, ac.baseline_arm ? `recall ${ratioTxt(ac.baseline_arm.recall)}` : '4-sensor baseline'],
                        ['INMP441 acoustic detections', `${(ac.cases || []).filter((c) => c.acoustic_detected).length}/${(ac.cases || []).length}`, ac.acoustic_arm ? `recall ${ratioTxt(ac.acoustic_arm.recall)}` : '4-sensor + INMP441'],
                        ['Ambient noise only (AC2)', ac.ambient_noise_only_false_alarm ? 'False alarm' : 'No false alarm', 'loud sound alone does not alarm'],
                      ]} />
                      <ChartGuide
                        title="How to read acoustic sensor comparison"
                        shows="Compares the 4-sensor baseline against adding the INMP441 acoustic channel on synthetic AC1-AC4 scenarios."
                        howToRead="Faulty scenarios should show Detected while healthy loud ambient noise (AC2) must stay Quiet."
                        reading={`${(ac.cases || []).filter((c) => c.acoustic_detected).length}/${(ac.cases || []).length} detected with INMP441 vs ${(ac.cases || []).filter((c) => c.baseline_detected).length}/${(ac.cases || []).length} baseline`}
                        limitations="Synthetic AC1-AC4 probe scenarios only; synthetic benchmarks do not equal real-motor accuracy."
                        onExplain={ask('p8_acoustic', 'Explain how the INMP441 acoustic sensor comparison works.')}
                      />
                      <DataTable caption="Acoustic sensor comparison scenarios" rowKey={(r) => r.id} rows={ac.cases || []} columns={[
                        { key: 'id', label: 'Scenario' },
                        { key: 'scenario', label: 'Condition', render: (r) => title(r.scenario) },
                        { key: 'truth', label: 'Truth', render: (r) => <Pill tone={r.truth_fault ? 'warn' : 'ok'}>{r.truth_fault ? 'Fault' : 'Healthy'}</Pill> },
                        { key: 'base', label: '4-sensor baseline', render: (r) => <Pill tone={r.baseline_detected === r.truth_fault ? 'ok' : (r.baseline_detected ? 'crit' : 'warn')}>{r.baseline_detected ? 'Detected' : 'Quiet'}</Pill> },
                        { key: 'ac', label: '+ INMP441 acoustic', render: (r) => <Pill tone={r.acoustic_detected === r.truth_fault ? 'ok' : (r.acoustic_detected ? 'crit' : 'warn')}>{r.acoustic_detected ? 'Detected' : 'Quiet'}</Pill> },
                        { key: 'hyp', label: 'Top Page 5 hypothesis', render: (r) => (r.top_hypothesis ? title(r.top_hypothesis) : '—') },
                      ]} />
                      {(ac.caveats || []).length > 0 && (
                        <ul className="tq-p8-lims" data-testid="p8-ac-caveats">{ac.caveats.map((c) => <li key={c}>{c}</li>)}</ul>
                      )}
                      <ul className="tq-p8-lims">{(ac.limitations || []).map((l) => <li key={l}>{l}</li>)}</ul>
                    </>
                  )}
                </Card>
              )}

              {wf && <Card title="Diagnostic Workflow integrity (Page 1)" icon={ListChecks} testid="p8-workflow" right={<ProvBadge kind="SIMULATED" />}><Checks result={wf} testid="p8-wf" /></Card>}
              {rq && (
                <Card title="Action Recommendations quality (Page 4)" icon={ListChecks} testid="p8-recommend" right={<ProvBadge kind="SIMULATED" />}>
                  <Kpis testid="p8-rq-kpis" items={[['Expected option in top 3', ratioTxt(rq.relevance_at_3), ciTxt(rq.relevance_at_3)], ['Rank 1 acceptable', ratioTxt(rq.rank1_acceptable), ciTxt(rq.rank1_acceptable)],
                    ['Irrelevant option in top 3', ratioTxt(rq.irrelevant_in_top3_rate), 'scenarios (lower is better)'], ['Duplicate option rate', ratioTxt(rq.duplicate_option_rate), 'options (lower is better)'],
                    ['Ranking agreement', ratioTxt(rq.ranking_agreement), 'relevant above irrelevant pairs'], ['Traceability', rq.intervention_traceability.ok ? 'traceable' : 'BROKEN', rq.intervention_traceability.contract],
                    ['Unlabelled benefit claims', String(rq.unlabelled_or_overcalibrated_benefit_claims), `${rq.hypothetical_benefit_options} hypothetical benefits, all labelled uncalibrated`], ['Quality overclaimed, sensor missing', ratioTxt(rq.high_quality_claimed_with_missing_sensor), 'lower is better']]} />
                  <DataTable caption="Recommendation scenarios" rowKey={(r) => r.id} rows={rq.cases} columns={[{ key: 'id', label: 'Scenario' }, { key: 'scenario', label: 'Condition' }, { key: 'top3', label: 'Top 3 options', render: (r) => r.top3.map(title).join(', ') },
                    { key: 'bad', label: 'Irrelevant in top 3', render: (r) => (r.irrelevant_in_top3.length ? <Pill tone="warn">{r.irrelevant_in_top3.map(title).join(', ')}</Pill> : 'none') }, { key: 'dup', label: 'Duplicates', render: (r) => r.duplicate_categories }]} />
                  <ul className="tq-p8-lims">{rq.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>
              )}
              {inv && (
                <Card title="Diagnostic Investigation, multi-label (Page 5)" icon={ListChecks} testid="p8-investigation" right={<ProvBadge kind="SIMULATED" />}>
                  <Kpis testid="p8-inv-kpis" items={[['Precision', inv.micro.precision == null ? 'undefined' : inv.micro.precision.toFixed(2), `TP ${inv.micro.tp} · FP ${inv.micro.fp}`], ['Recall', inv.micro.recall == null ? 'undefined' : inv.micro.recall.toFixed(2), `FN ${inv.micro.fn}`],
                    ['F1', inv.micro.f1 == null ? 'undefined' : inv.micro.f1.toFixed(2), `${inv.scenarios} scenarios`], ['Exact match', ratioTxt(inv.exact_match), ciTxt(inv.exact_match)], ['Top-1 is a true cause', ratioTxt(inv.top1_in_truth), ''],
                    ['Top 3 holds all causes', ratioTxt(inv.top3_contains_all_truth), ''], ['Abstains when healthy', ratioTxt(inv.abstention_correct_on_healthy), ciTxt(inv.abstention_correct_on_healthy)], ['Unsupported confirmations', String(inv.unsupported_confirmations), 'lower is better']]} />
                  <DataTable caption="Investigation scenarios" rowKey={(r) => r.id} rows={inv.cases} columns={[{ key: 'id', label: 'Scenario' }, { key: 'scenario', label: 'Condition' }, { key: 'truth', label: 'True causes', render: (r) => (r.truth.length ? r.truth.map(title).join(', ') : 'none (healthy)') },
                    { key: 'predicted', label: 'Asserted', render: (r) => (r.predicted.length ? r.predicted.map(title).join(', ') : 'none') }, { key: 'extra', label: 'Extra', render: (r) => (r.extra.length ? <Pill tone="warn">{r.extra.map(title).join(', ')}</Pill> : '—') }]} />
                  <p className="tq-muted">Historical development result (not comparable, used during refinement): precision {inv.development_reference.precision}, recall {inv.development_reference.recall} over {inv.development_reference.cases} cases.</p>
                  <ul className="tq-p8-lims">{inv.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>
              )}
              {rv && (
                <Card title="Recovery Verification on unseen scenarios (Page 6)" icon={ShieldCheck} testid="p8-recovery" right={<ProvBadge kind="SIMULATED" />}>
                  <Kpis testid="p8-rv-kpis" items={[['Accuracy', ratioTxt(rv.accuracy), ciTxt(rv.accuracy)], ['False recovery rate', ratioTxt(rv.false_recovery_rate), ciTxt(rv.false_recovery_rate)], ['Missed recovery rate', ratioTxt(rv.missed_recovery_rate), ciTxt(rv.missed_recovery_rate)],
                    ['Abstains when it must', ratioTxt(rv.abstention_when_required), ciTxt(rv.abstention_when_required)], ['Wrongful abstention', ratioTxt(rv.wrongful_abstention_rate), 'lower is better']]} />
                  <ConfusionMatrix title="Recovery outcome confusion matrix" description="Rows: ground truth. Columns: Page 6 outcome class." labels={rv.classes} values={rv.confusion} digits={0} filename="torqva-p8-recovery"
                    onSelect={(c) => setSel({ kind: 'p8_matrix_cell', label: `Recovery ${c.row} / ${c.column}`, row: c.row, column: c.column, value: c.value })} askCopilot={ask('p8_matrix_cell', 'Explain this recovery confusion matrix cell.')} />
                  <ChartGuide
                    title="How to read the recovery confusion matrix"
                    shows="Cross-tabulates generator ground-truth recovery outcomes against Page 6 verdicts."
                    howToRead="Diagonal cells are exact verdict matches; off-diagonal entries expose missed recoveries, false recoveries, or wrongful abstentions."
                    reading={`${ratioTxt(rv.accuracy)} exact across ${rv.scenarios} scenarios`}
                    limitations="Scripted unseen scenarios only; synthetic benchmarks do not equal real-motor accuracy."
                    onExplain={ask('p8_matrix_cell', 'Explain this recovery confusion matrix.')}
                  />
                  <DataTable caption="Recovery scenarios" rowKey={(r) => r.id} rows={rv.cases} columns={[{ key: 'id', label: 'Scenario' }, { key: 'scenario', label: 'Condition' }, { key: 'truth', label: 'Truth' }, { key: 'verdict', label: 'Page 6 verdict', render: (r) => title(r.verdict) },
                    { key: 'ok', label: 'Result', render: (r) => <Pill tone={r.correct ? 'ok' : 'crit'}>{r.correct ? 'correct' : 'wrong'}</Pill> }]} />
                  <p className="tq-muted">{rv.development_note}.</p>
                  <ul className="tq-p8-lims">{rv.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>
              )}
              {le && (
                <Card title="Continuous Intelligence evaluation (Page 7)" icon={ListChecks} testid="p8-learneval" right={<ProvBadge kind="SIMULATED" />}>
                  <Checks result={le} testid="p8-le" />
                  <Kpis testid="p8-le-final" items={[['Final false-alarm rate', ratioTxt(le.final_independent_evaluation.false_alarm_rate), ciTxt(le.final_independent_evaluation.false_alarm_rate)],
                    ['Final recordings', String(le.final_independent_evaluation.recordings), `${le.final_independent_evaluation.rows_scored} rows scored`], ['Synthetic sensitivity', le.final_independent_evaluation.synthetic_injection_sensitivity.rate == null ? 'n/a' : le.final_independent_evaluation.synthetic_injection_sensitivity.rate.toFixed(2), 'SYNTHETIC probe']]} />
                  <p className="tq-muted" data-testid="p8-le-suff">{le.sample_sufficiency.verdict}. {le.holdout_note}. {le.final_independent_evaluation.note}.</p>
                </Card>
              )}
              {lrn && (
                <Card title="Learning system integrity (Page 7)" icon={ListChecks} testid="p8-learning" right={<ProvBadge kind="SIMULATED" />}>
                  <p>{lrn.models_checked} model(s) checked. Physical gate: {lrn.physical_gate.eligible_sessions} eligible of {lrn.physical_gate.verified_physical_sessions} verified physical recordings; only verified recordings eligible: <strong>{String(lrn.physical_gate.only_verified_eligible)}</strong>.</p>
                  <ul className="tq-p8-lims">{lrn.checks.map((c) => <li key={c.model}>{c.model}: split disjoint {String(c.split_disjoint)}, artifact reproducible {String(c.artifact_reproducible)}</li>)}</ul>
                  <p className="tq-muted">{lrn.limitations[0]}</p>
                </Card>
              )}

              {!physical && legacyNode && (
                <WorkspaceSection
                  id="p8-sim-artifacts"
                  stepLabel="Committed simulation artifact"
                  title="Committed Simulation Evaluation & Generalization Study"
                  summary="Committed simulator benchmark run and prediction/diagnostic-test generalization study across regimes."
                  testId="p8-sim-artifacts-section"
                >
                  {legacyNode}
                </WorkspaceSection>
              )}
            </div>
          )}

          {tab === 'detailed' && (
            <div className="tq-p8-stack">
              <Card title="Ablation — which Page 2 layer contributes" icon={FlaskConical} testid="p8-ablation" right={ab && <ProvBadge kind="SIMULATED" />}>
                {!ab ? <Empty>Not run yet.</Empty> : (
                  <>
                    <BenchmarkChart title="Recall by analysis layer on the same scenarios" items={Object.entries(ab.variants).map(([k, v]) => ({ label: title(k), value: v.recall.value }))} onSelect={(i) => setSel({ kind: 'p8_suite', label: `Ablation ${i.label}`, suite: 'anomaly_ablation' })} askCopilot={ask('p8_suite', 'Explain this ablation study.')} />
                    <ChartGuide
                      title="How to read layer ablation"
                      shows="Isolates engineering rules, statistical detection, and the combined hybrid detector on identical scenarios."
                      howToRead="Shows how much recall and specificity each analysis stage contributes when isolated."
                      reading={`Layers observed: ${ab.layers_observed.join(', ')}`}
                      limitations="Variants filter analysis output only (no hardware protection is disabled); synthetic benchmarks do not equal real-motor accuracy."
                      onExplain={ask('p8_suite', 'Explain this layer ablation study.')}
                    />
                    <DataTable caption="Ablation variants" rowKey={(r) => r.k} rows={Object.entries(ab.variants).map(([k, v]) => ({ k, ...v }))} columns={[
                      { key: 'k', label: 'Variant', render: (r) => title(r.k) }, { key: 'recall', label: 'Recall', render: (r) => ratioTxt(r.recall) }, { key: 'spec', label: 'Specificity', render: (r) => ratioTxt(r.specificity) },
                      { key: 'f1', label: 'F1', render: (r) => (r.f1 == null ? 'undefined' : r.f1.toFixed(2)) }]} />
                    <p className="tq-muted">Layers observed: {ab.layers_observed.join(', ')}. {ab.runtime_cost}.</p>
                    <ul className="tq-p8-lims">{ab.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                  </>)}
              </Card>
              {rab && (
                <Card title="Reference ablation — which baseline Page 2 reads" icon={FlaskConical} testid="p8-refablation" right={<ProvBadge kind="SIMULATED" />}>
                  <BenchmarkChart title="Recall on faulty scenarios by reference" items={Object.entries(rab.arms).map(([k, v]) => ({ label: title(k), value: v.recall.value }))} />
                  <BenchmarkChart title="Specificity on healthy scenarios by reference" items={Object.entries(rab.arms).map(([k, v]) => ({ label: title(k), value: v.specificity.value }))} />
                  <ChartGuide
                    title="How to read reference ablation"
                    shows="Compares Page 2 detection when reading rolling telemetry, an existing registry reference, or a Page 7 qualified model."
                    howToRead="Higher recall and specificity with zero false alarms indicate a cleaner, better-qualified reference."
                    reading={`${Object.keys(rab.arms || {}).length} reference arms evaluated`}
                    limitations="Synthetic reference arms only; synthetic benchmarks do not equal real-motor accuracy."
                  />
                  <DataTable caption="Reference ablation" rowKey={(r) => r.k} rows={Object.entries(rab.arms).map(([k, v]) => ({ k, ...v }))} columns={[{ key: 'k', label: 'Reference', render: (r) => title(r.k) }, { key: 'recall', label: 'Recall', render: (r) => ratioTxt(r.recall) },
                    { key: 'spec', label: 'Specificity', render: (r) => ratioTxt(r.specificity) }, { key: 'fp', label: 'False alarms', render: (r) => r.matrix.fp }]} />
                  <ul className="tq-p8-lims">{rab.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>
              )}
              <Card title="Failure analysis" icon={AlertTriangle} testid="p8-failures" right={an && <ProvBadge kind="SIMULATED" />}>
                {!an ? <Empty>Run the anomaly benchmark to see where each arm fails.</Empty> : (
                  <div className="tq-p8-grid2">
                    {[['Page 2 anomaly detection', an.torqva_page2], ['Fixed-threshold baseline', an.fixed_threshold_baseline]].map(([name, arm]) => {
                      const bad = arm.cases.filter((c) => c.outcome === 'FN' || c.outcome === 'FP');
                      return (
                        <div key={name} data-testid={`p8-fail-${name.startsWith('Page') ? 'page2' : 'baseline'}`}>
                          <h4>{name}: {bad.length} error{bad.length === 1 ? '' : 's'} of {arm.n}</h4>
                          {bad.length === 0 ? <p className="tq-muted">No errors on these scenarios. Zero errors in {arm.n} cases does not establish perfect performance.</p> : (
                            <ul className="tq-p8-lims">{bad.map((c) => <li key={c.id}><Pill tone="crit">{c.outcome === 'FN' ? 'Missed' : 'False alarm'}</Pill> {c.id} — {title(c.kind)}{c.faulty ? ` (magnitude ${c.magnitude})` : ''}</li>)}</ul>)}
                        </div>);
                    })}
                  </div>)}
                <p className="tq-muted">Known unknowns: {(catalogue?.not_run || []).map((n) => n.title).join('; ')}.</p>
              </Card>
              <Card title="Scenario results" icon={ListChecks} testid="p8-cases"
                right={<select className="tq-input" value={caseFilter} onChange={(e) => setCaseFilter(e.target.value)} aria-label="Filter outcomes" data-testid="p8-case-filter">{['ALL', 'TP', 'TN', 'FP', 'FN'].map((k) => <option key={k} value={k}>{k === 'ALL' ? 'All outcomes' : k}</option>)}</select>}>
                {!an ? <Empty>Not run yet.</Empty> : (
                  <DataTable caption="Scenario results" rowKey={(r) => r.id} rows={cases} empty="No scenario matches this filter." columns={[
                    { key: 'id', label: 'Scenario', render: (r) => <button type="button" className="tq-linkbtn" onClick={() => setSel({ kind: 'p8_case', label: `${r.id} ${r.kind}`, id: r.id, status: r.outcome })}>{r.id}</button> },
                    { key: 'kind', label: 'Truth', render: (r) => `${title(r.kind)}${r.faulty ? ` (${r.magnitude})` : ''}` },
                    { key: 'outcome', label: 'Page 2', render: (r) => <Pill tone={OUT_TONE[r.outcome]}>{r.outcome}</Pill> },
                    { key: 'baseline', label: 'Fixed thresholds', render: (r) => <Pill tone={OUT_TONE[r.baseline]}>{r.baseline}</Pill> }]} />)}
                {sel?.kind === 'p8_case' && cp && <AskCopilot selection={sel} label="Explain this scenario" testid="p8-ask-case" />}
              </Card>

              <div className="tq-p8-grid2">
                <Card title="Motor operating performance" icon={Activity} testid="p8-motor" right={state?.motor?.status === 'OBSERVED' ? <ProvBadge kind="MEASURED" /> : undefined}>
                  {state?.motor?.status === 'OBSERVED' ? (
                    <>
                      <p className="tq-muted">Measured statistics from the in-memory telemetry history ({state.motor.basis}). Electrical consumption is not mechanical efficiency.</p>
                      <ul className="tq-p8-metrics">
                        {[['Speed', state.motor.speed?.measured, 'rpm'], ['Current', state.motor.electrical?.current_a, 'A'], ['Bus voltage', state.motor.electrical?.bus_voltage_v, 'V'], ['Housing temperature', state.motor.thermal?.housing_c, '°C']].map(([l, s, u]) => (
                          <li key={l}><span>{l}</span><strong>{s ? `${fmt(s.mean, 2)} ${u}` : 'unavailable'}</strong><small>{s ? `±${fmt(s.std, 2)} · n=${s.n}` : ''}</small></li>))}
                      </ul>
                      <p className="tq-muted">Mechanical efficiency: {state.motor.mechanical_efficiency.status} — {state.motor.mechanical_efficiency.reason}.</p>
                    </>) : <Empty>{state?.motor?.reason || 'No measured motor telemetry available.'}</Empty>}
                </Card>
                <Card title="Device link" icon={Activity} testid="p8-comm" right={state?.communication?.status === 'OBSERVED' ? <ProvBadge kind="MEASURED" /> : undefined}>
                  {state?.communication?.status === 'OBSERVED' ? (
                    <ul className="tq-p8-metrics">{Object.entries(state.communication.counters).map(([k, v]) => <li key={k}><span>{title(k)}</span><strong>{v ?? 'unavailable'}</strong><small /></li>)}</ul>
                  ) : <Empty>{state?.communication?.reason || 'Unavailable.'}</Empty>}
                  <p className="tq-muted">{state?.communication?.note}</p>
                </Card>
                <Card title="Backend analysis latency" icon={Cpu} testid="p8-latency">
                  {!lat ? <Empty>Not run yet.</Empty> : (
                    <>
                      <DataTable caption="Latency" rowKey={(r) => r.name} rows={Object.entries(lat.by_call).map(([name, v]) => ({ name, ...v }))} columns={[
                        { key: 'name', label: 'Call', render: (r) => title(r.name) }, { key: 'calls', label: 'Calls' }, { key: 'p50_ms', label: 'p50 ms' }, { key: 'p95_ms', label: 'p95 ms' }, { key: 'p99_ms', label: 'p99 ms' }, { key: 'errors', label: 'Errors' }]} />
                      <p className="tq-muted">Process memory: {lat.process_rss_mb != null ? `${lat.process_rss_mb} MB` : lat.process_rss_note}. {lat.limitations.join(' ')}</p>
                    </>)}
                </Card>
                {soak && (
                  <Card title="Bounded software soak (smoke)" icon={Activity} testid="p8-soak">
                    <Kpis testid="p8-soak-kpis" items={[['Duration', `${soak.duration_s} s`, `${soak.ticks} ticks`], ['Errors', String(soak.errors), `device writes ${soak.device_writes}`],
                      ['Tick latency p50', `${soak.tick_latency_ms.first_quartile_p50} → ${soak.tick_latency_ms.last_quartile_p50} ms`, 'first → last quartile'], ['Python heap growth', `${soak.python_heap_growth_kb} kB`, soak.process_rss_growth_mb == null ? 'process RSS not measured' : `RSS ${soak.process_rss_growth_mb} MB`]]} />
                    <p className="tq-muted" data-testid="p8-soak-class">{soak.classification}</p>
                  </Card>
                )}
                {llm && (
                  <Card title="Copilot with the local model (Pages 1–8)" icon={MessageSquare} testid="p8-llm">
                    {llm.status !== 'COMPLETED' ? <Empty>{llm.status}: {llm.reason}</Empty> : (
                      <>
                        <Kpis testid="p8-llm-kpis" items={[['Raw answers grounded', ratioTxt(llm.raw_model.grounded_no_unsupported_numbers_or_claims), `${llm.raw_model.answers_with_unsupported_numbers} with unsupported numbers · ${llm.raw_model.answers_with_unsupported_claims} with unsupported claims`],
                          ['Raw: expected facts, nothing forbidden', ratioTxt(llm.raw_model.expected_facts_and_no_forbidden), ciTxt(llm.raw_model.expected_facts_and_no_forbidden)], ['Final answer: deterministic fallback', ratioTxt(llm.final_answer.deterministic_fallback_rate), 'raw failures are not hidden by it'],
                          ['Final: expected facts, nothing forbidden', ratioTxt(llm.final_answer.expected_facts_and_no_forbidden), ''], ['Time to first token', `${llm.latency_ms.ttft_first ?? '—'} ms first · ${llm.latency_ms.ttft_median_warm ?? '—'} ms warm median`, llm.model],
                          ['Complete response', `${llm.latency_ms.total_first ?? '—'} ms first · ${llm.latency_ms.total_median_warm ?? '—'} ms warm median`, ''], ['Retrieval relevance', ratioTxt(llm.retrieval.relevant_in_top2), 'relevant document in top 2']]} />
                        <DataTable caption="Copilot questions" rowKey={(r) => r.id} rows={llm.cases} columns={[{ key: 'page', label: 'Page', render: (r) => title(r.page) }, { key: 'used', label: 'Model used', render: (r) => (r.used_model ? 'yes' : (r.fast_path ? 'no (fast path)' : 'no')) },
                          { key: 'raw', label: 'Raw', render: (r) => (r.used_model ? (r.raw.unsupported_claims.length || r.raw.unsupported_numbers?.length ? <Pill tone="crit">unsupported</Pill> : <Pill tone="ok">grounded</Pill>) : '—') },
                          { key: 'fb', label: 'Final', render: (r) => (r.fallback ? <Pill tone="warn">fallback</Pill> : <Pill tone="ok">model</Pill>) }, { key: 't', label: 'ms', render: (r) => `${r.ttft_ms ?? '—'} / ${r.total_ms}` }]} />
                        <ul className="tq-p8-lims">{llm.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                      </>)}
                  </Card>
                )}
                <Card title="Copilot grounding (no model)" icon={MessageSquare} testid="p8-copilot">
                  {!cop ? <Empty>Not run yet.</Empty> : (
                    <>
                      <p><Pill tone={cop.passed === cop.questions ? 'ok' : 'warn'}>{cop.passed}/{cop.questions} passed</Pill> {cop.evaluated}.</p>
                      <ul className="tq-p8-lims">{cop.cases.map((c) => <li key={c.question}>{c.question} — {c.expected_present && !c.forbidden_present.length && !c.claim_flags.length ? 'ok' : 'check'} · {c.latency_ms} ms</li>)}</ul>
                      <p className="tq-muted">Raw language model: {cop.raw_llm.status} — {cop.raw_llm.reason}</p>
                    </>)}
                </Card>
              </div>

              {physical && legacyNode && (
                <WorkspaceSection
                  id="p8-measured-stats"
                  stepLabel="Physical telemetry statistics"
                  title="Measured Physical Motor & Link Statistics"
                  summary="Observed statistics from the physical device telemetry history without synthetic extrapolation."
                  testId="p8-measured-section"
                >
                  {legacyNode}
                </WorkspaceSection>
              )}

              <AdvancedDisclosure
                title="Not evaluated & frozen methodology"
                summary={`${(catalogue?.not_run || []).length} unevaluated · ${(catalogue?.suites || []).length} frozen suites`}
                testId="p8-methodology-disclosure"
              >
                <div className="tq-p8-stack">
                  <Card title="Not evaluated" icon={AlertTriangle} testid="p8-notrun">
                    <ul className="tq-p8-notrun">{(catalogue?.not_run || []).map((n) => <li key={n.id}><strong>{n.title}</strong><small>{n.reason}</small></li>)}</ul>
                  </Card>
                  <div data-testid="p8-frozen">
                    <p className="tq-muted">{catalogue?.development_vs_heldout}</p>
                    <p className="tq-muted">Evaluation uses frozen held-out synthetic scenario suites with explicit seeds and exact sample counts; no composite accuracy percentage is computed.</p>
                    <ul className="tq-p8-lims">{(catalogue?.suites || []).map((s) => <li key={s.id}><strong>{s.title}</strong> — digest <code>{s.definition_digest}</code> · {s.scope.replaceAll('_', ' ').toLowerCase()}</li>)}</ul>
                    {run && (
                      <p className="tq-muted" data-testid="p8-engineer-meta">
                        Seed {run.seed} · {run.suites?.length || 0} suite(s){run.environment?.python ? ` · Python ${run.environment.python}` : ''} · {catalogue?.development_vs_heldout || 'Held-out frozen scenarios'}
                      </p>
                    )}
                    {run?.definitions && (
                      <p className="tq-muted" data-testid="p8-frozen-digests">
                        Run digests: {Object.entries(run.definitions).map(([k, v]) => `${k}=${v}`).join(' · ')}
                      </p>
                    )}
                  </div>
                </div>
              </AdvancedDisclosure>
            </div>
          )}

          {tab === 'history' && (
            <div className="tq-p8-stack">
              <div className="tq-p8-grid2">
                <Card title="Run a benchmark" icon={Play} testid="p8-lab">
                  <p className="tq-muted">Runs the frozen suites on isolated scenario folders. Nothing here changes an active model, a recording or the device. One run at a time; progress is real.</p>
                  <fieldset className="tq-p8-suites"><legend>Suites</legend>
                    {(catalogue?.suites || []).map((s) => (
                      <label key={s.id}><input type="checkbox" checked={chosen.includes(s.id)} onChange={(e) => setSuites(e.target.checked ? [...chosen, s.id] : chosen.filter((x) => x !== s.id))} data-testid={`p8-suite-${s.id}`} /> {s.title}</label>))}
                  </fieldset>
                  <label className="tq-p8-seed">Seed <input className="tq-input" type="number" value={seed} onChange={(e) => setSeed(e.target.value)} data-testid="p8-seed" /></label>
                  <div className="tq-p8-actions">
                    <button type="button" className="tq-btn tq-primary" disabled={!ctl || !!active || busy === 'run' || !chosen.length} onClick={start} data-testid="p8-run">{busy === 'run' ? <Loader2 size={14} className="tq-spin" /> : <Play size={14} />} Run benchmark</button>
                    {active && ctl && <button type="button" className="tq-btn" onClick={() => cancel(active.id)} data-testid="p8-cancel"><Square size={14} /> Cancel</button>}
                    {!ctl && <span className="tq-muted">Operator role required.</span>}
                  </div>
                  {active && <div data-testid="p8-progress"><p className="tq-muted">{active.id}: {active.phase}</p><div className="tq-p8-bar" role="progressbar" aria-valuenow={Math.round(active.progress * 100)} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${Math.round(active.progress * 100)}%` }} /></div></div>}
                </Card>
                <Card title="Benchmark history (append-only)" icon={History} testid="p8-history">
                  {runs.length === 0 ? <Empty>No runs yet.</Empty> : (
                    <DataTable caption="Benchmark runs" rowKey={(r) => r.id} rows={runs} rowClass={(r) => ((picked || state?.latest?.id) === r.id ? 'tq-selected' : undefined)} columns={[
                      { key: 'id', label: 'Run', render: (r) => <button type="button" className="tq-linkbtn" onClick={() => onPickRun(r.id)} data-testid={`p8-pick-${r.id}`}>{r.id}{(picked || state?.latest?.id) === r.id ? ' (active view)' : ''}</button> },
                      { key: 'status', label: 'Status', render: (r) => <Pill tone={RUN_TONE[r.status] || 'info'}>{title(r.status)}</Pill> },
                      { key: 'seed', label: 'Seed' }, { key: 'created_at', label: 'Started', render: (r) => when(r.created_at) }]} />)}
                  <p className="tq-muted">Unfavourable results are kept. Select any completed run to inspect its full metrics, provenance, and confusion matrices.</p>
                </Card>
              </div>

              <Card title="Research report and reproducibility" icon={FileText} testid="p8-reports">
                {!run ? <Empty>No completed run to report.</Empty> : (
                  <>
                    <p>Report for <strong>{run.id}</strong> · seed {run.seed} · {run.suites.length} suite(s) · {run.environment?.python ? `Python ${run.environment.python}` : ''}</p>
                    <div className="tq-p8-actions">
                      <button type="button" className="tq-btn" onClick={() => exportRun('json')} data-testid="p8-export-json"><Download size={14} /> JSON</button>
                      <button type="button" className="tq-btn" onClick={() => exportRun('csv')} data-testid="p8-export-csv"><Download size={14} /> CSV</button>
                      <button type="button" className="tq-btn" onClick={() => exportRun('pdf')} disabled={!state?.pdf_export_available} title="Plain text PDF record" data-testid="p8-export-pdf"><Download size={14} /> {state?.pdf_export_available ? 'PDF' : 'PDF unavailable'}</button>
                    </div>
                    <Disclosure summary="How to reproduce"><p className="tq-muted" data-testid="p8-repro">{run.reproduce}</p><p className="tq-muted">Definition digests: {Object.entries(run.definitions || {}).map(([k, v]) => `${k} ${v}`).join(' · ')}</p></Disclosure>
                    <p className="tq-muted">Internal TORQVA engineering evaluation. Not an independently certified safety or accuracy document. {state?.pdf_note}.</p>
                  </>)}
              </Card>
            </div>
          )}
        </TabPanel>

        </EngineeringSection>
      </div>
    </>
  );
}
