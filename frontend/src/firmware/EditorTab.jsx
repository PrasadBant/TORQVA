// Code Editor: the firmware's real PlatformIO tree (src, include, lib, test, platformio.ini) in Monaco. Edits are drafts in this browser (saved automatically)
// until Save writes them to the backend's workspace as a new source revision. Build and Build & Flash save first, snapshot the source, and run the real build.
// The repository is never modified: the backend keeps your changes as an overlay on it.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, ChevronDown, ChevronUp, FilePlus2, FileText, Hammer, History as HistoryIcon, Rocket, Save, Search, Settings2, X } from 'lucide-react';
import { api } from '../shared/api.js';
import { AlertPanel, ConfirmButton, Disclosure, Empty, ErrorBox, Pill, TabPanel, Tabs } from '../components/components.jsx';
import { FirmwareAssistantPanel, WirelessSerialMonitor } from '../device/wirelessWorkspace.jsx';
import { CodePane } from './CodePane.jsx';
import { RevisionsPanel, SearchPanel, SettingsPanel } from './EditorPanels.jsx';
import { JobPanel } from './JobPanel.jsx';
import { groupFiles, isTerminal, kb, languageOf } from './fwUtil.js';

const DRAFT_PREFIX = 'torqva.firmware.drafts.v2.';
const readDrafts = (project) => { try { const d = JSON.parse(window.localStorage.getItem(DRAFT_PREFIX + project) || 'null'); return d && typeof d.files === 'object' ? d : null; } catch { return null; } };
const writeDrafts = (project, revision, files) => {
  try { if (Object.keys(files).length) window.localStorage.setItem(DRAFT_PREFIX + project, JSON.stringify({ revision, files })); else window.localStorage.removeItem(DRAFT_PREFIX + project); } catch { /* storage unavailable: drafts live in memory only */ }
};
const SIDE = [{ key: 'files', label: 'Files', icon: FileText }, { key: 'search', label: 'Search', icon: Search }, { key: 'settings', label: 'Build', icon: Settings2 }, { key: 'revisions', label: 'Revisions', icon: HistoryIcon }];
const BOTTOM = [{ key: 'problems', label: 'Problems' }, { key: 'output', label: 'Output' }, { key: 'comms', label: 'Communication' }];

export function EditorTab({ status, admin, jobId, setJobId, reloadStatus, dark }) {
  const [project, setProject] = useState('torqva');
  const [tree, setTree] = useState(null);
  const [treeErr, setTreeErr] = useState(null);
  const [loaded, setLoaded] = useState({});                    // path -> { text, editable, origin }
  const [drafts, setDrafts] = useState({});                    // path -> unsaved text
  const [stale, setStale] = useState(null);                    // a draft made against another revision
  const [tabs, setTabs] = useState([]);
  const [active, setActive] = useState('');
  const [side, setSide] = useState('files');
  const [bottom, setBottom] = useState('problems');
  const [bottomOpen, setBottomOpen] = useState(false);
  const [env, setEnv] = useState('');
  const [busy, setBusy] = useState('');
  const [err, setErr] = useState(null);
  const [saved, setSaved] = useState(null);
  const [job, setJob] = useState(null);
  const [reveal, setReveal] = useState(null);
  const [newPath, setNewPath] = useState('');
  const loadedRef = useRef(loaded);
  loadedRef.current = loaded;
  const draftsRef = useRef(drafts);
  draftsRef.current = drafts;

  const loadTree = useCallback(async (p = project) => {
    try { const t = await api.fwStudioTree(p); setTree(t); setTreeErr(null); return t; } catch (e) { setTreeErr(e); return null; }
  }, [project]);

  useEffect(() => {
    let live = true;
    setTree(null); setLoaded({}); setTabs([]); setActive(''); setJob(null); setErr(null); setSaved(null); setStale(null);
    api.fwStudioTree(project).then((t) => {
      if (!live) return;
      setTree(t); setTreeErr(null);
      const d = readDrafts(project);
      if (d && Object.keys(d.files).length) { setDrafts(d.files); if (d.revision !== t.revision) setStale({ draft: d.revision, now: t.revision }); } else setDrafts({});
      const main = t.files.find((f) => f.path === 'src/main.cpp') || t.files.find((f) => f.editable) || t.files[0];
      if (main) { setTabs([main.path]); setActive(main.path); }
      setEnv((e) => (e && t.environments?.[e] ? e : Object.keys(t.environments || {})[0] || ''));
    }).catch((e) => live && setTreeErr(e));
    return () => { live = false; };
  }, [project]);
  useEffect(() => { if (project === 'torqva' && status?.infrastructure?.default_env) setEnv((e) => (e && tree?.environments?.[e] ? e : status.infrastructure.default_env)); }, [status?.infrastructure?.default_env, project, tree?.environments]);   // eslint-disable-line react-hooks/exhaustive-deps

  // Drafts survive a reload: written 600 ms after the last keystroke.
  useEffect(() => {
    if (!tree) return undefined;
    const t = setTimeout(() => writeDrafts(project, stale ? stale.draft : tree.revision, drafts), 600);   // a stale draft keeps the revision it was made on, across reloads too
    return () => clearTimeout(t);
  }, [drafts, project, tree, stale]);

  const load = useCallback(async (path) => {
    if (loadedRef.current[path]) return draftsRef.current[path] ?? loadedRef.current[path].text;
    if (draftsRef.current[path] !== undefined && !(tree?.files || []).some((f) => f.path === path)) return draftsRef.current[path];
    const r = await api.fwStudioFile(project, path);
    setLoaded((l) => ({ ...l, [path]: r }));
    loadedRef.current = { ...loadedRef.current, [path]: r };
    return draftsRef.current[path] ?? r.text;
  }, [project, tree]);
  const textOf = (path) => drafts[path] ?? loaded[path]?.text ?? '';
  const editable = useCallback((path) => (loadedRef.current[path]?.editable ?? (tree?.files || []).find((f) => f.path === path)?.editable ?? /^(src|include|lib)\//.test(path)), [tree]);
  const setDraft = useCallback((path, text) => setDrafts((d) => {
    const base = loadedRef.current[path]?.text;
    if (base !== undefined && text === base) { const { [path]: _x, ...rest } = d; return rest; }
    return { ...d, [path]: text };
  }), []);

  const open = useCallback(async (path, line, col) => {
    setErr(null);
    try { await load(path); } catch (e) { setErr(e); return; }
    setTabs((t) => (t.includes(path) ? t : [...t, path]));
    setActive(path);
    if (line) setReveal({ path, line, col, n: Date.now() });
  }, [load]);
  useEffect(() => { if (active && !loaded[active] && drafts[active] === undefined) load(active).catch((e) => setErr(e)); }, [active]);   // eslint-disable-line react-hooks/exhaustive-deps
  const close = (path) => setTabs((t) => { const n = t.filter((x) => x !== path); if (active === path) setActive(n[n.length - 1] || ''); return n; });

  const dirtyPaths = Object.keys(drafts);
  const save = useCallback(async () => {
    if (!Object.keys(draftsRef.current).length) return true;
    setBusy('save'); setErr(null);
    try {
      const out = await api.fwStudioSave(project, { files: draftsRef.current, expect_revision: (stale ? stale.draft : tree?.revision) ?? null });   // a stale draft is checked against the revision it was made on, so the backend refuses it
      const snap = draftsRef.current;
      setLoaded((l) => { const n = { ...l }; for (const [p, t] of Object.entries(snap)) n[p] = { ...(l[p] || { editable: true }), path: p, text: t, origin: 'workspace' }; return n; });
      setDrafts({}); setStale(null); setSaved({ revision: out.revision, at: Date.now() });
      writeDrafts(project, out.revision, {});
      await loadTree();
      return true;
    } catch (e) { setErr(e); return false; } finally { setBusy(''); }
  }, [project, tree, stale, loadTree]);

  const createFile = () => {
    const p = newPath.trim();
    if (!p) return;
    setDrafts((d) => ({ ...d, [p]: '' }));
    setLoaded((l) => ({ ...l, [p]: { path: p, text: '', editable: true, origin: 'new' } }));
    setTabs((t) => (t.includes(p) ? t : [...t, p])); setActive(p); setNewPath('');
  };
  const removeFile = async (path) => {
    setErr(null);
    try { await api.fwStudioSave(project, { files: { [path]: null }, expect_revision: tree?.revision ?? null }); setDrafts((d) => { const { [path]: _x, ...r } = d; return r; }); close(path); await loadTree(); } catch (e) { setErr(e); }
  };
  const resetFile = async (path) => {
    setErr(null);
    try { await api.fwStudioReset(project, path); setDrafts((d) => { const { [path]: _x, ...r } = d; return r; }); setLoaded((l) => { const { [path]: _x, ...r } = l; return r; }); await loadTree(); await load(path); } catch (e) { setErr(e); }
  };

  const start = async (kind) => {
    setBusy(kind); setErr(null);
    try {
      if (!(await save())) return;
      const j = kind === 'build_flash' ? await api.fwBuildFlash({ env, method: 'auto', device_id: status?.device?.device_id || '' }) : await api.fwBuild({ project, env: project === 'torqva' ? env : '' });
      setJob(null); setJobId(j.id); setBottom('problems'); setBottomOpen(true); reloadStatus();
    } catch (e) { setErr(e); } finally { setBusy(''); }
  };

  // The build file (platformio.ini) is part of the project the operator sees, read-only; the backend lists it apart from the editable source.
  const allFiles = useMemo(() => {
    const have = new Set((tree?.files || []).map((f) => f.path));
    return [...(tree?.build_files || []).filter((p) => !have.has(p)).map((p) => ({ path: p, editable: false, state: 'repository', size: 0 })), ...(tree?.files || [])];
  }, [tree]);
  const diagnostics = useMemo(() => (job?.diagnostics || []), [job]);
  const known = useMemo(() => new Set(allFiles.map((f) => f.path)), [allFiles]);
  const markers = useMemo(() => diagnostics.filter((d) => d.file === active), [diagnostics, active]);
  const errors = diagnostics.filter((d) => /error/.test(d.severity)).length;
  const running = (status?.active || []).length > 0 && !isTerminal(job);
  const infra = status?.infrastructure || {};
  const toolchain = project === 'torqva' ? infra.torqva : infra.experiment;
  const toolOk = !!toolchain?.available;
  const noDevice = !status?.device?.connected;
  const envs = tree?.environments || {};
  const cur = tabs.includes(active) ? active : '';
  const readOnly = !admin || !editable(cur);
  const why = !admin ? 'Building firmware needs the admin role.' : !toolOk ? (project === 'torqva' ? `PlatformIO is not available: ${toolchain?.error || 'not installed'}` : `Docker is required for isolated experiment builds: ${toolchain?.error || 'not available'}`) : running ? 'A firmware operation is already running.' : '';
  const flashWhy = why || (noDevice ? 'Connect the board in the Hardware Manager to flash it. You can still Build.' : !status?.signing?.ready ? `Signing is not ready: ${status?.signing?.detail || ''}` : '');
  const art = job?.artifact;
  const downloadArtifact = async () => {
    try { const b = await api.fwExperimentArtifact(art.sha256); const u = URL.createObjectURL(b); const a = document.createElement('a'); a.href = u; a.download = `experiment-${art.sha256.slice(0, 12)}.bin`; a.click(); setTimeout(() => URL.revokeObjectURL(u), 1000); } catch (e) { setErr(e); }
  };

  return (
    <div className="fw-ed" data-testid="fw-editor">
      <div className="fw-toolbar" role="toolbar" aria-label="Code editor actions">
        <label className="fw-inline">Project
          <select value={project} onChange={(e) => { if (!dirtyPaths.length || window.confirm('Unsaved drafts of this project stay in this browser. Switch project?')) setProject(e.target.value); }} data-testid="fw-project" aria-label="Project">
            <option value="torqva">TORQVA Project (motor firmware)</option><option value="experiment">Experiment Project (build only)</option>
          </select></label>
        {project === 'torqva' && (
          <label className="fw-inline">Environment
            <select value={env} onChange={(e) => setEnv(e.target.value)} data-testid="fw-env" aria-label="PlatformIO environment">
              {Object.entries(envs).map(([k, v]) => <option key={k} value={k}>{v.label || k}</option>)}
            </select></label>)}
        <span className="fw-spacer" />
        {dirtyPaths.length > 0 && <Pill tone="warn">{dirtyPaths.length} unsaved</Pill>}
        {saved && !dirtyPaths.length && <span className="tq-small fw-ok" role="status">Saved as revision {saved.revision}</span>}
        <button type="button" className="tq-btn" onClick={save} disabled={!admin || !dirtyPaths.length || !!busy} data-testid="fw-save"><Save size={14} aria-hidden="true" />Save</button>
        <button type="button" className="tq-btn" onClick={() => start('build')} disabled={!!why || !!busy} title={why} data-testid="fw-build"><Hammer size={14} aria-hidden="true" />Build</button>
        {project === 'torqva' && (
          <ConfirmButton onConfirm={() => start('build_flash')} disabled={!!flashWhy || !!busy} icon={Rocket} testid="fw-build-flash" confirmLabel="Confirm: build and flash the board">Build &amp; Flash</ConfirmButton>)}
      </div>
      <div className="fw-ctxline">
        <span className="tq-small tq-muted" data-testid="fw-ctx" title="The board this editor would flash">
          {status?.device?.connected ? `${status.device.device_id} · firmware ${status.device.firmware || '?'} · ${status.device.transport?.kind === 'wifi' ? 'Wi-Fi' : status.device.transport?.kind === 'usb' ? 'USB' : '—'}` : 'No device connected'}
          {status?.signing?.ready ? ' · signing ready' : ` · signing ${(status?.signing?.state || 'unknown').replaceAll('_', ' ').toLowerCase()}`}</span>
        {(why || (project === 'torqva' && flashWhy)) && <span className="tq-small fw-hint" data-testid="fw-action-why">{project === 'torqva' ? flashWhy || why : why}</span>}
      </div>
      {project === 'experiment' && <AlertPanel tone="info" title="Experiment project" role="note" testid="fw-experiment-note">Built in an isolated container (no network, limited memory and processes). The result is never stored as a release and never flashed to the rig's motor firmware.
        {art && <> <button type="button" className="tq-btn tq-small" onClick={downloadArtifact} data-testid="fw-artifact">Download image ({kb(art.size)})</button></>}</AlertPanel>}
      {stale && <AlertPanel tone="warn" title="Drafts made against an older revision" role="note">Your saved drafts were written when the workspace was at revision {stale.draft}; it is now at {stale.now}. Save refuses to overwrite a newer revision. Discard the drafts, or choose to overwrite the newer revision with them.
        <button type="button" className="tq-btn tq-small" onClick={async () => { setDrafts({}); setStale(null); writeDrafts(project, tree.revision, {}); }}>Discard drafts</button>
        <button type="button" className="tq-btn tq-small" data-testid="fw-stale-overwrite" onClick={() => setStale(null)}>Overwrite revision {stale.now} with my drafts</button></AlertPanel>}
      <ErrorBox error={err || treeErr} />
      {err?.status === 409 && <p className="tq-small"><button type="button" className="tq-btn tq-small" onClick={() => { setErr(null); loadTree(); }}>Reload workspace</button></p>}

      <div className="fw-workbench">
        <aside className="fw-explorer" aria-label="Explorer">
          <Tabs tabs={SIDE} value={side} onChange={setSide} label="Editor side panel" idBase="fw-side" />
          <TabPanel tab={side} idBase="fw-side">
          {side === 'files' && (
            <div className="fw-side" data-testid="fw-files">
              {!tree ? <Empty loading>Reading the source tree…</Empty> : groupFiles(allFiles).map(([dir, list]) => (
                <div key={dir || '.'} className="fw-dir">
                  <div className="fw-dirname">{dir || 'project'}</div>
                  <ul>{list.map((f) => (
                    <li key={f.path}>
                      <button type="button" className={`fw-file ${active === f.path ? 'is-on' : ''}`} onClick={() => open(f.path)} data-testid={`fw-open-${f.path}`}>
                        <span>{f.path.slice(f.path.lastIndexOf('/') + 1)}</span>
                        {drafts[f.path] !== undefined && <i className="fw-dot" title="unsaved draft" aria-label="unsaved draft" />}
                        {f.state !== 'repository' && <small>{f.state}</small>}
                        {!f.editable && <small>read-only</small>}
                      </button>
                    </li>))}</ul>
                </div>))}
              {admin && (
                <form className="fw-row fw-new" onSubmit={(e) => { e.preventDefault(); createFile(); }}>
                  <input type="text" value={newPath} onChange={(e) => setNewPath(e.target.value)} placeholder="src/new_file.cpp" aria-label="New file path" spellCheck={false} data-testid="fw-newpath" />
                  <button type="submit" className="tq-btn tq-small" disabled={!newPath.trim()} aria-label="Create file"><FilePlus2 size={13} aria-hidden="true" /></button>
                </form>)}
              {tree?.load_problem && <p className="tq-small fw-hint">{tree.load_problem}</p>}
            </div>)}
          {side === 'search' && tree && <SearchPanel files={allFiles.filter((f) => !/deleted/.test(f.state))} editable={editable} load={load} textOf={textOf} setDraft={setDraft} open={open} />}
          {side === 'settings' && tree && <SettingsPanel project={project} tree={tree} admin={admin} onSaved={loadTree} />}
          {side === 'revisions' && <RevisionsPanel project={project} revision={tree?.revision} />}
          </TabPanel>
        </aside>

        <section className="fw-center" aria-label="Editor">
          <div className="fw-tabs" role="tablist" aria-label="Open files">
            {tabs.map((p) => (
              <span key={p} className={`fw-tab ${p === cur ? 'is-on' : ''}`}>
                <button type="button" role="tab" aria-selected={p === cur} onClick={() => setActive(p)}>{p.slice(p.lastIndexOf('/') + 1)}{drafts[p] !== undefined ? ' ●' : ''}</button>
                <button type="button" className="fw-x" aria-label={`Close ${p}`} onClick={() => close(p)}><X size={11} aria-hidden="true" /></button>
              </span>))}
          </div>
          <div className="fw-pane" data-testid="fw-pane">
            {cur ? (
              <>
                <div className="fw-pathbar"><code>{cur}</code>
                  {loaded[cur]?.origin === 'workspace' && <Pill tone="info">modified</Pill>}{readOnly && <Pill tone="off">read-only</Pill>}
                  {admin && (loaded[cur]?.origin === 'workspace' || tree?.files?.find((f) => f.path === cur)?.state === 'modified') && !drafts[cur] && <button type="button" className="tq-btn tq-small" onClick={() => resetFile(cur)}>Reset to repository</button>}
                  {admin && !readOnly && tree?.files?.find((f) => f.path === cur)?.state === 'new' && <ConfirmButton className="tq-btn tq-small" onConfirm={() => removeFile(cur)} confirmLabel="Confirm delete">Delete file</ConfirmButton>}
                </div>
                <div className="fw-monaco"><CodePane path={`${project}/${cur}`} value={textOf(cur)} language={languageOf(cur)} readOnly={readOnly} dark={dark} onSave={save}
                  onChange={(v) => !readOnly && setDraft(cur, v)} markers={markers} reveal={reveal && reveal.path === cur ? reveal : null} /></div>
              </>) : <Empty>Open a file from the explorer.</Empty>}
          </div>
        </section>
      </div>

      <section className={`fw-bottom ${bottomOpen ? 'is-open' : ''}`} aria-label="Build output" data-testid="fw-bottom">
        <div className="fw-bottom-head">
          <Tabs tabs={BOTTOM.map((t) => (t.key === 'problems' ? { ...t, count: diagnostics.length || undefined } : t))} value={bottom} onChange={(k) => { setBottom(k); setBottomOpen(true); }} label="Output panels" idBase="fw-bot" />
          {errors > 0 && <Pill tone="crit">{errors} error{errors > 1 ? 's' : ''}</Pill>}
          <span className="fw-spacer" />
          <button type="button" className="tq-btn tq-small" onClick={() => setBottomOpen((o) => !o)} aria-expanded={bottomOpen} aria-label={bottomOpen ? 'Collapse output' : 'Expand output'} data-testid="fw-bottom-toggle">
            {bottomOpen ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronUp size={14} aria-hidden="true" />}</button>
        </div>
        <div className="fw-bottom-body" hidden={!bottomOpen} role="tabpanel" id={`fw-bot-${bottom}-panel`} aria-labelledby={`fw-bot-${bottom}`}>
            {jobId && <div className={bottom === 'problems' || bottom === 'output' ? '' : 'fw-hide'}><JobPanel jobId={jobId} admin={admin} onJob={setJob} onDone={reloadStatus} onClose={() => { setJobId(null); setJob(null); }} /></div>}
            {bottomOpen && bottom === 'problems' && (diagnostics.length ? (
              <ul className="fw-problems" aria-label="Problems" data-testid="fw-problems">
                {diagnostics.map((d, i) => (
                  <li key={`${d.file}:${d.line}:${i}`} className={`is-${/error/.test(d.severity) ? 'err' : d.severity === 'warning' ? 'warn' : 'note'}`}>
                    {known.has(d.file) ? <button type="button" onClick={() => open(d.file, d.line, d.col)} data-testid="fw-problem"><AlertTriangle size={12} aria-hidden="true" /><code>{d.file}:{d.line}:{d.col}</code> <span>{d.message}</span></button>
                      : <span><AlertTriangle size={12} aria-hidden="true" /><code>{d.file}:{d.line}</code> <span>{d.message}</span></span>}
                  </li>))}
              </ul>) : <p className="tq-small tq-muted">{job ? (isTerminal(job) ? 'The build reported no errors or warnings.' : 'No diagnostics yet.') : 'Build to see compiler errors and warnings here; each one opens its file at the line.'}</p>)}
            {bottomOpen && bottom === 'output' && <pre className="fw-log" aria-label="Build output" data-testid="fw-output">{(job?.logs || []).join('\n') || 'No output yet.'}</pre>}
            {bottomOpen && bottom === 'comms' && <WirelessSerialMonitor />}
            {bottomOpen && job?.memory?.flash_pct != null && bottom !== 'comms' && <p className="tq-small tq-muted" data-testid="fw-memory">Flash {job.memory.flash_pct}% ({kb(job.memory.flash_used_bytes)}) · RAM {job.memory.ram_pct}% ({kb(job.memory.ram_used_bytes)}){job.built_in_s ? ` · built in ${job.built_in_s} s` : ''}</p>}
          </div>
      </section>
      <Disclosure summary="AI assistant (advisory only)" testid="fw-ai">
        <FirmwareAssistantPanel context={diagnostics.slice(0, 20).map((d) => `${d.file}:${d.line}: ${d.severity}: ${d.message}`).join('\n')} defaultTask="compile_error" />
      </Disclosure>
    </div>);
}
