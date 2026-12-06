import React from 'react';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { vi, describe, it, expect, afterEach } from 'vitest';
import { MotionPanel, reasonText } from '../control/MotionPanel.jsx';
import { setToken } from '../access/token.js';
import { physHealth } from '../pages/physical/physical.jsx';

// Frontend behaviour only (mocked backend): the latched-trip notice and the authorised "Clear latched fault" command.
const now = Date.now() / 1000;
const snap = (over = {}) => ({ connection: 'CONNECTED', handshake: true, telemetry_fresh: true, last_rx_unix: now, drive: 'IDLE', values: {}, safety_state: 'OK', trip_reason: 'NONE', control_limits: { max_duty_pct: 70, max_rpm: 3000 }, ...over });
const stream = (s) => ({ snap: s, commands: [], unreachable: false, refresh: vi.fn() });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('latched protective trip banner removed in direct mode', () => {
  it('never renders a latched-fault blocker or clear-fault button even when safety_state reports EMERGENCY_STOP', () => {
    setToken('t');
    render(<MotionPanel stream={stream(snap({ safety_state: 'EMERGENCY_STOP', trip_reason: 'OVERSPEED' }))} role="operator" />);
    expect(screen.queryByTestId('latched-fault')).toBeNull();
    expect(screen.queryByTestId('btn-clear-fault')).toBeNull();
  });
});

describe('refusal reason formatting', () => {
  const trip = {
    reason: 'RPM_LOSS', title: 'Speed feedback lost', what_happened: 'No recent Hall pulse for 3 s.', why: 'Hall signal, magnet or motor.',
    motor_condition: 'The motor is stopped (drive IDLE) and stays stopped.', evidence: ['The board has counted no Hall pulse since it started.'],
    other_causes: ['SENSOR_INVALID'], how_to_resolve: ['Check 3.3 V at the sensor.'], recovery: 'Fix the cause first. Neither restarts the motor.',
  };
  it('the Physical verdict still surfaces the telemetry headline when reported in snapshot', () => {
    const h = physHealth(snap({ handshake: true, origin: 'physical_device', firmware_mode: 'HW', sensor_status: { rpm: 'valid', current: 'valid', housing: 'valid' },
      safety_state: 'EMERGENCY_STOP', trip_reason: 'RPM_LOSS', protective_trip: trip }));
    expect(h.status).toBe('Critical');
    expect(h.why).toContain('Protective trip: Speed feedback lost (RPM_LOSS)');
    expect(h.why).not.toContain('No recent Hall pulse');
  });
  it('a refusal code is shown in words, never raw', () => {
    expect(reasonText('DUTY_OUT_OF_RANGE')).toMatch(/0–100%/);
    expect(reasonText('RPM_OUT_OF_RANGE')).toMatch(/non-negative/);
    expect(reasonText('SOME_NEW_CODE')).toBe('SOME_NEW_CODE');                       // an unknown code is passed through unchanged
  });
});

describe('motor condition verdict', () => {
  const live = (over = {}) => snap({ handshake: true, origin: 'physical_device', firmware_mode: 'HW', sensor_status: { rpm: 'valid', current: 'valid', housing: 'valid' }, ...over });
  it('is Normal only when no trip is latched and every operational sensor is valid', () => {
    expect(physHealth(live()).status).toBe('Normal');
  });
  it('is Critical while a protective trip is latched and names the reason', () => {
    const h = physHealth(live({ safety_state: 'EMERGENCY_STOP', trip_reason: 'OVERSPEED' }));
    expect(h.status).toBe('Critical');
    expect(h.why).toContain('OVERSPEED');
  });
  it('is Investigation Required when a sensor has no valid reading, never Normal', () => {
    const h = physHealth(live({ sensor_status: { rpm: 'invalid', current: 'valid', housing: 'valid' } }));
    expect(h.status).toBe('Investigation Required');
    expect(h.why).toMatch(/not zero/);
  });
});

describe('Section 6 MotionPanel closed-loop telemetry distinction', () => {
  it('distinguishes Control Mode, Target RPM, Actual Measured RPM, RPM Error, Actual PWM Duty, and Feedback Validity', () => {
    const s = snap({
      drive: 'CLOSED_LOOP',
      values: {
        setpoint: { value: 1500, valid: true, stale: false, origin: 'device_command_state' },
        rpm: { value: 1465, valid: true, stale: false, origin: 'device_measurement' },
        duty: { value: 24.6, valid: true, stale: false, origin: 'device_command_state' },
      },
      command_status: {
        control_mode: 'CLOSED_LOOP',
        requested_rpm: 1500,
        measured_rpm: 1465,
        rpm_error: 35,
        rpm_valid: true,
        rpm_feedback_available: true,
      },
    });
    const { rerender } = render(<MotionPanel stream={stream(s)} role="operator" />);
    expect(screen.getByTestId('ctrl-mode')).toHaveTextContent('CLOSED_LOOP');
    expect(screen.getByTestId('target-rpm')).toHaveTextContent('1500 rpm');
    expect(screen.getByTestId('actual-rpm')).toHaveTextContent('1465 rpm');
    expect(screen.getByTestId('rpm-error')).toHaveTextContent('+35 rpm');
    expect(screen.getByTestId('applied-pwm')).toHaveTextContent('24.6 %');
    expect(screen.getByTestId('rpm-validity-pill')).toHaveTextContent('VALID');

    rerender(<MotionPanel stream={stream(snap({
      drive: 'CLOSED_LOOP',
      values: {
        setpoint: { value: 1500, valid: true, stale: false, origin: 'device_command_state' },
        rpm: { value: null, valid: false, stale: false, origin: 'device_measurement' },
        duty: { value: 0, valid: true, stale: false, origin: 'device_command_state' },
      },
    }))} role="operator" />);
    expect(screen.getByTestId('rpm-validity-pill')).toHaveTextContent('INVALID');
    expect(screen.getByTestId('rpm-error')).toHaveTextContent('Unavailable');
  });

  it('displays explicit PWM saturation banner when target cannot be reached at max duty', () => {
    render(<MotionPanel stream={stream(snap({
      drive: 'CLOSED_LOOP',
      values: {
        setpoint: { value: 3000, valid: true, stale: false, origin: 'device_command_state' },
        rpm: { value: 2158, valid: true, stale: false, origin: 'device_measurement' },
        duty: { value: 70, valid: true, stale: false, origin: 'device_command_state' },
      },
      command_status: {
        control_mode: 'CLOSED_LOOP',
        requested_rpm: 3000,
        measured_rpm: 2158,
        rpm_error: 842,
        rpm_valid: true,
        rpm_feedback_available: true,
        pwm_saturated: true,
        max_duty_pct: 70,
        saturation_reason: 'Requested 3000 RPM cannot be reached: controller saturated at 70.0% max PWM (actual ~2158 RPM)',
      },
    }))} role="operator" />);
    expect(screen.getByTestId('pwm-sat-pill')).toHaveTextContent('SATURATED (70% cap)');
    expect(screen.getByTestId('pwm-saturation-warning')).toHaveTextContent('Requested 3000 RPM cannot be reached');
  });
});
