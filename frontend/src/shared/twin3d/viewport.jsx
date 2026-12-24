// 3D viewport of the Digital Twin: toolbar, WebGL canvas (TwinEngine), DOM markers and measurement callouts. Loaded on demand by ../twin.jsx only when
// the browser has WebGL 2. Presentation only: it receives the already-mapped parts (values, provenance, tones, evidence alerts) and the reported
// motion, and it never fetches, computes a reading or sends a command. Markers and callouts are real DOM buttons, so every part stays reachable by
// keyboard and screen reader; their positions are written straight to the DOM on each rendered frame (no React render per frame).
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { RotateCcw, Maximize, Tag, MapPin, Gauge, Scissors, Focus, Expand, Layers, PenTool, AlertTriangle, Box, Zap, Sparkles, Camera, Activity, Fullscreen, Minimize2, Undo2, FileImage, Cable } from 'lucide-react';
import { TwinEngine, PRESETS } from './engine.js';
import { layoutCallouts } from './overlay.js';
import { ProvBadge } from '../../components/components.jsx';

const CARD_W = 186, CARD_H = 50;
const APART = 30;                                                       // marker buttons are 30 px wide: centres this far apart never share a target
/** Screen-space only: a marker that would cover an earlier one is drawn at the nearest free place beside it. The part and its anchor do not move. */
function apart(x, y, spots) {
  const free = (p) => !spots.some((s) => Math.abs(s.x - p.x) < APART - 0.5 && Math.abs(s.y - p.y) < APART - 0.5);
  if (free({ x, y })) return { x, y };
  const near = spots.flatMap((s) => [{ x: s.x - APART, y }, { x: s.x + APART, y }, { x, y: s.y - APART }, { x, y: s.y + APART }]).filter(free);
  const far = (p) => (p.x - x) ** 2 + (p.y - y) ** 2;
  return near.sort((p, q) => far(p) - far(q))[0] || { x, y };
}
const PROV_TEXT = { SIMULATED: 'simulated', MEASURED: 'measured on hardware', DERIVED: 'derived', COMMAND: 'commanded', DEVICE: 'reported by the device', PREDICTED: 'model prediction', HUMAN_CONFIRMED: 'confirmed by a person' };
/** Data layer: what the part's own lead reading is, from the mode mapping only (status and provenance); mechanical parts have none. */
export const layerTones = (list) => Object.fromEntries(list.filter((i) => i.sensor).map((i) => [i.id, layerStatus(i)]));
export function layerStatus(i) {
  if (!i?.sensor) return undefined;
  // the reading's own status decides (a part's tone can also come from its connection, e.g. a disconnected controller: that is "no reading", not an invalid one)
  if (i.status === 'invalid') return 'invalid';
  if (i.status === 'stale') return 'stale';
  if (!i.prov || i.status !== 'ok') return 'none';
  if (i.prov === 'SIMULATED') return 'sim';
  if (i.prov === 'MEASURED') return 'live';
  return 'derived';
}
const LAYER_LEGEND = [['live', 'Live reading (hardware)'], ['sim', 'Simulated reading'], ['derived', 'Derived or commanded value'], ['stale', 'Stale: last value received'],
  ['invalid', 'Invalid reading'], ['none', 'No current reading']];
/** Scene views: presets over the existing display switches (progressive disclosure: one purpose at a time). */
export const SCENE_VIEWS = {
  standard: { label: 'Standard', hint: 'The complete rig, wiring shown, no overlays', opts: { markers: false, labels: false, overlays: false, layer: false, wiring: true, edges: false } },
  wiring: { label: 'Wiring', hint: 'The representative cable layout with part labels', opts: { markers: false, labels: true, overlays: false, layer: false, wiring: true, edges: false } },
  sensors: { label: 'Sensors', hint: 'Sensor positions, health colouring and live readouts', opts: { markers: true, labels: false, overlays: true, layer: true, wiring: false, edges: false } },
  diagnostic: { label: 'Diagnostic', hint: 'Status colouring and evidence markers', opts: { markers: true, labels: true, overlays: false, layer: true, wiring: false, edges: false } },
  telemetry: { label: 'Telemetry', hint: 'Measurement callouts only', opts: { markers: false, labels: false, overlays: true, layer: false, wiring: false, edges: false } },
};
const SECTION_LABEL = { axis: 'Motor axis', x: 'X', y: 'Y', z: 'Z' };
const stamp = (d = new Date()) => { const z = (n) => String(n).padStart(2, '0'); return `${d.getFullYear()}${z(d.getMonth() + 1)}${z(d.getDate())}-${z(d.getHours())}${z(d.getMinutes())}${z(d.getSeconds())}`; };
/** Write an overlay element's visibility and position only when they change (no style work for a still camera or an unchanged value). */
function put(el, visible, transform) {
  if (!el) return;
  if (el._vis !== visible) { el._vis = visible; el.style.visibility = visible ? 'visible' : 'hidden'; }
  if (visible && transform && el._tf !== transform) { el._tf = transform; el.style.transform = transform; }
}

function readTheme(el) {
  const cs = getComputedStyle(el);
  const v = (n, d) => cs.getPropertyValue(n).trim() || d;
  const dark = document.documentElement.getAttribute('data-theme') === 'dark' || !!el.closest('.tq-theme-dark');
  return { dark, accent: v('--tq-accent', '#2563EB'), crit: v('--tq-crit', '#C8222E'), stop: v('--tq-stop', '#C8222E'), warn: v('--tq-warn', '#A15C07'), info: v('--tq-accent', '#2563EB'), sim: v('--tq-sim', '#6941C6'),
    ok: v('--tq-ok', '#08875D'), derived: v('--tq-t3-derived', '#0E8C9A'), bg: v('--tq-s1', dark ? '#14171C' : '#FFFFFF'), text: v('--tq-text', dark ? '#E8ECF1' : '#141A22'), muted: v('--tq-muted', '#6B7480'),
    grid: dark ? '#262c34' : '#dde1e7', gridMajor: dark ? '#38404b' : '#c2c8d0', edge: dark ? '#cfd6df' : '#1d232b' };
}

function Tool({ on, onClick, icon: Icon, label, disabled, title, testid, short, iconOnly }) {
  return (
    <button type="button" className={`tq-t3-tool${on ? ' is-on' : ''}${iconOnly ? ' is-icon' : ''}`} onClick={onClick} disabled={disabled} aria-pressed={on === undefined ? undefined : !!on}
      title={title || label} aria-label={label} data-testid={testid}>
      <Icon size={15} aria-hidden="true" />{!iconOnly && <span className="tq-t3-tool-text">{short || label}</span>}
    </button>
  );
}

/**
 * items: [{ id, name, short, tone, value, summary, sensor, prov, tag, alert }] for every component; selected / onSelect: the shared selection;
 * motion: { spinning, rpm } as decided by the mode mapping; freshness: 'live' | 'stale' | 'none'; alerts: [{ part, tone, label }]; onFallback(reason).
 */
export default function TwinViewport({ items, selected, onSelect, motion, freshness, source, alerts, onFallback, indicators, replay }) {
  const wrapRef = useRef(null), hostRef = useRef(null), hoverRef = useRef(null);
  const markerRefs = useRef({}), cardRefs = useRef({}), lineRefs = useRef({}), axisRefs = useRef({});
  const engineRef = useRef(null), selRef = useRef(selected), optsRef = useRef(null), alertIdx = useRef(0), snapRef = useRef(null);
  const motionRef = useRef(motion), alertsRef = useRef(alerts), indRef = useRef(indicators);
  motionRef.current = motion; alertsRef.current = alerts; indRef.current = indicators;
  const [status, setStatus] = useState('starting');
  const [gen, setGen] = useState(0);                     // bumped when a lost graphics context comes back: the engine is rebuilt
  const [hover, setHover] = useState(null);
  const [hint, setHint] = useState(false);
  const [preset, setPreset] = useState('iso');
  const [scene, setScene] = useState(null);                 // the last scene view chosen (null: individual switches were used)
  const wide = typeof window === 'undefined' || window.innerWidth >= 760;
  const [opts, setOpts] = useState({ labels: !wide, markers: true, overlays: wide, isolate: false, explode: false, explodeAmount: 1, cutaway: false, section: 'axis', sectionPos: null,
    sectionFlip: false, layer: false, edges: false, ortho: false, lowPower: false, ultra: false, wiring: true });
  const [full, setFull] = useState(false);
  selRef.current = selected; optsRef.current = opts;
  const byId = Object.fromEntries(items.map((i) => [i.id, i]));
  const itemsRef = useRef(byId); itemsRef.current = byId;

  // positions of markers, callouts and leader lines, written on every rendered frame
  const onProject = useCallback((pts, w, h, axes) => {
    const o = optsRef.current;
    if (axes) for (const a of axes) {                                // orientation indicator: the rig axes as the camera sees them
      const g = axisRefs.current[a.id]; if (!g) continue;
      const x = (a.x * 17).toFixed(1), y = (-a.y * 17).toFixed(1), key = `${x},${y},${a.z < -0.05 ? 1 : 0}`;
      if (g._k === key) continue; g._k = key;
      g.firstChild.setAttribute('x2', x); g.firstChild.setAttribute('y2', y);
      g.lastChild.setAttribute('x', (a.x * 24).toFixed(1)); g.lastChild.setAttribute('y', (-a.y * 24 + 3.5).toFixed(1));
      g.toggleAttribute('data-back', a.z < -0.05);
    }
    // labels that would overlap an already placed one are hidden (the selected part and front-facing parts are placed first)
    const order = pts.slice().sort((a, b) => (b.id === selRef.current) - (a.id === selRef.current) || a.back - b.back);
    const taken = [];
    const spots = [];                                                  // where earlier markers sit: a later one that would cover it is drawn a few pixels aside
    for (const p of order) {
      const el = markerRefs.current[p.id];
      if (!el) continue;
      const at = p.inView ? apart(p.x, p.y, spots) : p;
      if (p.inView) spots.push(at);
      put(el, p.inView, `translate3d(${at.x.toFixed(1)}px, ${at.y.toFixed(1)}px, 0)`);
      if (el._back !== p.back) { el._back = p.back; el.toggleAttribute('data-back', p.back); }      // data attributes: React's className updates leave them alone
      if (o.labels && p.inView) {
        const r = { x0: p.x - 12, y0: p.y - 12, x1: p.x + 30 + (itemsRef.current[p.id]?.short.length || 8) * 6.6, y1: p.y + 12 };
        const clash = taken.some((t) => r.x0 < t.x1 && r.x1 > t.x0 && r.y0 < t.y1 && r.y1 > t.y0);
        if (el._clash !== clash) { el._clash = clash; el.toggleAttribute('data-nolabel', clash); }
        if (!clash) taken.push(r);
      }
    }
    const cards = o.overlays ? layoutCallouts(pts.filter((p) => p.inView && itemsRef.current[p.id]?.sensor && itemsRef.current[p.id]?.hasReading !== false), { w, h: h - 34, cardW: CARD_W, cardH: CARD_H }) : [];   // keep clear of the status chips along the bottom
    const placed = new Set(cards.map((c) => c.id));
    for (const c of cards) {
      const el = cardRefs.current[c.id], ln = lineRefs.current[c.id];
      if (el) put(el, true, `translate3d(${c.x.toFixed(1)}px, ${c.y.toFixed(1)}px, 0)`);
      if (ln) { const ex = c.side === 'left' ? c.x + CARD_W : c.x; const d = `M${ex.toFixed(1)},${(c.y + CARD_H / 2).toFixed(1)} L${c.ax.toFixed(1)},${c.ay.toFixed(1)}`; if (ln._d !== d) { ln._d = d; ln.setAttribute('d', d); } put(ln, true); }
    }
    for (const id of Object.keys(cardRefs.current)) if (!placed.has(id)) { put(cardRefs.current[id], false); put(lineRefs.current[id], false); }
  }, []);

  // renderer statistics as data attributes (read by the browser tests); only changed values are written
  const onCamera = useCallback((info) => {
    const el = wrapRef.current;
    if (!el) return;
    const next = { camera: `${info.az},${info.polar},${info.dist},${info.zoom}`, projection: info.ortho ? 'orthographic' : 'perspective', frames: info.frames,
      calls: info.calls, triangles: info.triangles, geometries: info.geometries, textures: info.textures, programs: info.programs, pixelRatio: info.ratio };
    for (const [k, v] of Object.entries(info.timing || {})) if (typeof v === 'number') next[k] = Math.round(v);   // start-up marks (performance.now(), ms): data-t-*
    for (const [k, v] of Object.entries(next)) { const t = String(v); if (el.dataset[k] !== t) el.dataset[k] = t; }
  }, []);

  // engine lifecycle: one renderer per mounted viewport, fully disposed on unmount. After a lost graphics context comes back, a fresh engine on a new
  // canvas replaces the old one and continues from its camera, selection and view options. A layout effect, so the teardown runs while the canvas
  // is still in the document (React detaches the DOM before passive-effect cleanups run).
  useLayoutEffect(() => {
    let engine;
    try {
      engine = new TwinEngine({
        host: hostRef.current, restore: gen > 0 ? snapRef.current : null,
        onPick: (id, { double }) => { if (double) { onSelect(id); return; } onSelect(selRef.current === id ? null : id); },
        onHover: (id, x, y) => { setHover(id); const t = hoverRef.current; if (t && id) t.style.transform = `translate(${Math.round(x + 14)}px, ${Math.round(y + 12)}px)`; },
        onProject, onCamera, onStatus: (st) => (st === 'restored' ? setGen((g) => g + 1) : setStatus(st)),
      });
    } catch (e) {
      onFallback?.(`The 3D renderer could not start (${e?.message || 'WebGL error'}).`);
      return undefined;
    }
    engineRef.current = engine;
    engine.setTheme(readTheme(wrapRef.current));
    if (gen > 0) {                                        // bring the replacement up to the current state at once
      engine.setSelection(selRef.current || null);
      engine.setMotion(motionRef.current.spinning, motionRef.current.rpm, motionRef.current.known !== false);
      engine.setStates(layerTones(Object.values(itemsRef.current)), Object.fromEntries(alertsRef.current.map((a) => [a.part, a.tone])));
      engine.setOptions({ ...optsRef.current, inset: optsRef.current.overlays ? Math.round(CARD_W * 0.62) : 0 });
      engine.setIndicators(indRef.current?.leds, indRef.current?.key);
      engine.settle();
    }
    const mo = new MutationObserver(() => engine.setTheme(readTheme(wrapRef.current)));
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] });
    return () => { mo.disconnect(); snapRef.current = engine.cameraState(); engine.dispose(); engineRef.current = null; };
  }, [gen]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { engineRef.current?.setSelection(selected || null); }, [selected]);
  useEffect(() => { engineRef.current?.setMotion(motion.spinning, motion.rpm, motion.known !== false); }, [motion.spinning, motion.rpm, motion.known]);
  const ledKey = JSON.stringify(indicators?.leds || {}), keyTone = indicators?.key || '';
  useEffect(() => { engineRef.current?.setIndicators(indicators?.leds, indicators?.key); }, [ledKey, keyTone]); // eslint-disable-line react-hooks/exhaustive-deps
  const alertKey = alerts.map((a) => `${a.part}:${a.tone}`).join('|');
  const tones = layerTones(items);
  const toneKey = Object.entries(tones).map(([k, v]) => `${k}:${v}`).join('|');
  useEffect(() => { engineRef.current?.setStates(tones, Object.fromEntries(alerts.map((a) => [a.part, a.tone]))); }, [alertKey, toneKey]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const on = () => setFull(!!document.fullscreenElement && document.fullscreenElement === wrapRef.current);
    document.addEventListener('fullscreenchange', on);
    return () => document.removeEventListener('fullscreenchange', on);
  }, []);
  useEffect(() => { const e = engineRef.current; if (!e) return; e.setOptions({ ...opts, inset: opts.overlays ? Math.round(CARD_W * 0.62) : 0 }); e.requestProjection(); }, [opts]);
  // markers and callouts mounted or re-styled: place them once; a plain telemetry update (new values in the same cards) needs no frame
  useEffect(() => { engineRef.current?.requestProjection(); }, [items.length, selected]);

  // plain scrolling over the model scrolls the page; Ctrl / Cmd + scroll (and trackpad pinch) zooms
  useEffect(() => {
    const el = hostRef.current;
    let t;
    const onWheel = (e) => { if (e.ctrlKey || e.metaKey) return; e.stopPropagation(); setHint(true); clearTimeout(t); t = setTimeout(() => setHint(false), 1400); };
    el.addEventListener('wheel', onWheel, { capture: true });
    return () => { el.removeEventListener('wheel', onWheel, { capture: true }); clearTimeout(t); };
  }, []);

  const set = (k) => { setScene(null); setOpts((o) => ({ ...o, [k]: !o[k] })); };
  const eng = () => engineRef.current;
  // Still images. The engine draws the current view at 2x, accumulated over sub-pixel-shifted frames, and returns a PNG; nothing is sent anywhere,
  // the file is saved locally. 'clean': the model only, transparent background (for presentations). 'annotated': on the page background with the
  // sensor callouts as shown (name, value, provenance, status), the source and its freshness, the time, and the illustrative-model note.
  const download = (url, name) => { const a = document.createElement('a'); a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove(); };
  const saveSnapshot = (kind = 'clean') => {
    const en = eng(); if (!en) return;
    const when = new Date();
    if (kind === 'clean') { const url = en.snapshot(2, { samples: 8, grid: false }); if (url) download(url, `torqva-twin-${stamp(when)}.png`); return; }
    const th = readTheme(wrapRef.current);
    const list = items.filter((i) => i.sensor && i.hasReading !== false);
    const url = en.snapshot(2, { samples: 8, background: th.bg, decorate: (g, { pts, scale, width, height }) => {
      const s = scale, W = width / s, H = height / s;
      const inView = pts.filter((p) => p.inView && list.some((i) => i.id === p.id));
      const cards = layoutCallouts(inView, { w: W, h: H - 40, cardW: 190, cardH: 46 });
      g.save(); g.scale(s, s); g.textBaseline = 'middle';
      for (const c of cards) {
        const it = byId[c.id]; const tone = { ok: th.ok, warn: th.warn, crit: th.crit, sim: th.sim }[it.tone] || th.muted;
        const ex = c.side === 'left' ? c.x + 190 : c.x;
        g.strokeStyle = th.muted; g.lineWidth = 1; g.beginPath(); g.moveTo(ex, c.y + 23); g.lineTo(c.ax, c.ay); g.stroke();
        g.fillStyle = tone; g.beginPath(); g.arc(c.ax, c.ay, 3.5, 0, Math.PI * 2); g.fill();
        g.fillStyle = th.bg; g.strokeStyle = tone; g.lineWidth = 1.2; g.beginPath(); g.roundRect?.(c.x, c.y, 190, 46, 8); g.fill(); g.stroke();
        g.fillStyle = th.muted; g.font = '600 11px Arial, sans-serif'; g.fillText(it.short, c.x + 10, c.y + 14);
        g.fillStyle = th.text; g.font = '650 14px Arial, sans-serif'; g.fillText(it.value, c.x + 10, c.y + 32);
        const meta = [it.prov && PROV_TEXT[it.prov], it.tag].filter(Boolean).join(' · ');
        if (meta) { g.fillStyle = th.muted; g.font = '10px Arial, sans-serif'; g.textAlign = 'right'; g.fillText(meta, c.x + 182, c.y + 32); g.textAlign = 'left'; }
      }
      g.fillStyle = th.text; g.font = '600 13px Arial, sans-serif';
      g.fillText(`TORQVA Digital Twin · ${source === 'SIMULATION' ? 'Simulation' : 'Physical rig'} · ${freshness === 'live' ? 'current values' : freshness === 'stale' ? 'STALE values (last received)' : 'no data: geometry only'}`, 14, 18);
      g.fillStyle = th.muted; g.font = '11px Arial, sans-serif';
      g.fillText(`${when.toLocaleString()} · Illustrative model, not CAD-accurate: positions and internals are typical, not measured on the rig.`, 14, H - 14);
      g.restore();
    } });
    if (url) download(url, `torqva-twin-annotated-${stamp(when)}.png`);
  };
  const goPreset = (p) => { setPreset(p); eng()?.view(p); };
  const restore = () => { setOpts((o) => ({ ...o, isolate: false, explode: false, explodeAmount: 1, cutaway: false })); goPreset('iso'); };
  const pickSection = (k) => setOpts((o) => ({ ...o, section: k, sectionFlip: false, sectionPos: k === 'axis' ? null : eng()?.sectionDefault?.(k) ?? 0.5 }));
  const canFull = typeof document !== 'undefined' && !!document.fullscreenEnabled;
  const toggleFull = () => { if (document.fullscreenElement) document.exitFullscreen?.(); else wrapRef.current?.requestFullscreen?.().catch(() => {}); };
  const onKeyDown = (e) => {
    const en = eng(); if (!en || e.target !== e.currentTarget) return;
    const k = e.key, step = e.shiftKey ? 0.12 : 8;
    const map = {
      ArrowLeft: () => (e.shiftKey ? en.nudge({ pan: [-step, 0] }) : en.nudge({ orbit: [-step, 0] })),
      ArrowRight: () => (e.shiftKey ? en.nudge({ pan: [step, 0] }) : en.nudge({ orbit: [step, 0] })),
      ArrowUp: () => (e.shiftKey ? en.nudge({ pan: [0, step] }) : en.nudge({ orbit: [0, step] })),
      ArrowDown: () => (e.shiftKey ? en.nudge({ pan: [0, -step] }) : en.nudge({ orbit: [0, -step] })),
      '+': () => en.nudge({ zoom: 1.15 }), '=': () => en.nudge({ zoom: 1.15 }), '-': () => en.nudge({ zoom: 1 / 1.15 }),
      0: () => goPreset('iso'), Home: () => goPreset('iso'), f: () => en.fit(), F: () => en.fit(),
      1: () => goPreset('iso'), 2: () => goPreset('front'), 3: () => goPreset('side'), 4: () => goPreset('top'), 5: () => goPreset('rear'), 6: () => goPreset('left'),
    };
    if (map[k]) { e.preventDefault(); map[k](); }
  };
  const evParts = [...new Set(alerts.map((a) => a.part))];                 // one stop per part, however many evidence items name it
  const nextEvidence = () => {
    if (!evParts.length) return;
    const part = evParts[alertIdx.current % evParts.length]; alertIdx.current += 1;
    onSelect(part); eng()?.focus(part);
  };

  const sensors = items.filter((i) => i.sensor);
  const hv = hover ? byId[hover] : null;
  const banner = replay ? 'HISTORICAL REPLAY: recorded values, not live. Nothing is sent to the device.' : freshness === 'stale' ? 'Telemetry stale: the model shows the last values received, not live ones. Shaft motion is UNKNOWN (frozen, not confirmed stopped).'
    : freshness === 'none' ? (source === 'SIMULATION' ? 'No simulation data: the model shows geometry only.' : 'No live device data: the model shows geometry only, not the state of the rig.') : null;

  return (
    <div className={`tq-t3${full ? ' is-full' : ''}`} ref={wrapRef} data-testid="twin-model" data-renderer="webgl" data-status={status} data-spinning={motion.spinning ? 'yes' : 'no'} data-motion={motion.known === false ? 'unknown' : motion.spinning ? 'turning' : 'stopped'} data-wiring={opts.wiring ? 'on' : 'off'} data-key={indicators?.key || 'rest'} data-selected={selected || ''}
      data-explode={opts.explode ? 'on' : 'off'} data-cutaway={opts.cutaway ? 'on' : 'off'} data-section={opts.cutaway ? opts.section : 'off'} data-isolate={opts.isolate ? 'on' : 'off'} data-layer={opts.layer ? 'on' : 'off'}>
      <div className="tq-t3-toolbar" role="toolbar" aria-label="3D view tools">
        <div className="tq-t3-group" role="group" aria-label="Camera">
          <Tool icon={RotateCcw} label="Reset view" short="Reset" onClick={() => goPreset('iso')} testid="t3-reset" />
          <Tool icon={Maximize} label="Fit assembly to view" short="Fit" onClick={() => eng()?.fit()} testid="t3-fit" />
          <Tool icon={Focus} label="Focus the selected part" short="Focus" disabled={!selected} title={selected ? 'Frame the selected part' : 'Select a part first'} onClick={() => eng()?.focus(selected)} testid="t3-focus" />
          {canFull && <Tool icon={full ? Minimize2 : Fullscreen} label={full ? 'Leave full screen' : 'Inspect in full screen'} short={full ? 'Exit' : 'Full screen'} on={full} onClick={toggleFull} testid="t3-fullscreen" iconOnly />}
        </div>
        <div className="tq-t3-group" role="group" aria-label="Export">
          <Tool icon={Camera} label="Save a high-resolution image of the model (PNG, transparent background, no annotations)" short="Snapshot" onClick={() => saveSnapshot('clean')} disabled={status !== 'ready'} testid="t3-snapshot" iconOnly />
          <Tool icon={FileImage} label="Save an annotated engineering image (PNG with the sensor callouts, source, freshness and time)" short="Annotated" onClick={() => saveSnapshot('annotated')} disabled={status !== 'ready'} testid="t3-snapshot-annotated" iconOnly />
        </div>
        <div className="tq-t3-group tq-t3-seg" role="group" aria-label="Scene view" data-testid="t3-scene">
          {Object.entries(SCENE_VIEWS).map(([k, v]) => (
            <button key={k} type="button" className={`tq-t3-seg-btn${scene === k ? ' is-on' : ''}`} aria-pressed={scene === k} title={v.hint}
              onClick={() => { setScene(k); setOpts((o) => ({ ...o, ...v.opts })); }} data-testid={`t3-scene-${k}`}>{v.label}</button>
          ))}
        </div>
        <div className="tq-t3-group tq-t3-seg" role="group" aria-label="View presets">
          {Object.entries(PRESETS).map(([k, p]) => (
            <button key={k} type="button" className={`tq-t3-seg-btn${preset === k ? ' is-on' : ''}`} aria-pressed={preset === k} onClick={() => goPreset(k)} title={`${p.label} view`} data-testid={`t3-view-${k}`}>{k === 'side' ? 'Side' : k === 'left' ? 'Left' : p.label}</button>
          ))}
          <button type="button" className={`tq-t3-seg-btn${opts.ortho ? ' is-on' : ''}`} aria-pressed={opts.ortho} onClick={() => set('ortho')} title="Orthographic projection (no perspective) for technical inspection" data-testid="t3-ortho">Ortho</button>
        </div>
        <div className="tq-t3-group" role="group" aria-label="Display">
          <Tool icon={MapPin} label="Sensor markers" short="Markers" on={opts.markers} onClick={() => set('markers')} testid="t3-markers" />
          <Tool icon={Tag} label="Part labels" short="Labels" on={opts.labels} onClick={() => set('labels')} testid="t3-labels" />
          <Tool icon={Gauge} label="Measurement callouts" short="Readouts" on={opts.overlays} onClick={() => set('overlays')} testid="t3-overlays" />
          <Tool icon={Cable} label="Wiring: the representative cable layout (hidden in the exploded view)" short="Wiring" on={opts.wiring} onClick={() => set('wiring')} testid="t3-wiring" />
          <Tool icon={PenTool} label="Technical edges" short="Edges" on={opts.edges} onClick={() => set('edges')} testid="t3-edges" iconOnly />
          <Tool icon={Activity} label="Data layer: colour the sensor parts by the status of their readings" short="Status" on={opts.layer} onClick={() => set('layer')} testid="t3-layer" />
          <Tool icon={Zap} label="Low-power mode (30 fps cap)" short="Low Power" on={opts.lowPower} onClick={() => setOpts((o) => ({ ...o, lowPower: !o.lowPower, ultra: false }))} testid="t3-lowpower" iconOnly />
          <Tool icon={Sparkles} label="Ultra quality (supersampled still frames, more occlusion samples)" short="Ultra" on={opts.ultra} onClick={() => setOpts((o) => ({ ...o, ultra: !o.ultra, lowPower: false }))} testid="t3-ultra" iconOnly />
        </div>
        <div className="tq-t3-group" role="group" aria-label="Inspect">
          <Tool icon={Box} label="Isolate the selected part" short="Isolate" on={opts.isolate} disabled={!selected && !opts.isolate} title={selected ? 'Show only the selected part' : 'Select a part first'} onClick={() => set('isolate')} testid="t3-isolate" />
          <Tool icon={Expand} label="Exploded view" short="Explode" on={opts.explode} onClick={() => set('explode')} testid="t3-explode" />
          <Tool icon={Scissors} label="Section view (motor axis, or the whole assembly along X, Y or Z)" short="Section" on={opts.cutaway} onClick={() => set('cutaway')} testid="t3-cutaway" />
          <Tool icon={Undo2} label="Restore the complete assembly (no isolation, explode or section) and reset the view" short="Restore" disabled={!opts.isolate && !opts.explode && !opts.cutaway} onClick={restore} testid="t3-restore" />
          {alerts.length > 0 && <Tool icon={AlertTriangle} label={`Inspect evidence (${evParts.length} part${evParts.length > 1 ? 's' : ''})`} short={`Evidence ${evParts.length}`} onClick={nextEvidence} testid="t3-evidence" />}
        </div>
      </div>
      {(opts.explode || opts.cutaway || opts.layer) && (
        <div className="tq-t3-panel" role="group" aria-label="Inspection settings" data-testid="t3-panel">
          {opts.layer && (
            <div className="tq-t3-legend" data-testid="t3-legend" aria-label="Data layer legend">
              <span className="tq-t3-panel-label">Reading status</span>
              {LAYER_LEGEND.filter(([k]) => Object.values(tones).includes(k)).map(([k, l]) => <span key={k} className={`tq-t3-legend-item is-${k}`}><i aria-hidden="true" />{l}</span>)}
              <span className="tq-t3-legend-item is-struct"><i aria-hidden="true" />No sensor of its own (dimmed)</span>
            </div>
          )}
          {opts.explode && (
            <label className="tq-t3-range">
              <span>Explode</span>
              <input type="range" min="0" max="100" step="1" value={Math.round(opts.explodeAmount * 100)} data-testid="t3-explode-amount" aria-label="Explode distance"
                aria-valuetext={`${Math.round(opts.explodeAmount * 100)} % of the full exploded view`} onChange={(e) => setOpts((o) => ({ ...o, explodeAmount: +e.target.value / 100 }))} />
              <output className="tq-num">{Math.round(opts.explodeAmount * 100)} %</output>
            </label>
          )}
          {opts.cutaway && (
            <div className="tq-t3-panel-row">
              <span className="tq-t3-panel-label">Section</span>
              <div className="tq-t3-seg tq-t3-seg-sm" role="group" aria-label="Section plane">
                {Object.entries(SECTION_LABEL).map(([k, l]) => (
                  <button key={k} type="button" className={`tq-t3-seg-btn${opts.section === k ? ' is-on' : ''}`} aria-pressed={opts.section === k} onClick={() => pickSection(k)} data-testid={`t3-section-${k}`}
                    title={k === 'axis' ? 'Cut the motor through its shaft axis (the half facing you is removed)' : `Cut the whole assembly with a plane across the ${l} axis`}>{l}</button>
                ))}
              </div>
              {opts.section !== 'axis' && (
                <>
                  <label className="tq-t3-range">
                    <input type="range" min="0" max="100" step="1" value={Math.round((opts.sectionPos ?? 0.5) * 100)} data-testid="t3-section-pos" aria-label="Section plane position"
                      aria-valuetext={`${Math.round((opts.sectionPos ?? 0.5) * 100)} % along ${SECTION_LABEL[opts.section]}`} onChange={(e) => setOpts((o) => ({ ...o, sectionPos: +e.target.value / 100 }))} />
                    <output className="tq-num">{Math.round((opts.sectionPos ?? 0.5) * 100)} %</output>
                  </label>
                  <button type="button" className={`tq-t3-mini${opts.sectionFlip ? ' is-on' : ''}`} aria-pressed={opts.sectionFlip} onClick={() => set('sectionFlip')} data-testid="t3-section-flip"
                    title="Keep the other side of the plane">Flip</button>
                </>
              )}
            </div>
          )}
        </div>
      )}

      <div className={`tq-t3-host${freshness !== 'live' ? ' is-dim' : ''}`} ref={hostRef} tabIndex={0} role="group" aria-roledescription="3D viewport"
        aria-label="Interactive 3D model of the TORQVA rig. Arrow keys orbit, Shift plus arrow keys pan, plus and minus zoom, 1 to 6 choose a view, F fits the assembly."
        aria-describedby="t3-help" onKeyDown={onKeyDown}>
        <svg className="tq-t3-lines" aria-hidden="true">{opts.overlays && sensors.map((i) => <path key={i.id} ref={(el) => { lineRefs.current[i.id] = el; }} className={`tq-tw-tone-${i.tone}${selected === i.id ? ' is-sel' : ''}`} />)}</svg>
        {opts.overlays && sensors.map((i) => (
          <button key={`c-${i.id}`} type="button" ref={(el) => { cardRefs.current[i.id] = el; }} className={`tq-t3-card tq-tw-tone-${i.tone}${selected === i.id ? ' is-sel' : ''}`}
            onClick={() => onSelect(selected === i.id ? null : i.id)} aria-label={`${i.name}: ${i.summary}`} data-testid={`t3-card-${i.id}`} tabIndex={-1}>
            <span className="tq-t3-card-name"><span className="tq-tw-dot" aria-hidden="true" />{i.short}</span>
            <span className="tq-t3-card-val tq-num">{i.value}</span>
            {(i.prov || i.tag) && <span className="tq-t3-card-meta">{i.prov && <ProvBadge kind={i.prov} />}{i.tag && <span className={`tq-tw-tag tq-tw-tag-${i.status}`}>{i.tag}</span>}</span>}
          </button>
        ))}
        {opts.markers && sensors.map((i) => (
          <button key={`h-${i.id}`} type="button" ref={(el) => { markerRefs.current[i.id] = el; }} className={`tq-t3-hot tq-tw-tone-${i.tone}${selected === i.id ? ' is-sel' : ''}`}
            aria-pressed={selected === i.id} aria-label={`${i.name}: ${i.summary}`} data-testid={`twin-hot-${i.id}`} onClick={() => onSelect(selected === i.id ? null : i.id)}>
            <span className="tq-t3-hot-ring" aria-hidden="true" />
            {i.alert && <span className={`tq-t3-hot-alert tq-tw-tone-${i.alert}`} aria-hidden="true">!</span>}
            {opts.labels && <span className="tq-t3-hot-label">{i.short}</span>}
          </button>
        ))}
        {hv && <div className="tq-t3-hover" ref={hoverRef} role="presentation"><strong>{hv.name}</strong>{hv.sensor ? <span className="tq-num">{hv.value}</span> : <span>{hv.part}</span>}</div>}
        {banner && <div className={`tq-t3-banner tq-${freshness === 'stale' ? 'warn' : 'off'}`} role="status" data-testid="t3-banner">{banner}</div>}
        {indicators?.keyNote && <div className="tq-t3-banner tq-info tq-t3-keynote" role="status" data-testid="t3-keynote">{indicators.keyNote}</div>}
        {status === 'starting' && <div className="tq-t3-starting" role="status" data-testid="t3-starting"><span className="tq-t3-spinner" aria-hidden="true" />Preparing the 3D model…</div>}
        <svg className="tq-t3-axes" viewBox="-32 -32 64 64" aria-hidden="true" data-testid="t3-axes">
          <circle r="30" />
          {['x', 'y', 'z'].map((a) => <g key={a} className={`is-${a}`} ref={(el) => { axisRefs.current[a] = el; }}><line x1="0" y1="0" x2="0" y2="0" /><text textAnchor="middle">{a.toUpperCase()}</text></g>)}
        </svg>
        {hint && <div className="tq-t3-hint" role="status">Hold Ctrl (⌘ on Mac) and scroll, or pinch, to zoom</div>}
        {status === 'lost' && (
          <div className="tq-t3-lost" role="alert">
            <p>The graphics context was lost. The browser is trying to restore it.</p>
            <button type="button" className="tq-btn tq-btn-sm" onClick={() => onFallback?.('The 3D renderer lost its graphics context.')}>Show the 2D drawing</button>
          </div>
        )}
        <div className="tq-t3-foot">
          <span className="tq-t3-chip"><Layers size={12} aria-hidden="true" />{status === 'ready' ? '3D · WebGL 2' : status === 'lost' ? '3D · context lost' : '3D · starting'}</span>
          <span className="tq-t3-chip">{opts.ortho ? 'Orthographic' : 'Perspective'}</span>
          {opts.cutaway && <span className="tq-t3-chip tq-t3-chip-cut">{opts.section === 'axis' ? 'Section: motor housing cut through its axis' : `Section: whole assembly, ${SECTION_LABEL[opts.section]} plane · parts other than the motor are drawn as solid envelopes`}</span>}
          {opts.explode && <span className="tq-t3-chip">Exploded {Math.round(opts.explodeAmount * 100)} % · wiring hidden</span>}
          {opts.layer && <span className="tq-t3-chip">Status layer · from the readings shown</span>}
        </div>
      </div>
      <p id="t3-help" className="tq-t3-help">Drag to orbit · right-drag or Shift-drag to pan · Ctrl + scroll or pinch to zoom (towards the pointer) · double-click a part to frame it · keyboard: arrows, Shift + arrows, + / −, 1–6, F.</p>
    </div>
  );
}
