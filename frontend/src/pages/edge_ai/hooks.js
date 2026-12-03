// Data hooks for the Edge AI page. Polling stops on unmount, never overlaps itself and pauses while the browser tab is hidden.
import { useEffect, useRef, useState } from 'react';

/** Poll `fn` every `ms` while `enabled`. Keeps the last good value when a poll fails (and reports the error so the page can say it is stale). */
export function usePoll(fn, { ms = 2000, enabled = true, deps = [] } = {}) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const fnRef = useRef(fn);
  fnRef.current = fn;
  useEffect(() => {
    if (!enabled) return undefined;
    let alive = true; let busy = false;
    setState((s) => (s.loading ? s : { ...s, loading: true }));
    const tick = async () => {
      if (busy || (typeof document !== 'undefined' && document.hidden)) return;
      busy = true;
      try {
        const data = await fnRef.current();
        if (alive) setState({ data, error: null, loading: false });
      } catch (error) {
        if (alive) setState((s) => ({ data: s.data, error, loading: false }));
      } finally { busy = false; }
    };
    tick();
    const id = setInterval(tick, ms);
    return () => { alive = false; clearInterval(id); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, ms, ...deps]);
  return state;
}

/** Load once (and again when `deps` change). `null` fn skips loading. */
export function useLoad(fn, deps = []) {
  const [state, setState] = useState({ data: null, error: null, loading: !!fn });
  useEffect(() => {
    if (!fn) { setState({ data: null, error: null, loading: false }); return undefined; }
    let alive = true;
    setState((s) => ({ data: s.data, error: null, loading: true }));
    fn().then((data) => { if (alive) setState({ data, error: null, loading: false }); })
      .catch((error) => { if (alive) setState({ data: null, error, loading: false }); });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return state;
}
