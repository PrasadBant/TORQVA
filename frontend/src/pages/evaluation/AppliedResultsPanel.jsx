// Applied intelligence results (Phase 2): baseline versus candidate on simulator episodes, read from a results JSON the backend serves
// (schema torqva.p2.applied.results/1). SIMULATION only. Every proportion shows k/n and its interval; there is deliberately no composite score.
import React from 'react';
import { FlaskConical, GitCompare } from 'lucide-react';
import { AlertPanel, Card, Empty, Pill, ProvBadge, fmt, title } from '../../components/components.jsx';

export const APPLIED_LABEL = 'SIMULATION — not physical validation';

const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const ci = (c) => (Array.isArray(c) && c.length === 2 ? `${fmt(c[0], 2)}–${fmt(c[1], 2)}` : (c && num(c.lo) !== null ? `${fmt(c.lo, 2)}–${fmt(c.hi, 2)}` : null));

/** One metric cell: value with k/n and interval, or "not computed" with the reason. Never blank, never 0 for a missing value. */
export function MetricCell({ m }) {
  if (!m || (num(m.value) === null && m.k === undefined)) return <span className="tq-muted">not computed{m && m.reason ? ` (${m.reason})` : ''}</span>;
  const v = num(m.value);
  return (
    <span className="tq-num" data-testid="metric-cell">
      {v === null ? 'undefined' : fmt(v, m.digits ?? 3)}
      {m.k !== undefined && m.n !== undefined ? ` (${m.k}/${m.n})` : (m.n !== undefined ? ` (n=${m.n})` : '')}
      {ci(m.ci95) ? ` [${ci(m.ci95)}]` : ''}
      {m.unit ? ` ${m.unit}` : ''}
    </span>
  );
}

function ArmsTable({ b }) {
  const arms = b.arms || [];
  const keys = [];
  arms.forEach((a) => (a.metrics || []).forEach((m) => { if (!keys.find((k) => k.key === m.key)) keys.push({ key: m.key, label: m.label || title(m.key), lower: m.lower_is_better }); }));
  if (!arms.length || !keys.length) return <Empty>No arm results in this file.</Empty>;
  return (
    <div className="tq-table-wrap">
      <table className="tq-table" data-testid={`arms-${b.id}`}>
        <caption className="tq-sr">{b.title}: baseline versus candidate</caption>
        <thead>
          <tr><th scope="col">Metric</th>{arms.map((a) => (
            <th key={a.name} scope="col">{a.name} <Pill tone={a.role === 'baseline' ? 'off' : 'info'}>{a.role === 'candidate' ? 'experimental, not promoted' : a.role}</Pill>
              <div className="tq-small tq-muted">{[a.version && `version ${a.version}`, a.fitted_on && `fitted on ${a.fitted_on}`].filter(Boolean).join(' · ')}</div></th>))}</tr>
        </thead>
        <tbody>
          {keys.map((k) => (
            <tr key={k.key}>
              <th scope="row">{k.label}{k.lower === true ? ' (lower is better)' : k.lower === false ? ' (higher is better)' : ''}</th>
              {arms.map((a) => <td key={a.name}><MetricCell m={(a.metrics || []).find((m) => m.key === k.key)} /></td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function PerFault({ b }) {
  const rows = b.per_fault || [];
  if (!rows.length) return null;
  const cols = Object.keys(rows[0]).filter((k) => k !== 'fault');
  return (
    <div className="tq-table-wrap" data-testid={`perfault-${b.id}`}>
      <table className="tq-table">
        <caption className="tq-sr">{b.title}: per fault</caption>
        <thead><tr><th scope="col">Fault</th>{cols.map((c) => <th key={c} scope="col">{title(c)}</th>)}</tr></thead>
        <tbody>{rows.map((r) => <tr key={r.fault}><th scope="row">{title(r.fault)}</th>{cols.map((c) => <td key={c} className="tq-num">{typeof r[c] === 'object' && r[c] ? <MetricCell m={r[c]} /> : (num(r[c]) !== null ? fmt(r[c], 3) : String(r[c] ?? 'not computed'))}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

function Confusion({ b }) {
  const c = b.confusion;
  if (!c || !Array.isArray(c.matrix)) return null;
  // A square matrix gives `labels`; a rectangular one (truth rows against decided / abstain / not decided / missed columns) gives row_labels and col_labels.
  const rows = c.row_labels || c.labels || [];
  const cols = c.col_labels || c.labels || [];
  return (
    <div className="tq-table-wrap" data-testid={`confusion-${b.id}`}>
      <table className="tq-table">
        <caption className="tq-sr">{b.title}: confusion matrix, rows are the truth</caption>
        <thead><tr><th scope="col">truth \ decided</th>{cols.map((l) => <th key={l} scope="col">{title(l)}</th>)}</tr></thead>
        <tbody>{c.matrix.map((row, i) => <tr key={rows[i]}><th scope="row">{title(rows[i])}</th>{row.map((v, j) => <td key={j} className="tq-num">{v}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

function Latency({ b }) {
  const l = b.latency;
  if (!l) return null;
  return (
    <dl className="tq-sx-kv" aria-label="Detection latency" data-testid={`latency-${b.id}`}>
      <div><dt>Latency median</dt><dd><MetricCell m={{ value: l.median, n: l.n, unit: l.unit || 's' }} /></dd></div>
      <div><dt>Latency p90</dt><dd><MetricCell m={{ value: l.p90, n: l.n, unit: l.unit || 's' }} /></dd></div>
    </dl>
  );
}

function Calibration({ b }) {
  const c = b.calibration;
  if (!c) return null;
  return (
    <div data-testid={`calibration-${b.id}`}>
      <p className="tq-small">Expected calibration error: <MetricCell m={{ value: c.ece, n: c.n, digits: 3 }} /> — {c.what || 'top-label confidence against observed accuracy'}</p>
      {Array.isArray(c.bins) && c.bins.length > 0 && (
        <div className="tq-table-wrap"><table className="tq-table">
          <caption className="tq-sr">Reliability table</caption>
          <thead><tr><th scope="col">Confidence bin</th><th scope="col">n</th><th scope="col">Mean confidence</th><th scope="col">Observed accuracy</th></tr></thead>
          <tbody>{c.bins.map((r, i) => <tr key={i}><th scope="row">{fmt(r.lo, 1)}–{fmt(r.hi, 1)}</th><td className="tq-num">{r.n}</td><td className="tq-num">{num(r.confidence) === null ? '—' : fmt(r.confidence, 3)}</td><td className="tq-num">{num(r.accuracy) === null ? '—' : fmt(r.accuracy, 3)}</td></tr>)}</tbody>
        </table></div>
      )}
    </div>
  );
}

export function AppliedResultsPanel({ data, error = null }) {
  if (error) return <Empty>The applied results could not be loaded.</Empty>;
  if (!data) return <Empty>No applied-intelligence results file is available yet.</Empty>;
  const prov = data.provenance || {};
  const models = data.models || [];
  const inf = data.inference_latency;
  return (
    <div className="tq-p8-stack" data-testid="applied-results">
      <AlertPanel tone="info" icon={FlaskConical} title={APPLIED_LABEL} testid="applied-banner">
        These numbers come from simulated bench_12v episodes scored against the simulator&apos;s own ground truth. They say nothing about the physical rig.
        There is no composite score; every proportion shows its counts and interval.
      </AlertPanel>
      <Card title="Provenance and versions" icon={GitCompare} right={<ProvBadge kind="SIMULATED" />} testid="applied-provenance">
        <dl className="tq-sx-kv">
          <div><dt>Dataset / episode manifests</dt><dd>{(prov.manifests || []).map((m) => <div key={m.name}><code>{m.name}</code> n={m.n_episodes} sha256 <code>{String(m.sha256 || '').slice(0, 16)}</code></div>)}{!(prov.manifests || []).length && 'not recorded'}</dd></div>
          <div><dt>Suite</dt><dd>{prov.suite || 'not recorded'}</dd></div>
          <div><dt>Engine</dt><dd>{prov.engine || 'not recorded'}</dd></div>
          <div><dt>Role</dt><dd>{prov.role || 'not recorded'}</dd></div>
        </dl>
        {models.length > 0 && (
          <div className="tq-table-wrap" data-testid="applied-models"><table className="tq-table">
            <caption className="tq-sr">Model versions</caption>
            <thead><tr><th scope="col">Model</th><th scope="col">Version</th><th scope="col">Fitted on</th></tr></thead>
            <tbody>{models.map((m) => <tr key={m.name}><th scope="row">{m.name}</th><td>{m.version ?? 'not recorded'}</td><td>{m.fitted_on ?? 'not recorded'}</td></tr>)}</tbody>
          </table></div>
        )}
        <p className="tq-small" data-testid="applied-inference-latency">
          Inference latency: {inf && num(inf.median_ms) !== null ? `median ${fmt(inf.median_ms, 2)} ms, p90 ${fmt(inf.p90_ms, 2)} ms (n=${inf.n}; ${inf.where || 'where measured not recorded'})` : 'not yet measured'}
        </p>
      </Card>
      {(data.benchmarks || []).map((b) => (
        <Card key={b.id} title={b.title} id={`applied-${b.id}`} right={<ProvBadge kind="SIMULATED" />} sub={b.question} testid={`applied-card-${b.id}`}>
          <ArmsTable b={b} />
          <PerFault b={b} />
          <Confusion b={b} />
          <Latency b={b} />
          <Calibration b={b} />
          {(b.limitations || []).length > 0 && <ul className="tq-small" data-testid={`limits-${b.id}`}>{b.limitations.map((l) => <li key={l}>{l}</li>)}</ul>}
        </Card>
      ))}
      {!(data.benchmarks || []).length && <Empty>The file has no benchmark blocks.</Empty>}
    </div>
  );
}
