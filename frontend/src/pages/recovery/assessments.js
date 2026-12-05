// Recovery Verification: three independent assessments, kept apart on purpose.
//   A  Did the corrective action run, and did the motor reach the speed that was asked for?   (execution)
//   B  What did the sensors do between before and after?                                        (descriptive measurement comparison)
//   C  What does the recovery engine conclude?                                                 (the backend's own, authoritative classification)
// A good A and a good B never make a good C. When the operating conditions differ the engine returns NOT_COMPARABLE and this file does not
// soften that: it explains it, and it names what would settle it. Pure and data-free: every number comes from the backend's records.
import { OUTCOME_WORD } from './outcome.js';
import { targetBand, windowAtTarget } from '../../shared/targetReached.js';

const finite = (v) => typeof v === 'number' && Number.isFinite(v);
const minus = (s) => String(s).replace('-', '−');
const fixed = (v, d) => minus(Number(v).toFixed(d));
const pctText = (v) => `${v > 0 ? '+' : ''}${fixed(v, 1)}%`;

// The same band Page 5 uses for "target reached" (shared/targetReached.js): the controller's own regulation band, not the backend's looser saturation test.
export const reachedTolerance = (target) => targetBand(target);

/** The sentence and the verdict for a window: requested, measured (median), deviation, band, and whether the window itself was steady. */
function reachedLine(tgt, rpmRow, where) {
  const after = rpmRow?.after?.median; const before = rpmRow?.before?.median;
  const spread = rpmRow?.after?.iqr ?? rpmRow?.after?.std;
  const w = windowAtTarget(tgt, after, spread);
  const dev = `${w.deltaRpm > 0 ? '+' : w.deltaRpm < 0 ? '−' : ''}${Math.abs(Math.round(w.deltaRpm))} rpm${w.deltaPct !== null ? ` (${w.deltaPct > 0 ? '+' : w.deltaPct < 0 ? '−' : ''}${Math.abs(w.deltaPct).toFixed(1)} %)` : ''}`;
  const band = `±${w.band < 10 ? w.band.toFixed(1) : Math.round(w.band)} rpm`;
  const head = `Requested ${Math.round(tgt)} rpm${where}. Measured after the action (median of the observed window): ${Math.round(after)} rpm${finite(before) ? `, before: ${Math.round(before)} rpm` : ''}. Deviation ${dev}, judged against a band of ${band}.`;
  const verdict = w.reached ? 'Inside the band and steady: target reached.'
    : w.within ? `Inside the band, but the readings in the window were still moving (spread ${Math.round(spread)} rpm): target not confirmed as reached.`
      : 'Outside the band: target not reached in the observed window.';
  return { text: `${head} ${verdict}`, reached: w.reached, deviation: w };
}

const EXEC_WORDS = {
  PROPOSED: 'Requested, not yet sent to the drive',
  COMMAND_SENT: 'Sent to the drive, no acknowledgement yet',
  ACKNOWLEDGED: 'Acknowledged by the drive',
  EXECUTED: 'Executed',
  FAILED: 'Failed',
  EXECUTION_UNCONFIRMED: 'Outcome unconfirmed (timed out or unknown)',
  OPERATOR_REPORTED: 'Reported by the operator, not confirmed by the drive',
  PLANNED: 'Planned only, not carried out',
  CANCELLED: 'Cancelled',
};

/** A. The corrective action: whether it ran, and whether the speed that was asked for was measured afterwards. */
export function executionAssessment(intervention, baRows = []) {
  if (!intervention) {
    return { kind: 'none', tone: 'neutral', headline: 'No action recorded', lines: ['Choose and record an action first. Without one there is nothing to verify.'], reached: null };
  }
  const prov = intervention.execution_provenance;
  const state = intervention.execution_state;
  const lines = [];
  if (prov === 'DEVICE_COMMAND') {
    const act = intervention.command_action;
    const tgt = intervention.command_params?.rpm;
    lines.push(`${EXEC_WORDS[state] || 'State not reported'}${act ? `: ${act}${finite(tgt) ? ` to ${Math.round(tgt)} rpm` : ''}` : ''}.`);
    const ok = state === 'EXECUTED' || state === 'ACKNOWLEDGED';
    const rpm = (baRows || []).find((r) => r.signal === 'rpm');
    const after = rpm?.after?.median;
    let reached = null; let deviation = null;
    if (act === 'SET_SPEED' && finite(tgt)) {
      if (!ok) {
        lines.push('The requested speed is not confirmed, because the drive did not report that it ran the command.');
      } else if (!finite(after)) {
        lines.push('The speed after the action was not measured, so whether the target was reached is not known.');
      } else {
        const r = reachedLine(tgt, rpm, '');
        reached = r.reached; deviation = r.deviation;
        lines.push(r.text);
      }
    } else if (act === 'STOP') {
      if (!ok) lines.push('A stop is not confirmed, because the drive did not report that it ran the command.');
      else if (!finite(after)) lines.push('The speed after the action was not measured, so whether the motor stopped is not known.');
      else { reached = after <= 40; lines.push(`Measured speed after the action: ${Math.round(after)} rpm. ${reached ? 'The motor is stopped.' : 'The motor was still turning in the observed window.'}`); }
    }
    const tone = state === 'FAILED' ? 'crit' : (state === 'EXECUTION_UNCONFIRMED' || reached === false) ? 'warn' : reached === true ? 'ok' : 'info';
    return { kind: 'device', tone, headline: reached === true ? 'Executed, target reached' : reached === false ? 'Executed, target not reached' : (EXEC_WORDS[state] || 'Execution state unknown'), lines, reached, deviation, command: act, requestedRpm: finite(tgt) ? tgt : null, measuredRpm: finite(after) ? after : null };
  }
  if (prov === 'SIMULATED_EXECUTION') {
    const lines = ['This ran on the simulated motor. It says nothing about the physical motor.'];
    const act = intervention.command_action;
    const tgt = intervention.command_params?.rpm;
    const ok = state === 'EXECUTED' || state === 'ACKNOWLEDGED';
    const rpm = (baRows || []).find((r) => r.signal === 'rpm');
    const after = rpm?.after?.median;
    let reached = null; let deviation = null;
    if (['SET_SPEED', 'REDUCE_SPEED', 'MAINTAIN_SPEED'].includes(act) && finite(tgt)) {
      if (!ok) lines.unshift('The simulator did not report that it ran the command, so the requested speed is not confirmed.');
      else if (!finite(after)) lines.unshift(`Requested ${Math.round(tgt)} rpm in the simulation. The speed afterwards was not measured, so whether the target was reached is not known.`);
      else {
        const r = reachedLine(tgt, rpm, ' in the simulation');
        reached = r.reached; deviation = r.deviation;
        lines.unshift(r.text);
      }
    }
    const headline = reached === true ? 'Carried out in the simulation, target reached' : reached === false ? 'Carried out in the simulation, target not reached' : 'Carried out in the simulation';
    return { kind: 'simulated', tone: reached === false ? 'warn' : 'info', headline, lines, reached, deviation, command: act || null, requestedRpm: finite(tgt) ? tgt : null, measuredRpm: finite(after) ? after : null };
  }
  if (prov === 'OPERATOR_REPORTED' || state === 'OPERATOR_REPORTED') {
    return { kind: 'manual', tone: 'info', headline: 'Done by hand, reported by the operator', lines: ['The operator reports doing this. The drive did not run it, so no command, speed or target is confirmed.'], reached: null };
  }
  return { kind: 'planned', tone: 'neutral', headline: EXEC_WORDS[state] || 'Planned only', lines: ['The action is planned, not carried out. Nothing is verified yet.'], reached: null };
}

const SYMPTOM_ORDER = ['vib_rms', 'vib_o1', 'accel_variability', 'sound_dbfs', 'current', 'housing'];
const NOUN = { vib_rms: 'Vibration', vib_o1: 'Vibration at shaft frequency', accel_variability: 'Acceleration variability', sound_dbfs: 'Sound level', current: 'Current', housing: 'Housing temperature', rpm: 'Speed', voltage: 'Voltage', power: 'Power' };

/** B. What the sensors did, row by row. Descriptive only: a reduction here is a reduction in a reading, not a repaired fault. */
export function observedResponse(baRows = []) {
  const rows = [];
  for (const r of baRows || []) {
    const b = r.before?.median;
    const a = r.after?.median;
    if (!finite(a) || !finite(b)) continue;
    const delta = finite(r.abs_delta_median) ? r.abs_delta_median : a - b;
    const sig = r.practically_significant === true;
    const direction = !sig ? 'unchanged' : delta < 0 ? 'lower' : 'higher';
    const pct = !r.near_zero_denominator && finite(r.pct_delta_median) ? r.pct_delta_median : null;
    const d = r.signal === 'rpm' ? 0 : 2;
    rows.push({
      signal: r.signal, label: NOUN[r.signal] || r.label || r.signal, unit: r.unit || '',
      before: b, after: a, delta, pct, direction, practical: sig,
      text: `${NOUN[r.signal] || r.label || r.signal} ${direction === 'unchanged' ? 'did not change meaningfully' : direction === 'lower' ? 'decreased' : 'increased'} from ${fixed(b, d)} to ${fixed(a, d)}${r.unit ? ` ${r.unit}` : ''}${pct != null && direction !== 'unchanged' ? ` (${pctText(pct)})` : ''}.`,
    });
  }
  rows.sort((x, y) => {
    const ix = SYMPTOM_ORDER.indexOf(x.signal); const iy = SYMPTOM_ORDER.indexOf(y.signal);
    return (ix < 0 ? 99 : ix) - (iy < 0 ? 99 : iy);
  });
  const symptom = rows.find((r) => SYMPTOM_ORDER.includes(r.signal) && r.direction === 'lower') || null;
  const speed = rows.find((r) => r.signal === 'rpm') || null;
  return { rows, symptom, speed, any: rows.length > 0 };
}

const CLASS_REASON = {
  DIFFERENT_OPERATING_CONDITION: 'before and after were measured at different operating conditions',
  NOT_COMPARABLE: 'the before and after readings are not equivalent',
  MOTOR_STOPPED: 'the motor is stopped',
  INVALID_MEASUREMENT_WINDOW: 'the measurement window is not valid',
  INSUFFICIENT_OPERATING_CONTEXT: 'there is not enough operating context',
};

/**
 * C. The engine's own assessment, with the reading of A and B beside it. `verdict` and `comparability` are the backend's; nothing here raises them.
 * When the conditions differ it says so, and it never suggests raising the speed to obtain a comparable reading.
 */
export function engineeringAssessment({ verdict, comparability, observed, p7, hasAction = true }) {
  const word = OUTCOME_WORD[verdict] || String(verdict || 'Not assessed');
  const cls = comparability?.classification || null;
  const comparable = comparability?.comparable;
  const lines = [];
  let tone = 'neutral';
  let next = null;

  if (!hasAction) {
    lines.push('No action has been recorded, so there is nothing to compare.');
    return { word, classification: cls, tone, lines, next: 'Choose and record an action first.', learning: learningNote(p7, verdict), confirmed: false };
  }
  const notEquivalent = comparable === false || verdict === 'NOT_COMPARABLE' || (cls && CLASS_REASON[cls] && cls !== 'COMPARABLE_WITH_LIMITATIONS');
  if (notEquivalent) {
    tone = 'warn';
    const why = CLASS_REASON[cls] || CLASS_REASON.NOT_COMPARABLE;
    const sp = observed?.speed;
    const where = sp && sp.direction === 'lower' ? ' at the lower operating speed' : sp && sp.direction === 'higher' ? ' at the higher operating speed' : '';
    if (observed?.symptom) lines.push(`${observed.symptom.label} has decreased${where}. The underlying fault has not been confirmed resolved.`);
    else lines.push('No symptom reading has fallen in a way this page can report. The underlying fault has not been confirmed resolved.');
    lines.push(`Recovery cannot yet be confirmed, because ${why}. Readings taken under different conditions are not a fair comparison.`);
    next = 'Keep monitoring. Compare again when a validated healthy reference exists for the new operating condition. The speed is not raised just to get a comparable reading.';
  } else if (verdict === 'RECOVERED') {
    tone = 'ok';
    lines.push('The recovery engine classes this as recovered, on comparable readings that were sustained.');
  } else if (['NOT_RECOVERED', 'DETERIORATED', 'RECURRING'].includes(verdict)) {
    tone = 'crit';
    lines.push(`The recovery engine classes this as: ${word.toLowerCase()}. The sensor changes in B do not override that.`);
  } else if (['IMPROVED', 'PARTIAL_RECOVERY', 'EARLY_IMPROVEMENT', 'MONITORING'].includes(verdict)) {
    tone = 'info';
    lines.push(`The recovery engine classes this as: ${word.toLowerCase()}. It is not recovery until the improvement is sustained and confirmed.`);
  } else {
    lines.push(`The recovery engine classes this as: ${word.toLowerCase()}.`);
  }
  return { word, classification: cls, tone, lines, next, learning: learningNote(p7, verdict), confirmed: verdict === 'RECOVERED' && !notEquivalent };
}

function learningNote(p7, verdict) {
  if (p7 && p7.eligible_for_physical_model_training) return { eligible: true, text: 'Eligible for review as learning evidence. Nothing is promoted or retrained automatically.' };
  const why = Array.isArray(p7?.eligibility_reasons) && p7.eligibility_reasons.length ? p7.eligibility_reasons[0] : null;
  const base = verdict === 'RECOVERED' ? 'Not yet eligible as learning evidence.' : 'Not used as learning evidence.';
  return { eligible: false, text: `${base}${why ? ` ${why}` : ''}` };
}
