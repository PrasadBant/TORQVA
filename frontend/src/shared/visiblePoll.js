// A repeating read that pauses while the tab is hidden (nobody can see the answer) and runs once as soon as the tab is shown again.
export function visibleInterval(fn, ms) {
  const hidden = () => typeof document !== 'undefined' && document.hidden;
  const tick = () => { if (!hidden()) fn(); };
  const id = setInterval(tick, ms);
  if (typeof document !== 'undefined') document.addEventListener('visibilitychange', tick);
  return () => {
    clearInterval(id);
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', tick);
  };
}
