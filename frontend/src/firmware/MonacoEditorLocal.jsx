import React, { useEffect, useRef } from 'react';
import * as monaco from 'monaco-editor/esm/vs/editor/editor.api';
import 'monaco-editor/esm/vs/editor/editor.all';                    // editor.api alone has NO contributions: no find/replace (Ctrl+F/H), folding, hover, suggestions, context menu
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker';
import 'monaco-editor/esm/vs/basic-languages/cpp/cpp.contribution';
import 'monaco-editor/esm/vs/basic-languages/ini/ini.contribution';

// Monaco's background worker (diffing, link and word computation) is bundled by Vite and served from this origin; without it Monaco falls back to the main thread.
if (typeof self !== 'undefined' && !self.MonacoEnvironment) self.MonacoEnvironment = { getWorker: () => new EditorWorker() };

// The installed, version-pinned Monaco bundle is used: no CDN request, and no source code leaves TORQVA merely by opening the Firmware Code Editor.
// The editor is created here directly (not through @monaco-editor/react, whose one-model-per-path/controlled-`value` semantics let a hidden model keep stale text).
// The models belong to the source store (fwSource.js): this component only shows the model of `path`.

export default function MonacoEditorLocal({ store, path, language, readOnly, dark, options, onMount }) {
  const host = useRef(null);
  const editor = useRef(null);
  const views = useRef(new Map());                 // path -> view state (scroll, cursor, folding) of the files that were shown
  const shown = useRef('');
  const mountRef = useRef(onMount);
  mountRef.current = onMount;

  useEffect(() => {
    store.attachMonaco(monaco);
    const ed = monaco.editor.create(host.current, { model: null, automaticLayout: true, ...options });
    editor.current = ed;
    mountRef.current?.(ed, monaco);
    return () => {
      if (shown.current) views.current.set(shown.current, ed.saveViewState());
      ed.setModel(null);                            // the models stay in the store: closing the pane never discards text
      ed.dispose();
      editor.current = null; shown.current = '';
    };
  }, [store]);   // eslint-disable-line react-hooks/exhaustive-deps

  // Show the model of `path`; the store brings it up to date first (a hidden model is never trusted).
  useEffect(() => {
    const ed = editor.current;
    if (!ed) return;
    if (shown.current && shown.current !== path) views.current.set(shown.current, ed.saveViewState());
    const model = store.modelFor(path, language);
    if (ed.getModel() !== model) ed.setModel(model);
    shown.current = path;
    const vs = views.current.get(path);
    if (vs) ed.restoreViewState(vs);
  }, [store, path, language]);

  useEffect(() => { editor.current?.updateOptions({ readOnly: !!readOnly, ariaLabel: `Source of ${path}` }); }, [readOnly, path]);
  useEffect(() => { monaco.editor.setTheme(dark ? 'vs-dark' : 'light'); }, [dark]);

  return <div ref={host} className="fw-monaco-host" style={{ width: '100%', height: '100%' }} data-testid="fw-monaco" />;
}
