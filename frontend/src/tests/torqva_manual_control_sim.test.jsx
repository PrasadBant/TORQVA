// Direct Manual Control in Simulation mode. One panel (control/MotionPanel.jsx) serves both modes; the transport is chosen from the explicit mode at send
// time. The seam (control/simDriveAdapter.js) is pinned against REAL replies captured from the review backend: fixtures/sim_drive_responses.json
// (POST /simulation/drive: START, SET_SPEED, SET_RAMP, SET_OPMODE, a rejected SET_SPEED, STOP) and fixtures/sim_status_drive.json (GET /status).
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { MotionPanel } from '../control/MotionPanel.jsx';
import { fromSimResponse, simSnapshot, toSimBody } from '../control/simDriveAdapter.js';
import { api, ApiError } from '../shared/api.js';
import { setToken } from '../access/token.js';
import DRIVE from './fixtures/sim_drive_responses.json';
import STATUS from './fixtures/sim_status_drive.json';

const simStream = (status = STATUS, o = {}) => ({ snap: simSnapshot(status), commands: [], refresh: vi.fn(), ws: 'open', ...o });
const physSnap = { handshake: true, origin: 'physical_device', connection: 'CONNECTED', telemetry_fresh: true, drive: 'IDLE', values: { rpm: { valid: true, value: 0 } } };
const physStream = () => ({ snap: physSnap, commands: [], refresh: vi.fn(), ws: 'open' });
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); setToken(''); });

describe('the adapter seam, against real backend replies', () => {
  it('translates the physical command body into the /simulation/drive body', () => {
    expect(toSimBody({ action: 'START', duty_pct: 20 })).toEqual({ command: 'START', duty_pct: 20 });
    expect(toSimBody({ action: 'SET_SPEED', rpm: 1500 })).toEqual({ command: 'SET_SPEED', rpm: 1500 });
    expect(toSimBody({ action: 'SET_RAMP', ramp_up: 30, ramp_down: 30 })).toEqual({ command: 'SET_RAMP', ramp_up: 30, ramp_down: 30 });
    expect(toSimBody({ action: 'SET_OPMODE', mode: 'EXTENDED' })).toEqual({ command: 'SET_OPMODE', mode: 'EXTENDED' });
    expect(toSimBody({ action: 'STOP' })).toEqual({ command: 'STOP' });
  });

  it('maps the real acks onto the states the panel already renders', () => {
    expect(fromSimResponse(DRIVE.start, { action: 'START' })).toMatchObject({ id: DRIVE.start.ack.id, action: 'START', state: 'ACKNOWLEDGED', ack_reason: 'OK', provenance: 'SIMULATED' });
    expect(fromSimResponse(DRIVE.ramp, { action: 'SET_RAMP' })).toMatchObject({ state: 'EXECUTED', ack_reason: 'SETPOINT_APPLIED' });
    expect(fromSimResponse(DRIVE.opmode, { action: 'SET_OPMODE' })).toMatchObject({ state: 'EXECUTED', ack_reason: 'OPMODE_APPLIED' });
    expect(fromSimResponse(DRIVE.stop, { action: 'STOP' })).toMatchObject({ state: 'EXECUTED', ack_reason: 'STOPPED' });
    expect(fromSimResponse(DRIVE.bad, { action: 'SET_SPEED' })).toMatchObject({ state: 'REJECTED', ack_reason: 'RPM_OUT_OF_RANGE', reasons: ['RPM_OUT_OF_RANGE'] });
  });

  it('an unknown or missing ack status is shown as an unknown outcome, never as success', () => {
    expect(fromSimResponse({ ack: { status: 'WEIRD' } }, { action: 'START' }).state).toBe('UNKNOWN_OUTCOME');
    expect(fromSimResponse({}, { action: 'START' }).state).toBe('UNKNOWN_OUTCOME');
    expect(fromSimResponse({ ack: { status: 'NO_ACK', reason: 'no acknowledgement' } }, { action: 'START' }).state).toBe('TIMED_OUT');
  });

  it('builds the snapshot from status.drive and the measured window, and never from the ground truth', () => {
    const s = simSnapshot(STATUS);
    expect(s.drive).toBe('IDLE');
    expect(s.operating_mode).toBe('EXTENDED');
    expect(s.values.rpm.value).toBe(STATUS.last_window.rpm);
    expect(s.values.rpm.value).not.toBe(STATUS.ground_truth.rpm_true);
    expect(JSON.stringify(s)).not.toContain(String(STATUS.ground_truth.rpm_true));
    expect(simSnapshot({ ...STATUS, drive: { ...STATUS.drive, mode: 'CLOSED', requested_rpm: 1500 } })).toMatchObject({ drive: 'CLOSED_LOOP', values: { setpoint: { valid: true, value: 1500 } } });
    expect(simSnapshot({ ...STATUS, drive: { ...STATUS.drive, mode: 'OPEN' } }).drive).toBe('OPEN_LOOP');
    expect(simSnapshot({}).connection).toBe('DISCONNECTED');          // no simulation loaded
  });
});

describe('Simulation mode panel', () => {
  it('is plainly identified as SIMULATED and shows the measured simulated rpm, not the hidden true speed', () => {
    render(<MotionPanel mode="SIMULATION" stream={simStream()} role="operator" />);
    expect(screen.getByTestId('sim-manual-control')).toBeInTheDocument();
    expect(screen.getAllByText(/SIMULATED/i).length).toBeGreaterThan(0);
    expect(screen.getByTestId('actual-rpm')).toHaveTextContent(`${Math.round(STATUS.last_window.rpm)} rpm`);
    expect(screen.queryByText(new RegExp(String(Math.round(STATUS.ground_truth.rpm_true)) + ' rpm'))).toBeNull();
    expect(screen.getByTestId('opmode-bar')).toBeInTheDocument();     // SET_OPMODE is supported by /simulation/drive
  });

  it('sends START, SET_SPEED, SET_RAMP, SET_OPMODE and STOP only to /simulation/drive, with the contract shapes, and shows the ack', async () => {
    const simDrive = vi.fn(async (b) => ({ START: DRIVE.start, SET_SPEED: DRIVE.speed, SET_RAMP: DRIVE.ramp, SET_OPMODE: DRIVE.opmode, STOP: DRIVE.stop }[b.command]));
    const dev = vi.spyOn(api, 'deviceCommand');
    render(<MotionPanel mode="SIMULATION" stream={simStream()} role="operator" simDrive={simDrive} />);
    fireEvent.click(screen.getByTestId('btn-start'));                                  // default simulated duty is 20 %
    await waitFor(() => expect(simDrive).toHaveBeenLastCalledWith({ command: 'START', duty_pct: 20 }));
    await waitFor(() => expect(screen.getByTestId('cmd-ack')).toHaveTextContent('ACKNOWLEDGED (OK)'));
    fireEvent.click(screen.getByRole('button', { name: '1200' }));
    await waitFor(() => expect(simDrive).toHaveBeenLastCalledWith({ command: 'SET_SPEED', rpm: 1200 }));
    fireEvent.change(screen.getByLabelText(/Ramp up/), { target: { value: '30' } });
    fireEvent.change(screen.getByLabelText(/Ramp down/), { target: { value: '30' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply ramp rates' }));
    await waitFor(() => expect(simDrive).toHaveBeenLastCalledWith({ command: 'SET_RAMP', ramp_up: 30, ramp_down: 30 }));
    await waitFor(() => expect(screen.getByTestId('cmd-ack')).toHaveTextContent('EXECUTED (SETPOINT_APPLIED)'));
    fireEvent.click(screen.getByTestId('mode-regular'));                                // the captured status is EXTENDED, so REGULAR is the change
    await waitFor(() => expect(simDrive).toHaveBeenLastCalledWith({ command: 'SET_OPMODE', mode: 'REGULAR' }));
    fireEvent.click(screen.getByTestId('btn-stop'));
    await waitFor(() => expect(simDrive).toHaveBeenLastCalledWith({ command: 'STOP' }));
    await waitFor(() => expect(screen.getByTestId('cmd-ack')).toHaveTextContent('EXECUTED (STOPPED)'));
    expect(simDrive).toHaveBeenCalledTimes(5);
    expect(dev).not.toHaveBeenCalled();
  });

  it('shows a rejection with its reason, and a 409 or 422 in words', async () => {
    const simDrive = vi.fn().mockResolvedValueOnce(DRIVE.bad)
      .mockRejectedValueOnce(new ApiError(409, 'no simulation running'))
      .mockRejectedValueOnce(Object.assign(new ApiError(422, 'x'), { detail: [{ loc: ['body', 'duty_pct'], msg: 'must be at most 100' }] }));
    render(<MotionPanel mode="SIMULATION" stream={simStream()} role="operator" simDrive={simDrive} />);
    fireEvent.click(screen.getByRole('button', { name: '1200' }));
    await waitFor(() => expect(screen.getByTestId('last-command')).toHaveTextContent(/REJECTED/));
    expect(screen.getByTestId('last-command')).toHaveTextContent('the requested speed must be a valid non-negative number');
    fireEvent.click(screen.getByRole('button', { name: '1200' }));
    expect(await screen.findByText(/No simulation is running/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '1200' }));
    await waitFor(() => expect(screen.getByText(/duty_pct: must be at most 100/)).toBeInTheDocument());
    expect(simDrive).toHaveBeenCalledTimes(3);                                          // each press is one call: nothing retried
  });

  it('a viewer cannot drive; STOP goes through the existing stop route, not the operator drive route', async () => {
    const simDrive = vi.fn(); const simStop = vi.fn(async () => true);
    render(<MotionPanel mode="SIMULATION" stream={simStream()} role="viewer" simDrive={simDrive} simStop={simStop} />);
    expect(screen.getByTestId('btn-start')).toBeDisabled();
    fireEvent.click(screen.getByTestId('btn-stop'));
    await waitFor(() => expect(simStop).toHaveBeenCalledTimes(1));
    expect(simDrive).not.toHaveBeenCalled();
  });

  it('with no simulation loaded it says so, keeps nothing queued and sends nothing by itself', () => {
    const simDrive = vi.fn();
    render(<MotionPanel mode="SIMULATION" stream={simStream({})} role="operator" simDrive={simDrive} />);
    expect(screen.getByTestId('motion-offline-note')).toHaveTextContent(/No simulation is loaded/);
    expect(screen.getAllByText('NO SIMULATION LOADED').length).toBeGreaterThan(0);
    expect(simDrive).not.toHaveBeenCalled();
  });
});

describe('transport isolation', () => {
  it('through the real api module Simulation mode produces only POST /simulation/drive: never a /device URL', async () => {
    setToken('tok');
    const urls = [];
    vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => { urls.push(`${o.method || 'GET'} ${String(url).replace('/api/torqva', '')}`); return { ok: true, status: 200, json: async () => DRIVE.start }; }));
    render(<MotionPanel mode="SIMULATION" stream={simStream()} role="operator" />);
    fireEvent.click(screen.getByTestId('btn-start'));
    await waitFor(() => expect(urls).toContain('POST /simulation/drive'));
    fireEvent.click(screen.getByRole('button', { name: '1200' }));
    fireEvent.click(screen.getByTestId('btn-stop'));
    await waitFor(() => expect(urls.filter((u) => u === 'POST /simulation/drive').length).toBe(3));
    expect(urls.filter((u) => /\/device\//.test(u))).toEqual([]);
  });

  it('through the real api module Physical mode produces only POST /device/commands: never /simulation/drive', async () => {
    setToken('tok');
    const urls = [];
    vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => { urls.push(`${o.method || 'GET'} ${String(url).replace('/api/torqva', '')}`); return { ok: true, status: 200, json: async () => ({ id: 7, action: 'SET_SPEED', state: 'SENT' }) }; }));
    render(<MotionPanel stream={physStream()} role="operator" />);
    fireEvent.click(screen.getByRole('button', { name: '1200' }));
    fireEvent.click(screen.getByTestId('btn-stop'));
    await waitFor(() => expect(urls.filter((u) => u === 'POST /device/commands').length).toBe(2));
    expect(urls.filter((u) => /simulation/.test(u))).toEqual([]);
  });

  it('switching Simulation -> Physical while a command is pending does not re-send it on the device route, and its result is not shown in the other mode', async () => {
    const d = deferred();
    const simDrive = vi.fn(() => d.promise);
    const dev = vi.spyOn(api, 'deviceCommand').mockResolvedValue({ id: 99, action: 'STOP', state: 'SENT' });
    const { rerender } = render(<MotionPanel mode="SIMULATION" stream={simStream()} role="operator" simDrive={simDrive} />);
    fireEvent.click(screen.getByRole('button', { name: '1200' }));
    await waitFor(() => expect(simDrive).toHaveBeenCalledTimes(1));
    rerender(<MotionPanel mode="PHYSICAL" stream={physStream()} role="operator" simDrive={simDrive} />);
    await act(async () => { d.resolve(DRIVE.speed); await d.promise; });
    await new Promise((r) => setTimeout(r, 40));
    expect(dev).not.toHaveBeenCalled();
    expect(simDrive).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('last-command')).toBeNull();                              // the simulated ack is not shown against the physical device
  });

  it('switching Physical -> Simulation while a command is pending does not re-send it on /simulation/drive', async () => {
    const d = deferred();
    const dev = vi.spyOn(api, 'deviceCommand').mockImplementation(() => d.promise);
    const simDrive = vi.fn();
    const { rerender } = render(<MotionPanel stream={physStream()} role="operator" simDrive={simDrive} />);
    fireEvent.click(screen.getByRole('button', { name: '1200' }));
    await waitFor(() => expect(dev).toHaveBeenCalledTimes(1));
    rerender(<MotionPanel mode="SIMULATION" stream={simStream()} role="operator" simDrive={simDrive} />);
    await act(async () => { d.resolve({ id: 5, action: 'SET_SPEED', state: 'SENT' }); await d.promise; });
    await new Promise((r) => setTimeout(r, 40));
    expect(simDrive).not.toHaveBeenCalled();
    expect(dev).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('last-command')).toBeNull();
  });

  it('the transport follows the mode at the moment of the click', async () => {
    const simDrive = vi.fn(async () => DRIVE.speed);
    const dev = vi.spyOn(api, 'deviceCommand').mockResolvedValue({ id: 3, action: 'SET_SPEED', state: 'SENT' });
    const { rerender } = render(<MotionPanel mode="PHYSICAL" stream={physStream()} role="operator" simDrive={simDrive} />);
    rerender(<MotionPanel mode="SIMULATION" stream={simStream()} role="operator" simDrive={simDrive} />);
    fireEvent.click(screen.getByRole('button', { name: '1200' }));
    await waitFor(() => expect(simDrive).toHaveBeenCalledTimes(1));
    expect(dev).not.toHaveBeenCalled();
  });
});
