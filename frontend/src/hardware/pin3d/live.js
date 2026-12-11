// Live layer of the Pin Mapping workspace. PURE: no React, no Three.js, no DOM, no storage. It answers two questions from what the page already has:
//   1. how the page is connected right now (the indicator in the 3D toolbar and in the 2D views' header), and
//   2. which reading each sensor shows in its small chip above the 3D model (engine.setLiveChips).
// A number is produced only from a finite value the device reported and the inventory did not mark invalid or unavailable; everything else gets no chip at all
// (never a "0"). A wire or a breadboard hole has no reading of its own: the panel shows the reading of the component at its end, labelled as that component's.
import { PROV_TONE, stateMeta } from '../hwUtil.js';

/** Decimal places per unit (rpm 0, V/A 2, °C 1, g 3, dBFS 1, W 1); any other unit 2. */
const DIGITS = { rpm: 0, V: 2, A: 2, '°C': 1, g: 3, dBFS: 1, W: 1, Hz: 1, '%': 1 };
export const digitsFor = (unit) => (unit in DIGITS ? DIGITS[unit] : 2);

/** A value with its unit, formatted for its unit; '—' when it is not a finite number. */
export function fmtReading(value, unit) {
  const v = Number(value);
  if (value === null || value === undefined || value === '' || !Number.isFinite(v)) return '—';
  return `${v.toFixed(digitsFor(unit || ''))}${unit ? ` ${unit}` : ''}`;
}

/** "just now", "42 s ago", "5 min ago", "3 h ago", "2 d ago" from a millisecond epoch; null when the time is unknown. */
export function relTime(ms, now = Date.now()) {
  if (!Number.isFinite(ms) || ms <= 0) return null;
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 5) return 'just now';
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

const finite = (v) => typeof v === 'number' && Number.isFinite(v);
const OK_STATUS = new Set(['ok', 'valid', 'stale']);
const NO_STATUS = new Set(['invalid', 'unavailable', 'invalid_readings']);

/**
 * One measurement of the inventory (descriptor `measures` merged with the states' status/provenance) read against the stream: the rule of the panel's Reading row.
 * Returns { value, unit, label, signal, stale, provenance } or null when there is no valid number to show.
 */
export function readingOf(m, snap) {
  if (!m || !m.signal) return null;
  const rec = snap?.values?.[m.signal];
  if (!rec || !finite(rec.value)) return null;
  if (rec.valid === false || NO_STATUS.has(m.status)) return null;          // the device or the backend marked it invalid / unavailable: no number
  if (!(OK_STATUS.has(m.status) || rec.valid === true)) return null;
  return { value: rec.value, unit: m.unit || '', label: m.label || m.signal, signal: m.signal, stale: !!rec.stale || m.status === 'stale', provenance: m.provenance || null };
}

/** Signals a chip leaves out when the component has others (computed from the shown ones, so not a key reading of its own). */
const CHIP_SKIP = new Set(['power']);
const CHIP_MAX = 2;

/**
 * The chips of the live layer (Contract D5): { [componentId]: { text, tone, stale, title } }. One per component that has at least one valid reading; components with none
 * get no chip. `model` (optional) limits the chips to components drawn in the scene.
 */
export function liveChips(model, inventory, snap) {
  const out = {};
  for (const it of inventory?.items || []) {
    if (model?.byId && !model.byId[it.id]) continue;
    const ms = it.measurements || [];
    const reads = ms.map((m) => readingOf(m, snap)).filter(Boolean);
    if (!reads.length) continue;
    const key = reads.filter((r) => !CHIP_SKIP.has(r.signal));
    const shown = (key.length ? key : reads).slice(0, CHIP_MAX);
    const stale = shown.some((r) => r.stale);
    const base = stateMeta(it.state).tone;
    const tone = stale ? 'warn' : (base === 'off' ? 'info' : base);
    const text = `${shown.map((r) => fmtReading(r.value, r.unit)).join(' · ')}${stale ? ' · STALE' : ''}`;
    const title = `${it.short || it.name || it.id}: ${reads.map((r) => `${r.label} ${fmtReading(r.value, r.unit)} (${r.stale ? 'STALE, ' : ''}${r.provenance || 'provenance not reported'})`).join('; ')}`;
    out[it.id] = { text, tone, stale, title };
  }
  return out;
}

/** Tone of a provenance tag (for the panel's pill). */
export const provTone = (p) => PROV_TONE[p] || 'off';

/** Is the stream's device a simulation (the firmware's simulation mode, or the snapshot says so)? */
export const isSimulated = (snap, sim = false) => !!(snap?.handshake && (snap.simulated === true || (snap.origin && snap.origin !== 'physical_device') || sim));

/**
 * The connection indicator. Inputs: the stream snapshot, the pin-table fetch error (or null), the cache meta ({ saved_at } when the shown table came from the cache or the
 * last good read, or null), the app's simulation flag, whether the stream itself reports the backend unreachable, and the clock.
 * Returns { key, tone, glyph, text, title }; the glyph and the words carry the state, never the colour alone.
 */
export function connectionIndicator({ snap = null, pinsError = null, cache = null, sim = false, unreachable = false, now = Date.now() } = {}) {
  if (pinsError || unreachable) {
    const when = relTime(cache?.saved_at, now);
    return when
      ? { key: 'unreachable', tone: 'crit', glyph: '✕', text: `Backend unreachable · pin table cached ${when}`,
        title: `The backend is not answering. The pin table shown was saved ${new Date(cache.saved_at).toLocaleString()}; the page keeps retrying and updates by itself when the backend answers.` }
      : { key: 'unreachable', tone: 'crit', glyph: '✕', text: 'Backend unreachable · no pin table yet', title: 'The backend is not answering and no pin table has been saved in this browser. The page keeps retrying.' };
  }
  if (isSimulated(snap, sim)) return { key: 'sim', tone: 'info', glyph: '◇', text: 'Simulation · simulated values', title: 'The connected firmware reports simulation mode: values are simulated, not physical measurements.' };
  if (snap?.handshake && snap?.telemetry_fresh) return { key: 'live', tone: 'ok', glyph: '●', text: 'Live · telemetry fresh', title: 'A device has completed the handshake and its telemetry is fresh.' };
  if (snap?.handshake) return { key: 'stale', tone: 'warn', glyph: '⏱', text: 'Device connected · telemetry stale', title: 'A device is connected but its telemetry is stale: readings are the last received, not live.' };
  return { key: 'nodevice', tone: 'off', glyph: '○', text: 'No device · source configuration only', title: 'No device is connected. The pins shown are the firmware source configuration; there are no live readings.' };
}

/**
 * A trailing throttle: `fn` runs at most once per `ms`; the latest argument always arrives (at the end of the window). `clock` and `timers` are injectable for tests.
 * Returns { push(arg), cancel() }.
 */
export function createThrottle(fn, ms = 250, { clock = () => Date.now(), timers = { set: (f, t) => setTimeout(f, t), clear: (id) => clearTimeout(id) } } = {}) {
  let last = -Infinity; let timer = null; let pending; let has = false;
  const fire = () => { timer = null; if (!has) return; has = false; last = clock(); fn(pending); };
  return {
    push(arg) {
      pending = arg; has = true;
      const wait = ms - (clock() - last);
      if (wait <= 0) { if (timer) { timers.clear(timer); timer = null; } fire(); } else if (!timer) timer = timers.set(fire, wait);
    },
    cancel() { if (timer) timers.clear(timer); timer = null; has = false; },
  };
}
