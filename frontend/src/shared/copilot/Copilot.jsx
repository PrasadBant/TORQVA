// TORQVA Copilot: one contextual assistant shared by every page (local Ollama + retrieval over the project's documents, via /copilot/chat).
// Conversations are keyed by mode and device, and each message records the incident it was asked about, so physical and simulated data,
// different devices and different incidents never share a thread. The assistant has no command path: it only explains supplied evidence.
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { Sparkles, X, Send, Square, RotateCcw, Copy, Check, Download, Plus, ThumbsUp, ThumbsDown, FileText, ChevronDown, AlertTriangle } from 'lucide-react';
import { api } from '../api.js';

const CopilotCtx = createContext(null);
export const useCopilot = () => useContext(CopilotCtx);

const CHIPS = [
  ['measurements', 'Measurements'], ['incident', 'Incident'], ['evidence', 'Selected evidence'], ['readiness', 'Readiness'], ['findings', 'Findings'], ['documents', 'Documents'],
];
const SUGGEST = {
  default: ['What is happening with the motor?', 'What evidence supports this?', 'Which data is missing, and what does that limit?', 'What should I check next?'],
  incident: ['Explain this incident in plain language', 'What evidence supports this incident?', 'What could cause this, and what would rule it out?', 'What should I check next?'],
  evidence: ['Explain the selected evidence', 'Is this measured, derived or commanded?', 'What does this evidence not tell us?'],
};
const store = typeof window !== 'undefined' ? window.sessionStorage : null;
const load = (k, d) => { try { const v = store?.getItem(k); return v ? JSON.parse(v) : d; } catch { return d; } };
const save = (k, v) => { try { store?.setItem(k, JSON.stringify(v)); } catch { /* storage full or blocked: the thread stays in memory */ } };

export function CopilotProvider({ mode, device, page, children }) {
  const [open, setOpen] = useState(false);
  const [focus, setFocus] = useState({ incident: null, evidence: null, selection: null });
  const [pending, setPending] = useState(null);           // a question queued by "Ask Copilot"
  const threadKey = `torqva.copilot.${mode}|${device || 'no-device'}`;
  // A mode or device change starts from that thread's own history; the incident/evidence focus belongs to the previous context and is cleared.
  useEffect(() => { setFocus({ incident: null, evidence: null, selection: null }); }, [mode, device]);
  const ask = useCallback((sel, question) => {
    setFocus((f) => ({ incident: sel?.incident ?? f.incident, evidence: sel?.evidence ?? null, selection: sel?.selection ?? null }));
    setPending(question || (sel?.selection || sel?.evidence ? 'Explain the selected evidence' : 'Explain this incident in plain language'));
    setOpen(true);
  }, []);
  const value = useMemo(() => ({ open, setOpen, toggle: () => setOpen((o) => !o), mode, device, page, focus, setFocus, ask, pending, setPending, threadKey }),
    [open, mode, device, page, focus, ask, pending, threadKey]);
  return <CopilotCtx.Provider value={value}>{children}</CopilotCtx.Provider>;
}

/** Header button. */
export function CopilotLauncher() {
  const c = useCopilot();
  if (!c) return null;
  return (
    <button type="button" className={`tq-iconbtn tq-cp-launch ${c.open ? 'is-on' : ''}`} onClick={c.toggle} aria-expanded={c.open} aria-controls="tq-copilot"
      aria-label={c.open ? 'Close TORQVA Copilot' : 'Open TORQVA Copilot'} title="TORQVA Copilot" data-testid="copilot-launch">
      <Sparkles size={16} aria-hidden="true" /></button>
  );
}

/** "Ask Copilot" button for any finding, timeline event or evidence item. */
export function AskCopilot({ incident, evidence, selection, question, label = 'Ask Copilot', className = 'tq-btn tq-btn-sm tq-cp-ask', testid }) {
  const c = useCopilot();
  if (!c) return null;
  return (
    <button type="button" className={className} data-testid={testid} onClick={(e) => { e.stopPropagation(); c.ask({ incident, evidence, selection }, question); }}>
      <Sparkles size={13} aria-hidden="true" />{label}</button>
  );
}

/* ------------------------------------------------------------------ a small, safe renderer for the answer structure (no HTML injection) */
function Inline({ text, onCite }) {
  const parts = String(text).split(/(\*\*[^*]+\*\*|\[doc \d+\])/g);
  return parts.map((p, i) => {
    if (/^\*\*[^*]+\*\*$/.test(p)) return <strong key={i}>{p.slice(2, -2)}</strong>;
    const m = /^\[doc (\d+)\]$/.exec(p);
    if (m) return <button key={i} type="button" className="tq-cp-cite" onClick={() => onCite?.(Number(m[1]))}>doc {m[1]}</button>;
    return <React.Fragment key={i}>{p.replace(/^_|_$/g, '')}</React.Fragment>;
  });
}
export function Answer({ text, onCite }) {
  const blocks = [];
  let list = null;
  String(text || '').split('\n').forEach((raw, i) => {
    const line = raw.trimEnd();
    if (/^\s*[-*•]\s+/.test(line)) { if (!list) { list = []; blocks.push({ t: 'ul', items: list, k: i }); } list.push(line.replace(/^\s*[-*•]\s+/, '')); return; }
    list = null;
    if (!line.trim()) return;
    if (/^\*\*[^*]+\*\*:?$/.test(line.trim()) || /^#{1,4}\s/.test(line)) blocks.push({ t: 'h', text: line.replace(/^#{1,4}\s/, '').replace(/\*\*/g, '').replace(/:$/, ''), k: i });
    else blocks.push({ t: 'p', text: line, k: i });
  });
  return (
    <div className="tq-cp-answer">
      {blocks.map((b) => (b.t === 'ul' ? <ul key={b.k}>{b.items.map((x, j) => <li key={j}><Inline text={x} onCite={onCite} /></li>)}</ul>
        : b.t === 'h' ? <h5 key={b.k}>{b.text}</h5> : <p key={b.k}><Inline text={b.text} onCite={onCite} /></p>))}
    </div>
  );
}

function Message({ m, onRetry, onFeedback, mode }) {
  const [copied, setCopied] = useState(false);
  const [showSrc, setShowSrc] = useState(false);
  const [rated, setRated] = useState(null);
  if (m.role === 'user') return <div className="tq-cp-msg is-user"><p>{m.content}</p>{m.incident && <span className="tq-cp-tag">{m.incident}</span>}</div>;
  if (m.role === 'divider') return <div className="tq-cp-divider" role="note">{m.content}</div>;
  const copy = async () => { try { await navigator.clipboard.writeText(m.content); setCopied(true); setTimeout(() => setCopied(false), 1600); } catch { /* clipboard blocked */ } };
  return (
    <div className={`tq-cp-msg is-bot ${m.error ? 'is-error' : ''}`} data-testid="copilot-answer" aria-busy={m.streaming || undefined}>
      {m.error ? <p className="tq-cp-err"><AlertTriangle size={14} aria-hidden="true" /> {m.error}</p> : <Answer text={m.content} onCite={() => setShowSrc(true)} />}
      {m.streaming && <span className="tq-cp-caret" aria-hidden="true" />}
      {!m.streaming && (
        <div className="tq-cp-meta">
          {m.fallback ? <span className="tq-cp-badge is-fb" title={m.reason || ''}>evidence answer</span> : m.model ? <span className="tq-cp-badge">{m.model}</span> : null}
          {m.validation && !m.fallback && <span className="tq-cp-badge is-ok" title={`${m.validation.checked} numbers checked against the evidence`}>numbers verified</span>}
          <span className="tq-grow" />
          {m.sources?.length > 0 && <button type="button" className="tq-cp-icon" onClick={() => setShowSrc((s) => !s)} aria-expanded={showSrc} title="Sources"><FileText size={13} aria-hidden="true" /><span>{m.sources.length}</span></button>}
          {!m.error && <button type="button" className="tq-cp-icon" onClick={copy} aria-label="Copy answer" title="Copy">{copied ? <Check size={13} /> : <Copy size={13} />}</button>}
          {!m.error && <>
            <button type="button" className={`tq-cp-icon ${rated === 'up' ? 'is-on' : ''}`} aria-label="Helpful" aria-pressed={rated === 'up'} onClick={() => { setRated('up'); onFeedback('up', m); }}><ThumbsUp size={13} /></button>
            <button type="button" className={`tq-cp-icon ${rated === 'down' ? 'is-on' : ''}`} aria-label="Not helpful" aria-pressed={rated === 'down'} onClick={() => { setRated('down'); onFeedback('down', m); }}><ThumbsDown size={13} /></button></>}
          {(m.error || m.fallback) && <button type="button" className="tq-cp-icon" onClick={onRetry} aria-label="Retry" title="Retry"><RotateCcw size={13} /></button>}
        </div>)}
      {showSrc && m.sources?.length > 0 && (
        <ol className="tq-cp-sources">{m.sources.map((s) => <li key={s.n}><span className="tq-num">doc {s.n}</span> {s.path} <span className="tq-muted">— {s.heading}</span></li>)}</ol>)}
      {!m.streaming && (m.reason || m.validation?.unsupported?.length > 0 || m.context?.length > 0) && (
        <details className="tq-cp-tech"><summary>Technical details <ChevronDown size={12} aria-hidden="true" /></summary>
          <dl>
            <dt>Mode</dt><dd>{mode.toLowerCase()}</dd>
            {m.context?.length > 0 && <><dt>Context</dt><dd>{m.context.map((c) => c.label).join(' · ')}</dd></>}
            {m.reason && <><dt>Why the evidence answer</dt><dd>{m.reason}</dd></>}
            {m.validation?.unsupported?.length > 0 && <><dt>Unsupported numbers</dt><dd>{m.validation.unsupported.join(', ')}</dd></>}
            {m.elapsed_s != null && <><dt>Generation</dt><dd>{m.elapsed_s} s</dd></>}
          </dl></details>)}
    </div>
  );
}

export function CopilotPanel() {
  const c = useCopilot();
  const [thread, setThread] = useState([]);
  const [text, setText] = useState('');
  const [include, setInclude] = useState(() => load('torqva.copilot.include', CHIPS.map(([k]) => k)));
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const [width, setWidth] = useState(() => load('torqva.copilot.width', 420));
  const ctl = useRef(null);
  const listRef = useRef(null);
  const inputRef = useRef(null);
  const key = c?.threadKey;
  useEffect(() => { if (key) setThread(load(key, [])); }, [key]);
  useEffect(() => { if (key && !busy) save(key, thread.slice(-40)); }, [key, thread, busy]);
  useEffect(() => { save('torqva.copilot.include', include); }, [include]);
  useEffect(() => { save('torqva.copilot.width', width); }, [width]);
  useEffect(() => {
    if (!c?.open) return undefined;
    let alive = true;
    api.copilotStatus().then((s) => alive && setStatus(s)).catch((e) => alive && setStatus({ available: false, reason: e.message }));
    setTimeout(() => inputRef.current?.focus(), 30);
    const onKey = (e) => { if (e.key === 'Escape') c.setOpen(false); };
    window.addEventListener('keydown', onKey);
    return () => { alive = false; window.removeEventListener('keydown', onKey); };
  }, [c?.open]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { const el = listRef.current; if (el) el.scrollTop = el.scrollHeight; }, [thread]);
  useEffect(() => () => ctl.current?.abort(), []);

  const send = useCallback(async (question) => {
    if (!c || !question.trim() || busy) return;
    const incident = c.focus.incident;
    const history = thread.filter((m) => (m.role === 'user' || m.role === 'assistant') && !m.error && (m.incident || null) === (incident || null))
      .slice(-6).map((m) => ({ role: m.role, content: m.content }));
    const last = [...thread].reverse().find((m) => m.role === 'user');
    const divider = last && (last.incident || null) !== (incident || null) ? [{ role: 'divider', content: incident ? `Context: incident ${incident}` : 'Context: whole page (no incident selected)' }] : [];
    const q = { role: 'user', content: question.trim(), incident, at: Date.now() };
    const a = { role: 'assistant', content: '', streaming: true, incident, question: question.trim() };
    setThread((t) => [...t, ...divider, q, a]);
    setText(''); setBusy(true);
    const ac = new AbortController(); ctl.current = ac;
    const patch = (fn) => setThread((t) => { const n = t.slice(); n[n.length - 1] = fn(n[n.length - 1]); return n; });
    try {
      await api.copilotChat({ mode: c.mode, page: c.page, question: question.trim(), include, incident: incident || null, evidence: c.focus.evidence || null,
        selection: c.focus.selection || null, history }, (ev) => {
        if (ev.type === 'meta') patch((m) => ({ ...m, context: ev.context, sources: ev.sources, model: ev.model }));
        else if (ev.type === 'token') patch((m) => ({ ...m, content: m.content + ev.text }));
        else if (ev.type === 'final') patch((m) => ({ ...m, content: ev.text, streaming: false, fallback: ev.fallback, reason: ev.reason, validation: ev.validation, elapsed_s: ev.elapsed_s }));
      }, ac.signal);
      patch((m) => (m.streaming ? { ...m, streaming: false } : m));
    } catch (e) {
      patch((m) => (ac.signal.aborted ? { ...m, streaming: false, content: m.content || '_Stopped._', stopped: true } : { ...m, streaming: false, error: `The Copilot request failed: ${e.message}` }));
    } finally { setBusy(false); ctl.current = null; }
  }, [c, busy, thread, include]);

  useEffect(() => { if (c?.open && c.pending && !busy) { const q = c.pending; c.setPending(null); send(q); } }, [c?.open, c?.pending, busy, send]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!c?.open) return null;
  const sugg = SUGGEST[c.focus.evidence || c.focus.selection ? 'evidence' : c.focus.incident ? 'incident' : 'default'];
  const exportThread = () => {
    const lines = [`# TORQVA Copilot conversation`, `Mode: ${c.mode} · device: ${c.device || 'none'} · exported ${new Date().toISOString()}`, ''];
    thread.forEach((m) => { if (m.role === 'user') lines.push(`## Question${m.incident ? ` (${m.incident})` : ''}`, m.content, ''); else if (m.role === 'assistant') lines.push(m.fallback ? '## Answer (evidence answer, no language model)' : `## Answer${m.model ? ` (${m.model})` : ''}`, m.content || m.error || '', ''); });
    const url = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/markdown' }));
    const el = document.createElement('a'); el.href = url; el.download = `torqva-copilot-${c.mode.toLowerCase()}-${Date.now()}.md`; el.click();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  };
  const retry = (i) => { const m = thread[i]; if (m?.question) { setThread((t) => t.slice(0, i - 1)); setTimeout(() => send(m.question), 0); } };
  const feedback = (rating, m) => api.copilotFeedback({ mode: c.mode, rating, question: m.question || '', answer_excerpt: (m.content || '').slice(0, 600), fallback: !!m.fallback }).catch(() => {});
  const startDrag = (e) => {
    e.preventDefault();
    const x0 = e.clientX; const w0 = width;
    const mv = (ev) => setWidth(Math.max(340, Math.min(760, w0 + (x0 - ev.clientX))));
    const up = () => { window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up); };
    window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up);
  };
  return (
    <aside id="tq-copilot" className="tq-cp" style={{ '--tq-cp-w': `${width}px` }} aria-label="TORQVA Copilot" data-testid="copilot-panel">
      <div className="tq-cp-resize" role="separator" aria-orientation="vertical" aria-label="Resize the Copilot panel" tabIndex={0} onPointerDown={startDrag}
        onKeyDown={(e) => { if (e.key === 'ArrowLeft') setWidth((w) => Math.min(760, w + 24)); if (e.key === 'ArrowRight') setWidth((w) => Math.max(340, w - 24)); }} />
      <header className="tq-cp-head">
        <span className="tq-cp-logo" aria-hidden="true"><Sparkles size={15} /></span>
        <div className="tq-cp-title"><strong>TORQVA Copilot</strong>
          <span className={`tq-cp-status ${status?.available ? 'is-ok' : 'is-off'}`} data-testid="copilot-status">
            {status == null ? 'checking the local model…' : status.available ? `${status.model} · local` : 'evidence answers only'}</span></div>
        <button type="button" className="tq-cp-icon" onClick={() => { ctl.current?.abort(); setThread([]); }} aria-label="New conversation" title="New conversation"><Plus size={15} /></button>
        <button type="button" className="tq-cp-icon" onClick={exportThread} disabled={!thread.length} aria-label="Export conversation" title="Export conversation"><Download size={15} /></button>
        <button type="button" className="tq-cp-icon" onClick={() => c.setOpen(false)} aria-label="Close Copilot" title="Close (Esc)"><X size={15} /></button>
      </header>
      <div className="tq-cp-ctx" role="group" aria-label="Context supplied to the Copilot">
        <span className="tq-cp-chip is-fixed">{c.page} · {c.mode.toLowerCase()}</span>
        {c.focus.incident && <span className="tq-cp-chip is-focus">Incident {c.focus.incident}<button type="button" aria-label="Remove incident from context" onClick={() => c.setFocus({ incident: null, evidence: null, selection: null })}><X size={11} /></button></span>}
        {(c.focus.selection || c.focus.evidence) && <span className="tq-cp-chip is-focus">Selected evidence<button type="button" aria-label="Remove selected evidence from context" onClick={() => c.setFocus((f) => ({ ...f, evidence: null, selection: null }))}><X size={11} /></button></span>}
        {CHIPS.filter(([k]) => !['incident', 'evidence'].includes(k)).map(([k, l]) => (
          <button key={k} type="button" className={`tq-cp-chip ${include.includes(k) ? 'is-on' : ''}`} aria-pressed={include.includes(k)}
            onClick={() => setInclude((s) => (s.includes(k) ? s.filter((x) => x !== k) : [...s, k]))}>{l}</button>))}
      </div>
      {status && !status.available && <p className="tq-cp-note" role="status">The local language model is unavailable ({status.reason}). Answers are built directly from the evidence, without interpretation.</p>}
      <div className="tq-cp-list" ref={listRef} aria-live="polite">
        {!thread.length && (
          <div className="tq-cp-empty"><Sparkles size={22} aria-hidden="true" /><p>Ask about the motor, an incident or any evidence on the page. Answers use only the measurements and records shown in the context chips, and numbers are checked against them.</p></div>)}
        {thread.map((m, i) => <Message key={i} m={m} mode={c.mode} onRetry={() => retry(i)} onFeedback={feedback} />)}
      </div>
      {!busy && <div className="tq-cp-sugg">{sugg.map((s) => <button key={s} type="button" className="tq-cp-s" onClick={() => send(s)}>{s}</button>)}</div>}
      <form className="tq-cp-form" onSubmit={(e) => { e.preventDefault(); send(text); }}>
        <textarea ref={inputRef} value={text} onChange={(e) => setText(e.target.value)} rows={2} maxLength={2000} placeholder="Ask about the evidence…" aria-label="Question for the Copilot"
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(text); } }} data-testid="copilot-input" />
        {busy ? <button type="button" className="tq-btn tq-cp-send" onClick={() => ctl.current?.abort()} aria-label="Stop generating" data-testid="copilot-stop"><Square size={14} /></button>
          : <button type="submit" className="tq-btn tq-primary tq-cp-send" disabled={!text.trim()} aria-label="Send" data-testid="copilot-send"><Send size={14} /></button>}
      </form>
      <p className="tq-cp-foot">The Copilot explains evidence. It cannot operate the motor or change limits.</p>
    </aside>
  );
}
