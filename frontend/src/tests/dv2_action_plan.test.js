// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { planAction, progressOf, proposalOf, rpmTolerance } from '../pages/interventions/actionPlan.js';

const reduceRec = (target = 1000, basis = 1480, extra = {}) => ({
  key: 'hypothetical_reduce_demand', status: 'active',
  whatif_scenario: { hypothetical_operating_change: { scenario_type: 'reduce_demand', target_rpm: target }, assumptions: { initial_rpm: basis } }, ...extra,
});
const stopRec = () => ({ key: 'hypothetical_stop_cool', status: 'active', whatif_scenario: { hypothetical_operating_change: { scenario_type: 'stop_cool', target_rpm: 0 } } });

const v = (value) => ({ value, valid: true, stale: false });
const snap = ({ drive = 'CLOSED_LOOP', rpm = 1480, setpoint = 1480, fresh = true, connection = 'CONNECTED', feedback = true, safety = 'OK', cs = {} } = {}) => ({
  connection, origin: 'physical_device', handshake: true, telemetry_fresh: fresh, drive, safety_state: safety,
  values: { rpm: feedback ? v(rpm) : { value: null, valid: false }, setpoint: v(setpoint) },
  command_status: { rpm_feedback_available: feedback, requested_rpm: setpoint, control_mode: drive, ...cs },
});

describe('Page 5 action plan', () => {
  it('Scenario C: a selected 1,480 to 1,000 rpm reduction is executable and previews exactly what will be sent', () => {
    const p = planAction({ rec: reduceRec(), snap: snap() });
    expect(p.executable).toBe(true);
    expect(p.blockers).toEqual([]);
    expect(p.body).toEqual({ action: 'SET_SPEED', rpm: 1000 });
    expect(p.preview).toMatchObject({ currentRpm: 1480, setpoint: 1480, target: 1000, commandType: 'SET_SPEED', controlMode: 'CLOSED_LOOP', delta: -480 });
  });

  it('Scenario F: a stopped drive is never offered a speed target, because that would start it', () => {
    const p = planAction({ rec: reduceRec(), snap: snap({ drive: 'IDLE', rpm: 0, setpoint: 0 }) });
    expect(p.executable).toBe(false);
    expect(p.blockers.map((b) => b.code)).toContain('STOPPED');
    expect(p.blockers.find((b) => b.code === 'STOPPED').text).toMatch(/START/);
  });

  it('Scenario G: a recommendation made at another speed is stale and asks for a refresh', () => {
    const p = planAction({ rec: reduceRec(1000, 1900), snap: snap({ rpm: 1480, setpoint: 1480 }) });
    expect(p.executable).toBe(false);
    expect(p.stale).toBe(true);
    expect(p.blockers.map((b) => b.code)).toContain('STALE_RECOMMENDATION');
  });

  it('a superseded recommendation is blocked and stale', () => {
    const p = planAction({ rec: reduceRec(1000, 1480, { status: 'superseded' }), snap: snap() });
    expect(p.executable).toBe(false);
    expect(p.blockers[0].code).toBe('SUPERSEDED');
  });

  it('Scenario H: an offline or stale-telemetry device blocks a reduction', () => {
    expect(planAction({ rec: reduceRec(), snap: snap({ connection: 'DISCONNECTED' }) }).blockers.map((b) => b.code)).toContain('OFFLINE');
    expect(planAction({ rec: reduceRec(), snap: snap({ fresh: false }) }).blockers.map((b) => b.code)).toContain('STALE_TELEMETRY');
    expect(planAction({ rec: reduceRec(), snap: null }).executable).toBe(false);
  });

  it('a reduction that would speed the motor up is refused: measured below target, or setpoint already at or below it', () => {
    const slow = planAction({ rec: reduceRec(1000, 900), snap: snap({ rpm: 900, setpoint: 1480 }) });
    expect(slow.executable).toBe(false);
    expect(slow.blockers.map((b) => b.code)).toContain('NOT_A_REDUCTION');
    const low = planAction({ rec: reduceRec(1000, 900), snap: snap({ rpm: 1100, setpoint: 900 }) });
    expect(low.blockers.map((b) => b.code)).toContain('NOT_BELOW_SETPOINT');
  });

  it('without valid speed feedback a reduction is not offered', () => {
    const p = planAction({ rec: reduceRec(), snap: snap({ feedback: false, cs: { feedback_limitation: 'Waiting for Hall RPM feedback' } }) });
    expect(p.executable).toBe(false);
    expect(p.blockers.map((b) => b.code)).toContain('NO_FEEDBACK');
  });

  it('a latched protective trip does not block direct commands', () => {
    const p = planAction({ rec: reduceRec(), snap: snap({ safety: 'EMERGENCY_STOP' }) });
    expect(p.executable).toBe(true);
    expect(p.blockers).toEqual([]);
  });

  it('a role that cannot control gets the manual path with the reason, and STOP stays a command for everyone it is offered to', () => {
    const p = planAction({ rec: reduceRec(), snap: snap(), canControl: false });
    expect(p.executable).toBe(false);
    expect(p.blockers.map((b) => b.code)).toEqual(['ROLE']);
    const s = planAction({ rec: stopRec(), snap: snap(), canControl: true });
    expect(s.executable).toBe(true);
    expect(s.body).toEqual({ action: 'STOP' });
  });

  it('STOP is nothing to do on an already stopped drive and unavailable offline', () => {
    expect(planAction({ rec: stopRec(), snap: snap({ drive: 'IDLE', rpm: 0, setpoint: 0 }) }).blockers.map((b) => b.code)).toEqual(['ALREADY_STOPPED']);
    expect(planAction({ rec: stopRec(), snap: snap({ connection: 'DISCONNECTED' }) }).blockers.map((b) => b.code)).toContain('OFFLINE');
  });

  it('open-loop drive: allowed when it is a real reduction, and the preview says what the command does', () => {
    const p = planAction({ rec: reduceRec(1000, 1480), snap: snap({ drive: 'OPEN_LOOP', rpm: 1480, setpoint: 0 }) });
    expect(p.executable).toBe(true);
    expect(p.preview.note).toMatch(/closed-loop/i);
  });

  it('Scenario L: a simulation never produces a command body, whatever the recommendation says', () => {
    const sim = { ...reduceRec(), simulation_action: { action: 'REDUCE_SPEED', target_rpm: 1000 } };
    const p = planAction({ mode: 'SIMULATION', rec: sim, snap: snap() });
    expect(p.executable).toBe(false);
    expect(p.body).toBeNull();
    expect(p.blockers[0].code).toBe('SIMULATION');
    expect(planAction({ mode: 'SIMULATION', rec: stopRec(), snap: snap() }).body).toBeNull();
  });

  it('inspection and monitoring recommendations are manual, with no body', () => {
    const p = planAction({ rec: { key: 'inspect_cooling_thermal', proposed_action_type: 'cooling_inspection', status: 'active' }, snap: snap() });
    expect(p.kind).toBe('manual');
    expect(p.body).toBeNull();
    expect(proposalOf(null).kind).toBeNull();
  });

  it('the 40 rpm / 3 % figure is the backend saturation test: it is used for DRIFT of a recommendation only, never for "target reached"', () => {
    expect(rpmTolerance(1000)).toBe(40);
    expect(rpmTolerance(3000)).toBe(90);
  });
});

const NOW = 1_000_000;
const steady = (target, rpm) => [0, 1, 2, 3].map((i) => ({ t: NOW - (3 - i) * 900, rpm: rpm + (i % 2 ? -1 : 1) }));    // four fresh samples over 2.7 s

describe('Page 5 command progress', () => {
  const cmd = (state, extra = {}) => ({ id: 7, action: 'SET_SPEED', params: { rpm: 1000 }, state, reasons: [], ack_reason: '', ...extra });

  it('acknowledgement is not execution, and execution is not reaching the target', () => {
    expect(progressOf({ cmd: cmd('SENT'), target: 1000, snap: snap() }).key).toBe('sent');
    expect(progressOf({ cmd: cmd('ACKNOWLEDGED'), target: 1000, snap: snap({ rpm: 1400, setpoint: 1480 }) }).key).toBe('acknowledged');
    expect(progressOf({ cmd: cmd('EXECUTED'), target: 1000, snap: snap({ rpm: 1400, setpoint: 1000 }) }).key).toBe('adjusting');
    expect(progressOf({ cmd: cmd('EXECUTED'), target: 1000, snap: snap({ rpm: 1010, setpoint: 1000 }), history: steady(1000, 1010), nowMs: NOW }).key).toBe('target_reached');
  });

  // Changed on purpose: this used to assert that ONE reading 10 rpm off was "target reached" with no history at all. A single reading cannot show that a speed stayed.
  it('one reading inside the band is not enough: without a sustained history the motor is still adjusting', () => {
    const p = progressOf({ cmd: cmd('EXECUTED'), target: 1000, snap: snap({ rpm: 1005, setpoint: 1000 }), nowMs: NOW });
    expect(p.key).toBe('adjusting');
    expect(p.deviation).toMatchObject({ requested: 1000, measured: 1005, deltaRpm: 5, within: true });
  });

  it('1,036 rpm against a 1,000 rpm target is NOT reached, however long it is there: it is 36 rpm (3.6 %) off a +-20 rpm band', () => {
    const p = progressOf({ cmd: cmd('EXECUTED'), target: 1000, snap: snap({ rpm: 1036, setpoint: 1000 }), history: steady(1000, 1036), nowMs: NOW });
    expect(p.key).toBe('adjusting');
    expect(p.deviation).toMatchObject({ requested: 1000, measured: 1036, deltaRpm: 36, band: 20, within: false });
    expect(p.deviation.deltaPct).toBeCloseTo(3.6, 5);
  });

  it('a speed that is falling through the band is not reached until it has stayed: one old reading outside the band restarts the clock', () => {
    const hist = [{ t: NOW - 2800, rpm: 1060 }, { t: NOW - 1900, rpm: 1015 }, { t: NOW - 900, rpm: 1008 }, { t: NOW, rpm: 1004 }];
    expect(progressOf({ cmd: cmd('EXECUTED'), target: 1000, snap: snap({ rpm: 1004, setpoint: 1000 }), history: hist, nowMs: NOW }).key).toBe('adjusting');
    expect(progressOf({ cmd: cmd('EXECUTED'), target: 1000, snap: snap({ rpm: 1004, setpoint: 1000 }), history: hist, nowMs: NOW + 1200 }).key).toBe('adjusting');   // only 2 samples left in the window
    expect(progressOf({ cmd: cmd('EXECUTED'), target: 1000, snap: snap({ rpm: 1003, setpoint: 1000 }), history: [...hist.slice(1), { t: NOW + 1000, rpm: 1002 }, { t: NOW + 2000, rpm: 1001 }], nowMs: NOW + 2000 }).key).toBe('target_reached');
  });

  it('a stale or missing reading is never reached, and the deviation is not invented', () => {
    const p = progressOf({ cmd: cmd('EXECUTED'), target: 1000, snap: snap({ rpm: null, setpoint: 1000 }), history: steady(1000, 1000), nowMs: NOW });
    expect(p.key).toBe('executed');
    expect(p.deviation).toBeUndefined();
  });

  it('target reached needs the setpoint to equal the target: a measured speed that merely drifted there does not count', () => {
    expect(progressOf({ cmd: cmd('ACKNOWLEDGED'), target: 1000, snap: snap({ rpm: 1000, setpoint: 1480 }) }).key).toBe('acknowledged');
  });

  it('refusal, timeout and an unknown outcome are three different statuses and none is called executed', () => {
    expect(progressOf({ cmd: cmd('REJECTED', { reasons: ['RPM_OUT_OF_RANGE'] }), target: 1000, snap: snap() })).toMatchObject({ key: 'failed', reason: 'RPM_OUT_OF_RANGE' });
    expect(progressOf({ cmd: cmd('TIMED_OUT'), target: 1000, snap: snap() }).key).toBe('timed_out');
    expect(progressOf({ cmd: cmd('UNKNOWN_OUTCOME'), target: 1000, snap: snap() }).key).toBe('uncertain');
  });

  it('a newer motion command (including a STOP from the control panel) supersedes it; a refused newer one does not', () => {
    const list = [cmd('EXECUTED'), { id: 8, action: 'STOP', state: 'EXECUTED' }];
    expect(progressOf({ cmd: cmd('EXECUTED'), commands: list, target: 1000, snap: snap() }).key).toBe('superseded');
    expect(progressOf({ cmd: cmd('EXECUTED'), commands: [cmd('EXECUTED'), { id: 8, action: 'SET_SPEED', state: 'REJECTED' }], target: 1000, snap: snap({ rpm: 1400, setpoint: 1000 }) }).key).toBe('adjusting');
    expect(progressOf({ cmd: cmd('EXECUTED'), commands: [cmd('EXECUTED'), { id: 9, action: 'SET_OPMODE', state: 'EXECUTED' }], target: 1000, snap: snap({ rpm: 1400, setpoint: 1000 }) }).key).not.toBe('superseded');
  });

  it('a command that has left the log, or a request that may have reached the server, is uncertain and never "executed"', () => {
    expect(progressOf({ cmd: null, target: 1000, snap: snap() }).key).toBe('uncertain');
    expect(progressOf({ cmd: null, target: 1000, snap: snap(), local: 'uncertain' }).key).toBe('uncertain');
    expect(progressOf({ cmd: null, target: 1000, snap: snap(), local: 'requested' }).key).toBe('requested');
  });

  it('STOP is "Stopped" only when the drive reports IDLE', () => {
    const stop = { id: 3, action: 'STOP', state: 'ACKNOWLEDGED', params: {}, reasons: [] };
    expect(progressOf({ cmd: stop, target: 0, snap: snap({ drive: 'IDLE', rpm: 0, setpoint: 0 }) })).toMatchObject({ key: 'target_reached', label: 'Stopped' });
    expect(progressOf({ cmd: stop, target: 0, snap: snap() }).key).toBe('acknowledged');
  });

  it('editable overrides and safety limits apply cleanly to SET_SPEED / SET_PWM / SET_RAMP', () => {
    const speedRec = {
      recommendation_id: 'REC-SPD',
      key: 'adjust_speed_target',
      proposed_action_type: 'adjust_speed_target',
      command_preview: { action: 'SET_SPEED', params: { rpm: 1400 } },
      current_condition: { rpm: 1200 },
    };
    const okPlan = planAction({ mode: 'PHYSICAL', rec: speedRec, snap: snap({ rpm: 1200, setpoint: 1200 }), canControl: true, overrides: { targetRpm: 1600 }, limits: { rpm_min: 300, rpm_max: 2400 } });
    expect(okPlan.executable).toBe(true);
    expect(okPlan.body).toEqual({ action: 'SET_SPEED', rpm: 1600 });

    const outOfRange = planAction({ mode: 'PHYSICAL', rec: speedRec, snap: snap({ rpm: 1200, setpoint: 1200 }), canControl: true, overrides: { targetRpm: 3500 }, limits: { rpm_min: 300, rpm_max: 2400 } });
    expect(outOfRange.executable).toBe(false);
    expect(outOfRange.blockers.some((b) => b.code === 'OUT_OF_LIMITS')).toBe(true);
  });
});
