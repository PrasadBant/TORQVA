// The trip explanation must survive the REAL path to the operator: WebSocket snapshot -> telemetry patch merge in useDeviceStream -> MotionPanel. A hand-written `snap` prop
// (torqva_clear_fault.test.jsx) cannot show that the reducer keeps `protective_trip`; this does.
import React from 'react';
import { render, screen, waitFor, cleanup, act } from '@testing-library/react';
import { vi, describe, it, expect, afterEach } from 'vitest';
import { setToken } from '../access/token.js';
import { useDeviceStream } from '../telemetry/useDeviceStream.js';
import { MotionPanel } from '../control/MotionPanel.jsx';

class FakeSocket {
  static last = null;
  constructor(url) { this.url = url; FakeSocket.last = this; setTimeout(() => this.onopen && this.onopen(), 0); }
  send() {}
  close() { this.onclose && this.onclose(); }
  emit(obj) { this.onmessage({ data: JSON.stringify(obj) }); }
}
const wsFactory = (url) => new FakeSocket(url);

const now = () => Date.now() / 1000;
const BASE = () => ({ connection: 'CONNECTED', handshake: true, identity: 'verified', origin: 'physical_device', firmware_mode: 'HW', device_id: 'RIG-1', telemetry_fresh: true, last_rx_unix: now(),
  drive: 'IDLE', values: {}, safety_state: 'OK', trip_reason: 'NONE', fault_mask: 0, protective_trip: null, control_limits: {} });
const TRIPPED = () => ({ ...BASE(), safety_state: 'EMERGENCY_STOP', trip_reason: 'RPM_LOSS', fault_mask: 64,
  protective_trip: { reason: 'RPM_LOSS', title: 'Speed feedback lost', what_happened: 'No recent Hall pulse for 3 s.', why: 'Hall signal, magnet or motor.', motor_condition: 'The motor is stopped (drive IDLE) and stays stopped.',
    evidence: ['The board has counted no Hall pulse since it started.'], other_causes: [], how_to_resolve: ['Check 3.3 V at the sensor.'], recovery: 'Fix the cause first. Neither restarts the motor.' } });

function Probe() {
  const stream = useDeviceStream(true, wsFactory, 100000);
  return (
    <div>
      {stream.snap?.protective_trip ? (
        <div data-testid="trip-explanation">
          <span>{stream.snap.protective_trip.what_happened}</span>
          <span>{(stream.snap.protective_trip.evidence || []).join(' ')}</span>
        </div>
      ) : null}
      <MotionPanel stream={stream} role="operator" />
    </div>
  );
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('protective_trip through the real stream reducer', () => {
  it('preserves protective_trip metadata in stream state without blocking MotionPanel controls', async () => {
    setToken('t');
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) })));
    render(<Probe />);
    await waitFor(() => expect(FakeSocket.last).not.toBeNull());
    await act(async () => { FakeSocket.last.emit({ type: 'snapshot', data: TRIPPED() }); });
    await waitFor(() => expect(screen.getByTestId('trip-explanation')).toBeTruthy());
    expect(screen.queryByTestId('latched-fault')).toBeNull();

    // The backend publishes the whole model snapshot as a "telemetry" event; the reducer merges it over the last snapshot.
    await act(async () => { FakeSocket.last.emit({ type: 'event', name: 'telemetry', data: { ...TRIPPED(), last_rx_unix: now() }, ts: now() }); });
    await new Promise((r) => setTimeout(r, 200));
    expect(screen.getByTestId('trip-explanation').textContent).toContain('No recent Hall pulse for 3 s.');
    expect(screen.getByTestId('trip-explanation').textContent).toContain('no Hall pulse since it started');

    await act(async () => { FakeSocket.last.emit({ type: 'event', name: 'telemetry', data: { ...BASE(), last_rx_unix: now() }, ts: now() }); });
    await waitFor(() => expect(screen.queryByTestId('trip-explanation')).toBeNull());
  });
});
