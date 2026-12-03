// Digital Twin: the "Edge Neural AI" section of the INMP441 panel. Wording and source labels follow docs/architecture/EDGE_AI_API.md.
import React from 'react';
import { render, screen, fireEvent, waitFor, within, cleanup } from '@testing-library/react';
import { vi, describe, it, expect, afterEach } from 'vitest';
import { api } from '../shared/api.js';
import EdgeNeuralSection, { SOURCE_LABEL, stateView } from '../shared/twinEdge.jsx';
import { SimTwinPage } from '../pages/simulation/twin.jsx';

const ev = (o = {}) => ({ available: true, mode: 'SIMULATION', advisory: true, source: 'simulated_input', state: 'NORMAL', state_code: 2, score: 0.42, severity: 0, quality: 'OK',
  model_version: 'ea-sim-0.1.0', rpm: 1500, statement: 'The acoustic model sees nothing unfamiliar in this window.', label: 'x', stage: 'x', limitations: [], corroboration: { open_incidents: [], note: '' }, ...o });
const ov = (o = {}) => ({ available: true, mode: 'SIMULATION', execution_source: 'simulated_input', advisory: true, label: 'x', reading: { edge_anomaly_state: 'NORMAL' }, ...o });

function mockEdge(e, o) {
  const a = vi.spyOn(api, 'edgeOverview').mockResolvedValue(o ?? ov({ execution_source: e.source }));
  const b = vi.spyOn(api, 'edgeEvidence').mockResolvedValue(e);
  return [a, b];
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const BAD = /fault confirmed|confirmed fault|fault probability|probability of|fault detected|\d\s?%/i;

describe('Edge Neural AI section', () => {
  it.each([
    ['esp32s3', 'Running on the ESP32-S3'],
    ['host_firmware_c', 'Firmware code on the host (not the ESP32-S3)'],
    ['host_python', 'Host model (laptop)'],
    ['simulated_input', 'Simulated input, host model'],
  ])('source %s is worded exactly and shows state, score, severity, quality and model', async (source, label) => {
    mockEdge(ev({ source, state: 'SUSPECT', state_code: 3, score: 1.37, severity: 1, model_version: 'ea-0.1.0' }));
    render(<EdgeNeuralSection mode="SIMULATION" />);
    const body = await screen.findByTestId('twin-edge-body');
    expect(body).toHaveTextContent(label);
    expect(screen.getByTestId('twin-edge-score')).toHaveTextContent('1.37');
    expect(body).toHaveTextContent('mild');
    expect(body).toHaveTextContent('ea-0.1.0');
    expect(body).toHaveTextContent('Possibly unfamiliar');
    expect(body.textContent).not.toMatch(BAD);
    if (source !== 'esp32s3') expect(body.textContent).not.toContain('Running on the ESP32-S3');
  });

  it('an ANOMALY says unfamiliar sound near the microphone mount, never a fault location or confirmation', async () => {
    mockEdge(ev({ state: 'ANOMALY', state_code: 4, score: 3.2, severity: 2, statement: 'Persistent unfamiliar sound.', corroboration: { open_incidents: [{ signature: 's1', title: 'Rising vibration', severity: 'WARNING' }], note: '' } }));
    render(<EdgeNeuralSection mode="SIMULATION" />);
    const body = await screen.findByTestId('twin-edge-body');
    expect(body).toHaveTextContent('Unfamiliar sound near the microphone mount');
    expect(screen.getByTestId('twin-edge-statement')).toHaveTextContent('Persistent unfamiliar sound.');
    expect(screen.getByTestId('twin-edge-incidents')).toHaveTextContent('Rising vibration');
    expect(body.textContent).not.toMatch(BAD);
    expect(body.textContent).not.toMatch(/bearing/i);
  });

  it('an abstention is "no result", never healthy, and shows no score', async () => {
    for (const [state, quality] of [['NOT_RUNNING', 'MOTOR_STOPPED'], ['UNAVAILABLE', 'CLIPPED']]) {
      mockEdge(ev({ state, state_code: 1, score: 0.1, severity: 0, quality }));
      const { unmount } = render(<EdgeNeuralSection mode="PHYSICAL" />);
      const body = await screen.findByTestId('twin-edge-body');
      expect(body).toHaveTextContent('No result');
      expect(screen.getByTestId('twin-edge-score')).toHaveTextContent('no result');
      expect(body).toHaveTextContent('not a healthy result');
      expect(body.textContent).not.toMatch(/Matches reference|NORMAL/);
      unmount(); vi.restoreAllMocks();
    }
    expect(stateView('NORMAL', 'CLIPPED').abstain).toBe(true);
  });

  it('unavailable shows the backend reason and the Not available source', async () => {
    mockEdge(ev({ available: false, reason: 'The connected firmware does not report Edge AI.' }), ov({ available: false, reason: 'The connected firmware does not report Edge AI.' }));
    render(<EdgeNeuralSection mode="PHYSICAL" />);
    const box = await screen.findByTestId('twin-edge-unavailable');
    expect(box).toHaveTextContent('The connected firmware does not report Edge AI.');
    expect(box).toHaveTextContent(SOURCE_LABEL.unavailable);
    expect(box.textContent).not.toMatch(BAD);
  });

  it('requests the twin\'s own mode, polls, and stops on unmount', async () => {
    vi.useFakeTimers();
    try {
      const [a, b] = mockEdge(ev());
      const { unmount } = render(<EdgeNeuralSection mode="PHYSICAL" />);
      await vi.advanceTimersByTimeAsync(10);
      expect(a).toHaveBeenCalledWith('PHYSICAL'); expect(b).toHaveBeenCalledWith('PHYSICAL');
      await vi.advanceTimersByTimeAsync(4100);
      expect(a.mock.calls.length).toBe(2);
      unmount();
      await vi.advanceTimersByTimeAsync(20000);
      expect(a.mock.calls.length).toBe(2);
    } finally { vi.useRealTimers(); }
  });

  it('a failing API fails soft; a crashing render removes only the section', async () => {
    vi.spyOn(api, 'edgeOverview').mockRejectedValue(new Error('down'));
    vi.spyOn(api, 'edgeEvidence').mockRejectedValue(new Error('down'));
    const { container } = render(<div data-testid="host"><EdgeNeuralSection mode="SIMULATION" /><span>kept</span></div>);
    expect(await screen.findByTestId('twin-edge-unavailable')).toHaveTextContent('could not be reached');
    expect(container).toHaveTextContent('kept');
    cleanup();
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockEdge(ev({ statement: { not: 'a string' } }));                       // an object cannot be rendered as a React child
    render(<div><EdgeNeuralSection mode="SIMULATION" /><span data-testid="still">kept</span></div>);
    await waitFor(() => expect(screen.queryByTestId('twin-edge')).toBeNull());
    expect(screen.getByTestId('still')).toBeInTheDocument();
  });
});

describe('INMP441 panel integration', () => {
  const W = { t: 120, rpm: 1500.4, duty: 34.2, voltage: 23.6, current: 1.25, housing: 31.4, vib_rms: 0.071, valid: true };
  const STATUS = { mode: 'SIMULATION', provenance: 'SIMULATED', t: 120, scenario: { fault: 'imbalance', severity: 0.6, seed: 7, setpoint_rpm: 1500, inject_after_s: 60 },
    device: { estop: false, setpoint_rpm: 1500 }, incident: null, pending_approval: null, last_window: W, models: {}, closed_incidents: 0 };
  const D = { status: STATUS, telemetry: { samples: [{ t: 119, rpm: 1500, setpoint: 1500, duty: 34, voltage: 23.6, current: 1.25, housing: 31.4, vib_rms: 0.07, score: 0.3, score_status: 'OK' }] } };

  it('the microphone panel gains the section; another sensor does not poll Edge AI', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ points: [] }) })));
    const [a] = mockEdge(ev({ state: 'NORMAL' }));
    render(<SimTwinPage d={D} running={false} stale={false} go={() => {}} />);
    fireEvent.click(screen.getByTestId('twin-hot-hall'));
    await screen.findByTestId('twin-detail');
    expect(screen.queryByTestId('twin-edge')).toBeNull();
    expect(a).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('twin-hot-mic'));
    const edge = await screen.findByTestId('twin-edge');
    expect(within(edge).getByText('Edge Neural AI')).toBeInTheDocument();
    await screen.findByTestId('twin-edge-body');
    expect(a).toHaveBeenCalledWith('SIMULATION');
    // the existing microphone readings are still listed
    expect(within(screen.getByTestId('twin-detail')).getAllByTestId(/twin-reading-/).length).toBeGreaterThan(0);
    // leaving the panel unmounts the section
    fireEvent.click(screen.getByTestId('twin-close'));
    await waitFor(() => expect(screen.queryByTestId('twin-edge')).toBeNull());
  });
});
