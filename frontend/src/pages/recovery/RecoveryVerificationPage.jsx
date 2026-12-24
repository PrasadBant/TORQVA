// Page 6 — Recovery Verification workspace: evaluates pre/post intervention telemetry,
// 3-way healthy-reference comparison, Immediate / Sustained / Long-Term verification checklist,
// custom window & rolling MAD stability diagnostics, history & timeline, and Page 7 learning handover.
import { readableCodes } from '../../telemetry/devicePresentation.js';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AcousticLevelsNote from '../../shared/AcousticLevelsNote.jsx';
import EdgeEvidence from '../../shared/EdgeEvidence.jsx';
import {
  Activity, ArrowLeftRight, ArrowRight, CheckCircle2, Clock, Download,
  FlaskConical, History, Layers, Loader2, RefreshCw, ShieldCheck, WifiOff,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import { downloadText, downloadJson, downloadPdfReport } from '../../shared/download.js';
import {
  AlertPanel, Card, Empty, ErrorBox, PageHead, Pill, ProvBadge,
  canControl, fmt, title,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { TimeSeriesChart } from '../../shared/viz/charts.jsx';
import { isCalendar } from '../../shared/viz/scale.js';
import {
  AdvancedDisclosure, AnalysisStatusBar, ChartGuide, GuidedNextStep,
  TermHelp, WorkspaceSection, useAnalysisContext, useGuidedAnalysis,
} from '../../shared/IntelligenceWorkspace.jsx';
import { Assessment, EngineeringSection, Expand, Measure, MeasureGrid } from '../../shared/v2/blocks.jsx';
import RecoveryAssessments from './RecoveryAssessments.jsx';
import RecoveryAuthority from './RecoveryAuthority.jsx';
import { COMMANDED_NOTE, OUTCOME_WORD, nextStep } from './outcome.js';
import '../../app/styles/recovery.css';

const SIGNAL_CHOICES = [
  ['current', 'Current', 'A', 2],
  ['rpm', 'Shaft Speed', 'rpm', 0],
  ['housing', 'Housing Temp', '°C', 1],
  ['voltage', 'Bus Voltage', 'V', 2],
  ['power', 'Input Power', 'W', 1],
];

const VERDICT_TONE = {
  RECOVERED: 'ok',
  IMPROVED: 'ok',
  EARLY_IMPROVEMENT: 'info',
  MONITORING: 'info',
  PARTIAL_RECOVERY: 'warn',
  NOT_RECOVERED: 'crit',
  DETERIORATED: 'crit',
  RECURRING: 'crit',
  NOT_COMPARABLE: 'warn',
  INCONCLUSIVE: 'warn',
  MONITORING_INTERRUPTED: 'off',
  WAITING_FOR_POST_EVIDENCE: 'wait',
  WAITING_FOR_INTERVENTION: 'off',
  INSUFFICIENT_EVIDENCE: 'off',
};

const CRIT_TONE = {
  PASSED: 'ok',
  FAILED: 'crit',
  MONITORING: 'info',
  UNAVAILABLE: 'off',
  NOT_APPLICABLE: 'off',
  INCONCLUSIVE: 'warn',
};

const STAGE_TONE = {
  PASSED: 'ok',
  RECOVERED: 'ok',
  RECOVERED_IN_SESSION: 'ok',
  RECOVERED_MULTI_SESSION: 'ok',
  EARLY_IMPROVEMENT: 'info',
  MONITORING: 'info',
  MONITORING_ACROSS_SESSIONS: 'info',
  PARTIAL: 'warn',
  PARTIAL_RECOVERY: 'warn',
  FAILED: 'crit',
  NOT_RECOVERED: 'crit',
  DETERIORATED: 'crit',
  RECURRING: 'crit',
  NOT_COMPARABLE: 'warn',
  LIMITED: 'warn',
  INCONCLUSIVE: 'warn',
  INTERRUPTED: 'off',
  WAITING: 'wait',
  UNAVAILABLE: 'off',
};


const MIN_GAP_MS = 2500;
const numFmt = (v, d = 2) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? '—' : fmt(v, d));
const clock = (ts) => (ts && !isCalendar(ts) ? `${Math.round(ts)} s` : ts ? new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—');
const downloadCsvText = (name, csvText) => downloadText(name, csvText, 'text/csv');

function buildMarkdownReport({ mode, overall, summary, selectedInt, rec, baRows, criteria, p7, edgeComparison }) {
  const lines = [
    `# TORQVA Recovery Verification Report (${mode})`,
    '',
    `- **Verdict:** ${overall?.verdict || 'UNKNOWN'} — ${overall?.label || ''}`,
    `- **Record ID:** ${rec?.recovery_id || '—'}`,
    `- **Intervention:** ${selectedInt?.intervention_id || 'None'} (${selectedInt?.action_description || '—'})`,
    `- **Incident:** ${rec?.incident_id || '—'}`,
    `- **Comparability:** ${rec?.comparability?.classification || 'PENDING'}`,
    '',
    '## Summary',
    `- **What:** ${summary?.what || '—'}`,
    `- **Why:** ${summary?.why || '—'}`,
    `- **Observed changes:** ${summary?.changed || '—'}`,
    `- **Next step:** ${summary?.next || '—'}`,
    '',
    '## Before & After Measurements',
    '| Signal | Before (med) | After (med) | Delta | Reference | Gap closure |',
    '| --- | ---: | ---: | ---: | ---: | ---: |',
    ...(baRows || []).map((r) => `| ${r.label} (${r.unit}) | ${numFmt(r.before?.median, r.signal === 'rpm' ? 0 : 2)} | ${numFmt(r.after?.median, r.signal === 'rpm' ? 0 : 2)} | ${r.abs_delta_median != null ? numFmt(r.abs_delta_median, 3) : '—'} | ${r.reference_median != null ? numFmt(r.reference_median, 2) : '—'} | ${r.gap_closure != null ? `${numFmt(r.gap_closure * 100, 1)}%` : '—'} |`),
    '',
    '## Recovery Criteria',
    ...(criteria || []).map((c) => `- **${c.name}** [${c.status}]: ${c.rationale || ''}`),
    ...(edgeComparison ? [
      '',
      '## Edge Neural Acoustic Comparison (Advisory Context Only)',
      `- **Status:** ${edgeComparison.verdict || 'not_assessable'}`,
      ...(edgeComparison.before != null && edgeComparison.after != null
        ? [`- **Score (before → after):** ${numFmt(edgeComparison.before, 2)} → ${numFmt(edgeComparison.after, 2)}`]
        : [`- **Note:** ${edgeComparison.reason || 'Not assessable (stopped motor or unusable input is not recovery).'}`]),
    ] : []),
    '',
    '## Learning Handover Provenance',
    `- **Suitability:** ${p7?.learning_suitability || '—'}`,
    `- **Digest:** ${p7?.evidence_digest || rec?.evidence_digest || '—'}`,
  ];
  return lines.join('\n');
}

export function RecoveryVerificationPage({
  mode = 'PHYSICAL',
  stream,
  d,
  role = 'viewer',
  go,
  stale = false,
  banner = null,
  simWorkbenchNode = null,
}) {
  const physical = mode === 'PHYSICAL';
  const ctl = canControl(role);
  const cp = useCopilot();

  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [pickIntId, setPickIntId] = useState('');
  const [inspectedRec, setInspectedRec] = useState(null);
  const [sigTab, setSigTab] = useState('current');
  const [selCrit, setSelCrit] = useState(null);
  const [histFilter, setHistFilter] = useState('');
  const [histVerdict, setHistVerdict] = useState('');
  const [winStart, setWinStart] = useState('');
  const [winEnd, setWinEnd] = useState('');

  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const [analysisCtx, setAnalysisCtx] = useAnalysisContext(mode);
  const userPickedRef = useRef(false);
  const pickIntRef = useRef('');
  pickIntRef.current = pickIntId;
  const lastCarriedActionRef = useRef(analysisCtx?.actionId || null);
  const inFlightLoadRef = useRef(false);
  const pendingLoadRef = useRef(false);
  const loadSeqRef = useRef(0);
  const lastRefresh = useRef(0);

  useEffect(() => {
    userPickedRef.current = false;
    lastCarriedActionRef.current = null;
    inFlightLoadRef.current = false;
    pendingLoadRef.current = false;
    setPickIntId('');
    setInspectedRec(null);
    setState(null);
    setErr(null);
  }, [mode]);

  const load = useCallback(async (explicitIntId = '') => {
    if (inFlightLoadRef.current) {
      pendingLoadRef.current = true;
      return;
    }
    inFlightLoadRef.current = true;
    lastRefresh.current = Date.now();
    const seq = ++loadSeqRef.current;
    const targetInt = explicitIntId || (userPickedRef.current ? pickIntRef.current : (analysisCtx?.actionId || ''));
    try {
      const s = await api.recoveryState(mode, analysisCtx?.incidentId || '', targetInt);
      if (alive.current && seq === loadSeqRef.current) {
        setState(s);
        setErr(null);
        const list = s?.interventions || [];
        const carriedId = analysisCtx?.actionId;
        if (carriedId && list.some((x) => x.intervention_id === carriedId) && !userPickedRef.current) {
          setPickIntId(carriedId);
        } else if (s.selected_intervention_id) {
          setPickIntId((old) => old || s.selected_intervention_id);
        }
      }
    } catch (e) {
      if (alive.current && seq === loadSeqRef.current) setErr(e);
    } finally {
      inFlightLoadRef.current = false;
      if (pendingLoadRef.current && alive.current) {
        pendingLoadRef.current = false;
        load();
      }
    }
  }, [mode, analysisCtx?.incidentId, analysisCtx?.actionId]);

  useEffect(() => { load(); }, [load]);

  const tickKey = physical ? stream?.snap?.last_rx_unix : d?.status?.t;
  const prevTickRef = useRef(tickKey);
  useEffect(() => {
    if (tickKey === undefined) return undefined;
    if (prevTickRef.current === tickKey) return undefined;
    prevTickRef.current = tickKey;
    const wait = Math.max(0, MIN_GAP_MS - (Date.now() - lastRefresh.current));
    const id = setTimeout(() => { load(); }, wait);
    return () => clearTimeout(id);
  }, [tickKey, load]);

  const snapOnline = physical
    ? !!(stream?.snap?.handshake && stream?.snap?.origin === 'physical_device' && stream?.snap?.telemetry_fresh)
    : (d?.status?.t != null);
  const online = state ? !!state.online : snapOnline;

  // Inspect an existing record without mutating or firing POST /recovery/verify
  const inspectInterventionRecord = async (intId) => {
    if (!intId) {
      setInspectedRec(null);
      return;
    }
    if (state?.current_record?.intervention_id === intId) {
      setInspectedRec(null);
      return;
    }
    const match = (state?.history || []).find((h) => h.intervention_id === intId);
    if (!match?.recovery_id) {
      setInspectedRec(null);
      return;
    }
    try {
      const fetched = await api.recoveryRecord(mode, match.recovery_id);
      if (alive.current && fetched) setInspectedRec(fetched);
    } catch {
      if (alive.current) setInspectedRec(match);
    }
  };

  const verifyCb = useCallback(async ({ setPhase }, overrideIntId = null, customWindow = null) => {
    setPhase('collecting');
    const carriedAction = analysisCtx?.actionId;
    const ivList = state?.interventions || [];
    const carriedValid = carriedAction && ivList.some((x) => x.intervention_id === carriedAction);
    const targetId = overrideIntId
      || (userPickedRef.current ? pickIntId : (carriedValid ? carriedAction : (pickIntId || state?.selected_intervention_id)))
      || undefined;
    const body = {
      ...(targetId ? { intervention_id: targetId } : {}),
      ...(analysisCtx?.incidentId ? { incident_id: analysisCtx.incidentId } : {}),
    };
    if (customWindow && customWindow.start != null && customWindow.end != null) {
      body.window_start_t = customWindow.start;
      body.window_end_t = customWindow.end;
      body.custom_label = `Exploratory window (${customWindow.start}–${customWindow.end})`;
    }
    setPhase('analysing');
    const res = await api.recoveryVerify(mode, body);
    if (!res || typeof res !== 'object' || !res.overall) {
      throw new Error('The backend returned an incomplete recovery verification response.');
    }
    if (alive.current) {
      setState(res);
      setInspectedRec(null);
      setErr(null);
      if (res.selected_intervention_id) setPickIntId(res.selected_intervention_id);
    }
    const v = res.overall?.verdict;
    const curRec = res.current_record || null;
    if (curRec?.incident_id || res.selected_intervention_id) {
      setAnalysisCtx({
        ...(curRec?.incident_id ? { incidentId: curRec.incident_id } : {}),
        ...(res.selected_intervention_id ? { actionId: res.selected_intervention_id, focusLabel: `Intervention: ${res.selected_intervention_id}` } : {}),
        sourcePage: 'recovery',
      });
    }
    const inconcl = ['INCONCLUSIVE', 'NOT_COMPARABLE', 'INSUFFICIENT_EVIDENCE', 'WAITING_FOR_POST_EVIDENCE', 'WAITING_FOR_INTERVENTION', 'MONITORING_INTERRUPTED'].includes(v);
    return {
      status: inconcl ? 'partial' : 'completed',
      incidentId: curRec?.incident_id || analysisCtx?.incidentId || null,
      outcome: v || null,
      summary: res.summary?.what || res.overall?.label || null,
      source: mode === 'PHYSICAL' ? 'MEASURED' : 'SIMULATED',
    };
  }, [mode, pickIntId, state?.selected_intervention_id, state?.interventions, analysisCtx?.actionId, analysisCtx?.incidentId, setAnalysisCtx]);

  const guided = useGuidedAnalysis({ mode, stageKey: 'recoveryVerification', onRun: verifyCb });

  // Explicit user-triggered verification POST (never called on <select> change)
  const verifyNow = async (overrideIntId = null, customWindow = null) => {
    if (!ctl || busy === 'verify' || guided.isRunning) return;
    setBusy('verify');
    try {
      await guided.run(overrideIntId, customWindow);
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const reevaluate = async (rid) => {
    if (!ctl || !rid) return;
    setBusy(`reeval-${rid}`);
    try {
      const res = await api.recoveryReevaluate(mode, rid, { note: 'Manual historical policy check' });
      if (alive.current) {
        setState(res);
        setInspectedRec(null);
      }
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const overall = state?.overall || {
    verdict: 'WAITING_FOR_INTERVENTION',
    label: online ? 'Evaluating recovery readiness' : 'Waiting for telemetry',
    tone: online ? 'info' : 'off',
    criteria_passed: 0,
    criteria_evaluated: 0,
  };
  const summary = state?.summary || { what: 'Awaiting intervention context', why: 'Passive recovery monitoring active', changed: '—', next: 'Record or select an intervention', comparability: '—' };
  const interventions = state?.interventions || [];
  const selectedInt = useMemo(() => {
    if (pickIntId) {
      const picked = interventions.find((x) => x.intervention_id === pickIntId);
      if (picked) return picked;
    }
    return state?.selected_intervention || interventions.find((x) => x.intervention_id === state?.selected_intervention_id) || null;
  }, [pickIntId, interventions, state]);

  const currentRec = state?.current_record || null;
  const primaryNext = nextStep(overall.verdict, { hasAction: interventions.length > 0 });
  const onPrimaryNext = () => (primaryNext.kind === 'verify' ? verifyNow() : go?.(primaryNext.route));
  const inspectingOther = Boolean(pickIntId && currentRec?.intervention_id && pickIntId !== currentRec.intervention_id);
  const rec = (inspectingOther && inspectedRec) ? inspectedRec : currentRec;

  const invSnap = state?.investigation_snapshot || null;
  const baRows = state?.before_after || [];
  const threeWay = state?.three_way_comparison || { available: false, signals: [] };
  const criteria = state?.criteria || [];
  const pva = state?.predicted_vs_actual || { available: false, rows: [] };
  const edgeComparison = rec?.edge_comparison || state?.edge_comparison || null;
  const stability = state?.stability || { available: false, windows: [] };
  const postSamples = rec?.post_n_samples ?? 0;
  const postCovS = rec?.post_coverage_s ?? 0;
  const postNeff = rec?.post_n_eff ?? 0;
  const targetSustainedS = useMemo(() => {
    const durs = (criteria || [])
      .filter((c) => c?.required_duration_s != null && c.status !== 'NOT_APPLICABLE')
      .map((c) => Number(c.required_duration_s))
      .filter(Number.isFinite);
    return durs.length ? Math.max(...durs) : 20;
  }, [criteria]);
  const needsMorePostTelemetry = Boolean(
    selectedInt
    && !inspectingOther
    && (
      ['WAITING_FOR_POST_EVIDENCE', 'MONITORING', 'EARLY_IMPROVEMENT'].includes(overall.verdict)
      || (rec && postSamples === 0 && !['WAITING_FOR_INTERVENTION', 'NOT_COMPARABLE', 'FAILED', 'CANCELLED'].includes(overall.verdict))
    )
  );
  const statusBarStatus = useMemo(() => {
    if (guided.isRunning || guided.status === 'failed' || guided.status === 'cancelled') {
      return guided.status;
    }
    if (needsMorePostTelemetry) {
      return online ? 'collecting_response' : 'insufficient';
    }
    if (rec && selectedInt && overall.verdict !== 'WAITING_FOR_INTERVENTION') {
      if (['INCONCLUSIVE', 'NOT_COMPARABLE', 'INSUFFICIENT_EVIDENCE', 'MONITORING_INTERRUPTED'].includes(overall.verdict)) {
        return 'partial';
      }
      return 'completed';
    }
    return guided.status;
  }, [guided.isRunning, guided.status, needsMorePostTelemetry, online, rec, selectedInt, overall.verdict]);

  // Passive single-flight polling while collecting post-action telemetry (GET /recovery/state only, never duplicate POST verify jobs)
  useEffect(() => {
    if (!needsMorePostTelemetry || !online) return undefined;
    const id = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      if (Date.now() - lastRefresh.current < MIN_GAP_MS) return;
      lastRefresh.current = Date.now();
      load();
    }, MIN_GAP_MS);
    return () => clearInterval(id);
  }, [needsMorePostTelemetry, online, load]);
  const histRows = useMemo(() => {
    const q = histFilter.trim().toLowerCase();
    return (state?.history || []).filter((h) => {
      if (histVerdict && String(h.verdict || '').toUpperCase() !== histVerdict) return false;
      if (q && !JSON.stringify(h).toLowerCase().includes(q)) return false;
      return true;
    });
  }, [state, histFilter, histVerdict]);
  const revisions = state?.revisions || [];
  const p7 = state?.page7_handover || null;

  const exportReport = async (fmtType = 'json') => {
    try {
      const rid = rec?.recovery_id || '';
      if (fmtType === 'markdown') {
        let reportData = null;
        try {
          reportData = await api.recoveryReport(mode, { recovery_id: rid, format: 'json' });
        } catch { reportData = null; }
        const md = buildMarkdownReport({ mode, overall, summary, selectedInt, rec, baRows, criteria, p7, edgeComparison, reportData });
        downloadText(`torqva-recovery-${mode.toLowerCase()}-${rid || 'report'}.md`, md, 'text/markdown');
        return;
      }
      const out = await api.recoveryReport(mode, { recovery_id: rid, format: fmtType });
      if (fmtType === 'pdf' && out?.pdf_base64) {
        downloadPdfReport(out, `torqva-recovery-${mode.toLowerCase()}-${rid || 'report'}.pdf`);
      } else if (fmtType === 'csv' && out?.csv) {
        downloadCsvText(out.filename || `torqva-recovery-${mode.toLowerCase()}.csv`, out.csv);
      } else if (fmtType === 'pdf' || fmtType === 'csv') {
        throw new Error(`The backend returned no ${fmtType.toUpperCase()} content for this report, so no file was saved.`);
      } else {
        downloadJson(`torqva-recovery-${mode.toLowerCase()}-${rid || 'report'}.json`, out);
      }
    } catch (e) {
      if (alive.current) setErr(e);
    }
  };

  // Sync carried action and incident context cleanly
  // Arriving from Action Recommendations: open on the newly recorded action when not overridden manually on this page.
  useEffect(() => {
    const id = analysisCtx?.actionId;
    if (!id) return;
    const switchedAction = id !== lastCarriedActionRef.current;
    if (switchedAction) {
      lastCarriedActionRef.current = id;
      userPickedRef.current = false;
    }
    if (!userPickedRef.current && interventions.some((x) => x.intervention_id === id)) {
      if (pickIntId !== id) {
        setPickIntId(id);
        inspectInterventionRecord(id);
      }
    }
  }, [analysisCtx?.actionId, interventions]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!state) return;
    const patch = {};
    // The incident is the person's current one. The action shown here may belong to an earlier incident (the latest recorded action is opened by default),
    // so this page fills the shared incident only when none is selected; it never moves the person off the incident they are working on.
    if (rec?.incident_id && !analysisCtx?.incidentId) patch.incidentId = rec.incident_id;
    if (state.session_id && analysisCtx?.sessionId !== state.session_id) patch.sessionId = state.session_id;
    if (selectedInt?.intervention_id) {
      const focus = `Intervention: ${selectedInt.intervention_id}`;
      if (analysisCtx?.focusLabel !== focus) patch.focusLabel = focus;
    }
    if (analysisCtx?.sourcePage !== 'recovery') patch.sourcePage = 'recovery';
    if (Object.keys(patch).length > 0) setAnalysisCtx(patch);
  }, [state, rec?.incident_id, selectedInt?.intervention_id, analysisCtx?.incidentId, analysisCtx?.sessionId, analysisCtx?.focusLabel, analysisCtx?.sourcePage, setAnalysisCtx]);

  const tIntSeries = physical
    ? (selectedInt?.actual_intervention_at || rec?.pre_window?.end_t || null)
    : (selectedInt?.actual_intervention_sim_t ?? rec?.pre_window?.end_t ?? (rec?.actual_intervention_at != null && rec.actual_intervention_at < 1e7 ? rec.actual_intervention_at : null));

  const hasPhysVibRms = useMemo(() => {
    if (!physical) return true;
    return baRows.some((r) => r.signal === 'vib_rms')
      || (state?.series || []).some((row) => row?.vib_rms != null && Number.isFinite(Number(row.vib_rms)));
  }, [physical, baRows, state?.series]);
  const motKey = hasPhysVibRms ? 'vib_rms' : 'accel_variability';
  const hasAcoustic = useMemo(() => {
    if (!physical) return false;
    return baRows.some((r) => r.signal === 'sound_dbfs')
      || (state?.series || []).some((row) => row?.sound_dbfs != null && Number.isFinite(Number(row.sound_dbfs)));
  }, [physical, baRows, state?.series]);
  const signalTabs = useMemo(() => [
    ...SIGNAL_CHOICES,
    ['motion', hasPhysVibRms ? (physical ? 'Vib RMS (400 Hz)' : 'Vib RMS') : 'Accel Var', 'g', 3],
    ...(hasAcoustic ? [['sound_dbfs', 'Acoustic (dBFS)', 'dBFS', 1]] : []),
  ], [hasPhysVibRms, physical, hasAcoustic]);

  const chartSeries = useMemo(() => {
    const raw = state?.series || [];
    const validK = sigTab === 'motion' ? motKey : sigTab;
    const prePts = [];
    const postPts = [];
    raw.forEach((row) => {
      const val = row?.[validK];
      const pt = [row.t, val == null || !Number.isFinite(Number(val)) ? null : Number(val)];
      if (tIntSeries != null && row.t <= tIntSeries) prePts.push(pt);
      else if (tIntSeries != null) postPts.push(pt);
      else prePts.push(pt);
    });
    const sigInfo = signalTabs.find((x) => x[0] === sigTab) || ['motion', hasPhysVibRms ? (physical ? 'Vibration RMS (400 Hz FIFO)' : 'Vibration RMS') : 'Accel Variability', 'g', 3];
    const unitStr = sigInfo[2];
    const srcKind = physical ? (['power', 'vib_rms', 'accel_variability'].includes(validK) ? 'DERIVED' : 'MEASURED') : 'SIMULATED';
    const rv = (threeWay.signals || []).find((s) => s.signal === validK) || (baRows.find((r) => r.signal === validK));
    const refMed = rv?.reference_median ?? null;
    const refTol = rv?.reference_tol ?? (refMed != null ? Math.abs(refMed) * 0.08 : null);
    const out = [];
    if (prePts.length) {
      out.push({ id: 'pre', label: `Pre-intervention ${sigInfo[1]}`, unit: unitStr, source: srcKind, color: 'var(--tq-warn)', data: prePts, gapSeconds: 4 });
    }
    if (postPts.length) {
      out.push({ id: 'post', label: `Post-intervention ${sigInfo[1]}`, unit: unitStr, source: srcKind, color: 'var(--tq-ok)', data: postPts, gapSeconds: 4 });
    }
    if (refMed != null && (prePts.length || postPts.length)) {
      const allT = [...prePts, ...postPts].map((p) => p[0]);
      const t0 = Math.min(...allT);
      const t1 = Math.max(...allT);
      out.push({
        id: 'ref',
        label: 'Validated healthy reference',
        unit: unitStr,
        source: threeWay.reference_provenance || 'REFERENCE',
        color: 'var(--tq-accent)',
        dashed: true,
        data: [[t0, refMed], [t1, refMed]],
        lower: refTol != null ? [[t0, refMed - refTol], [t1, refMed - refTol]] : undefined,
        upper: refTol != null ? [[t0, refMed + refTol], [t1, refMed + refTol]] : undefined,
      });
    }
    return out;
  }, [state, sigTab, tIntSeries, physical, motKey, signalTabs, hasPhysVibRms, threeWay, baRows]);

  const chartEvents = useMemo(() => {
    const out = [];
    if (tIntSeries != null && selectedInt) {
      out.push({ id: 'int-ts', t: tIntSeries, kind: 'intervention', label: `Intervention ${selectedInt.intervention_id}` });
    }
    return out;
  }, [tIntSeries, selectedInt]);

  const stabSeries = useMemo(() => {
    const wins = stability.windows || [];
    if (!wins.length) return [];
    const sk = sigTab === 'motion' ? motKey : sigTab;
    const medPts = [];
    const loPts = [];
    const hiPts = [];
    wins.forEach((w) => {
      const sv = w.signals?.[sk];
      if (!sv || sv.median == null) return;
      medPts.push([w.t, sv.median]);
      loPts.push([w.t, sv.median - (sv.mad || 0)]);
      hiPts.push([w.t, sv.median + (sv.mad || 0)]);
    });
    if (!medPts.length) return [];
    return [{ id: 'stab', label: `Rolling median ± MAD (${sk})`, unit: '', source: physical ? 'DERIVED' : 'SIMULATED', color: 'var(--tq-accent)', data: medPts, lower: loPts, upper: hiPts }];
  }, [stability, sigTab, physical, motKey]);

  const stageRows = [
    ['Immediate', rec?.immediate_assessment || state?.stages?.immediate],
    ['Sustained', rec?.sustained_assessment || state?.stages?.sustained],
    ['Long-Term', rec?.long_term_assessment || state?.stages?.long_term],
  ];

  return (
    <>
      <PageHead
        title="Recovery Verification"
        sub="Check whether the action helped, and how sure we can be."
        right={(
          <div className="tq-rec6-head-actions">
            <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
            {interventions.length > 0 && (
              <>
                <label className="tq-sr" htmlFor="rec6-int-sel">Select intervention</label>
                <select
                  id="rec6-int-sel"
                  className="tq-input"
                  value={pickIntId}
                  onChange={(e) => {
                    const id = e.target.value;
                    userPickedRef.current = true;
                    setPickIntId(id);
                    inspectInterventionRecord(id);
                  }}
                  data-testid="rec6-int-select"
                >
                  {interventions.map((iv) => (
                    <option key={iv.intervention_id} value={iv.intervention_id}>
                      {iv.intervention_id} · {readableCodes(String(iv.action_description || '').replace(/\s*\(status:[^)]*\)/i, '')).slice(0, 40)} ({String(iv.execution_state || '').toLowerCase().replace(/_/g, ' ')})
                    </option>
                  ))}
                </select>
              </>
            )}
            <button
              type="button"
              className="tq-btn tq-primary"
              onClick={() => verifyNow()}
              disabled={!ctl || busy === 'verify' || guided.isRunning}
              data-testid="rec6-verify-now"
            >
              {busy === 'verify' || guided.isRunning ? <Loader2 size={14} className="tq-spin" /> : <ShieldCheck size={14} />}
              {busy === 'verify' || guided.isRunning ? 'Verifying…' : 'Verify Recovery'}
            </button>
            <div className="tq-rec6-meta-row" role="group" aria-label="Export recovery report">
              <button type="button" className="tq-btn" onClick={() => exportReport('json')} data-testid="rec6-export-json">
                <Download size={14} /> JSON
              </button>
              <button type="button" className="tq-btn" onClick={() => exportReport('markdown')} data-testid="rec6-export-md">
                <Download size={14} /> Markdown
              </button>
              <button type="button" className="tq-btn" onClick={() => exportReport('csv')} data-testid="rec6-export-csv">
                <Download size={14} /> CSV
              </button>
              <button type="button" className="tq-btn" onClick={() => exportReport('pdf')} data-testid="rec6-export-pdf">
                <Download size={14} /> PDF
              </button>
            </div>
            {cp && (
              <AskCopilot
                selection={{ kind: 'page', page: 'recovery', label: 'Recovery Verification overview', summary: summary.what, detail: summary.why }}
                incident={rec?.incident_id || undefined}
                label="Ask Copilot"
                testid="rec6-ask-page"
              />
            )}
          </div>
        )}
      />

      <div className="tq-rec6 dv2" data-testid="recovery-page" data-mode={mode}>
        <AnalysisStatusBar
          status={statusBarStatus}
          durationMs={guided.durationMs}
          completedAt={guided.completedAt}
          source={physical ? 'Before/after + healthy reference' : 'Simulation recovery'}
          dataQuality={rec ? `${postSamples} post samples · ${numFmt(postCovS, 1)} s${needsMorePostTelemetry ? ` (target ≥12–${Math.round(targetSustainedS)} s)` : ''}` : (online ? 'Telemetry live' : 'Offline')}
          contextLabel={selectedInt?.intervention_id ? `Action ${selectedInt.intervention_id}` : null}
          error={guided.error}
          onCancel={guided.cancel}
          onAnalyzeAgain={ctl ? () => verifyNow() : null}
        />
        {physical && !online && (
          <AlertPanel
            tone="off"
            icon={WifiOff}
            title="WAITING FOR VALID PHYSICAL TELEMETRY"
            testid="layer-C5"
            action={go ? <button type="button" className="tq-btn" onClick={() => go('device')}>Open Hardware Manager</button> : null}
          >
            Physical Recovery Verification remains passive when disconnected or stale. Historical recovery records remain reviewable without commanding the motor.
          </AlertPanel>
        )}

        {banner}
        {err && !state && <ErrorBox title="Recovery Verification backend error" error={err} />}
        {stale && <AlertPanel tone="warn" title="Backend telemetry stalled">Displaying latest captured recovery state.</AlertPanel>}

        {inspectingOther && (
          <AlertPanel tone="info" title={`Inspecting intervention ${pickIntId}`} testid="rec6-inspect-notice">
            {inspectedRec
              ? `Showing recorded verification ${inspectedRec.recovery_id} (${inspectedRec.verdict}) without modifying live state. Click "Verify Recovery" to run a fresh verification.`
              : `Intervention ${pickIntId} has no matching verification record yet. Click "Verify Recovery" to evaluate it.`}
          </AlertPanel>
        )}

        <Assessment tone={VERDICT_TONE[overall.verdict] || 'neutral'} state={overall.verdict} testid="rec6-conclusion-banner"
          title={needsMorePostTelemetry ? 'Collecting motor response data' : (OUTCOME_WORD[overall.verdict] || title(overall.verdict))}>
          {[summary.what || overall.label, summary.changed && summary.changed !== '—' ? summary.changed : ''].filter(Boolean).map((x) => readableCodes(x).trim().replace(/[\s.·]+$/, '')).filter(Boolean).join('. ')}{'. '}
          {needsMorePostTelemetry ? (
            <span className="dv2-note" data-testid="rec6-collecting-requirement">
              Collected {postSamples} post-action sample(s) over {numFmt(postCovS, 1)} s{rec?.post_n_eff != null ? ` (n_eff=${numFmt(postNeff, 1)})` : ''}. At least 12–{Math.round(targetSustainedS)} s of steady post-action telemetry (≥3 effective samples under comparable speed/load) is required before confirming recovery; evidence refreshes automatically.
            </span>
          ) : (
            rec
              ? `Stage: ${String(rec.sustained_assessment?.state || state?.stages?.sustained?.state || 'MONITORING').toLowerCase().replace(/_/g, ' ')}.`
              : (online ? 'Collecting post-action window.' : 'Telemetry offline: history remains reviewable.')
          )}
          {selectedInt?.execution_provenance === 'DEVICE_COMMAND' && <span className="dv2-note" data-testid="rec6-commanded-note"> {COMMANDED_NOTE}</span>}
          {summary.next ? <span className="dv2-note"> <strong>Next:</strong> {summary.next}</span> : null}
        </Assessment>

        <MeasureGrid cols={4} label="Recovery verification summary">
          <Measure testid="rec6-tile-verdict" label="Outcome" value={OUTCOME_WORD[overall.verdict] || title(overall.verdict)}
            tone={VERDICT_TONE[overall.verdict] === 'ok' || VERDICT_TONE[overall.verdict] === 'warn' || VERDICT_TONE[overall.verdict] === 'crit' ? VERDICT_TONE[overall.verdict] : undefined}
            note={overall.attribution_scope ? `Scope: ${overall.attribution_scope.replaceAll('_', ' ')}` : 'Passive evaluation'} />
          <Measure testid="rec6-tile-int" label="Action verified" value={selectedInt ? selectedInt.intervention_id : 'None recorded'}
            note={selectedInt ? readableCodes(`${selectedInt.execution_state} · ${selectedInt.execution_provenance}`) : 'Optional: manual controls stay unblocked'} />
          <Measure testid="rec6-tile-criteria" label="Checks passed" value={`${overall.criteria_passed ?? 0} / ${overall.criteria_evaluated ?? 0}`}
            note={rec?.comparability ? `Regime: ${rec.comparability.classification.replaceAll('_', ' ').toLowerCase()}` : 'Awaiting evaluation window'} />
          <Measure testid="rec6-tile-duration" label="Observed after action" value={rec ? `${numFmt(rec.post_coverage_s, 1)} s` : '0.0 s'}
            note={rec ? `${rec.post_n_samples} post samples` : 'Observation duration'} />
        </MeasureGrid>

        <RecoveryAuthority overall={overall} authority={state?.authority} closure={state?.incident_closure} />

        <RecoveryAssessments intervention={selectedInt} baRows={baRows} verdict={overall.verdict} comparability={rec?.comparability} p7={p7} />

            <WorkspaceSection
              title="Before & after comparison & verification checklist"
              helpTerm="reference_calibration"
              compact
            >
              <div className="tq-rec6-grid2">
                <Card
                  title="Before & after trend comparison"
                  icon={ArrowLeftRight}
                  sub="Gaps preserved across missing data; dashed target shows validated reference"
                >
                  <div className="tq-rec6-tabs-sig" role="group" aria-label="Select comparison signal">
                    {signalTabs.map(([k, lbl]) => (
                      <button key={k} type="button" className="tq-rec6-chip" aria-pressed={sigTab === k} onClick={() => setSigTab(k)} data-testid={`rec6-sig-${k}`}>{lbl}</button>
                    ))}
                  </div>

                  <TimeSeriesChart
                    title={`Pre vs. Post Intervention (${sigTab})`}
                    description={selectedInt ? `Vertical marker at ${clock(selectedInt.actual_intervention_at)}` : 'Passive baseline observation'}
                    series={chartSeries}
                    events={chartEvents}
                    height={230}
                state={!chartSeries.length ? (online ? 'empty' : 'unavailable') : 'ready'}
                stateMessage={!online ? 'Waiting for live/historical telemetry around intervention.' : undefined}
                askCopilot={cp ? (sel) => cp.ask({ selection: { kind: 'three_way_signal', page: 'recovery', signal: sigTab, ...sel }, incident: rec?.incident_id || undefined }, `Compare before and after values for ${sigTab}.`) : undefined}
                filename={`torqva-recovery-${sigTab}`}
              />
              <ChartGuide
                title="How to read the three-way trace"
                shows={`Pre-intervention readings (amber), post-intervention readings (green), and the validated healthy reference band (dashed) for ${sigTab}.`}
                howToRead="Look for post-intervention readings settling from the amber pre-intervention level into the dashed healthy reference band without drifting back up."
                reading={selectedInt ? `Tracking ${selectedInt.intervention_id} · Verdict: ${readableCodes(overall.verdict)}` : 'Passive baseline monitoring'}
                limitations="Gaps show missing telemetry (never interpolated). Non-comparable speed/load regimes prevent valid gap closure."
                onExplain={cp ? () => cp.ask(
                  { selection: { kind: 'three_way_signal', page: 'recovery', signal: sigTab }, incident: rec?.incident_id || undefined },
                  `Explain the pre-intervention, post-intervention, and healthy reference curves for ${sigTab}.`,
                ) : undefined}
              />

              {baRows.length > 0 && (
                <div className="tq-table-wrap" style={{ marginTop: 8 }} tabIndex={0} role="region" aria-label="Before and after readings table (scrolls sideways)">
                  <table className="tq-table tq-small" data-testid="rec6-ba-table">
                    <thead>
                      <tr>
                        <th scope="col">Signal</th>
                        <th scope="col" className="tq-th-num">Before</th>
                        <th scope="col" className="tq-th-num">After</th>
                        <th scope="col" className="tq-th-num">Delta</th>
                        <th scope="col" className="tq-th-num">Ref</th>
                        <th scope="col" className="tq-th-num">Closure</th>
                      </tr>
                    </thead>
                    <tbody>
                      {baRows.map((r) => (
                        <tr key={r.signal}>
                          <th scope="row">
                            {r.label} <span className="tq-muted">({r.unit}{r.signal === 'sound_dbfs' ? ' · uncalibrated' : (r.signal === 'vib_rms' && physical ? ' · 400 Hz FIFO' : '')})</span>
                          </th>
                          <td className="tq-num tq-td-num">{numFmt(r.before?.median, r.signal === 'rpm' ? 0 : 2)}</td>
                          <td className="tq-num tq-td-num">{numFmt(r.after?.median, r.signal === 'rpm' ? 0 : 2)}</td>
                          <td className="tq-num tq-td-num">
                            {r.abs_delta_median != null ? `${r.abs_delta_median > 0 ? '+' : ''}${numFmt(r.abs_delta_median, r.signal === 'rpm' ? 0 : 3)}` : '—'}
                            {!r.near_zero_denominator && r.pct_delta_median != null && (
                              <span className="tq-muted"> ({r.pct_delta_median > 0 ? '+' : ''}{numFmt(r.pct_delta_median, 1)}%)</span>
                            )}
                          </td>
                          <td className="tq-num tq-td-num">{r.reference_median != null ? numFmt(r.reference_median, r.signal === 'rpm' ? 0 : 2) : '—'}</td>
                          <td className="tq-num tq-td-num">{r.gap_closure != null ? `${numFmt(r.gap_closure * 100, 1)}%` : '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>

            <Card
              title="Verification checklist"
              icon={CheckCircle2}
              sub="Immediate settling, sustained stability, long-term confirmation & fault-specific criteria"
              right={<Pill tone={VERDICT_TONE[overall.verdict] || 'info'}>{overall.criteria_evaluated ? `${overall.criteria_passed ?? 0}/${overall.criteria_evaluated} passed` : 'Waiting'}</Pill>}
            >
              {(rec || state?.stages) && (
                <div className="tq-rec6-stages" style={{ marginBottom: 12 }} data-testid="rec6-stages">
                  {stageRows.map(([lbl, stg]) => (
                    <div key={lbl} className="tq-rec6-stage-box">
                      <div className="tq-rec6-stage-head">
                        <span>{lbl}</span>
                        <Pill tone={STAGE_TONE[stg?.state] || 'info'} title={stg?.state}>{readableCodes(stg?.state || 'WAITING')}</Pill>
                      </div>
                      <div className="tq-small tq-muted">{stg?.detail || '—'}</div>
                    </div>
                  ))}
                </div>
              )}

              {!criteria.length ? (
                <Empty>No active intervention criteria yet. Record or verify an intervention to evaluate fault-specific criteria.</Empty>
              ) : (
                <ul className="tq-rec6-crit-list" data-testid="rec6-criteria-list">
                  {criteria.map((c) => {
                    const isSel = selCrit?.criterion_id === c.criterion_id;
                    return (
                      <li key={c.criterion_id}>
                        <button
                          type="button"
                          className={`tq-rec6-crit-item ${isSel ? 'is-selected' : ''}`}
                          onClick={() => setSelCrit(c)}
                          data-testid={`rec6-crit-${c.criterion_id}`}
                          aria-pressed={isSel}
                        >
                          <div className="tq-rec6-crit-head">
                            <span><strong>{c.name}</strong> {c.mandatory && <Pill tone="info">mandatory</Pill>}</span>
                            <Pill tone={CRIT_TONE[c.status] || 'info'}>{c.status}</Pill>
                          </div>
                          <div className="tq-small tq-muted">{c.rationale}</div>
                          <div className="tq-small tq-num">
                            Before {c.observed_before ?? '—'} → After {c.observed_after ?? '—'} {c.unit} · Duration {numFmt(c.observed_duration_s, 0)}/{numFmt(c.required_duration_s, 0)} s
                          </div>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}

              {selCrit && (
                <div className="tq-rec6-inspect" style={{ marginTop: 10 }} data-testid="rec6-crit-detail">
                  <div>
                    <strong>{selCrit.criterion_id}: {selCrit.name}</strong> · <Pill tone={CRIT_TONE[selCrit.status] || 'info'}>{selCrit.status}</Pill>
                    <div className="tq-muted tq-small">Policy {selCrit.policy_version} · Missing: {selCrit.missing_info || 'None'}</div>
                  </div>
                  {cp && (
                    <AskCopilot
                      selection={{ kind: 'recovery_criterion', page: 'recovery', criterion_id: selCrit.criterion_id, label: selCrit.name, status: selCrit.status, signal: selCrit.target_measurement }}
                      incident={rec?.incident_id || undefined}
                      label="Explain criterion"
                      testid="rec6-ask-crit"
                    />
                  )}
                </div>
              )}
            </Card>
          </div>
        </WorkspaceSection>

        {(go || primaryNext.kind === 'verify') && (
          <GuidedNextStep
            eyebrow={overall.verdict === 'RECOVERED' ? 'Recovery verified' : (['NOT_RECOVERED', 'DETERIORATED', 'RECURRING'].includes(overall.verdict) ? 'Recovery unsuccessful' : 'Recovery status')}
            tone={VERDICT_TONE[overall.verdict] || 'info'}
            title={primaryNext.label}
            why={summary.next || (overall.verdict === 'RECOVERED'
              ? 'Sustained recovery criteria passed under comparable operating conditions; eligible outcomes can advance to Continuous Intelligence.'
              : (['NOT_RECOVERED', 'DETERIORATED', 'RECURRING'].includes(overall.verdict)
                ? 'Abnormal behaviour persisted or recurred after the action. Reinvestigate Root Cause before training or promoting learning evidence.'
                : 'Continue collecting comparable post-action telemetry before finalizing a recovery verdict or learning handover.'))}
            continueLabel={primaryNext.label}
            continueTestId="rec6-next"
            continueDisabled={primaryNext.kind === 'verify' ? (!ctl || busy === 'verify' || guided.isRunning) : !go}
            onContinue={onPrimaryNext}
            secondary={primaryNext.secondary.map((n) => ({
              label: n.label,
              onClick: () => go?.(n.route),
              disabled: !go,
              testId: `rec6-next-${n.route}`,
            }))}
            prevLabel="Action Recommendations"
            onPrev={go ? () => go('interventions') : null}
            onAnalyzeAgain={ctl ? () => verifyNow() : null}
            analyzeAgainDisabled={busy === 'verify' || guided.isRunning}
          />
        )}

        <EngineeringSection sub="Acoustic advisory comparison, stability checks, custom windows, predicted versus actual, and verification history.">
          {physical && <AcousticLevelsNote mode={mode} context="recovery" />}
          <div className="tq-rec6">
            <EdgeEvidence mode={mode} variant="recovery" comparison={edgeComparison} />
            {edgeComparison && (
              <Card
                title="Edge Neural Acoustic Comparison (advisory)"
                icon={Activity}
                sub="Pre/post acoustic unfamiliarity score around intervention (never alters the recovery verdict)"
                right={(
                  <Pill tone={edgeComparison.verdict === 'higher' || edgeComparison.verdict === 'not_comparable' ? 'warn' : (edgeComparison.verdict === 'not_assessable' ? 'off' : 'info')}>
                    {title(edgeComparison.verdict || 'not_assessable')}
                  </Pill>
                )}
              >
                <div data-testid="rec6-edge-comparison">
                  {['lower', 'higher', 'similar'].includes(edgeComparison.verdict) && edgeComparison.before != null && edgeComparison.after != null ? (
                    <div className="tq-small">
                      <p style={{ margin: '0 0 6px' }}>
                        <strong>Before:</strong> {numFmt(edgeComparison.before, 2)} ({edgeComparison.before_state}, n={edgeComparison.pre_samples})
                        {' → '}
                        <strong>After:</strong> {numFmt(edgeComparison.after, 2)} ({edgeComparison.after_state}, n={edgeComparison.post_samples})
                        {edgeComparison.delta != null && ` · Δ ${edgeComparison.delta > 0 ? '+' : ''}${numFmt(edgeComparison.delta, 2)}`}
                        {' '}
                        <span className="tq-muted">(1.0 = healthy-reference limit for this speed)</span>
                      </p>
                      <p className="tq-muted" style={{ margin: 0 }}>
                        {edgeComparison.note || 'Supporting acoustic neural context only; it does not change the recovery verdict.'}
                      </p>
                    </div>
                  ) : (
                    <div className="tq-small" data-testid="rec6-edge-not-assessable">
                      <p style={{ margin: '0 0 4px' }}>
                        <strong>{edgeComparison.verdict === 'not_comparable' ? 'Not comparable' : 'Not assessable'}:</strong>{' '}
                        {edgeComparison.reason || 'No comparable before/after Edge Neural score is available for this window.'}
                      </p>
                      <p className="tq-muted" style={{ margin: 0 }}>
                        A stopped motor or unusable microphone input is never reported as recovery.
                      </p>
                    </div>
                  )}
                </div>
              </Card>
            )}
          </div>

        {/* Demoted Advanced Diagnostics: Custom Window, Rolling Stability MAD, n_eff table, Predicted vs Actual */}
        <AdvancedDisclosure
          title="Advanced stability diagnostics, custom window & predicted-vs-actual check"
          summary="Exploratory time window, rolling MAD stability, autocorrelation n_eff statistics & forecast comparison"
          testId="rec6-advanced-diagnostics"
        >
          <div className="tq-rec6">
            {rec && (
              <div className="tq-rec6-filters" data-testid="rec6-window-bar">
                <Pill tone={rec.verification_method === 'custom_window_exploratory' ? 'warn' : 'info'}>
                  {rec.verification_method === 'custom_window_exploratory'
                    ? 'Exploratory custom window'
                    : ((rec.post_window?.start_t != null && rec.pre_window?.end_t != null && rec.post_window.start_t > rec.pre_window.end_t + 1.0)
                      ? 'Settled post window (transient cut applied)'
                      : 'Initial causal post window')}
                </Pill>
                {ctl && selectedInt && (
                  <>
                    <label className="tq-sr" htmlFor="rec6-win-start">Custom window start timestamp</label>
                    <input id="rec6-win-start" className="tq-input" style={{ maxWidth: 125 }} placeholder="Start t" value={winStart} onChange={(e) => setWinStart(e.target.value)} data-testid="rec6-win-start" />
                    <label className="tq-sr" htmlFor="rec6-win-end">Custom window end timestamp</label>
                    <input id="rec6-win-end" className="tq-input" style={{ maxWidth: 125 }} placeholder="End t" value={winEnd} onChange={(e) => setWinEnd(e.target.value)} data-testid="rec6-win-end" />
                    <button
                      type="button"
                      className="tq-btn tq-btn-sm"
                      disabled={busy === 'verify' || !Number.isFinite(Number(winStart)) || !Number.isFinite(Number(winEnd)) || Number(winEnd) <= Number(winStart)}
                      onClick={() => verifyNow(selectedInt.intervention_id, { start: Number(winStart), end: Number(winEnd) })}
                      data-testid="rec6-win-apply"
                    >
                      Inspect window
                    </button>
                    {rec.verification_method === 'custom_window_exploratory' && (
                      <button
                        type="button"
                        className="tq-btn tq-btn-sm"
                        onClick={() => { setWinStart(''); setWinEnd(''); verifyNow(selectedInt.intervention_id, null); }}
                        data-testid="rec6-win-reset"
                      >
                        Reset causal
                      </button>
                    )}
                  </>
                )}
              </div>
            )}

            <div className="tq-rec6-equal2">
              <Card title="Statistical stability &amp; autocorrelation" icon={Activity} sub="Rolling non-overlapping medians ± MAD with Bartlett n_eff adjustment">
                {stabSeries.length > 0 ? (
                  <>
                    <TimeSeriesChart
                      title={`Rolling stability (${sigTab})`}
                      description={`Window size ${stability.window_size} samples`}
                      series={stabSeries}
                      height={300}
                      filename={`torqva-stability-${sigTab}`}
                    />
                    <ChartGuide
                      title="How to read rolling stability"
                      shows={`Non-overlapping post-intervention segment medians ± MAD spread for ${sigTab}.`}
                      howToRead="Flat medians with narrow MAD shading indicate settled, stable recovery without recurrence drift."
                      reading={`${stability.windows?.length || 0} stability segment(s) evaluated`}
                      limitations="Effective sample size (n_eff) is adjusted downward when readings are autocorrelated."
                    />
                  </>
                ) : (
                  <Empty>Collecting at least 6 valid post-intervention observations to render rolling stability segments.</Empty>
                )}
                {baRows.length > 0 && (
                  <div className="tq-table-wrap" style={{ marginTop: 10 }} data-testid="rec6-engineer-stats" tabIndex={0} role="region" aria-label="Engineering statistics table (scrolls sideways)">
                    <table className="tq-table tq-small">
                      <thead><tr><th scope="col">Signal</th><th scope="col" className="tq-th-num">n / n_eff</th><th scope="col" className="tq-th-num">Lag-1 r</th><th scope="col" className="tq-th-num">Slope/min</th><th scope="col" className="tq-th-num">Effect (MAD)</th></tr></thead>
                      <tbody>
                        {baRows.map((r) => (
                          <tr key={r.signal}>
                            <th scope="row">{r.label}</th>
                            <td className="tq-num tq-td-num">{r.after ? `${r.after.n} / ${r.after.n_eff}` : '—'}</td>
                            <td className="tq-num tq-td-num">{r.after ? numFmt(r.after.lag1_r, 2) : '—'}</td>
                            <td className="tq-num tq-td-num">{r.after?.slope_per_min != null ? numFmt(r.after.slope_per_min, 3) : '—'}</td>
                            <td className="tq-num tq-td-num">{r.effect_size_mad != null ? numFmt(r.effect_size_mad, 2) : '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>

              <Card
                title="Predicted vs. actual outcome"
                icon={FlaskConical}
                sub={pva.thermal_coverage_note || 'Predictions are contextual only, never proof of recovery'}
                right={<TermHelp term="prediction_interval" />}
              >
                {!pva.rows?.length ? (
                  <Empty>{pva.reason || 'No directly comparable prediction bound matches this intervention.'}</Empty>
                ) : (
                  <div className="tq-table-wrap" data-testid="rec6-pva-table" tabIndex={0} role="region" aria-label="Predicted versus actual table (scrolls sideways)">
                    <table className="tq-table tq-small">
                      <thead><tr><th scope="col">Signal</th><th scope="col" className="tq-th-num">Predicted</th><th scope="col" className="tq-th-num">Interval</th><th scope="col" className="tq-th-num">Actual post</th><th scope="col">Inside band</th></tr></thead>
                      <tbody>
                        {pva.rows.map((p, i) => (
                          <tr key={i}>
                            <th scope="row">{p.signal}</th>
                            <td className="tq-num tq-td-num">{numFmt(p.predicted, 2)} {p.unit}</td>
                            <td className="tq-num tq-td-num">{Array.isArray(p.band) ? `${numFmt(p.band[0], 1)}–${numFmt(p.band[1], 1)}` : '—'}</td>
                            <td className="tq-num tq-td-num">{numFmt(p.observed_after ?? p.observed, 2)}</td>
                            <td><Pill tone={p.inside_band ? 'ok' : 'warn'}>{p.inside_band ? 'yes' : 'no'}</Pill></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>
            </div>

            <AlertPanel
              tone={physical ? 'info' : 'sim'}
              icon={physical ? ShieldCheck : FlaskConical}
              title={physical ? 'Passive Evidence-Based Recovery Verification — Zero Device Writes' : 'Simulation Recovery Verification — Never Physical Proof'}
            >
              {physical
                ? 'Evaluates pre/post measured windows around recorded interventions without fabricating improvements. Unconfirmed or stopped-motor data never passes operational recovery.'
                : 'Evaluates simulated interventions and simulator outcomes on software runs only. Simulator recoveries never substitute for real motor validation.'}
            </AlertPanel>
          </div>
        </AdvancedDisclosure>

        {/* Demoted Learning Suitability, Provenance Metadata & Page 7 Handover */}
        <AdvancedDisclosure
          title="Continuous intelligence learning handover & provenance metadata"
          summary={p7 ? `Suitability: ${p7.learning_suitability}` : 'Learning eligibility gates, investigation snapshot & evidence digest'}
          testId="rec6-learning-disclosure"
        >
          {!p7 ? (
            <Empty>No learning evidence handover generated yet.</Empty>
          ) : (
            <div className="tq-rec6-inspect" data-testid="rec6-p7-handover">
              <div>
                <p className="tq-small" style={{ margin: '0 0 6px' }}>
                  <strong>Suitability:</strong> <Pill tone={p7.eligible_for_physical_model_training ? 'ok' : 'wait'}>{p7.learning_suitability}</Pill>{' '}
                  · <strong>Physical model training eligible:</strong> {String(p7.eligible_for_physical_model_training)}{' '}
                  · <strong>Candidate healthy ref eligible:</strong> {String(p7.eligible_candidate_healthy_reference)}{' '}
                  · <strong>Auto-retrain permitted:</strong> {String(p7.auto_retrain_permitted)}
                </p>
                <p className="tq-small tq-muted" style={{ margin: 0 }}>
                  Snapshot {p7.investigation_snapshot_id || invSnap?.snapshot_id || '—'} ({p7.confirmation_provenance}) · Digest {p7.evidence_digest || rec?.evidence_digest || '—'} · Policy {p7.policy_version}
                </p>
                {p7.post_intervention_evidence?.motion_acoustic_deltas && (
                  <p className="tq-small tq-muted" style={{ margin: '4px 0 0' }} data-testid="rec6-p7-motion-acoustic">
                    <strong>Motion &amp; acoustic deltas:</strong>{' '}
                    {Object.entries(p7.post_intervention_evidence.motion_acoustic_deltas).map(([k, d_]) => (
                      `${k}: ${d_.abs_delta_median != null ? `${d_.abs_delta_median > 0 ? '+' : ''}${numFmt(d_.abs_delta_median, k === 'sound_dbfs' ? 1 : 4)}` : '—'} ${d_.unit || ''}${d_.uncalibrated ? ' (uncalibrated)' : ''}`
                    )).join(' · ')}
                  </p>
                )}
                {p7.eligibility_reasons?.length > 0 && (
                  <p className="tq-small tq-muted" style={{ margin: '4px 0 0' }}>
                    <strong>Calibration readiness gate:</strong> {p7.eligibility_reasons[0]}
                  </p>
                )}
              </div>
              {go && (
                <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('learning')} data-testid="rec6-open-learning">
                  Open Continuous Intelligence <ArrowRight size={13} aria-hidden="true" />
                </button>
              )}
            </div>
          )}
        </AdvancedDisclosure>

            {!physical && simWorkbenchNode && (
              <AdvancedDisclosure
                title="Simulator orchestrator recovery outcomes"
                summary="Simulated pipeline outcomes & before/after checks"
                testId="rec6-sim-outcomes-disclosure"
              >
                {simWorkbenchNode}
              </AdvancedDisclosure>
            )}
          <Expand title="Recovery history &amp; verification timeline" summary={`${histRows.length} verification record(s)`} testid="rec6-history-expand">
            <WorkspaceSection
              title="Recovery history & verification timeline"
              summary="Review historical recovery verdicts, re-evaluate policy rules, and trace state transitions."
              compact
            >
              <div className="tq-rec6-hist-grid">
                <Card title="Recovery verification records" icon={History}>
                  <div className="tq-rec6-filters">
                    <input className="tq-input" placeholder="Search records…" aria-label="Search verification records" value={histFilter} onChange={(e) => setHistFilter(e.target.value)} data-testid="rec6-hist-search" />
                    <select className="tq-input" value={histVerdict} onChange={(e) => setHistVerdict(e.target.value)} data-testid="rec6-hist-verdict" aria-label="Filter records by verdict">
                      <option value="">All verdicts</option>
                      {Object.keys(VERDICT_TONE).map((v) => <option key={v} value={v}>{v.toLowerCase().replace(/_/g, ' ')}</option>)}
                    </select>
                  </div>
                  {!histRows.length ? (
                    <Empty>No historical recovery records match the current filter.</Empty>
                  ) : (
                    <div className="tq-table-wrap" data-testid="rec6-hist-table" tabIndex={0} role="region" aria-label="Verification history table (scrolls sideways)">
                      <table className="tq-table tq-small">
                        <thead><tr><th scope="col">ID</th><th scope="col">Verdict</th><th scope="col">Intervention</th><th scope="col">Re-evaluate</th></tr></thead>
                        <tbody>
                          {histRows.slice(0, 12).map((h) => (
                            <tr key={h.recovery_id}>
                              <th scope="row">{h.recovery_id} <span className="tq-muted">v{h.record_version || 1}</span></th>
                              <td><Pill tone={VERDICT_TONE[h.verdict] || 'info'}>{h.verdict}</Pill></td>
                              <td>{h.intervention_id} · {numFmt(h.post_coverage_s, 0)}s</td>
                              <td>
                                {ctl && (
                                  <button type="button" className="tq-btn tq-btn-sm" onClick={() => reevaluate(h.recovery_id)} disabled={busy === `reeval-${h.recovery_id}`}>
                                    Re-evaluate
                                  </button>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </Card>

                <Card title="Verification event timeline &amp; revisions" icon={Clock}>
                  {!(state?.timeline?.length || revisions.length) ? (
                    <Empty>No recovery events recorded yet.</Empty>
                  ) : (
                    <ul className="tq-rec6-timeline" data-testid="rec6-timeline-list">
                      {revisions.slice(0, 6).map((r) => (
                        <li key={r.revision_id} className="tq-rec6-ev">
                          <span><strong>{r.revision_id}</strong> ({clock(r.at)}, {r.trigger}): {r.from_verdict || 'INIT'} → <strong>{r.to_verdict}</strong></span>
                          <Pill tone={VERDICT_TONE[r.to_verdict] || 'info'}>{r.recovery_id}</Pill>
                        </li>
                      ))}
                      {(state?.timeline || []).slice(-6).reverse().map((ev, i) => (
                        <li key={i} className="tq-rec6-ev">
                          <span><strong>{clock(ev.at)}</strong> · {ev.summary}</span>
                          <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
                        </li>
                      ))}
                    </ul>
                  )}
                </Card>
              </div>
            </WorkspaceSection>
          </Expand>
        </EngineeringSection>
      </div>
    </>
  );
}
