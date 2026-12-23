// The catalogue of sources; for the chosen one, its quality in detail and where every derived row came from.
import React, { useMemo, useState } from 'react';
import { api } from '../../shared/api.js';
import { AlertPanel, DataTable, Empty, ErrorBox, MetricList, Pill, SourceTag, pct } from '../../components/components.jsx';
import { Panel } from '../../shared/v2/blocks.jsx';
import { useLoad } from '../edge_ai/hooks.js';
import { QUALITY_TONE, ago, bytes, int } from './format.js';

const KIND = { recording: 'Recording', synthetic: 'Synthetic dataset', evaluation: 'Evaluation' };
const MODE = { PHYSICAL: 'PHYSICAL', SIMULATION: 'SIMULATED' };
const PAGE = 50;

export function SourcesTab({ revision, selected, onSelect }) {
  const { data, error } = useLoad(() => api.dataSources(), [revision]);
  const [mode, setMode] = useState('all');
  const [quality, setQuality] = useState('all');
  const [text, setText] = useState('');
  const [shown, setShown] = useState(PAGE);
  const rows = useMemo(() => (data?.sources || []).filter((s) => (mode === 'all' || s.mode === mode) && (quality === 'all' || (quality === 'EXCLUDED' ? s.excluded : s.quality?.status === quality))
    && s.source_id.toLowerCase().includes(text.trim().toLowerCase())).sort((a, b) => (b.started_at || b.updated) - (a.started_at || a.updated)), [data, mode, quality, text]);
  if (error) return <ErrorBox error={error} />;
  if (!data) return <Empty loading>Loading the sources…</Empty>;
  return (
    <div className="dv2-col">
      {selected && <SourceDetail key={`${selected}:${revision}`} id={selected} onClose={() => onSelect(null)} />}
      <Panel title="Sources" sub={`${int(rows.length)} of ${int(data.sources.length)}`} right={(
        <div className="data-filters">
          <label>Mode<select value={mode} onChange={(e) => setMode(e.target.value)}><option value="all">All</option><option value="PHYSICAL">Physical</option><option value="SIMULATION">Simulation</option></select></label>
          <label>Quality<select value={quality} onChange={(e) => setQuality(e.target.value)}><option value="all">All</option><option value="PASS">Pass</option><option value="WARN">Warnings</option><option value="FAIL">Failed</option><option value="EXCLUDED">Hidden from analysis</option></select></label>
          <label>Find<input type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Name" /></label>
        </div>)}>
        <DataTable testid="data-sources" caption="Sources" rows={rows} rowKey={(s) => s.source_id} maxRows={shown} empty="No source matches." columns={[
          { key: 'name', label: 'Source', sort: (s) => s.source_id, render: (s) => <button type="button" className="dv2-link data-name" onClick={() => onSelect(s.source_id)}>{s.source_id}</button> },
          { key: 'kind', label: 'Kind', render: (s) => KIND[s.kind] }, { key: 'mode', label: 'Origin', render: (s) => (MODE[s.mode] ? <SourceTag kind={MODE[s.mode]} /> : 'mixed') },
          { key: 'status', label: 'Quality', sort: (s) => s.quality?.score, render: (s) => (s.quality ? <Pill tone={QUALITY_TONE[s.quality.status]}>{s.quality.status}</Pill> : '—') },
          { key: 'rows', label: 'Accepted', align: 'num', sort: (s) => s.quality?.accepted, render: (s) => int(s.quality?.accepted) }, { key: 'rej', label: 'Rejected', align: 'num', sort: (s) => s.quality?.rejected, render: (s) => int(s.quality?.rejected) },
          { key: 'use', label: 'Analysis', render: (s) => (s.live ? 'provisional' : s.excluded ? <span title={s.origin_reason}>hidden</span> : 'used') }, { key: 'bytes', label: 'Size', align: 'num', sort: (s) => s.bytes, render: (s) => bytes(s.bytes) }]} />
        {rows.length > shown && <button type="button" className="tq-btn" onClick={() => setShown((n) => n + PAGE)}>Show {Math.min(PAGE, rows.length - shown)} more</button>}
      </Panel>
    </div>
  );
}

function SourceDetail({ id, onClose }) {
  const l = useLoad(() => api.dataLineage(id), [id]);
  const q = useLoad(() => (id.startsWith('eval:') ? Promise.resolve(null) : api.dataQuality(id)), [id]);
  const close = <button type="button" className="tq-btn" onClick={onClose}>Close</button>;
  if (l.error || q.error) return <Panel title={id} right={close}><ErrorBox error={l.error || q.error} /></Panel>;
  if (!l.data || q.loading) return <Panel title={id} right={close}><Empty loading>Loading…</Empty></Panel>;
  const d = l.data;
  return (
    <Panel title={id} sub={d.origin_reason} right={close} testid="data-detail">
      {q.data && (
        <div className="data-cols">
          <section aria-label="Quality">
            <h4>Quality</h4>
            <ul className="data-reasons">{q.data.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
            <ul className="data-dims">{Object.entries(q.data.dimensions).map(([k, v]) => (
              <li key={k}><span>{k.replaceAll('_', ' ')}</span><span className="data-bar" aria-hidden="true"><i style={{ width: `${(v ?? 0) * 100}%` }} /></span><span className="tq-num">{v === null ? 'not judged' : pct(v, v > 0.99 && v < 1 ? 2 : 0)}</span></li>))}</ul>
          </section>
          <section aria-label="Rows">
            <h4>Rows</h4>
            <MetricList items={[['Read', q.data.rows], ['Accepted', q.data.accepted], ...Object.entries(q.data.rejected_by_reason).map(([k, n]) => [`Rejected: ${k.toLowerCase().replaceAll('_', ' ')}`, n]),
              ['Good', q.data.row_quality.GOOD], ['Partial (a main signal is missing)', q.data.row_quality.PARTIAL], ['Suspect', q.data.row_quality.SUSPECT], ['Frozen values', q.data.frozen_values], ['Gaps', q.data.gaps]].map(([label, value]) => ({ label, value: int(value) }))} />
          </section>
        </div>)}
      <h4>History of this data</h4>
      {d.not_available.length > 0 && <AlertPanel tone="info" title="Not available for this source"><ul className="data-reasons">{d.not_available.map((x) => <li key={x}>{x}</li>)}</ul></AlertPanel>}
      <ol className="data-lineage" data-testid="data-lineage">
        {d.steps.map((s) => (
          <li key={s.step}><strong>{s.step}</strong>
            {s.step === 'source' ? Object.entries(s.files).map(([n, h]) => <span key={n}><code>{n}</code> <code title={h}>{h.slice(0, 12)}</code></span>)
              : s.run_id ? <><span>{s.version}, {ago(s.at)}</span><span>run <code>{s.run_id}</code></span>{s.files.map((f) => <span key={f.path}>{f.tbl.split('.')[1]}: {int(f.rows)} rows <code title={f.sha256}>{f.sha256.slice(0, 12)}</code></span>)}</> : <span>not processed</span>}
          </li>))}
        {d.datasets.map((x) => <li key={`${x.name}${x.version}`}><strong>dataset</strong><span>{x.name} v{x.version} ({x.kind})</span><span>{x.current ? 'made from the current content' : 'made from an earlier content'}</span><code title={x.content_hash}>{x.content_hash.slice(0, 12)}</code></li>)}
      </ol>
    </Panel>
  );
}
