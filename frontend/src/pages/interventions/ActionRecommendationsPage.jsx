// Page 4 — Action Recommendations workspace: dynamic multi-layer corrective decision intelligence,
// uncertainty-calibration aware deterministic ranking, Page 3 What-If counterfactual integration,
// operator decision lifecycle, actual intervention tracking & Page 6 Recovery Verification handover.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AcousticLevelsNote from '../../shared/AcousticLevelsNote.jsx';
import {
  Activity, AlertTriangle, ArrowRight, Check, CheckCircle2, ClipboardList, Clock, Compass,
  Download, FileCheck2, Flame, Gauge, GitCompare, History, Info, Layers, ListChecks, Loader2, Octagon, RefreshCw,
  Search, ShieldAlert, ShieldCheck, Sliders, Sparkles, WifiOff, Wrench, X, Zap,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import {
  AlertPanel, Card, Disclosure, Empty, ErrorBox, PageHead, Pill, ProvBadge, StatGrid, StatTile, Tabs,
  canControl, fmt, title,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { DiagnosticTimeline, Heatmap } from '../../shared/viz/charts.jsx';
import { SCALES } from '../../shared/viz/scale.js';
import {
  AdvancedDisclosure, AnalysisStatusBar, ChartGuide, ConclusionBanner, GuidedNextStep, RelatedPagesBar, TermHelp, WorkspaceSection, useAnalysisContext, useGuidedAnalysis,
} from '../../shared/IntelligenceWorkspace.jsx';
import { Assessment, EngineeringSection, Measure, MeasureGrid } from '../../shared/v2/blocks.jsx';
import { ActionWorkspace } from './ActionWorkspace.jsx';
import { planAction, planSimulationAction } from './actionPlan.js';
import { useActionExecutor } from './useActionExecutor.js';

const MIN_GAP_MS = 2500;

const CAT_LABELS = {
  electrical_inspection: 'Electrical check',
  mechanical_inspection: 'Mechanical check',
  thermal_management: 'Cooling check',
  sensor_communication: 'Sensor check',
  diagnostic_evidence: 'Further check',
  hypothetical_adjustment: 'Motor adjustment',
  speed_target_adjustment: 'Speed adjustment',
  pwm_adjustment: 'PWM duty adjustment',
  ramp_adjustment: 'Ramp adjustment',
  safe_stop: 'Safe stop',
  operator_maintenance: 'Maintenance',
};

function actionIconFor(rec) {
  const act = String(rec?.command_preview?.action || '').toUpperCase();
  if (act === 'STOP') return Octagon;
  if (act === 'SET_SPEED' || act === 'START') return Gauge;
  if (act === 'SET_PWM') return Zap;
  if (act === 'SET_RAMP') return Sliders;
  if (rec?.category === 'thermal_management') return Flame;
  if (rec?.category === 'mechanical_inspection') return Wrench;
  if (rec?.category === 'electrical_inspection') return Zap;
  if (rec?.category === 'sensor_communication') return Search;
  return CheckCircle2;
}

const INT_CATEGORIES = [
  ['operator_inspection', 'Operator inspection'],
  ['sensor_maintenance', 'Sensor maintenance'],
  ['electrical_inspection', 'Electrical inspection'],
  ['mechanical_inspection', 'Mechanical inspection'],
  ['cooling_maintenance', 'Cooling maintenance'],
  ['manual_operating_adjustment', 'Manual operating adjustment'],
  ['custom_maintenance', 'Custom maintenance activity'],
];

const APP_TONE = {
  SUPPORTED_INSPECTION: 'ok',
  SUPPORTED_EVIDENCE_COLLECTION: 'info',
  SUPPORTED_MAINTENANCE: 'ok',
  SIMULATION_ONLY_ACTION: 'sim',
  CONDITIONAL_HYPOTHETICAL: 'warn',
  INSUFFICIENT_SUPPORTING_EVIDENCE: 'wait',
  PHYSICAL_EXECUTION_NOT_VALIDATED: 'warn',
};

const EXEC_TONE = {
  PROPOSED: 'info',
  ACCEPTED: 'ok',
  PLANNED: 'wait',
  OPERATOR_REPORTED: 'info',
  COMMAND_SENT: 'wait',
  ACKNOWLEDGED: 'ok',
  EXECUTED: 'ok',
  FAILED: 'crit',
  CANCELLED: 'off',
  EXECUTION_UNCONFIRMED: 'warn',
};

const STATE_TONE = {
  RECOMMENDATIONS_AVAILABLE: 'warn',
  OPERATOR_DECISION_RECORDED: 'ok',
  RECOVERY_VERIFICATION_PENDING: 'info',
  MONITORING_RECOMMENDED: 'ok',
  WAITING_FOR_TELEMETRY: 'off',
};

const numFmt = (v, d = 2) => (typeof v === 'number' && Number.isFinite(v) ? fmt(v, d) : '—');
const clock = (ts) => {
  if (typeof ts !== 'number' || !Number.isFinite(ts)) return '—';
  if (ts < 1e8) return `${Math.round(ts)} s`;
  return new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
};
const downloadJson = (name, obj) => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
};
const downloadCsv = (name, rows) => {
  if (!rows.length) return;
  const cols = Object.keys(rows[0]);
  const esc = (v) => `"${String(v ?? '').replaceAll('"', '""')}"`;
  const csv = [cols.join(','), ...rows.map((r) => cols.map((c) => esc(typeof r[c] === 'object' ? JSON.stringify(r[c]) : r[c])).join(','))].join('\n');
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
};

function useThrottledOn(tick, fn) {
  const last = useRef(0);
  useEffect(() => {
    if (tick === undefined) return undefined;
    const id = setTimeout(() => { last.current = Date.now(); fn(); }, Math.max(0, MIN_GAP_MS - (Date.now() - last.current)));
    return () => clearTimeout(id);
  }, [tick, fn]);
}

export function ActionRecommendationsPage({
  mode = 'PHYSICAL',
  stream,
  d,
  role = 'viewer',
  go,
  stale = false,
  banner = null,
  extraSection = null,
  simActionSlot = null,
  simHistorySlot = null,
  activeTab,
  onTabChange,
  embedded = false,
}) {
  const physical = mode === 'PHYSICAL';
  const ctl = canControl(role);
  const cp = useCopilot();
  const [ctx, setCtx] = useAnalysisContext(mode);
  const ctxRef = useRef(ctx);
  ctxRef.current = ctx;

  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [localTab, setLocalTab] = useState('actions');
  const tab = activeTab ?? localTab;
  const setTab = onTabChange ?? setLocalTab;

  // Operator decision inputs (optional reason / observation — zero mandatory blockers)
  const [decReason, setDecReason] = useState('');
  const [decObs, setDecObs] = useState('');
  const [decBanner, setDecBanner] = useState(null);

  // Selected matrix cell
  const [matrixCell, setMatrixCell] = useState(null);

  // Page 3 What-If exploration parameters (passive comparison only)
  const [wfRpm, setWfRpm] = useState('1200');
  const [wfHorizon, setWfHorizon] = useState(60);
  const [wfCustom, setWfCustom] = useState(null);
  const [wfBusy, setWfBusy] = useState(false);

  // Intervention workspace form
  const [ivCat, setIvCat] = useState('operator_inspection');
  const [ivDesc, setIvDesc] = useState('');
  const [ivIntended, setIvIntended] = useState('');
  const [ivObs, setIvObs] = useState('');
  const [ivPlanned, setIvPlanned] = useState(false);
  const [ivBusy, setIvBusy] = useState(false);
  const [ivResult, setIvResult] = useState(null);
  const [handoverView, setHandoverView] = useState(null);

  // Filterable history
  const [histCat, setHistCat] = useState('');
  const [histStat, setHistStat] = useState('');
  const [histQ, setHistQ] = useState('');
  const historyRef = useRef(null);

  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const load = useCallback(async () => {
    try {
      const incArg = ctxRef.current?.incidentId || '';
      const rs = await api.recState(mode, incArg);
      if (alive.current && rs && typeof rs === 'object' && rs.overall) {
        setState(rs);
        setErr(null);
        setSelectedId((prev) => {
          const list = rs.recommendations || [];
          if (prev && list.some((r) => r.recommendation_id === prev)) return prev;
          const carriedRecId = ctxRef.current?.recommendationId;
          if (carriedRecId && list.some((r) => r.recommendation_id === carriedRecId)) return carriedRecId;
          return rs.selected_recommendation_id || list[0]?.recommendation_id || null;
        });
      }
    } catch (e) {
      if (alive.current) setErr(e);
    }
  }, [mode]);

  useEffect(() => {
    setState(null);
    setSelectedId(null);
    setWfCustom(null);
    setIvResult(null);
    setHandoverView(null);
    setDecBanner(null);
    setErr(null);
    load();
  }, [mode, load]);

  const tick = physical ? stream?.snap?.last_rx_unix ?? stream?.snap?.connection : d?.status?.t;
  useThrottledOn(tick, load);
  useEffect(() => {
    const id = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      load();
    }, 6000);
    const onVis = () => {
      if (typeof document !== 'undefined' && !document.hidden) load();
    };
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVis);
    return () => {
      clearInterval(id);
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVis);
    };
  }, [load]);

  const refreshCb = useCallback(async ({ setPhase }) => {
    setPhase('collecting');
    const incArg = ctxRef.current?.incidentId || '';
    const rs = await api.recRefresh(mode, incArg);
    if (!rs || typeof rs !== 'object' || !rs.overall) {
      throw new Error('The backend returned an incomplete recommendation update.');
    }
    setPhase('analysing');
    if (alive.current) {
      setState(rs);
      setErr(null);
    }
    const list = rs.recommendations || [];
    const nextRec = (selectedId ? list.find((r) => r.recommendation_id === selectedId) : null) || rs.selected_recommendation || list[0] || null;
    setCtx({
      ...(nextRec?.recommendation_id ? { recommendationId: nextRec.recommendation_id, focusLabel: nextRec.title } : {}),
      ...(nextRec?.incident_id || rs.active_incident_id ? { incidentId: nextRec?.incident_id || rs.active_incident_id } : {}),
      sourcePage: 'interventions',
    });
    return {
      status: !rs.online && list.length === 0 ? 'insufficient' : 'completed',
      incidentId: nextRec?.incident_id || rs.active_incident_id || ctxRef.current?.incidentId || null,
      outcome: rs.overall.state,
      summary: nextRec?.title || rs.overall.label,
      source: physical ? 'DERIVED' : 'SIMULATED',
    };
  }, [mode, selectedId, physical, setCtx]);

  const guided = useGuidedAnalysis({ mode, stageKey: 'actionRecommendations', onRun: refreshCb });

  const refreshNow = async () => {
    if (busy === 'refresh' || guided.isRunning) return;
    setBusy('refresh');
    try {
      await guided.run();
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const recs = state?.recommendations || [];
  const selectedRec = useMemo(
    () => recs.find((r) => r.recommendation_id === selectedId) || state?.selected_recommendation || recs[0] || null,
    [recs, selectedId, state?.selected_recommendation],
  );

  // Sync selected recommendation and incident ID into per-mode shared analysis context (zero loops)
  useEffect(() => {
    const nextRecId = selectedRec?.recommendation_id || null;
    const nextIncId = selectedRec?.incident_id || state?.active_incident_id || null;
    const nextFocus = selectedRec?.title || null;
    if (!nextRecId && !nextIncId) return;
    if (
      (nextRecId && ctx.recommendationId !== nextRecId) ||
      (nextIncId && ctx.incidentId !== nextIncId)
    ) {
      setCtx({
        ...(nextRecId ? { recommendationId: nextRecId } : {}),
        ...(nextIncId ? { incidentId: nextIncId } : {}),
        ...(nextFocus ? { focusLabel: nextFocus } : {}),
        sourcePage: 'interventions',
      });
    }
  }, [selectedRec?.recommendation_id, selectedRec?.incident_id, selectedRec?.title, state?.active_incident_id, ctx.recommendationId, ctx.incidentId]); // eslint-disable-line react-hooks/exhaustive-deps

  const selectRec = (rec) => {
    setSelectedId(rec.recommendation_id);
    setCtx({
      recommendationId: rec.recommendation_id,
      ...(rec.incident_id ? { incidentId: rec.incident_id } : {}),
      focusLabel: rec.title,
      sourcePage: 'interventions',
    });
  };

  const handleWorkspaceRecorded = useCallback((out) => {
    if (out?.state?.overall && alive.current) {
      const prevKey = selectedRec?.key;
      const nextRecs = out.state.recommendations || [];
      const sameKey = prevKey ? nextRecs.find((r) => r.key === prevKey) : null;
      if (sameKey) setSelectedId(sameKey.recommendation_id);
      setState(out.state);
    } else {
      load();
    }
  }, [selectedRec?.key, load]);

  const sharedExec = useActionExecutor({
    mode,
    stream,
    d,
    rec: selectedRec,
    canControl: ctl,
    ctx,
    setCtx,
    incidentId: state?.active_incident_id || ctx?.incidentId || null,
    onRecorded: handleWorkspaceRecorded,
    limits: state?.control_limits || null,
  });

  const handleDecision = async (action) => {
    if (!selectedRec || !ctl) return;
    setBusy(action);
    setDecBanner(null);
    try {
      const out = await api.recDecide(mode, selectedRec.recommendation_id, {
        action,
        reason: decReason,
        observations: decObs,
        idempotency_key: `${mode}-${selectedRec.recommendation_id}-${action}-${Math.floor(Date.now() / 3000)}`,
      });
      if (alive.current) {
        setDecBanner({
          action,
          id: out.receipt?.decision_id,
          rec: out.recommendation?.title,
          status: out.recommendation?.status,
        });
        setDecReason('');
        setDecObs('');
        await load();
      }
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const runWhatIfCompare = async () => {
    setWfBusy(true);
    try {
      const res = await api.recWhatIf(mode, {
        scenario_type: 'reduce_demand',
        target_rpm: wfRpm === '' ? null : Number(wfRpm),
        horizon_s: Number(wfHorizon),
      });
      if (alive.current) setWfCustom(res);
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setWfBusy(false);
    }
  };

  const submitIntervention = async (e) => {
    e.preventDefault();
    if (!ctl || ivDesc.trim().length < 3) return;
    setIvBusy(true);
    try {
      const out = await api.recIntervention(mode, {
        category: ivCat,
        action_description: ivDesc.trim(),
        intended_result: ivIntended.trim(),
        recommendation_id: selectedRec?.recommendation_id || null,
        incident_id: selectedRec?.incident_id || state?.active_incident_id || null,
        observations: ivObs.trim(),
        planned_only: ivPlanned,
        idempotency_key: `${mode.slice(0, 3)}-${ivCat.slice(0, 14)}-${ivDesc.trim().length}-${Math.floor(Date.now() / 4000)}`,
      });
      if (alive.current) {
        setIvResult(out);
        setHandoverView(out.handover_contract);
        setIvDesc('');
        setIvIntended('');
        setIvObs('');
        await load();
      }
    } catch (er) {
      if (alive.current) setErr(er);
    } finally {
      if (alive.current) setIvBusy(false);
    }
  };

  const inspectHandover = async (intId) => {
    try {
      const hc = await api.recHandover(mode, intId);
      if (alive.current) setHandoverView(hc);
    } catch (e) {
      if (alive.current) setErr(e);
    }
  };

  const whatifData = wfCustom || state?.whatif_comparison;
  const calib = state?.calibration || {};
  const calibReady = state?.calibration_readiness || state?.engine_meta?.calibration_readiness || null;
  const ds = state?.decision_summary || {};
  const mat = state?.comparison_matrix || { rows: [], columns: [], values: [] };
  const evHeat = state?.evidence_heatmap || { rows: [], columns: [], values: [] };
  const interventions = state?.interventions || [];
  const decisions = state?.decision_history || [];
  const recHistory = state?.recommendation_history || [];

  const filteredInterventions = useMemo(() => {
    const q = histQ.trim().toLowerCase();
    return interventions.filter((iv) => {
      if (histCat && iv.category !== histCat) return false;
      if (histStat && iv.execution_state !== histStat && iv.verification_status !== histStat) return false;
      if (q && !JSON.stringify(iv).toLowerCase().includes(q)) return false;
      return true;
    });
  }, [interventions, histCat, histStat, histQ]);

  const timelineEvents = useMemo(() => {
    const evs = state?.timeline || [];
    return evs.map((ev, i) => ({
      id: ev.id || `ev-${i}`,
      t: ev.at,
      lane: ev.kind?.startsWith('intervention') ? 2 : ev.kind?.startsWith('decision') ? 1 : 0,
      kind: ev.kind,
      label: ev.summary,
    }));
  }, [state?.timeline]);

  const channelEvidenceRows = useMemo(() => {
    const physVals = stream?.snap?.values || {};
    const simWin = d?.status?.last_window || {};
    const sq = state?.sensor_quality || {};
    const missing = new Set((sq.missing_signals || []).map((x) => String(x).toLowerCase()));
    const staleSigs = new Set((sq.stale_signals || []).map((x) => String(x).toLowerCase()));
    const defs = [
      ['rpm', 'Shaft speed', 'RPM', 0, ['rpm', 'speed']],
      ['housing', 'Housing temperature', '°C', 1, ['housing', 'temp']],
      ['current', 'Motor current', 'A', 2, ['current']],
      ['voltage', 'Bus voltage', 'V', 2, ['voltage']],
      ['vib_rms', 'Vibration RMS', 'g', 3, ['vib_rms', 'vibration']],
      ['accel_variability', 'Accel variability', 'g', 3, ['accel']],
      ['sound_dbfs', 'Acoustic level', 'dBFS', 1, ['sound', 'acoustic']],
    ];
    const heatRows = evHeat.rows || [];
    const heatVals = evHeat.values || [];
    const rows = [];
    defs.forEach(([k, lbl, unit, digits, aliases]) => {
      const pv = physVals[k];
      const sv = simWin[k];
      const heatIdx = heatRows.findIndex((r) => aliases.some((a) => String(r).toLowerCase().includes(a)));
      const hasLive = physical ? (pv && pv.value != null) : (sv != null);
      if (!hasLive && heatIdx < 0 && !missing.has(k) && !staleSigs.has(k)) return;
      const rawVal = physical ? pv?.value : sv;
      const valStr = typeof rawVal === 'number' && Number.isFinite(rawVal)
        ? `${k === 'rpm' ? Math.round(rawVal).toLocaleString('en-US') : numFmt(rawVal, digits)} ${pv?.unit || unit}`
        : '—';
      const dqNorm = heatIdx >= 0 ? heatVals[heatIdx]?.[0] : null;
      const pctAvail = missing.has(k)
        ? 0
        : staleSigs.has(k)
          ? 50
          : typeof dqNorm === 'number' && Number.isFinite(dqNorm)
            ? Math.round(Math.min(1, Math.max(0, dqNorm)) * 100)
            : (sq.completeness_pct != null ? Math.round(sq.completeness_pct) : null);
      const status = missing.has(k)
        ? 'Missing'
        : staleSigs.has(k) || pv?.stale
          ? 'Stale'
          : (pv?.source ? title(pv.source) : (physical ? (hasLive ? 'Measured' : 'Available') : 'Simulated'));
      rows.push({
        key: k,
        label: (heatIdx >= 0 ? heatRows[heatIdx] : null) || pv?.label || lbl,
        unit: pv?.unit || unit,
        reading: valStr,
        completeness: pctAvail != null ? `${pctAvail}%` : '—',
        status,
      });
    });
    return rows;
  }, [stream?.snap?.values, d?.status?.last_window, state?.sensor_quality, evHeat, physical]);

  const tradeoffPoints = useMemo(() => {
    return recs.map((r) => {
      const eb = r.expected_benefit || {};
      const dt = eb.delta_housing_c;
      const lo = typeof eb.lo_housing_c === 'number' && Number.isFinite(eb.lo_housing_c) ? eb.lo_housing_c : null;
      const hi = typeof eb.hi_housing_c === 'number' && Number.isFinite(eb.hi_housing_c) ? eb.hi_housing_c : null;
      const spread = (hi != null && lo != null) ? Math.max(0, hi - lo) : null;
      const dRpm = typeof eb.delta_rpm === 'number' && Number.isFinite(eb.delta_rpm) ? eb.delta_rpm : null;
      const dI = typeof eb.delta_current_a === 'number' && Number.isFinite(eb.delta_current_a) ? eb.delta_current_a : null;
      return {
        id: r.recommendation_id,
        title: r.title,
        rank: r.rank,
        score: r.ranking_score,
        deltaHousing: typeof dt === 'number' && Number.isFinite(dt) ? dt : null,
        loHousing: lo,
        hiHousing: hi,
        intervalWidth: spread,
        deltaRpm: dRpm,
        deltaCurrent: dI,
        calibrated: !!eb.calibrated,
      };
    });
  }, [recs]);

  const askForRec = (rec, customQuestion) => {
    if (!rec) return;
    cp.ask(
      {
        incident: rec.incident_id || state?.active_incident_id || undefined,
        selection: {
          kind: 'recommendation',
          page: 'interventions',
          recommendation_id: rec.recommendation_id,
          label: rec.title,
          category: rec.category,
          rank: rec.rank,
          ranking_score: rec.ranking_score,
          ranking_rationale: rec.ranking_rationale,
          model_applicability: rec.model_applicability,
          execution_eligibility: rec.execution_eligibility,
          delta_housing_c: rec.expected_benefit?.delta_housing_c ?? null,
          calibration_level: calib.level,
          summary: rec.explanation,
        },
      },
      customQuestion || `Explain rank #${rec.rank} (${rec.title}), its supporting evidence, missing information, and uncertainty limits.`,
    );
  };

  const conclTone = STATE_TONE[state?.overall?.state] === 'warn'
    ? 'warn'
    : STATE_TONE[state?.overall?.state] === 'ok'
      ? 'ok'
      : STATE_TONE[state?.overall?.state] === 'off'
        ? 'neutral'
        : 'info';

  const tabsList = [
    { key: 'actions', label: 'Recommended Actions & Log', icon: ListChecks, count: recs.length },
    { key: 'evidence', label: 'Evidence & Trade-Offs', icon: GitCompare },
    ...(simActionSlot ? [{ key: 'sim', label: 'Simulation Gate & Approvals', icon: ShieldCheck }] : []),
    ...(simHistorySlot || decisions.length > 0 || recHistory.length > 0
      ? [{ key: 'history', label: 'History & Receipts', icon: History, count: interventions.length + decisions.length }]
      : []),
  ];

  return (
    <>
      {!embedded && (
        <PageHead
          title="Action Recommendations"
          sub="Review safe corrective options, preview changes, and apply an action."
          right={(
            <div className="tq-rc4-head-actions">
              <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
              <button
                type="button"
                className="tq-btn tq-primary tq-btn-sm"
                onClick={refreshNow}
                disabled={busy === 'refresh' || guided.isRunning}
                data-testid="rc4-refresh"
              >
                {busy === 'refresh' || guided.isRunning ? <Loader2 size={14} className="tq-spin" /> : <ListChecks size={14} />}
                {busy === 'refresh' || guided.isRunning ? 'Generating…' : 'Generate Actions'}
              </button>
              <AskCopilot
                label="Ask Copilot"
                selection={selectedRec ? {
                  kind: 'recommendation',
                  recommendation_id: selectedRec.recommendation_id,
                  label: selectedRec.title,
                  rank: selectedRec.rank,
                  ranking_score: selectedRec.ranking_score,
                  calibration_level: calib.level,
                } : null}
                incident={state?.active_incident_id || undefined}
                question="Why is the top corrective option ranked first, what evidence supports it, and what uncertainty limits apply?"
              />
            </div>
          )}
        />
      )}

      <div className="tq-rc4 dv2" data-testid="recommendations-page">
        <AnalysisStatusBar
          status={guided.status}
          durationMs={guided.durationMs}
          completedAt={guided.completedAt}
          source={physical ? 'Evidence-ranked options' : 'Simulation options'}
          dataQuality={state ? `${recs.length} option(s) ranked` : null}
          contextLabel={state?.active_incident_id || ctx?.incidentId ? `Incident ${state?.active_incident_id || ctx.incidentId}` : null}
          error={guided.error}
          onCancel={guided.cancel}
          onAnalyzeAgain={refreshNow}
        />
        {stale && (
          <AlertPanel tone="warn" icon={WifiOff} title="Stale polling view">
            Live backend updates were delayed; recommendation state reflects the latest available snapshot.
          </AlertPanel>
        )}
        <ErrorBox error={err} />

        <MeasureGrid cols={4} label="Action recommendations overview">
          <Measure testid="rc4-tile-options" label="Recommended actions" value={String(ds.available_options ?? 0)} note={state?.overall?.label || 'Evaluating evidence'} />
          <Measure testid="rc4-tile-priority" label="Top recommendation" value={ds.highest_priority_category ? (CAT_LABELS[ds.highest_priority_category] || title(ds.highest_priority_category)) : '—'}
            tone={state?.active_incident_id ? 'warn' : undefined} note={ds.highest_priority_title || 'No corrective action needed'} />
          <Measure testid="rc4-tile-calib" label="Forecast calibration" value={calib.calibration_insufficient ? 'Insufficient' : title(calib.level)} tone={calib.calibration_insufficient ? 'warn' : undefined}
            note={calib.observed_thermal_coverage != null ? `Coverage ${(calib.observed_thermal_coverage * 100).toFixed(1)}% · ${calib.verified_forecast_count || 0} verified` : 'Unverified (advisory only)'} />
          <Measure testid="rc4-tile-intervention" label="Action status" value={ds.latest_intervention ? title(ds.latest_intervention.execution_state) : 'Not applied'}
            note={ds.pending_verification_count > 0 ? `${ds.pending_verification_count} awaiting Recovery Verification` : 'Choose an action below'} />
        </MeasureGrid>

        {/* Two balanced desktop columns: Left = Current situation + Selectable Options | Right = Selected Action Preview, Controls, Execution & Next Step */}
        <div className="tq-rc4-workspace" id="rc4-sec-decision">
          <div className="tq-rc4-col">
            <Assessment tone={conclTone === 'crit' || conclTone === 'warn' || conclTone === 'ok' ? conclTone : 'neutral'} state={state?.overall?.state} testid="rc4-conclusion"
              title={recs[0]?.title || state?.overall?.label || 'Evaluating corrective options'}>
              <span data-testid="rc4-sit-what" hidden={(state?.situation?.what || '') === (recs[0]?.title || state?.overall?.label || '')}>
                {state?.situation?.what || (state ? 'Evaluating corrective options' : 'Evaluating shared telemetry…')}
              </span>{!/[.!?…]$/.test(String(state?.situation?.what || '')) && state?.situation?.what && (state?.situation?.what || '') !== (recs[0]?.title || state?.overall?.label || '') ? '.' : ''}
              {' '}
              {selectedRec?.ranking_rationale || state?.situation?.why || ''}
              {' '}
              <span data-testid="rc4-calib-note" className="tq-muted">
                {physical
                  ? 'Nothing is sent until you press Apply Selected Action or STOP.'
                  : 'Simulation mode: runs safely inside the software simulator.'}
              </span>
            </Assessment>

            <Card
              title="Recommended Actions"
              icon={Layers}
              sub="Choose the best action for this situation."
              right={<Pill tone="info">{recs.length} option(s)</Pill>}
            >
              {!recs.length ? (
                <Empty>No options generated yet. Click Generate Actions above.</Empty>
              ) : (
                <ul className="tq-rc4-list" data-testid="rc4-ranked-list">
                  {recs.map((rec, idx) => {
                    const optLetter = idx < 26 ? String.fromCharCode(65 + idx) : String(idx + 1);
                    const isSel = selectedRec?.recommendation_id === rec.recommendation_id;
                    const eb = rec.expected_benefit;
                    const cmdPrev = rec.command_preview;
                    const hasCmd = Boolean(cmdPrev && cmdPrev.action);
                    const cardPlan = physical
                      ? planAction({ mode, rec, snap: stream?.snap, canControl: ctl, limits: state?.control_limits })
                      : planSimulationAction({ rec, d, canControl: ctl, limits: state?.control_limits });
                    const isMotorOpt = cardPlan.kind && cardPlan.kind !== 'manual';
                    const curRpm = rec.current_condition?.rpm;
                    const propRpm = rec.proposed_condition?.rpm;
                    const propDuty = rec.proposed_condition?.duty_pct;
                    const Icon = actionIconFor(rec);
                    return (
                      <li key={rec.recommendation_id} className={`tq-rc4-opt-item ${isSel ? 'is-selected' : ''}`}>
                        <button
                          type="button"
                          className={`tq-rc4-opt ${isSel ? 'is-selected' : ''}`}
                          onClick={() => selectRec(rec)}
                          data-testid={`rc4-opt-${rec.key}`}
                          aria-pressed={isSel}
                        >
                          <div className="tq-rc4-opt-top">
                            <span className="tq-rc4-opt-rank">
                              <span className="tq-rc4-rank-badge" aria-hidden="true">Option {optLetter}{idx === 0 ? ' · #1' : ''}</span>
                              <Icon size={15} aria-hidden="true" style={{ flexShrink: 0 }} />
                              <span>{rec.title}</span>
                            </span>
                            <span className="tq-rc4-meta-row">
                              <Pill tone={hasCmd ? 'info' : 'ok'}>
                                {hasCmd ? 'Motor command' : 'Manual check'}
                              </Pill>
                              {idx === 0 && <Pill tone="warn">Recommended</Pill>}
                            </span>
                          </div>
                          <p className="tq-small tq-muted" style={{ margin: 0 }}>{rec.rationale}</p>
                          {(hasCmd || (eb && typeof eb.delta_housing_c === 'number')) && (
                            <div className="tq-rc4-opt-meta">
                              {hasCmd && (
                                <span className="tq-small tq-num">
                                  <strong>{cmdPrev.label || cmdPrev.action}</strong>
                                  {curRpm != null && propRpm != null ? ` (${Math.round(curRpm)} → ${Math.round(propRpm)} rpm)` : (propDuty != null ? ` (duty → ${propDuty}%)` : '')}
                                </span>
                              )}
                              {eb && typeof eb.delta_housing_c === 'number' && (
                                <Pill tone={eb.calibrated ? 'ok' : 'warn'}>
                                  {eb.delta_housing_c > 0 ? '+' : ''}{numFmt(eb.delta_housing_c, 1)} °C expected
                                </Pill>
                              )}
                              {rec.status && rec.status !== 'available_for_review' && (
                                <Pill tone={rec.status === 'accepted' ? 'ok' : rec.status === 'rejected' ? 'crit' : 'wait'}>
                                  {title(rec.status)}
                                </Pill>
                              )}
                            </div>
                          )}
                        </button>
                        {isMotorOpt && (
                          <div className="tq-row tq-rc4-card-foot">
                            <span className="tq-small tq-muted">
                              {cardPlan.executable
                                ? (physical ? `Ready · ${cmdPrev?.action || 'command'}` : 'Ready · simulator')
                                : (cardPlan.blockers?.[0]?.text || 'Currently unavailable')}
                            </span>
                            <button
                              type="button"
                              className="tq-btn tq-primary tq-btn-sm"
                              disabled={!cardPlan.executable || sharedExec.sending}
                              onClick={() => {
                                selectRec(rec);
                                sharedExec.execute(rec);
                              }}
                              data-testid={`rc4-quick-apply-${rec.key}`}
                            >
                              {sharedExec.sending && isSel ? 'Applying…' : `Apply Option ${optLetter}`}
                            </button>
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </Card>
          </div>

          <div className="tq-rc4-col">
            <ActionWorkspace
              mode={mode} stream={stream} d={d} rec={selectedRec} canControl={ctl} ctx={ctx} setCtx={setCtx} incidentId={state?.active_incident_id || ctx?.incidentId || null}
              go={go} executor={sharedExec} onRecorded={handleWorkspaceRecorded} limits={state?.control_limits || null}
              onOpenSimGate={simActionSlot ? () => { setTab('sim'); document.getElementById('rc4-engineering')?.scrollIntoView?.({ block: 'start' }); } : undefined}
            />

            {selectedRec && (
              <details className="dv2-expand" data-testid="rc4-details-disclosure">
                <summary>
                  <span>Option details, evidence &amp; review decision</span>
                  <span className="dv2-sub">Why suggested, facts &amp; Accept / Defer / Reject</span>
                </summary>
                <div className="dv2-expand-body" data-testid="rc4-selected-detail">
                  <div className="tq-row" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap' }}>
                    <span className="tq-small"><strong>{selectedRec.title}</strong></span>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => askForRec(selectedRec)} data-testid="rc4-ask-selected"><Sparkles size={14} /> Ask Copilot</button>
                  </div>
                  <div className="tq-rc4-calib-box" data-testid="rc4-ranking-why">
                    <strong>Why suggested:</strong> {selectedRec.ranking_rationale}
                  </div>
                  <div className="tq-rc4-ev-grid">
                    <div className="tq-rc4-ev-box">
                      <h4>Supporting facts</h4>
                      {selectedRec.supporting_evidence?.length ? (
                        <ul>{selectedRec.supporting_evidence.map((s, idx) => <li key={idx}>{s}</li>)}</ul>
                      ) : <p className="tq-muted">No extra observations listed.</p>}
                    </div>
                    <div className="tq-rc4-ev-box">
                      <h4>Limitations &amp; verification</h4>
                      <ul>
                        {(selectedRec.missing_evidence || []).map((m, idx) => <li key={`m-${idx}`}>Missing: {m}</li>)}
                        {(selectedRec.verification_criteria || []).map((v, idx) => <li key={`v-${idx}`}><strong>Verify:</strong> {v}</li>)}
                        {!selectedRec.missing_evidence?.length && !selectedRec.verification_criteria?.length && (
                          <li className="tq-muted">Monitor motor response after applying.</li>
                        )}
                      </ul>
                    </div>
                  </div>
                  <div className="tq-rc4-decide-box" data-testid="rc4-decide-box">
                    <div className="tq-rc4-form-grid">
                      <label className="tq-rc4-field">
                        <strong>Decision reason (optional)</strong>
                        <input className="tq-input" value={decReason} onChange={(e) => setDecReason(e.target.value)} placeholder="Optional note" data-testid="rc4-dec-reason" />
                      </label>
                      <label className="tq-rc4-field">
                        <strong>Operator observation (optional)</strong>
                        <input className="tq-input" value={decObs} onChange={(e) => setDecObs(e.target.value)} placeholder="Field observation" data-testid="rc4-dec-obs" />
                      </label>
                    </div>
                    <div className="tq-row" style={{ flexWrap: 'wrap' }}>
                      <button type="button" className="tq-btn tq-primary tq-btn-sm" disabled={!ctl || !!busy} onClick={() => handleDecision('accept')} data-testid="rc4-btn-accept">
                        <Check size={14} /> Accept
                      </button>
                      <button type="button" className="tq-btn tq-btn-sm" disabled={!ctl || !!busy} onClick={() => handleDecision('defer')} data-testid="rc4-btn-defer">
                        <Clock size={14} /> Defer
                      </button>
                      <button type="button" className="tq-btn tq-danger tq-btn-sm" disabled={!ctl || !!busy} onClick={() => handleDecision('reject')} data-testid="rc4-btn-reject">
                        <X size={14} /> Reject
                      </button>
                    </div>
                    {decBanner && (
                      <div className="tq-callout ok" role="status" data-testid="rc4-dec-banner">
                        Recorded decision receipt <strong>{decBanner.id}</strong> ({decBanner.status}) for “{decBanner.rec}”. No hardware command was sent.
                      </div>
                    )}
                  </div>
                </div>
              </details>
            )}

            {go && (
              <GuidedNextStep
                eyebrow={guided.status === 'completed' ? 'Recommendations ready' : 'Next step'}
                tone={ds.pending_verification_count > 0 || ctx?.actionId ? 'ok' : (state?.active_incident_id ? 'warn' : 'info')}
                title="Continue to Recovery Verification"
                why={ctx?.actionId || ds.latest_intervention
                  ? `Carry action ${ctx?.actionId || ds.latest_intervention?.intervention_id} to verify whether the motor recovered.`
                  : 'Continue to Recovery Verification to verify whether the action improved motor behavior.'}
                warning={!(ctx?.actionId || ctx?.commandId || ds.latest_intervention || ds.pending_verification_count > 0)
                  ? 'No corrective action has been executed yet — Recovery Verification can still open, though it has not yet obtained the required post-action evidence.'
                  : null}
                continueLabel="Verify Recovery"
                continueTestId="rc4-continue-recovery"
                onContinue={() => {
                  const carryActionId = ctx?.actionId || ds.latest_intervention?.intervention_id || null;
                  setCtx({
                    ...(selectedRec?.recommendation_id ? { recommendationId: selectedRec.recommendation_id } : {}),
                    ...(carryActionId ? { actionId: carryActionId } : {}),
                    ...(state?.active_incident_id || ctx?.incidentId ? { incidentId: state?.active_incident_id || ctx?.incidentId } : {}),
                    sourcePage: 'interventions',
                  });
                  go('recovery');
                }}
                prevLabel="Root Cause Analysis"
                onPrev={() => go('tests')}
                onAnalyzeAgain={refreshNow}
                analyzeAgainDisabled={busy === 'refresh' || guided.isRunning}
              />
            )}
          </div>
        </div>

        <EngineeringSection testid="rc4-engineering" sub="Scoring weights, calibration readiness, counterfactual curves, simulation gate, and intervention history.">
          {calibReady && (
            <div className="tq-rc4-calib-box" data-testid="rc4-calib-readiness">
              {calibReady.ready
                ? `Forecast calibration ready on ${calibReady.qualified_outcomes} VERIFIED_PHYSICAL outcome(s).`
                : `Calibration readiness: ${calibReady.qualified_outcomes ?? 0}/${calibReady.required_outcomes ?? 10} confirmed outcomes (${calibReady.verified_physical_sessions ?? 0} VERIFIED_PHYSICAL session(s)). ${calib.summary_note || ''}`}
            </div>
          )}
          {selectedRec?.ranking_breakdown && (
            <AdvancedDisclosure title="Criteria breakdown & deterministic weights" summary={`Score ${numFmt(selectedRec.ranking_score, 3)}`} testId="rc4-eng-breakdown">
              <div className="tq-table-wrap">
                <table className="tq-table tq-small">
                  <thead><tr><th scope="col">Criterion</th><th scope="col" className="tq-th-num">Normalized score</th><th scope="col" className="tq-th-num">Weight</th><th scope="col" className="tq-th-num">Contribution</th></tr></thead>
                  <tbody>
                    {Object.entries(selectedRec.ranking_breakdown).map(([k, cell]) => (
                      <tr key={k}>
                        <th scope="row">{title(k)}</th>
                        <td className="tq-num">{cell.score != null ? numFmt(cell.score, 2) : '— (excluded)'}</td>
                        <td className="tq-num">{numFmt(cell.weight, 2)}</td>
                        <td className="tq-num">{cell.weighted_contribution != null ? numFmt(cell.weighted_contribution, 3) : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </AdvancedDisclosure>
          )}
          <Tabs label="Action Recommendations views" idBase="tq-rc4" value={tab} onChange={setTab} tabs={tabsList} />

          {tab === 'actions' && (
            <WorkspaceSection
              id="rc4-sec-interventions"
              title="Log maintenance or field intervention"
              summary="Record an inspection, physical adjustment, or planned intervention to capture the pre-action window for Recovery Verification."
            >
              <Card
                title="Intervention & Recovery handover log"
                icon={Wrench}
                right={go && <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('recovery')}>Recovery Verification <ArrowRight size={13} /></button>}
              >
                <form onSubmit={submitIntervention} data-testid="rc4-intervention-form" style={{ display: 'grid', gap: 10 }}>
                  <div className="tq-rc4-form-grid">
                    <label className="tq-rc4-field">
                      <strong>Category</strong>
                      <select className="tq-input" value={ivCat} onChange={(e) => setIvCat(e.target.value)} data-testid="rc4-iv-cat">
                        {INT_CATEGORIES.map(([k, lb]) => <option key={k} value={k}>{lb}</option>)}
                      </select>
                    </label>
                    <label className="tq-rc4-field">
                      <strong>Linked option</strong>
                      <input className="tq-input" readOnly value={selectedRec ? `${selectedRec.recommendation_id} — ${selectedRec.title}` : 'None selected'} />
                    </label>
                    <label className="tq-rc4-field">
                      <strong>Intended outcome</strong>
                      <input className="tq-input" value={ivIntended} onChange={(e) => setIvIntended(e.target.value)} placeholder="e.g. Restore airflow / check coupling" />
                    </label>
                  </div>
                  <label className="tq-rc4-field">
                    <strong>Action or inspection description</strong>
                    <input className="tq-input" required minLength={3} value={ivDesc} onChange={(e) => setIvDesc(e.target.value)} placeholder="Describe inspection findings, wiring fix, cooling check, or manual adjustment" data-testid="rc4-iv-desc" />
                  </label>
                  <div className="tq-rc4-form-grid">
                    <label className="tq-rc4-field">
                      <strong>Field observations (optional)</strong>
                      <input className="tq-input" value={ivObs} onChange={(e) => setIvObs(e.target.value)} placeholder="Optional field notes" />
                    </label>
                    <label className="tq-rc4-field" style={{ alignSelf: 'end' }}>
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                        <input type="checkbox" checked={ivPlanned} onChange={(e) => setIvPlanned(e.target.checked)} />
                        <span>Record as planned (not yet executed)</span>
                      </span>
                    </label>
                  </div>
                  <div className="tq-row" style={{ flexWrap: 'wrap' }}>
                    <button type="submit" className="tq-btn tq-primary" disabled={!ctl || ivBusy || ivDesc.trim().length < 3} data-testid="rc4-iv-submit">
                      {ivBusy ? <Loader2 size={14} className="tq-spin" /> : <ClipboardList size={14} />}
                      Record intervention &amp; prepare Recovery handover
                    </button>
                    {!ctl && <span className="tq-small tq-muted">Operator or admin role required to record interventions.</span>}
                  </div>
                </form>

                {ivResult && (
                  <div className="tq-callout ok tq-mt" role="status" data-testid="rc4-iv-recorded">
                    Recorded <strong>{ivResult.intervention?.intervention_id}</strong> ({ivResult.intervention?.execution_state} · provenance {ivResult.intervention?.execution_provenance}). Handover status: <strong>{title(ivResult.intervention?.verification_status)}</strong>.
                  </div>
                )}

                {handoverView && (
                  <div className="tq-rc4-ev-box tq-mt" data-testid="rc4-handover-preview">
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
                      <h4>{handoverView.contract_version} · {handoverView.intervention_id}</h4>
                      <button type="button" className="tq-btn tq-btn-sm" onClick={() => downloadJson(`${handoverView.intervention_id}-handover.json`, handoverView)}>
                        <Download size={13} /> Export Handover JSON
                      </button>
                    </div>
                    <p className="tq-small" style={{ margin: '4px 0 0' }}>
                      Pre-intervention samples: <strong>{handoverView.pre_intervention_window?.sample_count ?? 0}</strong> ({numFmt(handoverView.pre_intervention_window?.window_span_s, 1)} s) · Status: <strong>{title(handoverView.verification_status)}</strong> · Learning eligible: <strong>{handoverView.learning_eligible ? 'yes' : 'no (requires verified recovery)'}</strong>
                    </p>
                  </div>
                )}
              </Card>
            </WorkspaceSection>
          )}

          {tab === 'sim' && simActionSlot && (
            <div className="tq-mt" data-testid="rc4-sim-tab">
              {simActionSlot}
            </div>
          )}

          {tab === 'evidence' && (
            <WorkspaceSection
              id="rc4-sec-evidence"
              title="Decision criteria, channel health & predicted effects"
              helpTerm="conformal_calibration"
              summary="Normalized option scores, native-unit channel measurements, and signed counterfactual temperature shifts with uncertainty bounds."
            >
              {banner}

              <div className="tq-rc4-grid2">
                <div data-testid="rc4-matrix-wrap">
                  <Heatmap
                    title="Decision comparison matrix"
                    description={mat.scale_note || 'Normalized criteria [0–1]; — indicates unavailable value'}
                    rows={mat.rows || []}
                    columns={mat.columns || []}
                    values={mat.values || []}
                    unit=""
                    domain={[0, 1]}
                    scale={SCALES.viridis}
                    provenance={physical ? 'DERIVED' : 'SIMULATED'}
                    filename="torqva-decision-comparison"
                    onSelect={(cell) => {
                      const rIdx = (mat.rows || []).indexOf(cell.row);
                      const cIdx = (mat.columns || []).indexOf(cell.column);
                      const note = rIdx >= 0 && cIdx >= 0 ? mat.cell_notes?.[rIdx]?.[cIdx] : '';
                      setMatrixCell({ ...cell, note, recommendation_id: mat.row_ids?.[rIdx] });
                    }}
                    askCopilot={(cell) => cp.ask(
                      { selection: { kind: 'decision_matrix_cell', page: 'interventions', ...cell }, incident: state?.active_incident_id || undefined },
                      `Explain decision comparison matrix cell "${cell.row} / ${cell.column}" (value ${cell.value ?? 'unavailable'}).`,
                    )}
                  />
                  <ChartGuide
                    title="How to read the decision matrix"
                    shows="Normalized [0–1] scores across ranking criteria for every option."
                    howToRead="Higher cells indicate stronger support on that criterion; dashes (—) are excluded from scoring."
                    reading={matrixCell ? `${matrixCell.row} · ${matrixCell.column}: ${matrixCell.value != null ? numFmt(matrixCell.value, 2) : 'Unavailable'}` : 'Click any cell to inspect criterion notes'}
                  />
                  {matrixCell && (
                    <div className="tq-rc4-cell-info" data-testid="rc4-matrix-cell-detail">
                      <span>
                        <strong>{matrixCell.row}</strong> · {matrixCell.column}:{' '}
                        {matrixCell.value != null ? numFmt(matrixCell.value, 2) : 'Unavailable (excluded)'}
                        {matrixCell.note ? ` — ${matrixCell.note}` : ''}
                      </span>
                    </div>
                  )}
                </div>

                <Card
                  title="Channel signal quality & native readings"
                  icon={Activity}
                  sub="Native units preserved separately per channel (no mixed-unit normalization)"
                  right={<ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />}
                >
                  {physical && <AcousticLevelsNote mode={mode} context="recommendation" />}
                  {!channelEvidenceRows.length ? (
                    <Empty>Channel measurements appear once telemetry is active.</Empty>
                  ) : (
                    <div className="tq-table-wrap" data-testid="rc4-ev-table">
                      <table className="tq-table tq-small">
                        <thead>
                          <tr>
                            <th scope="col">Channel</th>
                            <th scope="col" className="tq-th-num">Reading</th>
                            <th scope="col" className="tq-th-num">Data completeness</th>
                            <th scope="col">Status</th>
                          </tr>
                        </thead>
                        <tbody>
                          {channelEvidenceRows.map((row) => (
                            <tr key={row.key}>
                              <th scope="row">{row.label}</th>
                              <td className="tq-num">{row.reading}</td>
                              <td className="tq-num">{row.completeness}</td>
                              <td>
                                <Pill tone={row.status === 'Missing' || row.status === 'Stale' ? 'warn' : 'ok'}>
                                  {row.status}
                                </Pill>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </Card>
              </div>

              <Card
                title="Signed thermal shift vs conformal uncertainty"
                icon={GitCompare}
                sub="Preserves cooling (− °C) vs heating (+ °C) direction alongside 90% interval bounds; exploratory only"
                right={(
                  <div className="tq-rc4-meta-row">
                    <TermHelp term="conformal_calibration" label="Calibration" />
                    <ProvBadge kind="PREDICTED" />
                    {go && <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('predictions')}>Explore What-If on Failure Prediction</button>}
                  </div>
                )}
              >
                <div data-testid="rc4-tradeoff-viz">
                  {!tradeoffPoints.length ? (
                    <Empty>Expected delta and uncertainty intervals appear once recommendation candidates are generated.</Empty>
                  ) : (
                    <div className="tq-table-wrap">
                      <table className="tq-table tq-small">
                        <thead>
                          <tr>
                            <th scope="col">Option</th>
                            <th scope="col">Direction &amp; thermal Δ</th>
                            <th scope="col" className="tq-th-num">90% interval (low / high)</th>
                            <th scope="col" className="tq-th-num">Speed Δ</th>
                            <th scope="col">Status</th>
                          </tr>
                        </thead>
                        <tbody>
                          {tradeoffPoints.map((tp) => {
                            const dir = tp.deltaHousing == null
                              ? 'Unmodeled'
                              : tp.deltaHousing < -0.05
                                ? 'Cooling'
                                : tp.deltaHousing > 0.05
                                  ? 'Heating'
                                  : 'Neutral';
                            const tone = tp.deltaHousing == null ? 'off' : tp.deltaHousing < 0 ? 'ok' : tp.deltaHousing > 0 ? 'warn' : 'info';
                            return (
                              <tr key={tp.id}>
                                <th scope="row"><strong>#{tp.rank}</strong> {tp.title}</th>
                                <td className="tq-num">
                                  <Pill tone={tone}>{dir}</Pill>{' '}
                                  {tp.deltaHousing != null ? `${tp.deltaHousing > 0 ? '+' : ''}${numFmt(tp.deltaHousing, 2)} °C` : '—'}
                                </td>
                                <td className="tq-num">
                                  {tp.loHousing != null && tp.hiHousing != null
                                    ? `${numFmt(tp.loHousing, 1)} to ${numFmt(tp.hiHousing, 1)} °C`
                                    : tp.intervalWidth != null
                                      ? `±${numFmt(tp.intervalWidth / 2, 1)} °C`
                                      : '—'}
                                </td>
                                <td className="tq-num">
                                  {tp.deltaRpm != null ? `${tp.deltaRpm > 0 ? '+' : ''}${Math.round(tp.deltaRpm)} rpm` : '—'}
                                </td>
                                <td>
                                  <Pill tone={tp.calibrated ? 'ok' : 'warn'}>
                                    {tp.calibrated ? 'Calibrated' : 'Exploratory'}
                                  </Pill>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>

                {whatifData?.available && (
                  <div className="tq-table-wrap tq-mt" data-testid="rc4-whatif-table">
                    <table className="tq-table tq-small">
                      <thead>
                        <tr>
                          <th scope="col">Scenario ({whatifData.horizon_s} s)</th>
                          <th scope="col" className="tq-th-num">End temp</th>
                          <th scope="col" className="tq-th-num">ΔTemp vs continue</th>
                          <th scope="col" className="tq-th-num">Current Δ</th>
                          <th scope="col">Interval &amp; eligibility</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(whatifData.scenarios || []).map((sc) => {
                          const dT = sc.predicted_differences?.delta_housing_c;
                          const dI = sc.predicted_differences?.delta_current_a;
                          const lo = sc.uncertainty?.lo_housing?.slice(-1)[0];
                          const hi = sc.uncertainty?.hi_housing?.slice(-1)[0];
                          return (
                            <tr key={sc.scenario_id}>
                              <th scope="row">{sc.label}</th>
                              <td className="tq-num">{numFmt(sc.end_values?.housing, 2)} °C</td>
                              <td className="tq-num">{typeof dT === 'number' ? `${dT > 0 ? '+' : ''}${numFmt(dT, 2)} °C` : 'Unknown'}</td>
                              <td className="tq-num">{typeof dI === 'number' ? `${dI > 0 ? '+' : ''}${numFmt(dI, 3)} A` : 'Unknown'}</td>
                              <td>
                                <Pill tone={sc.comparison_eligible && !whatifData.calibration_insufficient ? 'info' : 'warn'}>
                                  {sc.comparison_eligible ? (whatifData.calibration_insufficient ? 'Weakly calibrated' : 'Eligible (sim)') : 'Not validated physically'}
                                </Pill>{' '}
                                {typeof lo === 'number' && typeof hi === 'number' && (
                                  <span className="tq-small tq-num tq-muted">[{numFmt(lo, 1)}–{numFmt(hi, 1)} °C]</span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>

              <AdvancedDisclosure
                title="Custom hypothetical RPM check & deterministic weights"
                summary={physical ? '400 Hz vibration vs coarse accel note · policy weights' : 'Hypothetical target check · policy weights'}
                testId="rc4-advanced-details"
              >
                <div className="tq-rc4-filters">
                  <label className="tq-rc4-field">
                    <span>Target RPM (hypothetical)</span>
                    <input className="tq-input" type="number" min="0" max="3000" value={wfRpm} onChange={(e) => setWfRpm(e.target.value)} data-testid="rc4-wf-rpm" />
                  </label>
                  <label className="tq-rc4-field">
                    <span>Horizon</span>
                    <select className="tq-input" value={wfHorizon} onChange={(e) => setWfHorizon(Number(e.target.value))}>
                      <option value={30}>30 s</option>
                      <option value={60}>60 s</option>
                      <option value={120}>120 s</option>
                    </select>
                  </label>
                  <button type="button" className="tq-btn tq-btn-sm" onClick={runWhatIfCompare} disabled={wfBusy || !state?.online} data-testid="rc4-wf-run">
                    {wfBusy ? <Loader2 size={14} className="tq-spin" /> : <Sliders size={14} />}
                    Compare target RPM
                  </button>
                </div>
                {physical && (
                  <p className="tq-small tq-muted" style={{ margin: 0 }}>
                    Motion &amp; audio checks: 400 Hz ADXL345 FIFO vibration RMS (when live) is distinguished from coarse acceleration variability; INMP441 dBFS audio is uncalibrated supporting context only.
                  </p>
                )}
                <p className="tq-small tq-muted" style={{ margin: 0 }}>
                  Deterministic policy weights: relevance 0.28, attenuated improvement 0.20, calibration/reliability 0.14, data quality 0.14, feasibility 0.12, verified history 0.12 (tie band ±0.035).
                </p>
              </AdvancedDisclosure>
            </WorkspaceSection>
          )}

          {tab === 'history' && (
            <div ref={historyRef} className="tq-mt" style={{ display: 'grid', gap: 12 }}>
              {timelineEvents.length > 0 && (
                <DiagnosticTimeline
                  title="Decision & intervention timeline"
                  description="Chronological log of recommendation generation, versioning, decisions & handover events"
                  events={timelineEvents}
                  filename="torqva-decision-timeline"
                  askCopilot={(ev) => cp.ask(
                    { selection: { kind: 'timeline_event', page: 'interventions', ...ev }, incident: state?.active_incident_id || undefined },
                    `Explain decision timeline event "${ev.label || ev.kind}".`,
                  )}
                />
              )}

              <Card
                title="Decision & intervention history"
                icon={History}
                sub="Persistent operator decisions, versioned recommendations & recorded interventions"
                right={(
                  <div className="tq-rc4-meta-row">
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => downloadCsv(`torqva-${mode.toLowerCase()}-interventions.csv`, filteredInterventions)} disabled={!filteredInterventions.length} data-testid="rc4-export-csv">
                      <Download size={13} /> Export CSV
                    </button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => downloadJson(`torqva-${mode.toLowerCase()}-decisions.json`, { decisions, interventions, recommendations: recHistory })}>
                      <Download size={13} /> Export JSON
                    </button>
                  </div>
                )}
              >
                <div className="tq-rc4-filters">
                  <select className="tq-input" value={histCat} onChange={(e) => setHistCat(e.target.value)} aria-label="Filter by category" data-testid="rc4-hist-cat">
                    <option value="">All categories</option>
                    {INT_CATEGORIES.map(([k, lb]) => <option key={k} value={k}>{lb}</option>)}
                  </select>
                  <select className="tq-input" value={histStat} onChange={(e) => setHistStat(e.target.value)} aria-label="Filter by status">
                    <option value="">All states</option>
                    <option value="OPERATOR_REPORTED">Operator reported</option>
                    <option value="PLANNED">Planned</option>
                    <option value="pending_recovery_verification">Verification pending</option>
                  </select>
                  <input className="tq-input" value={histQ} onChange={(e) => setHistQ(e.target.value)} placeholder="Search history…" aria-label="Search history" data-testid="rc4-hist-search" />
                </div>

                {!filteredInterventions.length ? (
                  <Empty>No recorded interventions match the current filter.</Empty>
                ) : (
                  <div className="tq-table-wrap">
                    <table className="tq-table tq-small" data-testid="rc4-iv-history-table">
                      <thead>
                        <tr>
                          <th scope="col">ID</th>
                          <th scope="col">Time</th>
                          <th scope="col">Category</th>
                          <th scope="col">Description</th>
                          <th scope="col">Execution</th>
                          <th scope="col">Verification</th>
                          <th scope="col">Contract</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredInterventions.map((iv) => (
                          <tr key={iv.intervention_id}>
                            <th scope="row" className="tq-num">{iv.intervention_id}</th>
                            <td className="tq-num">{clock(iv.actual_intervention_at || iv.planned_at)}</td>
                            <td>{title(iv.category)}</td>
                            <td>{iv.action_description}</td>
                            <td><Pill tone={EXEC_TONE[iv.execution_state] || 'info'}>{iv.execution_state}</Pill></td>
                            <td>{iv.referenced_recovery_verdict ? <Pill tone="ok">{iv.referenced_recovery_verdict}</Pill> : <Pill tone="wait">{title(iv.verification_status)}</Pill>}</td>
                            <td>
                              <button type="button" className="tq-linkbtn" onClick={() => inspectHandover(iv.intervention_id)} data-testid={`rc4-hc-${iv.intervention_id}`}>
                                Inspect contract
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {decisions.length > 0 && (
                  <AdvancedDisclosure title={`Immutable decision receipts (${decisions.length})`} summary="Accepted / rejected / deferred snapshots">
                    <div className="tq-table-wrap">
                      <table className="tq-table tq-small">
                        <thead><tr><th scope="col">Receipt</th><th scope="col">Time</th><th scope="col">Decision</th><th scope="col">Option</th><th scope="col">Actor</th><th scope="col">Reason</th></tr></thead>
                        <tbody>
                          {decisions.slice(0, 20).map((dc) => (
                            <tr key={dc.decision_id}>
                              <th scope="row" className="tq-num">{dc.decision_id}</th>
                              <td className="tq-num">{clock(dc.decided_at)}</td>
                              <td><Pill tone={dc.new_status === 'accepted' ? 'ok' : dc.new_status === 'rejected' ? 'crit' : 'wait'}>{title(dc.new_status)}</Pill></td>
                              <td>{dc.evidence_snapshot?.title || dc.recommendation_id}</td>
                              <td>{dc.actor}</td>
                              <td>{dc.reason || '—'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </AdvancedDisclosure>
                )}
              </Card>
              {simHistorySlot}
            </div>
          )}

        </EngineeringSection>
      </div>
    </>
  );
}
