// Page 4 — Action Recommendations workspace: dynamic multi-layer corrective decision intelligence,
// uncertainty-calibration aware deterministic ranking, Page 3 What-If counterfactual integration,
// operator decision lifecycle, actual intervention tracking & Page 6 Recovery Verification handover.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, AlertTriangle, ArrowRight, Check, CheckCircle2, ClipboardList, Clock, Compass,
  Download, FileCheck2, GitCompare, History, Info, Layers, ListChecks, Loader2, RefreshCw,
  ShieldAlert, ShieldCheck, Sliders, Sparkles, WifiOff, Wrench, X,
} from 'lucide-react';
import { api, ApiError } from '../../shared/api.js';
import {
  AlertPanel, Card, Disclosure, Empty, ErrorBox, PageHead, Pill, ProvBadge, StatGrid, StatTile,
  canControl, fmt, title,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { DiagnosticTimeline, Heatmap } from '../../shared/viz/charts.jsx';
import { SCALES } from '../../shared/viz/scale.js';

const MIN_GAP_MS = 2500;
const LEVELS = [['beginner', 'Beginner'], ['operator', 'Operator'], ['engineer', 'Engineer']];

const CAT_LABELS = {
  electrical_inspection: 'Electrical inspection',
  mechanical_inspection: 'Mechanical inspection',
  thermal_management: 'Thermal management',
  sensor_communication: 'Sensor & comm',
  diagnostic_evidence: 'Diagnostic evidence',
  hypothetical_adjustment: 'Hypothetical adjustment',
  operator_maintenance: 'Operator maintenance',
};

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
}) {
  const physical = mode === 'PHYSICAL';
  const ctl = canControl(role);
  const cp = useCopilot();

  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [level, setLevel] = useState(() => {
    try { return window.localStorage.getItem('torqva.recommendations.level') || 'operator'; } catch { return 'operator'; }
  });

  // Operator decision inputs (optional reason / observation — zero mandatory blockers)
  const [decReason, setDecReason] = useState('');
  const [decObs, setDecObs] = useState('');
  const [decBanner, setDecBanner] = useState(null);

  // Selected visualization cells
  const [matrixCell, setMatrixCell] = useState(null);
  const [evCell, setEvCell] = useState(null);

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

  const changeLevel = (lv) => {
    setLevel(lv);
    try { window.localStorage.setItem('torqva.recommendations.level', lv); } catch { /* ignore */ }
  };

  const load = useCallback(async () => {
    try {
      const rs = await api.recState(mode);
      if (alive.current && rs && typeof rs === 'object' && rs.overall) {
        setState(rs);
        setErr(null);
        setSelectedId((prev) => {
          if (prev && (rs.recommendations || []).some((r) => r.recommendation_id === prev)) return prev;
          return rs.selected_recommendation_id || rs.recommendations?.[0]?.recommendation_id || null;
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
    const id = setInterval(load, 6000);
    return () => clearInterval(id);
  }, [load]);

  const refreshNow = async () => {
    setBusy('refresh');
    try {
      const rs = await api.recRefresh(mode);
      if (alive.current && rs?.overall) { setState(rs); setErr(null); }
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

  const selectRec = (rec) => {
    setSelectedId(rec.recommendation_id);
    if (ctl) {
      api.recDecide(mode, rec.recommendation_id, { action: 'select' }).catch(() => {});
    }
  };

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

  const tradeoffPoints = useMemo(() => {
    return recs.map((r) => {
      const eb = r.expected_benefit || {};
      const dt = eb.delta_housing_c;
      const spread = (typeof eb.hi_housing_c === 'number' && typeof eb.lo_housing_c === 'number')
        ? Math.max(0, eb.hi_housing_c - eb.lo_housing_c)
        : null;
      return {
        id: r.recommendation_id,
        title: r.title,
        rank: r.rank,
        score: r.ranking_score,
        deltaHousing: typeof dt === 'number' && Number.isFinite(dt) ? dt : null,
        intervalWidth: spread,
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

  return (
    <>
      <PageHead
        title="Action Recommendations"
        sub="Dynamic evidence-based corrective decision intelligence, uncertainty-aware ranking, and intervention tracking"
        right={(
          <div className="tq-rc4-head-actions">
            <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
            <div className="tq-rc4-seg" role="group" aria-label="Explanation depth">
              {LEVELS.map(([k, lb]) => (
                <button
                  key={k}
                  type="button"
                  data-testid={`rc4-level-${k}`}
                  aria-pressed={level === k}
                  onClick={() => changeLevel(k)}
                >
                  {lb}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="tq-btn tq-primary tq-btn-sm"
              onClick={refreshNow}
              disabled={busy === 'refresh'}
              data-testid="rc4-refresh"
            >
              {busy === 'refresh' ? <Loader2 size={14} className="tq-spin" /> : <RefreshCw size={14} />}
              Refresh recommendations
            </button>
            <button
              type="button"
              className="tq-btn tq-btn-sm"
              onClick={() => historyRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })}
            >
              <History size={14} /> History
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

      <div className="tq-rc4" data-testid="recommendations-page">
        {banner}
        {stale && (
          <AlertPanel tone="warn" icon={WifiOff} title="Stale polling view">
            Live backend updates were delayed; recommendation state reflects the latest available snapshot.
          </AlertPanel>
        )}
        <ErrorBox error={err} />

        {/* Physical safety / no auto actuation reassurance */}
        <AlertPanel
          tone={calib.calibration_insufficient ? 'warn' : 'info'}
          icon={ShieldCheck}
          title={physical ? 'Passive Physical Advisory · Manual Controls Remain Independent' : 'Simulation Decision Workspace · Never Commands Physical Hardware'}
          testid="rc4-boundary-note"
        >
          <span>
            Selecting, accepting, comparing scenarios, or recording maintenance here <strong>never sends commands to the physical motor</strong>.
            {calib.reasons?.[0] ? ` ${calib.reasons[0]}` : ` ${calib.summary_note || ''}`}
          </span>
        </AlertPanel>

        {/* Section B: Overview KPIs (zero fake confidence percentages) */}
        <StatGrid label="Action recommendations overview" testid="rc4-overview-grid">
          <StatTile
            icon={ListChecks}
            tone={STATE_TONE[state?.overall?.state] || 'info'}
            label="Supported options"
            value={ds.available_options ?? 0}
            sub={state?.overall?.label || 'Evaluating evidence'}
            testid="rc4-tile-options"
          />
          <StatTile
            icon={Compass}
            tone={state?.active_incident_id ? 'warn' : 'ok'}
            label="Top priority option"
            value={ds.highest_priority_category ? (CAT_LABELS[ds.highest_priority_category] || title(ds.highest_priority_category)) : '—'}
            sub={ds.highest_priority_title || 'No corrective action needed'}
            testid="rc4-tile-priority"
          />
          <StatTile
            icon={ShieldAlert}
            tone={calib.calibration_insufficient ? 'warn' : 'info'}
            label="Forecast calibration"
            value={calib.calibration_insufficient ? 'Insufficient' : title(calib.level)}
            sub={calib.observed_thermal_coverage != null ? `Thermal coverage ${(calib.observed_thermal_coverage * 100).toFixed(1)}% · ${calib.verified_forecast_count || 0} verified` : (calib.uncertainty_type ? title(calib.uncertainty_type).toLowerCase() : 'Evaluating residuals')}
            testid="rc4-tile-calib"
          />
          <StatTile
            icon={Wrench}
            tone={ds.pending_verification_count > 0 ? 'info' : ds.latest_intervention ? 'ok' : 'off'}
            label="Intervention status"
            value={ds.latest_intervention ? title(ds.latest_intervention.execution_state) : 'None recorded'}
            sub={ds.pending_verification_count > 0 ? `${ds.pending_verification_count} awaiting Recovery Verification` : 'Record inspection or adjustment below'}
            testid="rc4-tile-intervention"
          />
        </StatGrid>

        {/* Section C: Current Situation */}
        <Card
          title="Current situation & recommended next step"
          icon={Info}
          right={state?.overall && <Pill tone={STATE_TONE[state.overall.state] || 'info'}>{title(state.overall.state)}</Pill>}
        >
          {!state ? (
            <Empty loading>Evaluating shared measurements, anomaly detection, and failure prediction evidence…</Empty>
          ) : (
            <div className="tq-rc4-summary">
              <div>
                <p className="tq-rc4-what" data-testid="rc4-sit-what">{state.situation?.what}</p>
                <p className="tq-rc4-why">{state.situation?.why}</p>
                <div className="tq-rc4-meta-row">
                  {state.active_incident_id && <Pill tone="warn">Incident {state.active_incident_id}</Pill>}
                  <Pill tone={state.online ? 'ok' : 'off'}>{state.online ? 'Live telemetry' : 'Offline / Disconnected'}</Pill>
                  {state.sensor_quality?.completeness_pct != null && (
                    <Pill tone={state.sensor_quality.completeness_pct >= 99 ? 'ok' : 'warn'}>
                      Completeness {numFmt(state.sensor_quality.completeness_pct, 0)}%
                    </Pill>
                  )}
                </div>
              </div>
              <div className="tq-rc4-side">
                <div className="tq-rc4-calib-box" data-testid="rc4-calib-note">
                  <strong>Uncertainty & calibration limit:</strong> {calib.summary_note || state.situation?.uncertain}
                </div>
                {level === 'engineer' && (
                  <p className="tq-small tq-muted" style={{ margin: 0 }}>
                    Deterministic policy weights: relevance 0.28, attenuated improvement 0.20, calibration/reliability 0.14, data quality 0.14, feasibility 0.12, verified history 0.12 (tie band ±0.035).
                  </p>
                )}
                <div className="tq-row">
                  <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('diagnostics')}>Anomaly Detection</button>
                  <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('predictions')}>Failure Prediction</button>
                  <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('tests')}>Diagnostic Investigation</button>
                </div>
              </div>
            </div>
          )}
        </Card>

        {/* Section D & E: Ranked Options + Selected Recommendation Detail */}
        <div className="tq-rc4-main">
          <Card
            title="Ranked corrective & investigative options"
            icon={Layers}
            sub="Deterministic two-stage ranking (safety eligibility separated from benefit)"
            right={<Pill tone="info">{recs.length} option(s)</Pill>}
          >
            {!recs.length ? (
              <Empty>No options generated yet. Click Refresh recommendations above.</Empty>
            ) : (
              <ul className="tq-rc4-list" data-testid="rc4-ranked-list">
                {recs.map((rec) => {
                  const isSel = selectedRec?.recommendation_id === rec.recommendation_id;
                  const eb = rec.expected_benefit;
                  return (
                    <li key={rec.recommendation_id}>
                      <button
                        type="button"
                        className={`tq-rc4-opt ${isSel ? 'is-selected' : ''}`}
                        onClick={() => selectRec(rec)}
                        data-testid={`rc4-opt-${rec.key}`}
                        aria-pressed={isSel}
                      >
                        <div className="tq-rc4-opt-top">
                          <span className="tq-rc4-opt-rank">
                            <span className="tq-rc4-rank-badge">#{rec.rank}</span>
                            <span>{rec.title}</span>
                          </span>
                          <Pill tone={APP_TONE[rec.model_applicability] || 'info'}>
                            {title(rec.model_applicability)}
                          </Pill>
                        </div>
                        <p className="tq-small tq-muted" style={{ margin: 0 }}>{rec.rationale}</p>
                        <div className="tq-rc4-opt-meta">
                          <Pill tone="off">{CAT_LABELS[rec.category] || title(rec.category)}</Pill>
                          <span className="tq-small tq-num">Score {numFmt(rec.ranking_score, 2)}</span>
                          {rec.comparable_with?.length > 0 && <Pill tone="info">Comparable peer</Pill>}
                          {eb && typeof eb.delta_housing_c === 'number' && (
                            <Pill tone={eb.calibrated ? 'ok' : 'warn'}>
                              {eb.delta_housing_c > 0 ? '+' : ''}{numFmt(eb.delta_housing_c, 2)} °C {eb.calibrated ? 'predicted' : '(exploratory)'}
                            </Pill>
                          )}
                          {rec.status && rec.status !== 'available_for_review' && (
                            <Pill tone={rec.status === 'accepted' ? 'ok' : rec.status === 'rejected' ? 'crit' : 'wait'}>
                              {title(rec.status)}
                            </Pill>
                          )}
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </Card>

          <Card
            title={selectedRec ? `#${selectedRec.rank} · ${selectedRec.title}` : 'Selected recommendation details'}
            icon={FileCheck2}
            sub={selectedRec ? `${selectedRec.recommendation_id} · v${selectedRec.version || 1} · ${CAT_LABELS[selectedRec.category] || selectedRec.category}` : 'Select an option on the left'}
            right={selectedRec && (
              <Pill tone={APP_TONE[selectedRec.model_applicability] || 'info'}>
                {title(selectedRec.execution_eligibility)}
              </Pill>
            )}
          >
            {!selectedRec ? (
              <Empty>Choose a ranked option to inspect supporting evidence, limitations, and decision actions.</Empty>
            ) : (
              <div data-testid="rc4-selected-detail">
                <p style={{ margin: '0 0 8px', lineHeight: 1.55 }}>{selectedRec.explanation}</p>
                <div className="tq-rc4-meta-row" style={{ marginBottom: 10 }}>
                  <Pill tone={selectedRec.evidence_quality === 'high' ? 'ok' : 'warn'}>Evidence: {selectedRec.evidence_quality}</Pill>
                  <Pill tone="off">Effort: {selectedRec.effort}</Pill>
                  <Pill tone="off">Reversibility: {selectedRec.reversibility}</Pill>
                  <Pill tone="off">Disruption: {selectedRec.disruption}</Pill>
                </div>

                <div className="tq-rc4-calib-box" data-testid="rc4-ranking-why">
                  <strong>Why ranked #{selectedRec.rank}:</strong> {selectedRec.ranking_rationale}
                </div>

                {level !== 'beginner' && (
                  <div className="tq-rc4-ev-grid">
                    <div className="tq-rc4-ev-box">
                      <h4>Supporting evidence</h4>
                      {selectedRec.supporting_evidence?.length ? (
                        <ul>{selectedRec.supporting_evidence.map((s, idx) => <li key={idx}>{s}</li>)}</ul>
                      ) : <p className="tq-muted">None listed.</p>}
                    </div>
                    <div className="tq-rc4-ev-box">
                      <h4>Missing & contradicting evidence</h4>
                      <ul>
                        {(selectedRec.missing_evidence || []).map((m, idx) => <li key={`m-${idx}`}>Missing: {m}</li>)}
                        {(selectedRec.contradicting_evidence || []).map((c, idx) => <li key={`c-${idx}`}>Contradicts: {c}</li>)}
                        {!selectedRec.missing_evidence?.length && !selectedRec.contradicting_evidence?.length && (
                          <li className="tq-muted">No missing or contradicting signals noted.</li>
                        )}
                      </ul>
                    </div>
                  </div>
                )}

                {selectedRec.limitations?.length > 0 && (
                  <div className="tq-rc4-ev-box" style={{ marginTop: 10 }}>
                    <h4>Limitations & verification criteria</h4>
                    <ul>
                      {selectedRec.limitations.map((l, idx) => <li key={`l-${idx}`}>{l}</li>)}
                      {(selectedRec.verification_criteria || []).map((v, idx) => <li key={`v-${idx}`}><strong>Verify:</strong> {v}</li>)}
                    </ul>
                  </div>
                )}

                {level === 'engineer' && selectedRec.ranking_breakdown && (
                  <Disclosure summary="Deterministic criteria breakdown & weights" meta={`Score ${numFmt(selectedRec.ranking_score, 3)}`} testid="rc4-eng-breakdown">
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
                  </Disclosure>
                )}

                {/* Operator Decisions (Accept / Reject / Defer) */}
                <div className="tq-rc4-decide-box" data-testid="rc4-decide-box">
                  <div className="tq-rc4-form-grid">
                    <label className="tq-rc4-field">
                      <strong>Decision reason (optional)</strong>
                      <input className="tq-input" value={decReason} onChange={(e) => setDecReason(e.target.value)} placeholder="Optional rationale" data-testid="rc4-dec-reason" />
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
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('diagnostics')}>View anomaly</button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('predictions')}>View forecast</button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('tests')}>Investigate</button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => askForRec(selectedRec)} data-testid="rc4-ask-selected">
                      <Sparkles size={14} /> Ask Copilot
                    </button>
                  </div>
                  {!ctl && <p className="tq-small tq-muted" style={{ margin: 0 }}>Operator or admin role required to record decisions (read-only access preserved).</p>}
                  {decBanner && (
                    <div className="tq-callout ok" role="status" data-testid="rc4-dec-banner">
                      Recorded decision receipt <strong>{decBanner.id}</strong> ({decBanner.status}) for “{decBanner.rec}”. No hardware command was sent.
                    </div>
                  )}
                </div>
              </div>
            )}
          </Card>
        </div>

        {/* Section F & H: Interactive Comparison Matrix & Evidence-Support Heatmap */}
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
            {matrixCell && (
              <div className="tq-rc4-cell-info" data-testid="rc4-matrix-cell-detail">
                <span>
                  <strong>{matrixCell.row}</strong> · {matrixCell.column}:{' '}
                  {matrixCell.value != null ? numFmt(matrixCell.value, 2) : 'Unavailable (neutral — excluded from benefit score)'}
                  {matrixCell.note ? ` — ${matrixCell.note}` : ''}
                </span>
              </div>
            )}
          </div>

          <div data-testid="rc4-evheat-wrap">
            <Heatmap
              title="Multi-signal evidence & data quality matrix"
              description={evHeat.scale_note || 'Signal provenance, anomaly z-magnitude & horizon coverage'}
              rows={evHeat.rows || []}
              columns={evHeat.columns || []}
              values={evHeat.values || []}
              unit=""
              domain={[0, 1.5]}
              scale={SCALES.viridis}
              provenance={physical ? 'MEASURED' : 'SIMULATED'}
              filename="torqva-evidence-support"
              onSelect={(cell) => setEvCell(cell)}
              askCopilot={(cell) => cp.ask(
                { selection: { kind: 'evidence_heatmap_cell', page: 'interventions', ...cell }, incident: state?.active_incident_id || undefined },
                `Explain evidence support cell "${cell.row} / ${cell.column}" (${cell.value ?? 'unavailable'}).`,
              )}
            />
            {evCell && (
              <div className="tq-rc4-cell-info" data-testid="rc4-ev-cell-detail">
                <span>
                  <strong>{evCell.row}</strong> · {evCell.column}: {evCell.value != null ? numFmt(evCell.value, 2) : 'Unavailable (no fabricated value)'}
                </span>
              </div>
            )}
          </div>
        </div>

        {/* Section G: Page 3 What-If Outcome Comparison & Benefit-vs-Uncertainty */}
        <Card
          title="Expected outcome comparison (Page 3 What-If contract)"
          icon={GitCompare}
          sub="Reuses Failure Prediction counterfactuals against continue-current baseline; exploratory predictions only, never verified recovery"
          right={(
            <div className="tq-rc4-meta-row">
              <ProvBadge kind="PREDICTED" />
              <button type="button" className="tq-btn tq-btn-sm" onClick={() => go?.('predictions')}>Open Scenario Studio</button>
            </div>
          )}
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
              Compare alternative RPM
            </button>
          </div>

          {!whatifData?.available ? (
            <Empty>{whatifData?.reason || 'Live telemetry is needed to compare hypothetical operating scenarios.'}</Empty>
          ) : (
            <div style={{ display: 'grid', gap: 14 }}>
              <div className="tq-table-wrap" data-testid="rc4-whatif-table">
                <table className="tq-table tq-small">
                  <thead>
                    <tr>
                      <th scope="col">Scenario ({whatifData.horizon_s} s)</th>
                      <th scope="col" className="tq-th-num">End temp</th>
                      <th scope="col" className="tq-th-num">ΔTemp vs continue</th>
                      <th scope="col" className="tq-th-num">Current Δ</th>
                      <th scope="col">Uncertainty spread & eligibility</th>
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
                          <th scope="row">
                            {sc.label}
                            <div className="tq-muted" style={{ fontWeight: 400 }}>{sc.scenario_id}</div>
                          </th>
                          <td className="tq-num">{numFmt(sc.end_values?.housing, 2)} °C</td>
                          <td className="tq-num">{typeof dT === 'number' ? `${dT > 0 ? '+' : ''}${numFmt(dT, 2)} °C` : 'Unknown'}</td>
                          <td className="tq-num">{typeof dI === 'number' ? `${dI > 0 ? '+' : ''}${numFmt(dI, 3)} A` : 'Unknown'}</td>
                          <td>
                            <div className="tq-rc4-meta-row">
                              <Pill tone={sc.comparison_eligible && !whatifData.calibration_insufficient ? 'info' : 'warn'}>
                                {sc.comparison_eligible ? (whatifData.calibration_insufficient ? 'Weakly calibrated' : 'Eligible (sim)') : 'Not validated physically'}
                              </Pill>
                              {typeof lo === 'number' && typeof hi === 'number' && (
                                <span className="tq-small tq-num tq-muted">[{numFmt(lo, 1)}–{numFmt(hi, 1)} °C]</span>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {/* Benefit vs Uncertainty Trade-Off Visual */}
              <div data-testid="rc4-tradeoff-viz">
                <div style={{ display: 'grid', gap: 8 }}>
                  <strong style={{ fontSize: 13 }}>Predicted thermal delta vs uncertainty width (no fabricated scores)</strong>
                  {tradeoffPoints.map((tp) => {
                    const widthPct = tp.deltaHousing != null ? Math.min(100, Math.abs(tp.deltaHousing) / 15 * 100) : 0;
                    return (
                      <div key={tp.id} className="tq-rc4-bar-row">
                        <span className="tq-small"><strong>#{tp.rank}</strong> {tp.title}</span>
                        <div className="tq-rc4-bar-track" aria-label={`${tp.title} delta`}>
                          <div
                            className="tq-rc4-bar-fill"
                            style={{
                              width: `${tp.deltaHousing == null ? 0 : Math.max(8, widthPct)}%`,
                              background: tp.calibrated ? 'var(--tq-accent)' : 'var(--tq-warn)',
                            }}
                          />
                        </div>
                        <span className="tq-small tq-num">
                          {tp.deltaHousing != null ? `${tp.deltaHousing > 0 ? '+' : ''}${numFmt(tp.deltaHousing, 2)} °C` : 'Benefit unmodeled'}
                          {tp.intervalWidth != null ? ` (±${numFmt(tp.intervalWidth / 2, 1)} °C)` : ''}
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}
        </Card>

        {/* Timeline Visualization */}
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

        {/* Section I: Intervention Workspace & Page 6 Handover */}
        <Card
          title="Intervention workspace & Recovery Verification handover"
          icon={Wrench}
          sub="Record an operator inspection, maintenance step, or manual adjustment; preserves pre-intervention window without claiming verified recovery"
          right={go && <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('recovery')}>Open Recovery Verification <ArrowRight size={13} /></button>}
        >
          <form onSubmit={submitIntervention} data-testid="rc4-intervention-form" style={{ display: 'grid', gap: 12 }}>
            <div className="tq-rc4-form-grid">
              <label className="tq-rc4-field">
                <strong>Intervention category</strong>
                <select className="tq-input" value={ivCat} onChange={(e) => setIvCat(e.target.value)} data-testid="rc4-iv-cat">
                  {INT_CATEGORIES.map(([k, lb]) => <option key={k} value={k}>{lb}</option>)}
                </select>
              </label>
              <label className="tq-rc4-field">
                <strong>Linked recommendation</strong>
                <input className="tq-input" readOnly value={selectedRec ? `${selectedRec.recommendation_id} — ${selectedRec.title}` : 'None selected'} />
              </label>
              <label className="tq-rc4-field">
                <strong>Intended result</strong>
                <input className="tq-input" value={ivIntended} onChange={(e) => setIvIntended(e.target.value)} placeholder="e.g. Restore airflow / check coupling" />
              </label>
            </div>
            <label className="tq-rc4-field">
              <strong>Actual / planned intervention description</strong>
              <input className="tq-input" required minLength={3} value={ivDesc} onChange={(e) => setIvDesc(e.target.value)} placeholder="Describe inspection findings, wiring fix, cooling check, or manual change" data-testid="rc4-iv-desc" />
            </label>
            <div className="tq-rc4-form-grid">
              <label className="tq-rc4-field">
                <strong>Operator observations</strong>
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
                Record intervention & prepare Recovery handover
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

        {/* Section J: Searchable Decision & Intervention History */}
        <div ref={historyRef}>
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
              <Disclosure summary={`Immutable decision receipts (${decisions.length})`} meta="Accepted / rejected / deferred snapshots">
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
              </Disclosure>
            )}
          </Card>
        </div>

        {extraSection}
      </div>
    </>
  );
}
