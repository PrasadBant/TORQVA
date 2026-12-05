// 3D Digital Twin workspace of the Pin Mapping: the viewport, its camera and filter controls, search, and the side panel that explains whatever is selected.
// The scene is built from the same API payload as the Wiring diagram and the Pin table (see scene.js), and the selection is the one PinMapping keeps, so a pin, a wire or a
// component chosen here stays chosen in the other two views. Lazy-loaded: none of the 3D code (nor the WebGL probe) is fetched until this view is opened.
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Crosshair, Info, Maximize2, Minimize2, RotateCcw, Scan, Search, X } from 'lucide-react';
import { Pill } from '../../components/components.jsx';
import { VERIFY_LABEL, PROV_TONE, stateMeta } from '../hwUtil.js';
import { CLASS_STYLE } from '../pinStyle.js';
import { FILTERS, MODES, buildSceneModel, describeSelection, isController, modeAfterSelection, searchModel, wireShown } from './scene.js';
import { PinTwinEngine } from './engine.js';
import { webgl2Available } from '../../shared/twin3d/support.js';
import { CLASS_HEX, CLASS_FALLBACK } from './parts.js';

const useTheme = () => {
  const read = () => (document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light');
  const [t, setT] = useState(read);
  useEffect(() => { const mo = new MutationObserver(() => setT(read())); mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] }); return () => mo.disconnect(); }, []);
  return t;
};

const tagOf = (c) => CLASS_STYLE[c]?.tag || c;
const dirWord = { in: 'input', out: 'output', bidir: 'bidirectional' };

/** The firmware's LED mirror, only while the link is live: otherwise the LEDs are drawn unlit, which the panel says means "state unknown". */
const ledMirror = (snap) => {
  const raw = snap?.handshake && snap?.telemetry_fresh && Array.isArray(snap.sensor_health_leds) ? snap.sensor_health_leds : null;
  return raw ? Object.fromEntries(raw.map((v, i) => [i, v])) : {};
};

function Reading({ m, snap }) {
  const rec = snap?.values?.[m.signal];
  const hasNum = rec && Number.isFinite(rec.value) && (m.status === 'ok' || m.status === 'valid' || m.status === 'stale' || rec.valid);
  const word = m.status === 'unavailable' ? 'unavailable' : String(m.status || '').replaceAll('_', ' ');
  return (
    <li data-testid={`pin3d-read-${m.signal}`}>
      <span>{m.label}</span>{' '}
      <strong className="tq-num">{hasNum ? `${Number(rec.value).toFixed(2)} ${m.unit || ''}`.trim() : '—'}</strong>{' '}
      <Pill tone={PROV_TONE[m.provenance] || 'off'}>{hasNum && rec.stale ? 'STALE' : m.provenance || 'UNAVAILABLE'}</Pill>
      {!hasNum && <span className="tq-small tq-muted"> {word}</span>}
    </li>);
}

function Panel({ model, live, data, snap, sel, onSel, onFocus, onFull }) {
  const d = describeSelection(model, sel);
  if (!d) {
    return (
      <div className="pin3d-panel-body" data-testid="pin3d-overview">
        <h3>About this view</h3>
        <p className="tq-small">Overview shows the hardware without wiring. Select a part, a pin or a wire to see only its connections; Full wiring draws every configured connection.</p>
        <dl className="tq-kv tq-small">
          <dt>Components</dt><dd>{model.counts.components}</dd>
          <dt>Signal wires</dt><dd>{model.counts.wires} (from the firmware pin table)</dd>
          <dt>Wiring inspected</dt><dd>{model.counts.verifiedWires} of {model.counts.wires}</dd>
          <dt>Source</dt><dd><code title={model.source || undefined}>{model.source ? model.source.split('/').pop() : 'not available'}</code></dd>
        </dl>
        <p className="tq-callout warn tq-small" role="note" data-testid="pin3d-board-note"><strong>Illustrative models, not to scale.</strong> {model.board.devBoard.text || 'The development board is not verified.'} The controller is drawn larger than the modules, and its pads are grouped by the part they serve, not as a header drawing. Board outlines and parts follow the common form of each module; no circuit traces are drawn.</p>
        <p className="tq-small tq-muted">{model.powerGround.text}</p>
        <p className="tq-small tq-muted">Drag to orbit · scroll to zoom · right-drag to pan · click a part, pin or wire.</p>
      </div>);
  }
  const itemOf = (c) => live[c.id] || c.item;
  if (d.kind === 'component') {
    const c = d.component; const it = itemOf(c); const m = stateMeta(it?.state);
    return (
      <div className="pin3d-panel-body" data-testid="pin3d-component">
        <h3>{c.short}</h3>
        <p className="tq-small tq-muted">{c.name}</p>
        <p className="pin3d-state"><span className={`hw-chip hw-${m.tone}`}><i aria-hidden="true">{m.glyph}</i>{it?.state_label || 'No state reported'}</span> <Pill tone={c.verification === 'physically_verified' ? 'ok' : 'off'}>{VERIFY_LABEL[c.verification] || 'Verification required'}</Pill></p>
        <p className="tq-small">{c.beginner}</p>
        {it?.evidence?.[0] && <p className="tq-small tq-muted">{it.evidence[0]}</p>}
        {it?.measurements?.length > 0 && <ul className="pin3d-reads" aria-label="Readings">{it.measurements.map((r) => <Reading key={r.signal} m={r} snap={snap} />)}</ul>}
        <h4>Connected pins</h4>
        {d.wires.length ? (
          <ul className="pin3d-pins">{d.wires.map((w) => (
            <li key={w.id}><button type="button" className="tq-linkbtn" onClick={() => onSel({ gpio: w.gpio, component: w.component, signal: w.pinName })}>{w.signal} → GPIO {w.gpio}</button> <span className="tq-small tq-muted">{tagOf(w.cls)} · {dirWord[w.direction] || w.direction}</span></li>))}</ul>
        ) : <p className="tq-small tq-muted">No signal pin is recorded for this part. {c.id === 'motor' ? 'Its power terminals are not recorded by the firmware.' : ''}</p>}
        <details className="tq-disclosure pin3d-more"><summary>Engineering details</summary>
          <dl className="tq-kv tq-small">
            <dt>Protocol</dt><dd>{c.protocol || '—'}{c.address ? ` · address ${c.address}` : ''}{c.bus ? ` · bus ${c.bus}` : ''}</dd>
            {c.electrical && <><dt>Electrical</dt><dd>{c.electrical}</dd></>}
            {it?.detection_method && <><dt>Detection</dt><dd>{it.detection_method}</dd></>}
            {it?.driver && <><dt>Driver</dt><dd>{it.driver}</dd></>}
            <dt>Configuration</dt><dd><code>{model.source || '—'}</code></dd>
          </dl>
        </details>
        <div className="pin3d-actions"><button type="button" className="tq-btn tq-small" onClick={() => onFocus(sel)}><Crosshair size={13} aria-hidden="true" /> Focus</button>
          {isController(model, c.id) && <button type="button" className="tq-btn tq-small" onClick={onFull} data-testid="pin3d-show-all-wiring">Show all wiring</button>}</div>
      </div>);
  }
  if (d.kind === 'wire') {
    const w = d.wire; const c = d.component;
    return (
      <div className="pin3d-panel-body" data-testid="pin3d-wire">
        <h3>{w.signal} → GPIO {w.gpio}</h3>
        <p className="tq-small tq-muted">{c.name}</p>
        <dl className="tq-kv tq-small">
          <dt>Signal</dt><dd><code>{w.pinName}</code></dd>
          <dt>Type</dt><dd><span className="pin3d-swatch" style={{ background: CLASS_HEX[w.cls] || CLASS_FALLBACK }} aria-hidden="true" /> {tagOf(w.cls)}</dd>
          <dt>Direction</dt><dd>{dirWord[w.direction] || w.direction} (from the controller's side)</dd>
          <dt>Protocol</dt><dd>{w.protocol}{w.address ? ` · ${w.address}` : ''}{w.bus ? ` · bus ${w.bus}` : ''}</dd>
          <dt>Endpoints</dt><dd>{c.short} {w.signal} ↔ ESP32-S3 GPIO {w.gpio}</dd>
          <dt>Wiring</dt><dd><Pill tone={w.verified ? 'ok' : 'off'}>{VERIFY_LABEL[w.verification] || 'Verification required'}</Pill> {!w.verified && <span className="tq-muted">Configured in the firmware; drawn dashed because no inspection is recorded.</span>}</dd>
          {w.shared && <><dt>Shared</dt><dd>This GPIO is shared on bus {w.bus || '—'} by design.</dd></>}
          {c.electrical && <><dt>Voltage</dt><dd>{c.electrical}</dd></>}
        </dl>
        <button type="button" className="tq-btn tq-small" onClick={() => onSel({ component: w.component })}>Select {c.short}</button>
      </div>);
  }
  const p = d.pad;
  return (
    <div className="pin3d-panel-body" data-testid="pin3d-pin">
      <h3>GPIO {p.gpio}{p.strapping ? <abbr title="Boot-strapping pin" aria-label="strapping pin"> ⚑</abbr> : null}</h3>
      <dl className="tq-kv tq-small">
        <dt>State</dt><dd>{p.state === 'assigned' ? 'Assigned in the firmware' : p.state === 'reserved' ? `Reserved: ${p.reason}` : 'Unassigned (free)'}</dd>
        <dt>Header position</dt><dd>Not verified: this model shows pads in logical order because the development board is not confirmed.</dd>
        <dt>Source</dt><dd><code title={model.source || undefined}>{model.source ? model.source.split('/').pop() : '—'}</code></dd>
      </dl>
      {p.users.length > 0 && <h4>Used by</h4>}
      <ul className="pin3d-pins">{d.wires.map((w) => (
        <li key={w.id}><button type="button" className="tq-linkbtn" onClick={() => onSel({ gpio: w.gpio, component: w.component, signal: w.pinName })}>{model.byId[w.component]?.short} {w.signal}</button>
          <span className="tq-small tq-muted"> {tagOf(w.cls)} · {dirWord[w.direction] || w.direction} · {w.protocol}</span>{w.shared && <span className="tq-small tq-muted"> · shared bus</span>}
          {model.byId[w.component]?.electrical && <span className="tq-small tq-muted"> · {model.byId[w.component].electrical}</span>}</li>))}</ul>
      {p.users.length === 0 && p.state !== 'assigned' && <p className="tq-small tq-muted">{p.state === 'reserved' ? 'Do not use this pin for a new signal.' : 'Free in the firmware table; nothing is wired to it.'}</p>}
    </div>);
}

function Legend({ wires, shifted }) {
  const present = [...new Set(wires.map((w) => w.cls))];
  return (
    <ul className={`pin3d-legend${shifted ? ' is-shifted' : ''}`} aria-label="Signal colours" data-testid="pin3d-legend">
      {present.map((k) => <li key={k}><i style={{ background: CLASS_HEX[k] || CLASS_FALLBACK }} aria-hidden="true" />{tagOf(k)}</li>)}
      <li><i className="is-dash" aria-hidden="true" />dashed = wiring not verified</li>
      <li className="tq-muted">power / ground not recorded</li>
    </ul>);
}

export default function Pin3D({ data, inventory, snap, sel, onSel, fallback }) {
  const theme = useTheme();
  const [mode, setMode] = useState(sel ? 'inspect' : 'overview');
  const [filter, setFilter] = useState('all');
  const [showAll, setShowAll] = useState(false);
  const [about, setAbout] = useState(false);
  const [touched, setTouched] = useState(false);
  const [q, setQ] = useState('');
  const [status, setStatus] = useState({ state: 'loading', reason: null });
  const [warming, setWarming] = useState(false);          // the first shader compile is running (nothing can be drawn yet)
  const [full, setFull] = useState(false);
  const wrap = useRef(null); const host = useRef(null); const layer = useRef(null); const eng = useRef(null); const bar = useRef(null); const panelEl = useRef(null);

  // The scene is rebuilt only when its structure changes (the pin table, the component list), never on a state tick.
  const struct = JSON.stringify([data.pin_signature, data.rows.length, (inventory?.items || []).map((i) => [i.id, i.name, i.group, i.short])]);
  const model = useMemo(() => buildSceneModel(data, inventory), [struct]);   // eslint-disable-line react-hooks/exhaustive-deps
  const live = useMemo(() => Object.fromEntries((inventory?.items || []).map((i) => [i.id, i])), [inventory]);
  const tones = useMemo(() => Object.fromEntries(Object.entries(live).map(([id, i]) => [id, stateMeta(i.state).tone])), [live]);
  const leds = useMemo(() => ledMirror(snap), [snap?.handshake, snap?.telemetry_fresh, JSON.stringify(snap?.sensor_health_leds)]);   // eslint-disable-line react-hooks/exhaustive-deps
  const hasSel = !!sel;
  const panelOpen = hasSel || about;

  // Choosing something in Overview opens Inspect; clearing in Inspect returns to Overview; Full wiring stays. (Arriving with a selection made in another view opens Inspect.)
  useEffect(() => { setMode((m) => modeAfterSelection(m, hasSel)); if (hasSel) setAbout(false); }, [hasSel]);

  useEffect(() => {
    let e = null;
    if (!webgl2Available()) { setStatus({ state: 'failed', reason: 'This browser has no WebGL 2.' }); return undefined; }
    try {
      e = new PinTwinEngine(host.current, layer.current, {
        onSelect: (s) => onSelRef.current(s), onHover: () => {}, onWarm: (v) => setWarming(v), onLost: () => setStatus({ state: 'failed', reason: 'The graphics context was lost (the browser or driver reclaimed it).' }),
      });
      eng.current = e; setStatus({ state: 'ready', reason: null });
    } catch (err) { setStatus({ state: 'failed', reason: `The 3D renderer could not start: ${err.message || err}` }); }
    return () => { e?.dispose(); eng.current = null; };
  }, []);
  const onSelRef = useRef(onSel); onSelRef.current = onSel;

  useEffect(() => {
    const e = eng.current; if (!e || status.state !== 'ready') return;
    try { e.setModel(model, { ledStates: leds }); } catch (err) { setStatus({ state: 'failed', reason: `A 3D model failed to build: ${err.message || err}` }); }
  }, [model, status.state]);                                            // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { eng.current?.setStates(tones, leds); }, [tones, leds, model, status.state]);
  useEffect(() => { eng.current?.setMode(mode); eng.current?.setSelection(sel, filter); }, [mode, sel, filter, model, status.state]);
  // Inspect frames what was chosen (a part with its wires, a pin, a wire's two ends), wherever the choice came from; clearing it returns to the bench view unless the person has moved the camera since.
  const selKey = sel ? `${sel.gpio ?? ''}|${sel.component ?? ''}|${sel.signal ?? ''}` : '';
  useEffect(() => { if (status.state !== 'ready') return undefined; if (!selKey) { eng.current?.releaseFraming(); return undefined; } const id = requestAnimationFrame(() => eng.current?.focus(sel, true)); return () => cancelAnimationFrame(id); }, [selKey, status.state]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { eng.current?.setTheme(theme); }, [theme, status.state]);
  useEffect(() => { eng.current?.setShowAll(showAll); }, [showAll, model, status.state]);
  useEffect(() => { const f = () => setFull(document.fullscreenElement === wrap.current); document.addEventListener('fullscreenchange', f); return () => document.removeEventListener('fullscreenchange', f); }, []);

  // The stage takes the rest of the window below the page header, so the model is in view without scrolling. The floating toolbar and the details panel cover part of it;
  // the engine frames the scene in what they leave free.
  useLayoutEffect(() => {
    const el = wrap.current; if (!el) return undefined;
    const size = () => {
      if (document.fullscreenElement === el) { el.style.height = ''; return; }
      const top = el.getBoundingClientRect().top + window.scrollY;
      el.style.height = `${Math.max(400, Math.round(window.innerHeight - top - 10))}px`;
    };
    size();
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(size) : null; ro?.observe(el.parentElement || el);
    window.addEventListener('resize', size);
    const t = setTimeout(size, 400);
    return () => { ro?.disconnect(); window.removeEventListener('resize', size); clearTimeout(t); };
  }, []);
  useLayoutEffect(() => {
    const measure = () => {
      const narrow = (host.current?.clientWidth || 0) < 760;
      const top = (bar.current?.offsetHeight || 0) + 16;
      const right = panelOpen && !narrow ? (panelEl.current?.offsetWidth || 300) + 16 : 0;
      eng.current?.setInsets(top, right);
    };
    measure();
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : null; if (bar.current) ro?.observe(bar.current); if (host.current) ro?.observe(host.current);
    return () => ro?.disconnect();
  }, [panelOpen, status.state, model, mode]);

  const results = useMemo(() => searchModel(model, q), [model, q]);
  const choose = useCallback((r) => { onSel(r.sel); setQ(''); }, [onSel]);
  const shownWires = model.wires.filter((w) => wireShown(model, w, mode, filter, sel));
  const shown = shownWires.length;
  const toggleFull = () => { if (document.fullscreenElement) document.exitFullscreen?.(); else wrap.current?.requestFullscreen?.().catch(() => {}); };
  const pickMode = (k) => { setMode(k); if (k === 'overview' && sel) onSel(null); };
  const closePanel = () => { if (hasSel) onSel(null); setAbout(false); };

  if (status.state === 'failed') return fallback(status.reason);
  return (
    <div className={`pin3d${full ? ' is-full' : ''}`} ref={wrap} data-testid="pin3d" data-status={status.state} data-mode={mode} onPointerDown={() => setTouched(true)}>
      <div className="pin3d-stage" ref={host}>
        <div className="pin3d-labels" ref={layer} aria-hidden="true" />
        {(status.state === 'loading' || warming) && <p className="pin3d-loading tq-small" role="status">{warming ? 'Preparing the 3D scene…' : 'Starting the 3D view…'}</p>}

        <div className="pin3d-bar" ref={bar} role="toolbar" aria-label="3D view controls">
          <div className="pin3d-seg" role="group" aria-label="Viewing mode">
            {MODES.map((m) => <button key={m.key} type="button" aria-pressed={mode === m.key} className={mode === m.key ? 'is-on' : ''} onClick={() => pickMode(m.key)} title={m.hint} data-testid={`pin3d-mode-${m.key}`}>{m.label}</button>)}
          </div>
          <div className="pin3d-search">
            <Search size={14} aria-hidden="true" />
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Find a part, GPIO or signal…" aria-label="Search the 3D view" role="combobox" aria-expanded={results.length > 0} aria-controls="pin3d-results" data-testid="pin3d-search"
              onKeyDown={(e) => { if (e.key === 'Enter' && results[0]) choose(results[0]); if (e.key === 'Escape') setQ(''); }} />
            {results.length > 0 && (
              <ul className="pin3d-results" id="pin3d-results" role="listbox" data-testid="pin3d-results">
                {results.map((r) => <li key={r.key} role="option" aria-selected="false"><button type="button" onClick={() => choose(r)}><strong>{r.label}</strong> <span className="tq-muted">{r.detail}</span></button></li>)}
              </ul>)}
          </div>
          {mode === 'full' && (
            <label className="pin3d-filter">Show
              <select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Connection filter" data-testid="pin3d-filter">{FILTERS.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}</select>
            </label>)}
          <span className="tq-small tq-muted pin3d-count" aria-live="polite" data-testid="pin3d-count">{mode === 'overview' ? 'no wiring shown' : filter === 'power' && mode === 'full' ? 'none recorded' : `${shown} of ${model.wires.length} wires`}</span>
          <label className="tq-check pin3d-all"><input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} data-testid="pin3d-labels" /> Pin labels</label>
          <button type="button" className={`pin3d-about${about ? ' is-on' : ''}`} onClick={() => { setAbout((v) => !v); }} aria-pressed={about} title="About this view: illustrative models, what is and is not recorded" data-testid="pin3d-about"><Info size={14} aria-hidden="true" /> Illustrative</button>
        </div>

        <div className="pin3d-cam" role="group" aria-label="Camera">
          <button type="button" className="tq-btn tq-small" onClick={() => eng.current?.reset()} aria-label="Reset view" title="Reset view" data-testid="pin3d-reset"><RotateCcw size={14} aria-hidden="true" /></button>
          <button type="button" className="tq-btn tq-small" onClick={() => eng.current?.fit(false, eng.current?.preset)} aria-label="Fit all components" title="Fit all components"><Scan size={14} aria-hidden="true" /></button>
          <button type="button" className="tq-btn tq-small" disabled={!sel} onClick={() => eng.current?.focus(sel)} aria-label="Focus selection" title="Focus selection" data-testid="pin3d-focus"><Crosshair size={14} aria-hidden="true" /></button>
          <span className="pin3d-sep" aria-hidden="true" />
          {['top', 'front', 'iso'].map((v) => <button key={v} type="button" className="tq-btn tq-small" onClick={() => eng.current?.view(v)} data-testid={`pin3d-view-${v}`}>{v === 'iso' ? 'Iso' : v[0].toUpperCase() + v.slice(1)}</button>)}
          <span className="pin3d-sep" aria-hidden="true" />
          <button type="button" className="tq-btn tq-small" onClick={toggleFull} aria-label={full ? 'Exit full screen' : 'Full screen'} aria-pressed={full} title={full ? 'Exit full screen' : 'Full screen'} data-testid="pin3d-full">{full ? <Minimize2 size={14} aria-hidden="true" /> : <Maximize2 size={14} aria-hidden="true" />}</button>
        </div>
        {mode !== 'overview' && shown > 0 && <Legend wires={shownWires} shifted={panelOpen} />}
        {mode === 'inspect' && !hasSel && <p className="pin3d-hint tq-small" data-testid="pin3d-inspect-hint">Select a part, a pin or a wire to see only its connections.</p>}
        {mode === 'overview' && !touched && !hasSel && <p className="pin3d-hint tq-small">Drag to orbit · scroll to zoom · click a part to inspect it</p>}
        {mode === 'full' && filter === 'power' && <p className="pin3d-note tq-callout tq-small" role="note">{model.powerGround.text}</p>}

        {panelOpen && (
          <aside className="pin3d-panel" ref={panelEl} aria-label="Selection details" data-testid="pin3d-panel">
            <button type="button" className="pin3d-clear tq-btn tq-small" onClick={closePanel} aria-label={hasSel ? 'Clear selection' : 'Close'} data-testid="pin3d-clear"><X size={13} aria-hidden="true" />{hasSel ? ' Clear' : ''}</button>
            <Panel model={model} live={live} data={data} snap={snap} sel={sel} onSel={onSel} onFocus={(s) => eng.current?.focus(s)} onFull={() => setMode('full')} />
          </aside>)}
      </div>
    </div>);
}
