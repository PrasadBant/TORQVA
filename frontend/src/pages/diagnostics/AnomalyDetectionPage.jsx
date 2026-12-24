// Page 2 — Adaptive Anomaly Detection workspace (authoritative owner of anomaly state, scores, deviations,
// multisensor contributions, healthy reference comparison, correlation matrix, persistence/recurrence & historical anomaly analysis).
// Passive with respect to hardware: never starts, stops, adjusts, or locks the motor.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AcousticLevelsNote from '../../shared/AcousticLevelsNote.jsx';
import {
  Activity, ArrowRight, CheckCircle2, Clock, Download, FileSearch, GitCompare, History, Layers,
  Loader2, Microscope, RefreshCw, ShieldAlert, Sliders, TrendingUp, WifiOff,
} from 'lucide-react';
import { api, ApiError } from '../../shared/api.js';
import EdgeEvidence from '../../shared/EdgeEvidence.jsx';
import { AlertPanel, Card, Empty, ErrorBox, PageHead, Pill, ProvBadge, TabPanel, Tabs, canControl, fmt, title } from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { Heatmap, TimeSeriesChart } from '../../shared/viz/charts.jsx';
import { SCALES } from '../../shared/viz/scale.js';
import {
  AdvancedDisclosure,
  AnalysisStatusBar,
  ConclusionBanner,
  GuidedNextStep,
  TermHelp,
  ChartGuide,
  RelatedPagesBar,
  useAnalysisContext,
  useGuidedAnalysis,
  getAnalysisContext,
} from '../../shared/IntelligenceWorkspace.jsx';
import { SimDiagnosticsPage } from '../simulation/diagnose.jsx';
import { Assessment, EngineeringSection, Measure, MeasureGrid } from '../../shared/v2/blocks.jsx';
import { downloadJson } from '../../shared/download.js';

const bannerTone = (t) => (t === 'ok' || t === 'warn' || t === 'crit' || t === 'info' ? t : t === 'wait' ? 'info' : 'neutral');

const errText = (e) => (e instanceof ApiError ? e.message : String(e?.message || e));
const MIN_GAP_MS = 2000;
const STATE_TONE = {
  CRITICAL_ANOMALY: 'crit',
  ANOMALY_DETECTED: 'warn',
  DRIFT_OBSERVED: 'info',
  LIMITED_MONITORING: 'warn',
  MONITORING_UNREFERENCED: 'info',
  NOMINAL: 'ok',
  INSUFFICIENT_EVIDENCE: 'info',
  WAITING_FOR_TELEMETRY: 'off',
};
const LIFE_TONE = {
  newly_detected: 'warn',
  persistent: 'crit',
  escalating: 'crit',
  improving: 'info',
  recurring: 'warn',
  returned_to_expected_behavior: 'ok',
  monitoring_interrupted: 'off',
  inconclusive: 'wait',
};
const SRC_TONE = { MEASURED: 'ok', DERIVED: 'info', ESTIMATED: 'warn', COMMANDED: 'wait', SIMULATED: 'sim', STALE: 'warn', UNAVAILABLE: 'off' };
const REF_LABEL = {
  NO_REFERENCE: 'No reference yet',
  COLLECTING: 'Collecting healthy data',
  CANDIDATE_PREPARED: 'Candidate ready for check',
  UNDER_EVALUATION: 'Under evaluation',
  VALIDATED: 'Validated (inactive)',
  ACTIVE: 'Active reference',
  UNFAMILIAR_OPERATING_CONDITION: 'Unfamiliar operating condition',
  INSUFFICIENT_COMPARABLE_EVIDENCE: 'Insufficient comparable evidence',
};
const SIGNALS_CHART_SIM = [
  ['rpm', 'Shaft speed', 'rpm'],
  ['current', 'Motor current', 'A'],
  ['voltage', 'Bus voltage', 'V'],
  ['housing', 'Housing temp', '°C'],
  ['vib_rms', 'Vibration RMS', 'g'],
  ['duty', 'PWM duty', '%'],
];
const SIGNALS_CHART_PHYS = [
  ['rpm', 'Shaft speed', 'rpm'],
  ['current', 'Motor current', 'A'],
  ['voltage', 'Bus voltage', 'V'],
  ['housing', 'Housing temp', '°C'],
  ['vib_rms', '400 Hz FIFO Vibration RMS', 'g'],
  ['vib_dom_freq', 'Vibration dominant freq', 'Hz'],
  ['vib_o1', '1× shaft vibration (RMS)', 'g'],
  ['accel_variability', 'Accel variability', 'g'],
  ['sound_dbfs', 'INMP441 Acoustic (uncalibrated)', 'dBFS'],
  ['sound_dom_freq', 'Acoustic dominant freq', 'Hz'],
  ['duty', 'PWM duty', '%'],
];

const numFmt = (v, d = 2) => (typeof v === 'number' && Number.isFinite(v) ? fmt(v, d) : '—');
const SIGNAL_WORD = { rpm: 'Shaft speed', current: 'Motor current', voltage: 'Bus voltage', housing: 'Housing temperature', vib_rms: 'Vibration RMS', vhf: 'Broadband vibration', i_per_krpm: 'Current per 1000 rpm', v1x: 'Vibration at 1x running speed', v2x: 'Vibration at 2x running speed', v3x: 'Vibration at 3x running speed', thermal_resid: 'Thermal model residual' };

const fmtPairs = (obj) => {
  if (!obj || typeof obj !== 'object') return '—';
  const entries = Object.entries(obj).filter(([, v]) => v != null && v !== '');
  if (!entries.length) return '—';
  return entries.map(([k, v]) => `${k.replaceAll('_', ' ')}: ${typeof v === 'number' && Number.isFinite(v) ? numFmt(v, 3) : String(v)}`).join(' · ');
};
const clock = (ts) => {
  if (typeof ts !== 'number' || !Number.isFinite(ts)) return '—';
  if (ts < 1e8) return `${Math.round(ts)} s`;
  return new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
};

function useThrottledOn(tick, fn) {
  const last = useRef(0);
  useEffect(() => {
    if (tick === undefined) return undefined;
    const id = setTimeout(() => { last.current = Date.now(); fn(); }, Math.max(0, MIN_GAP_MS - (Date.now() - last.current)));
    return () => clearTimeout(id);
  }, [tick, fn]);
}

function SrcBadge({ source }) {
  if (!source) return null;
  return <span className={`tq-dg-src tone-${SRC_TONE[source] || 'info'}`}>{String(source).toLowerCase()}</span>;
}

export function AnomalyDetectionPage({ mode = 'PHYSICAL', stream, d, role = 'viewer', go, stale = false, setWb, extraSection = null }) {
  const physical = mode === 'PHYSICAL';
  const cp = useCopilot();
  const [ctx, setCtx] = useAnalysisContext(mode);
  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [mainTab, setMainTab] = useState('contributors');
  const [chartTab, setChartTab] = useState('score');
  const [signalPick, setSignalPick] = useState('current');
  const [selId, setSelId] = useState(null);
  const [ackNote, setAckNote] = useState('');
  const [heatCell, setHeatCell] = useState(null);
  const [corrCell, setCorrCell] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [histSid, setHistSid] = useState('');
  const [histResult, setHistResult] = useState(null);
  const [histBusy, setHistBusy] = useState(false);
  const [histErr, setHistErr] = useState(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  useEffect(() => {
    if (physical && mainTab === 'sim') setMainTab('contributors');
  }, [physical, mainTab]);

  const load = useCallback(async () => {
    try {
      const s = await api.anomalyState(mode);
      if (alive.current && s && typeof s === 'object' && s.overall) {
        setState(s);
        setErr(null);
      }
    } catch (e) {
      if (alive.current) setErr(e);
    }
  }, [mode]);

  useEffect(() => {
    setState(null);
    setSelId(null);
    setHistResult(null);
    setHistErr(null);
    setErr(null);
    load();
    api.dgSessions(mode).then((rows) => {
      if (!alive.current || !Array.isArray(rows)) return;
      setSessions(rows);
      const savedSid = getAnalysisContext(mode)?.sessionId;
      const preferred = savedSid && rows.some((r) => r.id === savedSid) ? savedSid : (rows[0]?.id || '');
      setHistSid(preferred);
    }).catch(() => {});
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

  const runAnalyzeCb = useCallback(async ({ setPhase }) => {
    setPhase('collecting');
    const s = await api.anomalyAnalyze(mode);
    if (!s || typeof s !== 'object' || !s.overall) {
      throw new Error('The backend returned an incomplete anomaly analysis.');
    }
    setPhase('analysing');
    if (alive.current) {
      setState(s);
      setErr(null);
    }
    const list = s.anomalies || [];
    const topA = (selId ? list.find((a) => a.id === selId || a.signature === selId) : null)
      || (ctx?.incidentId ? list.find((a) => a.incident_id === ctx.incidentId) : null)
      || list[0]
      || null;
    const sigs = topA ? (Array.isArray(topA.signals) ? topA.signals.map((x) => x?.key || x).filter(Boolean) : (Array.isArray(topA.affected_signals) ? topA.affected_signals : (topA.signal ? [topA.signal] : []))) : [];
    const ser = s.series || [];
    setCtx({
      ...(topA?.incident_id ? { incidentId: topA.incident_id } : {}),
      ...(topA ? { anomalySignature: topA.signature || topA.id || null, focusLabel: topA.title || null } : {}),
      ...(sigs.length ? { affectedSignals: sigs } : {}),
      ...(ser.length ? { timeWindow: { startT: ser[0].t, endT: ser[ser.length - 1].t, label: `${ser.length} samples` } } : {}),
      sourcePage: 'diagnostics',
    });
    const critMissing = s.sensor_quality?.critical_missing_count || 0;
    return {
      status: !s.online || s.overall.state === 'INSUFFICIENT_EVIDENCE' ? 'insufficient' : (critMissing > 0 ? 'partial' : 'completed'),
      incidentId: topA?.incident_id || ctx?.incidentId || null,
      outcome: s.overall.state,
      summary: s.summary?.what || s.overall.label,
      source: physical ? 'MEASURED' : 'SIMULATED',
    };
  }, [mode, selId, ctx?.incidentId, physical, setCtx]);

  const guided = useGuidedAnalysis({ mode, stageKey: 'anomalyDetection', onRun: runAnalyzeCb });

  const runAnalyze = async () => {
    if (busy === 'analyze' || guided.isRunning) return;
    setBusy('analyze');
    try {
      await guided.run();
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const acknowledgeSelected = async (a) => {
    if (!a || !canControl(role)) return;
    setBusy(`ack-${a.id}`);
    try {
      await api.anomalyAcknowledge(mode, a.signature || a.id, ackNote);
      setAckNote('');
      await load();
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const runHistorical = async () => {
    if (!histSid) return;
    setCtx({ sessionId: histSid, sourcePage: 'diagnostics' });
    setHistBusy(true);
    setHistErr(null);
    try {
      const res = await api.anomalyAnalyzeSession(mode, histSid);
      if (alive.current) setHistResult(res);
    } catch (e) {
      if (alive.current) setHistErr(e);
    } finally {
      if (alive.current) setHistBusy(false);
    }
  };

  const exportSnapshot = () => {
    const payload = state || { mode, online: false, exported_at: Date.now() / 1000 };
    downloadJson(`torqva-anomaly-${mode.toLowerCase()}-${Date.now()}.json`, payload);
  };

  // Determine effective online state (handles fallback gracefully if /anomaly/state not mocked in legacy shell unit tests)
  const snapOnline = physical ? !!(stream?.snap?.handshake && stream?.snap?.origin === 'physical_device' && stream?.snap?.telemetry_fresh) : (d?.status?.t != null);
  const online = state ? !!state.online : snapOnline;
  const overall = state?.overall || { state: online ? 'MONITORING_UNREFERENCED' : 'WAITING_FOR_TELEMETRY', label: online ? 'Evaluating live telemetry' : 'Waiting for telemetry', tone: online ? 'info' : 'off' };
  const mv = state?.multivariate || { available: false, score: null, threshold: null, status: online ? 'NO_REFERENCE' : 'WAITING_FOR_TELEMETRY', reason: online ? 'Evaluating telemetry…' : 'No live telemetry available.' };
  const ref = state?.reference || { state: 'NO_REFERENCE', detail: 'No reference loaded yet.', comparable: false };
  const sq = state?.sensor_quality || { available: [], stale: [], unavailable: [], critical_missing_count: 0, coverage_pct: null, limitations: [] };
  const anomalies = useMemo(() => state?.anomalies || [], [state]);
  const selectedAnomaly = useMemo(() => {
    if (selId) {
      const hit = anomalies.find((a) => a.id === selId || a.signature === selId);
      if (hit) return hit;
    }
    if (ctx?.incidentId) {
      const ctxHit = anomalies.find((a) => a.incident_id === ctx.incidentId);
      if (ctxHit) return ctxHit;
    }
    return anomalies[0] || null;
  }, [anomalies, selId, ctx?.incidentId]);

  useEffect(() => {
    if (selectedAnomaly?.incident_id && !ctx?.incidentId) {
      setCtx({ incidentId: selectedAnomaly.incident_id, focusLabel: selectedAnomaly.title || null, sourcePage: 'diagnostics' });
    }
  }, [mode, selectedAnomaly?.incident_id, selectedAnomaly?.title, ctx?.incidentId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (histSid && !ctx?.sessionId) {
      setCtx({ sessionId: histSid, sourcePage: 'diagnostics' });
    }
  }, [mode, histSid, ctx?.sessionId]); // eslint-disable-line react-hooks/exhaustive-deps

  const contributions = state?.contributions || [];
  const recurrence = state?.recurrence || { tracked_signatures: 0, recurring_count: 0, items: [] };
  const hm = state?.deviation_heatmap || { signals: [], windows: [], cells: [] };
  const corr = state?.correlation || { signals: [], matrix: [], counts: [], window_samples: 0, notes: [] };
  const seriesRaw = useMemo(() => state?.series || [], [state]);

  // Series formatted for shared TimeSeriesChart
  const scoreChartSeries = useMemo(() => {
    const scorePts = seriesRaw.map((p) => [p.t, p.score ?? null]);
    const thrPts = seriesRaw.map((p) => [p.t, p.threshold ?? null]);
    const maxZPts = seriesRaw.map((p) => [p.t, p.max_z ?? null]);
    const hasMv = scorePts.some((p) => p[1] != null);
    if (hasMv) {
      return [
        { id: 'score', label: 'Multivariate score', unit: 'd²', source: physical ? 'DERIVED' : 'SIMULATED', color: 'var(--tq-viz-1)', data: scorePts },
        { id: 'threshold', label: 'Threshold', unit: 'd²', source: 'reference', color: 'var(--tq-crit)', step: true, data: thrPts },
      ];
    }
    return [
      { id: 'max_z', label: 'Peak robust deviation |z|', unit: 'σ', source: physical ? 'DERIVED' : 'SIMULATED', color: 'var(--tq-viz-2)', data: maxZPts },
      { id: 'z_thr', label: 'Statistical alert threshold', unit: 'σ', source: 'rule (3.5σ)', color: 'var(--tq-crit)', step: true, dashed: true, data: seriesRaw.map((p) => [p.t, p.t != null ? 3.5 : null]) },
    ];
  }, [seriesRaw, physical]);

  const signalOptions = physical ? SIGNALS_CHART_PHYS : SIGNALS_CHART_SIM;
  const activeSigMeta = signalOptions.find(([k]) => k === signalPick) || signalOptions[1] || signalOptions[0];
  const signalChartSeries = useMemo(() => ([{
    id: activeSigMeta[0],
    label: activeSigMeta[1],
    unit: activeSigMeta[2],
    source: physical ? 'MEASURED' : 'SIMULATED',
    color: 'var(--tq-viz-1)',
    data: seriesRaw.map((p) => [p.t, p[activeSigMeta[0]] ?? null]),
  }]), [seriesRaw, activeSigMeta, physical]);

  const anomalyEvents = useMemo(() => (
    anomalies.slice(0, 6).map((a) => ({ id: a.id, t: a.first_seen, label: a.title, kind: a.layer }))
  ), [anomalies]);

  const heatRows = useMemo(() => hm.signals.map((s) => s.label), [hm]);
  const heatCols = useMemo(() => hm.windows.map((w) => w.label), [hm]);
  const SHORT_COL = {
    'Shaft speed': 'Speed',
    'Motor current': 'Current',
    'Bus voltage': 'Voltage',
    'Housing temperature': 'Temp',
    'Electrical input power': 'Power',
    'Vibration RMS': 'Vib RMS',
    'Vibration dominant frequency': 'Vib Hz',
    'Vibration at 1x shaft speed (RMS)': 'Vib 1×',
    'Acceleration magnitude variability (std-dev, not vibration RMS)': 'Accel std',
    'Acoustic level (relative uncalibrated)': 'Mic dBFS',
    'Acoustic dominant frequency': 'Mic Hz',
    'PWM duty': 'Duty',
  };
  const corrLabels = useMemo(() => corr.signals.map((s) => SHORT_COL[s.label] || s.label), [corr]);
  const histSeries = useMemo(() => {
    const raw = histResult?.series || [];
    return [
      { id: 'hist-score', label: 'Recorded deviation / score', unit: '', source: histResult?.provenance_trust || mode, color: 'var(--tq-viz-1)', data: raw.map((p) => [p.t, p.score ?? p.max_z ?? null]) },
      { id: 'hist-cur', label: 'Current', unit: 'A', source: histResult?.provenance_trust || mode, color: 'var(--tq-viz-2)', data: raw.map((p) => [p.t, p.current ?? null]) },
    ];
  }, [histResult, mode]);

  const summary = state?.summary || {
    what: online ? 'Inspecting live telemetry streams' : 'Waiting for telemetry',
    why: online ? 'Passive 4-layer detection analyzes each incoming update against engineering rules, rolling statistics, and active references.' : 'No live motor telemetry is arriving. Connect the hardware in Hardware Manager or inspect a recorded session below.',
    next: physical ? 'Capture and validate a healthy physical reference in Continuous Intelligence for motor-specific multivariate scoring.' : 'Start or step a simulation scenario in Scenario Studio.',
    limitations: sq.limitations || [],
  };

  const totalChannels = sq.available.length + sq.stale.length + sq.unavailable.length;
  const conclActionLabel = selectedAnomaly?.incident_id && go
    ? `Open incident ${selectedAnomaly.incident_id}`
    : physical && !online && go
      ? 'Open Hardware Manager'
      : physical && ref.state !== 'ACTIVE' && go
        ? 'Continuous Intelligence'
        : undefined;
  const handleConclAction = selectedAnomaly?.incident_id && go
    ? () => {
        setCtx({ incidentId: selectedAnomaly.incident_id, focusLabel: selectedAnomaly.title || null, sourcePage: 'diagnostics' });
        go('workflow');
      }
    : physical && !online && go
      ? () => go('device')
      : physical && ref.state !== 'ACTIVE' && go
        ? () => go('learning')
        : undefined;

  // Predict impact: the selected anomaly travels with the user as identifiers (incident, signature, affected signals); Failure Prediction re-reads the records.
  const goPredict = go ? () => {
    const a = selectedAnomaly;
    const sigs = a ? (Array.isArray(a.signals) ? a.signals.map((x) => x?.key || x).filter(Boolean) : (a.signal ? [a.signal] : [])) : [];
    setCtx({ incidentId: a?.incident_id || ctx?.incidentId || null, anomalySignature: a?.signature || a?.id || null, affectedSignals: sigs, focusLabel: a?.title || null, sourcePage: 'diagnostics' });
    go('predictions');
  } : undefined;

  const scoreGuideReading = mv.available && mv.score != null
    ? `Current score ${numFmt(mv.score, 2)} vs threshold ${numFmt(mv.threshold, 2)} (${numFmt(mv.ratio, 2)}×).`
    : (online ? 'Unreferenced — tracking peak per-signal |z| against 3.5σ rule.' : 'Telemetry offline.');
  const heatGuideReading = heatCell
    ? `Selected: ${heatCell.row} at ${heatCell.column} (${heatCell.value != null ? `${numFmt(heatCell.value, 2)}σ` : 'unavailable'}).`
    : (contributions[0] ? `Largest driver: ${SIGNAL_WORD[contributions[0].signal] || contributions[0].label} (${numFmt(contributions[0].z_score, 2)}σ).` : 'Click any cell to inspect.');
  const corrGuideReading = corrCell
    ? `Selected pair: ${corrCell.row} × ${corrCell.column} (r = ${corrCell.value != null ? numFmt(corrCell.value, 3) : 'unavailable'}).`
    : `${corr.window_samples || 0} aligned sample(s) evaluated.`;

  const correlationPanel = (
    <div data-testid="an2-corr-wrap">
      <Heatmap
        title="Sensor correlation matrix (Pearson r)"
        description={`Linear correlation over ${corr.window_samples || 0} aligned samples (gaps excluded) — association only, not causation`}
        rows={corrLabels}
        columns={corrLabels}
        values={corr.matrix}
        counts={corr.counts}
        unit="r"
        domain={[-1, 1]}
        center={0}
        scale={SCALES.puor}
        state={corr.matrix.length ? 'ready' : 'empty'}
        provenance={physical ? 'MEASURED' : 'SIMULATED'}
        onSelect={(cell) => setCorrCell(cell)}
        askCopilot={(cell) => cp?.ask({
          selection: { kind: 'correlation_pair', pair: `${cell.row} vs ${cell.column}`, r: cell.value, label: `${cell.row} × ${cell.column}`, summary: `Correlation r = ${cell.value} over n = ${cell.count} samples` },
        }, `Explain the correlation between ${cell.row} and ${cell.column}.`)}
        filename={`torqva-correlation-${mode.toLowerCase()}`}
      />
      {corrCell && (
        <div className="tq-an2-cell-info" data-testid="an2-corr-detail">
          <span>Pair: <strong>{corrCell.row}</strong> × <strong>{corrCell.column}</strong> → r = <strong className="tq-num">{corrCell.value != null ? numFmt(corrCell.value, 3) : 'unavailable'}</strong> ({corrCell.count ?? 0} samples)</span>
        </div>
      )}
      <ChartGuide
        title="How to read correlation matrix"
        shows="Pairwise Pearson linear correlation (r from -1 to +1) across monitored motor signals."
        howToRead="Values near +1 move together, near -1 move inversely, and near 0 have weak linear coupling."
        reading={corrGuideReading}
        limitations="Correlation captures linear association only and does not imply cause-and-effect."
        onExplain={cp ? () => cp.ask({ selection: { kind: 'correlation_overview', label: 'Sensor correlation matrix', summary: `${corr.window_samples || 0} aligned samples` } }, 'Explain how to interpret the sensor correlation matrix.') : undefined}
      />
    </div>
  );

  const recurrenceCard = (
    <Card
      title="Persistence & recurrence memory"
      sub="Tracks how long abnormal signatures persist and whether cleared patterns return across episodes"
      icon={Clock}
      right={<Pill tone={recurrence.recurring_count ? 'warn' : 'info'}>{recurrence.tracked_signatures} tracked · {recurrence.recurring_count} recurring</Pill>}
    >
      {!recurrence.items?.length ? (
        <Empty>No anomaly episodes have been recorded in this mode session yet.</Empty>
      ) : (
        <div className="tq-table-wrap">
          <table className="tq-table tq-small" data-testid="an2-recurrence">
            <thead><tr><th scope="col">Signature</th><th scope="col">Lifecycle</th><th scope="col" className="tq-th-num">Episodes</th><th scope="col" className="tq-th-num">Observations</th><th scope="col" className="tq-th-num">Last seen</th></tr></thead>
            <tbody>
              {recurrence.items.map((it) => (
                <tr key={it.signature}>
                  <th scope="row">{it.signature}</th>
                  <td><Pill tone={LIFE_TONE[it.lifecycle] || 'info'}>{title(it.lifecycle)}</Pill></td>
                  <td className="tq-num">{it.episodes}</td>
                  <td className="tq-num">{it.seen_count}</td>
                  <td className="tq-num">{clock(it.last_seen)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );

  const simContent = extraSection ?? (
    !physical && d ? <SimDiagnosticsPage d={d} go={go} stale={stale} setWb={setWb} role={role} embedded={true} /> : null
  );

  const mainTabs = [
    { key: 'contributors', label: 'Contributors & Regime', icon: Layers },
    { key: 'details', label: 'Signal & Model Details', icon: Sliders },
    ...(!physical && simContent ? [{ key: 'sim', label: 'Simulation Faults', icon: Microscope }] : []),
  ];

  return (
    <>
      <PageHead
        title="Anomaly Detection"
        sub="Spot sudden changes, gradual drift, and unusual sensor patterns."
        right={(
          <div className="tq-an2-head-actions">
            <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
            <button type="button" className="tq-btn tq-primary" onClick={runAnalyze} disabled={busy === 'analyze' || guided.isRunning} data-testid="an2-analyze" title="Run multi-layer anomaly detection now">
              {busy === 'analyze' || guided.isRunning ? <Loader2 size={14} className="tq-spin" /> : <Microscope size={14} />}
              {busy === 'analyze' || guided.isRunning ? 'Detecting anomalies…' : 'Detect Anomalies'}
            </button>
            <button type="button" className="tq-btn" onClick={exportSnapshot} data-testid="an2-export">
              <Download size={14} />Export JSON
            </button>
            {cp && <AskCopilot selection={{ kind: 'page', label: 'Anomaly Detection overview', summary: summary.what, detail: summary.why }} label="Ask Copilot" testid="an2-ask-page" />}
          </div>
        )}
      />

      <div className="tq-an2 tq-dg dv2" data-testid="anomaly-page" data-mode={mode}>
        <AnalysisStatusBar
          status={guided.status}
          durationMs={guided.durationMs}
          completedAt={guided.completedAt}
          source={physical ? 'Physical telemetry' : 'Simulation telemetry'}
          dataQuality={state ? `${sq.available.length}/${totalChannels} channels${sq.coverage_pct != null ? ` (${numFmt(sq.coverage_pct, 0)}% coverage)` : ''}` : null}
          contextLabel={selectedAnomaly?.incident_id || ctx?.incidentId ? `Incident ${selectedAnomaly?.incident_id || ctx.incidentId}` : null}
          error={guided.error}
          onCancel={guided.cancel}
          onAnalyzeAgain={runAnalyze}
        />

        <Assessment tone={STATE_TONE[overall.state] || (overall.tone === 'off' ? 'off' : overall.tone) || 'neutral'} state={overall.state} testid="an2-conclusion" title={overall.label}>
          <span data-testid="an2-what" hidden={summary.what === overall.label}>{summary.what}{summary.what === overall.label ? '' : /[.!?:]$/.test(summary.what || '') ? ' ' : '. '}</span><span data-testid="an2-why">{summary.why ? `${summary.why[0].toUpperCase()}${summary.why.slice(1)}` : ''}</span>
        </Assessment>

        {state?.authority?.explanation && (
          <p className="dv2-sub" data-testid="an2-authority" data-detector={state.authority.detector}>
            <strong>Which detector this is:</strong> {state.authority.explanation} Every result on this page is the backend&apos;s; the page only draws it.
          </p>
        )}

        {!physical && state?.supporting_observations?.length > 0 && (
          <details className="dv2-sub" data-testid="an2-supporting">
            <summary>{state.supporting_observations.length} supporting observation(s), not the operational result</summary>
            <ul>{state.supporting_observations.map((o) => <li key={o.signature}>{o.title}: {o.deviation} ({o.layer})</li>)}</ul>
          </details>
        )}

        {physical && !online && (
          <AlertPanel
            tone="off"
            icon={WifiOff}
            title="WAITING FOR VALID PHYSICAL TELEMETRY"
            testid="layer-C1"
            action={go ? <button type="button" className="tq-btn" onClick={() => go('device')}>Open Hardware Manager</button> : null}
          >
            Live physical anomaly detection starts automatically once the ESP32-S3 device sends fresh validated readings. No simulated values are shown here. Historical session anomaly analysis remains available in Signal &amp; Model Details.
          </AlertPanel>
        )}

        {err && state && <AlertPanel tone="warn" title="Showing the last results received">The latest read failed ({String(err?.message || err)}). What is shown may be out of date and is not a current verification.</AlertPanel>}
        {err && !state && <ErrorBox title="Anomaly Detection backend read error" error={err} />}
        {stale && <AlertPanel tone="warn" title="Backend telemetry stalled">Displaying last received sample; live detection results may be delayed.</AlertPanel>}

        <MeasureGrid cols={4} label="Anomaly detection summary">
          <Measure testid="an2-tile-state" label="Detection status" value={overall.label} tone={overall.tone === 'warn' || overall.tone === 'crit' ? overall.tone : undefined}
            note={`${state?.operating_context?.label || (online ? 'Monitoring active' : 'Telemetry offline')}${state?.operating_context?.operating_zone === 'EXTENDED'
              ? ' · 2400–3000 rpm extended (0–3000 rpm envelope)'
              : (['low_speed', 'mid_speed', 'high_speed'].includes(state?.operating_context?.regime_key) ? ' · 0–2400 rpm regular (0–3000 rpm envelope)' : '')}${state?.operating_context?.in_startup_grace ? ' · startup grace active' : ''}`} />
          <Measure testid="an2-tile-score" label="Several readings together" tone={mv.available && mv.anomalous ? 'warn' : undefined}
            value={mv.available && mv.score != null ? `${numFmt(mv.score, 2)} / ${numFmt(mv.threshold, 2)} d²` : 'Unavailable'}
            note={mv.available && mv.ratio != null ? `${numFmt(mv.ratio, 2)}× threshold · multivariate Mahalanobis distance (not a probability)` : (online && ref.state !== 'ACTIVE' ? 'Awaiting a validated healthy reference' : (mv.reason || 'Requires live comparable reference'))} />
          <Measure testid="an2-tile-count" label="Active anomalies" value={String(anomalies.length)} tone={anomalies.some((a) => a.severity === 'crit') ? 'crit' : anomalies.length ? 'warn' : undefined}
            note={anomalies.length ? `${anomalies.filter((a) => a.lifecycle === 'persistent' || a.lifecycle === 'escalating').length} persistent · ${recurrence.recurring_count} recurring signature(s)` : overall.state === 'INSUFFICIENT_EVIDENCE' ? 'No verdict for this run' : state?.supporting_observations?.length ? 'No operational finding; supporting observations are listed above' : 'No rule, statistical, or drift alerts active'} />
          <Measure testid="an2-tile-ref" label="Healthy reference" value={REF_LABEL[ref.state] || title(ref.state)} tone={ref.state === 'ACTIVE' ? 'ok' : ref.state === 'UNFAMILIAR_OPERATING_CONDITION' ? 'warn' : undefined}
            note={online ? `${sq.available.length} of ${totalChannels} sensors measured${ref.active_version ? (String(ref.active_version).startsWith('sim') ? ' · simulated baseline' : ' · validated hardware baseline') : ''}${state?.calibration_readiness ? ` · calibration ${typeof state.calibration_readiness === 'string' ? title(state.calibration_readiness) : title(state.calibration_readiness.state || state.calibration_readiness.label || 'ready')}` : ''}` : 'Offline · read-only history available'} />
        </MeasureGrid>

        <div data-testid="an2-live" className="dv2-col">
          <>
            <div className="tq-an2-workspace">
              <Card
                title="Multivariate anomaly timeline"
                sub="Zoom, pan, or inspect recent trajectory"
                icon={TrendingUp}
              >
                <div className="tq-an2-chart-tabs" role="group" aria-label="Time series view">
                  <button type="button" aria-pressed={chartTab === 'score'} onClick={() => setChartTab('score')}>Anomaly score & threshold</button>
                  <button type="button" aria-pressed={chartTab === 'signal'} onClick={() => setChartTab('signal')}>Signal trajectory</button>
                  {chartTab === 'signal' && (
                    <select aria-label="Select signal trajectory" value={signalPick} onChange={(e) => setSignalPick(e.target.value)} className="tq-input">
                      {signalOptions.map(([k, lbl]) => <option key={k} value={k}>{lbl}</option>)}
                    </select>
                  )}
                </div>
                {chartTab === 'score' ? (
                  <TimeSeriesChart
                    title={mv.available ? 'Multivariate anomaly timeline (Mahalanobis d² vs threshold)' : 'Multivariate anomaly timeline (Peak |z| vs 3.5σ rule)'}
                    description={mv.available ? state?.detector_meta?.score_definition : 'Until a validated healthy motor reference is active, shows maximum per-signal |z| across measured signals'}
                    series={scoreChartSeries}
                    events={anomalyEvents}
                    height={250}
                    timeKind={physical ? 'unix' : 'sim'}
                    state={online ? 'ready' : (seriesRaw.length ? 'stale' : 'unavailable')}
                    stateMessage={!online && !seriesRaw.length ? 'Waiting for telemetry to plot score trajectory.' : undefined}
                    askCopilot={(sel) => cp?.ask({
                      selection: {
                        kind: 'chart_point',
                        label: `Score timeline at ${clock(sel?.time ?? sel?.from)}`,
                        summary: sel?.measurements?.map((m) => `${m.series}: ${numFmt(m.value, 2)} ${m.unit}`).join('; ') || `Range ${clock(sel?.from)}–${clock(sel?.to)}`,
                        at: sel?.time,
                      },
                    }, 'Explain this anomaly score trend.')}
                    filename={`torqva-anomaly-score-${mode.toLowerCase()}`}
                  />
                ) : (
                  <TimeSeriesChart
                    title={`${activeSigMeta[1]} (${activeSigMeta[2]})`}
                    description="Direct telemetry trajectory without zero-filling gaps"
                    series={signalChartSeries}
                    events={anomalyEvents}
                    height={250}
                    timeKind={physical ? 'unix' : 'sim'}
                    state={online || seriesRaw.length ? 'ready' : 'unavailable'}
                    askCopilot={(sel) => cp?.ask({
                      selection: { kind: 'signal_point', label: `${activeSigMeta[1]} point`, signal: activeSigMeta[0], summary: sel?.measurements?.map((m) => `${m.series}: ${numFmt(m.value, 2)}`).join(', ') || 'Selected region' },
                    }, `Explain this ${activeSigMeta[1].toLowerCase()} reading.`)}
                    filename={`torqva-signal-${activeSigMeta[0]}`}
                  />
                )}
                <ChartGuide
                  title="How to read this chart"
                  shows={chartTab === 'score'
                    ? 'Multivariate distance score d² (or peak |z| in σ when unreferenced) against the active alert threshold.'
                    : `Live ${activeSigMeta[1]} (${activeSigMeta[2]}) readings with gaps preserved where telemetry paused.`}
                  howToRead={chartTab === 'score'
                    ? 'Points below the threshold fit the active baseline; sustained crossings above it indicate escalating deviation.'
                    : 'Look for step jumps, drift slopes, or divergence relative to speed and load.'}
                  reading={chartTab === 'score' ? scoreGuideReading : `Viewing channel: ${activeSigMeta[1]} (${activeSigMeta[2]}).`}
                  limitations="Distance scores reflect unfamiliarity relative to the active reference, not fault probability."
                  onExplain={cp ? () => cp.ask({ selection: { kind: 'chart_overview', label: chartTab === 'score' ? 'Multivariate anomaly timeline' : activeSigMeta[1], summary: summary.what } }, 'Explain what this anomaly time-series chart shows right now.') : undefined}
                />
              </Card>

              <Card
                title="Active anomalies"
                sub="Select an anomaly to see details and linked incident"
                icon={ShieldAlert}
                right={<Pill tone={anomalies.length ? 'warn' : overall.state === 'INSUFFICIENT_EVIDENCE' ? 'info' : 'ok'}>{anomalies.length} active</Pill>}
              >
                {!anomalies.length ? (
                  <Empty>{online ? (overall.state === 'INSUFFICIENT_EVIDENCE' ? 'No verdict: the active detector cannot assess this run.' : 'No anomaly alerts are currently active.') : 'Waiting for telemetry to monitor anomalies.'}</Empty>
                ) : (
                  <div className="tq-an2-stack-detail" data-testid="an2-anomalies">
                    <ul className="tq-an2-list" role="listbox" aria-label="Detected anomalies">
                      {anomalies.map((a) => (
                        <li key={a.id || a.signature}>
                          <button
                            type="button"
                            className={`tq-an2-item ${selectedAnomaly?.signature === a.signature ? 'is-selected' : ''}`}
                            onClick={() => {
                              setSelId(a.id || a.signature);
                              setCtx({ incidentId: a.incident_id || null, focusLabel: a.title || null, sourcePage: 'diagnostics' });
                            }}
                            data-testid={`an2-item-${a.signature}`}
                          >
                            <div className="tq-an2-item-top">
                              <span className="tq-an2-item-title">{a.title}</span>
                              <Pill tone={a.severity === 'crit' ? 'crit' : a.severity === 'warn' ? 'warn' : 'info'} title={a.severity}>{a.severity === 'crit' ? 'Critical' : a.severity === 'warn' ? 'Warning' : a.severity}</Pill>
                            </div>
                            <div className="tq-an2-item-meta">
                              <span>{a.layer}</span>
                              <span>·</span>
                              <span>{title(a.lifecycle)}</span>
                              <span>·</span>
                              <span className="tq-num">{a.deviation}</span>
                            </div>
                          </button>
                        </li>
                      ))}
                    </ul>

                    {selectedAnomaly && (
                      <div className="tq-an2-detail" data-testid="an2-detail">
                        <div className="tq-an2-item-top">
                          <h4>{selectedAnomaly.title}</h4>
                          <Pill tone={LIFE_TONE[selectedAnomaly.lifecycle] || 'info'}>{title(selectedAnomaly.lifecycle)}</Pill>
                        </div>
                        <p className="tq-small" style={{ margin: 0 }}>{selectedAnomaly.summary}</p>
                        <dl className="tq-an2-dl">
                          <dt>Method</dt><dd>{selectedAnomaly.layer} — {selectedAnomaly.method}</dd>
                          <dt>Affected signals</dt><dd title={(selectedAnomaly.affected_signals || []).join(', ')}>{(selectedAnomaly.affected_signals || []).map((k) => SIGNAL_WORD[k] || k.replaceAll('_', ' ')).join(', ') || '—'}</dd>
                          <dt>Deviation</dt><dd className="tq-num">{selectedAnomaly.deviation || '—'}</dd>
                          <dt>Persistence</dt><dd>{selectedAnomaly.persistence_count} observation(s) · {selectedAnomaly.persistence_s} s · {selectedAnomaly.episodes} episode(s)</dd>
                          <dt>Observed values</dt><dd className="tq-num">{fmtPairs(selectedAnomaly.measured)}</dd>
                          <dt>Reference</dt><dd className="tq-num">{selectedAnomaly.reference_val ? fmtPairs(selectedAnomaly.reference_val) : 'No comparable reference'}</dd>
                          {selectedAnomaly.evidence?.length > 0 && <><dt>Evidence</dt><dd>{selectedAnomaly.evidence.join(' · ')}</dd></>}
                          {selectedAnomaly.acknowledged && (
                            <><dt>Acknowledged</dt><dd>by {selectedAnomaly.acknowledged.by} at {clock(selectedAnomaly.acknowledged.at)}{selectedAnomaly.acknowledged.note ? ` — ${selectedAnomaly.acknowledged.note}` : ''}</dd></>
                          )}
                        </dl>
                        <div className="tq-an2-actions">
                          {selectedAnomaly.incident_id && go && (
                            <button
                              type="button"
                              className="tq-btn tq-btn-sm"
                              onClick={() => {
                                setCtx({ incidentId: selectedAnomaly.incident_id, focusLabel: selectedAnomaly.title || null, sourcePage: 'diagnostics' });
                                go('workflow');
                              }}
                            >
                              Open incident {selectedAnomaly.incident_id}
                            </button>
                          )}
                          {canControl(role) && !selectedAnomaly.acknowledged && (
                            <>
                              <input
                                type="text"
                                className="tq-input"
                                placeholder="Optional operator note"
                                value={ackNote}
                                onChange={(e) => setAckNote(e.target.value)}
                                aria-label="Acknowledgement note"
                                style={{ maxWidth: 200 }}
                              />
                              <button type="button" className="tq-btn tq-btn-sm" disabled={busy === `ack-${selectedAnomaly.id}`} onClick={() => acknowledgeSelected(selectedAnomaly)}>
                                <CheckCircle2 size={13} />Acknowledge
                              </button>
                            </>
                          )}
                          {cp && (
                            <AskCopilot
                              incident={selectedAnomaly.incident_id}
                              selection={{ kind: 'anomaly', id: selectedAnomaly.id, label: selectedAnomaly.title, summary: selectedAnomaly.summary, layer: selectedAnomaly.layer, method: selectedAnomaly.method, deviation: selectedAnomaly.deviation }}
                              question={`Explain ${selectedAnomaly.title} and what evidence supports it.`}
                            />
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </Card>
            </div>
          </>
        </div>

        {go && (
          <GuidedNextStep
            eyebrow={guided.status === 'completed' ? 'Analysis completed' : guided.status === 'partial' ? 'Partially completed' : (anomalies.length > 0 ? 'Anomaly context ready' : 'Next step')}
            tone={anomalies.length > 0 ? (anomalies.some((a) => a.severity === 'crit') ? 'crit' : 'warn') : (online ? 'ok' : 'info')}
            title={anomalies.length > 0 || overall.state === 'DRIFT_OBSERVED'
              ? 'Continue to Failure Prediction'
              : (online ? (overall.state === 'INSUFFICIENT_EVIDENCE' ? 'No verdict for this run — Continue Monitoring' : 'No anomaly detected — Continue Monitoring') : 'Open Failure Prediction or connect hardware')}
            why={anomalies.length > 0
              ? `${anomalies.length} active anomaly finding(s)${selectedAnomaly?.title ? ` (${selectedAnomaly.title})` : ''} and affected signals will carry automatically to Failure Prediction.`
              : (online && overall.state === 'INSUFFICIENT_EVIDENCE' ? summary.why : online
                ? 'Current sensor readings stay within active monitoring bounds. You can continue monitoring live telemetry or still explore Failure Prediction independently.'
                : 'Live telemetry is offline. You can analyse a historical recording below, inspect Failure Prediction independently, or open Hardware Manager.')}
            continueLabel={anomalies.length > 0 || overall.state === 'DRIFT_OBSERVED' || !online
              ? 'Continue to Failure Prediction'
              : 'Continue Monitoring'}
            continueTestId={anomalies.length > 0 || overall.state === 'DRIFT_OBSERVED' || !online ? 'an2-predict' : 'an2-continue-monitoring'}
            onContinue={anomalies.length > 0 || overall.state === 'DRIFT_OBSERVED' || !online ? goPredict : () => go('live')}
            secondary={[
              ...(anomalies.length === 0 && overall.state !== 'DRIFT_OBSERVED' && online && goPredict
                ? [{ label: 'Continue to Failure Prediction', onClick: goPredict, testId: 'an2-predict' }]
                : []),
              ...(selectedAnomaly?.incident_id && handleConclAction
                ? [{ label: `Incident ${selectedAnomaly.incident_id}`, onClick: handleConclAction, testId: 'an2-open-inc' }]
                : (conclActionLabel && handleConclAction && ref.state !== 'ACTIVE' && online
                  ? [{ label: conclActionLabel, onClick: handleConclAction }]
                  : [])),
            ]}
            prevLabel="Diagnostic Summary"
            onPrev={() => go('workflow')}
            onAnalyzeAgain={runAnalyze}
            analyzeAgainDisabled={busy === 'analyze' || guided.isRunning}
          />
        )}

        <EngineeringSection chip={`${corr.window_samples || 0} aligned samples · ${recurrence.tracked_signatures} tracked signature(s)`}
          sub="Contributors, the sensor deviation heatmap, correlation, EWMA / CUSUM and baseline internals, history and detector details.">
        <Tabs
          label="Anomaly Detection evidence views"
          idBase="an2-tab"
          value={mainTab}
          onChange={setMainTab}
          tabs={mainTabs}
        />


        {mainTab === 'contributors' && (
          <TabPanel tab="contributors" idBase="an2-tab">
            <div className="tq-an2">
              <div className="tq-an2-grid2">
                <div data-testid="an2-heatmap-wrap">
                  <Heatmap
                    title="Sensor deviation heatmap (robust z-score)"
                    description="Click any cell to inspect deviation magnitude (σ) and ask Copilot"
                    rows={heatRows}
                    columns={heatCols}
                    values={hm.cells}
                    unit="σ"
                    domain={[-6, 6]}
                    center={0}
                    scale={SCALES.puor}
                    state={hm.cells.length ? 'ready' : 'empty'}
                    provenance={physical ? 'MEASURED + DERIVED' : 'SIMULATED'}
                    onSelect={(cell) => setHeatCell(cell)}
                    askCopilot={(cell) => cp?.ask({
                      selection: {
                        kind: 'heatmap_cell',
                        label: `${cell.row} @ ${cell.column}`,
                        signal: cell.row,
                        window: cell.column,
                        z_score: cell.value,
                        summary: `${cell.row} standardized deviation at ${cell.column}: ${cell.value != null ? `${cell.value}σ` : 'unavailable'}`,
                      },
                    }, `Explain the ${cell.row} deviation at ${cell.column}.`)}
                    filename={`torqva-deviation-heatmap-${mode.toLowerCase()}`}
                  />
                  {heatCell && (
                    <div className="tq-an2-cell-info" data-testid="an2-heat-detail">
                      <span>Selected cell: <strong>{heatCell.row}</strong> at <strong>{heatCell.column}</strong> → <strong className="tq-num">{heatCell.value != null ? `${numFmt(heatCell.value, 2)} σ` : 'unavailable'}</strong></span>
                      {cp && <AskCopilot selection={{ kind: 'heatmap_cell', label: `${heatCell.row} @ ${heatCell.column}`, z_score: heatCell.value, summary: `${heatCell.row} = ${heatCell.value}σ at ${heatCell.column}` }} label="Ask Copilot" />}
                    </div>
                  )}
                  <ChartGuide
                    title="How to read deviation heatmap"
                    shows="Window-by-window standardized deviation (robust z-score in σ) per channel."
                    howToRead="Cells near 0σ match baseline; darker cells mark which channel shifted and when."
                    reading={heatGuideReading}
                    limitations="Each row scales independently and does not capture cross-channel correlation alone."
                    onExplain={cp ? () => cp.ask({ selection: { kind: 'heatmap_overview', label: 'Sensor deviation heatmap', summary: heatGuideReading } }, 'Explain what the sensor deviation heatmap shows.') : undefined}
                  />
                </div>

                <Card
                  title="Signal deviation contributions"
                  sub="Click any channel to ask Copilot; ranked by its share of the summed squared deviations Σz² (and of zᵀPz when calibrated)"
                  icon={Layers}
                  right={<ProvBadge kind={physical ? 'DERIVED' : 'SIMULATED'} />}
                >
                  {!contributions.length ? (
                    <Empty>{online ? 'Collecting sufficient samples for standardized contribution breakdown.' : 'Unavailable while telemetry is offline.'}</Empty>
                  ) : (
                    <div className="tq-an2-contrib" data-testid="an2-contributions">
                      {contributions.slice(0, 7).map((c) => {
                        const az = Math.abs(c.z_score || 0);
                        const cls = az >= 5 ? 'is-crit' : az >= 3 ? 'is-warn' : '';
                        return (
                          <button
                            type="button"
                            key={c.signal}
                            className="tq-an2-contrib-row"
                            onClick={() => cp?.ask({
                              selection: { kind: 'contribution', label: c.label, signal: c.signal, z_score: c.z_score, share_pct: c.share_pct, summary: `${c.label}: ${c.z_score}σ (${c.share_pct}% of Σz²${c.mahalanobis_share_pct != null ? `, ${c.mahalanobis_share_pct}% Mahalanobis zᵀPz` : ''})` },
                            }, `Why is ${c.label.toLowerCase()} contributing ${c.z_score}σ?`)}
                          >
                            <div className="tq-an2-contrib-head">
                              <span title={c.signal}><strong>{SIGNAL_WORD[c.signal] || c.label}</strong>{c.value != null ? ` · ${numFmt(c.value, 2)} ${c.unit}` : ''}</span>
                              <span className="tq-num">
                                {c.z_score > 0 ? '+' : ''}{numFmt(c.z_score, 2)}σ · {numFmt(c.share_pct, 1)} % Σz²
                                {c.mahalanobis_share_pct != null ? ` · ${numFmt(c.mahalanobis_share_pct, 1)} % zᵀPz` : ''}
                              </span>
                            </div>
                            <div className={`tq-an2-bar ${cls}`}><span style={{ width: `${Math.min(100, Math.max(3, c.share_pct || 0))}%` }} /></div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </Card>
              </div>

              <Card
                title="Reference vs observed behaviour"
                sub={ref.detail || 'Compares live values against validated motor-specific references when operating regime matches'}
                icon={GitCompare}
                right={go && physical ? <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('learning')}>Continuous Intelligence</button> : null}
              >
                {!state?.reference_comparison?.length ? (
                  <Empty>{online ? 'Waiting for statistical baseline comparison.' : 'No live signals to compare against reference.'}</Empty>
                ) : (
                  <div className="tq-table-wrap">
                    <table className="tq-table tq-small tq-an2-table" data-testid="an2-ref-table">
                      <caption className="tq-sr">Observed measurements vs reference</caption>
                      <thead>
                        <tr><th scope="col">Signal</th><th scope="col">Source</th><th scope="col" className="tq-th-num">Observed</th><th scope="col" className="tq-th-num">Reference</th><th scope="col" className="tq-th-num">z-score (σ)</th></tr>
                      </thead>
                      <tbody>
                        {state.reference_comparison.map((r) => (
                          <tr key={r.signal}>
                            <th scope="row">{r.label}</th>
                            <td><SrcBadge source={r.source} /></td>
                            <td className="tq-num">{r.observed != null ? `${numFmt(r.observed, 2)} ${r.unit}` : '—'}</td>
                            <td className="tq-num">{r.reference_mean != null ? `${numFmt(r.reference_mean, 2)} ± ${numFmt(r.reference_std, 2)} ${r.unit}` : (r.rolling_median != null ? `med ${numFmt(r.rolling_median, 2)} ${r.unit}` : (r.basis === 'unfamiliar_operating_regime' ? 'Unfamiliar regime' : 'No ref'))}</td>
                            <td className="tq-num">{r.robust_z != null ? `${r.robust_z > 0 ? '+' : ''}${numFmt(r.robust_z, 2)}σ` : '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>
            </div>
          </TabPanel>
        )}

        {mainTab === 'details' && (
          <TabPanel tab="details" idBase="an2-tab">
            <div className="tq-an2">
              <Card
                title="Sensor availability, adaptation & limitations"
                sub={state?.detector_meta?.architecture || 'Hybrid adaptive anomaly detection'}
                icon={Sliders}
                right={<Pill tone={STATE_TONE[overall.state] || 'info'}>{overall.label}</Pill>}
              >
                <div className="tq-an2-sidebox">
                  <strong className="tq-dg-label">Sensor availability &amp; channel health</strong>
                  <div className="tq-an2-chips">
                    {sq.available.map((k) => <span key={k} className="tq-an2-chip"><SrcBadge source={physical ? 'MEASURED' : 'SIMULATED'} /> {k}</span>)}
                    {physical && ['vib_rms', 'vib_dom_freq', 'vib_o1', 'sound_dbfs', 'sound_dom_freq']
                      .filter((k) => !sq.available.includes(k) && state?.signals?.[k]?.value != null && state.signals[k].source && state.signals[k].source !== 'UNAVAILABLE')
                      .map((k) => (
                        <span key={k} className="tq-an2-chip" aria-label={`${state.signals[k].label || k}: ${state.signals[k].value} ${state.signals[k].unit || ''}`}>
                          <SrcBadge source={state.signals[k].source} /> {k}{k.startsWith('sound_') ? ' (uncalibrated)' : ''}
                        </span>
                      ))}
                    {sq.stale.map((s) => <span key={s.signal} className="tq-an2-chip is-missing"><SrcBadge source="STALE" /> {s.signal}</span>)}
                    {sq.unavailable.map((u) => <span key={u.signal} className="tq-an2-chip is-missing"><SrcBadge source="UNAVAILABLE" /> {u.signal}</span>)}
                    {(sq.degraded || [])
                      .filter((d) => d.kind !== 'stale')
                      .map((d, idx) => (
                        <span key={`${d.signal}-${d.kind}-${idx}`} className="tq-an2-chip is-missing" title={d.reason || ''}>
                          <Pill tone="warn">{d.kind === 'clipping' ? 'CLIPPED' : d.kind === 'fifo_overrun' ? 'FIFO OVERRUN' : 'DEGRADED'}</Pill> {d.label || d.signal}
                        </span>
                      ))}
                    {!sq.available.length && !sq.unavailable.length && !(sq.degraded || []).length && <span className="tq-muted tq-small">No live telemetry streams active.</span>}
                  </div>
                  {summary.limitations?.length > 0 && (
                    <ul className="tq-list tq-small" data-testid="an2-limitations">
                      {summary.limitations.slice(0, 4).map((l, i) => <li key={i}>{l}</li>)}
                    </ul>
                  )}
                </div>
              </Card>

              <Card
                title="Historical session anomaly analysis"
                sub="Inspect recorded sessions strictly filtered by mode and provenance class — never mixed into live or physical baselines"
                icon={History}
              >
                <div className="tq-an2-hist-bar">
                  <select
                    className="tq-input"
                    aria-label="Choose a recorded session"
                    value={histSid}
                    onChange={(e) => {
                      const next = e.target.value;
                      setHistSid(next);
                      setCtx({ sessionId: next || null, sourcePage: 'diagnostics' });
                    }}
                    data-testid="an2-hist-select"
                  >
                    {!sessions.length && <option value="">No {mode.toLowerCase()} recordings found</option>}
                    {sessions.map((s) => <option key={s.id} value={s.id}>{s.id} · {s.class?.toLowerCase().replaceAll('_', ' ')}</option>)}
                  </select>
                  <button type="button" className="tq-btn tq-primary" disabled={!histSid || histBusy} onClick={runHistorical} data-testid="an2-hist-run">
                    {histBusy ? <Loader2 size={14} className="tq-spin" /> : <FileSearch size={14} />}
                    Analyze recording
                  </button>
                </div>
                {histErr && <ErrorBox title="Historical session analysis error" error={histErr} />}
                {histResult && (
                  <div className="tq-an2" data-testid="an2-hist-result">
                    <div className="tq-an2-meta-row">
                      <Pill tone={histResult.provenance_trust === 'VERIFIED_PHYSICAL' ? 'ok' : histResult.provenance_trust === 'SIMULATED' ? 'sim' : 'warn'}>
                        Provenance: {title(histResult.provenance_trust)}
                      </Pill>
                      <Pill tone="info">{histResult.samples} raw rows · {histResult.duration_s} s</Pill>
                      <Pill tone={histResult.anomalies?.length ? 'warn' : 'ok'}>{histResult.anomalies?.length || 0} anomaly signature(s)</Pill>
                    </div>
                    {histResult.time_base_warning && <AlertPanel tone="warn" title="Mixed recording clock">{histResult.time_base_warning}</AlertPanel>}
                    <p className="tq-small" style={{ margin: 0 }}><strong>{histResult.summary?.what}</strong> — {histResult.summary?.why}</p>
                    <TimeSeriesChart
                      title={`Recorded trajectory: ${histResult.session_id}`}
                      series={histSeries}
                      timeKind="unix"
                      height={300}
                      filename={`torqva-history-${histResult.session_id}`}
                    />
                    {histResult.anomalies?.length > 0 && (
                      <div className="tq-table-wrap">
                        <table className="tq-table tq-small">
                          <thead><tr><th scope="col">Signature</th><th scope="col">Layer</th><th scope="col">Summary</th><th scope="col" className="tq-th-num">Occurrences</th><th scope="col" className="tq-th-num">Window</th></tr></thead>
                          <tbody>
                            {histResult.anomalies.map((a) => (
                              <tr key={a.signature}><th scope="row">{a.title}</th><td>{a.layer}</td><td>{a.summary}</td><td className="tq-num">{a.occurrences}</td><td className="tq-num">{a.first_t}–{a.last_t} s</td></tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                )}
              </Card>
            </div>
          </TabPanel>
        )}

        {mainTab === 'sim' && !physical && simContent && (
          <TabPanel tab="sim" idBase="an2-tab">
            {simContent}
          </TabPanel>
        )}

        <AdvancedDisclosure
          title="Advanced diagnostics: sensor correlation, recurrence history & baseline internals"
          summary={`${corr.window_samples || 0} aligned samples · ${recurrence.tracked_signatures} tracked signature(s)`}
          testId="an2-advanced"
        >
          {correlationPanel}
          {recurrenceCard}
          {(state?.detector_meta || contributions.some((c) => c.mahalanobis_share_pct != null)) && (
            <Card title="Model & baseline internals" sub={state?.detector_meta?.architecture || 'Adaptive detector configuration'} icon={Sliders}>
              {state?.detector_meta && (
                <div className="tq-an2-meta-row" data-testid="an2-engineer-meta">
                  <Pill tone="info">Model: {state.detector_meta.model_version}</Pill>
                  {ref.active_version && <Pill tone="info">Reference ID: {ref.active_version}</Pill>}
                  {state?.reference_model?.active && <Pill tone="info">Reference model: {state.reference_model.id}</Pill>}
                  <Pill tone={mv.available ? 'ok' : 'wait'}>Method: {mv.method}</Pill>
                  <Pill tone="off">Healthy gate: {state.healthy_reference_gate?.eligible_for_healthy_learning ? 'Clean' : 'Blocked'}</Pill>
                </div>
              )}
              {contributions.length > 0 && (
                <div className="tq-table-wrap tq-mt">
                  <table className="tq-table tq-small">
                    <caption className="tq-sr">Per-sensor deviation weights</caption>
                    <thead><tr><th scope="col">Signal</th><th scope="col" className="tq-th-num">z-score (σ)</th><th scope="col" className="tq-th-num">Σz² share (%)</th><th scope="col" className="tq-th-num">zᵀPz share (%)</th></tr></thead>
                    <tbody>
                      {contributions.map((c) => (
                        <tr key={c.signal}>
                          <th scope="row" title={c.signal}>{SIGNAL_WORD[c.signal] || c.label}</th>
                          <td className="tq-num">{c.z_score != null ? `${c.z_score > 0 ? '+' : ''}${numFmt(c.z_score, 2)}σ` : '—'}</td>
                          <td className="tq-num">{c.share_pct != null ? `${numFmt(c.share_pct, 1)} %` : '—'}</td>
                          <td className="tq-num">{c.mahalanobis_share_pct != null ? `${numFmt(c.mahalanobis_share_pct, 1)} %` : '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          )}
        </AdvancedDisclosure>

        {mode === 'PHYSICAL' && <AcousticLevelsNote mode={mode} context="anomaly" />}
        <div className="tq-an2-edge-bar" data-testid="an2-edge-summary">
          <EdgeEvidence mode={mode} variant="chip" framing="anomaly" />
          <a
            className="tq-btn tq-btn-sm"
            href="#/edgeai"
            data-testid="an2-edgeai-link"
            onClick={(e) => {
              if (go) {
                e.preventDefault();
                go('edgeai');
              }
            }}
          >
            Edge Neural AI <ArrowRight size={12} aria-hidden="true" />
          </a>
        </div>

        </EngineeringSection>
      </div>
    </>
  );
}
