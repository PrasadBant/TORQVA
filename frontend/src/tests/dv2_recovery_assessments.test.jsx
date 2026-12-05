import React from 'react';
import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import RecoveryAssessments from '../pages/recovery/RecoveryAssessments.jsx';
import { engineeringAssessment, executionAssessment, observedResponse, reachedTolerance } from '../pages/recovery/assessments.js';

const stat = (median) => ({ median, n: 40 });
const rows = ({ vib = [0.86, 0.28], rpm = [1480, 1003], cur = [2.85, 1.3] } = {}) => [
  { signal: 'vib_rms', label: 'Vibration RMS', unit: 'g', before: stat(vib[0]), after: stat(vib[1]), abs_delta_median: +(vib[1] - vib[0]).toFixed(4), pct_delta_median: +(100 * (vib[1] - vib[0]) / vib[0]).toFixed(2), near_zero_denominator: false, practically_significant: true },
  { signal: 'rpm', label: 'Speed', unit: 'rpm', before: stat(rpm[0]), after: stat(rpm[1]), abs_delta_median: rpm[1] - rpm[0], pct_delta_median: +(100 * (rpm[1] - rpm[0]) / rpm[0]).toFixed(2), near_zero_denominator: false, practically_significant: true },
  { signal: 'current', label: 'Current', unit: 'A', before: stat(cur[0]), after: stat(cur[1]), abs_delta_median: +(cur[1] - cur[0]).toFixed(4), pct_delta_median: +(100 * (cur[1] - cur[0]) / cur[0]).toFixed(2), near_zero_denominator: false, practically_significant: true },
];
const cmd = (over = {}) => ({ intervention_id: 'INT-1', execution_provenance: 'DEVICE_COMMAND', execution_state: 'EXECUTED', command_action: 'SET_SPEED', command_params: { rpm: 1000 }, ...over });
const DIFFERENT = { classification: 'DIFFERENT_OPERATING_CONDITION', comparable: false };

describe('A. corrective action execution', () => {
  it('reports executed and target reached from the measured speed, within the tolerance', () => {
    const a = executionAssessment(cmd(), rows());
    expect(a.reached).toBe(true);
    expect(a.headline).toBe('Executed, target reached');
    expect(a.lines.join(' ')).toMatch(/Requested 1000 rpm.*1003 rpm.*target reached/);
    expect(a.lines.join(' ')).toMatch(/Deviation \+3 rpm \(\+0\.3 %\), judged against a band of ±20 rpm/);
    expect(reachedTolerance(1000)).toBe(20);      // 2 % of the target (the firmware's stated steady-state accuracy), above the controller's own 6 rpm exit band
    expect(reachedTolerance(2000)).toBe(40);
    expect(reachedTolerance(100)).toBe(4.5);      // at low speed the controller's exit band (3 rpm deadband + 50 % hysteresis) is the larger of the two
  });
  it('1,036 rpm against 1,000 rpm is not reached (3.6 %, outside the band) and the deviation is shown', () => {
    const a = executionAssessment(cmd(), rows({ rpm: [1480, 1036] }));
    expect(a.reached).toBe(false);
    expect(a.headline).toBe('Executed, target not reached');
    expect(a.lines.join(' ')).toMatch(/Deviation \+36 rpm \(\+3\.6 %\).*Outside the band/);
    expect(a.deviation).toMatchObject({ requested: 1000, measured: 1036, deltaRpm: 36, within: false });
  });
  it('a median inside the band is not enough when the window itself was still moving', () => {
    const moving = rows({ rpm: [1480, 1004] }); moving[1].after = { median: 1004, n: 40, iqr: 180 };      // a window that includes the slow-down
    const a = executionAssessment(cmd(), moving);
    expect(a.reached).toBe(false);
    expect(a.lines.join(' ')).toMatch(/still moving \(spread 180 rpm\): target not confirmed as reached/);
    const steady = rows({ rpm: [1480, 1004] }); steady[1].after = { median: 1004, n: 40, iqr: 3 };
    expect(executionAssessment(cmd(), steady).reached).toBe(true);
  });
  it('does not say reached when the measured speed is outside the tolerance', () => {
    const a = executionAssessment(cmd(), rows({ rpm: [1480, 1200] }));
    expect(a.reached).toBe(false);
    expect(a.headline).toBe('Executed, target not reached');
  });
  it('never claims the target when the drive did not report running the command', () => {
    for (const st of ['FAILED', 'EXECUTION_UNCONFIRMED', 'COMMAND_SENT', 'PROPOSED']) {
      const a = executionAssessment(cmd({ execution_state: st }), rows());
      expect(a.reached).toBe(null);
      expect(a.headline).not.toMatch(/reached/);
      expect(a.lines.join(' ')).toMatch(/not confirmed/);
    }
    expect(executionAssessment(cmd({ execution_state: 'FAILED' }), rows()).tone).toBe('crit');
  });
  it('says the speed was not measured instead of guessing', () => {
    const a = executionAssessment(cmd(), rows().filter((r) => r.signal !== 'rpm'));
    expect(a.reached).toBe(null);
    expect(a.lines.join(' ')).toMatch(/not measured/);
  });
  it('treats a stop by what was measured', () => {
    const stopped = executionAssessment(cmd({ command_action: 'STOP', command_params: {} }), rows({ rpm: [1480, 0] }));
    expect(stopped.reached).toBe(true);
    const still = executionAssessment(cmd({ command_action: 'STOP', command_params: {} }), rows({ rpm: [1480, 800] }));
    expect(still.reached).toBe(false);
  });
  it('a simulated speed command is compared with the measured speed, and stays labelled as simulated', () => {
    const sim = (over = {}) => ({ execution_provenance: 'SIMULATED_EXECUTION', execution_state: 'EXECUTED', command_action: 'REDUCE_SPEED', command_params: { rpm: 1036 }, ...over });
    const hit = executionAssessment(sim(), rows({ rpm: [1480, 1036] }));
    expect(hit.kind).toBe('simulated');
    expect(hit.reached).toBe(true);
    expect(hit.headline).toBe('Carried out in the simulation, target reached');
    expect(hit.lines.join(' ')).toMatch(/Requested 1036 rpm in the simulation.*target reached/);
    expect(hit.lines.join(' ')).toMatch(/nothing about the physical motor/);
    const miss = executionAssessment(sim(), rows({ rpm: [1480, 1300] }));
    expect(miss.reached).toBe(false);
    expect(miss.headline).toBe('Carried out in the simulation, target not reached');
    const notRun = executionAssessment(sim({ execution_state: 'FAILED' }), rows({ rpm: [1480, 1036] }));
    expect(notRun.reached).toBe(null);
    expect(notRun.lines.join(' ')).toMatch(/did not report that it ran the command/);
  });
  it('keeps manual, simulated and planned records apart from device commands', () => {
    expect(executionAssessment({ execution_provenance: 'OPERATOR_REPORTED', execution_state: 'OPERATOR_REPORTED' }, rows()).kind).toBe('manual');
    expect(executionAssessment({ execution_provenance: 'SIMULATED_EXECUTION', execution_state: 'EXECUTED' }, rows()).lines[0]).toMatch(/says nothing about the physical motor/);
    expect(executionAssessment({ execution_provenance: 'PLANNED', execution_state: 'PLANNED' }, rows()).kind).toBe('planned');
    expect(executionAssessment(null, rows()).kind).toBe('none');
  });
});

describe('B. observed sensor response', () => {
  it('reports the vibration change as a descriptive reduction of about 67.4%', () => {
    const o = observedResponse(rows());
    expect(o.symptom.signal).toBe('vib_rms');
    expect(o.symptom.text).toBe('Vibration decreased from 0.86 to 0.28 g (−67.4%).');
    expect(o.symptom.direction).toBe('lower');
    expect(o.speed.direction).toBe('lower');
  });
  it('does not call a change that is below the practical tolerance a change', () => {
    const r = rows(); r[0].practically_significant = false;
    // current also fell here, so it becomes the symptom; with it below tolerance too, there is none
    expect(observedResponse(r).symptom.signal).toBe('current');
    r[2].practically_significant = false;
    expect(observedResponse(r).symptom).toBe(null);
    expect(observedResponse(r).rows[0].direction).toBe('unchanged');
  });
  it('omits the percentage when the baseline is too small to divide by, and skips a side with no reading', () => {
    const r = rows(); r[0].near_zero_denominator = true; r[0].pct_delta_median = null;
    expect(observedResponse(r).rows[0].text).not.toMatch(/%/);
    r[2].after = null;
    expect(observedResponse(r).rows.find((x) => x.signal === 'current')).toBeUndefined();
    expect(observedResponse([]).any).toBe(false);
  });
});

describe('C. engineering recovery assessment', () => {
  it('keeps NOT_COMPARABLE and explains it, without confirming recovery or raising the speed', () => {
    const c = engineeringAssessment({ verdict: 'NOT_COMPARABLE', comparability: DIFFERENT, observed: observedResponse(rows()), p7: null });
    expect(c.word).toBe('Inconclusive: not comparable');
    expect(c.confirmed).toBe(false);
    expect(c.lines[0]).toBe('Vibration has decreased at the lower operating speed. The underlying fault has not been confirmed resolved.');
    expect(c.lines[1]).toMatch(/Recovery cannot yet be confirmed/);
    expect(c.next).toMatch(/Keep monitoring/);
    expect(c.next).toMatch(/validated healthy reference/);
    expect(c.next).toMatch(/not raised/);
    expect(c.learning.eligible).toBe(false);
    expect(c.learning.text).toMatch(/Not used as learning evidence/);
  });
  it('never turns a good sensor change into recovery when the engine says otherwise', () => {
    for (const v of ['NOT_RECOVERED', 'DETERIORATED', 'RECURRING']) {
      const c = engineeringAssessment({ verdict: v, comparability: { classification: 'COMPARABLE', comparable: true }, observed: observedResponse(rows()), p7: null });
      expect(c.confirmed).toBe(false);
      expect(c.tone).toBe('crit');
      expect(c.lines[0]).toMatch(/do not override/);
    }
    for (const v of ['IMPROVED', 'PARTIAL_RECOVERY', 'EARLY_IMPROVEMENT']) {
      const c = engineeringAssessment({ verdict: v, comparability: { classification: 'COMPARABLE', comparable: true }, observed: observedResponse(rows()), p7: null });
      expect(c.confirmed).toBe(false);
      expect(c.lines[0]).toMatch(/not recovery until/);
    }
  });
  it('confirms only for the backend RECOVERED on comparable readings', () => {
    const c = engineeringAssessment({ verdict: 'RECOVERED', comparability: { classification: 'COMPARABLE', comparable: true }, observed: observedResponse(rows({ rpm: [1480, 1480] })), p7: { eligible_for_physical_model_training: false, eligibility_reasons: ['Needs independent confirmation.'] } });
    expect(c.confirmed).toBe(true);
    expect(c.learning.text).toMatch(/Not yet eligible/);
    expect(c.learning.text).toMatch(/independent confirmation/);
  });
  it('says there is nothing to compare when no action is recorded', () => {
    const c = engineeringAssessment({ verdict: 'WAITING_FOR_INTERVENTION', comparability: null, observed: observedResponse([]), p7: null, hasAction: false });
    expect(c.lines[0]).toMatch(/nothing to compare/);
    expect(c.confirmed).toBe(false);
  });
});

describe('Recovery Verification shows the three assessments side by side', () => {
  it('scenario D: executed to the requested speed, vibration down 67.4%, recovery not confirmed', () => {
    render(<RecoveryAssessments intervention={cmd()} baRows={rows()} verdict="NOT_COMPARABLE" comparability={DIFFERENT} p7={null} />);
    expect(screen.getByTestId('rec6-a-exec')).toHaveTextContent('Executed, target reached');
    expect(screen.getByTestId('rec6-b-list')).toHaveTextContent('Vibration decreased from 0.86 to 0.28 g (−67.4%)');
    expect(screen.getByTestId('rec6-b-caveat')).toHaveTextContent(/not proof that the fault is repaired/);
    expect(screen.getByTestId('rec6-c-engine')).toHaveTextContent('Inconclusive: not comparable');
    expect(screen.getByTestId('rec6-c-line')).toHaveTextContent('The underlying fault has not been confirmed resolved.');
    expect(screen.getByTestId('rec6-c-learning')).toHaveTextContent(/Not used as learning evidence/);
    expect(screen.getByTestId('rec6-assessments').textContent).not.toMatch(/\bRecovered\b/);
  });
});
