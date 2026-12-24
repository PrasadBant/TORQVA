// Read-only SQL. The backend decides what is allowed; this page only shows its answer, including the reason of a refusal.
import React, { useState } from 'react';
import { Download, Play } from 'lucide-react';
import { api } from '../../shared/api.js';
import { downloadText } from '../../shared/download.js';
import { AlertPanel, Empty, ErrorBox } from '../../components/components.jsx';
import { Panel } from '../../shared/v2/blocks.jsx';
import { useLoad } from '../edge_ai/hooks.js';
import { cell, int, toCsv } from './format.js';

const SHOWN = 200;
const number = (v) => (Number.isInteger(v) ? String(v) : Math.abs(v) >= 1e6 || (v !== 0 && Math.abs(v) < 1e-3) ? v.toExponential(3) : String(Number(v.toFixed(4))));

export function QueryTab({ revision }) {
  const { data, error } = useLoad(() => api.dataTables(), [revision]);
  const [sql, setSql] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [state, setState] = useState({ busy: false, result: null, error: null });
  const text = sql ?? (data?.examples[0]?.sql || '');
  const run = async (statement = text) => {
    setState({ busy: true, result: null, error: null });
    try { const result = await api.dataQuery({ sql: statement, include_excluded: hidden }); setState({ busy: false, result, error: null }); } catch (e) { setState({ busy: false, result: null, error: e }); }
  };
  if (error) return <ErrorBox error={error} />;
  if (!data) return <Empty loading>Loading the tables…</Empty>;
  const r = state.result;
  return (
    <div className="dv2-col">
      <Panel title="Query" sub="One SELECT over the tables of this page. Nothing can be changed from here.">
        <div className="data-query">
          <label className="data-examples">Start from<select value="" data-testid="data-example" onChange={(e) => { const x = data.examples.find((q) => q.id === e.target.value); if (x) { setSql(x.sql); run(x.sql); } }}>
            <option value="">Choose a question…</option>{data.examples.map((q) => <option key={q.id} value={q.id}>{q.title}</option>)}</select></label>
          <textarea aria-label="SQL" spellCheck="false" rows={9} value={text} data-testid="data-sql" onChange={(e) => setSql(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if (!state.busy) run(); } }} />
          <div className="data-actions">
            <button type="button" className="tq-btn tq-primary" data-testid="data-query-run" disabled={state.busy || !text.trim()} onClick={() => run()}><Play size={14} aria-hidden="true" />{state.busy ? 'Running…' : 'Run'}</button>
            <label className="data-check"><input type="checkbox" checked={hidden} onChange={(e) => setHidden(e.target.checked)} />Include contaminated and development recordings</label>
          </div>
        </div>
      </Panel>
      {state.error && <AlertPanel tone="warn" title="The query was not run" testid="data-query-error" role="alert">{state.error.message}</AlertPanel>}
      {r && (
        <Panel title="Result" testid="data-result" sub={`${int(r.row_count)} row${r.row_count === 1 ? '' : 's'} in ${r.elapsed_ms} ms${r.truncated === 'rows' ? `; stopped at ${int(r.limit)} rows` : r.truncated ? '; stopped at the size limit' : ''}${r.excluded_sources_hidden ? `. Hidden from analysis and not part of it: ${int(r.excluded_sources_hidden)}` : ''}.`}
          right={r.row_count > 0 && <button type="button" className="tq-btn" onClick={() => downloadText('query-result.csv', toCsv(r.columns, r.rows), 'text/csv')}><Download size={14} aria-hidden="true" />CSV</button>}>
          {r.row_count === 0 ? <Empty>The query found no rows.</Empty> : (
            <div className="tq-table-wrap data-result"><table className="tq-table"><caption className="tq-sr">Query result</caption>
              <thead><tr>{r.columns.map((c, i) => <th key={i} scope="col" title={c.type} className={typeof r.rows[0][i] === 'number' ? 'tq-th-num' : undefined}>{c.name}</th>)}</tr></thead>
              <tbody>{r.rows.slice(0, SHOWN).map((row, i) => <tr key={i}>{row.map((v, j) => <td key={j} className={typeof v === 'number' ? 'tq-num tq-td-num' : undefined} title={typeof v === 'number' ? String(v) : undefined}>{v === null ? <span className="data-null">null</span> : typeof v === 'number' ? number(v) : cell(v)}</td>)}</tr>)}</tbody></table></div>)}
          {r.row_count > SHOWN && <p className="dv2-sub">The first {SHOWN} rows are shown. The CSV has all {int(r.row_count)}.</p>}
        </Panel>)}
    </div>
  );
}
