// Page 3, upper workspace: "what happens if we continue, slow down or stop".
// It reuses the backend what-if engine (POST /prediction/what-if), which rolls every scenario out from one shared starting state.
// A preview only: nothing here calls a motor command, and there is no button that applies a scenario.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Loader2, RefreshCw } from 'lucide-react';
import { api } from '../../shared/api.js';
import { Pill } from '../../components/components.jsx';
import { TimeSeriesChart } from '../../shared/viz/charts.jsx';
import { Panel } from '../../shared/v2/blocks.jsx';

export const SCENARIOS = [
  { key: 'continue_current', short: 'Continue', long: 'Continue as now' },
  { key: 'reduce_demand', short: 'Reduce speed', long: 'Reduce speed' },
  { key: 'stop_cool', short: 'Stop', long: 'Stop the drive' },
];
const SIGNALS = [['housing', 'Housing temperature', '°C', 1], ['current', 'Current', 'A', 2], ['rpm', 'Speed', 'rpm', 0]];
const COLOR = { continue_current: 'var(--tq-viz-1)', reduce_demand: 'var(--tq-viz-2)', stop_cool: 'var(--tq-ok)' };

const finite = (v) => typeof v === 'number' && Number.isFinite(v);
const num = (v, d = 1) => (finite(v) ? v.toFixed(d) : null);
const signed = (v, d = 1) => (finite(v) ? `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(d)}` : null);

/**
 * Everything the panel says about one scenario, derived only from the engine's response. A missing number stays missing:
 * the sentence never invents an end value, a difference or a failure time.
 */
export function scenarioView(res, key) {
  const sc = res?.available ? (res.scenarios || []).find((s) => s.scenario_type === key) : null;
  if (!sc) return null;
  const last = (arr) => (Array.isArray(arr) && arr.length ? arr[arr.length - 1] : null);
  const base = (res.scenarios || []).find((s) => s.scenario_type === 'continue_current');
  const endT = last(sc.trajectories?.housing);
  const lo = last(sc.trajectories?.housing_lo);
  const hi = last(sc.trajectories?.housing_hi);
  const endI = last(sc.trajectories?.current);
  const endRpm = last(sc.trajectories?.rpm);
  const dT = sc.predicted_differences?.delta_housing_c;
  const eligible = !!sc.comparison_eligible;
  const horizon = res.horizon_s;
  const parts = [];
  if (finite(endT)) {
    let s = `After ${horizon} s the housing is predicted at ${num(endT)} °C`;
    if (finite(lo) && finite(hi)) s += ` (between ${num(lo)} and ${num(hi)} °C)`;
    parts.push(s + '.');
    if (key !== 'continue_current' && finite(dT) && base) parts.push(`That is ${signed(dT, 1)} °C compared with continuing.`);
  } else {
    parts.push('No housing temperature is available to predict from, so no temperature outcome is shown.');
  }
  if (finite(endRpm) && key !== 'continue_current') parts.push(`Speed settles near ${num(endRpm, 0)} rpm.`);
  return {
    sc, key, eligible, endT, lo, hi, endI, endRpm, dT,
    warnings: Array.isArray(sc.warnings) ? sc.warnings : [],
    energyJ: sc.predicted_energy_j,
    targetRpm: sc.assumptions?.target_rpm,
    sentence: parts.join(' '),
    assumption: sc.hypothetical_operating_change?.explicit_assumptions
      || (finite(sc.assumptions?.target_rpm) ? `Target ${num(sc.assumptions.target_rpm, 0)} rpm held for ${horizon} s from the current state.` : null),
    // A "reduce speed" preview whose target is above the current speed is not a reduction. It is shown, but said plainly.
    notReduction: key === 'reduce_demand' && finite(sc.assumptions?.target_rpm) && finite(res.initial_state?.rpm) && sc.assumptions.target_rpm > res.initial_state.rpm + 1,
    uncertainty: sc.uncertainty?.note || null,
    uncertaintyStatus: sc.uncertainty?.status || null,
    limits: sc.limitations || [],
    provenance: sc.provenance,
    applicability: sc.model_applicability?.reason || sc.applicability || null,
  };
}

export default function ScenarioExplorer({ mode, online, horizon = 60 }) {
  const [sel, setSel] = useState('reduce_demand');
  const [sig, setSig] = useState('housing');
  const [rpm, setRpm] = useState('');
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [ranAt, setRanAt] = useState(null);
  const seq = useRef(0);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const h = Math.max(10, Math.min(300, Number(horizon) || 60));
  const run = useCallback(async () => {
    const my = ++seq.current;
    setBusy(true);
    try {
      const r = await api.predWhatIf(mode, {
        scenario_type: 'reduce_demand',
        target_rpm: rpm === '' || !Number.isFinite(Number(rpm)) ? null : Number(rpm),
        load_delta_a: 0,
        horizon_s: h,
      });
      if (!mounted.current || my !== seq.current) return;
      setRes(r); setErr(null); setRanAt(Date.now());
    } catch (e) {
      if (mounted.current && my === seq.current) setErr(e);
    } finally {
      if (mounted.current && my === seq.current) setBusy(false);
    }
  }, [mode, h, rpm]);

  // One request when the page goes online, and one more whenever the horizon or the mode changes. Not on every telemetry tick:
  // the starting state is the moment of the request, and the panel says when that was.
  const first = useRef(true);
  useEffect(() => {
    seq.current += 1;
    setRes(null); setErr(null); setRanAt(null);
    first.current = true;
  }, [mode]);
  useEffect(() => {
    if (!online) return undefined;
    const id = setTimeout(run, first.current ? 0 : 400);
    first.current = false;
    return () => clearTimeout(id);
  }, [online, h, rpm, mode]); // eslint-disable-line react-hooks/exhaustive-deps

  const views = useMemo(() => Object.fromEntries(SCENARIOS.map((s) => [s.key, scenarioView(res, s.key)])), [res]);
  const cur = views[sel];
  const sigMeta = SIGNALS.find((s) => s[0] === sig) || SIGNALS[0];

  const series = useMemo(() => {
    if (!res?.available) return [];
    const init = res.initial_state?.[sig];
    return SCENARIOS.map((s) => views[s.key]).filter(Boolean).map((v) => {
      const picked = v.key === sel;
      const traj = v.sc.trajectories || {};
      const withInit = (arr) => [...(finite(init) ? [[0, init]] : []), ...v.sc.steps_s.map((t, i) => [t, arr?.[i] ?? null])];
      const band = picked && sig === 'housing' && traj.housing_lo?.length;
      return {
        id: v.sc.scenario_id,
        label: SCENARIOS.find((x) => x.key === v.key).long,
        unit: sigMeta[2],
        source: v.provenance,
        color: COLOR[v.key],
        dashed: !picked,
        data: withInit(traj[sig]),
        ...(band ? { lower: withInit(traj.housing_lo), upper: withInit(traj.housing_hi) } : {}),
      };
    });
  }, [res, views, sel, sig, sigMeta]);

  const stateLine = !online
    ? 'Waiting for live telemetry. A preview needs the current state as its starting point.'
    : err ? `The preview could not be calculated (${String(err?.message || err)}).`
      : res && !res.available ? (res.reason || 'The prediction engine has no scenarios for this state.')
        : null;

  return (
    <Panel
      testid="pr3-scenarios"
      title="What happens next"
      sub="Compare three futures from the same starting point. This is a preview: nothing is sent to the motor."
      right={(
        <span className="dv2-inline">
          <Pill tone="info">Preview only · no motor command</Pill>
          <button type="button" className="tq-btn tq-btn-sm" onClick={run} disabled={!online || busy} data-testid="pr3-sc-refresh">
            {busy ? <Loader2 size={14} className="tq-spin" aria-hidden="true" /> : <RefreshCw size={14} aria-hidden="true" />} Recalculate
          </button>
        </span>
      )}
    >
      <div className="tq-pr3-targets" role="group" aria-label="Scenario to preview" data-testid="pr3-sc-pick">
        {SCENARIOS.map((s) => (
          <button key={s.key} type="button" aria-pressed={sel === s.key} onClick={() => setSel(s.key)} data-testid={`pr3-sc-${s.key}`}>{s.long}</button>
        ))}
        <label className="dv2-inline" style={{ marginLeft: 'auto' }}>
          <span className="tq-small tq-muted">Reduced speed (rpm)</span>
          <input type="number" className="tq-input" style={{ width: 96 }} min={0} max={3000} step={50} value={rpm} placeholder="auto"
            aria-label="Reduced speed in rpm for the preview. Leave empty to use 70 percent of the current speed."
            onChange={(e) => setRpm(e.target.value)} data-testid="pr3-sc-rpm" />
        </label>
      </div>

      {stateLine && <p className="tq-muted tq-small" role="status" data-testid="pr3-sc-state">{stateLine}</p>}

      {res?.available && (
        <div className="dv2-scenario" data-testid="pr3-sc-result">
          <div className="tq-pr3-targets" role="group" aria-label="Plotted signal">
            {SIGNALS.map(([k, lbl]) => <button key={k} type="button" aria-pressed={sig === k} onClick={() => setSig(k)}>{lbl}</button>)}
          </div>
          <TimeSeriesChart
            title={`${sigMeta[1]} over the next ${res.horizon_s} s`}
            description="Three predicted futures from the same starting state. The selected one is solid, with its uncertainty band for temperature."
            series={series}
            timeKind="relative"
            height={280}
            filename={`torqva-scenarios-${sig}-${String(mode).toLowerCase()}`}
          />
          {cur ? (
            <div className="dv2-scenario-read" data-testid="pr3-sc-read" aria-live="polite">
              <h4>{SCENARIOS.find((s) => s.key === sel).long}</h4>
              {cur.notReduction && <p className="tq-small" role="alert" data-testid="pr3-sc-notreduction"><strong>This target is above the current speed, so it is not a reduction.</strong> Enter a lower speed to preview slowing down.</p>}
              <p data-testid="pr3-sc-sentence">{cur.sentence}</p>
              <dl className="dv2-dl">
                <div><dt>Predicted housing</dt><dd className="tq-num" data-testid="pr3-sc-end">{finite(cur.endT) ? `${num(cur.endT)} °C` : 'Not available'}</dd></div>
                <div><dt>Compared with continuing</dt><dd className="tq-num">{sel === 'continue_current' ? 'Reference' : finite(cur.dT) ? `${signed(cur.dT, 1)} °C` : 'Not available'}</dd></div>
                <div><dt>Predicted current</dt><dd className="tq-num">{finite(cur.endI) ? `${num(cur.endI, 2)} A` : 'Not available'}</dd></div>
                <div><dt>Energy over the period</dt><dd className="tq-num">{finite(cur.energyJ) ? `${num(cur.energyJ, 0)} J` : 'Not available'}</dd></div>
              </dl>
              <p className="tq-small" data-testid="pr3-sc-warn">
                <strong>Limits:</strong> {cur.warnings.length ? cur.warnings.join(' ') : 'No warning limit is predicted to be crossed in this period.'}
              </p>
              <p className="tq-small tq-muted" data-testid="pr3-sc-assume"><strong>Assumptions:</strong> {cur.assumption || 'Not stated by the engine.'}</p>
              <p className="tq-small tq-muted" data-testid="pr3-sc-uncertainty"><strong>Uncertainty:</strong> {cur.uncertainty || 'Not stated by the engine.'}{cur.uncertaintyStatus ? ` (${String(cur.uncertaintyStatus).toLowerCase().replaceAll('_', ' ')})` : ''}</p>
              <p className="tq-small" data-testid="pr3-sc-basis">
                <Pill tone={cur.eligible ? 'info' : 'wait'}>{cur.eligible ? 'Model-based estimate' : 'Illustrative only'}</Pill>{' '}
                {cur.eligible ? (cur.applicability || cur.provenance) : `${cur.applicability || 'No validated model exists for this scenario on this motor.'} Do not use it to choose a correction.`}
              </p>
            </div>
          ) : (
            <p className="tq-muted tq-small" data-testid="pr3-sc-missing">The engine returned no result for this scenario, so none is shown.</p>
          )}
          {ranAt && <p className="tq-small tq-muted" data-testid="pr3-sc-when">Starting state read at {new Date(ranAt).toLocaleTimeString()}. Recalculate to start from the current state.</p>}
        </div>
      )}
    </Panel>
  );
}
