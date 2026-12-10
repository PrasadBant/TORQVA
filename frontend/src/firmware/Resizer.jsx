// Drag handle of the Code Editor panels (explorer width, output height). Pointer drag, keyboard (arrow keys, Shift for a bigger step, Home/End for the limits) and a
// double-click that restores the default. The size is clamped to [min, max] and kept in localStorage, so the layout survives a reload.
import React, { useCallback, useRef, useState } from 'react';

export const clampSize = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const readSize = (key, def, min, max) => {
  try { const raw = window.localStorage.getItem(key); const n = raw == null ? NaN : Number(raw); return Number.isFinite(n) && n > 0 ? clampSize(n, min, max) : def; } catch { return def; }
};

/** [size, setSize, reset]: an integer pixel size within [min, max]; the default is stored as "nothing stored". */
export function usePersistedSize(key, def, min, max) {
  const [size, setRaw] = useState(() => readSize(key, def, min, max));
  const set = useCallback((v) => {
    const n = clampSize(Math.round(Number(v) || def), min, max);
    setRaw(n);
    try { if (n === def) window.localStorage.removeItem(key); else window.localStorage.setItem(key, String(n)); } catch { /* storage unavailable: the size lasts for this page only */ }
  }, [key, def, min, max]);
  return [size, set, useCallback(() => set(def), [set, def])];
}

/**
 * `axis="x"`: a vertical bar that changes a WIDTH (Left/Right keys; `grow="right"` = dragging right makes the panel wider).
 * `axis="y"`: a horizontal bar that changes a HEIGHT (Up/Down keys; `grow="up"` = dragging up makes the panel taller, for a panel below the bar).
 */
export function Resizer({ axis = 'x', grow = axis === 'x' ? 'right' : 'up', value, min, max, def, onChange, label, testid, step = 16, className = '' }) {
  const drag = useRef(null);
  const sign = grow === 'right' || grow === 'down' ? 1 : -1;
  const vertical = axis === 'x';                                   // a vertical separator line resizes a width
  const onKeyDown = (e) => {
    const big = e.shiftKey ? 4 : 1;
    const more = vertical ? (grow === 'right' ? 'ArrowRight' : 'ArrowLeft') : (grow === 'up' ? 'ArrowUp' : 'ArrowDown');
    const less = vertical ? (grow === 'right' ? 'ArrowLeft' : 'ArrowRight') : (grow === 'up' ? 'ArrowDown' : 'ArrowUp');
    let next = null;
    if (e.key === more) next = value + step * big;
    else if (e.key === less) next = value - step * big;
    else if (e.key === 'Home') next = min;
    else if (e.key === 'End') next = max;
    else if (e.key === 'Enter' || e.key === 'Escape') next = e.key === 'Enter' ? def : null;
    if (next == null) return;
    e.preventDefault();
    onChange(clampSize(next, min, max));
  };
  const onPointerDown = (e) => {
    if (e.button != null && e.button !== 0) return;
    drag.current = { start: vertical ? e.clientX : e.clientY, size: value };
    try { e.currentTarget.setPointerCapture?.(e.pointerId); } catch { /* not capturable (synthetic event) */ }
    e.preventDefault();
  };
  const onPointerMove = (e) => {
    const d = drag.current;
    if (!d) return;
    const delta = ((vertical ? e.clientX : e.clientY) - d.start) * sign;
    onChange(clampSize(d.size + delta, min, max));
  };
  const end = (e) => { drag.current = null; try { e.currentTarget.releasePointerCapture?.(e.pointerId); } catch { /* already released */ } };
  return (
    <div role="separator" tabIndex={0} aria-orientation={vertical ? 'vertical' : 'horizontal'} aria-label={label} aria-valuenow={Math.round(value)} aria-valuemin={min} aria-valuemax={max}
      title={`${label}: drag, or use the arrow keys (Shift = larger steps, Home/End = limits). Double-click resets.`}
      className={`fw-resizer is-${vertical ? 'v' : 'h'} ${className}`} data-testid={testid}
      onKeyDown={onKeyDown} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={end} onPointerCancel={end} onDoubleClick={() => onChange(def)}>
      <span aria-hidden="true" />
    </div>);
}
