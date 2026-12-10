// The one source of truth of the Code Editor's text.
//
// Why this exists. The editor used to keep the text in React state (`drafts`) and hand it to @monaco-editor/react as a controlled `value`. That library keeps ONE Monaco
// model per `path`, only writes `value` into the model that is currently shown, and only when the `value` prop CHANGES (its effect depends on `[value]`). A model of a
// file that is not shown is never touched, so after a reset, a revision restore, an import, a discard or a project switch a hidden model can keep old text, and the
// next edit in it sends that old text to the backend. Save/Build also read the drafts from a ref that is assigned during a React render, which lags the model.
//
// Here the store owns the text AND the Monaco models:
//   * `base`  = the stored text of each loaded file (what the backend has);   `draft` = the unsaved text of each modified file (canonical: LF line ends, no BOM).
//   * Every Monaco model is created by `modelFor(path)` from the store's text. A keystroke or paste changes the model, whose content event updates the store SYNCHRONOUSLY
//     (no React render in between). Every change that comes from outside the editor (`replace`, `discard`, `setBase`, `forget`) is written into the model at once, even a
//     hidden one, as one undo step.
//   * `snapshotDirty()` (used by Save, Build and Build & Flash) first reconciles with the live model text, so it can never send text older than what the editor shows.
// The store is plain JS (no React): React subscribes to it with useSyncExternalStore. Without Monaco (tests, SSR) it works on the strings alone.
import { canonical } from './fwText.js';

export function createSourceStore() {
  let base = {};
  let draft = {};
  let snap = { version: 0, base, draft };
  let project = '';
  let monaco = null;
  const models = new Map();            // path -> { model, listener }
  const syncing = new Set();           // paths whose model is being written by the store (their content event is not an edit)
  const subs = new Set();
  const stats = { reconciled: 0 };     // how often the live model differed from the store when Save asked (a lost event; 0 in a healthy editor)

  const emit = () => { snap = { version: snap.version + 1, base, draft }; subs.forEach((f) => f()); };
  const textOf = (path) => (draft[path] !== undefined ? draft[path] : (base[path] !== undefined ? base[path] : ''));
  const modelText = (m) => canonical(m.getValue());

  /** Write the store's text of `path` into its model (if it has one and differs), as one undo step. */
  function syncModel(path) {
    const rec = models.get(path);
    if (!rec || rec.model.isDisposed()) return;
    const want = textOf(path);
    if (modelText(rec.model) === want) return;
    syncing.add(path);
    try {
      rec.model.pushStackElement();
      rec.model.pushEditOperations([], [{ range: rec.model.getFullModelRange(), text: want, forceMoveMarkers: true }], () => null);
      rec.model.pushStackElement();
    } finally { syncing.delete(path); }
  }

  function setDraftText(path, text) {
    const t = canonical(text);
    if (base[path] !== undefined && t === base[path]) { if (draft[path] === undefined) return false; const { [path]: _x, ...rest } = draft; draft = rest; return true; }
    if (draft[path] === t) return false;
    draft = { ...draft, [path]: t };
    return true;
  }

  const store = {
    subscribe: (f) => { subs.add(f); return () => subs.delete(f); },
    getSnapshot: () => snap,
    textOf,
    hasBase: (path) => base[path] !== undefined,
    /** True when the store knows the text of the file (loaded from the backend, or a new file the operator created). */
    known: (path) => base[path] !== undefined || draft[path] !== undefined,
    baseOf: (path) => base[path],
    drafts: () => draft,
    dirtyPaths: () => Object.keys(draft),
    stats,

    /** The text of the file as the editor shows it NOW: the Monaco model's text when there is one, else the store's. */
    liveTextOf(path) {
      const rec = models.get(path);
      return rec && !rec.model.isDisposed() ? modelText(rec.model) : textOf(path);
    },
    /** Make the store agree with every live model. A healthy editor never needs it (the content event already did it). Returns the paths that differed. */
    reconcile() {
      const changed = [];
      for (const [path, rec] of models) {
        if (rec.model.isDisposed() || syncing.has(path)) continue;
        const live = modelText(rec.model);
        if (live !== textOf(path)) { setDraftText(path, live); changed.push(path); }
      }
      if (changed.length) { stats.reconciled += changed.length; emit(); }
      return changed;
    },
    /** { path: canonical text } of every modified file, read from the live models. */
    snapshotDirty() {
      store.reconcile();
      return Object.fromEntries(Object.entries(draft).map(([p, t]) => [p, store.liveTextOf(p)]));
    },

    /** The stored text of a file arrived from the backend (first load, after a reset, a restore). A draft equal to it disappears. The model, even a hidden one, is written. */
    setBase(path, text, { discardDraft = false } = {}) {
      base = { ...base, [path]: canonical(text) };
      if (discardDraft && draft[path] !== undefined) { const { [path]: _x, ...rest } = draft; draft = rest; }
      else if (draft[path] === base[path]) { const { [path]: _x, ...rest } = draft; draft = rest; }
      syncModel(path);
      emit();
    },
    /** A change made in the editor (the model's content event, or the textarea of the test double). The model already holds the text. */
    edit(path, text) { if (setDraftText(path, text)) emit(); },
    /** A change that comes from outside the editor (import, replace in project): becomes a draft AND is written into the model as one undo step. */
    replace(path, text) { const changed = setDraftText(path, text); syncModel(path); if (changed) emit(); },
    /** A new file the backend does not have yet. */
    create(path, text = '') { draft = { ...draft, [path]: canonical(text) }; syncModel(path); emit(); },
    /** Drop the unsaved text of these files (or of all): the models show the stored text again. */
    discard(paths) {
      const list = paths || Object.keys(draft);
      const rest = { ...draft };
      for (const p of list) delete rest[p];
      draft = rest;
      for (const p of list) syncModel(p);
      emit();
    },
    /** Forget a file entirely (deleted in the workspace, or about to be re-read): its model is disposed. */
    forget(path) {
      const { [path]: _b, ...b } = base; const { [path]: _d, ...d } = draft;
      base = b; draft = d;
      const rec = models.get(path);
      if (rec) { rec.listener.dispose(); if (!rec.model.isDisposed()) rec.model.dispose(); models.delete(path); }
      emit();
    },
    /** `sent` = { path: canonical text } the backend has stored. The stored text becomes the base; a draft that still equals it goes, text typed while the save was running stays. */
    commit(sent) {
      const nb = { ...base }; const nd = { ...draft };
      for (const [p, t] of Object.entries(sent)) {
        nb[p] = t;
        const now = store.liveTextOf(p);
        if (now === t) delete nd[p]; else nd[p] = now;                 // typed since the snapshot: still a draft
      }
      base = nb; draft = nd;
      emit();
    },

    // --- Monaco ---
    attachMonaco(m) { monaco = m; },
    setProject(p) { project = p; },
    /** The model of `path`, created on first use from the store's text, otherwise brought up to date first. Never returns a model that disagrees with the store. */
    modelFor(path, language) {
      if (!monaco) return null;
      let rec = models.get(path);
      if (rec && rec.model.isDisposed()) { rec.listener.dispose(); models.delete(path); rec = null; }
      if (!rec) {
        const uri = monaco.Uri.from({ scheme: 'torqva-fw', path: `/${project}/${path}` });
        const stale = monaco.editor.getModel(uri);
        if (stale) stale.dispose();                                   // a model from an earlier store (hot reload): never trust its text
        const model = monaco.editor.createModel(textOf(path), language, uri);
        model.setEOL(monaco.editor.EndOfLineSequence.LF);
        const listener = model.onDidChangeContent(() => { if (!syncing.has(path)) store.edit(path, model.getValue()); });
        rec = { model, listener };
        models.set(path, rec);
      } else {
        syncModel(path);
        if (language && rec.model.getLanguageId() !== language) monaco.editor.setModelLanguage(rec.model, language);
      }
      return rec.model;
    },
    hasModel: (path) => { const r = models.get(path); return !!r && !r.model.isDisposed(); },
    modelCount: () => models.size,
    /** Drop every file and model (project switch, unmount). */
    clear() {
      for (const rec of models.values()) { rec.listener.dispose(); if (!rec.model.isDisposed()) rec.model.dispose(); }
      models.clear(); syncing.clear();
      base = {}; draft = {};
      emit();
    },
  };
  return store;
}
