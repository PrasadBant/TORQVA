// The Monaco editor of the Code Editor tab, loaded on first use. The installed, version-pinned bundle is used (no CDN). Build diagnostics are drawn as editor markers,
// and a diagnostic the operator clicks is revealed here (line and column).
import React, { lazy, Suspense, useEffect, useRef } from 'react';

const MonacoEditor = lazy(() => import('./MonacoEditorLocal.jsx'));
const SEVERITY = { error: 8, 'fatal error': 8, warning: 4, note: 2 };      // monaco.MarkerSeverity: Error 8, Warning 4, Info 2

export function CodePane({ path, value, language, readOnly, onChange, markers = [], reveal, dark, onSave }) {
  const ed = useRef(null);
  const mon = useRef(null);
  const saveRef = useRef(onSave);
  saveRef.current = onSave;
  const apply = () => {
    if (!ed.current || !mon.current) return;
    const model = ed.current.getModel();
    if (!model) return;
    mon.current.editor.setModelMarkers(model, 'torqva-build', markers.map((m) => ({
      severity: SEVERITY[m.severity] || 8, message: m.message, startLineNumber: m.line, startColumn: m.col || 1, endLineNumber: m.line, endColumn: Math.max((m.col || 1) + 1, model.getLineMaxColumn(Math.min(m.line, model.getLineCount()))),
      source: 'PlatformIO',
    })));
  };
  useEffect(apply, [markers, path]);   // eslint-disable-line react-hooks/exhaustive-deps
  const revealRef = useRef(reveal);
  revealRef.current = reveal;
  const show = () => {
    const r = revealRef.current;
    if (!r || !ed.current) return;
    ed.current.revealLineInCenter(r.line);
    ed.current.setPosition({ lineNumber: r.line, column: r.col || 1 });
    ed.current.focus();
  };
  useEffect(show, [reveal]);
  return (
    <Suspense fallback={<div className="fw-pane-wait" role="status">Loading the editor…</div>}>
      <MonacoEditor
        height="100%" path={path} value={value} language={language} theme={dark ? 'vs-dark' : 'light'}
        onChange={(v) => onChange?.(v ?? '')}
        onMount={(editor, monaco) => {
          ed.current = editor; mon.current = monaco;
          editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => saveRef.current?.());
          apply(); show();
        }}
        options={{ readOnly: !!readOnly, minimap: { enabled: false }, fontSize: 13, scrollBeyondLastLine: false, automaticLayout: true, tabSize: 2, wordWrap: 'off', renderWhitespace: 'selection', ariaLabel: `Source of ${path}` }}
      />
    </Suspense>);
}
