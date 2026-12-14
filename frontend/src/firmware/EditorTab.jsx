// Code Editor: the firmware's real PlatformIO tree (src, include, lib, test, platformio.ini) in Monaco. Edits are drafts in this browser (saved automatically)
// until Save writes them to the backend's workspace as a new source revision. Build and Build & Flash save the LATEST editor text first, check the backend's echo of what it
// stored, and only then start the real build. The repository is never modified: the backend keeps your changes as an overlay on it.
//
// One source of truth: the text lives in the source store (fwSource.js), which also owns the Monaco models. Save, Build and Build & Flash read the live model text through
// it; React state only mirrors it for display. See fwSource.js for why the controlled-value design of @monaco-editor/react was replaced.
import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { AlertTriangle, Check, ChevronDown, ChevronUp, Copy, FilePlus2, FileText, Hammer, History as HistoryIcon, PanelLeftClose, PanelLeftOpen, Rocket, Save, Search, Settings2, Upload, X } from 'lucide-react';
import { api } from '../shared/api.js';
import { AlertPanel, ConfirmButton, Disclosure, Empty, Pill, TabPanel, Tabs } from '../components/components.jsx';
import { FirmwareAssistantPanel, WirelessSerialMonitor } from '../device/wirelessWorkspace.jsx';
import { CodePane } from './CodePane.jsx';
import { EditorStatus } from './EditorStatus.jsx';
import { RevisionsPanel, SearchPanel, SettingsPanel } from './EditorPanels.jsx';
import { FwError } from './FwError.jsx';
import { JobPanel } from './JobPanel.jsx';
import { Resizer, usePersistedSize } from './Resizer.jsx';
import { createSourceStore } from './fwSource.js';
import { SOURCE_EXTS, checkEcho, checkImportText, identityOf, identityOfAsync, pathProblem } from './fwText.js';
import { groupFiles, isTerminal, kb, languageOf, sortDiagnostics } from './fwUtil.js';

const DRAFT_PREFIX = 'torqva.firmware.drafts.v2.';
const readDrafts = (project) => { try { const d = JSON.parse(window.localStorage.getItem(DRAFT_PREFIX + project) || 'null'); return d && typeof d.files === 'object' ? d : null; } catch { return null; } };
const writeDrafts = (project, revision, files) => {
  try { if (Object.keys(files).length) window.localStorage.setItem(DRAFT_PREFIX + project, JSON.stringify({ revision, files })); else window.localStorage.removeItem(DRAFT_PREFIX + project); } catch { /* storage unavailable: drafts live in memory only */ }
};
const SIDE = [{ key: 'files', label: 'Files', icon: FileText }, { key: 'search', label: 'Search', icon: Search }, { key: 'settings', label: 'Build', icon: Settings2 }, { key: 'revisions', label: 'Revisions', icon: HistoryIcon }];
const BOTTOM = [{ key: 'problems', label: 'Problems' }, { key: 'output', label: 'Output' }, { key: 'comms', label: 'Communication' }];
const settle = () => new Promise((r) => setTimeout(r, 0));            // lets a paste/keystroke that is still being delivered reach the editor model before the text is read
// Panel sizes and the explorer's open state are kept in this browser (localStorage), so the layout survives a reload.
export const SIDE_SIZE = { key: 'torqva.fw.side.w', def: 264, min: 190, max: 560 };
export const BOTTOM_SIZE = { key: 'torqva.fw.bottom.h', def: 230, min: 90, max: 640 };
export const SIDE_OPEN_KEY = 'torqva.fw.side.open';
const readSideOpen = () => { try { return window.localStorage.getItem(SIDE_OPEN_KEY) !== '0'; } catch { return true; } };
const PROBE_KEY = 'torqva.fwprobe';
const probeOn = () => { try { return window.localStorage.getItem(PROBE_KEY) === '1'; } catch { return false; } };

export function EditorTab({ status, admin, jobId, setJobId, reloadStatus, dark }) {
  const [project, setProject] = useState('torqva');
  const [tree, setTree] = useState(null);
  const [treeErr, setTreeErr] = useState(null);
  const [loaded, setLoaded] = useState({});                    // path -> { editable, origin, bytes, lines, sha256 } (the text itself is in the store)
  const [stored, setStored] = useState({});                    // path -> { bytes, lines, sha256 } the backend echoed for the last save of it
  const [stale, setStale] = useState(null);                    // a draft made against another revision
  const [tabs, setTabs] = useState([]);
  const [active, setActive] = useState('');
  const [side, setSide] = useState('files');
  const [bottom, setBottom] = useState('problems');
  const [bottomOpen, setBottomOpen] = useState(false);
  const [sideOpen, setSideOpenRaw] = useState(readSideOpen);
  const setSideOpen = (v) => { setSideOpenRaw(v); try { if (v) window.localStorage.removeItem(SIDE_OPEN_KEY); else window.localStorage.setItem(SIDE_OPEN_KEY, '0'); } catch { /* not persisted */ } };
  const [sideW, setSideW, resetSideW] = usePersistedSize(SIDE_SIZE.key, SIDE_SIZE.def, SIDE_SIZE.min, SIDE_SIZE.max);
  const [bottomH, setBottomH, resetBottomH] = usePersistedSize(BOTTOM_SIZE.key, BOTTOM_SIZE.def, BOTTOM_SIZE.min, BOTTOM_SIZE.max);
  const [copied, setCopied] = useState(false);
  const [env, setEnv] = useState('');
  const [saving, setSaving] = useState(false);
  const [starting, setStarting] = useState('');
  const [err, setErr] = useState(null);
  const [note, setNote] = useState('');
  const [saved, setSaved] = useState(null);
  const [job, setJob] = useState(null);
  const [reveal, setReveal] = useState(null);
  const [newPath, setNewPath] = useState('');
  const store = useRef(null);
  if (!store.current) store.current = createSourceStore();
  const src = store.current;
  const snap = useSyncExternalStore(src.subscribe, src.getSnapshot);
  const drafts = snap.draft;
  const busy = starting || (saving ? 'save' : '');

  // Values the asynchronous save path needs; assigned as soon as they change, not by a render.
  const revRef = useRef(null);                                 // the workspace revision this editor last saw
  const staleRef = useRef(null);
  staleRef.current = stale;
  const epoch = useRef(0);                                     // a project switch invalidates every fetch that is still in flight
  const inflight = useRef(new Map());
  const chain = useRef(Promise.resolve());                     // saves run one after another
  const savingCount = useRef(0);
  const startRef = useRef(false);
  const payloads = useRef([]);                                 // the last save requests (test probe)
  const fileInput = useRef(null);

  const loadTree = useCallback(async (p = project) => {
    try { const t = await api.fwStudioTree(p); setTree(t); setTreeErr(null); revRef.current = t.revision; return t; } catch (e) { setTreeErr(e); return null; }
  }, [project]);

  const fetchBase = useCallback(async (path, { discardDraft = false } = {}) => {
    const my = epoch.current;
    const r = await api.fwStudioFile(project, path);
    if (my !== epoch.current) return null;                     // the project changed while this was in flight
    src.setBase(path, r.text ?? '', { discardDraft });
    setLoaded((l) => ({ ...l, [path]: { path, editable: r.editable, origin: r.origin, bytes: r.bytes, lines: r.lines, sha256: r.sha256 } }));
    setStored((s) => { if (!(path in s)) return s; const { [path]: _x, ...rest } = s; return rest; });
    return r;
  }, [project, src]);

  useEffect(() => {
    let live = true;
    epoch.current += 1; inflight.current = new Map();
    src.clear(); src.setProject(project);
    setTree(null); setLoaded({}); setStored({}); setTabs([]); setActive(''); setJob(null); setErr(null); setNote(''); setSaved(null); setStale(null); revRef.current = null;
    api.fwStudioTree(project).then((t) => {
      if (!live) return;
      setTree(t); setTreeErr(null); revRef.current = t.revision;
      const d = readDrafts(project);
      if (d && Object.keys(d.files).length) {
        for (const [p, text] of Object.entries(d.files)) if (typeof text === 'string') src.create(p, text);
        if (d.revision !== t.revision) setStale({ draft: d.revision, now: t.revision });
        // Fetch the stored text of every restored draft: a draft that equals it disappears, and the unsaved count is exact from the start.
        (async () => { for (const p of Object.keys(d.files)) { if (!live) return; if (t.files.some((f) => f.path === p)) { try { await fetchBase(p); } catch { /* shown when the file is opened */ } } } })();
      }
      const main = t.files.find((f) => f.path === 'src/main.cpp') || t.files.find((f) => f.editable) || t.files[0];
      if (main) { setTabs([main.path]); setActive(main.path); }
      setEnv((e) => (e && t.environments?.[e] ? e : Object.keys(t.environments || {})[0] || ''));
    }).catch((e) => live && setTreeErr(e));
    return () => { live = false; };
  }, [project]);   // eslint-disable-line react-hooks/exhaustive-deps
  // The environment follows what the connected board has (the backend's recommendation: the Edge AI build for a board that runs the model, the Wi-Fi build for a Wi-Fi link) until the operator picks one.
  const envPicked = useRef(false);
  const recommended = project === 'torqva' ? status?.infrastructure?.recommended_env : '';
  const boardLinked = !!(status?.device?.connected && status?.device?.handshake);   // without a board the recommendation is only the rig default, not what a board runs
  useEffect(() => {
    if (project !== 'torqva' || !tree?.environments) return;
    const want = (!envPicked.current && recommended && tree.environments[recommended]) ? recommended : status?.infrastructure?.default_env;
    if (want) setEnv((e) => ((envPicked.current && e && tree.environments[e]) ? e : want));
  }, [recommended, status?.infrastructure?.default_env, project, tree?.environments]);   // eslint-disable-line react-hooks/exhaustive-deps

  // Drafts survive a reload: written 600 ms after the last change, and at once when the page is hidden or this tab is left.
  const persist = useRef(null);
  persist.current = () => { if (tree) writeDrafts(project, stale ? stale.draft : tree.revision, src.drafts()); };   // a stale draft keeps the revision it was made on, across reloads too
  useEffect(() => {
    if (!tree) return undefined;
    const t = setTimeout(() => persist.current(), 600);
    return () => clearTimeout(t);
  }, [drafts, project, tree, stale]);
  useEffect(() => {
    const flush = () => persist.current?.();
    window.addEventListener('pagehide', flush);
    return () => { window.removeEventListener('pagehide', flush); flush(); src.clear(); };   // leaving the tab: the drafts are written first, then the models are disposed
  }, [src]);

  const inTree = useCallback((path) => (tree?.files || []).some((f) => f.path === path), [tree]);
  const load = useCallback(async (path) => {
    if (src.hasBase(path) || (src.known(path) && !inTree(path))) return src.liveTextOf(path);
    let p = inflight.current.get(path);
    if (!p) { p = fetchBase(path).finally(() => inflight.current.delete(path)); inflight.current.set(path, p); }
    await p;
    return src.liveTextOf(path);
  }, [src, inTree, fetchBase]);
  const editable = useCallback((path) => (loaded[path]?.editable ?? (tree?.files || []).find((f) => f.path === path)?.editable ?? /^(src|include|lib)\//.test(path)), [tree, loaded]);

  const open = useCallback(async (path, line, col) => {
    setErr(null);
    try { await load(path); } catch (e) { setErr(e); return; }
    setTabs((t) => (t.includes(path) ? t : [...t, path]));
    setActive(path);
    if (line) setReveal({ path, line, col, n: Date.now() });
  }, [load]);
  useEffect(() => { if (active && !src.known(active)) load(active).catch((e) => setErr(e)); }, [active]);   // eslint-disable-line react-hooks/exhaustive-deps
  const close = (path) => setTabs((t) => { const n = t.filter((x) => x !== path); if (active === path) setActive(n[n.length - 1] || ''); return n; });

  const dirtyPaths = Object.keys(drafts);

  // --- Save: serialised; always the live text; the backend's echo is verified; text typed while the request is in flight stays a draft -----------------------------------------
  const doSave = useCallback(async (allowShrink = []) => {
    await settle();
    const text = src.snapshotDirty();                          // read from the live Monaco models
    const paths = Object.keys(text);
    if (!paths.length) return true;
    setErr(null);
    const meta = {};
    for (const p of paths) meta[p] = await identityOfAsync(text[p]);
    const revision = (staleRef.current ? staleRef.current.draft : revRef.current) ?? null;   // a stale draft is checked against the revision it was made on, so the backend refuses it
    const body = { files: text, expect_revision: revision,
      expect_bytes: Object.fromEntries(paths.map((p) => [p, meta[p].bytes])), expect_lines: Object.fromEntries(paths.map((p) => [p, meta[p].lines])),
      expect_sha256: Object.fromEntries(paths.map((p) => [p, meta[p].sha256])), allow_shrink: allowShrink };
    payloads.current = [...payloads.current, ...paths.map((p) => ({ path: p, ...identityOf(body.files[p]), at: Date.now(), revision }))].slice(-20);
    try {
      const out = await api.fwStudioSave(project, body);
      const problems = checkEcho(meta, out);
      if (problems.length) throw Object.assign(new Error(problems.join(' ')), { code: 'INCOMPLETE_TRANSFER' });   // the same failure the backend reports, detected here from its echo
      src.commit(text);
      revRef.current = out.revision ?? revRef.current;
      setStored((s) => ({ ...s, ...Object.fromEntries(paths.map((p) => [p, out.stored?.[p] ? { bytes: out.stored[p].bytes, lines: out.stored[p].lines ?? meta[p].lines, sha256: out.stored[p].sha256 } : meta[p]])) }));
      setLoaded((l) => { const n = { ...l }; for (const p of paths) n[p] = { ...(l[p] || { editable: true }), path: p, origin: 'workspace', bytes: meta[p].bytes, lines: meta[p].lines, sha256: meta[p].sha256 }; return n; });
      staleRef.current = null; setStale(null); setSaved({ revision: out.revision, at: Date.now() });
      const notes = [...(out.bom_stripped?.length ? [`A byte order mark was removed from ${out.bom_stripped.join(', ')}.`] : []), ...(out.eol_converted?.length ? [`Line endings were converted to LF in ${out.eol_converted.join(', ')}.`] : []), ...(out.warnings || [])];
      setNote(notes.join(' '));
      writeDrafts(project, out.revision, src.drafts());
      await loadTree();
      return true;
    } catch (e) {
      if (e && e.code === 'LARGE_SHRINK' && window.confirm(`${e.message}\n\nSave it anyway?`)) {
        const named = paths.filter((p) => String(e.message).includes(p));
        return doSave(named.length ? named : paths);
      }
      setErr(e); return false;                                  // every failure keeps the drafts untouched
    }
  }, [project, src, loadTree]);
  const save = useCallback((allowShrink = []) => {
    const run = async () => {
      savingCount.current += 1; setSaving(true);
      try { return await doSave(allowShrink); } finally { savingCount.current -= 1; if (!savingCount.current) setSaving(false); }
    };
    const p = chain.current.then(run, run);
    chain.current = p.catch(() => {});
    return p;
  }, [doSave]);

  // --- Files ------------------------------------------------------------------------------------------------------------------------------------------------------------
  const createFile = () => {
    const p = newPath.trim();
    if (!p) return;                                            // an empty path does nothing
    const bad = pathProblem(p);
    if (bad) { setErr(new Error(bad)); return; }
    if (inTree(p) || src.known(p)) { setNewPath(''); open(p); return; }
    setErr(null);
    src.create(p, '');
    setLoaded((l) => ({ ...l, [p]: { path: p, editable: true, origin: 'new' } }));
    setTabs((t) => (t.includes(p) ? t : [...t, p])); setActive(p); setNewPath('');
  };
  const removeFile = async (path) => {
    setErr(null);
    try {
      if (inTree(path)) { const out = await api.fwStudioSave(project, { files: { [path]: null }, expect_revision: revRef.current }); revRef.current = out?.revision ?? revRef.current; }
      src.forget(path); close(path); await loadTree();
    } catch (e) { setErr(e); }
  };
  const resetFile = async (path) => {
    setErr(null);
    try { const out = await api.fwStudioReset(project, path, revRef.current); revRef.current = out?.revision ?? revRef.current; await loadTree(); await fetchBase(path, { discardDraft: true }); } catch (e) { setErr(e); }
  };

  /** Import a .c/.cpp/.h/.hpp file from the operator's disk: a draft of the matching file (replacing its text) or of a new file when the name is not in the project. */
  const importFile = (file) => {
    if (!file) return;
    setErr(null); setNote('');
    const reader = new FileReader();
    reader.onerror = () => setErr(new Error(`${file.name} could not be read: ${reader.error?.message || 'unknown error'}`));
    reader.onload = async () => {
      const checked = checkImportText(file.name, String(reader.result ?? ''), file.size);
      if (checked.error) { setErr(new Error(checked.error)); return; }
      const names = [...new Set([...(tree?.files || []).map((f) => f.path), ...src.dirtyPaths()])];
      const same = names.filter((p) => p.slice(p.lastIndexOf('/') + 1) === file.name);
      const target = same.includes(active) ? active : same.length === 1 ? same[0] : same.length > 1 ? (same.find((p) => editable(p)) || same[0]) : `${/\.(h|hpp)$/i.test(file.name) ? 'include' : 'src'}/${file.name}`;
      const bad = pathProblem(target);
      if (bad) { setErr(new Error(bad)); return; }
      const exists = inTree(target) || src.known(target);
      if (exists && !editable(target)) { setErr(new Error(`${target} is read-only: imported text cannot replace it`)); return; }
      try {
        if (exists) await load(target); else { src.create(target, ''); setLoaded((l) => ({ ...l, [target]: { path: target, editable: true, origin: 'new' } })); }
        src.replace(target, checked.text);
        setTabs((t) => (t.includes(target) ? t : [...t, target])); setActive(target);
        const id = identityOf(checked.text);
        setNote(src.dirtyPaths().includes(target)
          ? `Imported ${file.name} into ${target} (${id.bytes} bytes, ${id.lines} lines). It is an unsaved draft: Save writes it; Undo restores the previous text.`
          : `Imported ${file.name}: it is identical to the stored text of ${target}, so there is nothing to save.`);
      } catch (e) { setErr(e); }
    };
    reader.readAsText(file, 'UTF-8');
  };

  /** After a revision restore the workspace files changed under the editor: re-read every file the editor holds and write it into its model. */
  const afterRestore = async (out) => {
    revRef.current = out?.revision ?? revRef.current; staleRef.current = null; setStale(null);
    const t = await loadTree();
    const changed = new Set(out?.changed || []);
    const have = Object.keys(src.getSnapshot().base);
    for (const p of have) {
      const listed = (t?.files || []).some((f) => f.path === p);
      if (!listed) { src.forget(p); setTabs((ts) => ts.filter((x) => x !== p)); setActive((a) => (a === p ? '' : a)); continue; }
      try { await fetchBase(p, { discardDraft: changed.has(p) }); } catch (e) { setErr(e); }
    }
    setSaved({ revision: out?.revision, at: Date.now() });
  };

  // --- Build / Build & Flash: save the latest text first, then start ---------------------------------------------------------------------------------------------------------
  const start = async (kind) => {
    if (startRef.current) return;
    startRef.current = true; setStarting(kind); setErr(null);
    try {
      let ok = await save();
      for (let i = 0; ok && src.dirtyPaths().length && i < 2; i += 1) ok = await save();   // text typed while the previous save was running
      if (!ok) return;                                         // a failed save never starts a build
      if (src.dirtyPaths().length) { setErr(new Error('The editor text kept changing while it was saved; nothing was built. Save, then build again.')); return; }
      const j = kind === 'build_flash' ? await api.fwBuildFlash({ env, method: 'auto', device_id: status?.device?.device_id || '' }) : await api.fwBuild({ project, env: project === 'torqva' ? env : '' });
      setJob(null); setJobId(j.id); setBottom('problems'); setBottomOpen(true); reloadStatus();
    } catch (e) { setErr(e); } finally { startRef.current = false; setStarting(''); }
  };

  // --- Probe for the browser tests (only when localStorage['torqva.fwprobe'] === '1') ----------------------------------------------------------------------------------
  useEffect(() => {
    if (!probeOn()) return undefined;
    const tuple = (t) => (t == null ? null : identityOf(t));
    window.__torqvaFwProbe = {
      model: (path) => (src.hasModel(path) ? tuple(src.liveTextOf(path)) : null),
      state: (path) => tuple(src.known(path) ? src.textOf(path) : null),
      get payloads() { return payloads.current; },
      get reconciled() { return src.stats.reconciled; },
    };
    return () => { delete window.__torqvaFwProbe; };
  }, [src]);

  // The build file (platformio.ini) is part of the project the operator sees, read-only; the backend lists it apart from the editable source.
  const allFiles = useMemo(() => {
    const have = new Set((tree?.files || []).map((f) => f.path));
    const extra = Object.keys(drafts).filter((p) => !have.has(p)).map((p) => ({ path: p, editable: true, state: 'new', size: 0 }));   // a new file not saved yet
    return [...(tree?.build_files || []).filter((p) => !have.has(p)).map((p) => ({ path: p, editable: false, state: 'repository', size: 0 })), ...(tree?.files || []), ...extra];
  }, [tree, drafts]);
  const diagnostics = useMemo(() => sortDiagnostics(job?.diagnostics || []), [job]);   // errors, own warnings, notes, third-party library warnings
  const known = useMemo(() => new Set(allFiles.map((f) => f.path)), [allFiles]);
  const markers = useMemo(() => diagnostics.filter((d) => d.file === active), [diagnostics, active]);
  const errors = diagnostics.filter((d) => /error/.test(d.severity)).length;
  const lost = (project === 'torqva' && status?.infrastructure?.feature_loss?.[env]) || [];
  const warnings = diagnostics.filter((d) => d.severity === 'warning').length;
  const libWarnings = diagnostics.filter((d) => d.severity === 'warning' && d.origin === 'library').length;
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
  const curKnown = !!cur && src.known(cur);
  const curText = cur ? src.textOf(cur) : '';
  const curStored = !cur ? null : stored[cur] || (loaded[cur]?.sha256 ? { bytes: loaded[cur].bytes, lines: loaded[cur].lines, sha256: loaded[cur].sha256 } : src.hasBase(cur) ? identityOf(src.baseOf(cur)) : null);

  const envLabel = (k) => envs[k]?.label || k;
  const copyOutput = async () => {
    const text = (job?.logs || []).join('\n');
    try { await navigator.clipboard.writeText(text); } catch {
      const ta = document.createElement('textarea'); ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0'; document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); } catch { /* clipboard unavailable */ } ta.remove();
    }
    setCopied(true); setTimeout(() => setCopied(false), 1800);
  };
  const resizeBottom = (n) => { setBottomOpen(true); setBottomH(n); };
  const logLines = job?.logs?.length || 0;
  const importTitle = `Import a source file from this computer (${SOURCE_EXTS.join(', ')}). It replaces the open file of the same name, or becomes a new file; nothing is saved until you press Save.`;

  return (
    <div className="fw-ed" data-testid="fw-editor">
      <div className="fw-toolbar" role="toolbar" aria-label="Code editor actions">
        <div className="fw-tgroup fw-tgroup-target">
          <label className="fw-inline">Project
            <select value={project} onChange={(e) => { if (!dirtyPaths.length || window.confirm('Unsaved drafts of this project stay in this browser. Switch project?')) { persist.current?.(); setProject(e.target.value); } }} data-testid="fw-project" aria-label="Project">
              <option value="torqva">TORQVA Project (motor firmware)</option><option value="experiment">Experiment Project (build only)</option>
            </select></label>
          {project === 'torqva' && (
            <div className="fw-envbox">
              <label className="fw-inline">Environment
                <select value={env} onChange={(e) => { envPicked.current = true; setEnv(e.target.value); }} data-testid="fw-env" aria-label="PlatformIO environment">
                  {Object.entries(envs).map(([k, v]) => <option key={k} value={k}>{v.label || k}{k === recommended ? (boardLinked ? ' (recommended for the connected board)' : ' (rig default)') : ''}</option>)}
                </select></label>
              {recommended && boardLinked && tree?.environments?.[recommended] && (env === recommended
                ? <span className="fw-envnote is-ok tq-small" data-testid="fw-env-note"><Check size={12} aria-hidden="true" />Recommended for the connected board</span>
                : <span className="fw-envnote is-warn tq-small" data-testid="fw-env-note"><AlertTriangle size={12} aria-hidden="true" />The board runs {envLabel(recommended)}</span>)}
            </div>)}
        </div>
        <span className="fw-spacer" />
        <div className="fw-tgroup fw-tgroup-state" aria-live="polite">
          {dirtyPaths.length > 0 && <Pill tone="warn">{dirtyPaths.length} unsaved</Pill>}
          {saved && !dirtyPaths.length && <span className="tq-small fw-ok" role="status">Saved as revision {saved.revision}</span>}
        </div>
        {admin && (
          <div className="fw-tgroup" role="group" aria-label="File">
            <button type="button" className="tq-btn" onClick={() => fileInput.current?.click()} disabled={!!busy} data-testid="fw-import" title={importTitle} aria-label={`Import file (${SOURCE_EXTS.join(', ')})`}><Upload size={14} aria-hidden="true" />Import file</button>
            <input ref={fileInput} type="file" accept={SOURCE_EXTS.join(',')} hidden data-testid="fw-import-input" aria-label="Import a source file"
              onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; importFile(f); }} />
          </div>)}
        <div className="fw-tgroup fw-tgroup-run" role="group" aria-label="Save and build">
          <button type="button" className={`tq-btn fw-act-save ${dirtyPaths.length ? 'is-dirty' : ''}`} onClick={() => save()} disabled={!admin || !dirtyPaths.length || !!busy} data-testid="fw-save" title="Save the editor text as a new source revision (Ctrl+S)"><Save size={14} aria-hidden="true" />Save</button>
          <button type="button" className="tq-btn fw-act-build" onClick={() => start('build')} disabled={!!why || !!busy} title={why || 'Save, then compile the firmware. Nothing is sent to the board.'} data-testid="fw-build"><Hammer size={14} aria-hidden="true" />Build</button>
          {project === 'torqva' && (
            <ConfirmButton className="tq-btn tq-primary fw-act-flash" onConfirm={() => start('build_flash')} disabled={!!flashWhy || !!busy} icon={Rocket} testid="fw-build-flash" confirmLabel={lost.length ? `Confirm: flash a build WITHOUT ${lost.join(' and ')}` : 'Confirm: build and flash the board'}>Build &amp; Flash</ConfirmButton>)}
        </div>
      </div>
      <div className="fw-ctxline">
        <span className="tq-small tq-muted" data-testid="fw-ctx" title="The board this editor would flash">
          {status?.device?.connected ? `${status.device.device_id} · firmware ${status.device.firmware || '?'} · ${status.device.transport?.kind === 'wifi' ? 'Wi-Fi' : status.device.transport?.kind === 'usb' ? 'USB' : '—'}` : 'No device connected'}
          {status?.signing?.ready ? ' · signing ready' : ` · signing ${(status?.signing?.state || 'unknown').replaceAll('_', ' ').toLowerCase()}`}</span>
        {(why || (project === 'torqva' && flashWhy)) && <span className="tq-small fw-hint" data-testid="fw-action-why">{project === 'torqva' ? flashWhy || why : why}</span>}
        {starting && <span className="tq-small tq-muted" role="status" data-testid="fw-starting">{saving ? 'Saving the editor text…' : starting === 'build_flash' ? 'Starting build and flash…' : 'Starting the build…'}</span>}
        {jobId && <span className="tq-small tq-muted" data-testid="fw-job-id">Job <code>{jobId}</code></span>}
      </div>
      {note && <p className="tq-small fw-ok" role="status" data-testid="fw-note">{note}</p>}
      {project === 'torqva' && lost.length > 0 && (
        <AlertPanel tone="warn" title="This build would remove features the board has now" role="alert" testid="fw-feature-loss">
          The selected environment does not contain {lost.join(' and ')}. Flashing it would replace the running firmware with one that lacks {lost.length > 1 ? 'them' : 'it'}.
          {recommended && recommended !== env && <> <button type="button" className="tq-btn tq-small" data-testid="fw-use-recommended" onClick={() => { envPicked.current = false; setEnv(recommended); }}>Use the recommended environment</button></>}
        </AlertPanel>)}
      {project === 'experiment' && <AlertPanel tone="info" title="Experiment project" role="note" testid="fw-experiment-note">Built in an isolated container (no network, limited memory and processes). The result is never stored as a release and never flashed to the rig's motor firmware.
        {art && <> <button type="button" className="tq-btn tq-small" onClick={downloadArtifact} data-testid="fw-artifact">Download image ({kb(art.size)})</button></>}</AlertPanel>}
      {stale && <AlertPanel tone="warn" title="Drafts made against an older revision" role="note">Your saved drafts were written when the workspace was at revision {stale.draft}; it is now at {stale.now}. Save refuses to overwrite a newer revision. Discard the drafts, or choose to overwrite the newer revision with them.
        <button type="button" className="tq-btn tq-small" onClick={() => { src.discard(); setStale(null); writeDrafts(project, tree.revision, {}); }}>Discard drafts</button>
        <button type="button" className="tq-btn tq-small" data-testid="fw-stale-overwrite" onClick={() => setStale(null)}>Overwrite revision {stale.now} with my drafts</button></AlertPanel>}
      <FwError error={err || treeErr} />
      {err?.status === 409 && <p className="tq-small"><button type="button" className="tq-btn tq-small" onClick={() => { setErr(null); loadTree(); }}>Reload workspace</button></p>}

      <div className={`fw-workbench ${sideOpen ? '' : 'is-side-closed'}`} style={{ '--fw-side-w': `${sideW}px` }}>
        {sideOpen && (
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
                      <button type="button" className={`fw-file ${active === f.path ? 'is-on' : ''}`} onClick={() => open(f.path)} data-testid={`fw-open-${f.path}`} title={f.path}>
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
                  <button type="submit" className="tq-btn tq-small" aria-label="Create file" data-testid="fw-new-file"><FilePlus2 size={13} aria-hidden="true" /></button>
                </form>)}
              {tree?.load_problem && <p className="tq-small fw-hint">{tree.load_problem}</p>}
            </div>)}
          {side === 'search' && tree && <SearchPanel files={allFiles.filter((f) => !/deleted/.test(f.state))} editable={editable} load={load} textOf={src.liveTextOf} setDraft={src.replace} open={open} />}
          {side === 'settings' && tree && <SettingsPanel project={project} tree={tree} admin={admin} onSaved={loadTree} />}
          {side === 'revisions' && <RevisionsPanel project={project} revision={tree?.revision} admin={admin} dirtyPaths={dirtyPaths} onRestored={afterRestore} />}
          </TabPanel>
        </aside>)}
        {sideOpen && <Resizer axis="x" label="Resize the explorer" testid="fw-resize-side" value={sideW} min={SIDE_SIZE.min} max={SIDE_SIZE.max} def={SIDE_SIZE.def} onChange={(n) => (n === SIDE_SIZE.def ? resetSideW() : setSideW(n))} />}

        <section className="fw-center" aria-label="Editor">
          <div className="fw-tabbar">
            <button type="button" className="fw-side-toggle" onClick={() => setSideOpen(!sideOpen)} aria-expanded={sideOpen} aria-label={sideOpen ? 'Hide the explorer' : 'Show the explorer'} title={sideOpen ? 'Hide the explorer' : 'Show the explorer'} data-testid="fw-side-toggle">
              {sideOpen ? <PanelLeftClose size={16} aria-hidden="true" /> : <PanelLeftOpen size={16} aria-hidden="true" />}</button>
            <div className="fw-tabs" role="tablist" aria-label="Open files">
              {tabs.map((p) => (
                <span key={p} className={`fw-tab ${p === cur ? 'is-on' : ''}`}>
                  <button type="button" role="tab" aria-selected={p === cur} onClick={() => setActive(p)} title={p}>{p.slice(p.lastIndexOf('/') + 1)}{drafts[p] !== undefined && <span className="fw-dot" role="img" aria-label="unsaved changes" />}</button>
                  <button type="button" className="fw-x" aria-label={`Close ${p}`} onClick={() => close(p)}><X size={11} aria-hidden="true" /></button>
                </span>))}
            </div>
          </div>
          <div className="fw-pane" data-testid="fw-pane">
            {cur ? (
              <>
                <div className="fw-pathbar"><code>{cur}</code>
                  {loaded[cur]?.origin === 'workspace' && <Pill tone="info" title="This file differs from the repository's version">modified</Pill>}{readOnly && <Pill tone="off">read-only</Pill>}
                  {loaded[cur]?.origin === 'new' && <Pill tone="info">new file</Pill>}
                  {drafts[cur] !== undefined && <Pill tone="warn" title="The editor holds text that is not saved yet">unsaved</Pill>}
                  <span className="fw-spacer" />
                  {admin && (loaded[cur]?.origin === 'workspace' || tree?.files?.find((f) => f.path === cur)?.state === 'modified') && !drafts[cur] && <button type="button" className="tq-btn tq-small" onClick={() => resetFile(cur)}>Reset to repository</button>}
                  {admin && !readOnly && tree?.files?.find((f) => f.path === cur)?.state === 'new' && <ConfirmButton className="tq-btn tq-small" onConfirm={() => removeFile(cur)} confirmLabel="Confirm delete">Delete file</ConfirmButton>}
                  {admin && !readOnly && !inTree(cur) && drafts[cur] !== undefined && <ConfirmButton className="tq-btn tq-small" onConfirm={() => removeFile(cur)} confirmLabel="Confirm discard">Discard new file</ConfirmButton>}
                </div>
                <div className="fw-monaco">{curKnown ? <CodePane store={src} path={cur} language={languageOf(cur)} readOnly={readOnly} dark={dark} onSave={() => save()}
                  markers={markers} reveal={reveal && reveal.path === cur ? reveal : null} /> : <Empty loading>Reading {cur}…</Empty>}</div>
                <div className="fw-statusbar">{curKnown ? <EditorStatus text={curText} stored={curStored} /> : null}</div>
              </>) : <Empty>Open a file from the explorer.</Empty>}
          </div>
        </section>
      </div>

      <section className={`fw-bottom ${bottomOpen ? 'is-open' : ''}`} aria-label="Build output" data-testid="fw-bottom">
        <Resizer axis="y" grow="up" label="Resize the output panel" testid="fw-resize-bottom" value={bottomH} min={BOTTOM_SIZE.min} max={BOTTOM_SIZE.max} def={BOTTOM_SIZE.def} onChange={(n) => (n === BOTTOM_SIZE.def ? (setBottomOpen(true), resetBottomH()) : resizeBottom(n))} />
        <div className="fw-bottom-head">
          <Tabs tabs={BOTTOM.map((t) => (t.key === 'problems' ? { ...t, count: diagnostics.length || undefined } : t))} value={bottom} onChange={(k) => { setBottom(k); setBottomOpen(true); }} label="Output panels" idBase="fw-bot" />
          {errors > 0 && <Pill tone="crit">{errors} error{errors > 1 ? 's' : ''}</Pill>}
          {warnings > 0 && <Pill tone="warn">{warnings} warning{warnings > 1 ? 's' : ''}</Pill>}
          <span className="fw-spacer" />
          <button type="button" className="tq-btn tq-small" onClick={() => setBottomOpen((o) => !o)} aria-expanded={bottomOpen} aria-label={bottomOpen ? 'Collapse output' : 'Expand output'} data-testid="fw-bottom-toggle">
            {bottomOpen ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronUp size={14} aria-hidden="true" />}</button>
        </div>
        <div className="fw-bottom-body" hidden={!bottomOpen} style={{ height: bottomH }} role="tabpanel" id={`fw-bot-${bottom}-panel`} aria-labelledby={`fw-bot-${bottom}`}>
            {jobId && <div className={bottom === 'problems' || bottom === 'output' ? '' : 'fw-hide'}><JobPanel jobId={jobId} admin={admin} onJob={setJob} onDone={reloadStatus} onClose={() => { setJobId(null); setJob(null); }} /></div>}
            {bottomOpen && bottom === 'problems' && (diagnostics.length ? (
              <>
                <p className="tq-small fw-psummary" data-testid="fw-problems-summary" role="status">
                  {errors} error{errors === 1 ? '' : 's'}, {warnings} warning{warnings === 1 ? '' : 's'}{libWarnings ? ` (${libWarnings} in third-party libraries, not in your code)` : ''}
                  {errors === 0 && job && isTerminal(job) && job.state === 'FAILED' ? '. The build failed without a recognised error line: the Output panel has the complete log.' : ''}</p>
                <ul className="fw-problems" aria-label="Problems" data-testid="fw-problems">
                  {diagnostics.map((d, i) => {
                    const sev = /error/.test(d.severity) ? 'err' : d.severity === 'warning' ? 'warn' : 'note';
                    const word = sev === 'err' ? 'Error' : sev === 'warn' ? 'Warning' : 'Note';
                    const where = d.line ? `${d.file}:${d.line}${d.col ? `:${d.col}` : ''}` : d.file;
                    const lib = d.origin === 'library';
                    return (
                      <li key={`${d.file}:${d.line}:${i}`} className={`is-${sev}`} data-origin={lib ? 'library' : undefined}>
                        {known.has(d.file) ? <button type="button" onClick={() => open(d.file, d.line, d.col)} data-testid="fw-problem" title={`Open ${where}`}><AlertTriangle size={12} aria-hidden="true" /><b>{word}</b> <code>{where}</code> <span>{d.message}</span>{d.hint && <em className="fw-phint"> {d.hint}</em>}</button>
                          : <span data-testid="fw-problem-nofile"><AlertTriangle size={12} aria-hidden="true" /><b>{word}</b> <code>{where}</code>{lib && <span className="fw-badge" title="Third-party library: not your code">third-party library</span>} <span>{d.message}</span>{d.hint && <em className="fw-phint"> {d.hint}</em>}</span>}
                      </li>);
                  })}
                </ul>
              </>) : <p className="tq-small tq-muted">{job ? (isTerminal(job) ? 'The build reported no errors or warnings.' : 'No diagnostics yet.') : 'Build to see compiler errors and warnings here; each one opens its file at the line.'}</p>)}
            {bottomOpen && bottom === 'output' && (
              <div className="fw-outwrap">
                <div className="fw-outbar tq-small tq-muted"><span data-testid="fw-output-count">{logLines ? `${logLines} line${logLines === 1 ? '' : 's'}` : 'no output'}</span>
                  <button type="button" className="tq-btn tq-small" onClick={copyOutput} disabled={!logLines} data-testid="fw-output-copy" aria-label="Copy the build output">{copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}{copied ? 'Copied' : 'Copy output'}</button></div>
                <pre className="fw-log" aria-label="Build output" data-testid="fw-output" tabIndex={0}>{(job?.logs || []).join('\n') || 'No output yet.'}</pre>
              </div>)}
            {bottomOpen && bottom === 'comms' && <WirelessSerialMonitor />}
            {bottomOpen && job?.memory?.flash_pct != null && bottom !== 'comms' && <p className="tq-small tq-muted" data-testid="fw-memory">Flash {job.memory.flash_pct}% ({kb(job.memory.flash_used_bytes)}) · RAM {job.memory.ram_pct}% ({kb(job.memory.ram_used_bytes)}){job.built_in_s ? ` · built in ${job.built_in_s} s` : ''}</p>}
          </div>
      </section>
      <Disclosure summary="AI assistant (advisory only)" testid="fw-ai">
        <FirmwareAssistantPanel context={diagnostics.slice(0, 20).map((d) => `${d.file}:${d.line}: ${d.severity}: ${d.message}`).join('\n')} defaultTask="compile_error" />
      </Disclosure>
    </div>);
}
