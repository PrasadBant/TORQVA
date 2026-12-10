// Side panels of the Code Editor: project-wide search and replace, build settings (libraries and compiler definitions), and the source revision log.
import React, { useEffect, useState } from 'react';
import { Plus, Search, Trash2 } from 'lucide-react';
import { api } from '../shared/api.js';
import { ConfirmButton, Empty } from '../components/components.jsx';
import { FwError } from './FwError.jsx';
import { DEP_RE, FLAG_RE, findAll, replaceAll, when } from './fwUtil.js';

/** Search every source file of the project (the file texts are loaded on demand) and replace in the editable ones. Replacements become drafts: nothing is saved until Save. */
export function SearchPanel({ files, editable, load, textOf, setDraft, open }) {
  const [q, setQ] = useState('');
  const [rep, setRep] = useState('');
  const [mc, setMc] = useState(false);
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const run = async (e) => {
    e?.preventDefault();
    if (!q) { setRes(null); return; }
    setBusy(true); setErr(null);
    try {
      const out = [];
      for (const f of files) {
        const text = await load(f.path);
        findAll(text, q, mc).forEach((m) => out.push({ path: f.path, ...m }));
      }
      setRes(out);
    } catch (x) { setErr(x); } finally { setBusy(false); }
  };
  const apply = async () => {
    let n = 0; let nf = 0;
    for (const f of files) {
      if (!editable(f.path)) continue;
      const cur = await load(f.path);
      const r = replaceAll(cur, q, rep, mc);
      if (r.count) { setDraft(f.path, r.text); n += r.count; nf += 1; }
    }
    setRes(null); setErr(n ? null : new Error('nothing was replaced')); return { n, nf };
  };
  const hits = res ? res.length : 0;
  const repl = res ? res.filter((m) => editable(m.path)).length : 0;
  return (
    <div className="fw-side" data-testid="fw-search">
      <form onSubmit={run} className="fw-form">
        <label>Find<input type="search" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Find in project" data-testid="fw-find" spellCheck={false} /></label>
        <label>Replace with<input type="text" value={rep} onChange={(e) => setRep(e.target.value)} aria-label="Replace with" data-testid="fw-replace" spellCheck={false} /></label>
        <label className="tq-check"><input type="checkbox" checked={mc} onChange={(e) => setMc(e.target.checked)} /> Match case</label>
        <div className="fw-row">
          <button type="submit" className="tq-btn tq-small" disabled={!q || busy}><Search size={13} aria-hidden="true" />{busy ? 'Searching…' : 'Find all'}</button>
          {res && repl > 0 && <ConfirmButton className="tq-btn tq-small" onConfirm={apply} confirmLabel={`Replace ${repl} in editable files`} testid="fw-replace-all">Replace all</ConfirmButton>}
        </div>
      </form>
      <FwError error={err} />
      {res && <p className="tq-small tq-muted" role="status">{hits ? `${hits} match${hits === 1 ? '' : 'es'} in ${new Set(res.map((m) => m.path)).size} file(s)${hits !== repl ? `; ${hits - repl} are in read-only files and are never replaced` : ''}` : 'No matches.'}</p>}
      <ul className="fw-hits" aria-label="Search results">
        {(res || []).slice(0, 200).map((m, i) => (
          <li key={`${m.path}:${m.line}:${m.col}:${i}`}><button type="button" onClick={() => open(m.path, m.line, m.col)}><code>{m.path}:{m.line}</code><span>{m.text}</span></button></li>))}
      </ul>
    </div>);
}

/** Libraries (owner/name or owner/name@version, from the PlatformIO registry) and compiler definitions that go into the next build. The backend validates; the hints here are advisory. */
export function SettingsPanel({ project, tree, admin, onSaved }) {
  const [deps, setDeps] = useState(tree?.deps || []);
  const [flags, setFlags] = useState(tree?.flags || []);
  const [dep, setDep] = useState('');
  const [flag, setFlag] = useState('');
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [ok, setOk] = useState(false);
  useEffect(() => { setDeps(tree?.deps || []); setFlags(tree?.flags || []); }, [tree?.deps, tree?.flags]);
  const dirty = JSON.stringify(deps) !== JSON.stringify(tree?.deps || []) || JSON.stringify(flags) !== JSON.stringify(tree?.flags || []);
  const add = (list, set, v, clear) => { const t = v.trim(); if (t && !list.includes(t)) set([...list, t]); clear(''); setOk(false); };
  const save = async () => {
    setBusy(true); setErr(null); setOk(false);
    try { await api.fwStudioConfig(project, { deps, flags }); setOk(true); onSaved(); } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const list = (items, set, label) => (
    <ul className="fw-chips" aria-label={label}>
      {items.length === 0 && <li className="tq-muted tq-small">none</li>}
      {items.map((x) => <li key={x}><code>{x}</code>{admin && <button type="button" className="tq-btn tq-small" onClick={() => { set(items.filter((y) => y !== x)); setOk(false); }} aria-label={`Remove ${x}`}><Trash2 size={12} aria-hidden="true" /></button>}</li>)}
    </ul>);
  return (
    <div className="fw-side" data-testid="fw-settings">
      <h4>Libraries</h4>
      {list(deps, setDeps, 'Declared libraries')}
      {admin && (
        <div className="fw-row">
          <input type="text" value={dep} onChange={(e) => setDep(e.target.value)} placeholder="owner/name@^1.2.3" aria-label="Add a library" data-testid="fw-dep" spellCheck={false}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add(deps, setDeps, dep, setDep); } }} />
          <button type="button" className="tq-btn tq-small" onClick={() => add(deps, setDeps, dep, setDep)} disabled={!dep.trim()}><Plus size={12} aria-hidden="true" />Add</button>
        </div>)}
      {dep.trim() && !DEP_RE.test(dep.trim()) && <p className="tq-small fw-hint">Libraries are registry specs: owner/name or owner/name@version.</p>}
      <h4>Compiler definitions</h4>
      {list(flags, setFlags, 'Compiler definitions')}
      {admin && (
        <div className="fw-row">
          <input type="text" value={flag} onChange={(e) => setFlag(e.target.value)} placeholder="-DNAME=value" aria-label="Add a compiler definition" data-testid="fw-flag" spellCheck={false}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add(flags, setFlags, flag, setFlag); } }} />
          <button type="button" className="tq-btn tq-small" onClick={() => add(flags, setFlags, flag, setFlag)} disabled={!flag.trim()}><Plus size={12} aria-hidden="true" />Add</button>
        </div>)}
      {flag.trim() && !FLAG_RE.test(flag.trim()) && <p className="tq-small fw-hint">Only -DNAME or -DNAME=value is accepted.</p>}
      <p className="tq-small tq-muted">Definitions change the build fingerprint. The firmware version, the device identity and the protection settings cannot be redefined here.</p>
      <FwError error={err} />
      {ok && <p className="tq-small fw-ok" role="status">Saved. The next build uses these settings.</p>}
      {admin && <button type="button" className="tq-btn tq-small" onClick={save} disabled={!dirty || busy} data-testid="fw-config-save">{busy ? 'Saving…' : 'Save build settings'}</button>}
    </div>);
}

const STATE_TEXT = { modified: 'modified', new: 'new', deleted: 'deleted' };

/** One file's unified diff, readable: the +/- counts, then each line marked as added, removed, hunk header or context. */
function PatchView({ path, d }) {
  const lines = (d.patch || '').split('\n');
  return (
    <div className="fw-patchfile" data-testid={`fw-diff-${path}`}>
      <div className="tq-small"><code>{path}</code> <b>{d.status}</b>{d.status === 'same' ? '' : <> · <span className="fw-ok" data-testid={`fw-diff-added-${path}`}>+{d.added}</span> <span className="fw-hint" data-testid={`fw-diff-removed-${path}`}>-{d.removed}</span></>}{d.truncated ? ' · diff too large, shown partly' : ''}</div>
      {d.patch ? (
        <pre className="fw-patch" aria-label={`Changes in ${path}`}>{lines.map((ln, i) => {
          const kind = ln.startsWith('@@') ? 'hunk' : ln.startsWith('+++') || ln.startsWith('---') ? 'head' : ln.startsWith('+') ? 'add' : ln.startsWith('-') ? 'del' : 'ctx';
          return <span key={i} className={`fw-patch-${kind}`}>{ln}{'\n'}</span>;
        })}</pre>) : null}
    </div>);
}

/** The source revision log: every revision stores its content, so one can be opened (its files with size and hash), compared with the current workspace, or restored. */
export function RevisionsPanel({ project, revision, admin = false, dirtyPaths = [], onRestored }) {
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState(null);
  const [openN, setOpenN] = useState(null);
  const [detail, setDetail] = useState(null);
  const [cmpN, setCmpN] = useState(null);
  const [diff, setDiff] = useState(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  useEffect(() => { let live = true; api.fwStudioRevisions(project).then((r) => live && setRows(r.revisions || [])).catch((e) => live && setErr(e)); return () => { live = false; }; }, [project, revision]);
  useEffect(() => { setOpenN(null); setDetail(null); setCmpN(null); setDiff(null); }, [project]);
  const toggle = async (n) => {
    if (openN === n) { setOpenN(null); setDetail(null); return; }
    setOpenN(n); setDetail(null); setErr(null);
    try { const d = await api.fwStudioRevision(project, n); setDetail({ ...d, _n: n }); } catch (e) { setErr(e); }
  };
  const compare = async (n) => {
    if (cmpN === n) { setCmpN(null); setDiff(null); return; }
    setCmpN(n); setDiff(null); setErr(null);
    try { const d = await api.fwStudioRevisionDiff(project, n, 'current'); setDiff({ ...d, _n: n }); } catch (e) { setErr(e); }
  };
  const restore = async (n) => {
    if (dirtyPaths.length && !window.confirm(`You have unsaved drafts (${dirtyPaths.join(', ')}). Restoring revision ${n} replaces the workspace source; the drafts of the files it changes are discarded. Restore anyway?`)) return;
    setBusy(true); setErr(null); setMsg('');
    try {
      const out = await api.fwStudioRestore(project, n, { expect_revision: revision ?? null });
      setMsg(`Revision ${n} was restored as revision ${out.revision}.`);
      await onRestored?.(out);
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const diffFiles = diff ? Object.entries(diff.files || {}) : [];
  const changedFiles = diffFiles.filter(([, d]) => d.status !== 'same');
  return (
    <div className="fw-side" data-testid="fw-revisions">
      <FwError error={err} />
      {msg && <p className="tq-small fw-ok" role="status" data-testid="fw-rev-msg">{msg}</p>}
      {rows && rows.length === 0 && <Empty>No source change has been saved yet. The workspace is the repository's source.</Empty>}
      <ol className="fw-revs" aria-label="Source revisions">
        {(rows || []).map((r) => (
          <li key={`${r.revision}-${r.at}`}><strong>r{r.revision}</strong> <span className="tq-small tq-muted">{when(r.at)} · {r.by}</span>
            <div className="tq-small">{r.what}{r.paths?.length ? `: ${r.paths.join(', ')}` : ''}</div>
            <div className="fw-row">
              <button type="button" className="tq-btn tq-small" onClick={() => toggle(r.revision)} aria-expanded={openN === r.revision} data-testid={`fw-rev-${r.revision}`}>{openN === r.revision ? 'Hide files' : 'Files'}</button>
              <button type="button" className="tq-btn tq-small" onClick={() => compare(r.revision)} aria-expanded={cmpN === r.revision} data-testid={`fw-rev-compare-${r.revision}`}>{cmpN === r.revision ? 'Hide comparison' : 'Compare with current'}</button>
              {admin && r.restorable !== false && r.revision !== revision && <ConfirmButton className="tq-btn tq-small" onConfirm={() => restore(r.revision)} disabled={busy} confirmLabel={`Confirm: restore revision ${r.revision}`} testid={`fw-rev-restore-${r.revision}`}>Restore</ConfirmButton>}
              {r.restorable === false && <span className="tq-small tq-muted">content not kept</span>}
            </div>
            {openN === r.revision && (detail && detail._n === r.revision ? (
              <ul className="fw-rev-files" aria-label={`Files of revision ${r.revision}`} data-testid={`fw-rev-files-${r.revision}`}>
                {Object.keys(detail.files || {}).length === 0 && <li className="tq-small tq-muted">No source file differs from the repository in this revision.</li>}
                {Object.entries(detail.files || {}).map(([p, f]) => (
                  <li key={p} className="tq-small"><code>{p}</code> {STATE_TEXT[f.state] || f.state} · {f.bytes} bytes · {f.lines} lines · sha256 <code title={f.sha256}>{String(f.sha256 || '').slice(0, 12)}</code></li>))}
                {(detail.deps?.length > 0 || detail.flags?.length > 0) && <li className="tq-small tq-muted">libraries: {(detail.deps || []).join(', ') || 'none'} · definitions: {(detail.flags || []).join(' ') || 'none'}</li>}
              </ul>) : <p className="tq-small tq-muted" role="status">Reading revision {r.revision}…</p>)}
            {cmpN === r.revision && (diff && diff._n === r.revision ? (
              <div className="fw-rev-diff" data-testid={`fw-rev-diff-${r.revision}`}>
                <p className="tq-small" role="status">{changedFiles.length === 0 ? `Revision ${r.revision} is identical to the current workspace.` : `Revision ${r.revision} against the current workspace: ${changedFiles.length} file(s) differ.`}</p>
                {changedFiles.map(([p, d]) => <PatchView key={p} path={p} d={d} />)}
              </div>) : <p className="tq-small tq-muted" role="status">Comparing…</p>)}
          </li>))}
      </ol>
    </div>);
}
