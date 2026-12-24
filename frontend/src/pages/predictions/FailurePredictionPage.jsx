// Page 3 — Failure Prediction workspace: adaptive horizon forecasting, conformal/empirical prediction intervals,
// predictive threshold-crossing warnings, passive What-If Scenario Studio, predicted-vs-actual verification & reliability metrics.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AcousticLevelsNote from '../../shared/AcousticLevelsNote.jsx';
import EdgeEvidence from '../../shared/EdgeEvidence.jsx';
import {
  Activity, AlertTriangle, ArrowRight, CheckCircle2, Clock, Compass, Download, FileSearch, GitCompare, History, Info,
  LineChart, Loader2, RefreshCw, ShieldAlert, Sliders, TrendingUp, WifiOff,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import { AlertPanel, Card, Empty, ErrorBox, PageHead, Pill, ProvBadge, Tabs, fmt, title } from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { Heatmap, TimeSeriesChart } from '../../shared/viz/charts.jsx';
import { SCALES } from '../../shared/viz/scale.js';
import {
  AdvancedDisclosure,
  AnalysisStatusBar,
  ChartGuide,
  ConclusionBanner,
  GuidedNextStep,
  RelatedPagesBar,
  TermHelp,
  WorkspaceSection,
  useAnalysisContext,
  useGuidedAnalysis,
} from '../../shared/IntelligenceWorkspace.jsx';
import { Assessment, EngineeringSection, Measure, MeasureGrid } from '../../shared/v2/blocks.jsx';
import ScenarioExplorer from './ScenarioExplorer.jsx';
import { downloadJson } from '../../shared/download.js';

const MIN_GAP_MS = 2500;
const HORIZONS = [[10, '10 s'], [30, '30 s'], [60, '60 s'], [300, '5 min'], [900, '15 min']];
const TARGET_LIST_PHYS = [
  ['housing', 'Housing temp'], ['current', 'Current'], ['rpm', 'Speed'], ['voltage', 'Voltage'],
  ['power', 'Power'], ['heating_rate', 'Heating rate'], ['speed_stability', 'Speed stability'],
  ['vib_rms', 'Vibration RMS (400 Hz)'], ['accel_variability', 'Accel std-dev (proxy)'],
  ['sound_dbfs', 'Acoustic (dBFS)'], ['energy', 'Energy'],
];
const TARGET_LIST_SIM = [
  ['housing', 'Housing temp'], ['current', 'Current'], ['rpm', 'Speed'], ['voltage', 'Voltage'],
  ['power', 'Power'], ['vib_rms', 'Vibration RMS'], ['energy', 'Energy'],
];
const STATE_TONE = {
  WARNING_PREDICTED: 'warn',
  UNCERTAINTY_WATCH: 'info',
  UNFAMILIAR_CONDITIONS: 'warn',
  INSUFFICIENT_EVIDENCE: 'wait',
  FORECAST_AVAILABLE: 'ok',
  WAITING_FOR_TELEMETRY: 'off',
};
const WARN_TONE = {
  newly_generated: 'warn',
  active: 'warn',
  increasing_concern: 'crit',
  decreasing_concern: 'info',
  realized: 'crit',
  not_realized: 'ok',
  superseded: 'off',
  inconclusive: 'wait',
};

const numFmt = (v, d = 2) => (typeof v === 'number' && Number.isFinite(v) ? fmt(v, d) : '—');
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

/** What may be said about a predicted crossing. The offset counts from the moment of the forecast, which can lie well before the newest reading
 *  (a paused or fast simulation): then it is never shown as a time that is still to come. */
export function crossingStatus(offset, age) {
  const old = age > 10; const passed = old && offset != null && age > offset;
  return { old, passed, value: offset == null ? null : passed ? 'Time has passed' : `+${offset} s`,
    note: `+${offset} s after a forecast made ${Math.round(age)} s before the newest reading` };
}

export function FailurePredictionPage({
  mode = 'PHYSICAL',
  stream,
  d,
  role = 'viewer',
  go,
  stale = false,
  banner = null,
  extraSection = null,
  simTabSection = null,
  embedded = false,
}) {
  const physical = mode === 'PHYSICAL';
  const cp = useCopilot();
  const [ctx, setCtx] = useAnalysisContext(mode);
  const ctxRef = useRef(ctx);
  ctxRef.current = ctx;

  const [state, setState] = useState(null);
  const [anomSeries, setAnomSeries] = useState([]);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [horizon, setHorizon] = useState(60);
  const [target, setTarget] = useState('housing');
  const [simTab, setSimTab] = useState('forecast');
  const [selWarn, setSelWarn] = useState(null);
  const [riskCell, setRiskCell] = useState(null);

  // What-If Scenario Studio state (passive hypothetical exploration only)
  const [wfType, setWfType] = useState('reduce_demand');
  const [wfRpm, setWfRpm] = useState('1200');
  const [wfLoad, setWfLoad] = useState('0');
  const [wfHorizon, setWfHorizon] = useState(60);
  const [wfSig, setWfSig] = useState('housing');
  const [wfRes, setWfRes] = useState(null);
  const [wfBusy, setWfBusy] = useState(false);

  // Historical verification / backtest
  const [selHistIdx, setSelHistIdx] = useState(0);
  const [sessions, setSessions] = useState([]);
  const [btSid, setBtSid] = useState('');
  const [btRes, setBtRes] = useState(null);
  const [btBusy, setBtBusy] = useState(false);

  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const horizonRef = useRef(horizon);
  horizonRef.current = horizon;
  const targetRef = useRef(target);
  targetRef.current = target;
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const reqSeqRef = useRef(0);

  const load = useCallback(async () => {
    if (busyRef.current === 'generate') return;
    const seq = ++reqSeqRef.current;
    const h = horizonRef.current;
    try {
      const [ps, ans] = await Promise.all([
        api.predState(mode, h),
        api.anomalyState(mode).catch(() => null),
      ]);
      if (!alive.current || seq !== reqSeqRef.current) return;
      if (ps && typeof ps === 'object' && ps.overall) {
        setState(ps);
        setErr(null);
      }
      if (ans?.series) {
        setAnomSeries(ans.series);
      }
    } catch (e) {
      if (alive.current && seq === reqSeqRef.current) setErr(e);
    }
  }, [mode]);

  useEffect(() => {
    reqSeqRef.current += 1;
    setState(null);
    setAnomSeries([]);
    setWfRes(null);
    setBtRes(null);
    setErr(null);
    load();
    api.dgSessions(mode).then((rows) => {
      if (!alive.current || !Array.isArray(rows)) return;
      setSessions(rows);
      setBtSid((prev) => {
        if (prev && rows.some((r) => r.id === prev)) return prev;
        const carried = ctxRef.current?.sessionId;
        if (carried && rows.some((r) => r.id === carried)) return carried;
        return rows[0]?.id || '';
      });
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

  const generateCb = useCallback(async ({ setPhase }, hOverride = horizonRef.current) => {
    setPhase('collecting');
    const seq = ++reqSeqRef.current;
    setPhase('analysing');
    const ps = await api.predGenerate(mode, hOverride, targetRef.current);
    if (!alive.current || seq !== reqSeqRef.current) return null;
    if (!ps || typeof ps !== 'object' || !ps.overall) {
      throw new Error('The backend returned an incomplete prediction response.');
    }
    setState(ps);
    setErr(null);
    const w0 = (ps.warnings || []).find((w) => ['newly_generated', 'active', 'increasing_concern', 'decreasing_concern'].includes(w.state)) || ps.warnings?.[0] || null;
    const fcSel = ps.forecasts?.[targetRef.current] || Object.values(ps.forecasts || {}).find((f) => f.available) || null;
    setCtx({
      ...(w0?.incident_id ? { incidentId: w0.incident_id } : {}),
      ...(w0?.label || fcSel?.label ? { focusLabel: w0?.label || fcSel?.label } : {}),
      sourcePage: 'predictions',
    });
    return {
      status: !ps.online || ps.overall.state === 'WAITING_FOR_TELEMETRY' || ps.overall.state === 'INSUFFICIENT_EVIDENCE' ? 'insufficient' : 'completed',
      incidentId: w0?.incident_id || ctxRef.current?.incidentId || null,
      outcome: ps.overall.state,
      summary: ps.summary?.what || ps.overall.label,
      source: 'PREDICTED',
    };
  }, [mode, setCtx]);

  const guided = useGuidedAnalysis({ mode, stageKey: 'failurePrediction', onRun: generateCb });

  const generateNow = async (hOverride = horizonRef.current) => {
    if (busy === 'generate' || guided.isRunning) return;
    setBusy('generate');
    try {
      await guided.run(hOverride);
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const runWhatIf = async () => {
    setWfBusy(true);
    try {
      const res = await api.predWhatIf(mode, {
        scenario_type: wfType,
        target_rpm: wfRpm === '' ? null : Number(wfRpm),
        load_delta_a: Number(wfLoad) || 0,
        horizon_s: Number(wfHorizon),
      });
      if (alive.current) setWfRes(res);
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setWfBusy(false);
    }
  };

  const runBacktest = async () => {
    if (!btSid) return;
    setBtBusy(true);
    try {
      const res = await api.predBacktest(mode, btSid, 30);
      if (alive.current) setBtRes(res);
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBtBusy(false);
    }
  };

  const exportSnapshot = () => {
    downloadJson(`torqva-prediction-${mode.toLowerCase()}-${Date.now()}.json`, state || { mode, online: false });
  };

  const snapOnline = physical ? !!(stream?.snap?.handshake && stream?.snap?.origin === 'physical_device' && stream?.snap?.telemetry_fresh) : (d?.status?.t != null);
  const online = state ? !!state.online : snapOnline;
  const overall = state?.overall || { state: online ? 'INSUFFICIENT_EVIDENCE' : 'WAITING_FOR_TELEMETRY', label: online ? 'Evaluating forecast history' : 'Waiting for telemetry', tone: online ? 'info' : 'off' };
  const forecasts = state?.forecasts || {};
  const activeFc = forecasts[target] || Object.values(forecasts).find((f) => f.available) || null;
  const warnings = useMemo(() => state?.warnings || [], [state]);
  const activeWarns = useMemo(() => warnings.filter((w) => ['newly_generated', 'active', 'increasing_concern', 'decreasing_concern'].includes(w.state)), [warnings]);
  const selectedWarning = useMemo(() => warnings.find((w) => w.id === selWarn) || activeWarns[0] || warnings[0] || null, [warnings, activeWarns, selWarn]);
  const targetOptions = physical ? TARGET_LIST_PHYS : TARGET_LIST_SIM;

  // Build observed (solid) + forecast (dashed + uncertainty band) + threshold (step) series
  const forecastChartSeries = useMemo(() => {
    const out = [];
    const obsPts = anomSeries.slice(-60).map((p) => [p.t, p[target] ?? null]);
    const hasObs = obsPts.some((p) => p[1] != null);
    if (hasObs) {
      out.push({
        id: 'observed',
        label: `Observed ${activeFc?.label || target}`,
        unit: activeFc?.unit || '',
        source: activeFc?.observed_source || (physical ? 'MEASURED' : 'SIMULATED'),
        color: 'var(--tq-viz-1)',
        data: obsPts,
      });
    }
    if (activeFc?.available && activeFc.target_timestamps?.length) {
      // The forecast starts where IT was made, not at the newest reading: an older forecast anchored at "now" drew a line running back in time.
      const anchorT = activeFc.target_timestamps[0] - (activeFc.horizon_steps_s?.[0] || 5);
      const anchorV = activeFc.observed_now;
      const fData = anchorV != null ? [[anchorT, anchorV], ...activeFc.target_timestamps.map((t, i) => [t, activeFc.central[i]])] : activeFc.target_timestamps.map((t, i) => [t, activeFc.central[i]]);
      const loData = anchorV != null ? [[anchorT, anchorV], ...activeFc.target_timestamps.map((t, i) => [t, activeFc.lo[i]])] : activeFc.target_timestamps.map((t, i) => [t, activeFc.lo[i]]);
      const hiData = anchorV != null ? [[anchorT, anchorV], ...activeFc.target_timestamps.map((t, i) => [t, activeFc.hi[i]])] : activeFc.target_timestamps.map((t, i) => [t, activeFc.hi[i]]);
      // The legend states the band width: on an axis that also holds the warning limit a narrow band is not visible.
      const halfBand = (activeFc.hi?.[activeFc.hi.length - 1] - activeFc.lo?.[activeFc.lo.length - 1]) / 2;
      out.push({
        id: 'forecast',
        label: `Forecast ${activeFc.label}${halfBand > 0 ? ` (band ±${halfBand.toPrecision(2)} at the end)` : ''}`,
        unit: activeFc.unit || '',
        source: 'PREDICTED',
        color: 'var(--tq-viz-2)',
        dashed: true,
        data: fData,
        lower: loData,
        upper: hiData,
      });
      const lim = activeFc.threshold_check?.applicable_limit;
      if (typeof lim === 'number' && Number.isFinite(lim)) {
        // The limit line spans everything drawn, observed and forecast.
        const tStart = Math.min(anchorT, ...(obsPts.length ? [obsPts[0][0]] : []));
        const tEnd = Math.max(activeFc.target_timestamps[activeFc.target_timestamps.length - 1], ...(obsPts.length ? [obsPts[obsPts.length - 1][0]] : []));
        out.push({
          id: 'threshold',
          label: 'Warning threshold',
          unit: activeFc.unit || '',
          source: 'engineering limit',
          color: 'var(--tq-crit)',
          step: true,
          data: [[tStart, lim], [tEnd, lim]],
        });
      }
    }
    return out;
  }, [anomSeries, activeFc, target, physical]);

  const newestObservedT = anomSeries.length ? anomSeries[anomSeries.length - 1].t : null;
  const forecastAge = activeFc?.available && activeFc.target_timestamps?.length && newestObservedT != null
    ? newestObservedT - (activeFc.target_timestamps[0] - (activeFc.horizon_steps_s?.[0] || 5)) : 0;

  const cross = crossingStatus(state?.earliest_crossing_h_s, forecastAge);

  const warnEvents = useMemo(() => (
    activeWarns
      .filter((w) => w.signal === target && w.estimated_crossing_at != null)
      .map((w) => ({ id: w.id, t: w.estimated_crossing_at, label: `${w.label} threshold crossing (+${w.estimated_crossing_h_s} s)`, kind: w.crossing_type }))
  ), [activeWarns, target]);

  // What-If synchronized scenario curves (relative horizon t = 0..H)
  const whatIfSeries = useMemo(() => {
    if (!wfRes?.available || !wfRes.scenarios?.length) return [];
    const initV = wfRes.initial_state?.[wfSig];
    const colors = ['var(--tq-viz-1)', 'var(--tq-ok)', 'var(--tq-viz-2)', 'var(--tq-warn)'];
    return wfRes.scenarios.map((sc, idx) => {
      const hasBand = wfSig === 'housing' && sc.trajectories?.housing_lo?.length && (idx === 0 || idx === wfRes.scenarios.length - 1);
      return {
        id: sc.scenario_id,
        label: sc.label,
        unit: wfSig === 'housing' ? '°C' : wfSig === 'current' ? 'A' : wfSig === 'rpm' ? 'rpm' : 'W',
        source: sc.provenance,
        dashed: true,
        color: colors[idx % colors.length],
        data: [
          ...(initV != null ? [[0, initV]] : []),
          ...sc.steps_s.map((s_h, i) => [s_h, sc.trajectories[wfSig]?.[i] ?? null]),
        ],
        ...(hasBand ? {
          lower: [...(initV != null ? [[0, initV]] : []), ...sc.steps_s.map((s_h, i) => [s_h, sc.trajectories.housing_lo[i] ?? null])],
          upper: [...(initV != null ? [[0, initV]] : []), ...sc.steps_s.map((s_h, i) => [s_h, sc.trajectories.housing_hi[i] ?? null])],
        } : {}),
      };
    });
  }, [wfRes, wfSig]);

  // Risk & Horizon Heatmap
  const hm = state?.risk_heatmap || { rows: [], columns: [], cells: [] };
  const hmRows = useMemo(() => hm.rows.map((r) => r.label), [hm]);

  // Verification history & reliability
  const history = useMemo(() => state?.history || [], [state]);
  const verifiedFc = history[selHistIdx] || history[0] || null;
  const relBySig = state?.reliability?.by_signal || [];

  const summary = state?.summary || {
    what: online ? 'Preparing multi-horizon predictions' : 'Waiting for telemetry',
    why: online ? 'Statistical, physics thermal RC, and calibrated simulation predictors analyze live history as telemetry streams.' : 'Connect hardware or inspect historical rolling-origin forecast backtests below.',
    next: physical ? 'Collect continuous motor telemetry to unlock adaptive thermal and electrical horizons.' : 'Start a scenario in Scenario Studio.',
    limitations: [],
  };

  // Sync active warning incident and selected backtest session into per-mode shared analysis context (zero loops)
  useEffect(() => {
    const nextIncident = selectedWarning?.incident_id || null;
    // The shared session is the incident's own. A recording chosen for a backtest is shared only when the person picks it (see the selector), never
    // because it happens to be the first in the list.
    const nextSession = null;
    const nextFocus = selectedWarning?.label || activeFc?.label || null;
    if (!nextIncident && !nextSession) return;
    if (
      (nextIncident && ctx.incidentId !== nextIncident) ||
      (nextSession && ctx.sessionId !== nextSession)
    ) {
      setCtx({
        ...(nextIncident ? { incidentId: nextIncident } : {}),
        ...(nextSession ? { sessionId: nextSession } : {}),
        ...(nextFocus ? { focusLabel: nextFocus } : {}),
        sourcePage: 'predictions',
      });
    }
  }, [selectedWarning?.incident_id, selectedWarning?.label, activeFc?.label, btSid, ctx.incidentId, ctx.sessionId]); // eslint-disable-line react-hooks/exhaustive-deps

  const conclTone = STATE_TONE[overall.state] === 'warn'
    ? 'warn'
    : STATE_TONE[overall.state] === 'ok'
      ? 'ok'
      : STATE_TONE[overall.state] === 'off'
        ? 'neutral'
        : 'info';

  const lims = [...new Set([...(summary.limitations || []), ...(activeFc?.limitations || [])])];

  const whatIfPanel = (
    <>
      <div className="tq-pr3-whatif-controls" data-testid="pr3-whatif-controls">
        <label className="tq-pr3-field">
          <span><strong>Scenario</strong></span>
          <select className="tq-input" value={wfType} onChange={(e) => setWfType(e.target.value)} data-testid="pr3-wf-type">
            <option value="reduce_demand">Reduce speed / demand</option>
            <option value="increase_demand">Hypothetical demand increase</option>
            <option value="stop_cool">Stop & cool down</option>
            <option value="hypothetical_load">Hypothetical load current offset</option>
            <option value="custom">Operator custom scenario</option>
          </select>
        </label>
        <label className="tq-pr3-field">
          <span><strong>Target RPM</strong> (virtual, 0–3000)</span>
          <input type="number" className="tq-input" min={0} max={3000} step={50} value={wfRpm} disabled={wfType === 'stop_cool'} onChange={(e) => setWfRpm(e.target.value)} data-testid="pr3-wf-rpm" />
        </label>
        <label className="tq-pr3-field">
          <span><strong>Load offset (A)</strong></span>
          <input type="number" className="tq-input" min={-5} max={15} step={0.2} value={wfLoad} onChange={(e) => setWfLoad(e.target.value)} data-testid="pr3-wf-load" />
        </label>
        <label className="tq-pr3-field">
          <span><strong>Horizon</strong></span>
          <select className="tq-input" value={wfHorizon} onChange={(e) => setWfHorizon(e.target.value)} data-testid="pr3-wf-horizon">
            <option value={30}>30 s</option><option value={60}>60 s</option><option value={120}>120 s</option><option value={300}>5 min</option>
          </select>
        </label>
        <button type="button" className="tq-btn tq-primary" disabled={!online || wfBusy} onClick={runWhatIf} data-testid="pr3-wf-run">
          {wfBusy ? <Loader2 size={14} className="tq-spin" /> : <GitCompare size={14} />}
          Compare scenarios
        </button>
      </div>

      {wfRes && !wfRes.available && <p className="tq-muted tq-small">{wfRes.reason}</p>}
      {wfRes?.available && (
        <div data-testid="pr3-wf-result">
          <div className="tq-pr3-targets" role="group" aria-label="What-if plotted signal">
            {[['housing', 'Housing temp (°C)'], ['current', 'Current (A)'], ['rpm', 'Speed (rpm)'], ['power', 'Input power (W)']].map(([k, lbl]) => (
              <button key={k} type="button" aria-pressed={wfSig === k} onClick={() => setWfSig(k)}>{lbl}</button>
            ))}
          </div>
          <TimeSeriesChart
            title={`What-If Comparison: ${wfSig.toUpperCase()} over +${wfRes.horizon_s} s`}
            description="Hypothetical virtual rollouts from identical observed t₀ — never commands physical hardware"
            series={whatIfSeries}
            timeKind="relative"
            height={300}
            askCopilot={(sel) => cp?.ask({
              selection: { kind: 'what_if', label: `What-If ${wfType} (${wfSig})`, scenario_type: wfType, summary: sel?.measurements?.map((m) => `${m.series}: ${numFmt(m.value, 2)}`).join('; ') || `${wfRes.scenarios.length} scenarios compared` },
            }, 'Compare these hypothetical what-if operating scenarios and explain their limitations.')}
            filename={`torqva-whatif-${wfSig}-${mode.toLowerCase()}`}
          />
          <div className="tq-table-wrap" style={{ marginTop: 12 }} tabIndex={0} role="region" aria-label="What-if scenarios table (scrollable)">
            <table className="tq-table tq-small" data-testid="pr3-wf-table">
              <thead><tr><th scope="col">Scenario</th><th scope="col">Provenance</th><th scope="col" className="tq-th-num">Target RPM</th><th scope="col" className="tq-th-num">End temp</th><th scope="col" className="tq-th-num">ΔTemp vs base</th><th scope="col" className="tq-th-num">End current</th><th scope="col" className="tq-th-num">Energy (J)</th><th scope="col">Warnings</th></tr></thead>
              <tbody>
                {wfRes.scenarios.map((sc) => (
                  <tr key={sc.scenario_id}>
                    <th scope="row">{sc.label}</th>
                    <td><Pill tone={sc.comparison_eligible ? 'info' : 'wait'}>{sc.provenance}</Pill></td>
                    <td className="tq-num">{numFmt(sc.assumptions?.target_rpm, 0)} rpm</td>
                    <td className="tq-num">{sc.trajectories.housing.at(-1) != null ? `${numFmt(sc.trajectories.housing.at(-1), 2)} °C` : '—'}</td>
                    <td className="tq-num">{sc.predicted_differences?.delta_housing_c != null ? `${sc.predicted_differences.delta_housing_c >= 0 ? '+' : ''}${numFmt(sc.predicted_differences.delta_housing_c, 2)} °C` : '—'}</td>
                    <td className="tq-num">{numFmt(sc.trajectories.current.at(-1), 2)} A</td>
                    <td className="tq-num">{sc.predicted_energy_j != null ? `${numFmt(sc.predicted_energy_j, 0)} J` : '—'}</td>
                    <td>{sc.warnings.length ? sc.warnings.join('; ') : 'None'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      <ChartGuide
        title="How to read What-If comparisons"
        shows="Hypothetical trajectories launched from the identical current state under alternative virtual speed or load offsets."
        howToRead="Compare end temperature and ΔTemp against the baseline curve. Shaded intervals indicate model dispersion."
        reading={wfRes?.available ? `${wfRes.scenarios?.length || 0} scenarios compared over +${wfRes.horizon_s} s` : 'Run a comparison above to inspect hypothetical outcomes'}
        limitations="Passive hypothetical exploration only — never sends motor commands and is not verified recovery."
      />
    </>
  );

  const verificationGrid = (
    <div className="tq-pr3-grid2">
      <Card
        title="Predicted vs actual verification"
        sub="Immutable past forecasts matched chronologically against actual arrived observations"
        icon={CheckCircle2}
      >
        {!history.length ? (
          <Empty>No immutable forecasts recorded in this session yet.</Empty>
        ) : (
          <>
            <div className="tq-pr3-hist-bar">
              <select className="tq-input" aria-label="Select immutable forecast" value={selHistIdx} onChange={(e) => setSelHistIdx(Number(e.target.value))} data-testid="pr3-hist-select">
                {history.slice(0, 20).map((f, idx) => (
                  <option key={`${f.forecast_id}-${idx}`} value={idx}>
                    {f.forecast_id} · {f.signal} (+{f.horizon_s} s) · {title(f.verification_status)}
                  </option>
                ))}
              </select>
            </div>
            {verifiedFc && (
              <div data-testid="pr3-verify-detail">
                <div className="tq-pr3-meta-row" style={{ marginBottom: 8 }}>
                  <Pill tone={verifiedFc.verification_status === 'verified' ? 'ok' : verifiedFc.assumption_changed ? 'warn' : 'info'}>
                    {title(verifiedFc.verification_status)}
                  </Pill>
                  <Pill tone="off">{verifiedFc.method}</Pill>
                </div>
                {!verifiedFc.verified_rows?.length ? (
                  <p className="tq-small tq-muted">
                    {verifiedFc.assumption_changed
                      ? `Excluded from unchanged-operation scoring (${(verifiedFc.assumption_change_reasons || ['operating assumption changed']).join(', ')}); original forecast snapshot remains immutable.`
                      : 'Verification pending: target horizon timestamps have not elapsed yet.'}
                  </p>
                ) : (
                  <div className="tq-table-wrap" tabIndex={0} role="region" aria-label="Verified forecast rows (scrollable)">
                    <table className="tq-table tq-small">
                      <thead><tr><th scope="col">Horizon</th><th scope="col" className="tq-th-num">Predicted</th><th scope="col" className="tq-th-num">Observed</th><th scope="col" className="tq-th-num">Interval</th><th scope="col" className="tq-th-num">Abs error</th><th scope="col">Inside band</th></tr></thead>
                      <tbody>
                        {verifiedFc.verified_rows.map((r) => (
                          <tr key={r.horizon_s}>
                            <th scope="row">+{r.horizon_s} s</th>
                            <td className="tq-num">{numFmt(r.predicted, 2)} {verifiedFc.unit}</td>
                            <td className="tq-num">{numFmt(r.observed, 2)} {verifiedFc.unit}</td>
                            <td className="tq-num">[{numFmt(r.lo, 2)}–{numFmt(r.hi, 2)}]</td>
                            <td className="tq-num">{numFmt(r.abs_error, 3)}</td>
                            <td><Pill tone={r.covered ? 'ok' : 'warn'}>{r.covered ? 'Yes' : 'No'}</Pill></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </Card>

      <Card
        title="Forecast reliability by target"
        sub="Separate target-unit accuracy, bias, skill vs persistence & observed band coverage"
        icon={Activity}
        right={<TermHelp term="skill_score" label="Skill score" />}
      >
        {!relBySig.length ? (
          <Empty>Evaluating forecast accuracy as target horizons elapse against live telemetry.</Empty>
        ) : (
          <div className="tq-table-wrap" tabIndex={0} role="region" aria-label="Forecast reliability table (scrollable)">
            <table className="tq-table tq-small" data-testid="pr3-reliability">
              <thead><tr><th scope="col">Target</th><th scope="col" className="tq-th-num">Pts</th><th scope="col" className="tq-th-num">MAE</th><th scope="col" className="tq-th-num">RMSE</th><th scope="col" className="tq-th-num">Bias</th><th scope="col" className="tq-th-num">Skill vs Pers.</th><th scope="col" className="tq-th-num">Coverage</th></tr></thead>
              <tbody>
                {relBySig.map((r) => (
                  <tr key={r.signal}>
                    <th scope="row">{r.label}</th>
                    <td className="tq-num">{r.evaluated_points}</td>
                    <td className="tq-num">{numFmt(r.mae, 3)} {r.unit}</td>
                    <td className="tq-num">{numFmt(r.rmse, 3)}</td>
                    <td className="tq-num">{r.bias > 0 ? '+' : ''}{numFmt(r.bias, 3)}</td>
                    <td className="tq-num">{r.skill_vs_persistence != null ? numFmt(r.skill_vs_persistence, 2) : '—'}</td>
                    <td className="tq-num">{r.observed_coverage != null ? numFmt(r.observed_coverage, 2) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );

  const primaryForecastSection = (
    <>
      {/* Section D: Primary Trajectory Chart + Predictive Warnings */}
      <WorkspaceSection
        id="pr3-sec-primary"
        stepLabel="Primary Analysis"
        title="Future trajectory & predictive warnings"
        helpTerm="prediction_interval"
        summary="Observed history alongside forward trajectory bands and estimated threshold crossings."
      >
        <div className="tq-pr3-main">
          <Card
            title="Primary future trajectory & prediction band"
            sub="Solid = observed history · Dashed = central forecast · Shaded = uncertainty band · Gaps never zero-filled"
            icon={LineChart}
            right={activeFc?.available ? <ProvBadge kind="PREDICTED" /> : null}
          >
            <div className="tq-pr3-targets" role="group" aria-label="Target forecast signal">
              {targetOptions.map(([k, lbl]) => {
                const avail = forecasts[k]?.available;
                return (
                  <button
                    key={k}
                    type="button"
                    aria-pressed={target === k}
                    disabled={online && forecasts[k] && !avail}
                    onClick={() => setTarget(k)}
                    data-testid={`pr3-tgt-${k}`}
                  >
                    {lbl}
                  </button>
                );
              })}
            </div>

            <TimeSeriesChart
              title={activeFc ? `${activeFc.label} (+${activeFc.effective_horizon_s || horizon} s horizon)` : 'Forecast Trajectory'}
              description={activeFc?.available ? `${forecastAge > 10 ? `Forecast made ${Math.round(forecastAge)} s before the newest reading · ` : ''}${activeFc.method} · Assumes ${activeFc.operating_assumptions || 'current conditions held constant'}` : (activeFc?.limitations?.[0] || 'Collecting history for forecasting')}
              series={forecastChartSeries}
              events={warnEvents}
              height={240}
              timeKind={physical ? 'unix' : 'sim'}
              state={online && activeFc?.available ? 'ready' : 'unavailable'}
              stateMessage={!online ? 'Waiting for live telemetry to generate forward forecasts.' : (activeFc?.limitations?.[0] || 'Collecting minimum telemetry span.')}
              askCopilot={(sel) => cp?.ask({
                selection: {
                  kind: 'forecast_point',
                  forecast_id: activeFc?.forecast_id,
                  signal: activeFc?.label || target,
                  label: `${activeFc?.label || target} forecast at ${clock(sel?.time)}`,
                  summary: sel?.measurements?.map((m) => `${m.series}: ${numFmt(m.value, 2)} ${m.unit}`).join('; ') || 'Selected forecast window',
                  at: sel?.time,
                },
              }, `Explain this ${activeFc?.label?.toLowerCase() || target} forecast and its uncertainty band.`)}
              filename={`torqva-forecast-${target}-${mode.toLowerCase()}`}
            />

            <ChartGuide
              title="How to read this forecast chart"
              shows="Measured or simulated recent history (solid) joined to the forward forecast (dashed) and shaded uncertainty band."
              howToRead="Check whether the shaded upper/lower prediction band crosses the horizontal warning limit before the central line."
              reading={activeFc?.available ? (activeFc.threshold_check?.note || `${activeFc.label} now ${numFmt(activeFc.observed_now, 2)} ${activeFc.unit}`) : 'Waiting for enough telemetry history'}
              limitations={activeFc?.uncertainty_note || 'Assumes current operating conditions remain constant across the selected horizon.'}
              onExplain={cp ? () => cp.ask({
                selection: { kind: 'forecast_chart', signal: activeFc?.label || target, horizon },
              }, `Explain the ${activeFc?.label || target} forecast chart and prediction interval.`) : undefined}
            />

            {activeFc?.threshold_check && (
              <p className="tq-small tq-muted" style={{ marginTop: 10, marginBottom: 0 }}>
                <strong>Threshold assessment:</strong> {activeFc.threshold_check.note}
              </p>
            )}
            {physical && (target === 'vib_rms' || target === 'accel_variability' || target === 'sound_dbfs') && (
              <p className="tq-small tq-muted" style={{ marginTop: 6, marginBottom: 0 }} data-testid="pr3-sensor-note">
                {target === 'vib_rms'
                  ? '400 Hz ADXL345 FIFO dynamic vibration RMS (2–180 Hz). When the FIFO stream is inactive, accel_variability remains a separate coarse std-dev proxy and is never substituted for vib_rms.'
                  : target === 'accel_variability'
                    ? 'Coarse 5 Hz ADXL345 total acceleration std-dev proxy (includes gravity) — never substituted for 400 Hz FIFO vibration RMS.'
                    : 'INMP441 I2S relative acoustic level (uncalibrated dBFS, never calibrated dB SPL).'}
              </p>
            )}
            {lims.length > 0 && (
              <ul className="tq-list tq-small" style={{ marginTop: 6, marginBottom: 0 }} data-testid="pr3-limitations">
                {lims.slice(0, 2).map((l, i) => <li key={i}>{l}</li>)}
              </ul>
            )}
          </Card>

          <div className="dv2-col">
            <ScenarioExplorer mode={mode} online={online} horizon={horizon} />
            <Card
              title="Predictive warnings"
              sub="Projected threshold crossings within horizon"
              icon={ShieldAlert}
              right={<Pill tone={activeWarns.length ? 'warn' : 'ok'}>{activeWarns.length} active</Pill>}
            >
              {!warnings.length ? (
                <Empty>{online ? 'No threshold crossing predicted within the horizon.' : 'Unavailable while telemetry is offline.'}</Empty>
            ) : (
              <>
                <ul className="tq-pr3-warns" role="listbox" aria-label="Predictive warnings" data-testid="pr3-warnings">
                  {warnings.map((w) => (
                    <li key={w.id || w.signature}>
                      <button
                        type="button"
                        className={`tq-pr3-warn ${selectedWarning?.id === w.id ? 'is-selected' : ''}`}
                        onClick={() => { setSelWarn(w.id); if (w.signal) setTarget(w.signal); }}
                      >
                        <div className="tq-pr3-warn-top">
                          <strong>{w.label}</strong>
                          <Pill tone={WARN_TONE[w.state] || 'info'}>{title(w.state)}</Pill>
                        </div>
                        <span className="tq-small">{w.summary}</span>
                        <div className="tq-pr3-warn-foot tq-muted tq-small">
                          <span>{w.estimated_crossing_h_s != null ? `Est. +${w.estimated_crossing_h_s} s after the forecast` : 'No fixed ETA'}</span>
                          <span>·</span>
                          <span>Limit {w.applicable_threshold} {w.unit}</span>
                          {w.incident_id && <><span>·</span><span>{w.incident_id}</span></>}
                        </div>
                      </button>
                    </li>
                  ))}
                </ul>

                {selectedWarning && (
                  <div className="tq-pr3-cell-info" data-testid="pr3-warn-actions">
                    <div className="tq-pr3-head-actions">
                      {go && selectedWarning.anomaly_id && <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('diagnostics')}>View anomaly</button>}
                      {go && selectedWarning.incident_id && <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('workflow')}>Open {selectedWarning.incident_id}</button>}
                      {cp && (
                        <AskCopilot
                          incident={selectedWarning.incident_id}
                          selection={{ kind: 'predictive_warning', id: selectedWarning.id, signal: selectedWarning.label, summary: selectedWarning.summary }}
                          question={`Explain the predictive warning for ${selectedWarning.label.toLowerCase()} and its uncertainty.`}
                        />
                      )}
                    </div>
                  </div>
                )}
              </>
            )}
            </Card>
          </div>
        </div>
      </WorkspaceSection>
    </>
  );

  const heatmapSection = (
      <WorkspaceSection
        id="pr3-sec-heatmap"
        stepLabel="Risk Matrix"
        title="Predictive risk & horizon heatmap"
        summary="Proximity of each forecasted signal to its warning limit across time horizons."
      >
        <div data-testid="pr3-heatmap-wrap">
          <Heatmap
            title="Predictive risk & horizon heatmap (predicted / warning limit ratio)"
            description={hm.metric || "Ratio 1.00 = warning limit; '—' = unavailable (never normal). Click any cell to inspect."}
            rows={hmRows}
            columns={hm.columns}
            values={hm.cells}
            unit="× lim"
            domain={[0, 1.5]}
            scale={SCALES.viridis}
            state={hm.cells.length ? 'ready' : 'empty'}
            provenance="PREDICTED"
            onSelect={(cell) => setRiskCell(cell)}
            askCopilot={(cell) => cp?.ask({
              selection: { kind: 'risk_heatmap_cell', label: `${cell.row} @ ${cell.column}`, signal: cell.row, horizon: cell.column, ratio: cell.value, summary: `Predicted proximity ratio ${cell.value != null ? `${cell.value} × threshold` : 'unavailable'} at ${cell.column}` },
            }, `Explain predicted risk ratio for ${cell.row} at ${cell.column}.`)}
            filename={`torqva-risk-heatmap-${mode.toLowerCase()}`}
          />
          <ChartGuide
            title="How to read the risk heatmap"
            shows="Ratio of each predicted signal to its applicable warning threshold across future horizons."
            howToRead="Values at or above 1.00× indicate threshold crossing; dashes (—) mark unavailable signals and never imply normal operation."
            reading={state?.earliest_crossing_h_s != null ? `Earliest projected crossing at +${state.earliest_crossing_h_s} s after the forecast` : 'No threshold crossing projected in active horizon'}
            limitations="Normalized ratio only — inspect the trajectory chart above for physical units and prediction intervals."
          />
          {riskCell && (() => {
            const rMeta = hm.rows.find((r) => r.label === riskCell.row);
            return (
              <div className="tq-pr3-cell-info" data-testid="pr3-heat-detail">
                <span>Selected cell: <strong>{riskCell.row}</strong> at <strong>{riskCell.column}</strong> → <strong className="tq-num">{riskCell.value != null ? `${numFmt(riskCell.value, 2)} × limit` : 'unavailable (never treated as normal)'}</strong>{rMeta?.protection_note ? ` · ${rMeta.protection_note}` : ''}</span>
              </div>
            );
          })()}
        </div>
      </WorkspaceSection>
  );

  const passiveWhatIfSection = (
    <WorkspaceSection
      id="pr3-sec-whatif"
      stepLabel="Scenario Explorer"
      title="What-If Scenario Studio"
      summary="Explore hypothetical operating changes on future trajectories — completely passive, never sends motor commands."
    >
      <Card
        title="What-If Scenario Studio"
        sub="Explore hypothetical operating changes on future trajectories — completely passive, never sends motor commands"
        icon={Sliders}
        right={<ProvBadge kind="PREDICTED" />}
      >
        {whatIfPanel}
      </Card>
    </WorkspaceSection>
  );

  const advancedCalibrationAndBacktests = (
    <AdvancedDisclosure
      title="Calibration details, conformal bounds, verification & historical backtests"
      summary={`${history.length} stored forecast(s) · rolling-origin backtest`}
      testId="pr3-advanced-disclosure"
    >
      <div style={{ display: 'grid', gap: 16 }}>
        <Card
          title="Calibration readiness, conformal intervals & model provenance"
          sub={state?.model_meta?.architecture || 'Hybrid Statistical + Physics Thermal RC + Conformal/Empirical Uncertainty'}
          icon={Compass}
        >
          <div className="tq-small tq-muted" style={{ display: 'grid', gap: 6 }}>
            <div>
              <strong>Conformal interval sizing:</strong>{' '}
              Split-conformal quantile over held-out residuals q̂ = Quantile(|yᵢ − ŷᵢ|, 1 − α); prediction interval = [ŷ − q̂, ŷ + q̂]. Empirical noise-floor bounds apply in simulation; physical sessions remain heuristic until empirical residuals calibrate coverage.
            </div>
            {physical && (
              <div data-testid="pr3-calib-readiness">
                <strong>Physical calibration readiness:</strong>{' '}
                {state?.calibration_readiness?.physical_calibrated
                  ? 'Calibrated on verified physical sessions.'
                  : `Uncalibrated (${state?.calibration_readiness?.verified_physical_sessions ?? 0} verified physical sessions · 0–3000 RPM nominal envelope). `}
                {online
                  ? (state?.calibration_readiness?.thermal_coverage_note
                    || 'Physical forecast interval coverage remains uncalibrated (0.091 empirical thermal backtest ratio; bounds remain heuristic).')
                  : 'Physical forecast interval coverage remains uncalibrated (0.091 empirical thermal backtest ratio; bounds remain heuristic).'}
                {state?.calibration_readiness?.future_physical_learning_requirements?.length > 0 && (
                  <div style={{ marginTop: 4 }}>
                    Next calibration step: {state.calibration_readiness.future_physical_learning_requirements[0]}
                  </div>
                )}
              </div>
            )}
          </div>
          {activeFc && (
            <div className="tq-pr3-meta-row" style={{ marginTop: 8 }}>
              <Pill tone="info">Method: {activeFc.method}</Pill>
              <Pill tone="wait">Uncertainty: {title(activeFc.uncertainty_type || activeFc.uncertainty_status)}</Pill>
              {activeFc.model_version && <Pill tone="off">Model: {activeFc.model_version}</Pill>}
              {state?.model_meta?.model_version && <Pill tone="off">Pipeline: {state.model_meta.model_version}</Pill>}
            </div>
          )}
        </Card>

        {verificationGrid}

        <Card
          title="Historical rolling-origin forecast backtest"
          sub="Chronological out-of-sample evaluation on recorded sessions — respects provenance separation"
          icon={History}
        >
          <div className="tq-pr3-hist-bar">
            <select className="tq-input" aria-label="Choose recorded session for backtest" value={btSid} onChange={(e) => { setBtSid(e.target.value); if (e.target.value) setCtx({ sessionId: e.target.value, sourcePage: 'predictions' }); }} data-testid="pr3-bt-select">
              {!sessions.length && <option value="">No {mode.toLowerCase()} recordings found</option>}
              {sessions.map((s) => <option key={s.id} value={s.id}>{s.id} · {s.class?.toLowerCase().replaceAll('_', ' ')}</option>)}
            </select>
            <button type="button" className="tq-btn tq-primary" disabled={!btSid || btBusy} onClick={runBacktest} data-testid="pr3-bt-run">
              {btBusy ? <Loader2 size={14} className="tq-spin" /> : <FileSearch size={14} />}
              Run chronological backtest (+30 s)
            </button>
          </div>
          {btRes && (
            <div data-testid="pr3-bt-result">
              <div className="tq-pr3-meta-row" style={{ marginBottom: 8 }}>
                <Pill tone={btRes.classification?.class === 'VERIFIED_PHYSICAL' ? 'ok' : btRes.classification?.class === 'SIMULATION' ? 'sim' : 'warn'}>
                  {title(btRes.classification?.class)}
                </Pill>
                <Pill tone="info">{btRes.evaluated} origin checks</Pill>
              </div>
              <p className="tq-small" style={{ margin: '0 0 10px' }}>{btRes.summary?.what}</p>
              {btRes.by_signal?.length > 0 && (
                <div className="tq-table-wrap" tabIndex={0} role="region" aria-label="Backtest results table (scrollable)">
                  <table className="tq-table tq-small">
                    <thead><tr><th scope="col">Target</th><th scope="col" className="tq-th-num">Origins</th><th scope="col" className="tq-th-num">MAE</th><th scope="col" className="tq-th-num">Pers. MAE</th><th scope="col" className="tq-th-num">Skill</th><th scope="col" className="tq-th-num">Obs. Coverage</th></tr></thead>
                    <tbody>
                      {btRes.by_signal.map((b) => (
                        <tr key={b.signal}><th scope="row">{b.label}</th><td className="tq-num">{b.origins}</td><td className="tq-num">{numFmt(b.mae, 3)} {b.unit}</td><td className="tq-num">{numFmt(b.persistence_mae, 3)}</td><td className="tq-num">{numFmt(b.skill_vs_persistence, 2)}</td><td className="tq-num">{numFmt(b.observed_coverage, 2)}</td></tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </Card>
      </div>
    </AdvancedDisclosure>
  );

  // Investigate cause: carry the incident and the forecast's identity; Root Cause Analysis re-reads its own records.
  const goInvestigate = go ? () => {
    setCtx({ incidentId: ctx?.incidentId || null, focusLabel: activeWarns[0]?.label || ctx?.focusLabel || null, sourcePage: 'predictions' });
    go('tests');
  } : undefined;

  return (
    <>
      {!embedded && (
        <PageHead
          title="Failure Prediction"
          sub="See what may happen next if the current condition continues."
          right={(
            <div className="tq-pr3-head-actions">
              <ProvBadge kind="PREDICTED" />
              <button type="button" className="tq-btn tq-primary" onClick={() => generateNow(horizon)} disabled={busy === 'generate' || guided.isRunning} data-testid="pr3-generate">
                {busy === 'generate' || guided.isRunning ? <Loader2 size={14} className="tq-spin" /> : <LineChart size={14} />}
                {busy === 'generate' || guided.isRunning ? 'Predicting…' : 'Predict Risk'}
              </button>
              <button type="button" className="tq-btn" onClick={exportSnapshot} data-testid="pr3-export">
                <Download size={14} />Export JSON
              </button>
              {cp && <AskCopilot selection={{ kind: 'page', label: 'Failure Prediction overview', summary: summary.what, horizon }} label="Ask Copilot" testid="pr3-ask-page" />}
            </div>
          )}
        />
      )}

      <div className="tq-pr3 tq-dg dv2" data-testid="prediction-page" data-mode={mode}>
        <AnalysisStatusBar
          status={guided.status}
          durationMs={guided.durationMs}
          completedAt={guided.completedAt}
          source={physical ? 'Physical trend + RC thermal' : 'Simulation trend + conformal'}
          dataQuality={online ? `${state?.history_samples ?? 0} samples · +${horizon} s` : 'Offline'}
          contextLabel={ctx?.incidentId ? `Incident ${ctx.incidentId}` : (ctx?.anomalySignature ? `Anomaly ${ctx.anomalySignature}` : null)}
          error={guided.error}
          onCancel={guided.cancel}
          onAnalyzeAgain={() => generateNow(horizon)}
        />
        {/* Offline / Error / Stale alerts */}
        {physical && !online && (
          <AlertPanel
            tone="off"
            icon={WifiOff}
            title="WAITING FOR VALID PHYSICAL TELEMETRY"
            testid="layer-C2"
            action={go ? <button type="button" className="tq-btn" onClick={() => go('device')}>Open Hardware Manager</button> : null}
          >
            Live physical forecasting activates once the ESP32-S3 device sends fresh validated readings. No simulated forecasts or fabricated values are shown. Historical rolling-origin backtesting remains available below.
          </AlertPanel>
        )}

        {err && state && <AlertPanel tone="warn" title="Showing the last results received">The latest read failed ({String(err?.message || err)}). What is shown may be out of date and is not a current verification.</AlertPanel>}
        {err && !state && <ErrorBox title="Failure Prediction read error" error={err} />}
        {stale && <AlertPanel tone="warn" title="Backend telemetry stalled">Displaying cached forecast state; future observations cannot be verified until link recovers.</AlertPanel>}

        <Assessment tone={conclTone === 'crit' ? 'crit' : conclTone === 'warn' ? 'warn' : conclTone === 'ok' ? 'ok' : (overall.tone === 'off' ? 'off' : 'info')} state={overall.state} testid="pr3-conclusion" title={overall.label}>
          <span data-testid="pr3-what" hidden={summary.what === overall.label}>{summary.what}{summary.what === overall.label ? '' : ' '}</span><span data-testid="pr3-why">{summary.why ? `${summary.why[0].toUpperCase()}${summary.why.slice(1)}${/[.!?]$/.test(summary.why) ? '' : '.'}` : ''}</span>{' '}
          <span data-testid="pr3-rul-guard" className="tq-muted">Remaining useful life and failure date: unsupported without a degradation model (short-horizon estimate only).</span>
        </Assessment>

        {online && cross.old && (
          <AlertPanel tone="warn" title="This forecast is not current" testid="pr3-forecast-old">
            It was made {Math.round(forecastAge)} s before the newest reading.{cross.passed ? ' The predicted crossing time has already passed, so it says nothing about what comes next.' : ''} Choose Predict Risk for a new forecast.
          </AlertPanel>)}

        {/* Section C: Horizon Bar + KPI Strip */}
        <div className="tq-pr3-targets" role="group" aria-label="Forecast horizon selector">
          <span className="tq-muted tq-small" style={{ alignSelf: 'center', marginRight: 4, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            Horizon: <TermHelp term="forecast_horizon" />
          </span>
          {HORIZONS.map(([hVal, hLbl]) => {
            const unsupported = online && state?.max_supported_horizon_s > 0 && hVal > state.max_supported_horizon_s;
            return (
              <button
                key={hVal}
                type="button"
                aria-pressed={horizon === hVal}
                className={unsupported ? 'is-unsupported' : ''}
                onClick={() => { horizonRef.current = hVal; setHorizon(hVal); generateNow(hVal); }}
                data-testid={`pr3-h-${hVal}`}
                title={unsupported ? `Exceeds currently supported +${state.max_supported_horizon_s} s horizon` : `Evaluate +${hLbl} horizon`}
              >
                {hLbl}{unsupported ? ' (capped)' : ''}
              </button>
            );
          })}
          {online && state?.recommended_horizon_s > 0 && (
            <Pill tone="info">Recommended: +{state.recommended_horizon_s} s (max +{state.max_supported_horizon_s} s)</Pill>
          )}
          {busy === 'generate' && (
            <Pill tone="info" testid="pr3-updating">
              <Loader2 size={12} className="tq-spin" /> Updating +{horizon} s…
            </Pill>
          )}
        </div>

        <MeasureGrid cols={4} label="Predictive condition summary">
          <Measure testid="pr3-tile-state" label="Prediction status" value={overall.label} tone={STATE_TONE[overall.state] === 'warn' || STATE_TONE[overall.state] === 'crit' ? STATE_TONE[overall.state] : undefined}
            note={online ? `${state?.history_samples ?? 0} samples · ${state?.history_span_s ?? 0} s span` : 'Telemetry offline'} />
          <Measure testid="pr3-tile-warns" label="Forecast warnings" value={`${activeWarns.length} active`} tone={activeWarns.some((w) => w.severity === 'warn') ? 'warn' : undefined}
            note={activeWarns.length ? activeWarns[0].label : 'No threshold crossing within the horizon'} />
          <Measure testid="pr3-tile-cross" label="Earliest estimated crossing"
            value={cross.value ? cross.value : (online && state?.max_supported_horizon_s > 0 ? 'None in horizon' : 'Unavailable')}
            note={cross.old && cross.value ? cross.note : activeWarns[0]?.crossing_type === 'UNCERTAINTY_BAND_CROSSING' ? 'Upper or lower uncertainty band' : 'Threshold crossing estimate, not a failure date'} />
          <Measure testid="pr3-tile-ready" label="Forecast reliability" value={activeFc ? title(activeFc.readiness) : (online ? 'Collecting data' : 'Unavailable')}
            note={online ? `${state?.reliability?.verified_count || 0} verified forecasts · remaining useful life unsupported` : 'Read-only historical backtest active'} />
        </MeasureGrid>

        {simTabSection ? (
          <>
            <Tabs
              label="Failure Prediction workspaces"
              idBase="tq-pr3"
              value={simTab}
              onChange={setSimTab}
              tabs={[
                { key: 'forecast', label: 'Forecast & Uncertainty', icon: LineChart },
                { key: 'whatif', label: 'Speed-reduction candidates (A / B / C)', icon: Sliders },
              ]}
            />
            <div role="tabpanel" id="tq-pr3-forecast-panel" aria-labelledby="tq-pr3-forecast" className={`tq-pr3-tabpanel ${simTab !== 'forecast' ? 'is-tab-hidden' : ''}`.trim()}>
              {primaryForecastSection}
            </div>
            <div role="tabpanel" id="tq-pr3-whatif-panel" aria-labelledby="tq-pr3-whatif" className={`tq-pr3-tabpanel ${simTab !== 'whatif' ? 'is-tab-hidden' : ''}`.trim()}>
              {simTabSection}
            </div>
          </>
        ) : (
          <>
            {primaryForecastSection}
          </>
        )}

        {go && (
          <GuidedNextStep
            eyebrow={guided.status === 'completed' ? 'Analysis completed' : (activeWarns.length > 0 ? 'Predictive warning ready' : 'Next step')}
            tone={activeWarns.length > 0 ? 'warn' : (online ? 'info' : 'neutral')}
            title="Continue to Root Cause Analysis"
            why={activeWarns.length > 0
              ? `${activeWarns.length} predictive warning(s) (${activeWarns[0].label}) and forecast uncertainty results are ready to investigate competing causes.`
              : (online
                ? 'Carry current trends, horizon checks, and sensor context into Root Cause Analysis to compare candidate explanations.'
                : 'Live forecasting is offline. Inspect historical backtests below or open Root Cause Analysis independently.')}
            continueLabel="Continue to Root Cause Analysis"
            continueTestId="pr3-investigate"
            onContinue={goInvestigate}
            prevLabel="Anomaly Detection"
            onPrev={() => go('diagnostics')}
            onAnalyzeAgain={() => generateNow(horizon)}
            analyzeAgainDisabled={busy === 'generate' || guided.isRunning}
          />
        )}

        <EngineeringSection sub="Risk heatmap, forecast comparison, prediction intervals and calibration, backtesting, and model readiness.">
          {banner}
          {heatmapSection}
          {passiveWhatIfSection}
          {advancedCalibrationAndBacktests}
        {physical && <AcousticLevelsNote mode={mode} context="prediction" />}
        <EdgeEvidence mode={mode} variant="trend" />

          {!simTabSection && extraSection}
        </EngineeringSection>
      </div>
    </>
  );
}
