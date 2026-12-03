// Copilot report generator: deterministic, evidence-grounded reports (markdown preview, copy, .md and PDF export). Read-only.
import React, { useState } from 'react';
import { Copy, Check, Download, FileText, AlertTriangle } from 'lucide-react';
import { api } from '../api.js';

export const REPORT_KINDS = [
  ['health', 'Overall motor health'], ['anomaly', 'Anomaly detection'], ['prediction', 'Failure prediction'], ['recommendations', 'Action recommendations'],
  ['investigation', 'Diagnostic investigation'], ['recovery', 'Recovery verification'], ['continuous', 'Continuous intelligence'], ['evaluation', 'Performance evaluation'],
  ['comparison', 'Historical recording comparison'], ['simulation', 'Simulation experiment analysis'],
];
const PAGE_KIND = { overview: 'health', live: 'health', diagnostics: 'anomaly', predictions: 'prediction', interventions: 'recommendations', tests: 'investigation', recovery: 'recovery', learning: 'continuous', evaluation: 'evaluation', workflow: 'health' };

function save(name, blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

export default function ReportPanel({ mode, page, Answer }) {
  const [kind, setKind] = useState(PAGE_KIND[page] || 'health');
  const [a, setA] = useState('');
  const [b, setB] = useState('');
  const [rep, setRep] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [copied, setCopied] = useState(false);
  const body = (format) => ({ mode, kind, format, sessions: kind === 'comparison' ? [a.trim(), b.trim()].filter(Boolean) : [] });

  const generate = async () => {
    setBusy(true); setErr(null);
    try { setRep(await api.copilotReport(body('markdown'))); } catch (e) { setErr(e.message); setRep(null); }
    setBusy(false);
  };
  const pdf = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await api.copilotReport(body('pdf'));
      const bin = atob(r.pdf_base64); const u8 = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i += 1) u8[i] = bin.charCodeAt(i);
      save(r.filename, new Blob([u8], { type: 'application/pdf' }));
    } catch (e) { setErr(e.message); }
    setBusy(false);
  };
  const copy = async () => { try { await navigator.clipboard.writeText(rep.markdown); setCopied(true); setTimeout(() => setCopied(false), 1600); } catch { /* clipboard blocked */ } };

  return (
    <section className="tq-cp-mm" aria-label="Report generator" data-testid="copilot-reports">
      <p className="tq-cp-mm-note">Reports are assembled from the analysis pages' own results and the recordings' statistics. They label measured, simulated, predicted and unavailable items, and state what has not been validated.</p>
      <label className="tq-cp-sel"><span>Report</span>
        <select value={kind} onChange={(e) => { setKind(e.target.value); setRep(null); }} aria-label="Report type">
          {REPORT_KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
      {kind === 'comparison' && (
        <div className="tq-cp-ids">
          <input value={a} onChange={(e) => setA(e.target.value)} placeholder="Recording A id (optional)" aria-label="Recording A" />
          <input value={b} onChange={(e) => setB(e.target.value)} placeholder="Recording B id (optional)" aria-label="Recording B" />
          <small>Leave empty to compare the two most recent {mode.toLowerCase()} recordings.</small></div>)}
      <div className="tq-cp-row">
        <button type="button" className="tq-btn tq-primary" onClick={generate} disabled={busy} data-testid="copilot-report-generate"><FileText size={14} aria-hidden="true" /> {busy ? 'Working…' : 'Generate report'}</button>
        {rep && <>
          <button type="button" className="tq-cp-icon" onClick={copy} aria-label="Copy report" title="Copy">{copied ? <Check size={14} /> : <Copy size={14} />}</button>
          <button type="button" className="tq-cp-icon" onClick={() => save(`torqva-${kind}-${mode.toLowerCase()}.md`, new Blob([rep.markdown], { type: 'text/markdown' }))} aria-label="Download markdown" title="Download .md"><Download size={14} /></button>
          <button type="button" className="tq-cp-icon" onClick={pdf} disabled={busy} aria-label="Download PDF" title="Download PDF">PDF</button></>}
      </div>
      {err && <p className="tq-cp-err" role="alert"><AlertTriangle size={14} aria-hidden="true" /> {err}</p>}
      {rep && <div className="tq-cp-report" data-testid="copilot-report"><Answer text={rep.markdown} /></div>}
    </section>
  );
}
