// Pin Mapping: three views of ONE dataset (the backend parses the firmware's pinmap.h). Selecting a pin, a signal or a component in any view highlights it in all
// three. Read-only: a pin changes by changing firmware. "Configured" (what the source says) and "physically verified" (an inspection someone recorded) stay apart.
import React, { Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react';
import { Download, ZoomIn, ZoomOut, Maximize2 } from 'lucide-react';
import { api } from '../shared/api.js';
import { Disclosure, Empty, ErrorBox, Pill, DataTable, Tabs, TabPanel } from '../components/components.jsx';
import { VERIFY_LABEL, SHAPE, PINS_CACHE_KEY, readCached, writeCached, saveText, usePoll, useInventory } from './hwUtil.js';
import { CLASS_STYLE, signalCategory } from './pinStyle.js';
import { connectionIndicator } from './pin3d/live.js';

// The 3D view is a separate chunk: it is fetched only when it is shown, on a browser that has WebGL 2 (the 2D views need none of it).
const Pin3D = lazy(() => import('./pin3d/Pin3D.jsx'));

const tagOf = (c) => CLASS_STYLE[c]?.tag || c;

function Legend({ classes }) {
  return (
    <ul className="hw-legend" aria-label="Legend" data-testid="pin-legend">
      {Object.keys(CLASS_STYLE).filter((k) => !classes || classes[k]).map((k) => {
        const s = CLASS_STYLE[k];
        return (<li key={k}><svg width="38" height="10" aria-hidden="true"><line x1="1" y1="5" x2="37" y2="5" stroke={s.color} strokeWidth={s.width} strokeDasharray={s.dash || undefined} /></svg>{classes?.[k] || s.tag}</li>);
      })}
      <li><svg width="38" height="10" aria-hidden="true"><line x1="1" y1="5" x2="37" y2="5" stroke="var(--tq-muted, #888)" strokeWidth="1" strokeDasharray="2 3" opacity="0.7" /></svg>Power / ground: not recorded by the firmware, not drawn</li>
    </ul>);
}

/* ------------------------------------------------------------------ Board pinout (GPIO level) */
function BoardPinout({ data, sel, onSel }) {
  const rowsByGpio = useMemo(() => { const m = {}; data.rows.forEach((r) => { (m[r.gpio] = m[r.gpio] || []).push(r); }); return m; }, [data.rows]);
  return (
    <div data-testid="pin-board">
      <p className="tq-callout warn tq-small" role="note" data-testid="pin-board-note">
        <strong>GPIO-level view, not a header drawing.</strong> {data.board.development_board.text} The module is {data.board.module}; which header pin each GPIO reaches depends on the carrier board, so no header order is shown.
      </p>
      <ul className="hw-gpiogrid" aria-label="ESP32-S3 GPIOs">
        {data.gpios.map((g) => {
          const rows = rowsByGpio[g.gpio] || [];
          const first = rows[0];
          const isSel = sel && (sel.gpio === g.gpio || (sel.component && rows.some((r) => r.component === sel.component)));
          const cls = g.state === 'assigned' ? `is-${first?.class}` : `is-${g.state}`;
          return (
            <li key={g.gpio}>
              <button type="button" className={`hw-gpio ${cls} ${isSel ? 'is-sel' : ''}`} aria-pressed={!!isSel} onClick={() => onSel({ gpio: g.gpio, component: first?.component })} data-testid={`gpio-${g.gpio}`}
                title={g.reason || rows.map((r) => `${r.component_name}: ${r.signal}`).join(', ') || 'free'}>
                <span className="hw-gpio-n">GPIO {g.gpio}{g.strapping ? <abbr title="Boot-strapping pin" aria-label="strapping pin"> ⚑</abbr> : null}</span>
                <span className="hw-gpio-u">{g.state === 'assigned' ? rows.map((r) => `${r.component_name.split(' ')[0]} ${r.signal}`).join(', ') : g.state === 'reserved' ? (g.reason || 'reserved') : 'unassigned'}</span>
                <span className="hw-gpio-t">{g.state === 'assigned' ? tagOf(first?.class) : g.state === 'reserved' ? 'RESERVED' : 'FREE'}</span>
              </button>
            </li>);
        })}
      </ul>
      {data.not_fitted?.length > 0 && (
        <p className="tq-small tq-muted">Not fitted (defined as UNCONFIGURED in the firmware, nothing is driven or read): {data.not_fitted.map((n) => n.name).join(', ')}.</p>)}
    </div>);
}

/* ------------------------------------------------------------------ Wiring diagram */
const LEFT = ['bts7960', 'a3144', 'ds18b20', 'ina219', 'adxl345', 'buzzer'];
const ROW = 19; const HEAD = 30; const PAD = 10; const GAP = 16; const W = 940; const CW = 232; const MCU_L = 300; const MCU_R = 640;
function layout(rows) {
  const comps = {};
  rows.forEach((r) => { (comps[r.component] = comps[r.component] || { id: r.component, name: r.component_name, signals: [] }).signals.push(r); });
  const side = { left: [], right: [] };
  Object.values(comps).forEach((c) => side[LEFT.includes(c.id) ? 'left' : 'right'].push(c));
  const place = (list, x) => { let y = 20; return list.map((c) => { const h = HEAD + c.signals.length * ROW + PAD + 14; const o = { ...c, x, y, h, w: CW }; y += h + GAP; return o; }); };
  const L = place(side.left, 8); const R = place(side.right, W - CW - 8);
  const H = Math.max(...[...L, ...R].map((c) => c.y + c.h)) + 20;
  return { L, R, H };
}

function WiringDiagram({ data, sel, onSel }) {
  const { L, R, H } = useMemo(() => layout(data.rows), [data.rows]);
  const [view, setView] = useState({ k: 1, x: 0, y: 0 });
  const drag = useRef(null);
  const classes = data.classes;
  const zoom = (f) => setView((v) => ({ ...v, k: Math.min(3, Math.max(0.5, +(v.k * f).toFixed(3))) }));
  const isSel = (r) => sel && ((sel.gpio != null && sel.gpio === r.gpio) || (sel.component && sel.component === r.component && sel.signal === undefined) || (sel.signal && sel.signal === r.pin_name));
  const any = !!sel;
  const sig = (c, left) => c.signals.map((r, i) => {
    const y = c.y + HEAD + i * ROW + ROW / 2;
    const s = { ...(CLASS_STYLE[r.class] || CLASS_STYLE.gpio_out), color: signalCategory(r).hex };   // the studio's colour convention (SDA and SCL differ), the class's line style
    const x1 = left ? c.x + c.w : c.x; const x2 = left ? MCU_L : MCU_R;
    const on = isSel(r);
    return (
      <g key={r.pin_name} className={`hw-wire ${on ? 'is-sel' : any ? 'is-dim' : ''}`} onClick={() => onSel({ gpio: r.gpio, component: r.component, signal: r.pin_name })} style={{ cursor: 'pointer' }}>
        <line x1={x1} y1={y} x2={x2} y2={y} stroke={s.color} strokeWidth={on ? s.width + 1.6 : s.width} strokeDasharray={s.dash || undefined} />
        <rect x={left ? c.x + 6 : c.x + 6} y={y - ROW / 2 + 1} width={c.w - 12} height={ROW - 2} fill="transparent" />
        <text x={left ? c.x + 10 : c.x + 10} y={y + 4} className="hw-sig">{r.signal} <tspan className="hw-sig-t">{tagOf(r.class)}</tspan></text>
        <text x={left ? MCU_L + 6 : MCU_R - 6} y={y + 4} textAnchor={left ? 'start' : 'end'} className="hw-port">GPIO {r.gpio} · {r.pin_name}</text>
      </g>);
  });
  const box = (c) => {
    const verified = c.signals[0]?.verification === 'physically_verified';
    const on = sel?.component === c.id && sel.signal === undefined;
    return (
      <g key={c.id}>
        <rect x={c.x} y={c.y} width={c.w} height={c.h} rx="6" className={`hw-box ${on ? 'is-sel' : ''}`} />
        <text x={c.x + 10} y={c.y + 19} className="hw-boxt" onClick={() => onSel({ component: c.id })} style={{ cursor: 'pointer' }}>{c.name}</text>
        <text x={c.x + 10} y={c.y + c.h - 6} className="hw-boxnote">{verified ? '✓ wiring inspected' : '○ wiring not verified'} · power/GND not recorded</text>
      </g>);
  };
  return (
    <div data-testid="pin-diagram">
      <div className="hw-diagram-tools" role="group" aria-label="Diagram zoom and pan">
        <button type="button" className="tq-btn tq-small" onClick={() => zoom(1.25)} aria-label="Zoom in"><ZoomIn size={14} aria-hidden="true" /></button>
        <button type="button" className="tq-btn tq-small" onClick={() => zoom(0.8)} aria-label="Zoom out"><ZoomOut size={14} aria-hidden="true" /></button>
        <button type="button" className="tq-btn tq-small" onClick={() => setView({ k: 1, x: 0, y: 0 })} aria-label="Reset view"><Maximize2 size={14} aria-hidden="true" /></button>
        <span className="tq-small tq-muted">Drag to pan · select a wire to highlight it in every view · zoom {Math.round(view.k * 100)} %</span>
        {sel && <button type="button" className="tq-btn tq-small" onClick={() => onSel(null)}>Clear highlight</button>}
      </div>
      <div className="hw-diagram" onWheel={(e) => { if (e.ctrlKey) { e.preventDefault(); zoom(e.deltaY < 0 ? 1.1 : 0.9); } }}>
        <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Wiring diagram: each component's signals connect to the ESP32-S3 GPIO shown beside it"
          onPointerDown={(e) => { drag.current = { x: e.clientX, y: e.clientY, v: view }; e.currentTarget.setPointerCapture?.(e.pointerId); }}
          onPointerMove={(e) => { if (drag.current) setView({ ...drag.current.v, x: drag.current.v.x + (e.clientX - drag.current.x), y: drag.current.v.y + (e.clientY - drag.current.y) }); }}
          onPointerUp={() => { drag.current = null; }}>
          <g transform={`translate(${view.x} ${view.y}) scale(${view.k})`}>
            <rect x={MCU_L} y="6" width={MCU_R - MCU_L} height={H - 12} rx="8" className="hw-mcu" />
            <text x={(MCU_L + MCU_R) / 2} y="26" textAnchor="middle" className="hw-boxt">ESP32-S3 N16R8</text>
            {[...L, ...R].map(box)}
            {L.map((c) => sig(c, true))}
            {R.map((c) => sig(c, false))}
          </g>
        </svg>
      </div>
      <Legend classes={classes} />
    </div>);
}

/* ------------------------------------------------------------------ Table */
function PinTable({ data, sel, onSel }) {
  const [q, setQ] = useState('');
  const [comp, setComp] = useState('');
  const [cls, setCls] = useState('');
  const [only, setOnly] = useState(false);
  const comps = [...new Set(data.rows.map((r) => r.component))];
  const rows = data.rows.filter((r) => (!comp || r.component === comp) && (!cls || r.class === cls) && (!only || r.findings?.length)
    && (!q || `${r.component_name} ${r.signal} ${r.pin_name} gpio ${r.gpio} ${r.protocol} ${r.bus || ''} ${r.address || ''}`.toLowerCase().includes(q.toLowerCase())));
  return (
    <div data-testid="pin-table">
      <div className="hw-filters" role="search">
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search pin, GPIO, signal, bus…" aria-label="Search pins" data-testid="pin-search" />
        <select value={comp} onChange={(e) => setComp(e.target.value)} aria-label="Filter by component"><option value="">All components</option>{comps.map((c) => <option key={c} value={c}>{data.rows.find((r) => r.component === c).component_name}</option>)}</select>
        <select value={cls} onChange={(e) => setCls(e.target.value)} aria-label="Filter by type"><option value="">All types</option>{Object.entries(data.classes).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
        <label className="tq-check"><input type="checkbox" checked={only} onChange={(e) => setOnly(e.target.checked)} /> With findings</label>
      </div>
      <DataTable caption="Pin assignments" rows={rows} rowKey={(r) => r.pin_name} empty="No pin matches the filter." stack rowClass={(r) => (sel && (sel.signal === r.pin_name || (!sel.signal && (sel.gpio === r.gpio || sel.component === r.component))) ? 'is-sel' : '')}
        columns={[
          { key: 'c', label: 'Component', render: (r) => <button type="button" className="tq-linkbtn" onClick={() => onSel({ component: r.component })}>{r.component_name}</button>, sort: (r) => r.component_name },
          { key: 's', label: 'Signal', render: (r) => <button type="button" className="tq-linkbtn" onClick={() => onSel({ gpio: r.gpio, component: r.component, signal: r.pin_name })}>{r.signal}</button> },
          { key: 'g', label: 'GPIO', align: 'num', render: (r) => r.gpio, sort: (r) => r.gpio },
          { key: 'd', label: 'Dir', render: (r) => r.direction },
          { key: 't', label: 'Type', render: (r) => tagOf(r.class) },
          { key: 'p', label: 'Protocol', render: (r) => `${r.protocol}${r.address ? ` · ${r.address}` : ''}` },
          { key: 'v', label: 'Wiring', render: (r) => <Pill tone={r.verification === 'physically_verified' ? 'ok' : 'off'}>{VERIFY_LABEL[r.verification] || 'Verification required'}</Pill> },
          { key: 'f', label: 'Findings', render: (r) => (r.findings?.length ? r.findings.map((f) => f.code).join(', ') : '—') },
        ]} />
    </div>);
}

/* ------------------------------------------------------------------ Page */
/** What stands in for the 3D view when WebGL 2 is missing or the renderer fails: the same data as the logical GPIO view and the wiring diagram, plus the reason. */
function Fallback3D({ reason, data, sel, onSel, onRetry, conn }) {
  return (
    <div data-testid="pin3d-fallback">
      {conn && <div className="pin-fallback-conn"><ConnBadge conn={conn} /></div>}
      <p className="tq-callout warn tq-small" role="status"><strong>3D view unavailable.</strong> {reason} The GPIO view and the wiring diagram below show the same pin assignments; the Pin Table has every detail.
        {onRetry && <> <button type="button" className="tq-btn tq-small" onClick={onRetry} data-testid="pin3d-retry">Retry 3D view</button></>}</p>
      <BoardPinout data={data} sel={sel} onSel={onSel} />
      <WiringDiagram data={data} sel={sel} onSel={onSel} />
    </div>);
}

/** The connection indicator (live.js decides the state): a tone, a glyph and words, never colour alone; announced politely when it changes. */
function ConnBadge({ conn }) {
  return <span className={`tq-pill tq-${conn.tone} pin3d-conn`} role="status" aria-live="polite" title={conn.title} data-testid="pin-conn" data-state={conn.key}><i aria-hidden="true">{conn.glyph}</i>{conn.text}</span>;
}

/** The relative time in the indicator moves on by itself while the backend is away. */
function useMinuteClock(on) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { if (!on) return undefined; setNow(Date.now()); const t = setInterval(() => setNow(Date.now()), 30000); return () => clearInterval(t); }, [on]);
  return now;
}

export function PinMapping({ stream }) {
  const pins = usePoll(() => api.hwPins(), 15000, [], SHAPE.pins);
  const inventory = useInventory(stream).data;
  const [view, setView] = useState('3d');
  const [sel, setSel] = useState(null);
  const [err, setErr] = useState(null);
  const [noteOpen, setNoteOpen] = useState(false);
  const [tries, setTries] = useState(0);                       // bumping it remounts the 3D view with a fresh renderer (after a lost context, say)
  // The last good pin table, kept in this browser: the workspace draws from it while the backend is not answering (a copy of the wrong shape is dropped, never drawn).
  // Every good read replaces it, so a backend that comes back updates the page by itself, without a reload.
  const [cache, setCache] = useState(() => readCached(PINS_CACHE_KEY, SHAPE.pins));
  useEffect(() => { if (pins.data) setCache(writeCached(PINS_CACHE_KEY, pins.data)); }, [pins.data]);
  const d = pins.data || cache?.data || null;
  const down = !!pins.error || !!stream?.unreachable;
  const now = useMinuteClock(down);
  const conn = useMemo(() => connectionIndicator({ snap: stream?.snap, pinsError: pins.error, unreachable: stream?.unreachable, cache, now }),
    [stream?.snap, pins.error, stream?.unreachable, cache, now]);
  const tabs = [{ key: '3d', label: '3D Digital Twin' }, { key: 'diagram', label: 'Wiring Diagram' }, { key: 'table', label: 'Pin Table' }];
  if (!d) {
    // No pin table yet and none saved: the workspace shell stays, with a compact notice; the read keeps retrying by itself.
    return (
      <div className="hw-page hw-pinpage" data-testid="hw-pins">
        <section className="hw-pinwork" data-testid="hw-pin-card" aria-label="Pin mapping">
          <header className="hw-pinhead">
            <div><h3>Pin mapping</h3><p className="tq-small tq-muted">Source: firmware <code>pinmap.h</code> · read-only</p></div>
            <ConnBadge conn={conn} />
          </header>
          <div className="pin-wait" data-testid="pin-waiting">
            {pins.error
              ? <><p className="tq-small" role="status"><strong>Waiting for the backend to send the pin table · retrying</strong><span className="tq-muted"> ({String(pins.error.message || pins.error)})</span></p>
                <button type="button" className="tq-btn tq-small" onClick={() => pins.reload()} data-testid="pin-retry">Retry now</button></>
              : <Empty loading>Reading the pin table…</Empty>}
          </div>
        </section>
      </div>);
  }
  const exportAs = async (fmt) => { setErr(null); try { saveText(`torqva_pins.${fmt}`, await api.hwPinsExport(fmt), fmt === 'json' ? 'application/json' : fmt === 'md' ? 'text/markdown' : 'text/csv'); } catch (e) { setErr(e); } };
  const bad = d.findings.filter((f) => f.level !== 'info');
  const fallback = (reason) => <Fallback3D reason={reason} data={d} sel={sel} onSel={setSel} onRetry={() => setTries((t) => t + 1)} conn={conn} />;
  return (
    <div className="hw-page hw-pinpage" data-testid="hw-pins">
      <section className="hw-pinwork" data-testid="hw-pin-card" aria-label="Pin mapping">
        <header className="hw-pinhead">
          <div><h3>Pin mapping</h3><p className="tq-small tq-muted">Source: <code title={d.source.path}>{d.source.path.split('/').pop()}</code> · read-only</p></div>
          {view !== '3d' && <ConnBadge conn={conn} />}
          <Tabs label="Pin views" idBase="tq-pins" value={view} onChange={setView} tabs={tabs} />
          <span className="hw-exports"><button type="button" className="tq-btn tq-small" onClick={() => exportAs('csv')} disabled={!pins.data}><Download size={13} aria-hidden="true" /> CSV</button>
            <button type="button" className="tq-btn tq-small" onClick={() => exportAs('md')} disabled={!pins.data}>Markdown</button><button type="button" className="tq-btn tq-small" onClick={() => exportAs('json')} disabled={!pins.data}>JSON</button></span>
        </header>
        {pins.error && (
          <p className="tq-callout warn tq-small pin-offline" role="note" data-testid="pin-offline">
            <strong>{cache && !pins.data ? 'Showing the saved pin table.' : 'Showing the last pin table received.'}</strong> The pin table could not be read from the backend ({String(pins.error.message || pins.error)}); the page retries every 15 s and updates by itself.
            {' '}<button type="button" className="tq-btn tq-small" onClick={() => pins.reload()} data-testid="pin-retry">Retry now</button>
          </p>)}
        <div className="hw-pinnoterow">
          <p className={`tq-small tq-muted hw-pinnote${view === '3d' && !noteOpen ? ' is-clip' : ''}`} role="note" data-testid="pin-notice" title={view === '3d' && !noteOpen ? `${d.notice} A pin changes by changing firmware (Firmware Manager); this page cannot change one.` : undefined}>{d.notice} A pin changes by changing firmware (Firmware Manager); this page cannot change one.</p>
          {view === '3d' && <button type="button" className="hw-pinmore tq-small" onClick={() => setNoteOpen((v) => !v)} aria-expanded={noteOpen}>{noteOpen ? 'Less' : 'More'}</button>}
        </div>
        {d.sync?.firmware_matches_source === false && <p className="tq-callout warn tq-small" role="alert">The device runs firmware {d.sync.running_firmware}; this table is from source {d.sync.source_firmware}.</p>}
        <ErrorBox error={err} />
        <TabPanel tab={view} idBase="tq-pins">
          {view === '3d' && <Suspense fallback={<Empty loading>Loading the 3D view…</Empty>}><Pin3D key={tries} data={d} inventory={inventory} snap={stream?.snap} sel={sel} onSel={setSel} fallback={fallback} conn={conn} /></Suspense>}
          {view === 'diagram' && <WiringDiagram data={d} sel={sel} onSel={setSel} />}
          {view === 'table' && <><PinTable data={d} sel={sel} onSel={setSel} /><Disclosure summary="GPIO grid (logical order, no header drawing)" meta={`${d.gpios.filter((g) => g.state === 'assigned').length} assigned`} testid="pin-grid-disclosure"><BoardPinout data={d} sel={sel} onSel={setSel} /></Disclosure></>}
        </TabPanel>
        {view === 'table' && <Legend classes={d.classes} />}
      </section>
      <Disclosure summary="Pin analysis" meta={d.errors ? `${d.errors} error${d.errors > 1 ? 's' : ''}` : d.warnings ? `${d.warnings} warning${d.warnings > 1 ? 's' : ''}` : `${d.rows.length} signals · no conflicts`} testid="hw-pin-analysis">
        {!bad.length && <p className="tq-small">No duplicate GPIO, no reserved-pin use and no missing required pin in the firmware's table.</p>}
        <ul className="tq-list" aria-label="Findings">
          {d.findings.map((f, i) => <li key={i} className="hw-finding"><Pill tone={f.level === 'error' ? 'crit' : f.level === 'warning' ? 'warn' : 'info'}>{f.level}</Pill> <code>{f.code}</code> {f.gpio != null ? `GPIO ${f.gpio}: ` : ''}{f.text}</li>)}
        </ul>
        <p className="tq-small">Unassigned usable GPIOs: <strong>{d.free_gpios.length ? d.free_gpios.join(', ') : 'none offered'}</strong>. {d.free_gpios.length ? '' : 'Remaining GPIOs are reserved, strapping, or not present on this module, so none is suggested as free.'}</p>
        <Disclosure summary="Reserved and special GPIOs on the ESP32-S3 N16R8" meta={`${d.reserved_reasons.length} groups`}>
          <dl className="tq-kv">{d.reserved_reasons.map(([g, why]) => <React.Fragment key={g}><dt>GPIO {g}</dt><dd>{why}</dd></React.Fragment>)}</dl>
        </Disclosure>
      </Disclosure>
    </div>);
}
