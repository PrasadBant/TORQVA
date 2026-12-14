import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MotionPanel } from '../control/MotionPanel.jsx';
import { PhysicalOverview } from '../pages/physical/physical.jsx';
import { api } from '../shared/api.js';

const stream = (s) => ({ snap: s, commands: [], refresh: vi.fn(), ws: 'open' });
const OFFLINE = { connection: 'DISCONNECTED', values: {} };
const ONLINE = { connection: 'CONNECTED', telemetry_fresh: true, drive: 'IDLE', values: {} };

afterEach(() => vi.restoreAllMocks());

describe('Direct Manual Control with no device', () => {
  it('keeps every send control enabled: direct manual control is never gated by the page, only the backend refuses an undeliverable command', () => {
    render(<MotionPanel stream={stream(OFFLINE)} role="operator" />);
    for (const name of ['100%', '600']) expect(screen.getByRole('button', { name }).disabled).toBe(false);
  });

  it('shows the backend refusal for a command sent while disconnected, and never resends it after the device reconnects', async () => {
    const cmd = vi.spyOn(api, 'deviceCommand').mockRejectedValue(new Error('device not connected'));
    const { rerender } = render(<MotionPanel stream={stream(OFFLINE)} role="operator" />);
    fireEvent.click(screen.getByRole('button', { name: '600' }));
    await waitFor(() => expect(screen.getByText(/device not connected/i)).toBeInTheDocument());
    expect(cmd).toHaveBeenCalledTimes(1);
    expect(cmd).toHaveBeenCalledWith({ action: 'SET_SPEED', rpm: 600 });

    cmd.mockResolvedValue({ id: 'x', state: 'SENT' });
    rerender(<MotionPanel stream={stream(ONLINE)} role="operator" />);          // the device comes back
    await new Promise((r) => setTimeout(r, 50));
    expect(cmd).toHaveBeenCalledTimes(1);                                         // nothing queued, nothing replayed
  });

  it('says plainly that nothing is queued while disconnected, to operators only, and not when connected', () => {
    const { unmount } = render(<MotionPanel stream={stream(OFFLINE)} role="operator" />);
    expect(screen.getByTestId('motion-offline-note').textContent).toMatch(/not delivered.*nothing is queued/i);
    unmount();
    const viewer = render(<MotionPanel stream={stream(OFFLINE)} role="viewer" />);
    expect(screen.queryByTestId('motion-offline-note')).toBeNull();
    viewer.unmount();
    render(<MotionPanel stream={stream(ONLINE)} role="operator" />);
    expect(screen.queryByTestId('motion-offline-note')).toBeNull();
  });

  it('leaves STOP exactly as before: available while connected, not deliverable (and stated so) when disconnected', () => {
    const { unmount } = render(<MotionPanel stream={stream(OFFLINE)} role="operator" />);
    expect(screen.getByTestId('btn-stop').disabled).toBe(true);
    expect(screen.getByText(/STOP cannot be delivered: device is disconnected/)).toBeInTheDocument();
    unmount();
    render(<MotionPanel stream={stream(ONLINE)} role="viewer" />);
    expect(screen.getByTestId('btn-stop').disabled).toBe(false);                  // every signed-in role
  });
});

describe('Physical Overview when the device state cannot be read', () => {
  it('shows the error instead of loading forever', () => {
    render(<PhysicalOverview stream={{ snap: null, commands: [], events: [], error: new Error('HTTP 500') }} go={() => {}} role="operator" />);
    expect(screen.getByTestId('phys-ov-error').textContent).toMatch(/HTTP 500/);
  });
});
