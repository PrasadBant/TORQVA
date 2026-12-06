import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MotionPanel } from '../control/MotionPanel.jsx';
import { api } from '../shared/api.js';
import { getOperatingMode, classifyOperatingSeverity } from '../telemetry/devicePresentation.js';

const snap = (extra = {}) => ({
  handshake: true, origin: 'physical_device', connection: 'CONNECTED', telemetry_fresh: true, drive: 'IDLE',
  values: { rpm: { valid: true, value: 0 } }, control_limits: { effective_pwm_limit_pct: 70 }, ...extra,
});
const stream = (s) => ({ snap: s, commands: [], refresh: vi.fn(), ws: 'open' });

describe('operating mode', () => {
  beforeEach(() => { vi.restoreAllMocks(); });

  it('defaults to REGULAR with full 0-100% PWM and 80/90/100 presets in direct mode', () => {
    render(<MotionPanel stream={stream(snap())} role="operator" />);
    expect(screen.getByTestId('mode-regular').getAttribute('aria-checked')).toBe('true');
    expect(screen.getByLabelText('Duty percent').getAttribute('max')).toBe('100');
    ['80%', '90%', '100%'].forEach((t) => expect(screen.getByText(t)).toBeTruthy());
    expect(screen.getByLabelText('Speed slider').getAttribute('max')).toBe('3000');
  });

  it('EXTENDED and REGULAR both allow 0-100% PWM and direct RPM commands', () => {
    render(<MotionPanel stream={stream(snap({ operating_mode: 'EXTENDED', control_limits: { effective_pwm_limit_pct: 100, pwm_capability_pct: 100 } }))} role="operator" />);
    expect(screen.getByLabelText('Duty percent').getAttribute('max')).toBe('100');
    ['80%', '90%', '100%'].forEach((t) => expect(screen.getByText(t)).toBeTruthy());
    expect(screen.getByTestId('opmode-note').textContent).toMatch(/0–100% PWM and direct RPM commands are enabled in all modes/);
    fireEvent.change(screen.getByLabelText('Duty percent'), { target: { value: '90' } });
    expect(screen.queryByTestId('pwm-limit-note')).toBeNull();
    expect(screen.getByLabelText('Speed slider').getAttribute('max')).toBe('3000');
  });

  it('selecting a mode sends only SET_OPMODE (no start/speed)', async () => {
    const spy = vi.spyOn(api, 'deviceCommand').mockResolvedValue({ id: 1, action: 'SET_OPMODE', state: 'EXECUTED' });
    render(<MotionPanel stream={stream(snap())} role="operator" />);
    fireEvent.click(screen.getByTestId('mode-extended'));
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    expect(spy).toHaveBeenCalledWith({ action: 'SET_OPMODE', mode: 'EXTENDED' });
    await waitFor(() => expect(screen.getByLabelText('Duty percent').getAttribute('max')).toBe('100'));
  });

  it('shows the rejection code when SET_OPMODE is rejected', async () => {
    vi.spyOn(api, 'deviceCommand').mockResolvedValue({ id: 2, action: 'SET_OPMODE', state: 'REJECTED', ack_reason: 'RPM_ABOVE_REGULAR', reasons: ['RPM_ABOVE_REGULAR'] });
    render(<MotionPanel stream={stream(snap({ operating_mode: 'EXTENDED' }))} role="operator" />);
    fireEvent.click(screen.getByTestId('mode-regular'));
    await waitFor(() => expect(screen.getByTestId('last-command').textContent).toMatch(/RPM_ABOVE_REGULAR/));
  });

  it('fallback classification is mode-aware and backend tier wins', () => {
    const hi = snap({ values: { rpm: { valid: true, value: 2700 } } });
    expect(classifyOperatingSeverity(hi).tier).toBe('CRITICAL');
    expect(classifyOperatingSeverity({ ...hi, operating_mode: 'EXTENDED' }).tier).toBe('CRITICAL');
    expect(classifyOperatingSeverity({ ...hi, operating_classification: { tier: 'NORMAL' } }).tier).toBe('NORMAL');
    expect(getOperatingMode({ operating_mode: { mode: 'EXTENDED' } }).extended).toBe(true);
    expect(getOperatingMode({ operating_mode: 'EXTENDED' }).effectiveLimitPct).toBe(100);
    expect(getOperatingMode({ operating_mode: 'REGULAR' }).effectiveLimitPct).toBe(100);
  });

  it('running speed bands: <1100 LOW, 1100-2000 NORMAL, >2000 CRITICAL; idle stays NORMAL', () => {
    const run = (rpm, extra = {}) => classifyOperatingSeverity(snap({ drive: 'OPEN_LOOP', values: { rpm: { valid: true, value: rpm } }, ...extra }));
    expect(run(900)).toMatchObject({ tier: 'WARNING', zone: 'LOW', zoneLabel: 'Low speed (<1100 rpm)' });
    expect(run(1500).tier).toBe('NORMAL');
    expect(run(2100).tier).toBe('CRITICAL');
    expect(classifyOperatingSeverity(snap({ drive: 'IDLE' }))).toMatchObject({ tier: 'NORMAL', zoneLabel: 'Idle' });
  });
});
