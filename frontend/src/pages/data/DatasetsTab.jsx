// Dataset versions: what each was made from, and building a new one. Whole recordings or experiments go to one split; ground truth is a separate file.
import React, { useMemo, useState } from 'react';
import { Download } from 'lucide-react';
import { api } from '../../shared/api.js';
import { downloadBlob } from '../../shared/download.js';
import { DataTable, Empty, ErrorBox, SourceTag } from '../../components/components.jsx';
import { Panel } from '../../shared/v2/blocks.jsx';
import { useLoad } from '../edge_ai/hooks.js';
import { ago, bytes, int } from './format.js';

const KINDS = [['telemetry', 'Validated rows'], ['features', 'Model features (one row per second)'], ['sessions', 'One summary per recording or experiment']];

export function DatasetsTab({ revision, can, act, exists }) {
  const v = useLoad(() => api.dataDatasets(), [revision]);
  const [failed, setFailed] = useState(null);
  const get = async (d, part) => {
    setFailed(null);
    try { downloadBlob(`${d.name}_v${d.version}_${part === 'manifest' ? 'manifest.json' : d.files[part].name}`, await api.dataDatasetFile(d.name, d.version, part)); } catch (e) { setFailed(e); }
  };
  if (v.error) return <ErrorBox error={v.error} />;
  if (!v.data) return <Empty loading>Loading the dataset versions…</Empty>;
  return (
    <div className="dv2-col">
      {failed && <ErrorBox error={failed} />}
      <Panel title="Versions" sub="A version never changes. The same input gives the same content hash.">
        <DataTable testid="data-versions" caption="Dataset versions" rows={v.data.datasets} rowKey={(d) => `${d.name}${d.version}`} empty="No dataset version has been built." columns={[
          { key: 'name', label: 'Dataset', render: (d) => <span title={d.spec.description || undefined}>{d.name} v{d.version}</span> }, { key: 'kind', label: 'Content', render: (d) => (KINDS.find((k) => k[0] === d.kind) || [])[1] },
          { key: 'mode', label: 'Origin', render: (d) => <SourceTag kind={d.mode === 'PHYSICAL' ? 'PHYSICAL' : 'SIMULATED'} /> }, { key: 'records', label: 'Rows', align: 'num', render: (d) => int(d.records) },
          { key: 'split', label: 'Train / validation / test', align: 'num', render: (d) => ['train', 'val', 'test'].map((k) => (d.splits[k] || []).length).join(' / ') },
          { key: 'hash', label: 'Content hash', render: (d) => <code title={d.content_hash}>{d.content_hash.slice(0, 12)}</code> }, { key: 'at', label: 'Built', render: (d) => ago(d.created_at) },
          { key: 'get', label: 'Files', render: (d) => <span className="data-actions">{[...Object.keys(d.files), 'manifest'].map((p) => <button key={p} type="button" className="dv2-link" onClick={() => get(d, p)}><Download size={13} aria-hidden="true" />{p}{d.files[p] ? ` (${bytes(d.files[p].bytes)})` : ''}</button>)}</span> }]} />
      </Panel>
      {can && exists && <Build revision={revision} act={act} />}
    </div>
  );
}

function Build({ revision, act }) {
  const s = useLoad(() => api.dataSources(), [revision]);
  const [form, setForm] = useState({ name: '', kind: 'telemetry', format: 'parquet', from: '' });
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const groups = useMemo(() => {
    const ok = (s.data?.sources || []).filter((x) => x.ready && !x.live && !x.excluded && x.quality?.accepted > 0);
    const pick = (label, f) => ({ label, ids: ok.filter(f).map((x) => x.source_id) });
    return [pick('Verified physical recordings', (x) => x.origin_class === 'VERIFIED_PHYSICAL'), pick('All usable physical recordings', (x) => x.mode === 'PHYSICAL'), pick('Simulation recordings', (x) => x.kind === 'recording' && x.mode === 'SIMULATION'),
      ...ok.filter((x) => x.kind === 'synthetic').map((x) => ({ label: `Synthetic dataset ${x.source_id.slice(4)}`, ids: [x.source_id] }))].filter((g) => g.ids.length);
  }, [s.data]);
  const from = groups.find((g) => g.label === form.from) || groups[0];
  if (s.error) return <ErrorBox error={s.error} />;
  if (!from) return null;
  return (
    <Panel title="Build a version">
      <form className="data-filters" onSubmit={(e) => { e.preventDefault(); act(() => api.dataDatasetBuild({ name: form.name, kind: form.kind, format: form.format, sources: from.ids })); }}>
        <label>Name<input required pattern="[a-z][a-z0-9_\-]{1,47}" title="Lower-case letters, digits, - and _; starts with a letter" value={form.name} onChange={set('name')} /></label>
        <label>From<select value={from.label} onChange={set('from')}>{groups.map((g) => <option key={g.label} value={g.label}>{g.label} ({g.ids.length})</option>)}</select></label>
        <label>Content<select value={form.kind} onChange={set('kind')}>{KINDS.map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select></label>
        <label>Format<select value={form.format} onChange={set('format')}><option value="parquet">Parquet</option><option value="csv">CSV</option></select></label>
        <button type="submit" className="tq-btn tq-primary" data-testid="data-build">Build</button>
      </form>
    </Panel>
  );
}
