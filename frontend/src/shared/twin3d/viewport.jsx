// 3D viewport of the Digital Twin: toolbar, presentation mode, WebGL canvas (TwinEngine), DOM markers and measurement callouts. Loaded on demand by ../twin.jsx only when
// the browser has WebGL 2. Presentation only: it receives the already-mapped parts (values, provenance, tones, evidence alerts) and the reported
// motion, and it never fetches, computes a reading or sends a command. Markers and callouts are real DOM buttons, so every part stays reachable by
// keyboard and screen reader; their positions are written straight to the DOM on each rendered frame (no React render per frame).
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { RotateCcw, Maximize, Tag, MapPin, Gauge, Focus, Layers, PenTool, AlertTriangle, Box, Sparkles, Camera, Activity, Fullscreen, Minimize2, FileImage, Cable, Eye, EyeOff, Expand, Shrink, ZoomIn, ZoomOut, SlidersHorizontal, Thermometer, Presentation, Grid3x3, ChevronDown, X } from 'lucide-react';
import { TwinEngine, PRESETS } from './engine.js';
import { layoutCallouts } from './overlay.js';
import { studyView, THERMAL_RANGE, THERMAL_STOPS, PRESENT_OPTIONS } from './viewModes.js';
import { QUALITY_PRESETS, saveQuality } from './presets.js';
import { STREAM_COLORS } from './streams.js';
import { COMPONENT, MOTOR_PARTS } from '../twinParts.js';
import { NUMBER, hide, isHidden, isOpen, numbered, reveal, showAll, stepOf, withMode, wholeModel } from '../twinExplore.js';
import TourCard from './TourCard.jsx';
import { ProvBadge } from '../../components/components.jsx';

const CARD_W = 186, CARD_H = 50;
const PART_W = 140, PART_H = 26;                                        // motor part labels
const THERMAL_GRADIENT = `linear-gradient(90deg, ${THERMAL_STOPS.map(([k, c]) => `${c} ${k * 100}%`).join(', ')})`;
const OUTSIDE = ['m-can', 'm-ring', 'm-shaft', 'm-endcap', 'm-terminals'];      // what can be seen of the closed motor
/** Motor parts that get a name tag: all of them once the motor is open, those on the outside when it is shown closed on its own. */
const motorLabels = (o, selected) => MOTOR_PARTS.filter((p) => !isHidden(o, p.id) && (p.id === selected || (o.tour !== 'how' && (isOpen(o) || (o.subject === 'motor' && OUTSIDE.includes(p.id))))));
const reducedMotion = () => { try { return !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches; } catch { return false; } };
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

/** Place for the reading of one selected component: beside and a little above it, on the side with more room, inside the view. */
const besideAnchor = (p, w, h) => {
  const right = p.x + 46 + CARD_W < w - 10, x = right ? p.x + 46 : Math.max(10, p.x - 46 - CARD_W);
  return { id: p.id, side: right ? 'right' : 'left', x, y: Math.min(h - 50 - CARD_H, Math.max(54, p.y - CARD_H - 26)), ax: p.x, ay: p.y };
};
/** The moving drawing of the current tour step, if it has one. */
const demoOf = (o) => stepOf(o)?.demo || null;

function readTheme(el) {
  const cs = getComputedStyle(el);
  const v = (n, d) => cs.getPropertyValue(n).trim() || d;
  const dark = !el.closest('.tq-theme-light') && (document.documentElement.getAttribute('data-theme') === 'dark' || !!el.closest('.tq-theme-dark'));   // presentation may pick its own backdrop
  return { dark, accent: v('--tq-accent', '#2563EB'), crit: v('--tq-crit', '#C8222E'), stop: v('--tq-stop', '#C8222E'), warn: v('--tq-warn', '#A15C07'), info: v('--tq-accent', '#2563EB'), sim: v('--tq-sim', '#6941C6'),
    ok: v('--tq-ok', '#08875D'), derived: v('--tq-t3-derived', '#0E8C9A'), bg: v('--tq-s1', dark ? '#14171C' : '#FFFFFF'), text: v('--tq-text', dark ? '#E8ECF1' : '#141A22'), muted: v('--tq-muted', '#6B7480'),
    grid: dark ? '#262c34' : '#dde1e7', gridMajor: dark ? '#38404b' : '#c2c8d0', edge: dark ? '#cfd6df' : '#1d232b' };
}

function Tool({ on, onClick, icon: Icon, label, disabled, title, testid, short, iconOnly, refTo }) {
  return (
    <button ref={refTo} type="button" className={`tq-t3-tool${on ? ' is-on' : ''}${iconOnly ? ' is-icon' : ''}`} onClick={onClick} disabled={disabled} aria-pressed={on === undefined ? undefined : !!on}
      title={title || label} aria-label={label} data-testid={testid}>
      <Icon size={15} aria-hidden="true" />{!iconOnly && <span className="tq-t3-tool-text">{short || label}</span>}
    </button>
  );
}

/** One row of a menu: an action, a switch (checked) or a choice (checked + radio). */
function Item({ icon: Icon, label, hint, checked, radio, disabled, onClick, testid, title }) {
  return (
    <button type="button" tabIndex={-1} role={checked === undefined ? 'menuitem' : radio ? 'menuitemradio' : 'menuitemcheckbox'} aria-checked={checked === undefined ? undefined : !!checked}
      className={`tq-t3-item${checked ? ' is-on' : ''}`} disabled={disabled} onClick={onClick} title={title} data-testid={testid}>
      <span className="tq-t3-item-mark" aria-hidden="true">{Icon ? <Icon size={14} /> : null}</span>
      <span className="tq-t3-item-text">{label}{hint && <small>{hint}</small>}</span>
    </button>
  );
}

/**
 * A toolbar menu. Its content is always in the DOM and `hidden` while closed. Arrow keys, Home and End move between the rows, Escape closes it and
 * returns focus to its button (without also clearing the part selection), a press anywhere else closes it.
 */
function Menu({ id, label, text, icon: Icon, open, setOpen, children }) {
  const root = useRef(null), btn = useRef(null), pop = useRef(null);
  const isOpen = open === id;
  const rows = () => [...pop.current.querySelectorAll('[role^="menuitem"]:not(:disabled)')];
  useLayoutEffect(() => {
    if (!isOpen) return undefined;
    const el = pop.current, bar = root.current.closest('.tq-t3-bar');
    el.style.left = '0px';                                              // keep the popover inside the toolbar's width
    if (bar) { const b = bar.getBoundingClientRect(), r = el.getBoundingClientRect(); const over = r.right - b.right; if (over > 0) el.style.left = `${-Math.min(over, r.left - b.left)}px`; }
    (el.querySelector('[aria-checked="true"]') || rows()[0])?.focus({ preventScroll: true });
    const away = (e) => { if (!root.current?.contains(e.target)) setOpen(null); };
    document.addEventListener('pointerdown', away, true);
    return () => document.removeEventListener('pointerdown', away, true);
  }, [isOpen]); // eslint-disable-line react-hooks/exhaustive-deps
  const onKeyDown = (e) => {
    if (!isOpen) { if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(id); } return; }
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setOpen(null); btn.current.focus(); return; }
    if (e.key === 'Tab') { setOpen(null); return; }
    const list = rows(), at = list.indexOf(document.activeElement);
    const to = { ArrowDown: at + 1, ArrowRight: at + 1, ArrowUp: at - 1, ArrowLeft: at - 1, Home: 0, End: list.length - 1 }[e.key];
    if (to === undefined || !list.length) return;
    e.preventDefault(); e.stopPropagation(); list[(to + list.length) % list.length].focus();
  };
  return (
    <div className="tq-t3-menuwrap" ref={root} onKeyDown={onKeyDown}>
      <button ref={btn} type="button" className={`tq-t3-tool${isOpen ? ' is-on' : ''}`} aria-haspopup="menu" aria-expanded={isOpen} aria-label={`${label} menu`} title={label}
        onClick={() => setOpen(isOpen ? null : id)} data-testid={`t3-menu-${id}`}>
        <Icon size={15} aria-hidden="true" /><span className="tq-t3-tool-text">{text || label}</span><ChevronDown size={13} aria-hidden="true" />
      </button>
      <div ref={pop} className="tq-t3-menu" role="menu" aria-label={label} hidden={!isOpen}>{children}</div>
    </div>
  );
}

/**
 * items: [{ id, name, short, tone, value, summary, sensor, prov, tag, alert }] for every component; selected / onSelect: the shared selection;
 * opts / setOpts: what is shown and how (twinExplore.js); owned by the page, because the component tree changes it as well;
 * motion: { spinning, rpm } as decided by the mode mapping; housing / vib / current: the page's readings the studies restate; freshness: 'live' | 'stale' | 'none'; alerts: [{ part, tone, label }]; onFallback(reason).
 */
export default function TwinViewport({ opts, setOpts, items, selected, onSelect, motion, freshness, source, alerts, onFallback, indicators, replay, housing, vib, current }) {
  const wrapRef = useRef(null), hostRef = useRef(null), hoverRef = useRef(null);
  const markerRefs = useRef({}), cardRefs = useRef({}), lineRefs = useRef({}), axisRefs = useRef({}), partRefs = useRef({}), partLineRefs = useRef({});
  const dockRef = useRef(null), bannerRef = useRef(null), evidenceRef = useRef(null), insetsRef = useRef({ top: 0, bottom: 34 }), camRef = useRef(null), wasFull = useRef(false), presentBtn = useRef(null), exitBtn = useRef(null), idleTimer = useRef(0), presetRef = useRef('iso');
  const engineRef = useRef(null), selRef = useRef(selected), optsRef = useRef(null), alertIdx = useRef(0), snapRef = useRef(null);
  const motionRef = useRef(motion), alertsRef = useRef(alerts), indRef = useRef(indicators);
  motionRef.current = motion; alertsRef.current = alerts; indRef.current = indicators;
  const [status, setStatus] = useState('starting');
  const [gen, setGen] = useState(0);                     // bumped when a lost graphics context comes back: the engine is rebuilt
  const [hover, setHover] = useState(null);
  const [hint, setHint] = useState(false);
  const [preset, setPreset] = useState('iso');
  const [scene, setScene] = useState(null);                 // the last scene view chosen (null: individual switches were used)
  const [full, setFull] = useState(false);
  const [menu, setMenu] = useState(null);                   // which toolbar menu is open
  const [present, setPresent] = useState(false);
  const [turntable, setTurntable] = useState(false);
  const [backdrop, setBackdrop] = useState('theme');
  const reduced = reducedMotion();
  // presentation is laid over the chosen options and never written into them, so leaving it gives back exactly what was chosen
  const eff = { ...opts, ...(present ? PRESENT_OPTIONS : null), turntable: present && turntable && !reduced };
  const effKey = JSON.stringify(eff);
  const study = studyView(eff.study, { housing, vib, current, spinning: motion.spinning, reduced, replay, wires: eff.wiring && eff.subject === 'rig' && !eff.explode && !eff.isolate && !isHidden(eff, 'w-power') });
  const studyKey = JSON.stringify(study.engine);
  const studyRef = useRef(study.engine); studyRef.current = study.engine;
  selRef.current = selected; optsRef.current = eff;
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
    const rig = pts.filter((p) => markerRefs.current[p.id] || cardRefs.current[p.id]);
    const order = rig.slice().sort((a, b) => (b.id === selRef.current) - (a.id === selRef.current) || a.back - b.back);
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
    const carded = rig.filter((p) => p.inView && cardRefs.current[p.id] && itemsRef.current[p.id]?.sensor && itemsRef.current[p.id]?.hasReading !== false);
    const o2 = optsRef.current;
    const cards = o2.explore && !o2.overlays ? carded.map((p) => besideAnchor(p, w, h))                                   // explore: the one reading, next to its component
      : carded.length ? layoutCallouts(carded, { w, h: h - 34, cardW: CARD_W, cardH: CARD_H }) : [];                      // keep clear of the status chips along the bottom
    const placed = new Set(cards.map((c) => c.id));
    for (const c of cards) {
      const el = cardRefs.current[c.id], ln = lineRefs.current[c.id];
      if (el) put(el, true, `translate3d(${c.x.toFixed(1)}px, ${c.y.toFixed(1)}px, 0)`);
      if (ln) { const ex = c.side === 'left' ? c.x + CARD_W : c.x; const d = `M${ex.toFixed(1)},${(c.y + CARD_H / 2).toFixed(1)} L${c.ax.toFixed(1)},${c.ay.toFixed(1)}`; if (ln._d !== d) { ln._d = d; ln.setAttribute('d', d); } put(ln, true); }
    }
    for (const id of Object.keys(cardRefs.current)) if (!placed.has(id)) { put(cardRefs.current[id], false); put(lineRefs.current[id], false); }
    // motor part labels: two columns just outside the motor, clear of the banner above and the settings below
    const inMotor = pts.filter((p) => p.inView && partRefs.current[p.id]);
    const narrow = w < 460;
    const labels = layoutCallouts(inMotor, { w, h, cardW: narrow ? 92 : PART_W, cardH: PART_H, gap: narrow ? 3 : 7, margin: 8, ...insetsRef.current, hug: narrow ? 14 : 56, split: 'median' });
    const shownParts = new Set(labels.map((c) => c.id));
    for (const c of labels) {
      const el = partRefs.current[c.id], ln = partLineRefs.current[c.id], back = pts.find((p) => p.id === c.id).back, cw = narrow ? 92 : PART_W;
      put(el, true, `translate3d(${c.x.toFixed(1)}px, ${c.y.toFixed(1)}px, 0)`);
      el.toggleAttribute('data-back', back); el.toggleAttribute('data-right', c.side === 'right');
      if (ln) { ln.toggleAttribute('data-back', back); const d = `M${(c.side === 'left' ? c.x + cw : c.x).toFixed(1)},${(c.y + PART_H / 2).toFixed(1)} L${c.ax.toFixed(1)},${c.ay.toFixed(1)}`; if (ln._d !== d) { ln._d = d; ln.setAttribute('d', d); } put(ln, true); }
    }
    for (const id of Object.keys(partRefs.current)) if (!shownParts.has(id)) { put(partRefs.current[id], false); put(partLineRefs.current[id], false); }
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
        onHover: (id, x, y) => { if (id && x === undefined) return; setHover(id); const t = hoverRef.current; if (t && id) t.style.transform = `translate(${Math.round(x + 14)}px, ${Math.round(y + 12)}px)`; },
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
      engine.setStudy?.(studyRef.current);
      engine.setDemo(demoOf(optsRef.current));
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
    const on = () => {
      const mine = !!document.fullscreenElement && document.fullscreenElement.contains(wrapRef.current);
      setFull(mine);
      if (mine) wasFull.current = true; else if (wasFull.current) { wasFull.current = false; setPresent(false); }   // the browser's own Escape left full screen: leave presentation too
    };
    document.addEventListener('fullscreenchange', on);
    return () => document.removeEventListener('fullscreenchange', on);
  }, []);
  useEffect(() => { const e = engineRef.current; if (!e) return; e.setOptions({ ...eff, inset: eff.overlays ? Math.round(CARD_W * 0.62) : 0 }); e.requestProjection(); }, [effKey]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { engineRef.current?.setStudy?.(studyRef.current); }, [studyKey]);
  // explore mode: the camera follows the selection (after the options above, which may open the motor or change what is shown)
  const demo = demoOf(eff);
  useEffect(() => { engineRef.current?.setDemo(demo); }, [demo]);
  const followed = useRef(null), stepKey = `${selected}|${eff.tour}|${eff.step}|${eff.isolate}|${eff.explore}`;
  useEffect(() => {
    const e = engineRef.current;
    if (!e || !eff.explore || present) { followed.current = null; return; }
    // the user opened, closed or spread the model: show that as a whole, unless the selected part is on the motor and stays in place
    const sameStep = followed.current === stepKey, onMotor = selected === 'motor' || COMPONENT[selected]?.parent === 'motor';
    const look = stepOf(eff)?.look;
    if (look) e.inspect(selected || 'motor', undefined, look);
    else if (selected && !(sameStep && (eff.explode || !onMotor))) e.inspect(selected, eff.isolate ? 1.15 : undefined);
    else if (selected || followed.current) e.fit();
    followed.current = selected || eff.tour ? stepKey : null;
  }, [selected, eff.explore, eff.tour, eff.step, eff.cutaway, eff.xray, eff.explode, eff.subject, eff.isolate, present]); // eslint-disable-line react-hooks/exhaustive-deps
  const homeRef = useRef(opts.home);
  useEffect(() => { if (homeRef.current !== opts.home) { homeRef.current = opts.home; if (!present) goPreset('iso'); } }, [opts.home]); // eslint-disable-line react-hooks/exhaustive-deps
  // after the chosen options are back (effect above), put the camera back where it was when presentation started
  useEffect(() => {
    if (present) { exitBtn.current?.focus({ preventScroll: true }); return; }
    const cam = camRef.current;
    if (!cam) return;
    camRef.current = null;
    setPreset(presetRef.current);
    engineRef.current?.restoreCamera?.(cam); engineRef.current?.invalidate?.();
    presentBtn.current?.focus({ preventScroll: true });
  }, [present]);
  // markers and callouts mounted or re-styled: place them once; a plain telemetry update (new values in the same cards) needs no frame
  useEffect(() => { engineRef.current?.requestProjection(); }, [items.length, selected, eff.explore, eff.tour]);
  // the room the banner, the evidence button and the dock take, so part labels are laid out between them
  useLayoutEffect(() => {
    if (engineRef.current) engineRef.current.insetBottom = step ? (dockRef.current?.offsetHeight || 0) + 10 : 0;
    const top = (bannerRef.current ? bannerRef.current.offsetHeight + 12 : 0) + (evidenceRef.current ? evidenceRef.current.offsetHeight + 6 : 0), bottom = Math.max(34, (dockRef.current?.offsetHeight || 0) + 12);
    if (top !== insetsRef.current.top || bottom !== insetsRef.current.bottom) { insetsRef.current = { top, bottom }; engineRef.current?.requestProjection(); }
  });
  // plain scrolling over the model scrolls the page; Ctrl / Cmd + scroll (and trackpad pinch) zooms
  useEffect(() => {
    const el = hostRef.current;
    let t;
    const onWheel = (e) => { if (e.ctrlKey || e.metaKey) return; e.stopPropagation(); setHint(true); clearTimeout(t); t = setTimeout(() => setHint(false), 1400); };
    el.addEventListener('wheel', onWheel, { capture: true });
    return () => { el.removeEventListener('wheel', onWheel, { capture: true }); clearTimeout(t); };
  }, []);

  const set = (k) => { setScene(null); setOpts((o) => ({ ...o, [k]: !o[k] })); };
  const choose = (patch) => { setOpts((o) => ({ ...o, ...patch })); setMenu(null); };
  const pickQuality = (q) => { saveQuality(q); choose({ quality: q }); };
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
  const restore = () => { onSelect(null); setOpts(wholeModel); };
  const pickSection = (k) => setOpts((o) => ({ ...o, section: k, sectionFlip: false, sectionPos: k === 'axis' ? null : eng()?.sectionDefault?.(k) ?? 0.5 }));
  const canFull = typeof document !== 'undefined' && !!document.fullscreenEnabled;
  const toggleFull = () => { if (document.fullscreenElement) document.exitFullscreen?.(); else ((opts.explore && wrapRef.current?.closest('.tq-tw-work')) || wrapRef.current)?.requestFullscreen?.()?.catch?.(() => {}); };
  const enterPresent = () => {
    camRef.current = eng()?.cameraState?.() || null; presetRef.current = preset;
    setOpts((o) => (o.tour ? wholeModel(o) : o));
    setMenu(null); setHover(null); setTurntable(false); setBackdrop('theme'); setPresent(true);
    if (canFull && !document.fullscreenElement) wrapRef.current?.requestFullscreen?.()?.catch?.(() => {});   // refused: the fixed overlay covers the window anyway
  };
  const leavePresent = () => { setPresent(false); if (wasFull.current && document.fullscreenElement) { wasFull.current = false; document.exitFullscreen?.(); } };
  // the control bar fades when the pointer rests (written to the DOM: no render per pointer move)
  const wake = () => {
    const el = wrapRef.current;
    if (!el) return;
    el.removeAttribute('data-idle'); clearTimeout(idleTimer.current);
    idleTimer.current = setTimeout(() => el.setAttribute('data-idle', ''), 3000);
  };
  useEffect(() => {
    if (!present) return undefined;
    wake();
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); leavePresent(); return; }     // before the page's own Escape (part selection)
      if (e.key !== 'Tab') return;
      wake();
      const list = [...wrapRef.current.querySelectorAll('.tq-t3-pbar button:not(:disabled), .tq-t3-host')];   // the page behind is covered: focus stays here
      const at = list.indexOf(document.activeElement);
      e.preventDefault(); list[(at + (e.shiftKey ? -1 : 1) + list.length) % list.length]?.focus();
    };
    window.addEventListener('keydown', onKey, true);
    document.body.classList.add('tq-t3-presenting');
    return () => { window.removeEventListener('keydown', onKey, true); document.body.classList.remove('tq-t3-presenting'); clearTimeout(idleTimer.current); wrapRef.current?.removeAttribute('data-idle'); };
  }, [present]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (wrapRef.current) engineRef.current?.setTheme(readTheme(wrapRef.current)); }, [backdrop, present]);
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
    setOpts((o) => reveal(o, part));
    onSelect(part); eng()?.focus(part);
  };

  const sensors = items.filter((i) => i.sensor);
  const hv = hover ? byId[hover] || COMPONENT[hover] : null;
  const showRig = !present && eff.subject !== 'motor' && eff.tour !== 'how';
  const labelled = present ? [] : motorLabels(eff, selected);
  const pins = present ? [] : numbered(eff, selected);                    // explore mode: a number on every component, the same as in the tree
  const cards = !showRig ? [] : eff.overlays ? sensors.filter((i) => !isHidden(eff, i.id)) : eff.explore ? sensors.filter((i) => i.id === selected && i.hasReading !== false) : [];
  const partHover = (id) => eng()?.setHover?.(id);
  const banner = replay ? 'HISTORICAL REPLAY: recorded values, not live. Nothing is sent to the device.' : freshness === 'stale' ? 'Telemetry stale: the model shows the last values received, not live ones. Shaft motion is UNKNOWN (frozen, not confirmed stopped).'
    : freshness === 'none' ? (source === 'SIMULATION' ? 'No simulation data: the model shows geometry only.' : 'No live device data: the model shows geometry only, not the state of the rig.') : null;

  const assembled = !isOpen(opts);
  const step = present ? null : stepOf(eff);
  const mode = (on, testid, label, onClick, title) => (
    <button type="button" className={`tq-t3-seg-btn${on ? ' is-on' : ''}`} aria-pressed={!!on} onClick={onClick} data-testid={testid} title={title}>{label}</button>
  );
  const panel = opts.explode || opts.cutaway || opts.layer;

  return (
    <div className={`tq-t3${full ? ' is-full' : ''}${present ? ` is-present${backdrop === 'theme' ? '' : ` tq-theme-${backdrop}`}` : ''}`} ref={wrapRef} data-testid="twin-model" data-renderer="webgl" data-status={status} data-spinning={motion.spinning ? 'yes' : 'no'} data-motion={motion.known === false ? 'unknown' : motion.spinning ? 'turning' : 'stopped'} data-wiring={opts.wiring ? 'on' : 'off'} data-key={indicators?.key || 'rest'} data-selected={selected || ''}
      data-explode={opts.explode ? 'on' : 'off'} data-cutaway={opts.cutaway ? 'on' : 'off'} data-section={opts.cutaway ? opts.section : 'off'} data-isolate={opts.isolate ? 'on' : 'off'} data-layer={opts.layer ? 'on' : 'off'}
      data-subject={opts.subject} data-xray={opts.xray ? 'on' : 'off'} data-study={eff.study || 'off'} data-quality={eff.quality} data-present={present ? 'yes' : 'no'} data-explore={eff.explore ? 'on' : 'off'} data-tour={eff.tour || 'off'} data-demo={demo || 'off'} data-hidden={eff.hidden.join(' ')}
      role={present ? 'dialog' : undefined} aria-modal={present || undefined} aria-label={present ? 'Presentation view of the 3D model' : undefined}
      onPointerMove={present ? wake : undefined} onPointerDown={present ? wake : undefined}>
      <div className="tq-t3-bar" hidden={present}>
        <div className="tq-t3-toolbar" role="toolbar" aria-label="3D view tools">
          <div className="tq-t3-seg" role="group" aria-label="What is shown">
            {mode(opts.subject === 'rig', 't3-subject-rig', 'Rig', () => setOpts((o) => ({ ...o, subject: 'rig' })), 'The whole rig')}
            {mode(opts.subject === 'motor', 't3-subject-motor', 'Motor', () => setOpts((o) => ({ ...o, subject: 'motor' })), 'The motor on its own')}
          </div>
          <div className="tq-t3-seg" role="group" aria-label="View mode">
            {mode(assembled, 't3-assembled', 'Assembled', () => setOpts((o) => withMode(o, 'assembled')), 'Complete and closed')}
            {mode(opts.xray, 't3-xray', 'Transparent', () => set('xray'), 'See-through casing')}
            {mode(opts.cutaway, 't3-cutaway', 'Cutaway', () => set('cutaway'), 'Section through the motor, or through the whole assembly')}
            {mode(opts.explode, 't3-explode', 'Exploded', () => set('explode'), 'Parts drawn apart')}
          </div>
          <Menu id="view" label="View" icon={Eye} open={menu} setOpen={setMenu}>
            {Object.entries(PRESETS).map(([k, p]) => <Item key={k} radio checked={preset === k} label={p.label} onClick={() => { goPreset(k); setMenu(null); }} testid={`t3-view-${k}`} />)}
            <div className="tq-t3-sep" role="separator" />
            <Item checked={opts.ortho} label="Orthographic" hint="No perspective" onClick={() => set('ortho')} testid="t3-ortho" />
            <div className="tq-t3-sep" role="separator" />
            <Item icon={Camera} label="Save image" hint="Model only, transparent" disabled={status !== 'ready'} onClick={() => { saveSnapshot('clean'); setMenu(null); }} testid="t3-snapshot" />
            <Item icon={FileImage} label="Save annotated image" hint="Readings, source and time" disabled={status !== 'ready'} onClick={() => { saveSnapshot('annotated'); setMenu(null); }} testid="t3-snapshot-annotated" />
          </Menu>
          <Menu id="display" label="Display" icon={SlidersHorizontal} open={menu} setOpen={setMenu}>
            <Item icon={MapPin} checked={opts.markers} label="Sensor markers" onClick={() => set('markers')} testid="t3-markers" />
            <Item icon={Tag} checked={opts.labels} label="Marker labels" onClick={() => set('labels')} testid="t3-labels" />
            <Item icon={Gauge} checked={opts.overlays} label="Readouts" hint="Cards over the model" onClick={() => set('overlays')} testid="t3-overlays" />
            <Item icon={Cable} checked={opts.wiring} label="Wiring" hint="Representative cable layout" onClick={() => set('wiring')} testid="t3-wiring" />
            <Item icon={PenTool} checked={opts.edges} label="Technical edges" onClick={() => set('edges')} testid="t3-edges" />
            <Item icon={Activity} checked={opts.layer} label="Status colours" hint="Sensor parts by reading status" onClick={() => set('layer')} testid="t3-layer" />
            <Item icon={Grid3x3} checked={opts.grid} label="Floor grid" onClick={() => set('grid')} testid="t3-grid" />
            <div className="tq-t3-sep" role="separator" />
            <div role="group" aria-label="Scene view" data-testid="t3-scene">
              {Object.entries(SCENE_VIEWS).map(([k, v]) => <Item key={k} radio checked={scene === k} label={v.label} hint={v.hint} onClick={() => { setScene(k); choose(v.opts); }} testid={`t3-scene-${k}`} />)}
            </div>
          </Menu>
          <Menu id="study" label="Overlay" icon={Thermometer} text={{ thermal: 'Thermal', vibration: 'Vibration', flow: 'Flow' }[opts.study] || 'Overlay'} open={menu} setOpen={setMenu}>
            <Item radio checked={!opts.study} label="None" onClick={() => choose({ study: null })} testid="t3-study-none" />
            <Item radio checked={opts.study === 'thermal'} label="Thermal" hint="The housing temperature as colour" onClick={() => choose({ study: 'thermal' })} testid="t3-study-thermal" />
            <Item radio checked={opts.study === 'vibration'} label="Vibration" hint="The RMS value as an exaggerated shake" onClick={() => choose({ study: 'vibration' })} testid="t3-study-vibration" />
            <Item radio checked={opts.study === 'flow'} label="Electrical flow" hint="The supply current as moving beads" onClick={() => choose({ study: 'flow' })} testid="t3-study-flow" />
          </Menu>
          <Menu id="quality" label="Quality" icon={Sparkles} text={QUALITY_PRESETS[opts.quality].label} open={menu} setOpen={setMenu}>
            {Object.entries(QUALITY_PRESETS).map(([k, q]) => <Item key={k} radio checked={opts.quality === k} label={q.label} hint={q.hint} onClick={() => pickQuality(k)} testid={`t3-quality-${k}`} />)}
          </Menu>
        </div>
        <div className="tq-t3-quick" role="toolbar" aria-label="Quick actions" data-testid="t3-quick">
          <Tool icon={RotateCcw} label="Reset" title="Back to the whole model: assembled, everything visible, default view" onClick={restore} testid="t3-restore" />
          <Tool icon={opts.explode ? Shrink : Expand} label={opts.explode ? 'Put together' : 'Explode'} title={opts.explode ? 'Put the parts back together' : 'Draw the parts apart'} onClick={() => set('explode')} testid="t3-quick-explode" />
          <span className="tq-t3-gap" aria-hidden="true" />
          <Tool icon={ZoomOut} label="Zoom out" onClick={() => eng()?.nudge({ zoom: 1 / 1.3 })} testid="t3-zoom-out" iconOnly />
          <Tool icon={ZoomIn} label="Zoom in" onClick={() => eng()?.nudge({ zoom: 1.3 })} testid="t3-zoom-in" iconOnly />
          <Tool icon={Maximize} label="Fit" title="Fit everything that is shown into the view" onClick={() => eng()?.fit()} testid="t3-fit" />
          <span className="tq-t3-gap" aria-hidden="true" />
          <Tool icon={Focus} label="Focus" title={selected ? 'Move close to the selected part' : 'Select a part first'} disabled={!selected} onClick={() => eng()?.focus(selected)} testid="t3-focus" />
          <Tool icon={Box} label="Isolate" title={selected ? 'Show only the selected part' : 'Select a part first'} on={opts.isolate} disabled={!selected && !opts.isolate} onClick={() => set('isolate')} testid="t3-isolate" />
          <Tool icon={EyeOff} label="Hide" title={selected ? 'Hide the selected part' : 'Select a part first'} disabled={!selected || isHidden(opts, selected)} onClick={() => setOpts((o) => hide(o, selected))} testid="t3-hide" />
          <Tool icon={Eye} label={`Show all${opts.hidden.length ? ` (${opts.hidden.length})` : ''}`} title="Show every hidden part again" disabled={!opts.hidden.length && !opts.isolate} onClick={() => setOpts(showAll)} testid="t3-show-all" />
          <div className="tq-t3-end">
            <Tool icon={Presentation} label="Present" title="Presentation view" onClick={enterPresent} testid="t3-present" refTo={presentBtn} />
            {canFull && <Tool icon={full ? Minimize2 : Fullscreen} label={full ? 'Leave full screen' : 'Full screen'} on={full} onClick={toggleFull} testid="t3-fullscreen" />}
          </div>
        </div>
      </div>

      <div className={`tq-t3-host${freshness === 'stale' ? ' is-stale' : ''}`} ref={hostRef} tabIndex={0} role="group" aria-roledescription="3D viewport"
        aria-label="Interactive 3D model of the TORQVA rig. Arrow keys orbit, Shift plus arrow keys pan, plus and minus zoom, 1 to 6 choose a view, F fits the assembly."
        aria-describedby="t3-help" onKeyDown={onKeyDown}>
        <svg className="tq-t3-lines" aria-hidden="true">
          {cards.map((i) => <path key={i.id} ref={(el) => { if (el) lineRefs.current[i.id] = el; else delete lineRefs.current[i.id]; }} className={`tq-tw-tone-${i.tone}${selected === i.id ? ' is-sel' : ''}`} />)}
          {labelled.map((p) => <path key={p.id} ref={(el) => { if (el) partLineRefs.current[p.id] = el; else delete partLineRefs.current[p.id]; }} className={`is-part${selected === p.id ? ' is-sel' : hover === p.id ? ' is-hover' : ''}`} />)}
        </svg>
        {cards.map((i) => (
          <button key={`c-${i.id}`} type="button" ref={(el) => { if (el) cardRefs.current[i.id] = el; else delete cardRefs.current[i.id]; }} className={`tq-t3-card tq-tw-tone-${i.tone}${selected === i.id ? ' is-sel' : ''}`}
            onClick={() => onSelect(selected === i.id ? null : i.id)} aria-label={`${i.name}: ${i.summary}`} data-testid={`t3-card-${i.id}`} tabIndex={-1}>
            <span className="tq-t3-card-name"><span className="tq-tw-dot" aria-hidden="true" />{i.short}</span>
            <span className="tq-t3-card-val tq-num">{i.value}</span>
            {(i.prov || i.tag) && <span className="tq-t3-card-meta">{i.prov && <ProvBadge kind={i.prov} />}{i.tag && <span className={`tq-tw-tag tq-tw-tag-${i.status}`}>{i.tag}</span>}</span>}
          </button>
        ))}
        {!eff.explore && eff.markers && showRig && sensors.map((i) => (
          <button key={`h-${i.id}`} type="button" ref={(el) => { if (el) markerRefs.current[i.id] = el; else delete markerRefs.current[i.id]; }} className={`tq-t3-hot tq-tw-tone-${i.tone}${selected === i.id ? ' is-sel' : ''}`}
            aria-pressed={selected === i.id} aria-label={`${i.name}: ${i.summary}`} data-testid={`twin-hot-${i.id}`} onClick={() => onSelect(selected === i.id ? null : i.id)}>
            <span className="tq-t3-hot-ring" aria-hidden="true" />
            {i.alert && <span className={`tq-t3-hot-alert tq-tw-tone-${i.alert}`} aria-hidden="true">!</span>}
            {eff.labels && <span className="tq-t3-hot-label">{i.short}</span>}
          </button>
        ))}
        {pins.map((id) => {
          const i = byId[id], c = COMPONENT[id];
          return (
            <button key={`n-${id}`} type="button" ref={(el) => { if (el) markerRefs.current[id] = el; else delete markerRefs.current[id]; }} className={`tq-t3-hot is-num tq-tw-tone-${i?.sensor ? i.tone : 'none'}${selected === id ? ' is-sel' : ''}${hover === id ? ' is-hover' : ''}`}
              aria-pressed={selected === id} aria-label={`${NUMBER[id]}: ${c.name}${i?.sensor ? `, ${i.summary}` : ''}`} data-testid={`t3-num-${id}`} onClick={() => onSelect(selected === id ? null : id)}
              onPointerEnter={() => partHover(id)} onPointerLeave={() => partHover(null)} onFocus={() => partHover(id)} onBlur={() => partHover(null)}>
              <span className="tq-t3-num" aria-hidden="true">{NUMBER[id]}</span>
              {i?.alert && <span className={`tq-t3-hot-alert tq-tw-tone-${i.alert}`} aria-hidden="true">!</span>}
              {((selected === id && !cards.some((x) => x.id === id)) || eff.labels) && <span className="tq-t3-hot-label">{c.name}</span>}
            </button>
          );
        })}
        {labelled.map((p) => (
          <button key={p.id} type="button" ref={(el) => { if (el) partRefs.current[p.id] = el; else delete partRefs.current[p.id]; }} className={`tq-t3-part${selected === p.id ? ' is-sel' : ''}${hover === p.id ? ' is-hover' : ''}`}
            aria-pressed={selected === p.id} aria-label={`Motor part: ${p.name}`} data-testid={`t3-part-${p.id}`} onClick={() => onSelect(selected === p.id ? null : p.id)}
            onPointerEnter={() => partHover(p.id)} onPointerLeave={() => partHover(null)} onFocus={() => partHover(p.id)} onBlur={() => partHover(null)}>
            <span>{eff.explore && <b>{NUMBER[p.id]}</b>}{p.name}</span>
          </button>
        ))}
        {hv && !present && <div className="tq-t3-hover" ref={hoverRef} role="presentation"><strong>{eff.explore && NUMBER[hover] ? `${NUMBER[hover]} · ` : ''}{hv.name}</strong>{hv.sensor ? <span className="tq-num">{hv.value}</span> : <span>{hv.part}</span>}</div>}
        {banner && <div ref={bannerRef} className={`tq-t3-banner tq-${freshness === 'stale' ? 'warn' : 'off'}`} role="status" data-testid="t3-banner">{banner}</div>}
        {!present && alerts.length > 0 && (
          <button type="button" ref={evidenceRef} className="tq-t3-tool tq-t3-evidence" onClick={nextEvidence} data-testid="t3-evidence" title={`Inspect evidence (${evParts.length} part${evParts.length > 1 ? 's' : ''})`}
            aria-label={`Inspect evidence (${evParts.length} part${evParts.length > 1 ? 's' : ''})`}><AlertTriangle size={15} aria-hidden="true" />Evidence {evParts.length}</button>
        )}
        {status === 'starting' && <div className="tq-t3-starting" role="status" data-testid="t3-starting"><span className="tq-t3-spinner" aria-hidden="true" />Preparing the 3D model…</div>}
        {!present && (
          <svg className="tq-t3-axes" viewBox="-32 -32 64 64" aria-hidden="true" data-testid="t3-axes">
            <circle r="30" />
            {['x', 'y', 'z'].map((a) => <g key={a} className={`is-${a}`} ref={(el) => { axisRefs.current[a] = el; }}><line x1="0" y1="0" x2="0" y2="0" /><text textAnchor="middle">{a.toUpperCase()}</text></g>)}
          </svg>
        )}
        {hint && <div className="tq-t3-hint" role="status">Hold Ctrl (⌘ on Mac) and scroll, or pinch, to zoom</div>}
        {status === 'lost' && (
          <div className="tq-t3-lost" role="alert">
            <p>The graphics context was lost. The browser is trying to restore it.</p>
            <button type="button" className="tq-btn tq-btn-sm" onClick={() => onFallback?.('The 3D renderer lost its graphics context.')}>Show the 2D drawing</button>
          </div>
        )}
        <div className="tq-t3-dock" ref={dockRef}>
          {step && <TourCard tour={eff.tour} step={eff.step} setOpts={setOpts} onSelect={onSelect} onEnd={restore} reduced={reduced} />}
          {indicators?.keyNote && <div className="tq-t3-keynote" role="status" data-testid="t3-keynote">{indicators.keyNote}</div>}
          {eff.study && (
            <div className="tq-t3-study" data-testid="t3-study" role="group" aria-label={study.title}>
              <div className="tq-t3-study-head">
                <strong>{study.title}</strong>
                <span className={`tq-num${study.stale ? ' is-stale' : ''}`} data-testid="t3-study-value">{study.value}</span>
                <button type="button" className="tq-t3-tool is-icon" onClick={() => setOpts((o) => ({ ...o, study: null }))} aria-label="Close the study" title="Close the study" data-testid="t3-study-close"><X size={14} aria-hidden="true" /></button>
              </div>
              {eff.study === 'thermal' && (
                <div className="tq-t3-scale" aria-hidden="true">
                  <span>{THERMAL_RANGE[0]} °C</span><i style={{ background: THERMAL_GRADIENT }}>{study.marker !== null && <b style={{ left: `${study.marker * 100}%` }} />}</i><span>{THERMAL_RANGE[1]} °C</span>
                </div>
              )}
              {study.legend && (
                <ul className="tq-t3-keys" data-testid="t3-flow-legend">
                  <li><i style={{ background: study.stale ? STREAM_COLORS.still : STREAM_COLORS.current }} aria-hidden="true" />Supply wiring: {study.stale ? 'last received value' : 'follows the reading'}</li>
                  <li><i style={{ background: STREAM_COLORS.still }} aria-hidden="true" />Motor leads: current not measured</li>
                </ul>
              )}
              {study.note && <p data-testid="t3-study-note">{study.note}</p>}
              <p>{study.statement}</p>
            </div>
          )}
          {!present && !step && panel && (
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
                  <div className="tq-t3-seg" role="group" aria-label="Section plane">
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
          {!present && !step && (
            <div className="tq-t3-foot">
              <span className="tq-t3-chip"><Layers size={12} aria-hidden="true" />{status === 'ready' ? '3D · WebGL 2' : status === 'lost' ? '3D · context lost' : '3D · starting'}</span>
              <span className="tq-t3-chip">{opts.ortho ? 'Orthographic' : 'Perspective'}</span>
              {opts.cutaway && <span className="tq-t3-chip tq-t3-chip-cut">{opts.section === 'axis' ? 'Section: motor housing cut through its axis' : `Section: whole assembly, ${SECTION_LABEL[opts.section]} plane · parts other than the motor are drawn as solid envelopes`}</span>}
              {opts.explode && <span className="tq-t3-chip">Exploded {Math.round(opts.explodeAmount * 100)} % · wiring hidden</span>}
              {opts.layer && <span className="tq-t3-chip">Status layer · from the readings shown</span>}
              {(opts.xray || labelled.length > 1) && <span className="tq-t3-chip">Motor internals are representative</span>}
            </div>
          )}
        </div>
        {present && <p className="tq-t3-caption" data-testid="t3-caption">3D render, not a photograph. Drawn from the motor type, not measured on this rig.</p>}
      </div>
      {present && (
        <div className="tq-t3-pbar" role="toolbar" aria-label="Presentation controls">
          <button ref={exitBtn} type="button" className="tq-t3-tool" onClick={leavePresent} data-testid="t3-present-exit"><X size={15} aria-hidden="true" />Exit</button>
          <button type="button" className="tq-t3-tool" disabled={status !== 'ready'} onClick={() => saveSnapshot('clean')} data-testid="t3-present-save"><Camera size={15} aria-hidden="true" />Save image</button>
          <button type="button" className={`tq-t3-tool${eff.turntable ? ' is-on' : ''}`} aria-pressed={eff.turntable} disabled={reduced} title={reduced ? 'Off because your system asks for reduced motion' : undefined}
            onClick={() => setTurntable((t) => !t)} data-testid="t3-present-rotate"><RotateCcw size={15} aria-hidden="true" />Slow rotation</button>
          <div className="tq-t3-seg" role="group" aria-label="View">
            {Object.entries(PRESETS).map(([k, p]) => <button key={k} type="button" className={`tq-t3-seg-btn${preset === k ? ' is-on' : ''}`} aria-pressed={preset === k} onClick={() => goPreset(k)} data-testid={`t3-present-view-${k}`}>{p.label.replace(/ \(.*/, '')}</button>)}
          </div>
          <button type="button" className="tq-t3-tool" onClick={() => setBackdrop((b) => ({ theme: 'light', light: 'dark', dark: 'theme' }[b]))} data-testid="t3-present-backdrop">Backdrop: {backdrop === 'theme' ? 'page' : backdrop}</button>
        </div>
      )}
      <p id="t3-help" className="tq-t3-help">Drag to orbit · right-drag or Shift-drag to pan · Ctrl + scroll or pinch to zoom (towards the pointer) · double-click a part to frame it · keyboard: arrows, Shift + arrows, + / −, 1–6, F.</p>
    </div>
  );
}
