import React from 'react';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { vi, describe, it, expect, afterEach } from 'vitest';
import { MotionPanel } from '../control/MotionPanel.jsx';
import { setToken } from '../access/token.js';
import { physHealth } from '../pages/physical/physical.jsx';

// Frontend behaviour only (mocked backend): the latched-trip notice and the authorised "Clear latched fault" command.
const now = Date.now() / 1000;
const snap = (over = {}) => ({ connection: 'CONNECTED', handshake: true, telemetry_fresh: true, last_rx_unix: now, drive: 'IDLE', values: {}, safety_state: 'OK', trip_reason: 'NONE', control_limits: { max_duty_pct: 70, max_rpm: 3000 }, ...over });
const stream = (s) => ({ snap: s, commands: [], unreachable: false, refresh: vi.fn() });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('latched protective trip', () => {
  it('is shown with its reason and sends RESET_ESTOP only when the operator presses Clear', async () => {
    setToken('t');
    const bodies = [];
    vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => { if (o.body) bodies.push(JSON.parse(o.body)); return { ok: true, status: 200, json: async () => ({ id: 1, state: 'SENT' }) }; }));
    render(<MotionPanel stream={stream(snap({ safety_state: 'EMERGENCY_STOP', trip_reason: 'OVERSPEED' }))} role="operator" />);
    expect(screen.getByTestId('latched-fault').textContent).toContain('OVERSPEED');
    expect(bodies).toEqual([]);                                                    // nothing is sent by merely showing it
    fireEvent.click(screen.getByTestId('btn-clear-fault'));
    await waitFor(() => expect(bodies).toEqual([{ action: 'RESET_ESTOP' }]));
  });
  it('is absent when no trip is latched, and offers no clear button to a viewer', () => {
    const { unmount } = render(<MotionPanel stream={stream(snap())} role="operator" />);
    expect(screen.queryByTestId('latched-fault')).toBeNull();
    unmount();
    render(<MotionPanel stream={stream(snap({ safety_state: 'EMERGENCY_STOP', trip_reason: 'OVERSPEED' }))} role="viewer" />);
    expect(screen.getByTestId('latched-fault')).toBeTruthy();
    expect(screen.queryByTestId('btn-clear-fault')).toBeNull();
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
