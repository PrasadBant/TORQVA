// Engineering Lab additions (Simulation Engine V2): the physics the engine integrates, parameter sweeps, synthetic datasets and evaluation jobs.
// Everything here is SIMULATED. Evaluation numbers are simulation performance, never physical validation; a metric the backend did not report reads
// "not computed" and is never filled in.
//
// Job specs (POST /simulation/jobs {kind, spec}). The backend has not frozen them, so the forms build a small `spec` object and show it as editable JSON:
//   sweep      { scenario_id, parameter, start, stop, steps, seeds }      one scenario run at `steps` values of `parameter` (e.g. load_torque_nm)
//   dataset    { name, scenario_ids: [..], seeds, base_seed }              labelled synthetic windows; ground truth goes to separate label columns
//   evaluation { name, scenario_ids: [..], seeds, base_seed }              detector / predictor / recovery metrics over the scenarios
// A job is rendered generically (status, progress, key/value result, known metric blocks), so a changed result shape degrades to key/value text.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Atom, Cpu, Database, Gauge, ListChecks, Play, XCircle } from 'lucide-react';
import { Card, Empty, Pill, ProvBadge, Disclosure, DataTable, canControl, fmt, title } from '../../components/components.jsx';
import { api } from '../../shared/api.js';
import { downloadBlob } from '../../shared/download.js';
import { canCall, SimError, finite } from './simUi.jsx';
import { PROVENANCE, PROVENANCE_HELP, normalizeEngine, splitScenarios } from './engineModel.js';

export const NOT_PHYSICAL = 'Simulation performance — not physical validation';

/** Loads the engine descriptor once; its failure stays in the component that asked (never the page's polling state). */
export function useEngine() {
  const [state, setState] = useState({ engine: null, error: null, loading: canCall() });
  useEffect(() => {
    if (!canCall()) return undefined;
    let live = true;
    api.simEngine().then((r) => { if (live) setState({ engine: normalizeEngine(r), error: null, loading: false }); })
      .catch((e) => { if (live) setState({ engine: null, error: e, loading: false }); });
    return () => { live = false; };
  }, []);
  return state;
}

const cell = (v) => (finite(v) ? fmt(v, Math.abs(v) >= 1000 ? 0 : Math.abs(v) >= 1 ? 3 : 5) : v === null || v === undefined || v === '' ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v));

/** Motor and environment parameters with the provenance label each one carries. */
const PROV_WORD = { REPO_DEFAULT: 'REPOSITORY DEFAULT', FIRMWARE_DERIVED: 'FROM FIRMWARE' };
const provWord = (p) => PROV_WORD[p] || p;

export function ParameterTable({ parameters = [] }) {
  const [q, setQ] = useState('');
  const [prov, setProv] = useState('');
  if (!parameters.length) return <Empty>The backend reported no parameters.</Empty>;
  const kinds = [...new Set(parameters.map((p) => p.provenance).filter(Boolean))];
  const needle = q.trim().toLowerCase();
  const shown = parameters.filter((p) => (!prov || p.provenance === prov) && (!needle || `${p.name} ${p.description || p.note || p.source || ''}`.toLowerCase().includes(needle)));
  return (
    <div data-testid="param-table">
      <div className="tq-sx-filter">
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter by name or meaning" aria-label="Filter parameters" />
        <select value={prov} onChange={(e) => setProv(e.target.value)} aria-label="Filter by provenance">
          <option value="">All provenance</option>{kinds.map((k) => <option key={k} value={k}>{provWord(k)}</option>)}</select>
        <span className="tq-small tq-muted" role="status">{shown.length} of {parameters.length} parameters</span>
      </div>
      <DataTable caption="Engine parameters and where each value comes from" empty="No parameter matches this filter." rows={shown} rowKey={(p) => p.name} stack
        columns={[
          { key: 'name', label: 'Parameter', render: (p) => <code>{p.name}</code> },
          { key: 'value', label: 'Value', align: 'num', render: (p) => `${cell(p.value)}${p.unit ? ` ${p.unit}` : ''}` },
          { key: 'provenance', label: 'Provenance', render: (p) => (p.provenance ? <Pill tone={PROVENANCE[p.provenance] || 'off'} title={`${p.provenance}: ${PROVENANCE_HELP[p.provenance] || ''}`}>{provWord(p.provenance)}</Pill> : '—') },
          { key: 'note', label: 'Meaning', render: (p) => p.description || p.note || p.source || '' },
        ]} />
      <ul className="tq-small tq-muted tq-mt">{Object.entries(PROVENANCE_HELP).map(([k, v]) => <li key={k}><strong>{provWord(k)}</strong>: {v}</li>)}</ul>
    </div>
  );
}

function PhysicsPanel() {
  const { engine, error, loading } = useEngine();
  return (
    <Card title="Physics" id="lab-physics-h" icon={Atom} testid="lab-physics" right={<ProvBadge kind="SIMULATED" />} sub="The equations the 12 V bench engine integrates, and where each parameter comes from">
      {loading && <Empty loading>Loading the engine description…</Empty>}
      {error && <SimError error={error} what="Reading the engine" />}
      {engine && (
        <>
          {engine.equations.length > 0 ? (
            <div data-testid="lab-equations">
              {engine.equations.map((q, i) => <div key={i} className="tq-mt">{q.name && <h4 className="tq-small">{q.name}</h4>}<pre className="tq-sx-pre">{q.text}</pre>{q.note && <p className="tq-small tq-muted">{q.note}</p>}</div>)}
            </div>) : <p className="tq-small tq-muted">The backend sent no equation text.</p>}
          <Disclosure summary="Parameters" meta={`${engine.parameters.length} values with their source`} testid="lab-parameters">
            <ParameterTable parameters={engine.parameters} />
          </Disclosure>
          <p className="tq-small tq-muted tq-mt">No value is a manufacturer specification.{engine.calibrated_to_physical_rig === false ? ' The engine is not calibrated to the physical rig.' : ''}</p>
        </>)}
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------------------- jobs

const RUNNING = /^(RUNNING|QUEUED|PENDING|STARTING|CANCELLING)$/;
/** One job as the page uses it. progress is 0..1 (a backend value above 1 is a percentage). */
export function jobOf(j) {
  const status = String(j?.status || j?.state || 'UNKNOWN').toUpperCase();
  let p = finite(j?.progress) ? j.progress : finite(j?.progress?.fraction) ? j.progress.fraction : null;
  if (p !== null && p > 1) p /= 100;
  return { ...j, id: j?.id || j?.job_id, kind: j?.kind || j?.type || '', status, progress: p, running: RUNNING.test(status), message: j?.message || j?.stage || '' };
}

// Metric names and the places a backend might put them. A name that is nowhere in the result reads "not computed".
const METRICS = [
  ['precision', 'Precision', ['precision'], 3], ['recall', 'Recall', ['recall', 'sensitivity'], 3], ['f1', 'F1', ['f1', 'f1_score'], 3],
  ['fpr', 'False-positive rate', ['fpr', 'false_positive_rate'], 3], ['fnr', 'False-negative rate', ['fnr', 'false_negative_rate'], 3],
  ['latency', 'Detection latency', ['detection_latency_s', 'detection_latency', 'latency_s', 'median_detection_latency_s'], 1, 's'],
  ['mae', 'Forecast MAE', ['forecast_mae', 'mae'], 3], ['rmse', 'Forecast RMSE', ['forecast_rmse', 'rmse'], 3], ['cov', 'Forecast interval coverage', ['forecast_coverage', 'coverage', 'interval_coverage'], 3],
  ['rec', 'Recovery effectiveness', ['recovery_effectiveness', 'recovery_rate'], 3],
];
const lookup = (r, names) => {
  const places = [r, r?.metrics, r?.summary, r?.detection, r?.forecast, r?.recovery, r?.evaluation, r?.scores].filter((x) => x && typeof x === 'object');
  for (const o of places) for (const n of names) { const v = o[n]; if (finite(v)) return v; if (v && typeof v === 'object' && finite(v.value)) return v.value; }
  return null;
};
export const metricRows = (result) => METRICS.map(([key, label, names, digits, unit]) => ({ key, label, value: lookup(result, names), digits, unit }));

/** Confusion matrix from {labels, matrix}, {classes, matrix}, an array of arrays, or {true: {pred: n}}. */
export function confusionOf(result) {
  const c = result?.confusion_matrix || result?.confusion || result?.metrics?.confusion_matrix;
  if (!c) return null;
  if (Array.isArray(c) && Array.isArray(c[0])) return { labels: c.map((_, i) => String(i)), rows: c };
  if (Array.isArray(c?.matrix)) return { labels: c.labels || c.classes || c.matrix.map((_, i) => String(i)), rows: c.matrix };
  if (typeof c === 'object') {
    const trueL = Object.keys(c); const predL = [...new Set(trueL.flatMap((k) => (c[k] && typeof c[k] === 'object' ? Object.keys(c[k]) : [])))];
    if (predL.length) return { labels: predL, rowLabels: trueL, rows: trueL.map((t) => predL.map((p) => c[t]?.[p] ?? 0)) };
  }
  return null;
}
const perClass = (result) => result?.n_per_class || result?.class_counts || result?.support || result?.metrics?.n_per_class || null;

/** The evaluation result: metric blocks (or "not computed"), n per class, the confusion matrix, and anything else the backend sent as key/value. */
export function ResultView({ result }) {
  if (!result || typeof result !== 'object') return <p className="tq-small tq-muted">No result.</p>;
  if (result.schema === 'torqva.sim.sweep/1') return <SweepView result={result} />;
  if (result.results && typeof result.results === 'object' && !Array.isArray(result.results)) return <EvaluationView result={result} />;
  const rows = metricRows(result);
  const conf = confusionOf(result);
  const n = perClass(result);
  const known = new Set(['metrics', 'summary', 'confusion_matrix', 'confusion', 'n_per_class', 'class_counts', 'support', 'detection', 'forecast', 'recovery', 'evaluation', 'scores']);
  const rest = Object.entries(result).filter(([k, v]) => !known.has(k) && (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean'));
  return (
    <div data-testid="job-result">
      <p className="tq-callout info" role="note" data-testid="not-physical"><strong>{NOT_PHYSICAL}.</strong> These numbers describe the simulator&apos;s own data. They say nothing about the physical rig.</p>
      <dl className="tq-sx-kv" aria-label="Evaluation metrics" data-testid="eval-metrics">
        {rows.map((m) => <div key={m.key}><dt>{m.label}</dt><dd className="tq-num" data-testid={`metric-${m.key}`}>{m.value === null ? <span className="tq-metric-na">not computed</span> : `${fmt(m.value, m.digits)}${m.unit ? ` ${m.unit}` : ''}`}</dd></div>)}
      </dl>
      <h4 className="tq-mt tq-small">Samples per class (n)</h4>
      {n && typeof n === 'object' && Object.keys(n).length
        ? <ul className="tq-small" data-testid="eval-n">{Object.entries(n).map(([k, v]) => <li key={k}>{title(k)}: <span className="tq-num">{cell(v)}</span></li>)}</ul>
        : <p className="tq-small tq-muted" data-testid="eval-n">n per class: not reported. Read the metrics above with that in mind.</p>}
      <h4 className="tq-mt tq-small">Confusion matrix</h4>
      {conf ? (
        <div className="tq-table-wrap" data-testid="eval-confusion"><table className="tq-table"><caption className="tq-sr">Confusion matrix, rows are the true class</caption>
          <thead><tr><th scope="col">true \ predicted</th>{conf.labels.map((l) => <th key={l} scope="col">{title(l)}</th>)}</tr></thead>
          <tbody>{conf.rows.map((r, i) => <tr key={i}><th scope="row">{title((conf.rowLabels || conf.labels)[i])}</th>{r.map((v, j) => <td key={j} className="tq-num">{cell(v)}</td>)}</tr>)}</tbody></table></div>)
        : <p className="tq-small tq-muted" data-testid="eval-confusion">not computed</p>}
      {rest.length > 0 && <dl className="tq-sx-kv tq-mt" aria-label="Other result values">{rest.map(([k, v]) => <div key={k}><dt>{title(k)}</dt><dd className="tq-num">{cell(v)}</dd></div>)}</dl>}
      <Disclosure summary="Raw result" meta="exactly what the backend sent"><pre className="tq-sx-pre">{JSON.stringify(result, null, 2)}</pre></Disclosure>
    </div>
  );
}


const num = (v, d = 3) => (finite(v) ? fmt(v, d) : null);
const NA = () => <span className="tq-metric-na">not computed</span>;
const show = (v, d = 3, unit = '') => (finite(v) ? `${fmt(v, d)}${unit ? ` ${unit}` : ''}` : <NA />);

/** One evaluation mode of analysis/sim_evaluation.py: window and event detection, latency, classification, forecast and recovery, exactly as computed. */
function EvaluationMode({ name, r }) {
  const w = r.window_level || {}; const ev = r.event_level || {}; const lat = r.detection_latency_s || {}; const cls = r.classification || {}; const rec = r.recovery || {};
  const conf = cls.confusion && Array.isArray(cls.confusion.matrix) ? cls.confusion : null;
  const groups = r.forecast?.groups?.all || {};
  const signals = Object.entries(groups).filter(([, v]) => v && typeof v === 'object' && v.model);
  return (
    <div className="tq-mt" data-testid={`eval-mode-${name}`}>
      <h4 className="tq-small">{name === 'as_deployed' ? 'As deployed (research-baseline models, unchanged)' : name === 'engine_fitted' ? 'Engine-fitted (same models, fitted on the train split)' : title(name)}</h4>
      <dl className="tq-sx-kv" aria-label={`Evaluation metrics, ${name}`} data-testid="eval-metrics">
        <div><dt>Precision (window)</dt><dd className="tq-num" data-testid="metric-precision">{show(w.precision)}</dd></div>
        <div><dt>Recall (window)</dt><dd className="tq-num" data-testid="metric-recall">{show(w.recall)}</dd></div>
        <div><dt>F1 (window)</dt><dd className="tq-num" data-testid="metric-f1">{show(w.f1)}</dd></div>
        <div><dt>False-positive rate</dt><dd className="tq-num" data-testid="metric-fpr">{show(w.fpr)}</dd></div>
        <div><dt>False-negative rate</dt><dd className="tq-num" data-testid="metric-fnr">{show(w.fnr)}</dd></div>
        <div><dt>Event recall</dt><dd className="tq-num">{finite(ev.event_recall) ? `${fmt(ev.event_recall, 3)} (${ev.detected} of ${ev.events})` : <NA />}</dd></div>
        <div><dt>False-alarm episodes / healthy h</dt><dd className="tq-num">{show(ev.false_alarm_episodes_per_healthy_hour, 1)}</dd></div>
        <div><dt>Detection latency (median)</dt><dd className="tq-num" data-testid="metric-latency">{finite(lat.median) ? `${fmt(lat.median, 1)} s (n=${lat.n})` : <NA />}</dd></div>
        <div><dt>Accuracy when confident</dt><dd className="tq-num">{finite(cls.accuracy_when_confident) ? `${fmt(cls.accuracy_when_confident, 3)} (${cls.confident_decisions} decisions)` : <NA />}</dd></div>
        <div><dt>Abstention rate</dt><dd className="tq-num">{show(cls.abstention_rate)}</dd></div>
        <div><dt>Recovery effectiveness</dt><dd className="tq-num" data-testid="metric-rec">{finite(rec.fraction_returned) ? `${fmt(rec.fraction_returned, 3)} (${rec.returned_to_normal} of ${rec.eligible_runs})` : <NA />}</dd></div>
        <div><dt>Scored windows</dt><dd className="tq-num">{cell(w.scored_windows)}</dd></div>
      </dl>
      <h5 className="tq-mt tq-small">Experiments per class (n)</h5>
      {r.n_experiments_by_class ? <ul className="tq-small" data-testid="eval-n">{Object.entries(r.n_experiments_by_class).map(([k, v]) => <li key={k}>{title(k)}: <span className="tq-num">{cell(v)}</span></li>)}</ul>
        : <p className="tq-small tq-muted" data-testid="eval-n">n per class: not reported.</p>}
      <h5 className="tq-mt tq-small">Fault classification (single-hypothesis events, rows are the truth)</h5>
      {conf ? (
        <div className="tq-table-wrap" data-testid="eval-confusion"><table className="tq-table"><caption className="tq-sr">Confusion matrix, {name}</caption>
          <thead><tr><th scope="col">true \ decided</th>{conf.columns.map((l) => <th key={l} scope="col">{title(l)}</th>)}</tr></thead>
          <tbody>{conf.matrix.map((row, i) => <tr key={i}><th scope="row">{title(conf.truth[i])}</th>{row.map((v, j) => <td key={j} className="tq-num">{cell(v)}</td>)}</tr>)}</tbody></table></div>)
        : <p className="tq-small tq-muted" data-testid="eval-confusion">not computed</p>}
      <h5 className="tq-mt tq-small">Forecast ({r.forecast?.forecaster || 'forecaster not reported'})</h5>
      {signals.length ? (
        <div className="tq-table-wrap"><table className="tq-table"><caption className="tq-sr">Forecast error by signal, {name}</caption>
          <thead><tr><th scope="col">Signal</th><th scope="col">MAE</th><th scope="col">RMSE</th><th scope="col">Interval coverage</th><th scope="col">Persistence MAE</th></tr></thead>
          <tbody>{signals.map(([k, v]) => <tr key={k}><th scope="row">{title(k)}</th><td className="tq-num">{show(v.model.mae)}</td><td className="tq-num">{show(v.model.rmse)}</td><td className="tq-num">{show(v.model.coverage)}</td><td className="tq-num">{show(v.persistence?.mae)}</td></tr>)}</tbody></table></div>)
        : <p className="tq-small tq-muted">not computed</p>}
    </div>
  );
}

function EvaluationView({ result }) {
  return (
    <div data-testid="job-result">
      <p className="tq-callout info" role="note" data-testid="not-physical"><strong>{result.label || NOT_PHYSICAL}.</strong> These numbers describe the simulator&apos;s own data (dataset <code>{result.dataset_id}</code>). They say nothing about the physical rig.</p>
      {Object.entries(result.results).map(([m, r]) => (r && typeof r === 'object' ? <EvaluationMode key={m} name={m} r={r} /> : null))}
      <Disclosure summary="Raw result" meta="exactly what the backend sent"><pre className="tq-sx-pre">{JSON.stringify(result, null, 2)}</pre></Disclosure>
    </div>
  );
}

function SweepView({ result }) {
  const metrics = Array.isArray(result.metrics) ? result.metrics : [];
  return (
    <div data-testid="job-result">
      <p className="tq-callout info" role="note" data-testid="not-physical"><strong>{NOT_PHYSICAL}.</strong> Steady-state means over {Array.isArray(result.seeds) ? result.seeds.length : '?'} seed(s). {result.note}</p>
      <div className="tq-table-wrap" data-testid="sweep-table"><table className="tq-table"><caption className="tq-sr">Parameter sweep of {result.parameter}</caption>
        <thead><tr><th scope="col">{result.parameter}</th>{metrics.map((m) => <th key={m} scope="col">{title(m)}</th>)}</tr></thead>
        <tbody>{(result.results || []).map((row, i) => <tr key={i}><th scope="row" className="tq-num">{cell(row.value)}</th>
          {metrics.map((m) => { const v = row.metrics?.[m]; return <td key={m} className="tq-num">{v && finite(v.mean) ? `${fmt(v.mean, 3)} ± ${fmt(v.std ?? 0, 3)}` : <NA />}</td>; })}</tr>)}</tbody></table></div>
      {result.cancelled && <p className="tq-small tq-muted">The sweep was cancelled; only the completed points are shown.</p>}
    </div>
  );
}

// Paths into the scenario schema that the backend's run_sweep sets per point (simulation/experiments.py `_set_path`).
const SWEEP_PARAMS = [['initial.load_torque_nm', 'Load torque (N·m)'], ['initial.supply_v', 'Supply voltage (V)'], ['initial.ambient_c', 'Ambient (°C)'],
  ['initial.noise_scale', 'Noise scale (×)'], ['faults[0].severity', 'Severity of the first fault'], ['stages[0].rpm', 'Speed of the first stage (rpm)']];
const linspace = (a, b, n) => (n <= 1 ? [a] : Array.from({ length: n }, (_, i) => Number((a + ((b - a) * i) / (n - 1)).toPrecision(6))));
const KIND_LABEL = { sweep: 'Parameter sweep', dataset: 'Dataset', evaluation: 'Evaluation' };

function JobForm({ ctl, scenarios, datasets = [], onStarted }) {
  const [kind, setKind] = useState('sweep');
  const [f, setF] = useState({ scenario_id: '', seeds: 2, base_seed: 1, parameter: 'initial.load_torque_nm', start: 0, stop: 0.03, steps: 4, duration_s: 120,
    n_experiments: 24, dataset_id: '', mode: 'both' });
  const [manual, setManual] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const set = (k, v) => { setF((x) => ({ ...x, [k]: v })); setManual(null); };
  const all = [...scenarios.templates, ...scenarios.saved];
  // Backend shapes: sweep = run_sweep(spec) in simulation/experiments.py; dataset = DatasetSpec in simulation/datasets.py (every other field keeps its
  // default: speed and load ranges, all fault classes, splits by experiment); evaluation = run_evaluation(spec) in analysis/sim_evaluation.py.
  const spec = useMemo(() => {
    const n = (v) => Number(v);
    const seeds = Array.from({ length: Math.max(1, n(f.seeds) || 1) }, (_, i) => n(f.base_seed) + i);
    if (kind === 'sweep') return { base: f.scenario_id || (all[0]?.id ?? ''), parameter: f.parameter, values: linspace(n(f.start), n(f.stop), Math.max(1, n(f.steps) || 1)), seeds, duration_s: n(f.duration_s) };
    if (kind === 'dataset') return { n_experiments: n(f.n_experiments), duration_s: n(f.duration_s), base_seed: n(f.base_seed) };
    return f.dataset_id ? { dataset_id: f.dataset_id, mode: f.mode } : { dataset: { n_experiments: n(f.n_experiments), duration_s: n(f.duration_s), base_seed: n(f.base_seed) }, mode: f.mode };
  }, [kind, f, all]);                                                                 // eslint-disable-line react-hooks/exhaustive-deps
  const text = manual ?? JSON.stringify(spec, null, 2);
  let parsed = null; let parseErr = null;
  try { parsed = JSON.parse(text); } catch { parseErr = 'The spec is not valid JSON.'; }
  const problem = parseErr || (kind === 'sweep' && !parsed?.base ? 'Choose a scenario to sweep.' : null);
  const start = async () => {
    setBusy(true); setErr(null);
    try { const r = await api.simJobStart(kind, parsed); onStarted?.(r); } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  return (
    <form className="tq-form" aria-label="New simulation job" onSubmit={(e) => { e.preventDefault(); if (!problem) start(); }}>
      <div className="tq-sx-grid">
        <label>Job
          <select aria-label="Job kind" value={kind} onChange={(e) => { setKind(e.target.value); setManual(null); }} disabled={!ctl}>
            {Object.entries(KIND_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        {kind === 'sweep' ? (
          <>
            <label>Scenario
              <select aria-label="Sweep scenario" value={f.scenario_id} onChange={(e) => set('scenario_id', e.target.value)} disabled={!ctl}>
                <option value="">choose</option>{all.map((x) => <option key={x.id} value={x.id}>{x.name || x.id}</option>)}</select></label>
            <label>Swept parameter
              <select aria-label="Swept parameter" value={f.parameter} onChange={(e) => set('parameter', e.target.value)} disabled={!ctl}>{SWEEP_PARAMS.map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
            <label>From<input type="number" step="any" aria-label="Sweep from" value={f.start} onChange={(e) => set('start', e.target.value)} disabled={!ctl} /></label>
            <label>To<input type="number" step="any" aria-label="Sweep to" value={f.stop} onChange={(e) => set('stop', e.target.value)} disabled={!ctl} /></label>
            <label>Points<input type="number" min="2" step="1" aria-label="Sweep points" value={f.steps} onChange={(e) => set('steps', e.target.value)} disabled={!ctl} /></label>
            <label>Seeds<input type="number" min="1" step="1" aria-label="Seeds per point" value={f.seeds} onChange={(e) => set('seeds', e.target.value)} disabled={!ctl} /></label>
          </>) : kind === 'evaluation' ? (
          <>
            <label>Dataset
              <select aria-label="Evaluation dataset" value={f.dataset_id} onChange={(e) => set('dataset_id', e.target.value)} disabled={!ctl}>
                <option value="">generate a new one</option>{datasets.map((x) => <option key={x.id} value={x.id}>{x.id}</option>)}</select></label>
            <label>Models
              <select aria-label="Evaluation mode" value={f.mode} onChange={(e) => set('mode', e.target.value)} disabled={!ctl}>
                <option value="both">both (comparison)</option><option value="as_deployed">as deployed</option><option value="engine_fitted">engine-fitted</option></select></label>
          </>) : null}
        {(kind === 'dataset' || (kind === 'evaluation' && !f.dataset_id)) && (
          <label>Experiments<input type="number" min="1" max="5000" step="1" aria-label="Number of experiments" value={f.n_experiments} onChange={(e) => set('n_experiments', e.target.value)} disabled={!ctl} /></label>)}
        {(kind !== 'evaluation' || !f.dataset_id) && (
          <label>Duration (s)<input type="number" min="60" step="1" aria-label="Experiment duration" value={f.duration_s} onChange={(e) => set('duration_s', e.target.value)} disabled={!ctl} /></label>)}
        {(kind !== 'evaluation' || !f.dataset_id) && (
          <label>First seed<input type="number" min="0" step="1" aria-label="First seed" value={f.base_seed} onChange={(e) => set('base_seed', e.target.value)} disabled={!ctl} /></label>)}
      </div>
      {kind !== 'sweep' && <p className="tq-small tq-muted">Datasets split train / validation / test by experiment (seed and scenario), never by row. Labels are stored apart from the telemetry.</p>}
      <Disclosure summary="Spec sent to the backend" meta="editable JSON" testid="job-spec">
        <textarea aria-label="Job spec JSON" rows={7} className="tq-sx-pre" style={{ width: '100%' }} value={text} onChange={(e) => setManual(e.target.value)} disabled={!ctl} />
        {manual !== null && <button type="button" className="tq-btn tq-btn-sm" onClick={() => setManual(null)}>Reset from the form</button>}
      </Disclosure>
      {problem && ctl && <p className="tq-small tq-muted">{problem}</p>}
      <div><button type="submit" className="tq-btn tq-primary" disabled={!ctl || busy || !!problem} data-testid="job-start"><Play size={14} aria-hidden="true" /> Start {KIND_LABEL[kind].toLowerCase()}</button></div>
      <SimError error={err} what="Starting a job" />
    </form>
  );
}

function JobsList({ jobs, ctl, onCancel, onOpen, openId }) {
  if (!jobs.length) return <Empty>No jobs yet. Start a sweep, a dataset or an evaluation.</Empty>;
  return (
    <ul className="tq-list" aria-label="Simulation jobs" data-testid="jobs-list">
      {jobs.map((j) => (
        <li key={j.id} className="tq-sx-stage" data-testid={`job-${j.id}`}>
          <header>
            <span><strong>{KIND_LABEL[j.kind] || title(j.kind) || 'Job'}</strong> <code>{j.id}</code></span>
            <span className="tq-sx-actions">
              <Pill tone={j.status === 'DONE' || j.status === 'COMPLETED' || j.status === 'SUCCEEDED' ? 'ok' : j.running ? 'info' : /FAIL|ERROR/.test(j.status) ? 'crit' : 'off'}>{j.status.toLowerCase()}</Pill>
              {j.running && <button type="button" className="tq-btn tq-btn-sm" onClick={() => onCancel(j.id)} disabled={!ctl} aria-label={`Cancel job ${j.id}`}><XCircle size={13} aria-hidden="true" /> Cancel</button>}
              {j.result && <button type="button" className="tq-btn tq-btn-sm" onClick={() => onOpen(openId === j.id ? null : j.id)} aria-expanded={openId === j.id}>{openId === j.id ? 'Hide result' : 'Show result'}</button>}
            </span>
          </header>
          {(j.running || j.progress !== null) && (
            <div role="progressbar" aria-label={`Job ${j.id} progress`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={j.progress === null ? undefined : Math.round(j.progress * 100)} className="tq-sx-progress">
              <span style={{ width: `${j.progress === null ? (j.running ? 5 : 0) : Math.round(j.progress * 100)}%` }} /></div>)}
          <p className="tq-small tq-muted">{j.progress !== null ? `${Math.round(j.progress * 100)} %` : j.running ? 'progress not reported' : ''}{j.message ? ` · ${j.message}` : ''}{j.error ? ` · ${typeof j.error === 'string' ? j.error : JSON.stringify(j.error)}` : ''}</p>
          {openId === j.id && j.result && <ResultView result={j.result} />}
        </li>))}
    </ul>
  );
}

function DatasetList({ datasets, onExport, ctl }) {
  if (!datasets.length) return <Empty>No datasets yet. A dataset job produces one.</Empty>;
  return (
    <DataTable caption="Generated synthetic datasets" rows={datasets} rowKey={(x) => x.id} testid="datasets" stack
      columns={[
        { key: 'id', label: 'Dataset', render: (x) => <><strong>{x.name || x.id}</strong> <code>{x.id}</code></> },
        { key: 'rows', label: 'Rows', align: 'num', render: (x) => cell(x.rows ?? x.n_rows ?? x.windows) },
        { key: 'origin', label: 'Origin', render: (x) => `${x.provenance || 'SIMULATED'}${x.engine_version ? ` · engine ${x.engine_version}` : ''}` },
        { key: 'created', label: 'Created', render: (x) => x.created || x.created_at || '—' },
        { key: 'export', label: 'Export', render: (x) => <span className="tq-sx-actions">{['csv', 'json', 'zip'].map((f2) => <button key={f2} type="button" className="tq-btn tq-btn-sm" onClick={() => onExport(x.id, f2)} aria-label={`Export ${x.id} as ${f2.toUpperCase()}`}><Database size={12} aria-hidden="true" /> {f2.toUpperCase()}</button>)}</span> },
      ]} />
  );
}

/** Physics, jobs, datasets and evaluation results, inside the Lab. */
export function EngineeringLab({ role }) {
  const ctl = canControl(role);
  const [scenarios, setScenarios] = useState({ templates: [], saved: [] });
  const [jobs, setJobs] = useState([]);
  const [datasets, setDatasets] = useState([]);
  const [open, setOpen] = useState(null);
  const [err, setErr] = useState(null);
  const [listErr, setListErr] = useState(null);           // a failed list read: cleared by the next good one (a cancel or export error is not)
  const alive = useRef(true);
  const results = useRef({});
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);   // StrictMode mounts twice: set it again on every mount

  const loadJobs = useCallback(async () => {
    if (!canCall()) return;
    try {
      const r = await api.simJobs();
      const list = (Array.isArray(r) ? r : r?.jobs || []).map(jobOf);
      // GET /simulation/jobs omits results (they can be large): a finished job's result is fetched once from GET /simulation/jobs/{id}.
      await Promise.all(list.filter((j) => !j.running && !j.result && /DONE|COMPLETED/.test(j.status)).map(async (j) => {
        if (results.current[j.id] === undefined) {
          try { const one = await api.simJob(j.id); results.current[j.id] = jobOf(one?.job || one).result ?? null; } catch { results.current[j.id] = null; }
        }
      }));
      if (alive.current) { setListErr(null); setJobs(list.map((j) => (j.result || !results.current[j.id] ? j : { ...j, result: results.current[j.id] }))); }
    }
    catch (e) { if (alive.current && e?.status !== 404) setListErr(e); }
  }, []);
  const loadDatasets = useCallback(async () => {
    if (!canCall()) return;
    try { const r = await api.simDatasets(); if (alive.current) setDatasets(Array.isArray(r) ? r : r?.datasets || []); } catch { /* the list stays empty */ }
  }, []);
  useEffect(() => {
    if (!canCall()) return;
    api.simScenarios().then((r) => { if (alive.current) setScenarios(splitScenarios(r)); }).catch(() => { /* the form lists no scenarios */ });
    loadJobs(); loadDatasets();
  }, [loadJobs, loadDatasets]);
  // Poll only while a job is running, and only while this page is open.
  const anyRunning = jobs.some((j) => j.running);
  useEffect(() => {
    if (!anyRunning) return undefined;
    const id = setInterval(() => { if (typeof document === 'undefined' || !document.hidden) { loadJobs(); loadDatasets(); } }, 2000);
    return () => clearInterval(id);
  }, [anyRunning, loadJobs, loadDatasets]);

  const cancel = async (id) => { setErr(null); try { await api.simJobCancel(id); } catch (e) { setErr(e); } loadJobs(); };
  const exportDs = async (id, format) => {
    setErr(null);
    try { downloadBlob(`${id}.${format}`, await api.simDatasetExport(id, format)); } catch (e) { setErr(e); }
  };
  const evals = jobs.filter((j) => j.kind === 'evaluation' && j.result);

  return (
    <section className="tq-stack" aria-label="Simulation engineering" data-testid="engineering-lab">
      <p className="tq-scn-simnote" role="note"><Cpu size={15} aria-hidden="true" /><span><strong>SIMULATED.</strong> {NOT_PHYSICAL}. Sweeps, datasets and evaluations run on the engine only; nothing reaches hardware.</span></p>
      <PhysicsPanel />
      <Card title="New job" id="lab-job-h" icon={ListChecks} right={<ProvBadge kind="SIMULATED" />} sub="Parameter sweep, synthetic dataset or evaluation, run in the background">
        {!ctl && <p className="tq-callout info" role="note">Your role ({role}) can view jobs and datasets but not start or cancel them.</p>}
        <JobForm ctl={ctl} scenarios={scenarios} datasets={datasets} onStarted={() => { loadJobs(); }} />
      </Card>
      <Card title="Jobs" id="lab-jobs-h" icon={Gauge} right={<ProvBadge kind="SIMULATED" />} sub={anyRunning ? 'Updating while a job runs' : 'Nothing is running'}>
        <SimError error={err || listErr} what="Managing jobs" />
        <JobsList jobs={jobs} ctl={ctl} onCancel={cancel} onOpen={setOpen} openId={open} />
      </Card>
      <Card title="Datasets" id="lab-datasets-h" icon={Database} right={<ProvBadge kind="SIMULATED" />} sub="Synthetic, labelled, stored apart from physical recordings">
        <DatasetList datasets={datasets} onExport={exportDs} ctl={ctl} />
      </Card>
      {evals.length > 0 && (
        <Card title="Evaluation results" id="lab-eval-h" icon={ListChecks} right={<ProvBadge kind="SIMULATED" />} sub={NOT_PHYSICAL} testid="lab-eval-results">
          {evals.slice(-3).reverse().map((j) => <div key={j.id} className="tq-mt"><h4 className="tq-small">{j.id}</h4><ResultView result={j.result} /></div>)}
        </Card>)}
    </section>
  );
}
