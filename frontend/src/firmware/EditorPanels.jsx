// Side panels of the Code Editor: project-wide search and replace, build settings (libraries and compiler definitions), and the source revision log.
import React, { useEffect, useState } from 'react';
import { Plus, Search, Trash2 } from 'lucide-react';
import { api } from '../shared/api.js';
import { ConfirmButton, Empty, ErrorBox } from '../components/components.jsx';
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
      <ErrorBox error={err} />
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
      <ErrorBox error={err} />
      {ok && <p className="tq-small fw-ok" role="status">Saved. The next build uses these settings.</p>}
      {admin && <button type="button" className="tq-btn tq-small" onClick={save} disabled={!dirty || busy} data-testid="fw-config-save">{busy ? 'Saving…' : 'Save build settings'}</button>}
    </div>);
}

export function RevisionsPanel({ project, revision }) {
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => { let live = true; api.fwStudioRevisions(project).then((r) => live && setRows(r.revisions || [])).catch((e) => live && setErr(e)); return () => { live = false; }; }, [project, revision]);
  return (
    <div className="fw-side" data-testid="fw-revisions">
      <ErrorBox error={err} />
      {rows && rows.length === 0 && <Empty>No source change has been saved yet. The workspace is the repository's source.</Empty>}
      <ol className="fw-revs" aria-label="Source revisions">
        {(rows || []).map((r) => (
          <li key={`${r.revision}-${r.at}`}><strong>r{r.revision}</strong> <span className="tq-small tq-muted">{when(r.at)} · {r.by}</span>
            <div className="tq-small">{r.what}{r.paths?.length ? `: ${r.paths.join(', ')}` : ''}</div></li>))}
      </ol>
    </div>);
}
