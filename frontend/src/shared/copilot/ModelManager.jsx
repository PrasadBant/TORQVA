// Copilot Model Manager: installed models, automatic or manual selection, Fast / Balanced / Deep Analysis, real resource readings and recent run timings.
// It changes only the Copilot's own settings. Nothing here is read by, or can block, motor control, telemetry or the device link.
import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw, Flame, PowerOff, AlertTriangle } from 'lucide-react';
import { api } from '../api.js';

export const SPEEDS = [
  ['fast', 'Fast', 'short answer, smallest context'],
  ['balanced', 'Balanced', 'standard answer'],
  ['deep', 'Deep Analysis', 'larger context, longer answer'],
];
const mb = (v) => (v == null ? 'unavailable' : v >= 1024 ? `${(v / 1024).toFixed(1)} GB` : `${Math.round(v)} MB`);
const pct = (v) => (v == null ? 'unavailable' : `${Math.round(v)} %`);
const sec = (v) => (v == null ? '–' : `${v.toFixed(v < 10 ? 2 : 1)} s`);

export default function ModelManager({ speed, setSpeed, model, setModel }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const load = useCallback(() => api.copilotModels().then((x) => { setD(x); setErr(null); }).catch((e) => setErr(e.message)), []);
  useEffect(() => {
    load();
    const t = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      load();
    }, 5000);
    return () => clearInterval(t);
  }, [load]);

  const [tooLarge, setTooLarge] = useState(null);                                    // { name, message } when the backend refused a model that would not fit in free memory
  const persist = (body) => api.copilotSelect(body).catch(() => {});              // best effort: a viewer cannot persist, the choice still applies to this session
  const pick = (speedKey) => { setSpeed(speedKey); persist({ speed: speedKey }); };
  const choose = async (name, force = false) => {
    setTooLarge(null);
    try {
      const r = await api.copilotSelect({ model: name, force });
      setModel(name === 'auto' ? null : name);
      if (r?.warning) setErr(r.warning); else setErr(null);
    } catch (e) {
      if (e.status === 409) { setTooLarge({ name, message: e.message }); return; }       // not applied: the model would starve the machine
      setModel(name === 'auto' ? null : name);                                          // a viewer cannot persist; the choice still applies to this session
      setErr(null);
    }
  };
  const act = async (name, action) => {
    setBusy(`${action}:${name}`);
    try { await api.copilotModelAction({ model: name, action }); setErr(null); } catch (e) { setErr(e.message); }
    setBusy(null); setTimeout(load, 1500);
  };

  const o = d?.ollama; const res = d?.resources; const last = d?.last_run;
  const assign = d?.config?.assignment || {};
  return (
    <section className="tq-cp-mm" aria-label="Model Manager" data-testid="copilot-models">
      <p className="tq-cp-mm-note">These settings affect only the Copilot. Motor control, telemetry and the device link never depend on them or on the model being available.</p>
      {err && <p className="tq-cp-err" role="alert"><AlertTriangle size={14} aria-hidden="true" /> {err}</p>}
      <div className="tq-cp-mm-row">
        <span className={`tq-cp-status ${o?.connected ? 'is-ok' : 'is-off'}`}>{!o ? 'checking…' : o.connected ? `Ollama connected${o.ollama_version ? ` · v${o.ollama_version}` : ''}` : `Ollama not reachable${o.reason ? ` — ${o.reason}` : ''}`}</span>
        <span className="tq-grow" />
        <button type="button" className="tq-cp-icon" onClick={load} aria-label="Refresh model status" title="Refresh"><RefreshCw size={13} /></button>
      </div>

      <h4>Mode</h4>
      <div className="tq-cp-seg" role="radiogroup" aria-label="Answer mode">
        {SPEEDS.map(([k, l, tip]) => (
          <button key={k} type="button" role="radio" aria-checked={speed === k} className={speed === k ? 'is-on' : ''} onClick={() => pick(k)} title={tip}>
            {l}<small>{assign[k] || '–'}</small></button>))}
      </div>

      <h4>Model</h4>
      <label className="tq-cp-sel"><span>Selection</span>
        <select value={model || 'auto'} onChange={(e) => choose(e.target.value)} aria-label="Model selection">
          <option value="auto">Automatic (benchmark-assigned per mode)</option>
          {(d?.models || []).map((m) => <option key={m.name} value={m.name}>{m.name}</option>)}
        </select></label>
      {tooLarge && (
        <div className="tq-cp-warn" role="alert" data-testid="copilot-model-refused">
          <AlertTriangle size={14} aria-hidden="true" /> <span>{tooLarge.message}</span>
          <button type="button" className="tq-btn tq-btn-sm" onClick={() => choose(tooLarge.name, true)}>Use anyway</button>
        </div>)}
      {d?.config?.source && <p className="tq-cp-mm-note">Assignments come from measured benchmarks: {d.config.source}</p>}

      <div className="tq-cp-tblwrap"><table className="tq-cp-tbl is-models" aria-label="Installed models">
        <thead><tr><th>Model</th><th>Size</th><th>Status</th><th>VRAM</th><th>Fit</th><th /></tr></thead>
        <tbody>
          {(d?.models || []).map((m) => (
            <tr key={m.name}>
              <td>{m.name}{d?.config?.notes?.[m.name] && <small title={d.config.notes[m.name]}> ⓘ</small>}</td>
              <td>{mb(m.size_mb)}</td><td>{m.loaded ? 'Loaded' : 'Unloaded'}</td><td>{m.loaded ? mb(m.vram_mb) : '–'}</td>
              <td title={m.fit?.reason || ''}>{{ ok: 'fits', slow: 'slow', too_large: 'too large', unknown: 'unknown' }[m.fit?.level] || '–'}</td>
              <td className="tq-cp-act">
                <button type="button" className="tq-cp-icon" disabled={!!busy} onClick={() => act(m.name, 'warm')} aria-label={`Warm up ${m.name}`} title="Load into memory"><Flame size={13} /></button>
                <button type="button" className="tq-cp-icon" disabled={!!busy || !m.loaded} onClick={() => act(m.name, 'unload')} aria-label={`Unload ${m.name}`} title="Unload from memory"><PowerOff size={13} /></button>
              </td></tr>))}
          {d && !d.models?.length && <tr><td colSpan={6}>No installed models were found.</td></tr>}
        </tbody>
      </table></div>

      <h4>Resources (live readings)</h4>
      <dl className="tq-cp-kv">
        <dt>CPU</dt><dd>{pct(res?.cpu_pct)}</dd>
        <dt>RAM</dt><dd>{res?.ram_used_mb != null ? `${mb(res.ram_used_mb)} of ${mb(res.ram_total_mb)} (${mb(res.ram_available_mb)} free)` : 'unavailable'}</dd>
        <dt>GPU</dt><dd>{res?.gpu_name ? `${res.gpu_name} · ${pct(res.gpu_util_pct)}` : 'unavailable'}</dd>
        <dt>VRAM</dt><dd>{res?.vram_total_mb != null ? `${mb(res.vram_used_mb)} of ${mb(res.vram_total_mb)}` : 'unavailable'}</dd>
      </dl>
      {res?.notes?.length > 0 && <p className="tq-cp-mm-note">{res.notes.join('; ')}</p>}

      <h4>Last answer</h4>
      {last ? (
        <dl className="tq-cp-kv">
          <dt>Model</dt><dd>{last.model} · {last.mode}</dd>
          <dt>First token</dt><dd>{sec(last.first_token_s)}</dd>
          <dt>Total</dt><dd>{sec(last.total_s)}</dd>
          <dt>Speed</dt><dd>{last.tokens_per_s != null ? `${last.tokens_per_s} tokens/s` : '–'}</dd>
          <dt>Model load</dt><dd>{sec(last.load_s)} · prompt {sec(last.prompt_eval_s)} ({last.prompt_tokens ?? '–'} tokens)</dd>
        </dl>) : <p className="tq-cp-mm-note">No model answer has been generated since the backend started.</p>}

      {d?.benchmark?.length > 0 && (<>
        <h4>Benchmark (frozen held-out questions, this laptop)</h4>
        <div className="tq-cp-tblwrap"><table className="tq-cp-tbl" aria-label="Benchmark results">
          <thead><tr><th>Model</th><th>Passed</th><th>Warm median</th><th>Speed</th></tr></thead>
          <tbody>{d.benchmark.map((b, i) => (
            <tr key={i}><td>{b.model}{b.think && b.think !== 'na' ? ` (think ${b.think})` : ''}</td><td>{b.pass}/{b.n}{b.hallucinations ? ` · ${b.hallucinations} ungrounded` : ''}</td>
              <td>{sec(b.warm_total_s?.median)}</td><td>{b.tokens_per_s_median != null ? `${b.tokens_per_s_median} tok/s` : '–'}</td></tr>))}</tbody>
        </table></div>
        <p className="tq-cp-mm-note">Raw model results before routing and validation; they measure the model alone.</p></>)}
    </section>
  );
}
