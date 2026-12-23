// A measurement's recent history for a trend chart, from the one source that is valid for the current mode.
//   PHYSICAL   -> GET /device/history (the bridge's own ring buffer; null points are gaps, never zeros)
//   SIMULATION -> the samples the app shell already polls (no extra request)
// Nothing is interpolated and no gap is filled. A signal the source does not know yields state 'unavailable', not an empty chart.
import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api.js';
import { visibleInterval } from '../visiblePoll.js';

const SIM_KEYS = new Set(['rpm', 'current', 'voltage', 'housing', 'vib_rms', 'power', 'setpoint', 'duty', 'ambient']);

export function simSeries(samples, signal) {
  if (!Array.isArray(samples) || !SIM_KEYS.has(signal)) return null;
  return samples.map((s) => [s?.t, Number.isFinite(s?.[signal]) ? s[signal] : null]).filter((p) => Number.isFinite(p[0]));
}

/** { data: [[t, v|null], ...], state: 'loading'|'ready'|'unavailable', timeKind } */
export function useSignalSeries({ mode, signal, d, seconds = 300, refreshMs = 5000 }) {
  const physical = mode === 'PHYSICAL';
  const [phys, setPhys] = useState({ signal: null, data: null, error: false });
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    if (!physical || !signal) return undefined;
    let cancelled = false;
    const load = () => api.deviceHistory(signal, seconds)
      .then((r) => { if (!cancelled && alive.current) setPhys({ signal, data: Array.isArray(r?.points) ? r.points : [], error: false }); })
      .catch(() => { if (!cancelled && alive.current) setPhys({ signal, data: null, error: true }); });
    load();
    const stopPoll = visibleInterval(load, refreshMs);
    return () => { cancelled = true; stopPoll(); };       // a newer signal never receives an older answer
  }, [physical, signal, seconds, refreshMs]);
  const samples = d?.telemetry?.samples;
  return useMemo(() => {
    if (!signal) return { data: [], state: 'unavailable', timeKind: physical ? 'unix' : 'sim' };
    if (physical) {
      if (phys.signal !== signal) return { data: [], state: phys.error ? 'unavailable' : 'loading', timeKind: 'unix' };
      if (phys.error || phys.data === null) return { data: [], state: 'unavailable', timeKind: 'unix' };
      return { data: phys.data, state: phys.data.some((p) => Number.isFinite(p?.[1])) ? 'ready' : 'unavailable', timeKind: 'unix' };
    }
    const data = simSeries(samples, signal);
    if (!data) return { data: [], state: 'unavailable', timeKind: 'sim' };
    return { data, state: data.some((p) => Number.isFinite(p[1])) ? 'ready' : 'unavailable', timeKind: 'sim' };
  }, [physical, signal, phys, samples]);
}
