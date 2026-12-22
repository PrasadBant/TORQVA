// Shared helpers of the Hardware Manager: state presentation (never colour alone), polling, and file downloads.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../shared/api.js';
import { downloadText } from '../shared/download.js';

/** Component state -> tone and a glyph. The glyph and the word travel with the colour, so state is never carried by colour alone. */
const STATE = {
  signal_valid: ['ok', '✓'], responding: ['ok', '✓'], detected: ['ok', '✓'],
  awaiting_motion: ['info', '◔'], awaiting_measurement: ['info', '◔'], configured: ['info', '○'],
  stale: ['warn', '⏱'], unidentified: ['warn', '?'], invalid_readings: ['crit', '!'], unresponsive: ['crit', '✕'], unavailable: ['off', '–'],
};
export const stateMeta = (state) => { const [tone, glyph] = STATE[state] || ['off', '–']; return { tone, glyph }; };

/** Provenance tag of a measurement or state, as the backend names it. */
export const PROV_TONE = { MEASURED: 'ok', DERIVED: 'info', ESTIMATED: 'warn', STALE: 'warn', UNAVAILABLE: 'off', SIMULATED: 'info' };

export const VERIFY_LABEL = {
  physically_verified: 'Physically verified', verification_required: 'Verification required', lapsed: 'Inspection lapsed',
};

/** Offer text as a file download. */
export const saveText = (name, text, mime = 'text/plain') => downloadText(name, text, `${mime};charset=utf-8`);

/**
 * Read a resource now and then every `ms` while the page is visible. Returns { data, error, loading, reload }.
 * A failed read keeps the last good data and reports the error; it never turns old data into "nothing".
 */
export function usePoll(fn, ms = 4000, deps = [], valid = null) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const generation = useRef(0);                         // a new set of dependencies (or unmount) retires the reads of the old one
  const issued = useRef(0);
  const applied = useRef(0);
  const run = useCallback(async () => {
    const mine = generation.current; const seq = ++issued.current;
    const outdated = () => generation.current !== mine || seq < applied.current;
    try {
      const data = await fnRef.current();
      // An answer of the wrong shape (an older backend, a proxy error page) is reported, never drawn: the page keeps its last good data.
      if (valid && !valid(data)) throw new Error('The backend answered in a format this page does not understand. Reload the page; if it persists the backend and the frontend are different versions.');
      if (!outdated()) { applied.current = seq; setState({ data, error: null, loading: false }); }
    } catch (e) {
      if (!outdated()) { applied.current = seq; setState((s) => ({ data: s.data, error: e, loading: false })); }
    }
  }, []);
  useEffect(() => {
    generation.current += 1;
    run();
    const t = ms ? setInterval(() => { if (typeof document === 'undefined' || !document.hidden) run(); }, ms) : null;
    return () => { generation.current += 1; if (t) clearInterval(t); };
  }, [ms, run, ...deps]);   // eslint-disable-line react-hooks/exhaustive-deps
  return { ...state, reload: run };
}

/**
 * The hardware inventory, from its two backend views: the DESCRIPTOR (component descriptions, GPIO configuration, detection methods; fetched once per revision, cached for the
 * session and revalidated with its ETag) and the STATES (a state, its evidence and freshness per component; small). The states are read again when the backend reports a
 * hardware change over the browser WebSocket, when the device link itself changes, and on a slow heartbeat; if the WebSocket is not open they are polled quickly instead.
 * The result has the shape the page always used: { device, items, groups, counts, sync, discovery, board, generated_unix, history_count }.
 */
const descriptorCache = { revision: null, data: null };
export const resetInventoryCache = () => { descriptorCache.revision = null; descriptorCache.data = null; };

export function composeInventory(desc, st) {
  const byId = Object.fromEntries(st.items.map((i) => [i.id, i]));
  const items = desc.items.map((d) => {
    const s = byId[d.id] || {};
    const sm = Object.fromEntries((s.measurements || []).map((m) => [m.signal, m]));
    const { measures, ...rest } = d;
    const { measurements: _m, ...dyn } = s;
    return { ...rest, ...dyn, measurements: (measures || []).map((m) => ({ ...m, ...(sm[m.signal] || { status: 'unavailable', provenance: 'UNAVAILABLE' }) })) };
  });
  return {
    device: st.device, items, groups: desc.group_order.map((name) => ({ name, items: items.filter((i) => i.group === name) })), counts: st.counts,
    sync: { ...st.sync, source_firmware: desc.source.firmware, source_wiring_id: desc.source.wiring_id, note: desc.source.note },
    discovery: desc.discovery, board: desc.board, generated_unix: st.generated_unix, history_count: st.history_count,
  };
}

export function useInventory(stream, { heartbeatMs = 15000, fallbackMs = 3000 } = {}) {
  const snap = stream?.snap || {};
  const hwEvent = (stream?.events || []).find((e) => e.name === 'hardware_change');
  // Everything that can change a component's state without the backend having a "hardware change" to report yet: the link itself.
  const trigger = [hwEvent?.k, hwEvent?.total, snap.connection, snap.handshake, snap.telemetry_fresh, snap.transport?.kind, snap.device_id, snap.origin].join('|');
  const states = usePoll(() => api.hwStates(), stream?.ws === 'open' ? heartbeatMs : fallbackMs, [trigger], SHAPE.states);
  const wanted = states.data?.descriptor_revision;
  const [desc, setDesc] = useState(descriptorCache.data);
  const [descError, setDescError] = useState(null);
  useEffect(() => {
    if (!wanted || descriptorCache.revision === wanted) { if (wanted && desc?.revision !== wanted) setDesc(descriptorCache.data); return undefined; }
    let live = true;
    api.hwDescriptor().then((d) => {
      if (!SHAPE.descriptor(d)) throw new Error('The backend answered in a format this page does not understand. Reload the page.');
      descriptorCache.revision = d.revision; descriptorCache.data = d;
      if (live) { setDesc(d); setDescError(null); }
    }).catch((e) => { if (live) setDescError(e); });
    return () => { live = false; };
  }, [wanted]);   // eslint-disable-line react-hooks/exhaustive-deps
  const data = useMemo(() => (desc && states.data && desc.revision === states.data.descriptor_revision ? composeInventory(desc, states.data) : null), [desc, states.data]);
  return { data, error: states.error || descError, loading: !data, reload: states.reload };
}

const arr = Array.isArray;
/** Shape checks for what each Hardware Manager read must contain before the page draws it. */
export const SHAPE = {
  descriptor: (d) => !!d && arr(d.items) && arr(d.group_order) && !!d.board && !!d.discovery && !!d.source && typeof d.revision === 'string',
  states: (d) => !!d && arr(d.items) && !!d.counts && !!d.device && !!d.sync && typeof d.descriptor_revision === 'string',
  pins: (d) => !!d && arr(d.rows) && arr(d.findings) && arr(d.gpios) && !!d.classes && !!d.board?.development_board && arr(d.reserved_reasons) && arr(d.free_gpios),
  calibration: (d) => !!d && arr(d.channels) && !!d.source && arr(d.functional),
  motor: (d) => !!d && arr(d.rows) && !!d.advanced?.pi && !!d.advanced?.feedforward && !!d.protections && arr(d.not_verified),
  peripherals: (d) => !!d && !!d.oled && !!d.leds && !!d.buzzer,
  comms: (d) => !!d && typeof d === 'object' && 'latency_ms' in d,
  recovery: (d) => !!d && typeof d.needed === 'boolean',
  logs: (d) => !!d && arr(d.logs),
  events: (d) => !!d && arr(d.events),
  networks: (d) => !!d && arr(d.networks),
  ports: (d) => !!d && arr(d.ports),
};

/**
 * A last-good copy of a read, kept in this browser so the page can still draw when the backend stops answering. Stored as { saved_at (ms epoch), data }.
 * `readCached` returns null when there is none, it cannot be parsed, or its data fails the shape check (a copy of the wrong shape is removed, never drawn).
 */
export const PINS_CACHE_KEY = 'torqva.pins.cache.v1';
export function readCached(key, valid = null) {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(key) : null;
    if (!raw) return null;
    const c = JSON.parse(raw);
    if (!c || !Number.isFinite(c.saved_at) || (valid && !valid(c.data))) { localStorage.removeItem(key); return null; }
    return c;
  } catch { try { localStorage.removeItem(key); } catch { /* storage unavailable */ } return null; }
}
export function writeCached(key, data, now = Date.now()) {
  const c = { saved_at: now, data };
  try { localStorage.setItem(key, JSON.stringify(c)); } catch { /* storage full or unavailable: the live data still shows */ }
  return c;
}

export const when = (unix) => (Number.isFinite(unix) && unix > 0 ? new Date(unix * 1000).toLocaleString() : '—');
export const hhmmss = (unix) => (Number.isFinite(unix) && unix > 0 ? new Date(unix * 1000).toLocaleTimeString() : '—');
