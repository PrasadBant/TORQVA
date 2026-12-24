// Corrections of Phase 8A that no other test covers: what the interface says must match what happened.
import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import TorqvaApp from '../app/TorqvaApp.jsx';
import { setToken } from '../access/token.js';
import { MotionPanel } from '../control/MotionPanel.jsx';
import { SummaryStrip } from '../hardware/ConnectionsTab.jsx';
import { ProvBadge } from '../components/components.jsx';
import { formatTime, seriesToCsv, textOn } from '../shared/viz/scale.js';
import { api } from '../shared/api.js';
import { crossingStatus } from '../pages/predictions/FailurePredictionPage.jsx';

const ONLINE = { connection: 'CONNECTED', telemetry_fresh: true, drive: 'RUNNING', values: {} };
const stream = (extra = {}) => ({ snap: ONLINE, commands: [], refresh: vi.fn(), ws: 'open', ...extra });
afterEach(() => vi.restoreAllMocks());

describe('Manual Control: the last command', () => {
  it('stays the STOP that was sent last when the answer to an earlier speed request arrives after it', async () => {
    const pending = {};
    const cmd = vi.spyOn(api, 'deviceCommand').mockImplementation((body) => new Promise((resolve) => { pending[body.action] = resolve; }));
    render(<MotionPanel stream={stream()} role="operator" />);
    fireEvent.click(screen.getByRole('button', { name: '600' }));
    fireEvent.click(screen.getByRole('button', { name: /^STOP/i }));
    expect(cmd.mock.calls.map(([b]) => b.action)).toEqual(['SET_SPEED', 'STOP']);        // STOP is sent at once, while the speed request is still open
    await act(async () => { pending.STOP({ id: 'stop-1', seq: 8, action: 'STOP', state: 'ACKNOWLEDGED' }); });
    await act(async () => { pending.SET_SPEED({ id: 'speed-1', seq: 7, action: 'SET_SPEED', state: 'ACKNOWLEDGED' }); });
    const card = document.body;
    await waitFor(() => expect(card).toHaveTextContent(/Command #stop-1 STOP/));
    expect(card).not.toHaveTextContent(/Command #speed-1/);
  });

  it('does not call a polled source a live stream', () => {
    render(<MotionPanel stream={stream({ ws: undefined })} role="operator" />);
    expect(screen.queryByText('Backend live stream')).toBeNull();
    expect(screen.getByText('Backend status checks')).toBeInTheDocument();
  });
});

it('Manual Control does not say that the motor is stopped when no device is connected', () => {
  render(<MotionPanel stream={stream({ snap: { connection: 'DISCONNECTED', values: {} } })} role="operator" />);
  expect(screen.getByTestId('cmd-exec-status')).toHaveTextContent('Unknown');
});

describe('Provenance and first load', () => {
  it('writes out a kind of source it has no badge for instead of calling it simulated', () => {
    render(<><ProvBadge kind="UNVERIFIED" /><ProvBadge kind="SIMULATED" /></>);
    expect(screen.getByText('UNVERIFIED')).toBeInTheDocument();
    expect(screen.getAllByText('SIM')).toHaveLength(1);
  });

  it('claims nothing about the device before the first status read has ended', () => {
    const { rerender } = render(<SummaryStrip snap={null} reading />);
    expect(screen.queryByText('No device')).toBeNull();
    rerender(<SummaryStrip snap={null} />);
    expect(screen.getByTestId('hw-availability')).toHaveTextContent(/not connected/i);
  });
});

it('the text on a filled heatmap cell keeps a contrast of 4.5 to 1 on every shade', () => {
  const lum = (h) => { const [r, g, b] = [1, 3, 5].map((i) => { const s = parseInt(h.slice(i, i + 2), 16) / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  for (let v = 0; v <= 255; v += 1) {
    const bg = `#${v.toString(16).padStart(2, '0').repeat(3)}`;
    const [a, b] = [lum(bg), lum(textOn(bg))].sort((x, y) => y - x);
    expect((a + 0.05) / (b + 0.05), bg).toBeGreaterThanOrEqual(4.5);
  }
});

it('a backend that answers every read with an error is reported as such, not as a simulator that is still loading', async () => {
  window.localStorage.setItem('torqva.mode', 'SIMULATION'); window.history.replaceState(null, '', '#/overview');
  vi.stubGlobal('fetch', vi.fn(async (url) => (String(url).includes('/me')
    ? { ok: true, status: 200, json: async () => ({ user: 'tester', role: 'operator' }) }
    : { ok: false, status: 500, json: async () => ({ detail: 'broken' }), text: async () => 'broken' })));
  setToken('t');
  render(<TorqvaApp pollMs={100000} />);
  const warning = await screen.findByTestId('conn-warning');
  expect(warning).toHaveTextContent(/HTTP 500/);
  expect(warning).toHaveTextContent(/nothing below says whether a simulation is running/);
  expect((await screen.findAllByText('Could not be read')).length).toBeGreaterThan(0);
  expect(screen.queryByText('Waiting for the simulator state.')).toBeNull();
  setToken(''); vi.unstubAllGlobals();
});

it('simulated seconds are written as seconds, never as a time of day or a date in 1970', () => {
  expect(formatTime(397, 'sim', 60)).toBe('397 s');
  expect(formatTime(397.25, 'unix', 10)).toBe('397.3 s');
  expect(formatTime(1798053978, 'unix', 60)).toMatch(/^\d\d:\d\d:\d\d$/);
  const csv = seriesToCsv([{ id: 'rpm', unit: 'rpm', source: 'SIMULATED', data: [[397, 838]] }]);
  expect(csv).toContain('rpm,rpm,SIMULATED,397,,838');
  expect(csv).not.toContain('1970');
});

it('a predicted crossing whose time has passed is never shown as still to come', () => {
  expect(crossingStatus(25, 0)).toMatchObject({ old: false, passed: false, value: '+25 s' });
  expect(crossingStatus(25, 20)).toMatchObject({ old: true, passed: false, value: '+25 s' });
  expect(crossingStatus(25, 161)).toMatchObject({ old: true, passed: true, value: 'Time has passed' });
  expect(crossingStatus(25, 161).note).toBe('+25 s after a forecast made 161 s before the newest reading');
  expect(crossingStatus(null, 161)).toMatchObject({ passed: false, value: null });
});
