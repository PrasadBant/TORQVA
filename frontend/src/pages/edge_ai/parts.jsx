// Small shared pieces of the Edge AI page, including the bounded manual acoustic capture panel.
import React, { useCallback, useEffect, useState } from 'react';
import { Mic, ShieldAlert, Square } from 'lucide-react';
import { AlertPanel, Card, Empty, Pill } from '../../components/components.jsx';
import { api } from '../../shared/api.js';
import { usePoll } from './hooks.js';
import { bytes, int, ORIGIN_LABEL, sourceOf } from './vocab.js';

/** Where the result was produced. The wording is fixed by the API contract; host and simulated results never carry an ESP32 label. */
export function SourceBadge({ source }) {
  const s = sourceOf(source);
  return <span className={`eai-src is-${s.tone}`} data-source={source || 'unavailable'} data-testid="eai-source">{s.label}</span>;
}

export function OriginBadge({ origin }) {
  const o = ORIGIN_LABEL[String(origin || '').toLowerCase()] || String(origin || 'UNKNOWN').toUpperCase();
  return <span className="eai-origin" data-testid="eai-origin">{o}</span>;
}

/** A compact key/value list used inside cards. */
export function Facts({ rows, label }) {
  return (
    <dl className="eai-facts" aria-label={label}>
      {rows.filter(Boolean).map(([k, v]) => <div key={k}><dt>{k}</dt><dd className="tq-num">{v}</dd></div>)}
    </dl>
  );
}

const CAPTURE_TONE = {
  idle: 'off',
  armed: 'wait',
  running: 'info',
  done: 'ok',
  cancelled: 'warn',
  aborted: 'crit',
  refused: 'warn',
  abandoned: 'warn',
};

const clampInt = (val, min, max, fallback) => {
  const n = Number(val);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, Math.round(n)));
};

const sanitizeCaptureId = (val) => String(val || '').replace(/[^A-Za-z0-9]/g, '').slice(0, 12);

/**
 * Bounded manual raw acoustic capture panel (Physical mode).
 * Never auto-starts on mount; requires admin role to start or stop.
 */
export function BoundedCapturePanel({ mode = 'PHYSICAL', role = 'viewer' }) {
  const isPhysical = mode === 'PHYSICAL';
  const isAdmin = role === 'admin';
  const hasStatusApi = typeof api.edgeCaptureStatus === 'function';
  const hasSessionsApi = typeof api.edgeCaptureSessions === 'function';

  const [windows, setWindows] = useState(30);
  const [every, setEvery] = useState(2);
  const [captureId, setCaptureId] = useState('');
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState(null);
  const [sessionsState, setSessionsState] = useState({ data: null, error: null, loading: false });

  const statusPoll = usePoll(
    () => (hasStatusApi ? api.edgeCaptureStatus() : Promise.resolve(null)),
    { ms: 3000, enabled: isPhysical && hasStatusApi, deps: [mode] },
  );

  const loadSessions = useCallback(async () => {
    if (!hasSessionsApi) return;
    setSessionsState((s) => ({ ...s, loading: true, error: null }));
    try {
      const data = await api.edgeCaptureSessions();
      setSessionsState({ data, error: null, loading: false });
    } catch (error) {
      setSessionsState((s) => ({ data: s.data, error, loading: false }));
    }
  }, [hasSessionsApi]);

  useEffect(() => {
    if (!hasSessionsApi) return;
    loadSessions();
  }, [mode, hasSessionsApi, loadSessions]);

  const capStatus = statusPoll.data;
  const capState = capStatus?.state || 'idle';
  const isActive = capState === 'armed' || capState === 'running';

  // Refresh saved sessions list when a capture finishes or stops.
  const prevStateRef = React.useRef(capState);
  useEffect(() => {
    const prev = prevStateRef.current;
    prevStateRef.current = capState;
    if ((prev === 'armed' || prev === 'running') && !isActive && isPhysical) {
      loadSessions();
    }
  }, [capState, isActive, isPhysical, loadSessions]);

  const onStart = async () => {
    if (!isAdmin || !isPhysical || busy || typeof api.edgeCaptureStart !== 'function') return;
    const boundedWindows = clampInt(windows, 1, 120, 30);
    const boundedEvery = clampInt(every, 2, 20, 2);
    const cleanId = sanitizeCaptureId(captureId);
    setWindows(boundedWindows);
    setEvery(boundedEvery);
    setCaptureId(cleanId);
    setBusy(true);
    setFeedback(null);
    try {
      const res = await api.edgeCaptureStart({
        windows: boundedWindows,
        every: boundedEvery,
        ...(cleanId ? { capture_id: cleanId } : {}),
      });
      if (res?.ok === false || res?.available === false) {
        setFeedback({ tone: 'warn', text: res?.reason || 'Capture request was not accepted.' });
      } else {
        setFeedback({ tone: 'info', text: res?.note || `Capture ${res?.capture_id || cleanId || ''} armed.` });
      }
      if (hasStatusApi) {
        try {
          await api.edgeCaptureStatus();
        } catch { /* polled automatically */ }
      }
    } catch (err) {
      setFeedback({ tone: 'warn', text: String(err?.message || err || 'Could not start acoustic capture.') });
    } finally {
      setBusy(false);
    }
  };

  const onStop = async () => {
    if (!isAdmin || !isPhysical || busy || typeof api.edgeCaptureStop !== 'function') return;
    setBusy(true);
    setFeedback(null);
    try {
      const res = await api.edgeCaptureStop();
      if (res?.ok === false || res?.available === false) {
        setFeedback({ tone: 'warn', text: res?.reason || 'Stop request was not accepted.' });
      } else {
        setFeedback({ tone: 'info', text: res?.reason ? `Capture stop sent (${res.reason}).` : 'Capture stop requested.' });
      }
      await loadSessions();
    } catch (err) {
      setFeedback({ tone: 'warn', text: String(err?.message || err || 'Could not stop acoustic capture.') });
    } finally {
      setBusy(false);
    }
  };

  const sessions = Array.isArray(sessionsState.data?.sessions) ? sessionsState.data.sessions : [];
  const captureAvailable = hasStatusApi && (!capStatus || capStatus.available !== false);

  return (
    <Card
      title="Bounded acoustic capture"
      sub="Manual, time-bounded raw window collection for physical calibration datasets"
      icon={Mic}
      testid="eai-capture"
      right={isPhysical && capStatus?.available !== false ? <Pill tone={CAPTURE_TONE[capState] || 'off'}>{capState}</Pill> : <Pill tone="off">{isPhysical ? 'unavailable' : 'Physical only'}</Pill>}
    >
      <p className="eai-fine" data-testid="eai-capture-safety">
        Bounded manual capture only; never runs automatically. Captures at most 120 windows (1 in every 2–20 windows, max 300 s), sends no motor commands, and saves sessions as unverified until qualified.
      </p>

      {!isPhysical ? (
        <AlertPanel tone="info" title="Physical mode only" role="note" testid="eai-capture-sim-note">
          Bounded raw acoustic capture applies only to Physical hardware mode. In Simulation mode, no device capture is started or requested.
        </AlertPanel>
      ) : (
        <>
          {!isAdmin && (
            <AlertPanel tone="info" icon={ShieldAlert} title="Read-only view" role="note" testid="eai-capture-admin-note">
              Admin role required to start or stop acoustic capture.
            </AlertPanel>
          )}

          {(statusPoll.error || capStatus?.available === false || !hasStatusApi) && (
            <p className="eai-fine" data-testid="eai-capture-unavailable">
              {capStatus?.reason || 'Capture status is currently unavailable from the backend.'}
            </p>
          )}

          <div className="eai-cap-controls">
            <label className="eai-cap-field">
              <span>Windows (1–120)</span>
              <input
                type="number"
                className="tq-input"
                min={1}
                max={120}
                value={windows}
                onChange={(e) => setWindows(e.target.value)}
                onBlur={() => setWindows((v) => clampInt(v, 1, 120, 30))}
                disabled={!isAdmin || busy || isActive}
                data-testid="eai-capture-windows"
              />
            </label>
            <label className="eai-cap-field">
              <span>Sample every N (2–20)</span>
              <input
                type="number"
                className="tq-input"
                min={2}
                max={20}
                value={every}
                onChange={(e) => setEvery(e.target.value)}
                onBlur={() => setEvery((v) => clampInt(v, 2, 20, 2))}
                disabled={!isAdmin || busy || isActive}
                data-testid="eai-capture-every"
              />
            </label>
            <label className="eai-cap-field">
              <span>Capture ID (optional, ≤12 alphanumeric)</span>
              <input
                type="text"
                className="tq-input"
                maxLength={12}
                placeholder="e.g. bench01"
                value={captureId}
                onChange={(e) => setCaptureId(sanitizeCaptureId(e.target.value))}
                disabled={!isAdmin || busy || isActive}
                data-testid="eai-capture-id"
              />
            </label>
            <div className="eai-cap-actions">
              <button
                type="button"
                className="tq-btn tq-primary tq-sm"
                disabled={!isAdmin || busy || isActive || !captureAvailable}
                onClick={onStart}
                data-testid="eai-capture-start"
              >
                <Mic size={13} aria-hidden="true" /> {busy && !isActive ? 'Starting…' : 'Start acoustic capture'}
              </button>
              <button
                type="button"
                className="tq-btn tq-sm"
                disabled={!isAdmin || busy || !isActive || !captureAvailable}
                onClick={onStop}
                data-testid="eai-capture-stop"
              >
                <Square size={12} aria-hidden="true" /> Stop capture
              </button>
            </div>
          </div>

          {feedback && (
            <AlertPanel tone={feedback.tone} title="Capture update" role="status" testid="eai-capture-feedback">
              {feedback.text}
            </AlertPanel>
          )}

          {capStatus && capStatus.available !== false && (
            <div className="eai-cap-status" data-testid="eai-capture-status">
              <Facts
                label="Capture status"
                rows={[
                  ['Capture state', capState],
                  capStatus.capture_id ? ['Capture ID', capStatus.capture_id] : null,
                  capStatus.requested?.windows ? ['Progress', `${int(capStatus.counters?.windows_ok ?? 0)} / ${int(capStatus.requested.windows)} windows`] : null,
                  (capStatus.counters?.crc_failed || capStatus.counters?.incomplete)
                    ? ['Integrity drops', `${int(capStatus.counters.crc_failed)} CRC · ${int(capStatus.counters.incomplete)} incomplete`]
                    : null,
                  capStatus.device_ack?.status ? ['Device acknowledgement', capStatus.device_ack.status] : null,
                  capStatus.why ? ['Detail', capStatus.why] : null,
                ]}
              />
            </div>
          )}
        </>
      )}

      <div className="eai-cap-sessions" data-testid="eai-capture-sessions">
        <h4 className="eai-h4">Saved capture sessions</h4>
        {sessionsState.loading && !sessions.length && <Empty loading>Loading capture sessions…</Empty>}
        {!sessionsState.loading && sessionsState.error && (
          <p className="eai-fine">Capture session history is unavailable.</p>
        )}
        {!sessionsState.loading && !sessionsState.error && !sessions.length && (
          <p className="eai-fine">No saved capture sessions yet.</p>
        )}
        {sessions.length > 0 && (
          <ul className="eai-cap-list">
            {sessions.slice(-8).reverse().map((s) => (
              <li key={s.session_id || `${s.experiment_id}-${s.captured_at}`}>
                <div>
                  <strong>{s.session_id || s.experiment_id || 'Capture session'}</strong>
                  <small>
                    {int(s.windows)} windows · {bytes(s.bytes)}
                    {s.operator ? ` · by ${s.operator}` : ''}
                  </small>
                </div>
                <Pill tone={s.qualification === 'verified_healthy' ? 'ok' : s.qualification === 'confirmed_fault' ? 'warn' : 'off'}>
                  {s.qualification || 'unverified'}
                </Pill>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  );
}
