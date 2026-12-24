// Data Engineering: what was recorded, how it is processed, how good it is, and read-only SQL over the result. Reads recordings; never changes one, the motor or a model.
// Every number comes from the backend's catalogue. This page is about the health of the data software; the health of the motor is on the Diagnose pages.
import React, { useMemo, useState } from 'react';
import { Database, FileStack, LayoutList, Play, Radio, RefreshCw, Square, Table2, Terminal, Workflow, X } from 'lucide-react';
import { api } from '../../shared/api.js';
import { AlertPanel, DataTable, Empty, ErrorBox, PageHead, Pill, TabPanel, Tabs, canControl } from '../../components/components.jsx';
import { Measure, MeasureGrid, Panel } from '../../shared/v2/blocks.jsx';
import '../../shared/v2/v2.css';
import { useLoad, usePoll } from '../edge_ai/hooks.js';
import { QueryTab } from './QueryTab.jsx';
import { SourcesTab } from './SourcesTab.jsx';
import { DatasetsTab } from './DatasetsTab.jsx';
import { RUN_TONE, ago, bytes, int, secs } from './format.js';
import './data.css';

const TABS = [
  { key: 'overview', label: 'Pipeline', icon: Workflow }, { key: 'sources', label: 'Sources & Quality', icon: LayoutList }, { key: 'query', label: 'SQL', icon: Terminal },
  { key: 'tables', label: 'Tables & Schema', icon: Table2 }, { key: 'datasets', label: 'Dataset Versions', icon: FileStack },
];
const LAYERS = [['bronze', 'Raw', 'Every line as it was recorded'], ['silver', 'Validated', 'Typed, one unit per signal, checked, with flags'], ['gold', 'Analytical', 'Summaries, windows, speed bands, events']];
const ACTIVE = new Set(['QUEUED', 'RUNNING']);

export function DataPage({ role = 'viewer' }) {
  const [tab, setTab] = useState('overview');
  const [fast, setFast] = useState(false);
  const [bump, setBump] = useState(0);
  const [error, setError] = useState(null);
  const [selected, setSelected] = useState(null);
  const poll = usePoll(async () => {
    const [ov, jobs] = await Promise.all([api.dataOverview(), api.dataJobs()]);
    const busy = jobs.jobs.some((j) => ACTIVE.has(j.status));
    setFast(busy || ov.live.on);
    return { ov, jobs: jobs.jobs, busy };
  }, { ms: fast ? 2000 : 20000, deps: [bump] });
  const can = canControl(role);
  const { ov, jobs = [], busy = false } = poll.data || {};
  const revision = ov?.runs?.[0] ? `${ov.runs[0].run_id}:${ov.runs[0].status}` : 'none';      // tables of the other tabs reload when a run ends
  const act = async (fn) => {
    setError(null);
    try { await fn(); setFast(true); } catch (e) { setError(e); }
    setBump((n) => n + 1);
  };
  const job = jobs.find((j) => ACTIVE.has(j.status));

  return (
    <div className="dv2 data-page">
      <PageHead title="Data Engineering" sub="Recordings and synthetic datasets, processed into checked tables with their full history."
        right={ov && (
          <div className="data-actions">
            {can && (job
              ? <button type="button" className="tq-btn" data-testid="data-cancel" onClick={() => act(() => api.dataJobCancel(job.id))}><X size={14} aria-hidden="true" />Cancel job</button>
              : <button type="button" className="tq-btn tq-primary" data-testid="data-run" disabled={busy} onClick={() => act(() => api.dataRun('update'))}><Play size={14} aria-hidden="true" />Process new data</button>)}
          </div>)} />
      {error && <ErrorBox error={error} />}
      {poll.error && <ErrorBox error={poll.error} />}
      {job && (
        <div className="data-job" role="status" data-testid="data-job">
          <span>{job.kind === 'warehouse_dataset' ? 'Building a dataset version' : 'Processing'}: {job.message}</span>
          <progress max="1" value={job.progress} aria-label="Job progress" /><span className="tq-num">{Math.round(job.progress * 100)}%</span>
        </div>)}
      <Tabs tabs={TABS} value={tab} onChange={setTab} label="Data Engineering sections" idBase="data" />
      <TabPanel tab={tab} idBase="data">
        {!ov ? (!poll.error && <Empty loading>Loading the data catalogue…</Empty>)
          : tab === 'overview' ? <Overview ov={ov} jobs={jobs} can={can} busy={busy} act={act} />
            : tab === 'datasets' ? <DatasetsTab revision={revision} can={can && !busy} act={act} exists={ov.exists} />
              : !ov.exists ? <Empty>Nothing has been processed yet. An operator can start with “Process new data”.</Empty>
                : tab === 'sources' ? <SourcesTab revision={revision} selected={selected} onSelect={setSelected} />
                  : tab === 'query' ? <QueryTab revision={revision} /> : <TablesTab revision={revision} />}
      </TabPanel>
    </div>
  );
}

function Overview({ ov, jobs, can, busy, act }) {
  const { totals = {}, quality = {}, backlog = {}, live = {} } = ov;
  const waiting = (backlog.new || 0) + (backlog.changed || 0) + (backlog.outdated_version || 0);
  const disk = (ov.layers || []).reduce((n, l) => n + l.bytes, 0);
  const lastJob = [...jobs].filter((j) => !ACTIVE.has(j.status)).sort((a, b) => (b.finished || 0) - (a.finished || 0))[0];      // an old failure is history, not news
  const [opened, setOpened] = useState(null);
  return (
    <div className="dv2-col">
      {!ov.exists && (
        <AlertPanel tone="info" title="Nothing has been processed yet" testid="data-empty">
          {int(backlog.available)} sources are available. Processing reads them and writes new files to the data folder; the recordings themselves stay as they are.
        </AlertPanel>)}
      {lastJob?.status === 'FAILED' && <AlertPanel tone="warn" title="The last job failed" testid="data-job-failed">{lastJob.error}</AlertPanel>}
      {ov.exists && (
        <>
          <MeasureGrid cols={4} label="Data processed">
            <Measure label="Telemetry rows read" value={int(totals.read)} note={`${int(Object.values(ov.sources).reduce((a, b) => a + b, 0))} sources, ${bytes(ov.source_bytes)}`} />
            <Measure label="Telemetry rows accepted" value={int(totals.accepted)} note={`${int(totals.unusable_values)} unusable values left empty`} />
            <Measure label="Telemetry rows rejected" value={int(totals.rejected)} note={Object.entries(totals.rejected_by_reason || {}).map(([k, n]) => `${int(n)} ${k.toLowerCase().replaceAll('_', ' ')}`).join(', ') || 'none'} testid="data-rejected" />
            <Measure label="Waiting to be processed" value={int(waiting)} tone={waiting ? 'warn' : 'ok'} note={waiting ? `${int(backlog.new)} new, ${int(backlog.changed)} changed, ${int(backlog.outdated_version)} from an older version` : 'everything is up to date'} testid="data-backlog" />
            <Measure label="Last successful run" value={ov.last_success ? ago(ov.last_success.finished) : '—'} note={ov.last_success ? `took ${secs(ov.last_success.duration_s)}` : 'no run has finished'} />
            <Measure label="Processing rate" value={int(ov.last_rate_rows_s)} unit="rows/s" note="of the last run that read data, all layers" />
            <Measure label="Stored" value={bytes(disk)} note={`${bytes(ov.disk_bytes)} on disk with catalogue and dataset versions`} />
            <Measure label="Source quality" value={`${int(quality.PASS)} pass`} note={`${int(quality.WARN)} with warnings, ${int(quality.FAIL)} failed; ${int(ov.excluded_sources)} hidden from analysis`} />
          </MeasureGrid>
          <Panel title="Layers" sub="Each layer is built from the one before it. The raw layer is never edited.">
            <ol className="data-layers">
              {LAYERS.map(([k, name, about]) => {
                const l = ov.layers.find((x) => x.layer === k);
                return <li key={k}><strong>{name}</strong><span className="dv2-sub">{about}</span><span className="tq-num">{l ? `${int(l.rows)} rows · ${int(l.files)} files · ${bytes(l.bytes)}` : 'empty'}</span></li>;
              })}
            </ol>
          </Panel>
        </>)}
      <Panel title="Live feed" sub="Follows the recording that is running now. It reads the recorder's file and cannot slow down a recording."
        right={can && <button type="button" className="tq-btn" data-testid="data-live" aria-pressed={!!live.on} onClick={() => act(() => api.dataLive(!live.on))}>{live.on ? <Square size={14} aria-hidden="true" /> : <Radio size={14} aria-hidden="true" />}{live.on ? 'Stop following' : 'Follow the recording'}</button>}>
        <p className="data-line" data-testid="data-live-state">
          {!live.on ? 'Off. A recording is processed after it is closed.' : live.error ? live.error : live.following ? `Following ${live.following.source_id}: ${int(live.following.rows)} rows taken, ${bytes(live.following.lag_bytes)} behind.` : 'On. No recording is running.'}
        </p>
      </Panel>
      <Panel title="Run history" sub="Counts of a run include every table: telemetry, events, edge results and labels." right={can && ov.exists && <button type="button" className="tq-btn" disabled={busy} onClick={() => act(() => api.dataRun('reprocess'))}><RefreshCw size={14} aria-hidden="true" />Rebuild from raw</button>}>
        <DataTable testid="data-runs" caption="Pipeline runs" rows={ov.runs} rowKey={(r) => r.run_id} empty="No runs yet." columns={[
          { key: 'started', label: 'Started', render: (r) => ago(r.started) }, { key: 'kind', label: 'Kind', render: (r) => r.kind.replaceAll('_', ' ') },
          { key: 'status', label: 'Status', render: (r) => <Pill tone={RUN_TONE[r.status] || 'info'} title={r.error || undefined}>{r.status}</Pill> },
          { key: 'rows_in', label: 'Read', align: 'num', render: (r) => int(r.rows_in) }, { key: 'rows_out', label: 'Accepted', align: 'num', render: (r) => int(r.rows_out) },
          { key: 'rows_rejected', label: 'Rejected', align: 'num', render: (r) => int(r.rows_rejected) }, { key: 'src', label: 'Sources done / unchanged / failed', align: 'num', render: (r) => <>{`${int(r.sources_done)} / ${int(r.sources_skipped)} / ${int(r.sources_failed)}`}{(r.sources_failed > 0 || r.error) && <> <button type="button" className="dv2-link" onClick={() => setOpened(r.run_id)}>Why</button></>}</> },
          { key: 'duration_s', label: 'Duration', align: 'num', render: (r) => secs(r.duration_s) }]} />
        {opened && <RunErrors key={opened} id={opened} />}
      </Panel>
    </div>
  );
}

function RunErrors({ id }) {
  const r = useLoad(() => api.dataRunDetail(id), [id]);
  if (r.error) return <ErrorBox error={r.error} />;
  if (!r.data) return <Empty loading>Loading…</Empty>;
  return (
    <AlertPanel tone="warn" title={`Problems of run ${id}`} testid="data-run-errors">
      <ul className="data-reasons">{r.data.error && <li>{r.data.error}</li>}{r.data.errors.map((e, i) => <li key={i}>{e.source_id && <code>{e.source_id}</code>} {e.error}</li>)}</ul>
    </AlertPanel>);
}

function TablesTab({ revision }) {
  const t = useLoad(() => api.dataTables(), [revision]);
  const s = useLoad(() => api.dataSchemas(), [revision]);
  const [name, setName] = useState('telemetry');
  const table = useMemo(() => t.data?.tables.find((x) => x.name === name) || t.data?.tables[0], [t.data, name]);
  if (t.error || s.error) return <ErrorBox error={t.error || s.error} />;
  if (!t.data || !s.data) return <Empty loading>Loading the tables…</Empty>;
  return (
    <div className="dv2-col">
      <Panel title="Tables" sub="What a query can use.">
        <div className="data-master">
          <ul className="data-list" aria-label="Tables">{t.data.tables.map((x) => (
            <li key={x.name}><button type="button" aria-pressed={x.name === table?.name} onClick={() => setName(x.name)}><Database size={13} aria-hidden="true" /><span>{x.name}</span><span className="tq-num">{int(x.rows)}</span></button></li>))}</ul>
          {table && (
            <div className="data-detail">
              <h4>{table.name}</h4><p className="dv2-sub">{table.about}{table.files != null && `. ${int(table.files)} file${table.files === 1 ? '' : 's'}, ${bytes(table.bytes)}.`}</p>
              <DataTable caption={`Columns of ${table.name}`} rows={table.columns} rowKey={(c) => c.name} columns={[{ key: 'name', label: 'Column', render: (c) => <code>{c.name}</code> }, { key: 'type', label: 'Type', render: (c) => c.type.toLowerCase() }, { key: 'unit', label: 'Unit', render: (c) => c.unit || '' }]} />
            </div>)}
        </div>
      </Panel>
      <Panel title="Source formats" sub={`Every column layout seen so far and how it maps to ${s.data.version}.`}>
        <DataTable testid="data-formats" caption="Source formats" rows={s.data.headers} rowKey={(h) => h.fingerprint || h.example} columns={[
          { key: 'ok', label: 'Readable', render: (h) => <Pill tone={h.compatible ? 'ok' : 'stop'}>{h.compatible ? 'yes' : 'no'}</Pill> }, { key: 'sources', label: 'Sources', align: 'num', render: (h) => int(h.sources) },
          { key: 'columns', label: 'Columns', align: 'num', render: (h) => int(h.columns) }, { key: 'signals', label: 'Signals', align: 'num', render: (h) => (h.signals ? h.signals.length : '—') },
          { key: 'absent', label: 'Not recorded', render: (h) => h.error || h.absent.join(', ') || 'none' }]} />
      </Panel>
      <Panel title="Signals" sub="One definition per signal. A value outside the sensor's range is left empty and flagged; an unusual value inside it is kept.">
        <DataTable caption="Signals" rows={s.data.signals} rowKey={(x) => x.name} columns={[{ key: 'name', label: 'Signal', render: (x) => <code>{x.name}</code> }, { key: 'unit', label: 'Unit' }, { key: 'kind', label: 'Kind' }, { key: 'sensor', label: 'Sensor' },
          { key: 'range', label: 'Sensor range', render: (x) => (x.low == null && x.high == null ? '—' : `${x.low ?? '…'} to ${x.high ?? '…'}`) }]} />
      </Panel>
    </div>
  );
}
