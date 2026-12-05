// "Has the motor reached the speed that was asked for?" One definition, used by Action Recommendations (page 5) and Recovery Verification (page 6).
//
// Why this is not the 40 rpm / 3 % figure it used to be. That figure is the backend's saturation test (device_state._command_status_view): "the error is large enough
// that a controller pinned at its duty limit is the likely reason". It says a speed is certainly NOT being reached; it is not a statement that a speed IS reached. At a
// 1,000 rpm target it called 1,036 rpm (3.6 %, falling toward the target) "reached", about nine times the controller's own regulation band.
//
// The band. The firmware (firmware/src/main.cpp, closed_loop) regulates with a proportional deadband of 0.4 % of the target, clamped to 3..12 rpm, and leaves it only
// after a further 50 % hysteresis; its own comment states the design steady-state error as +-1..2 % over 500..3000 rpm. The reached band is therefore the larger of
//   * 2 % of the target (the upper end of that stated accuracy), and
//   * the controller's exit threshold (deadband + 50 % hysteresis, 4.5..18 rpm).
// 1,000 rpm -> +-20 rpm; 1,480 rpm -> +-29.6 rpm; 3,000 rpm -> +-60 rpm; 100 rpm -> +-4.5 rpm.
// This is the DESIGN accuracy, not a measurement of this rig. The real steady-state scatter of the Hall speed (one pulse per revolution) is NOT VERIFIED and needs
// a bench run; if the rig scatters more than the band the page shows "Adjusting" with the real deviation, never a false "reached".
//
// Sustained. One reading inside the band is not "reached": a speed that is passing through the band while still falling (or oscillating) would qualify. The speed must
// stay inside the band for every fresh sample of the last 3 seconds, with at least 3 samples spanning at least 2 seconds. A stale reading is never used.
// The window follows the stream: on the live WebSocket (several frames a second) it is 3 s; when the page has fallen back to polling every 3 s it widens to the last
// three polls, so a steady speed can still be confirmed, a falling one still cannot, and the band itself never loosens.

export const TARGET_BAND = Object.freeze({
  fractionOfTarget: 0.02,
  deadbandFraction: 0.004, deadbandMinRpm: 3, deadbandMaxRpm: 12, hysteresisFraction: 0.5,
  sustainSeconds: 3, minSamples: 3, minSpanSeconds: 2,
});

const finite = (v) => typeof v === 'number' && Number.isFinite(v);

/** Half-width of the reached band, in rpm, for a target speed. */
export function targetBand(target) {
  const t = Math.abs(Number(target));
  if (!Number.isFinite(t)) return null;
  const B = TARGET_BAND;
  const deadband = Math.min(B.deadbandMaxRpm, Math.max(B.deadbandMinRpm, t * B.deadbandFraction));
  return Math.max(t * B.fractionOfTarget, deadband * (1 + B.hysteresisFraction));
}

/** Requested vs measured, as numbers the page can show. `deltaRpm` is measured minus requested (negative = below the request). */
export function deviationOf(requested, measured) {
  if (!finite(requested) || !finite(measured)) return null;
  const band = targetBand(requested);
  const deltaRpm = measured - requested;
  return {
    requested, measured, deltaRpm, deltaPct: requested !== 0 ? (deltaRpm / Math.abs(requested)) * 100 : null,
    band, within: Math.abs(deltaRpm) <= band,
  };
}

/**
 * Has the measured speed stayed inside the band? `samples` = [{ t: ms, rpm }] of FRESH readings only, oldest first; `nowMs` the current time.
 * Returns { sustained, n, spanS, reason }.
 */
export function sustainedAtTarget(samples, target, nowMs) {
  const B = TARGET_BAND;
  const band = targetBand(target);
  const all = (samples || []).filter((s) => finite(s?.t) && finite(s?.rpm));
  const gaps = all.slice(-7).map((s, i, a) => (i ? s.t - a[i - 1].t : null)).filter((g) => g !== null && g > 0).sort((x, y) => x - y);
  const gap = gaps.length ? gaps[Math.floor(gaps.length / 2)] : 0;                         // typical spacing of the fresh samples
  const windowMs = Math.max(B.sustainSeconds * 1000, 2.5 * gap);                          // room for three consecutive samples at the stream's own pace
  const recent = all.filter((s) => nowMs - s.t <= windowMs);
  const n = recent.length;
  const spanS = n > 1 ? (recent[n - 1].t - recent[0].t) / 1000 : 0;
  if (band === null) return { sustained: false, n, spanS, reason: 'no target' };
  if (n < B.minSamples || spanS < B.minSpanSeconds) return { sustained: false, n, spanS, reason: 'not enough fresh readings yet' };
  const out = recent.find((s) => Math.abs(s.rpm - target) > band);
  if (out) return { sustained: false, n, spanS, reason: `a reading in the last ${Math.round(windowMs / 100) / 10} s was outside the band` };
  return { sustained: true, n, spanS, reason: null };
}

/** For a window summarised by its median and spread (Recovery Verification has no sample stream): inside the band and not itself still moving. */
export function windowAtTarget(requested, median, spread) {
  const d = deviationOf(requested, median);
  if (!d) return null;
  const settled = !finite(spread) || spread <= d.band;
  return { ...d, settled, reached: d.within && settled };
}

const fmt = (v, digits = 0) => Number(v).toFixed(digits).replace('-', '−');
const sign = (v, digits = 0) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(digits)}`;

/** One sentence for the page: requested, measured, deviation and the band it is judged against. */
export function deviationText(d) {
  if (!d) return '';
  return `Requested ${fmt(d.requested)} rpm, measured ${fmt(d.measured)} rpm, deviation ${sign(d.deltaRpm)} rpm${d.deltaPct !== null ? ` (${sign(d.deltaPct, 1)} %)` : ''}; reached means within ±${fmt(d.band, d.band < 10 ? 1 : 0)} rpm and staying there.`;
}
