import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { plainify, plainifyJson } from '../shared/plain.js';
import { api, ApiError } from '../shared/api.js';
import { getToken } from '../access/token.js';

const defaultWs = (import.meta.env && import.meta.env.MODE === 'test') ? null : (url) => new WebSocket(url);
const isObj = (x) => x && typeof x === 'object' && !Array.isArray(x);
// The socket is silent when no device is connected, so silence alone proves nothing: after PING_AFTER_MS a ping is sent (the server answers "pong") and
// only an unanswered one marks the link dead. A half-open socket or a hung server never fires onclose by itself.
const PING_AFTER_MS = 5000;
const PONG_TIMEOUT_MS = 6000;
const HANDSHAKE_TIMEOUT_MS = 15000;                  // no first snapshot: the connection is replaced

function deviceWebSocketUrl() {
  const configured = (import.meta.env && import.meta.env.VITE_WS_BASE_URL) || '';
  if (configured) return `${configured.replace(/\/$/, '')}/api/torqva/ws`;
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
  return `${proto}://${window.location.host}/api/torqva/ws`;
}

/** Live device state: REST snapshot + read-only WebSocket with reconnection. Telemetry is only ever "live" while the server says it is fresh AND frames keep arriving.
 * When the backend cannot be reached (and the socket is not delivering), the last snapshot is kept but reported as NOT fresh: its values are the last ones
 * received, never live. A rejected session (HTTP 401, or the socket closed with 4401) calls onAuthLost. */
export function useDeviceStream(enabled, wsFactory = defaultWs, pollMs = 3000, onAuthLost) {
  const [snap, setSnap] = useState(null);
  const [commands, setCommands] = useState([]);
  const [events, setEvents] = useState([]);
  const [ws, setWs] = useState('idle');                 // idle | connecting | open | closed
  const [lastMsg, setLastMsg] = useState(null);
  const [error, setError] = useState(null);
  const [unreachable, setUnreachable] = useState(false);
  const [answered, setAnswered] = useState(false);      // the first status read has ended (with an answer or an error): before that nothing is known about the device
  const [frameRate, setFrameRate] = useState(null);
  const frameTimesRef = useRef([]);
  const lastSocketUpdate = useRef(0);
  const lastFlushRef = useRef(0);
  const lastRateRef = useRef(null);
  const pendingTelRef = useRef(null);
  const pendingTimeRef = useRef(null);
  const pendingRateRef = useRef(null);
  const flushTimerRef = useRef(null);
  const session = useRef(0);                            // changes on every sign-in / sign-out / unmount: answers for an earlier session are dropped
  const snapshotRev = useRef(0);
  const readSeq = useRef(0);
  const appliedRead = useRef(0);
  const authLost = useRef(onAuthLost);
  authLost.current = onAuthLost;

  // Repeated identical events (for example protocol errors from a board that sends non-TORQVA text) are merged into one row with a count, never listed thousands of times.
  const pushEvent = useCallback((e) => setEvents((x) => {
    const n = typeof e.data?.count === 'number' ? e.data.count : 1;
    if (x.length && x[0].name === e.name && x[0].data?.code === e.data?.code) return [{ ...x[0], ts: e.ts, total: (x[0].total || 1) + n }, ...x.slice(1)];
    return [{ ...e, total: n, k: `${e.ts}-${Math.random()}` }, ...x].slice(0, 40);
  }), []);
  const refresh = useCallback(async () => {
    const mine = session.current; const seq = ++readSeq.current; const rev = snapshotRev.current;
    const outdated = () => session.current !== mine || seq < appliedRead.current || snapshotRev.current !== rev;   // a newer read or socket snapshot has been shown
    try {
      const [s, c] = await Promise.all([api.deviceStatus(), api.deviceCommands()]);
      if (outdated()) return;
      appliedRead.current = seq; setAnswered(true);
      if (isObj(s)) { setSnap(s); setError(null); setUnreachable(false); }
      if (isObj(c) && Array.isArray(c.commands)) setCommands(c.commands);
    } catch (e) {
      if (outdated()) return;
      appliedRead.current = seq; setAnswered(true);
      setError(e);
      if (!lastSocketUpdate.current) setSnap((s) => (s?.telemetry_fresh ? { ...s, telemetry_fresh: false } : s));   // no socket and no read: nothing says it is live
      if (e instanceof ApiError && e.status === 401) authLost.current?.();
      else if (!(e instanceof ApiError)) setUnreachable(true);          // network failure or timeout: the server is not answering (an HTTP error means it is)
    }
  }, []);

  useEffect(() => {
    if (!enabled) return undefined;
    const mine = ++session.current;
    const current = () => session.current === mine;
    refresh();
    const poll = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      // Socket snapshots and events already carry device state; keep a slow REST reconciliation.
      if (Date.now() - lastSocketUpdate.current >= 30000) refresh();
    }, pollMs);
    const onVis = () => {
      if (typeof document !== 'undefined' && !document.hidden && Date.now() - lastSocketUpdate.current >= 30000) refresh();
    };
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVis);
    let sock = null; let retry = 0; let timer = null; let watch = null;
    const unwatch = () => { if (watch) clearTimeout(watch); watch = null; };
    const TELEMETRY_FLUSH_MS = 75; // ~13 Hz coalescing for high-rate telemetry frames
    const flushTelemetry = () => {
      if (flushTimerRef.current) { clearTimeout(flushTimerRef.current); flushTimerRef.current = null; }
      if (!current() || !pendingTelRef.current) return;
      const patch = pendingTelRef.current;
      const rxAt = pendingTimeRef.current;
      const rate = pendingRateRef.current;
      pendingTelRef.current = null;
      lastFlushRef.current = Date.now();
      if (rxAt != null) setLastMsg(rxAt);
      if (rate != null && rate !== lastRateRef.current) { lastRateRef.current = rate; setFrameRate(rate); }
      setSnap((s) => ({ ...(s || {}), ...patch }));
    };
    const open = () => {
      if (!wsFactory || !current()) return;
      setWs('connecting');
      frameTimesRef.current = [];                         // a frame rate must not span the outage
      try { sock = wsFactory(deviceWebSocketUrl()); } catch { setWs('closed'); return; }
      const link = sock; let greeted = false;
      const drop = () => {                                // dead link: close() may not fire onclose for a long time, so the lost path runs now
        link.onopen = null; link.onmessage = null; link.onclose = null; link.onerror = null;
        try { link.close(); } catch { /* already closed */ }
        lost();
      };
      const arm = () => {
        unwatch();
        watch = setTimeout(() => {
          try { link.send(JSON.stringify({ type: 'ping' })); } catch { drop(); return; }
          watch = setTimeout(drop, PONG_TIMEOUT_MS);
        }, PING_AFTER_MS);
      };
      watch = setTimeout(drop, HANDSHAKE_TIMEOUT_MS);
      sock.onopen = () => { try { sock.send(JSON.stringify({ type: 'auth', token: getToken() })); } catch { /* socket closed before auth */ } };
      sock.onmessage = (ev) => {
        let m; try { m = typeof ev.data === 'string' ? plainifyJson(ev.data) : plainify(ev.data); } catch { return; }          // malformed frames are ignored, never trusted; prose in product language
        if (!isObj(m) || !current()) return;
        if (greeted || m.type === 'snapshot') { greeted = true; arm(); }   // any frame proves the link is alive
        if (m.type === 'pong') return;                    // liveness only: it carries no device state, so it does not postpone the REST reconciliation
        const receivedAt = Date.now();
        lastSocketUpdate.current = receivedAt;
        setUnreachable(false);
        if (m.type === 'snapshot' && isObj(m.data)) {
          if (flushTimerRef.current) { clearTimeout(flushTimerRef.current); flushTimerRef.current = null; }
          pendingTelRef.current = null;
          lastFlushRef.current = receivedAt;
          snapshotRev.current += 1;
          retry = 0; setWs('open'); setLastMsg(receivedAt); setSnap(m.data);
          if (Array.isArray(m.commands)) setCommands(m.commands);
        } else if (m.type === 'event' && typeof m.name === 'string') {
          if (m.name === 'telemetry' && isObj(m.data)) {
            frameTimesRef.current.push(receivedAt);
            if (frameTimesRef.current.length > 20) frameTimesRef.current.shift();
            let rate = null;
            if (frameTimesRef.current.length > 4) {
              const dt = (receivedAt - frameTimesRef.current[0]) / (frameTimesRef.current.length - 1) / 1000;
              if (dt > 0) rate = Math.min(30, Math.round(1 / dt));
            }
            pendingTelRef.current = m.data;
            pendingTimeRef.current = receivedAt;
            pendingRateRef.current = rate;
            const elapsed = receivedAt - lastFlushRef.current;
            if (elapsed >= TELEMETRY_FLUSH_MS) flushTelemetry();
            else if (!flushTimerRef.current) flushTimerRef.current = setTimeout(flushTelemetry, TELEMETRY_FLUSH_MS - elapsed);
          } else {
            flushTelemetry();
            setLastMsg(receivedAt);
            pushEvent(m);
            if (m.name.startsWith('command_') && m.data?.id != null) {
              setCommands((previous) => [m.data, ...previous.filter((command) => command.id !== m.data.id)].slice(0, 100));
            }
            if (['device_disconnected', 'device_restarted', 'telemetry_stale', 'safety_fault_latched', 'device_state_changed', 'rfid_event', 'auth_failed', 'limits_confirmed', 'limits_rejected'].includes(m.name)) { api.dropSharedReads?.(); refresh(); }   // a read already in flight predates this event
          }
        }
      };
      sock.onclose = lost;
      sock.onerror = () => { try { sock.close(); } catch { /* already closed */ } };
    };
    const lost = (ev) => {
      if (!current()) return;
      unwatch();
      flushTelemetry();                                   // a pending frame must not mark the snapshot fresh again afterwards
      lastSocketUpdate.current = 0;
      setWs('closed');
      setSnap((s) => (s?.telemetry_fresh ? { ...s, telemetry_fresh: false } : s));   // nothing is arriving: not live until the server says so again
      if (ev?.code === 4401) { authLost.current?.(); return; }       // the server rejected the session: do not keep reconnecting with it
      if (lastFlushRef.current) { lastFlushRef.current = 0; api.dropSharedReads?.(); refresh(); }
      retry += 1; timer = setTimeout(open, Math.min(15000, 1000 * 2 ** Math.min(retry, 4)) * (1 - 0.25 * Math.random()));   // exponential backoff, capped, jittered downwards
    };
    open();
    return () => { session.current += 1; unwatch(); clearInterval(poll); if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVis); if (timer) clearTimeout(timer); if (flushTimerRef.current) { clearTimeout(flushTimerRef.current); flushTimerRef.current = null; } pendingTelRef.current = null; if (sock) { sock.onclose = null; try { sock.close(); } catch { /* closing */ } } };
  }, [enabled, refresh, wsFactory, pollMs, pushEvent]);

  const shown = useMemo(() => (unreachable && snap ? { ...snap, telemetry_fresh: false } : snap), [unreachable, snap]);
  const connState = useMemo(() => {
    if (unreachable || !shown) return 'lost';
    if (shown.connection === 'CONNECTING') return 'searching';
    if (shown.connection === 'CONNECTED') return shown.telemetry_fresh ? 'connected' : 'stale';
    if (shown.autoconnect?.configured) return 'searching';
    return 'lost';
  }, [shown, unreachable]);

  const droppedCount = useMemo(() => {
    const c = shown?.counters || {};
    return (c.gaps || 0) + (c.missing || 0) + (c.malformed || 0);
  }, [shown]);

  return useMemo(
    () => ({ snap: shown, setSnap, commands, events, ws, lastMsg, error, unreachable, answered, refresh, connState, frameRate, droppedCount }),
    [shown, commands, events, ws, lastMsg, error, unreachable, answered, refresh, connState, frameRate, droppedCount],
  );
}
