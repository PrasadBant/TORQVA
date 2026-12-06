// Corrective-action planning for Action Recommendations (page 5). Pure functions: no network, no React, no clock.
//
// What an action can do to the motor is decided here, from the live device snapshot at the moment of the decision, never from the page that
// was rendered a few seconds ago. The only command this module can produce is a body for the existing authenticated POST /device/commands:
// SET_SPEED (a reduction) or STOP. There is no second controller. A Simulation recommendation never produces a body at all.
//
// Why the gate is strict. Firmware SET_SPEED on an IDLE drive switches it to CLOSED_LOOP, so "reduce speed" on a stopped motor would START it.
// A closed-loop target above the measured speed raises the duty, so a "reduction" below the setpoint can still speed up a loaded motor that is
// running slower than the target. Both are refused here and the action stays a manual one, with the reason shown.

import { deviationOf, sustainedAtTarget } from '../../shared/targetReached.js';

/**
 * How far the motor may have moved from the speed a recommendation was made at before the recommendation is called out of date. It is the backend's saturation
 * tolerance (device_state._command_status_view) and is a DRIFT test only. It is not the "target reached" test, which is shared/targetReached.js.
 */
export const rpmTolerance = (target) => Math.max(40, 0.03 * Math.abs(Number(target) || 0));

/** Motion commands: a later one of these means an earlier request no longer describes what the motor was told to do. */
export const MOTION_ACTIONS = ['STOP', 'START', 'SET_SPEED', 'SET_PWM', 'SET_RAMP'];

const num = (v) => (v !== null && v !== undefined && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null);
const reading = (v) => (v && v.valid && !v.stale ? num(v.value) : null);
const dead = (st) => ['superseded', 'expired', 'rejected', 'dismissed', 'cancelled'].includes(String(st || '').toLowerCase());

/** What a recommendation proposes, in terms of motor behaviour. `null` kind = nothing the motor can be told (inspection, monitoring, restore link ...). */
export function proposalOf(rec) {
  if (!rec) return { kind: null };
  const cmdPrev = rec.command_preview;
  const cmdAct = String(cmdPrev?.action || '').toUpperCase();
  if (cmdAct === 'START') {
    return {
      kind: 'start',
      dutyPct: num(cmdPrev?.params?.duty_pct) ?? 25,
      simulation: rec.mode === 'SIMULATION',
    };
  }
  if (cmdAct === 'SET_PWM') {
    return {
      kind: 'pwm',
      dutyPct: num(cmdPrev?.params?.duty_pct),
      target: num(rec.proposed_condition?.rpm),
      basisDuty: num(rec.current_condition?.duty_pct),
      simulation: rec.mode === 'SIMULATION',
    };
  }
  if (cmdAct === 'SET_RAMP') {
    return {
      kind: 'ramp',
      rampUp: num(cmdPrev?.params?.ramp_up),
      rampDown: num(cmdPrev?.params?.ramp_down),
      simulation: rec.mode === 'SIMULATION',
    };
  }
  if (cmdAct === 'SET_SPEED') {
    const isTargetAdjust = rec.key === 'adjust_speed_target' || rec.proposed_action_type === 'adjust_speed_target';
    if (isTargetAdjust) {
      return {
        kind: 'speed',
        target: num(cmdPrev?.params?.rpm) ?? num(rec.proposed_condition?.rpm),
        basisRpm: num(rec.current_condition?.rpm),
        simulation: rec.mode === 'SIMULATION',
      };
    }
  }
  const sim = rec.simulation_action;
  if (sim && sim.action) return { kind: sim.action === 'STOP' ? 'stop' : 'reduce', target: num(sim.target_rpm), simulation: true };
  const key = String(rec.key || '');
  const change = rec.whatif_scenario?.hypothetical_operating_change || {};
  if (key.includes('stop_cool') || change.scenario_type === 'stop_cool' || cmdAct === 'STOP') return { kind: 'stop', target: 0 };
  if (key.includes('reduce_demand') || change.scenario_type === 'reduce_demand' || cmdAct === 'SET_SPEED') {
    return {
      kind: 'reduce',
      target: num(change.target_rpm) ?? num(cmdPrev?.params?.rpm),
      basisRpm: num(rec.whatif_scenario?.assumptions?.initial_rpm) ?? num(rec.current_condition?.rpm),
    };
  }
  return { kind: null };
}

/** The live state of the drive as the device last reported it. Missing values stay null: nothing is defaulted to zero. */
export function liveDrive(snap, commandStatus = snap?.command_status) {
  const connected = !!snap && snap.connection && !['DISCONNECTED', 'ERROR', 'CONNECTING'].includes(snap.connection) && snap.origin !== 'none';
  const values = snap?.values || {};
  const cs = commandStatus || {};
  return {
    connected: !!connected,
    fresh: !!(connected && snap.telemetry_fresh),
    drive: snap?.drive || cs.control_mode || null,                 // IDLE | CLOSED_LOOP | OPEN_LOOP
    tripped: snap?.safety_state === 'EMERGENCY_STOP',
    setpoint: reading(values.setpoint) ?? num(cs.requested_rpm),
    rpm: reading(values.rpm),
    rpmFeedback: cs.rpm_feedback_available !== undefined ? !!cs.rpm_feedback_available : reading(values.rpm) !== null,
    feedbackLimitation: cs.feedback_limitation || null,
  };
}

/**
 * Preview and gate of one recommendation against the live drive.
 * @returns {{kind, executable, simulation, blockers, preview, body, stale}}
 *   kind: 'reduce' | 'stop' | 'manual' (nothing for the motor) ; executable: may be sent through /device/commands now ; blockers: why not (codes + text).
 */
export function planAction({ mode = 'PHYSICAL', rec, snap, role, canControl = true, overrides = null, limits = null }) {
  const p0 = proposalOf(rec);
  const ov = overrides || {};
  const p = {
    ...p0,
    target: (p0.kind === 'reduce' || p0.kind === 'speed') && num(ov.targetRpm) !== null ? num(ov.targetRpm) : p0.target,
    dutyPct: (p0.kind === 'pwm' || p0.kind === 'start') && num(ov.dutyPct) !== null ? num(ov.dutyPct) : p0.dutyPct,
    rampUp: p0.kind === 'ramp' && num(ov.rampUp) !== null ? num(ov.rampUp) : p0.rampUp,
    rampDown: p0.kind === 'ramp' && num(ov.rampDown) !== null ? num(ov.rampDown) : p0.rampDown,
  };
  const rpmMin = num(limits?.rpm_min) ?? 300;
  const rpmMax = num(limits?.rpm_max) ?? 3000;
  const dutyMin = num(limits?.duty_min) ?? 5;
  const dutyMax = num(limits?.duty_max) ?? 95;
  const rampMin = num(limits?.ramp_min) ?? 20;
  const rampMax = num(limits?.ramp_max) ?? 500;
  const live = liveDrive(snap);
  const preview = {
    currentRpm: live.rpm, setpoint: live.setpoint, target: p.target ?? null,
    dutyPct: p.dutyPct ?? null, rampUp: p.rampUp ?? null, rampDown: p.rampDown ?? null,
    controlMode: live.drive,
    commandType: (p.kind === 'reduce' || p.kind === 'speed') ? 'SET_SPEED' : p.kind === 'stop' ? 'STOP' : p.kind === 'pwm' ? 'SET_PWM' : p.kind === 'ramp' ? 'SET_RAMP' : p.kind === 'start' ? 'START' : null,
    delta: (p.kind === 'reduce' || p.kind === 'speed') && live.setpoint !== null && p.target !== null ? p.target - live.setpoint : null,
    note: null,
  };
  const out = { kind: p.kind || 'manual', executable: false, simulation: mode !== 'PHYSICAL', blockers: [], preview, body: null, stale: false };
  const block = (code, text) => out.blockers.push({ code, text });

  if (mode !== 'PHYSICAL') {                                   // physical and simulation are strictly separate: a simulation action never produces a /device/commands body
    preview.currentRpm = null; preview.setpoint = null; preview.controlMode = null; preview.delta = null;   // the snapshot is the physical device's: never shown for a simulation
    block('SIMULATION', 'This is a simulation. Nothing here is sent to the physical motor; applying it dispatches to the isolated software simulator.');
    return out;
  }
  if (!p.kind) { block('NO_MOTOR_ACTION', 'This recommendation is a manual inspection or monitoring step. Carry it out and mark it performed.'); return out; }
  if (dead(rec?.status)) { out.stale = true; block('SUPERSEDED', 'This recommendation has been replaced. Refresh the recommendations.'); }
  if (!canControl) block('ROLE', 'Your role may not send motor commands. An operator can run this, or you can carry it out manually and record it.');

  if (p.kind === 'stop') {                                     // STOP is always the safe direction: it is allowed whenever the link is up, and "already stopped" is simply nothing to do
    if (!live.connected) block('OFFLINE', 'The device is not connected, so STOP cannot be sent. Use the physical stop.');
    else if (live.drive === 'IDLE') block('ALREADY_STOPPED', 'The motor is already stopped.');
    out.body = { action: 'STOP' };
    out.executable = out.blockers.length === 0;
    return out;
  }

  if (p.kind === 'pwm') {
    if (!(p.dutyPct !== null && p.dutyPct >= dutyMin && p.dutyPct <= dutyMax)) block('OUT_OF_LIMITS', `PWM duty must be between ${dutyMin}% and ${dutyMax}%.`);
    if (!live.connected) block('OFFLINE', 'The device is not connected. A command would not reach the motor.');
    else if (!live.fresh) block('STALE_TELEMETRY', 'Telemetry is not fresh. Wait for fresh readings before sending SET_PWM.');
    if (live.connected && live.drive === 'IDLE') block('STOPPED', 'The motor is stopped. Use Live Monitor to start the drive deliberately first.');
    if (live.drive === 'CLOSED_LOOP') preview.note = 'Sending SET_PWM switches the drive from closed-loop speed regulation to fixed PWM duty control.';
    out.body = p.dutyPct !== null ? { action: 'SET_PWM', duty_pct: p.dutyPct } : null;
    out.executable = out.blockers.length === 0 && !!out.body;
    return out;
  }

  if (p.kind === 'start') {
    if (!(p.dutyPct !== null && p.dutyPct >= dutyMin && p.dutyPct <= Math.min(dutyMax, 50))) block('OUT_OF_LIMITS', `Controlled start duty must be between ${dutyMin}% and ${Math.min(dutyMax, 50)}%.`);
    if (!live.connected) block('OFFLINE', 'The device is not connected. A command would not reach the motor.');
    else if (!live.fresh) block('STALE_TELEMETRY', 'Telemetry is not fresh. Wait for fresh readings before starting.');
    if (live.connected && live.drive !== 'IDLE') block('ALREADY_RUNNING', 'The motor drive is already active. Use SET_SPEED, SET_PWM, or STOP instead.');
    preview.note = 'START enables open-loop drive at low duty so Hall pulse and load behavior can be observed safely.';
    out.body = p.dutyPct !== null ? { action: 'START', duty_pct: p.dutyPct } : null;
    out.executable = out.blockers.length === 0 && !!out.body;
    return out;
  }

  if (p.kind === 'ramp') {
    if (!(p.rampUp !== null && p.rampUp >= rampMin && p.rampUp <= rampMax && p.rampDown !== null && p.rampDown >= rampMin && p.rampDown <= rampMax)) block('OUT_OF_LIMITS', `Ramp rates must be between ${rampMin} and ${rampMax}.`);
    if (!live.connected) block('OFFLINE', 'The device is not connected. A command would not reach the motor.');
    else if (!live.fresh) block('STALE_TELEMETRY', 'Telemetry is not fresh. Wait for fresh readings.');
    preview.note = 'SET_RAMP adjusts acceleration and deceleration ramp limits without changing the current setpoint directly.';
    out.body = (p.rampUp !== null && p.rampDown !== null) ? { action: 'SET_RAMP', ramp_up: p.rampUp, ramp_down: p.rampDown } : null;
    out.executable = out.blockers.length === 0 && !!out.body;
    return out;
  }

  // reduce or safe speed adjustment
  if (!(p.target !== null && p.target > 0)) block('NO_TARGET', 'The recommendation carries no valid target speed.');
  else if (p.target < rpmMin || p.target > rpmMax) block('OUT_OF_LIMITS', `Target speed must stay between ${rpmMin} and ${rpmMax} rpm.`);
  if (!live.connected) block('OFFLINE', 'The device is not connected. A command would not reach the motor.');
  else if (!live.fresh) block('STALE_TELEMETRY', 'Telemetry is not fresh, so the current speed is not known. Wait for fresh readings.');
  if (live.connected && live.drive === 'IDLE') block('STOPPED', 'The motor is stopped. Sending a speed target to a stopped drive would START it, so this is not offered. Start it deliberately from Live Monitor.');
  if (live.connected && live.fresh && live.drive !== 'IDLE') {
    if (live.rpm === null || !live.rpmFeedback) block('NO_FEEDBACK', live.feedbackLimitation || 'There is no valid speed feedback, so speed tracking cannot be confirmed.');
    else if (p.kind === 'reduce') {
      if (p.target !== null && p.target >= live.rpm - 1) block('NOT_A_REDUCTION', `The motor is measured at ${Math.round(live.rpm)} rpm, at or below the ${Math.round(p.target)} rpm target. Sending it would not slow the motor.`);
      if (live.drive === 'CLOSED_LOOP' && live.setpoint !== null && p.target !== null && p.target >= live.setpoint - 1) block('NOT_BELOW_SETPOINT', `The current setpoint is ${Math.round(live.setpoint)} rpm, already at or below the ${Math.round(p.target)} rpm target.`);
    }
    if (p.basisRpm !== null && live.rpm !== null && Math.abs(live.rpm - p.basisRpm) > rpmTolerance(p.basisRpm)) {
      out.stale = true;
      block('STALE_RECOMMENDATION', `The recommendation was made at ${Math.round(p.basisRpm)} rpm and the motor is now at ${Math.round(live.rpm)} rpm. Refresh the recommendations before acting.`);
    }
    if (live.drive === 'OPEN_LOOP') preview.note = 'The drive is in fixed-duty (open-loop) control. A speed target switches it to closed-loop speed control.';
  }
  out.body = p.target !== null ? { action: 'SET_SPEED', rpm: p.target } : null;
  out.executable = out.blockers.length === 0 && !!out.body;
  return out;
}

/**
 * Preview and execution gate for isolated SIMULATION corrective commands (POST /recommendations/interventions/apply-simulation).
 * Strictly isolated from physical DeviceBridge and never produces a /device/commands body.
 */
export function planSimulationAction({ rec, d, canControl = true, overrides = null, limits = null }) {
  const p0 = proposalOf(rec);
  const ov = overrides || {};
  const p = {
    ...p0,
    target: (p0.kind === 'reduce' || p0.kind === 'speed') && num(ov.targetRpm) !== null ? num(ov.targetRpm) : p0.target,
    dutyPct: (p0.kind === 'pwm' || p0.kind === 'start') && num(ov.dutyPct) !== null ? num(ov.dutyPct) : p0.dutyPct,
    rampUp: p0.kind === 'ramp' && num(ov.rampUp) !== null ? num(ov.rampUp) : p0.rampUp,
    rampDown: p0.kind === 'ramp' && num(ov.rampDown) !== null ? num(ov.rampDown) : p0.rampDown,
  };
  const rpmMin = num(limits?.rpm_min) ?? 300;
  const rpmMax = num(limits?.rpm_max) ?? 3000;
  const simStatus = d?.status || {};
  const win = simStatus?.last_window || {};
  const dev = simStatus?.device || {};
  const currentRpm = num(win.rpm) ?? num(rec?.current_condition?.rpm);
  const setpoint = num(dev.setpoint_rpm) ?? num(rec?.current_condition?.setpoint_rpm);
  const currentDuty = num(win.duty) ?? num(rec?.current_condition?.duty_pct);
  const cmdType = p.kind === 'stop' ? 'STOP' : (p.kind === 'reduce' || p.kind === 'speed') ? 'SET_SPEED' : p.kind === 'pwm' ? 'SET_PWM' : p.kind === 'ramp' ? 'SET_RAMP' : p.kind === 'start' ? 'START' : null;
  const preview = {
    currentRpm,
    setpoint,
    currentDuty,
    target: p.target ?? null,
    dutyPct: p.dutyPct ?? null,
    rampUp: p.rampUp ?? null,
    rampDown: p.rampDown ?? null,
    controlMode: 'SIMULATION',
    commandType: cmdType,
    delta: (p.kind === 'reduce' || p.kind === 'speed') && currentRpm !== null && p.target !== null ? p.target - currentRpm : null,
    note: 'Runs strictly inside the isolated software simulator; never touches physical hardware.',
  };
  const out = { kind: p.kind || 'manual', executable: false, simulation: true, blockers: [], preview, simBody: null, stale: false };
  const block = (code, text) => out.blockers.push({ code, text });
  if (!p.kind) { block('NO_MOTOR_ACTION', 'Manual inspection or monitoring option; mark performed when completed.'); return out; }
  if (dead(rec?.status)) { out.stale = true; block('SUPERSEDED', 'This recommendation has been replaced. Generate fresh recommendations first.'); }
  if (!canControl) block('ROLE', 'Operator or admin role required to run simulator commands.');
  const simRunning = simStatus.t !== undefined && simStatus.t !== null;
  if (!simRunning && simStatus.running === false) {
    block('NO_SIMULATION', 'Start or step a simulation run before applying simulator commands.');
  }
  const params = {};
  if (p.kind === 'reduce' || p.kind === 'speed') {
    if (!(p.target !== null && p.target >= rpmMin && p.target <= rpmMax)) block('OUT_OF_LIMITS', `Target speed must stay between ${rpmMin} and ${rpmMax} rpm.`);
    else params.rpm = p.target;
  } else if (p.kind === 'pwm' || p.kind === 'start') {
    if (!(p.dutyPct !== null && p.dutyPct >= 5 && p.dutyPct <= 100)) block('OUT_OF_LIMITS', 'Duty must be between 5% and 100%.');
    else params.duty_pct = p.dutyPct;
  } else if (p.kind === 'ramp') {
    if (!(p.rampUp >= 20 && p.rampUp <= 500 && p.rampDown >= 20 && p.rampDown <= 500)) block('OUT_OF_LIMITS', 'Ramp rates must be between 20 and 500.');
    else { params.ramp_up = p.rampUp; params.ramp_down = p.rampDown; }
  }
  out.simBody = cmdType ? { action: cmdType, params } : null;
  out.executable = out.blockers.length === 0 && !!out.simBody;
  return out;
}

/** The intervention category a recommendation's manual record belongs under (the recommendation's own categories are a different vocabulary). */
export function interventionCategoryFor(rec) {
  const t = String(rec?.proposed_action_type || '');
  if (t === 'cooling_inspection') return 'cooling_maintenance';
  if (t === 'mechanical_inspection') return 'mechanical_inspection';
  if (t === 'electrical_inspection') return 'electrical_inspection';
  if (t === 'sensor_inspection') return 'sensor_maintenance';
  if (proposalOf(rec).kind) return 'manual_operating_adjustment';
  return 'operator_inspection';
}

export const PROGRESS = {
  requested: { label: 'Requested', tone: 'wait', text: 'The request was made; the backend has not answered yet.' },
  sent: { label: 'Sent', tone: 'wait', text: 'The command was written to the device link. The device has not acknowledged it.' },
  acknowledged: { label: 'Acknowledged', tone: 'info', text: 'The device accepted the command. That is not yet a change in speed.' },
  executed: { label: 'Executed', tone: 'info', text: 'The device reports it applied the command. The measured speed is what shows the effect.' },
  adjusting: { label: 'Adjusting', tone: 'info', text: 'The motor is moving toward the target, or has not yet stayed within the band around it.' },
  target_reached: { label: 'Target reached', tone: 'ok', text: 'The measured speed has stayed within the band around the target for the last few seconds. This does not mean the problem is fixed.' },
  failed: { label: 'Failed', tone: 'crit', text: 'The command was refused or could not be written. The motor was not changed by it.' },
  timed_out: { label: 'Timed out', tone: 'warn', text: 'The device did not acknowledge in time. The outcome is unknown and the command is never resent automatically.' },
  uncertain: { label: 'Execution uncertain', tone: 'warn', text: 'It is not known whether the command reached the motor. Check the measured speed and the command log. It is not resent.' },
  superseded: { label: 'Superseded', tone: 'off', text: 'A newer motor command replaced this one.' },
};

/**
 * Where a sent command stands, from the bridge's own record of it plus live telemetry. Acknowledgement is not execution and execution is not
 * reaching the target: "target reached" needs an acknowledged command, a setpoint equal to the target and a measured speed that has STAYED inside the band
 * (shared/targetReached.js: every fresh sample of the last 3 s). `history` = [{ t, rpm }] of fresh readings, oldest first; without it a speed can only be "adjusting".
 * `cmd` is the bridge record (control/commands.CommandRecord.public) or null when it is no longer in the log; `local` is what the page itself saw.
 * The result carries `deviation` (requested, measured, signed difference, band) whenever a measured speed is available, so the page can show the real numbers.
 */
export function progressOf({ cmd, commands = [], target, snap, local = null, history = null, nowMs = Date.now() }) {
  if (local === 'uncertain') return { key: 'uncertain', ...PROGRESS.uncertain };
  if (local === 'refused' && !cmd) return { key: 'failed', ...PROGRESS.failed };
  if (local === 'requested' && !cmd) return { key: 'requested', ...PROGRESS.requested };
  if (!cmd) return { key: 'uncertain', ...PROGRESS.uncertain, text: 'The command is no longer in the device command log, so its outcome cannot be shown. Check the measured speed. It is not resent.' };
  const st = String(cmd.state || '');
  const reason = (cmd.reasons && cmd.reasons[0]) || cmd.ack_reason || '';
  const withReason = (key) => ({ key, ...PROGRESS[key], reason: reason || undefined });
  if (st === 'REJECTED' || st === 'FAILED') return withReason('failed');
  if (st === 'TIMED_OUT') return withReason('timed_out');
  if (st === 'UNKNOWN_OUTCOME') return withReason('uncertain');
  const newer = (commands || []).some((c) => Number(c.id) > Number(cmd.id) && MOTION_ACTIONS.includes(String(c.action)) && !['REJECTED', 'FAILED'].includes(String(c.state)));
  if (newer) return withReason('superseded');
  if (st === 'REQUESTED' || st === 'AUTHORIZED') return withReason('requested');
  if (st === 'SENT') return withReason('sent');
  if (st === 'ACKNOWLEDGED' || st === 'EXECUTED') {
    const live = liveDrive(snap);
    const base = st === 'ACKNOWLEDGED' ? 'acknowledged' : 'executed';
    if (cmd.action === 'STOP') return live.connected && live.fresh && live.drive === 'IDLE' ? { key: 'target_reached', ...PROGRESS.target_reached, label: 'Stopped', text: 'The drive reports IDLE (stopped). This does not mean the problem is fixed.' } : withReason(base);
    if (cmd.action === 'SET_RAMP') return st === 'EXECUTED' ? { key: 'executed', ...PROGRESS.executed, text: 'The device reports the ramp rates were applied for future transitions.' } : withReason(base);
    if (cmd.action === 'SET_PWM') {
      const targetDuty = num(cmd.params?.duty_pct);
      const curDuty = reading(snap?.values?.duty);
      if (st === 'EXECUTED' && live.fresh && targetDuty !== null && curDuty !== null && Math.abs(curDuty - targetDuty) <= 3.0) {
        return { key: 'target_reached', ...PROGRESS.target_reached, label: 'Duty reached', text: `Measured PWM duty (${Math.round(curDuty)}%) matches requested ${Math.round(targetDuty)}%. This does not mean the fault is repaired.` };
      }
      return withReason(base);
    }
    if (live.fresh && live.rpm !== null && live.rpmFeedback && target !== null && target !== undefined) {
      const setpointOk = live.setpoint !== null && Math.abs(live.setpoint - target) <= 1;
      const deviation = deviationOf(Number(target), live.rpm);
      const withDev = (key) => ({ ...withReason(key), deviation });
      if (setpointOk && deviation?.within && sustainedAtTarget(history, Number(target), nowMs).sustained) return withDev('target_reached');
      if (setpointOk && st === 'EXECUTED') return withDev('adjusting');
      return withDev(base);
    }
    return withReason(base);
  }
  return withReason('uncertain');
}
