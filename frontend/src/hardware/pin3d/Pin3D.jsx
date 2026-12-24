// 3D wiring workspace of the Pin Mapping: the viewport, its camera and filter controls, search, the live layer, the hover card and the side panel that explains whatever
// is selected (a part, a GPIO pad, a signal wire, a breadboard hole, a net, a passive part or a motor-power cable).
// The scene is built from the same API payload as the Wiring diagram and the Pin table (see scene.js), and the selection is the one PinMapping keeps, so a pin, a wire or a
// component chosen here stays chosen in the other two views (they ignore the selection kinds they do not draw). Lazy-loaded: none of the 3D code (nor the WebGL probe) is
// fetched until this view is opened.
// Two sources, never mixed up: signal wires come from the firmware pin table (pinmap.h); power, ground, passives and the motor-power path come from the documentation
// (documented intent, not verified on the rig). Breadboard positions are an illustrative teaching layout. A wire or a hole has no reading of its own: the panel shows the
// reading of the component at its end, labelled as that component's.
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Activity, BookOpen, Box, Camera, Cable, Crosshair, Info, ListTree, Maximize2, Minimize2, PanelLeftClose, PanelLeftOpen, RotateCcw, Scan, Search, Tag, X } from 'lucide-react';
import { Pill } from '../../components/components.jsx';
import { VERIFY_LABEL, stateMeta } from '../hwUtil.js';
import { CATEGORY_ORDER, CLASS_STYLE, SIGNAL_CATEGORY, signalCategory } from '../pinStyle.js';
import { FILTERS, MODES, buildSceneModel, describeSelection, isController, isWiringMode, itemShown, modeAfterSelection, partById, searchModel, wireShown } from './scene.js';
import { netOfHole } from './breadboard.js';
import { PinTwinEngine } from './engine.js';
import { webgl2Available } from '../../shared/twin3d/support.js';
import { createThrottle, fmtReading, liveChips, provTone, readingOf } from './live.js';
import { QUALITY_OPTIONS, readQuality, writeQuality } from './quality.js';
import { buildGuide, loadChecklist, saveChecklist } from './guide.js';
import { componentStatus } from './diagnose.js';
import { GuidePanel, Explained } from './GuidePanel.jsx';
import { ConnectionTable } from './ConnectionTable.jsx';

const store = () => { try { return typeof localStorage !== 'undefined' ? localStorage : null; } catch { return null; } };
const SIDE_KEY = 'torqva.pin3d.side'; const LEGEND_KEY = 'torqva.pin3d.legend';
/** The legend starts collapsed on a short window (it would cover the scene); a person's own choice is stored and wins. */
const legendDefault = () => (typeof window !== 'undefined' && window.innerHeight >= 1000 ? 'open' : 'closed');
const readPref = (k, d) => { try { return store()?.getItem(k) ?? d; } catch { return d; } };
const writePref = (k, v) => { try { store()?.setItem(k, v); } catch { /* private mode */ } };
/** Does a connection record correspond to the current selection? (The list highlights the row the 3D view has chosen.) */
const recMatches = (rec, sel) => !!sel && !!rec.sel && Object.keys(rec.sel).every((k) => rec.sel[k] == null || sel[k] === rec.sel[k]) && Object.keys(sel).filter((k) => sel[k] != null).every((k) => rec.sel[k] === sel[k]);
const STATUS_GLYPH = { ok: '●', fault: '✕', unavailable: '–', stale: '⏱', disconnected: '○', unknown: '?' };
const STATUS_TONE = { ok: 'ok', fault: 'crit', unavailable: 'off', stale: 'warn', disconnected: 'off', unknown: 'off' };

const useTheme = () => {
  const read = () => (document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light');
  const [t, setT] = useState(read);
  useEffect(() => { const mo = new MutationObserver(() => setT(read())); mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] }); return () => mo.disconnect(); }, []);
  return t;
};

const tagOf = (c) => CLASS_STYLE[c]?.tag || c;
const dirWord = { in: 'input', out: 'output', bidir: 'bidirectional' };
const NET_KIND = { power: 'Power', ground: 'Ground', motor_power: 'Motor power', signal: 'Signal' };
const isPowerNet = (n) => !!n && n.kind !== 'signal' && !!n.documented;
const DOC_TEXT = 'documented intent (docs), not verified on the rig';
const FIRMWARE_NO_POWER = 'The firmware records no power or ground connection; this is drawn from the documentation.';

/** The firmware's LED mirror, only while the link is live: otherwise the LEDs are drawn unlit, which the panel says means "state unknown". */
const ledMirror = (snap) => {
  const raw = snap?.handshake && snap?.telemetry_fresh && Array.isArray(snap.sensor_health_leds) ? snap.sensor_health_leds : null;
  return raw ? Object.fromEntries(raw.map((v, i) => [i, v])) : {};
};

/** Every selection shape as one string (the camera re-frames when it changes). */
const keyOfSel = (s) => (s ? ['gpio', 'component', 'signal', 'hole', 'net', 'passive', 'cable'].map((k) => s[k] ?? '').join('|') : '');

/** "bb-sensors:12e" -> "12e"; "bb-sensors:rail-top+:7" -> "rail top+ · 7". */
const holeLabel = (id) => {
  const rest = String(id || '').split(':').slice(1).join(':');
  const r = /^rail-([a-z]+[+-]):(\d+)$/i.exec(rest);
  return r ? `rail ${r[1]} · ${r[2]}` : rest || String(id);
};
const holeParts = (id) => { const m = /:(\d+)([a-j])$/i.exec(String(id || '')); return m ? { col: Number(m[1]), row: m[2].toLowerCase() } : null; };

const partName = (model, id) => { const p = partById(model, id); return p?.short || p?.name || id || '—'; };
const netLabel = (model, id) => (id ? model.nets?.[id]?.label || id : '—');
const endText = (model, e) => (!e ? '—' : e.component ? `${partName(model, e.component)}${e.terminal ? ` ${e.terminal}` : ''}${e.pin_name && e.pin_name !== e.terminal ? ` (${e.pin_name})` : ''}` : e.net ? netLabel(model, e.net) : '—');
const passiveName = (p) => (p ? (p.label || `${p.value || ''} ${p.kind || ''}`.trim() || p.id) : '—');
const passiveById = (model, id) => (model.passives || []).find((p) => p.id === id) || null;
const cableById = (model, id) => (model.cables || []).find((c) => c.id === id) || null;
const jumperById = (model, id) => (model.jumpers || []).find((j) => j.id === id) || null;

const Link = ({ onClick, children, testid, title }) => <button type="button" className="tq-linkbtn" onClick={onClick} data-testid={testid} title={title}>{children}</button>;
const DocBadge = () => <Pill tone="warn" title="Written down as intended wiring in the project documentation; nobody has recorded checking it on the rig">Documented intent, not verified</Pill>;
const IllBadge = ({ text }) => <Pill tone="off" title={text || 'Breadboard positions are an illustrative teaching layout'}>ILLUSTRATIVE</Pill>;

/** A documented source: the file, its section and the words it says. */
function SourceRef({ source, firmware }) {
  if (!source) return <p className="tq-small tq-muted">No documented source.</p>;
  if (typeof source === 'string') return <p className="tq-small" data-testid="pin3d-source"><code>{source}</code>{firmware ? ' (firmware pin table)' : ''}</p>;
  return (
    <div className="pin3d-source" data-testid="pin3d-source">
      <p className="tq-small"><code>{source.path}</code>{source.section ? <> · <span className="tq-muted">{source.section}</span></> : null}</p>
      {source.quote && <blockquote className="tq-small">“{source.quote}”</blockquote>}
    </div>);
}

/** A reading row: the inventory's measurement read against the stream with the chips' rule (live.js), so the panel and the chips never disagree. */
function Reading({ m, snap }) {
  const r = readingOf(m, snap);
  const tag = r?.stale ? 'STALE' : m.provenance || 'UNAVAILABLE';
  const word = String(m.status || '').replaceAll('_', ' ');
  return (
    <li data-testid={`pin3d-read-${m.signal}`} title={!r && word && word.toUpperCase() !== tag ? `${m.label}: ${word}` : undefined}>
      <span className="pin3d-read-l">{m.label}</span>{' '}
      <strong className="tq-num">{r ? fmtReading(r.value, r.unit) : '—'}</strong>{' '}
      <Pill tone={r?.stale ? 'warn' : provTone(m.provenance)}>{tag}</Pill>
      {!r && word && word.toUpperCase() !== tag && <span className="tq-small tq-muted pin3d-read-w">{word}</span>}
    </li>);
}

/** The readings of one component, labelled as that component's (a wire, a hole or a net has none of its own). */
function ReadingsOf({ model, live, id, snap }) {
  const ms = live[id]?.measurements || [];
  if (!ms.length) return null;
  return (
    <div className="pin3d-readsof" data-testid={`pin3d-readsof-${id}`}>
      <h4>Reading of {partName(model, id)}</h4>
      <ul className="pin3d-reads" aria-label={`Readings of ${partName(model, id)}`}>{ms.map((m) => <Reading key={m.signal} m={m} snap={snap} />)}</ul>
    </div>);
}
const ReadingsOfAll = ({ model, live, ids, snap }) => [...new Set(ids)].filter((id) => id && live[id]?.measurements?.length && !isController(model, id)).map((id) => <ReadingsOf key={id} model={model} live={live} id={id} snap={snap} />);

/** One line per net a part or a passive touches. */
function NetList({ model, nets, onSel, testid }) {
  if (!nets.length) return null;
  return (
    <ul className="pin3d-pins" data-testid={testid}>{nets.map((n) => (
      <li key={n.id}><Link onClick={() => onSel({ net: n.id })}>{n.label || n.id}</Link> <span className="tq-small tq-muted">{NET_KIND[n.kind] || n.kind || ''}{n.voltage ? ` · ${n.voltage}` : ''}{n.documented ? ' · documented' : ' · firmware'}</span></li>))}</ul>);
}

function Panel({ model, live, snap, sel, onSel, onFocus, onFull, conn, beginner }) {
  const d = describeSelection(model, sel);
  if (!d) {
    const docs = model.powerGround?.documented;
    return (
      <div className="pin3d-panel-body" data-testid="pin3d-overview">
        <h3>About this view</h3>
        <p className="tq-small">Overview draws every connection; Beginner is a top-down plan with large labels; Realistic 3D is the assembly with a free camera; Inspect shows only what a selection touches; Engineering lists every connection in a table. Select a part, a pin, a wire or a breadboard hole to see its connections. The Guide tab walks through the wiring one connection at a time.</p>
        <dl className="tq-kv tq-small">
          <dt>Components</dt><dd>{model.counts.components}</dd>
          <dt>Signal wires</dt><dd>{model.counts.wires} (from the firmware pin table)</dd>
          <dt>Wiring inspected</dt><dd>{model.counts.verifiedWires} of {model.counts.wires}</dd>
          {docs && <><dt>Documented</dt><dd>{(model.wiring?.nets || []).length} power/ground nets · {(model.passives || []).length} passives · {(model.cables || []).length} motor-power cables</dd></>}
          {(model.boards || []).length > 0 && <><dt>Breadboards</dt><dd>{model.boards.map((b) => b.label).join(', ')} (illustrative)</dd></>}
          <dt>Source</dt><dd><code title={model.source || undefined}>{model.source ? model.source.split('/').pop() : 'not available'}</code></dd>
        </dl>
        <p className="tq-callout warn tq-small" role="note" data-testid="pin3d-board-note"><strong>Illustrative models, not to scale.</strong> {model.board.devBoard.text || 'The development board is not verified.'} The controller is drawn larger than the modules, and its pads are grouped by the part they serve, not as a header drawing. {model.illustrativeText || ''}</p>
        <p className="tq-small" data-testid="pin3d-powerground">{model.powerGround.text}</p>
        {docs && <p className="tq-small tq-muted">{model.wiring?.text}</p>}
        <p className="tq-small tq-muted">Drag to orbit · scroll to zoom · right-drag to pan · click a part, pin, wire or hole.</p>
      </div>);
  }
  if (d.kind === 'component') return <ComponentPanel model={model} d={d} sel={sel} live={live} snap={snap} onSel={onSel} onFocus={onFocus} onFull={onFull} />;
  if (d.kind === 'wire') return <WirePanel model={model} d={d} live={live} snap={snap} onSel={onSel} conn={conn} beginner={beginner} />;
  if (d.kind === 'hole') return <HolePanel model={model} d={d} live={live} snap={snap} onSel={onSel} />;
  if (d.kind === 'net') return <NetPanel model={model} d={d} live={live} snap={snap} onSel={onSel} />;
  if (d.kind === 'passive') return <PassivePanel model={model} d={d} live={live} snap={snap} onSel={onSel} />;
  if (d.kind === 'cable') return <CablePanel model={model} d={d} live={live} snap={snap} onSel={onSel} />;
  if (d.kind === 'pin' && d.pad) return <PinPanel model={model} d={d} onSel={onSel} />;
  return <div className="pin3d-panel-body"><p className="tq-small tq-muted">Nothing to describe for this selection.</p></div>;
}

/** What a status means and what to check: the possible causes, never one specific wire (diagnose.js). */
function StatusHelp({ c, it, snap }) {
  if (c.documented) return null;
  const st = componentStatus(c, it || null, snap);
  if (st.level === 'ok') return null;
  return (
    <div className={`pin3d-status is-${st.level}`} data-testid="pin3d-status" data-level={st.level}>
      <p className="tq-small"><strong>{st.label}.</strong> {st.detail}</p>
      {st.causes?.length > 0 && <><p className="tq-small tq-muted">Possible causes (the software cannot tell which):</p><ul className="tq-small">{st.causes.map((x) => <li key={x}>{x}</li>)}</ul></>}
    </div>);
}

function ComponentPanel({ model, d, sel, live, snap, onSel, onFocus, onFull }) {
  const c = d.component; const it = live[c.id] || c.item; const m = stateMeta(it?.state);
  const pl = d.placement; const board = pl && (model.boards || []).find((b) => b.id === pl.board);  return (
    <div className="pin3d-panel-body" data-testid="pin3d-component">
      <h3>{c.short}</h3>
      <p className="tq-small tq-muted">{c.name}</p>
      {c.documented
        ? <p className="pin3d-state"><DocBadge /></p>
        : <p className="pin3d-state"><span className={`hw-chip hw-${m.tone}`}><i aria-hidden="true">{m.glyph}</i>{it?.state_label || 'No state reported'}</span> <Pill tone={c.verification === 'physically_verified' ? 'ok' : 'off'}>{VERIFY_LABEL[c.verification] || 'Verification required'}</Pill></p>}
      <p className="tq-small">{c.beginner}</p>
      <StatusHelp c={c} it={it} snap={snap} />
      {c.documented && <p className="tq-small tq-muted">{c.stateLabel}.</p>}
      {it?.evidence?.[0] && <p className="tq-small tq-muted">{it.evidence[0]}</p>}
      {it?.measurements?.length > 0 && <ul className="pin3d-reads" aria-label="Readings">{it.measurements.map((r) => <Reading key={r.signal} m={r} snap={snap} />)}</ul>}
      <h4>Connected pins</h4>
      {d.wires.length ? (
        <ul className="pin3d-pins">{d.wires.map((w) => (
          <li key={w.id}><Link onClick={() => onSel({ gpio: w.gpio, component: w.component, signal: w.pinName })}>{w.signal} → GPIO {w.gpio}</Link> <span className="tq-small tq-muted">{tagOf(w.cls)} · {dirWord[w.direction] || w.direction}</span></li>))}</ul>
      ) : <p className="tq-small tq-muted">No signal pin is recorded for this part in the firmware.</p>}
      {pl && board && <>
        <h4>On the breadboard <IllBadge text={model.illustrativeText} /></h4>
        <ul className="pin3d-pins" data-testid="pin3d-comp-header">{(pl.pins || []).map((p) => (
          <li key={p.terminal}><Link onClick={() => onSel({ hole: p.holeId })}>{p.terminal} · hole {holeLabel(p.holeId)}</Link> <span className="tq-small tq-muted">{p.kind}{p.net ? ` · ${netLabel(model, p.net)}` : p.kind === 'power' || p.kind === 'ground' || p.kind === 'other' ? ' · not connected' : ''}</span></li>))}</ul>
        <p className="tq-small tq-muted">{board.label}, row {pl.row}: header positions are illustrative.</p>
      </>}
      {d.nets?.length > 0 && <><h4>Nets</h4><NetList model={model} nets={d.nets} onSel={onSel} testid="pin3d-comp-nets" /></>}
      {d.passives?.length > 0 && <>
        <h4>Passive parts</h4>
        <ul className="pin3d-pins">{d.passives.map((p) => <li key={p.id}><Link onClick={() => onSel({ passive: p.id })}>{passiveName(p)}</Link> <span className="tq-small tq-muted">documented</span></li>)}</ul>
      </>}
      {d.cables?.length > 0 && <>
        <h4>Motor-power cables</h4>
        <ul className="pin3d-pins">{d.cables.map((x) => <li key={x.id}><Link onClick={() => onSel({ cable: x.id })}>{endText(model, x.from)} → {endText(model, x.to)}</Link></li>)}</ul>
      </>}
      {d.unknowns?.length > 0 && <>
        <h4>Not documented / not verified</h4>
        <ul className="pin3d-pins pin3d-unknowns" data-testid="pin3d-comp-unknowns">{d.unknowns.map((u, i) => <li key={i} className="tq-small"><strong>{u.terminal || 'Wiring'}:</strong> {u.text}</li>)}</ul>
      </>}
      {c.documented && c.source && <><h4>Documented source</h4><SourceRef source={c.source} /></>}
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

function WirePanel({ model, d, live, snap, onSel, conn, beginner }) {
  const w = d.wire; const c = d.component;
  const it = live[w.component] || c.item;
  const st = componentStatus(c, it || null, snap);
  const j = d.jumper; const mp = d.modulePin;
  const board = mp && (model.boards || []).find((b) => b.id === mp.board);
  const path = [{ label: `ESP32-S3 GPIO ${w.gpio} pad`, sel: { gpio: w.gpio, component: w.component } }];
  if (j) path.push({ label: `Jumper wire, ${tagOf(w.cls)}`, detail: w.verified ? 'inspected' : 'dashed: not physically verified' });
  if (j?.to?.hole) path.push({ label: `Hole ${holeLabel(j.to.hole)}`, detail: `${board?.label || 'breadboard'} · its 5-hole strip`, sel: { hole: j.to.hole } });
  if (mp) path.push({ label: `${partName(model, mp.component)} pin ${mp.terminal}`, detail: `in hole ${holeLabel(mp.hole)}, same strip`, sel: { hole: mp.hole } });
  else path.push({ label: `${partName(model, w.component)} ${w.signal}`, detail: 'terminal of a part that is not on a breadboard', sel: { component: w.component } });
  return (
    <div className="pin3d-panel-body" data-testid="pin3d-wire">
      <h3>{w.signal} → GPIO {w.gpio}</h3>
      <p className="tq-small tq-muted">{c.name}</p>
      <p className="pin3d-route" data-testid="pin3d-wire-route"><span className="pin3d-pinbadge">ESP32-S3 GPIO {w.gpio}</span> <span aria-hidden="true">→</span> <span className="pin3d-pinbadge">{c.short} {w.signal}</span></p>
      {conn?.purpose && <p className="tq-small" data-testid="pin3d-wire-purpose"><Explained text={conn.purpose} /></p>}
      <dl className="tq-kv tq-small">
        <dt>Signal</dt><dd><code>{w.pinName}</code></dd>
        <dt>Type</dt><dd><span className="pin3d-swatch" style={{ background: signalCategory(w).hex }} aria-hidden="true" /> {signalCategory(w).tag} <span className="tq-muted">({tagOf(w.cls)})</span></dd>
        <dt>Direction</dt><dd>{dirWord[w.direction] || w.direction} (from the controller's side)</dd>
        <dt>Protocol</dt><dd>{w.protocol}{w.address ? ` · ${w.address}` : ''}{w.bus ? ` · bus ${w.bus}` : ''}</dd>
        <dt>Endpoints</dt><dd>{c.short} {w.signal} ↔ ESP32-S3 GPIO {w.gpio}</dd>
        <dt>Wiring</dt><dd><Pill tone={w.verified ? 'ok' : 'off'}>{VERIFY_LABEL[w.verification] || 'Verification required'}</Pill> {!w.verified && <span className="tq-muted">Configured in the firmware; drawn dashed because no inspection is recorded.</span>}</dd>
        {w.shared && <><dt>Shared</dt><dd>This GPIO is shared on bus {w.bus || '—'} by design.</dd></>}
        {c.electrical && <><dt>Voltage</dt><dd>{c.electrical}</dd></>}
      </dl>
      <h4>{mp ? 'Breadboard path' : 'Path'} {mp && <IllBadge text={model.illustrativeText} />}</h4>
      <ol className="pin3d-path" data-testid="pin3d-wire-path">{path.map((p, i) => <li key={i}>{p.sel ? <Link onClick={() => onSel(p.sel)}>{p.label}</Link> : p.label}{p.detail && <span className="tq-small tq-muted"> · {p.detail}</span>}</li>)}</ol>
      {d.passives?.length > 0 && <p className="tq-small">On this signal: {d.passives.map((p, i) => <React.Fragment key={p.id}>{i ? ', ' : ''}<Link onClick={() => onSel({ passive: p.id })}>{passiveName(p)}</Link></React.Fragment>)} (documented)</p>}
      {d.net && <p className="tq-small"><Link onClick={() => onSel({ net: d.net.id })}>Whole signal path</Link></p>}
      <ReadingsOf model={model} live={live} id={w.component} snap={snap} />
      <details className="tq-disclosure pin3d-more" open={beginner || st.level === 'fault' || st.level === 'unavailable'} data-testid="pin3d-wire-trouble"><summary>Troubleshooting</summary>
        <p className="tq-small">{c.short}: {st.label}. {st.detail}</p>
        {st.causes?.length > 0 && <ul className="tq-small">{st.causes.map((x) => <li key={x}>{x}</li>)}</ul>}
        <p className="tq-small tq-muted">With the power off, check that this wire runs from GPIO {w.gpio} to the {w.signal} pin of the {c.short} and is pushed fully home at both ends.{c.electrical ? ` Recorded requirement: ${c.electrical}` : ' No supply requirement is recorded for this part.'} A failing sensor can also be a power problem or a faulty device; the software cannot tell which wire, if any, is at fault.</p>
      </details>
      <button type="button" className="tq-btn tq-small" onClick={() => onSel({ component: w.component })}>Select {c.short}</button>
    </div>);
}

/** What occupies a hole of the strip, as words and the selection that explains it. */
function occupant(model, o) {
  if (o.type === 'pin') return { label: `${partName(model, o.component)} pin ${o.terminal}`, sel: { component: o.component } };
  if (o.type === 'passive') { const p = passiveById(model, o.id); return { label: `${passiveName(p)} (leg)`, sel: { passive: o.id } }; }
  if (o.type === 'jumper') {
    const j = jumperById(model, o.id);
    if (!j) return { label: 'Jumper wire' };
    if (j.kind === 'signal') { const w = model.wires.find((x) => x.id === j.wire); return { label: `Signal jumper from GPIO ${j.from?.gpio ?? '—'}`, sel: w ? { gpio: w.gpio, component: w.component, signal: w.pinName } : null }; }
    return { label: `${netLabel(model, j.net)} jumper (documented)`, sel: { net: j.net } };
  }
  return { label: o.type };
}

function HolePanel({ model, d, live, snap, onSel }) {
  const h = holeParts(d.hole); const b = d.board; const net = d.net;
  const rail = !h;
  return (
    <div className="pin3d-panel-body" data-testid="pin3d-hole">
      <h3>Hole {holeLabel(d.hole)}</h3>
      <p className="pin3d-state"><IllBadge text={d.text} /> {net?.documented && <DocBadge />}</p>
      <dl className="tq-kv tq-small">
        <dt>Board</dt><dd>{b?.label || '—'}{b?.holes ? ` (${b.holes} points)` : ''}</dd>
        {h ? <><dt>Column / row</dt><dd>column {h.col}, row {h.row}</dd></> : <><dt>Position</dt><dd>{holeLabel(d.hole)} (power rail)</dd></>}
        <dt>Connected to</dt><dd>{rail ? 'every hole of this rail segment' : `the 5 holes ${'abcde'.includes(h.row) ? 'a–e' : 'f–j'} of column ${h.col}`}</dd>
      </dl>
      <h4>{rail ? 'Rail segment' : 'Its 5-hole strip'}</h4>
      <ul className="pin3d-strip" data-testid="pin3d-hole-strip">{(d.strip || []).map((x) => <li key={x}><button type="button" className={`pin3d-holebtn${x === d.hole ? ' is-on' : ''}`} aria-pressed={x === d.hole} onClick={() => onSel({ hole: x })}>{holeLabel(x)}</button></li>)}</ul>
      <h4>Net</h4>
      {net ? <p className="tq-small"><Link onClick={() => onSel({ net: net.id })} testid="pin3d-hole-net">{net.label}</Link>{net.voltage ? ` · ${net.voltage}` : ''} <span className="tq-muted">{net.documented ? '(documented)' : '(firmware signal)'}</span></p>
        : <p className="tq-small" data-testid="pin3d-hole-nonet">No connection: nothing is placed in this strip.</p>}
      {d.pin?.unknown && <p className="tq-small tq-muted" data-testid="pin3d-hole-unknown">{partName(model, d.pin.component)} {d.pin.terminal}: {typeof d.pin.unknown === 'string' ? d.pin.unknown : d.pin.unknown.text}</p>}
      {d.occupants?.length > 0 && <>
        <h4>In this strip</h4>
        <ul className="pin3d-pins" data-testid="pin3d-hole-occupants">{d.occupants.map((o, i) => { const x = occupant(model, o); return <li key={`${o.hole}-${i}`}><span className="tq-num tq-small">{holeLabel(o.hole)}</span> {x.sel ? <Link onClick={() => onSel(x.sel)}>{x.label}</Link> : x.label}</li>; })}</ul>
      </>}
      <ReadingsOfAll model={model} live={live} ids={[d.pin?.component, ...(d.path?.components || [])]} snap={snap} />
      <p className="tq-small tq-muted">{d.text || model.illustrativeText}</p>
    </div>);
}

function NetPanel({ model, d, live, snap, onSel }) {
  const n = d.net; const path = d.path || {};
  const power = isPowerNet(n);
  const wire = n.wire ? model.wires.find((w) => w.id === n.wire) : null;
  return (
    <div className="pin3d-panel-body" data-testid="pin3d-net">
      <h3>{n.label}</h3>
      <p className="pin3d-state">{n.documented ? <DocBadge /> : <Pill tone="info">Configured in the firmware</Pill>} {(path.holes || []).length > 0 && <IllBadge text={model.illustrativeText} />}</p>
      <dl className="tq-kv tq-small">
        <dt>Kind</dt><dd>{NET_KIND[n.kind] || n.kind}{n.cls ? ` · ${tagOf(n.cls)}` : ''}</dd>
        {n.voltage && <><dt>Voltage</dt><dd>{n.voltage}</dd></>}
        {n.origin?.component && <><dt>From</dt><dd><Link onClick={() => onSel({ component: n.origin.component })}>{endText(model, n.origin)}</Link></dd></>}
        {wire && <><dt>Firmware</dt><dd><Link onClick={() => onSel({ gpio: wire.gpio, component: wire.component, signal: wire.pinName })}>GPIO {wire.gpio} · {wire.pinName}</Link></dd></>}
        <dt>Path</dt><dd>{(path.jumpers || []).length} jumpers · {(path.holes || []).length} breadboard holes{(path.cables || []).length ? ` · ${path.cables.length} cables` : ''}{(path.passives || []).length ? ` · ${path.passives.length} passives` : ''}</dd>
      </dl>
      {power && <p className="tq-small" data-testid="pin3d-net-firmware">{FIRMWARE_NO_POWER} It is {DOC_TEXT}.</p>}
      <h4>Members</h4>
      <ul className="pin3d-pins" data-testid="pin3d-net-members">{(n.members || []).map((m, i) => (
        <li key={`${m.component}-${m.terminal}-${i}`}><Link onClick={() => onSel({ component: m.component })}>{endText(model, m)}</Link>
          {m.hole && <> · <Link onClick={() => onSel({ hole: m.hole })}>hole {holeLabel(m.hole)}</Link></>}
          {m.note && <span className="tq-small tq-muted"> · {m.note}</span>}</li>))}</ul>
      {(path.passives || []).length > 0 && <>
        <h4>Passive parts</h4>
        <ul className="pin3d-pins">{path.passives.map((id) => <li key={id}><Link onClick={() => onSel({ passive: id })}>{passiveName(passiveById(model, id))}</Link></li>)}</ul>
      </>}
      {(path.cables || []).length > 0 && <>
        <h4>Cables</h4>
        <ul className="pin3d-pins">{path.cables.map((id) => { const x = cableById(model, id); return <li key={id}><Link onClick={() => onSel({ cable: id })}>{x ? `${endText(model, x.from)} → ${endText(model, x.to)}` : id}</Link></li>; })}</ul>
      </>}
      <h4>{n.documented ? 'Documented source' : 'Source'}</h4>
      <SourceRef source={n.source} firmware={!n.documented} />
      <ReadingsOfAll model={model} live={live} ids={path.components || []} snap={snap} />
    </div>);
}

function PassivePanel({ model, d, live, snap, onSel }) {
  const p = d.passive;
  const kindWord = p.kind === 'rc' ? 'RC filter' : p.kind === 'resistor' ? 'Resistor' : p.kind === 'capacitor' ? 'Capacitor' : 'Passive part';
  return (
    <div className="pin3d-panel-body" data-testid="pin3d-passive">
      <h3>{p.value ? `${p.value} ` : ''}{kindWord.toLowerCase()}</h3>
      <p className="tq-small tq-muted">{p.label}</p>
      <p className="pin3d-state"><DocBadge /> <IllBadge text={model.illustrativeText} /></p>
      <dl className="tq-kv tq-small">
        <dt>Value</dt><dd>{p.value || '—'}</dd>
        <dt>Purpose</dt><dd>{p.label || '—'}</dd>
        <dt>Placement</dt><dd>{p.seated ? `seated in holes ${(p.holes || []).map(holeLabel).join(' and ')}` : p.holes?.length ? `one leg in hole ${holeLabel(p.holes[0])}` : p.anchor ? `next to the ${p.anchor === 'motor_power' ? 'motor-power zone' : p.anchor}` : 'not placed'}: position illustrative</dd>
      </dl>
      <h4>Ends</h4>
      <ul className="pin3d-pins" data-testid="pin3d-passive-ends">{(d.ends || []).map((e, i) => (
        <li key={i}>{e.component ? <Link onClick={() => onSel({ component: e.component })}>{endText(model, e)}</Link>
          : e.net && model.nets?.[e.net] ? <Link onClick={() => onSel({ net: e.net })}>{netLabel(model, e.net)}</Link> : <span>{endText(model, e)}</span>}
          {e.component && e.net && model.nets?.[e.net] && <> · <Link onClick={() => onSel({ net: e.net })} title="The net this end is on">{model.nets[e.net].kind === 'signal' ? 'signal path' : netLabel(model, e.net)}</Link></>}
          {p.holes?.[i] && <> · <Link onClick={() => onSel({ hole: p.holes[i] })}>hole {holeLabel(p.holes[i])}</Link></>}</li>))}
        {p.openEnds > 0 && <li className="tq-small tq-muted">Other end: not documented, so its leg is drawn open (never invented).</li>}</ul>
      {p.note && <p className="tq-small tq-muted" data-testid="pin3d-passive-note">{p.note}</p>}
      <h4>Documented source</h4>
      <SourceRef source={d.source} />
      <ReadingsOfAll model={model} live={live} ids={(d.ends || []).map((e) => e.component)} snap={snap} />
    </div>);
}

function CablePanel({ model, d, live, snap, onSel }) {
  const c = d.cable;
  return (
    <div className="pin3d-panel-body" data-testid="pin3d-cable">
      <h3>{endText(model, c.from)} → {endText(model, c.to)}</h3>
      <p className="pin3d-state"><DocBadge /></p>
      <dl className="tq-kv tq-small">
        <dt>From</dt><dd>{c.from?.component ? <Link onClick={() => onSel({ component: c.from.component })}>{endText(model, c.from)}</Link> : '—'}</dd>
        <dt>To</dt><dd>{c.to?.component ? <Link onClick={() => onSel({ component: c.to.component })}>{endText(model, c.to)}</Link> : '—'}</dd>
        <dt>Net</dt><dd>{c.net && model.nets?.[c.net] ? <Link onClick={() => onSel({ net: c.net })}>{netLabel(model, c.net)}</Link> : 'not named in the docs'}</dd>
      </dl>
      <p className="tq-small" data-testid="pin3d-cable-note">Motor power: drawn off the breadboards as a heavy cable in its own zone, never through a breadboard strip. {FIRMWARE_NO_POWER}</p>
      {d.note && <p className="tq-callout warn tq-small" role="note" data-testid="pin3d-cable-ambiguity">{d.note}</p>}
      <h4>Documented source</h4>
      <SourceRef source={d.source} />
      <ReadingsOfAll model={model} live={live} ids={[c.from?.component, c.to?.component]} snap={snap} />
    </div>);
}

function PinPanel({ model, d, onSel }) {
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
        <li key={w.id}><Link onClick={() => onSel({ gpio: w.gpio, component: w.component, signal: w.pinName })}>{model.byId[w.component]?.short} {w.signal}</Link>
          <span className="tq-small tq-muted"> {tagOf(w.cls)} · {dirWord[w.direction] || w.direction} · {w.protocol}</span>{w.shared && <span className="tq-small tq-muted"> · shared bus</span>}
          {model.byId[w.component]?.electrical && <span className="tq-small tq-muted"> · {model.byId[w.component].electrical}</span>}</li>))}</ul>
      {p.users.length === 0 && p.state !== 'assigned' && <p className="tq-small tq-muted">{p.state === 'reserved' ? 'Do not use this pin for a new signal.' : 'Free in the firmware table; nothing is wired to it.'}</p>}
    </div>);
}

/**
 * Legend of what is drawn: the signal categories present (colour AND name, never colour alone), the documented power styles (when the docs describe wiring), passives,
 * and the honesty lines. The colours are the studio's convention, not the colours of the physical wires. Collapsible to a single line.
 */
function Legend({ wires, docs, open, onToggle }) {
  const present = new Set(wires.map((w) => signalCategory(w).key));
  if (docs) { present.add('power'); present.add('ground'); present.add('motor_power'); }
  const cats = CATEGORY_ORDER.filter((k) => present.has(k)).map((k) => SIGNAL_CATEGORY[k]);
  return (
    <div className={`pin3d-legend${open ? '' : ' is-closed'}`} data-testid="pin3d-legend">
      <button type="button" className="pin3d-legend-head" onClick={onToggle} aria-expanded={open} data-testid="pin3d-legend-toggle">Signal legend</button>
      {<>
        <ul aria-label="Legend" hidden={!open}>
          {cats.map((c) => <li key={c.key} data-cat={c.key}><i style={{ background: c.hex }} aria-hidden="true" className={c.key === 'motor_power' ? 'is-heavy' : ''} />{c.tag}</li>)}
          {docs && <li><i className="is-passive" aria-hidden="true" />resistor / capacitor</li>}
          <li><i className="is-dash" aria-hidden="true" />dashed = not physically verified</li>
        </ul>
        <details className="pin3d-legend-about" hidden={!open}>
          <summary>About colours</summary>
          <p className="pin3d-legend-note">Colours are a viewing convention, not the real wire colours. Wires join only at a pin, a breadboard strip or a rail; wires that cross are never connected. Breadboard layout illustrative · {docs ? 'firmware records no power/ground; drawn from docs' : 'power / ground not recorded'}.</p>
        </details>
      </>}
    </div>);
}

/** A small orientation gizmo: three axis tips the engine places as the camera turns; a click on one looks along it. */
function Gizmo({ gref, onView }) {
  return (
    <div className="pin3d-gizmo" ref={gref} role="group" aria-label="Orientation" data-testid="pin3d-gizmo">
      {[['x', 'side', 'X: look from the side'], ['y', 'top', 'Y: look from above'], ['z', 'front', 'Z: look from the front']].map(([k, v, t]) => (
        <button key={k} type="button" data-axis={k} className={`pin3d-gizmo-ax is-${k}`} onClick={() => onView(v)} title={t} aria-label={t}><span>{k.toUpperCase()}</span></button>))}
    </div>);
}

/** What the hover card says beside the name: the kind and its protocol or net. */
function hoverInfo(model, h) {
  const s = h?.sel || {};
  if (s.signal) { const w = model.wires.find((x) => x.pinName === s.signal); return { kind: 'Signal wire', detail: w ? `${tagOf(w.cls)} · ${w.protocol}${w.bus ? ` · bus ${w.bus}` : ''} · GPIO ${w.gpio}` : '' }; }
  if (s.hole) { const n = netOfHole(model, s.hole); return { kind: 'Breadboard hole · illustrative', detail: n ? netLabel(model, n) : 'no connection' }; }
  if (s.net) { const n = model.nets?.[s.net]; return { kind: n?.documented ? 'Documented net' : 'Signal net', detail: [n?.voltage, NET_KIND[n?.kind]].filter(Boolean).join(' · ') }; }
  if (s.passive) { const p = passiveById(model, s.passive); return { kind: 'Passive · documented', detail: p ? [p.value, p.label].filter(Boolean).join(' · ') : '' }; }
  if (s.cable) { const c = cableById(model, s.cable); return { kind: 'Motor-power cable · documented', detail: c?.net ? netLabel(model, c.net) : '' }; }
  if (s.gpio != null) return { kind: 'GPIO pad', detail: s.component ? partName(model, s.component) : '' };
  if (s.component) { const c = partById(model, s.component); return { kind: c?.documented ? 'Documented part' : 'Component', detail: [c?.protocol, c?.address, c?.bus ? `bus ${c.bus}` : null].filter(Boolean).join(' · ') }; }
  return { kind: h?.kind || '', detail: '' };
}

/** How many power/ground jumpers, passives and cables the current mode and filter draw (the model's rule, itemShown). */
function docCounts(model, mode, filter, sel) {
  const count = (list) => list.filter((x) => itemShown(model, x, mode, filter, sel)).length;
  return {
    jumpers: count((model.jumpers || []).filter((j) => j.kind !== 'signal')),
    passives: count(model.passives || []),
    cables: count(model.cables || []),
  };
}

/** The component explorer: every part with its plain-language status (diagnose.js: never a reading, never a specific wire). */
function Explorer({ model, live, snap, sel, onSel }) {
  const parts = [...model.components, ...(model.documentedParts || [])];
  return (
    <ul className="pin3d-explorer" aria-label="Components" data-testid="pin3d-explorer">
      {parts.map((c) => {
        const st = c.documented ? { level: 'unknown', label: 'Documented part (not reported by the firmware)' } : componentStatus(c, live[c.id] || null, snap);
        const on = sel?.component === c.id && !sel.signal && sel.gpio == null;
        return (
          <li key={c.id}>
            <button type="button" className={`pin3d-explorer-item${on ? ' is-on' : ''}`} aria-pressed={on} onClick={() => onSel(on ? null : { component: c.id })} data-testid={`pin3d-explorer-${c.id}`} title={st.detail || st.label}>
              <span className={`pin3d-dot tq-${STATUS_TONE[st.level] || 'off'}`} aria-hidden="true">{STATUS_GLYPH[st.level] || '?'}</span>
              <span className="pin3d-explorer-name">{c.short}</span>
              <span className="pin3d-explorer-state tq-small tq-muted">{st.label}</span>
            </button>
          </li>);
      })}
    </ul>);
}

const SIDE_TABS = [
  { key: 'parts', label: 'Parts', icon: Box },
  { key: 'wiring', label: 'Wiring', icon: Cable },
  { key: 'guide', label: 'Guide', icon: BookOpen },
];

const NARROW_FREE_PX = 320;      // part of a narrow stage that no toolbar, sheet or legend may cover

export default function Pin3D({ data, inventory, snap, sel, onSel, fallback, conn = null }) {
  const theme = useTheme();
  const [mode, setMode] = useState(sel ? 'inspect' : 'overview');
  const [filter, setFilter] = useState('all');
  const [showAll, setShowAll] = useState(false);
  const [about, setAbout] = useState(false);
  const [touched, setTouched] = useState(false);
  const [touch, setTouch] = useState(false);
  const [q, setQ] = useState('');
  const [active, setActive] = useState(0);
  const [listOpen, setListOpen] = useState(true);
  const [liveOn, setLiveOn] = useState(null);             // null = follow the device (on while it is live); a click keeps the person's choice
  const [hover, setHover] = useState(null);
  const [status, setStatus] = useState({ state: 'loading', reason: null });
  const [warming, setWarming] = useState(false);          // the first shader compile is running (nothing can be drawn yet)
  const [full, setFull] = useState(false);
  const [quality, setQualityState] = useState(() => readQuality(store()));
  const [qLevel, setQLevel] = useState(null);             // the concrete preset Auto is using
  const [projection, setProjection] = useState('perspective');
  const [side, setSideState] = useState(() => { const v = readPref(SIDE_KEY, 'parts'); return v === 'none' ? null : SIDE_TABS.some((t) => t.key === v) ? v : 'parts'; });
  const [legendOpen, setLegendOpen] = useState(() => readPref(LEGEND_KEY, legendDefault()) !== 'closed');
  const [done, setDone] = useState(() => loadChecklist(store()));
  const [guideIdx, setGuideIdx] = useState(0);
  const [guideComp, setGuideComp] = useState(null);
  const [connQ, setConnQ] = useState('');
  const [shotMsg, setShotMsg] = useState('');
  const wrap = useRef(null); const host = useRef(null); const layer = useRef(null); const eng = useRef(null); const bar = useRef(null); const panelEl = useRef(null);
  const dock = useRef(null); const sideEl = useRef(null); const sheetEl = useRef(null); const gizmo = useRef(null);

  // The scene is rebuilt only when its structure changes (the pin table, the documented wiring, the component list), never on a state tick.
  const struct = JSON.stringify([data.pin_signature, data.rows.length, data.wiring ? JSON.stringify(data.wiring).length : 0, data.wiring?.status || null,
    (inventory?.items || []).map((i) => [i.id, i.name, i.group, i.short])]);
  const model = useMemo(() => buildSceneModel(data, inventory), [struct]);   // eslint-disable-line react-hooks/exhaustive-deps
  const guide = useMemo(() => buildGuide(model), [model]);
  const live = useMemo(() => Object.fromEntries((inventory?.items || []).map((i) => [i.id, i])), [inventory]);
  const tones = useMemo(() => Object.fromEntries(Object.entries(live).map(([id, i]) => [id, stateMeta(i.state).tone])), [live]);
  const leds = useMemo(() => ledMirror(snap), [snap?.handshake, snap?.telemetry_fresh, JSON.stringify(snap?.sensor_health_leds)]);   // eslint-disable-line react-hooks/exhaustive-deps
  const hasSel = !!sel;
  const panelOpen = hasSel || about;
  const docs = !!model.powerGround?.documented;
  const wiringMode = isWiringMode(mode);

  const setSide = (v) => { setSideState(v); writePref(SIDE_KEY, v || 'none'); };
  const toggleLegend = () => setLegendOpen((v) => { writePref(LEGEND_KEY, v ? 'closed' : 'open'); return !v; });
  const pickQuality = (k) => { setQualityState(k); writeQuality(store(), k); const lvl = eng.current?.setQuality(k); if (lvl) setQLevel(lvl); };

  // Choosing something in Overview or Realistic opens Inspect; clearing in Inspect returns to Overview; Beginner and Engineering keep their mode (the selection is lit, the
  // rest faded). Arriving with a selection made in another view opens Inspect.
  useEffect(() => { setMode((m) => modeAfterSelection(m, hasSel)); if (hasSel) setAbout(false); }, [hasSel]);

  const hoverRaf = useRef(0); const hoverNext = useRef(null);
  const [hostTry, setHostTry] = useState(0);
  useEffect(() => {
    let e = null;
    if (!webgl2Available()) { setStatus({ state: 'failed', reason: 'This browser has no WebGL 2.' }); return undefined; }
    // Defensive: if the stage is not attached yet, wait a frame instead of reporting the renderer as failed; give up after a few frames.
    if (!host.current || !layer.current) {
      if (hostTry >= 10) { setStatus({ state: 'failed', reason: 'The 3D stage was not attached to the page.' }); return undefined; }
      const id = requestAnimationFrame(() => setHostTry((n) => n + 1)); return () => cancelAnimationFrame(id);
    }
    try {
      e = new PinTwinEngine(host.current, layer.current, {
        quality,
        onSelect: (s) => onSelRef.current(s),
        // Hover arrives at pointer rate: one React update per frame at most.
        onHover: (h) => { hoverNext.current = h; if (!hoverRaf.current) hoverRaf.current = requestAnimationFrame(() => { hoverRaf.current = 0; setHover(hoverNext.current); }); },
        onWarm: (v) => setWarming(v), onLost: () => setStatus({ state: 'failed', reason: 'The graphics context was lost (the browser or driver reclaimed it).' }),
        onQuality: (x) => setQLevel(x.level), onProjection: (p) => setProjection(p),
      });
      eng.current = e; setQLevel(e.preset_q?.key || null); setStatus({ state: 'ready', reason: null });
    } catch (err) { setStatus({ state: 'failed', reason: `The 3D renderer could not start: ${err.message || err}` }); }
    return () => { if (hoverRaf.current) cancelAnimationFrame(hoverRaf.current); hoverRaf.current = 0; e?.dispose(); eng.current = null; };
  }, [hostTry]);   // eslint-disable-line react-hooks/exhaustive-deps
  const onSelRef = useRef(onSel); onSelRef.current = onSel;

  useEffect(() => {
    const e = eng.current; if (!e || status.state !== 'ready') return;
    try { e.setModel(model, { ledStates: leds }); } catch (err) { setStatus({ state: 'failed', reason: `A 3D model failed to build: ${err.message || err}` }); }
  }, [model, status.state]);                                            // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { eng.current?.setStates(tones, leds); }, [tones, leds, model, status.state]);
  useEffect(() => { eng.current?.setMode(mode); eng.current?.setSelection(sel, filter); }, [mode, sel, filter, model, status.state]);
  // Inspect frames what was chosen (a part with its wires, a pin, a wire's two ends, a hole's strip, a net), wherever the choice came from; clearing it returns to the
  // overall view unless the person has moved the camera since.
  const selKey = keyOfSel(sel);
  useEffect(() => { if (status.state !== 'ready') return undefined; if (!selKey) { eng.current?.releaseFraming(); return undefined; } const id = requestAnimationFrame(() => eng.current?.focus(sel, true)); return () => cancelAnimationFrame(id); }, [selKey, status.state]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { eng.current?.setTheme(theme); }, [theme, status.state]);
  useEffect(() => { eng.current?.setShowAll(showAll); }, [showAll, model, status.state]);
  useEffect(() => { eng.current?.setGizmo(gizmo.current); }, [status.state]);
  useEffect(() => { const f = () => setFull(document.fullscreenElement === wrap.current); document.addEventListener('fullscreenchange', f); return () => document.removeEventListener('fullscreenchange', f); }, []);
  useEffect(() => { saveChecklist(store(), done); }, [done]);

  // ---- live layer: chips above the sensors, from valid readings only, at most 4 updates a second
  const liveShown = liveOn ?? (conn?.key === 'live');
  const chips = useMemo(() => (liveShown ? liveChips(model, inventory, snap) : null), [liveShown, model, inventory, snap]);
  const throttle = useRef(null);
  useEffect(() => { throttle.current = createThrottle((c) => eng.current?.setLiveChips?.(c), 250); return () => { throttle.current?.cancel(); throttle.current = null; }; }, []);
  useEffect(() => {
    if (status.state !== 'ready') return;
    if (!chips) { throttle.current?.cancel(); eng.current?.setLiveChips?.(null); } else throttle.current?.push(chips);
  }, [chips, status.state]);

  // The stage takes the rest of the window below the page header, so the model is in view without scrolling. The floating toolbar, the explorer, the details panel and the
  // Engineering table cover part of it; the engine frames the scene in what they leave free.
  const narrowNeed = useRef(0);                                         // height a narrow stage needs: what covers it plus the free part of the bench
  const resize = useRef(null);
  useLayoutEffect(() => {
    const el = wrap.current; if (!el) return undefined;
    const size = () => {
      if (document.fullscreenElement === el) { el.style.height = ''; return; }
      const top = el.getBoundingClientRect().top + window.scrollY;
      // A narrow stage wraps its toolbar onto more rows and turns the panels into sheets: it grows with what covers it (the page scrolls).
      el.style.height = `${Math.max(el.clientWidth < 760 ? Math.max(640, narrowNeed.current) : 460, Math.round(window.innerHeight - top - 10))}px`;
    };
    resize.current = size;
    size();
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(size) : null; ro?.observe(el.parentElement || el);
    window.addEventListener('resize', size);
    const t = setTimeout(size, 400);
    return () => { ro?.disconnect(); window.removeEventListener('resize', size); clearTimeout(t); };
  }, []);
  const engineering = mode === 'engineering';
  useLayoutEffect(() => {
    const measure = () => {
      const narrow = (wrap.current?.clientWidth || 0) < 760;             // the same width at which the CSS container query turns the panels into sheets
      const top = (bar.current?.offsetHeight || 0) + 16;
      wrap.current?.style.setProperty('--pin3d-bar-h', `${bar.current?.offsetHeight || 48}px`);   // the docked panels start below the toolbar, however many rows it wraps to
      const right = panelOpen && !narrow ? (panelEl.current?.offsetWidth || 300) + 16 : 0;
      const left = side && !narrow ? (sideEl.current?.offsetWidth || 0) + 16 : 0;
      const sheet = engineering ? (sheetEl.current?.offsetHeight || 0) + 12 : 0;
      wrap.current?.style.setProperty('--pin3d-sheet-h', `${sheet}px`);
      wrap.current?.style.setProperty('--pin3d-dock-h', `${dock.current?.offsetHeight || 0}px`);   // the narrow explorer sheet stands on the dock
      // the camera row and the legend also cover the stage: frame the bench above them, with a fixed allowance for the hint so it does not refit when the hint goes
      const hintH = dock.current?.querySelector('.pin3d-hint')?.offsetHeight || 0;
      const dockH = Math.max(0, (dock.current?.offsetHeight || 0) - (hintH ? hintH + 6 : 0)) + 32;
      const controls = engineering && !narrow ? 0 : dockH;            // wide Engineering keeps its own framing: the table already takes most of the height; a narrow stage has grown for it
      const bottom = Math.max(sheet + controls, panelOpen && narrow ? (panelEl.current?.offsetHeight || 0) + 16 : 0, side && narrow && !panelOpen && !engineering ? (sideEl.current?.offsetHeight || 0) + (dock.current?.offsetHeight || 0) + 24 : 0);
      // Narrow: the sheets have fixed maximum heights (hardware.css), so this does not feed back. The hint counts as a fixed allowance: the stage must not shrink under the first drag.
      const cover = panelOpen ? (panelEl.current?.offsetHeight || 0) + 16 : (engineering ? sheet : side ? (sideEl.current?.offsetHeight || 0) + 8 : 0) + dockH + 16;
      narrowNeed.current = narrow ? top + cover + NARROW_FREE_PX : 0;
      if (narrow) resize.current?.();
      eng.current?.setInsets(top, right, bottom, left);
    };
    measure();
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : null;
    [bar.current, host.current, panelEl.current, sideEl.current, sheetEl.current, dock.current].forEach((x) => { if (x) ro?.observe(x); });
    return () => ro?.disconnect();
  }, [panelOpen, status.state, model, mode, side, engineering]);

  // ---- search (combobox + listbox; the active option is announced through aria-activedescendant)
  const results = useMemo(() => searchModel(model, q, 10), [model, q]);
  useEffect(() => { setActive(0); setListOpen(true); }, [q]);
  const open = listOpen && results.length > 0;
  const choose = useCallback((r) => { onSel(r.sel); setQ(''); }, [onSel]);
  const onSearchKey = (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); if (!open && results.length) setListOpen(true); else setActive((i) => (results.length ? (i + 1) % results.length : 0)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((i) => (results.length ? (i - 1 + results.length) % results.length : 0)); }
    else if (e.key === 'Enter') { if (open && results[active]) { e.preventDefault(); choose(results[active]); } }
    else if (e.key === 'Escape') { if (open) setListOpen(false); else setQ(''); }
  };

  // ---- guided wiring: a step selects what it is about, so the camera frames it and its two pins are lit (the checklist is the person's own report, nothing else)
  const focusStep = useCallback((s) => { if (s?.sel) onSel(s.sel); }, [onSel]);
  const toggleDone = (id) => setDone((d) => { const n = new Set(d); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  // ---- screenshot: the 3D view as drawn, with its visible labels painted on (no data is sent anywhere; the browser saves the file)
  const takeShot = () => {
    const url = eng.current?.snapshot();
    if (!url) { setShotMsg('Screenshot unavailable'); return; }
    const a = document.createElement('a'); a.href = url; a.download = `torqva-wiring-${mode}-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.png`;
    document.body.appendChild(a); a.click(); a.remove();
    setShotMsg('Screenshot saved'); setTimeout(() => setShotMsg(''), 2500);
  };

  const shownWires = model.wires.filter((w) => wireShown(model, w, mode, filter, sel));
  const shown = shownWires.length;
  const doc = docCounts(model, mode, filter, sel);
  const toggleFull = () => { if (document.fullscreenElement) document.exitFullscreen?.(); else wrap.current?.requestFullscreen?.().catch(() => {}); };
  const pickMode = (k) => { setMode(k); if (k === 'overview' && sel && mode === 'inspect') onSel(null); };
  const closePanel = () => { if (hasSel) onSel(null); setAbout(false); };
  const countMore = [doc.jumpers ? `${doc.jumpers} power jumpers` : null, doc.passives ? `${doc.passives} passives` : null, doc.cables ? `${doc.cables} cables` : null].filter(Boolean).join(' · ');
  const countText = <>{`${shown} of ${model.wires.length} wires`}{countMore && <span className="pin3d-count-x">{` · ${countMore}`}</span>}</>;
  const hi = hover && !touch && Number.isFinite(hover.x) && Number.isFinite(hover.y) && (hover.label || hover.sel) ? { ...hoverInfo(model, hover), label: hover.label } : null;
  const selectedConn = (model.connections || []).find((c) => recMatches(c, sel)) || null;
  const modeHint = MODES.find((m) => m.key === mode)?.hint || '';

  if (status.state === 'failed') return fallback(status.reason);
  return (
    <div className={`pin3d${full ? ' is-full' : ''}${side ? ' has-side' : ''}`} ref={wrap} data-testid="pin3d" data-side={side || 'none'} data-status={status.state} data-mode={mode} data-projection={projection}
      onPointerDown={(e) => { setTouched(true); setTouch(e.pointerType === 'touch'); }}
      onKeyDown={(e) => { if (e.key === 'Escape' && panelOpen && !/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) closePanel(); }}>
      <div className="pin3d-stage" ref={host}>
        <div className="pin3d-labels" ref={layer} aria-hidden="true" />
        {(status.state === 'loading' || warming) && <p className="pin3d-loading tq-small" role="status">{warming ? 'Preparing the 3D scene…' : 'Starting the 3D view…'}</p>}

        <div className="pin3d-bar" ref={bar} role="toolbar" aria-label="3D view controls">
          <div className="pin3d-seg" role="group" aria-label="Viewing mode">
            {MODES.map((m) => <button key={m.key} type="button" aria-pressed={mode === m.key} className={mode === m.key ? 'is-on' : ''} onClick={() => pickMode(m.key)} title={m.hint} data-testid={`pin3d-mode-${m.key}`}>{m.label}</button>)}
          </div>
          <div className="pin3d-search">
            <Search size={14} aria-hidden="true" />
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Find a part, GPIO, signal, protocol, hole (12e), net (3.3 V)…" aria-label="Search the 3D view"
              role="combobox" aria-expanded={open} aria-controls="pin3d-results" aria-autocomplete="list" aria-activedescendant={open ? `pin3d-opt-${active}` : undefined}
              data-testid="pin3d-search" onKeyDown={onSearchKey} onBlur={() => setListOpen(false)} onFocus={() => setListOpen(true)} />
            {open && (
              <ul className="pin3d-results" id="pin3d-results" role="listbox" aria-label="Search results" data-testid="pin3d-results">
                {results.map((r, i) => (
                  <li key={r.key} id={`pin3d-opt-${i}`} role="option" aria-selected={i === active} className={i === active ? 'is-active' : ''}
                    onMouseDown={(e) => { e.preventDefault(); choose(r); }} onMouseEnter={() => setActive(i)}>
                    <strong>{r.label}</strong> <span className="tq-muted">{r.detail}</span>{r.kind && <span className="pin3d-kind">{r.kind}</span>}
                  </li>))}
              </ul>)}
          </div>
          {wiringMode && (
            <label className="pin3d-filter"><span className="pin3d-filter-word">Show</span>
              <select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Connection filter" data-testid="pin3d-filter">{FILTERS.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}</select>
            </label>)}
          <span className="tq-small tq-muted pin3d-count" aria-live="polite" data-testid="pin3d-count" title={`${shown} of ${model.wires.length} wires${countMore ? ` · ${countMore}` : ''}`}>{countText}</span>
          <span className="pin3d-bar-end">
            <button type="button" className={`pin3d-toggle${liveShown ? ' is-on' : ''}`} aria-pressed={liveShown} onClick={() => setLiveOn(!liveShown)} data-testid="pin3d-live"
              aria-label="Live values" title={liveShown ? 'Live values: hide the readings above the sensors' : 'Live values: show readings above the sensors (only valid readings; nothing without a source)'}><Activity size={14} aria-hidden="true" /><span className="pin3d-btxt2"> Live values</span></button>
            <label className="tq-check pin3d-all" title="Pin labels"><input type="checkbox" checked={showAll || mode === 'beginner'} disabled={mode === 'beginner'} onChange={(e) => setShowAll(e.target.checked)} aria-label="Pin labels" data-testid="pin3d-labels" /><Tag size={13} aria-hidden="true" /><span className="pin3d-btxt"> Pin labels</span></label>
            <label className="pin3d-quality" title={`Graphics quality${quality === 'auto' && qLevel ? ` (Auto is using ${qLevel})` : ''}`}><span className="pin3d-btxt">Quality</span>
              <select value={quality} onChange={(e) => pickQuality(e.target.value)} aria-label="Graphics quality" data-testid="pin3d-quality" data-level={qLevel || ''}>
                {QUALITY_OPTIONS.map((o) => <option key={o.key} value={o.key} title={o.hint}>{o.key === 'auto' && quality === 'auto' && qLevel ? `Auto (${qLevel})` : o.label}</option>)}
              </select>
            </label>
            {conn && <span className={`tq-pill tq-${conn.tone} pin3d-conn`} role="status" aria-live="polite" title={conn.title} data-testid="pin3d-conn" data-state={conn.key}><i aria-hidden="true">{conn.glyph}</i>{conn.text}</span>}
            <button type="button" className={`pin3d-about${about ? ' is-on' : ''}`} onClick={() => { setAbout((v) => !v); }} aria-pressed={about} aria-label="Illustrative: about this view" title="About this view: illustrative models, what is and is not recorded" data-testid="pin3d-about"><Info size={14} aria-hidden="true" /><span className="pin3d-btxt"> Illustrative</span></button>
          </span>
        </div>

        {side ? (
          <aside className="pin3d-side" ref={sideEl} aria-label="Explorer" data-testid="pin3d-side" data-tab={side}>
            <div className="pin3d-side-tabs" role="tablist" aria-label="Explorer">
              {SIDE_TABS.map((t) => { const I = t.icon; return <button key={t.key} type="button" role="tab" aria-selected={side === t.key} className={side === t.key ? 'is-on' : ''} onClick={() => setSide(t.key)} data-testid={`pin3d-side-${t.key}`}><I size={13} aria-hidden="true" /> {t.label}</button>; })}
              <button type="button" className="pin3d-side-close" onClick={() => setSide(null)} aria-label="Collapse the explorer" title="Collapse the explorer" data-testid="pin3d-side-close"><PanelLeftClose size={14} aria-hidden="true" /></button>
            </div>
            <div className="pin3d-side-body" role="tabpanel">
              {side === 'parts' && <Explorer model={model} live={live} snap={snap} sel={sel} onSel={onSel} />}
              {side === 'wiring' && <ConnectionTable model={model} rows={model.connections || []} selectedId={selectedConn?.id || null} onSelect={(r) => onSel(r.sel)} compact query={connQ} onQuery={setConnQ} />}
              {side === 'guide' && <GuidePanel model={model} steps={guide.steps} done={done} onToggle={toggleDone} onReset={() => setDone(new Set())} index={guideIdx} onIndex={setGuideIdx} onFocusStep={focusStep} componentFilter={guideComp} onComponentFilter={setGuideComp} />}
            </div>
          </aside>)
          : <button type="button" className="pin3d-side-open tq-btn tq-small" onClick={() => setSide('parts')} aria-label="Open the explorer" title="Parts, wiring list and guided wiring" data-testid="pin3d-side-open"><PanelLeftOpen size={14} aria-hidden="true" /><ListTree size={14} aria-hidden="true" /></button>}

        <div className="pin3d-dock" ref={dock}>
        {wiringMode && (filter === 'power' || filter === 'documented') && <p className="pin3d-note tq-callout tq-small" role="note" data-testid="pin3d-power-note">{model.powerGround.text}</p>}
        <div className="pin3d-cam" role="group" aria-label="Camera">
          <button type="button" className="tq-btn tq-small" onClick={() => eng.current?.reset()} aria-label="Reset view" title="Reset view" data-testid="pin3d-reset"><RotateCcw size={14} aria-hidden="true" /></button>
          <button type="button" className="tq-btn tq-small" onClick={() => eng.current?.fit(false, eng.current?.preset)} aria-label="Fit all components" title="Fit all components" data-testid="pin3d-fit"><Scan size={14} aria-hidden="true" /></button>
          <button type="button" className="tq-btn tq-small" disabled={!sel} onClick={() => eng.current?.focus(sel)} aria-label="Focus selection" title="Focus selection" data-testid="pin3d-focus"><Crosshair size={14} aria-hidden="true" /></button>
          <span className="pin3d-sep" aria-hidden="true" />
          {['top', 'front', 'side', 'iso'].map((v) => <button key={v} type="button" className="tq-btn tq-small" onClick={() => eng.current?.view(v)} data-testid={`pin3d-view-${v}`} title={`${v === 'iso' ? 'Isometric' : v[0].toUpperCase() + v.slice(1)} view`}>{v === 'iso' ? 'Iso' : v[0].toUpperCase() + v.slice(1)}</button>)}
          <span className="pin3d-sep" aria-hidden="true" />
          <button type="button" className="tq-btn tq-small" aria-pressed={projection === 'orthographic'} onClick={() => eng.current?.setProjection(projection === 'orthographic' ? 'perspective' : 'orthographic')} data-testid="pin3d-projection"
            title={projection === 'orthographic' ? 'Orthographic (no perspective): switch to perspective' : 'Perspective: switch to orthographic (no perspective)'}>{projection === 'orthographic' ? 'Ortho' : 'Persp'}</button>
          <button type="button" className="tq-btn tq-small" onClick={takeShot} aria-label="Save a screenshot (PNG)" title="Save a screenshot of the 3D view (PNG)" data-testid="pin3d-shot"><Camera size={14} aria-hidden="true" /></button>
          <button type="button" className="tq-btn tq-small" onClick={toggleFull} aria-label={full ? 'Exit full screen' : 'Full screen'} aria-pressed={full} title={full ? 'Exit full screen' : 'Full screen'} data-testid="pin3d-full">{full ? <Minimize2 size={14} aria-hidden="true" /> : <Maximize2 size={14} aria-hidden="true" />}</button>
          {shotMsg && <span className="tq-small pin3d-shotmsg" role="status" data-testid="pin3d-shot-msg">{shotMsg}</span>}
        </div>
        {mode === 'inspect' && !hasSel && <p className="pin3d-hint tq-small" data-testid="pin3d-inspect-hint">Select a part, a pin, a wire or a hole to see its connections.</p>}
        {mode !== 'inspect' && !touched && !hasSel && <p className="pin3d-hint tq-small" data-testid="pin3d-mode-hint">{modeHint} · drag to orbit · scroll to zoom · click a part, pin or wire</p>}
        {(shown > 0 || doc.jumpers > 0 || doc.cables > 0 || doc.passives > 0) && <Legend wires={shownWires} docs={docs} open={legendOpen} onToggle={toggleLegend} />}
        </div>
        <Gizmo gref={gizmo} onView={(v) => eng.current?.view(v)} />
        {hi && (
          <div className="pin3d-hover" style={{ transform: `translate(${Math.round(hover.x + 14)}px, ${Math.round(hover.y + 14)}px)` }} aria-hidden="true" data-testid="pin3d-hover">
            <strong>{hi.label || '—'}</strong>
            <span>{hi.kind}</span>
            {hi.detail && <span className="tq-muted">{hi.detail}</span>}
          </div>)}

        {engineering && (
          <section className="pin3d-sheet" ref={sheetEl} aria-label="Engineering connection table" data-testid="pin3d-engineering">
            <ConnectionTable model={model} rows={model.connections || []} selectedId={selectedConn?.id || null} onSelect={(r) => onSel(r.sel)} compact={false} query={connQ} onQuery={setConnQ} />
          </section>)}

        {panelOpen && (
          <aside className="pin3d-panel" ref={panelEl} aria-label="Selection details" data-testid="pin3d-panel">
            <button type="button" className="pin3d-clear tq-btn tq-small" onClick={closePanel} aria-label={hasSel ? 'Clear selection' : 'Close'} data-testid="pin3d-clear"><X size={13} aria-hidden="true" />{hasSel ? ' Clear' : ''}</button>
            <Panel model={model} live={live} snap={snap} sel={sel} onSel={onSel} onFocus={(s) => eng.current?.focus(s)} onFull={() => setMode('overview')} conn={selectedConn} beginner={mode === 'beginner'} />
          </aside>)}
      </div>
    </div>);
}
