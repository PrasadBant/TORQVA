// Digital Twin replay controls: pick a recording, play / pause, seek, speed. ONE clock (`t`, seconds into the recording) drives every component of the scene:
// the page maps the recorded row at `t` through the same mapping the live data uses. Read-only: it only reads /recording/sessions and .../rows.
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Play, Pause, History, X } from 'lucide-react';
import { api } from './api.js';

const SPEEDS = [0.5, 1, 2, 5, 10];
const wantMode = (pageMode) => (m) => (pageMode === 'SIMULATION' ? /^SIMULATION$/i.test(m || '') : /^(PHYSICAL|HW)$/i.test(m || ''));

/** State and clock of one replay. `state` is null while the twin shows live data. */
export function useReplay() {
  const [state, setState] = useState(null);                          // { data, t, playing, speed, duration }
  const raf = useRef(0), last = useRef(0);
  const live = state?.playing;
  useEffect(() => {
    if (!live) return undefined;
    last.current = performance.now();
    const tick = (now) => {
      const dt = Math.min(0.25, (now - last.current) / 1000); last.current = now;
      setState((s) => {
        if (!s || !s.playing) return s;
        const t = Math.min(s.duration, s.t + dt * s.speed);
        return { ...s, t, playing: t < s.duration };
      });
      raf.current = requestAnimationFrame(tick);
    };
    raf.current = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf.current);
  }, [live]);
  return [state, setState];
}

export default function ReplayBar({ pageMode, state, setState }) {
  const [open, setOpen] = useState(false);
  const [list, setList] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open || list) return undefined;
    let dead = false;
    api.recordingSessions().then((r) => { if (!dead) setList((Array.isArray(r) ? r : []).filter((s) => wantMode(pageMode)(s.mode) && (s.sample_count || 0) > 0)); }).catch((e) => { if (!dead) setErr(e.message || 'Could not list recordings'); });
    return () => { dead = true; };
  }, [open, list, pageMode]);
  const load = useCallback(async (sid) => {
    if (!sid) { setState(null); return; }
    setBusy(true); setErr(null);
    try {
      const data = await api.recordingRows(sid, 600);
      const times = data.rows.map((r) => r[0]).filter((x) => Number.isFinite(x));
      const t0 = times.length ? times[0] : 0;
      setState({ data, t: t0, t0, playing: false, speed: 1, duration: times.length ? times[times.length - 1] : 0 });
    } catch (e) { setErr(e.message || 'Could not load the recording'); } finally { setBusy(false); }
  }, [setState]);
  const dur = state ? state.duration : 0;
  return (
    <section className="tq-tw-replay" aria-label="Historical replay" data-testid="twin-replay" data-active={state ? 'yes' : 'no'}>
      <div className="tq-tw-replay-row">
        <button type="button" className={`tq-btn tq-btn-sm${open || state ? ' is-on' : ''}`} aria-pressed={open || !!state} onClick={() => setOpen((o) => !o)} data-testid="twin-replay-toggle"><History size={14} aria-hidden="true" /><span className="tq-tw-long">Historical replay</span><span className="tq-tw-short">Replay</span></button>
        {!open && !state && <span className="tq-muted tq-tw-hint">Play a saved recording on the twin. Read-only: it never sends a command.</span>}
        {state && <><span className="tq-tw-replay-badge" data-testid="twin-replay-badge">HISTORICAL REPLAY</span><button type="button" className="tq-btn tq-btn-sm" onClick={() => { setState(null); }} data-testid="twin-replay-exit"><X size={14} aria-hidden="true" />Back to live</button></>}
      </div>
      {open && (
        <div className="tq-tw-replay-body">
          <label className="tq-tw-pick"><span className="tq-sr">Recording</span>
            <select value={state?.data?.session || ''} onChange={(e) => load(e.target.value)} disabled={busy || !list} data-testid="twin-replay-pick">
              <option value="">{!list ? 'Loading recordings…' : list.length ? 'Choose a recording…' : `No ${pageMode === 'SIMULATION' ? 'simulation' : 'physical'} recordings`}</option>
              {(list || []).map((s) => <option key={s.session_id || s.id} value={s.session_id || s.id}>{(s.session_id || s.id)} · {Math.round(s.duration_s || 0)} s · {s.sample_count} samples</option>)}
            </select>
          </label>
          {state && (
            <div className="tq-tw-replay-ctl">
              <button type="button" className="tq-btn tq-btn-sm" onClick={() => setState((s) => ({ ...s, playing: !s.playing, t: !s.playing && s.t >= s.duration ? s.t0 : s.t }))} aria-label={state.playing ? 'Pause' : 'Play'} data-testid="twin-replay-play">
                {state.playing ? <Pause size={14} aria-hidden="true" /> : <Play size={14} aria-hidden="true" />}{state.playing ? 'Pause' : 'Play'}
              </button>
              <input type="range" min={state.t0} max={Math.max(state.t0 + 0.001, dur)} step="0.1" value={state.t} onChange={(e) => setState((s) => ({ ...s, t: Number(e.target.value), playing: false }))} aria-label="Replay position" data-testid="twin-replay-seek" />
              <span className="tq-num tq-tw-replay-time" data-testid="twin-replay-time">{state.t.toFixed(1)} / {dur.toFixed(1)} s</span>
              <label className="tq-tw-replay-speed">Speed
                <select value={state.speed} onChange={(e) => setState((s) => ({ ...s, speed: Number(e.target.value) }))} data-testid="twin-replay-speed">{SPEEDS.map((x) => <option key={x} value={x}>{x}×</option>)}</select>
              </label>
            </div>
          )}
          {err && <p className="tq-tw-notice" role="alert">{err}</p>}
        </div>
      )}
    </section>
  );
}
