import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import EdgeEvidence, { EdgeEvidenceBoundary, sourceWording } from '../shared/EdgeEvidence.jsx';
import { api } from '../shared/api.js';

// Test FIXTURES only (shapes follow docs/architecture/EDGE_AI_API.md); nothing here is measured data.
const EV = {
  available: true, mode: 'SIMULATION', advisory: true, source: 'simulated_input', state: 'ANOMALY', state_code: 4, score: 2.31, severity: 2, quality: 'OK',
  model_version: 'ea-sim-0.1.0', rpm: 1800, statement: 'The sound is unfamiliar versus the healthy reference at this speed.', label: 'x', stage: 'host',
  limitations: ['Synthetic training data'], corroboration: { open_incidents: [{ signature: 'sig1', title: 'Bearing temperature rising', severity: 'warn' }], note: 'Shown beside, not merged.' },
};
const ABSTAIN = { ...EV, state: 'NOT_RUNNING', state_code: 1, score: null, statement: 'Motor stopped: the model abstains.' };
const HIST = { available: true, rows: Array.from({ length: 12 }, (_, i) => ({ t: i, score: 0.5 + i * 0.1, state_code: 2 })) };
const MODELS = {
  available: true, physically_deployed_versions: [],
  models: [{ version: 'ea-0.1.0', stage: 'firmware_integrated', dataset_origin: 'synthetic', thresholds: { quantile: 0.99, regimes_rpm: [0, 1, 2, 3, 4] },
    lifecycle: [{ stage: 'synthetic_trained', reached: true, note: 'n' }, { stage: 'physically_deployed', reached: false, note: 'n' }] }],
};
const mk = (auroc) => ({ overall: { auroc, recall: 0.5, f1: 0.4, false_positive_rate: 0.1 } });
const EVAL = { available: true, version: 'ea-0.1.0', origin: 'synthetic', splits: { test_main: { origin: 'synthetic', sessions: 40, windows: 4000,
  methods: { fixed_threshold: mk(0.6), regime_level_crest: mk(0.7), statistical_acoustic: mk(0.8), neural_int8: mk(0.9), fusion_multisensor: mk(0.95) } } } };

const stub = (over = {}) => {
  api.edgeEvidence = vi.fn().mockResolvedValue(EV);
  api.edgeHistory = vi.fn().mockResolvedValue(HIST);
  api.edgeModels = vi.fn().mockResolvedValue(MODELS);
  api.edgeEvaluation = vi.fn().mockResolvedValue(EVAL);
  Object.assign(api, over);
};
const FORBIDDEN = /fault probability|fault confirmed|% chance|deployed on the ESP32/i;

describe('EdgeEvidence', () => {
  beforeEach(() => stub());
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  it('panel shows state, score, source, statement verbatim and corroboration beside', async () => {
    render(<EdgeEvidence mode="SIMULATION" variant="panel" framing="investigation" />);
    expect(await screen.findByTestId('edge-statement')).toHaveTextContent(EV.statement);
    expect(screen.getByTestId('edge-source')).toHaveTextContent('Simulated input, host model');
    expect(screen.getByText(/score 2\.31/)).toBeTruthy();
    expect(screen.getByTestId('edge-corroboration')).toHaveTextContent('Bearing temperature rising');
    expect(screen.getByText(/never confirms a fault/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(FORBIDDEN);
  });
  it('anomaly framing labels the neural method and the no-double-count note', async () => {
    render(<EdgeEvidence mode="SIMULATION" variant="panel" framing="anomaly" />);
    expect(await screen.findByText('Neural acoustic (unfamiliarity vs healthy reference)')).toBeTruthy();
    expect(screen.getByText(/not added, so nothing is double counted/)).toBeTruthy();
  });
  it('chip variant adds no recommendation', async () => {
    render(<EdgeEvidence mode="PHYSICAL" variant="chip" />);
    expect(await screen.findByTestId('edge-statement')).toHaveTextContent(/no recommendation and triggers no action/);
  });
  it('trend variant is context only with no RUL', async () => {
    render(<EdgeEvidence mode="SIMULATION" variant="trend" />);
    expect(await screen.findByText('context only: not used in the forecast')).toBeTruthy();
    await waitFor(() => expect(screen.getByRole('img').getAttribute('aria-label')).toMatch(/trend/));
    expect(document.body.textContent).not.toMatch(/remaining useful life:|fails on/i);
  });
  it('recovery variant says not assessable without comparable data, and for abstention', async () => {
    render(<EdgeEvidence mode="PHYSICAL" variant="recovery" />);
    expect(await screen.findByTestId('edge-not-assessable')).toHaveTextContent(/Not assessable/);
    cleanup();
    api.edgeEvidence = vi.fn().mockResolvedValue(ABSTAIN);
    render(<EdgeEvidence mode="PHYSICAL" variant="recovery" />);
    const el = await screen.findByTestId('edge-not-assessable');
    expect(el).toHaveTextContent(/a stopped motor or unusable input is not recovery/i);
  });
  it('recovery shows before/after only when the backend gives comparable data', async () => {
    api.edgeEvidence = vi.fn().mockResolvedValue({ ...EV, state_code: 2, comparison: { before: 2.1, after: 0.8 } });
    render(<EdgeEvidence mode="SIMULATION" variant="recovery" />);
    expect(await screen.findByText('Before')).toBeTruthy();
    expect(screen.getByText('After')).toBeTruthy();
  });
  it('models variant renders lifecycle as given and navigates with go', async () => {
    const go = vi.fn();
    render(<EdgeEvidence mode="PHYSICAL" variant="models" go={go} />);
    expect(await screen.findByTestId('edge-model-ea-0.1.0')).toHaveTextContent('Physically deployed: no');
    expect(screen.getByText(/physically deployed: not reached/)).toBeTruthy();
    expect(screen.getByTestId('edge-models-future')).toHaveTextContent(/No physical retraining or deployment has happened/);
    fireEvent.click(screen.getByText(/Open Edge Neural AI/));
    expect(go).toHaveBeenCalledWith('edgeai');
  });
  it('evaluation variant is labelled synthetic and not real-motor accuracy', async () => {
    render(<EdgeEvidence mode="PHYSICAL" variant="evaluation" />);
    expect(await screen.findByTestId('edge-eval-origin')).toHaveTextContent('SYNTHETIC');
    expect(screen.getByText('Neural INT8')).toBeTruthy();
    expect(screen.getByText(/not accuracy on the real motor/)).toBeTruthy();
    expect(screen.getByText(/4000 windows/)).toBeTruthy();
  });
  it.each(['chip', 'panel', 'trend', 'recovery', 'models', 'evaluation'])('%s fails soft when the API rejects', async (variant) => {
    stub({ edgeEvidence: vi.fn().mockRejectedValue(new Error('boom')), edgeModels: vi.fn().mockRejectedValue(new Error('boom')), edgeEvaluation: vi.fn().mockRejectedValue(new Error('boom')) });
    render(<EdgeEvidence mode="PHYSICAL" variant={variant} />);
    expect(await screen.findByText(/Edge neural monitor: not reporting/)).toBeTruthy();
  });
  it('fails soft on available:false and keeps the reason in the title', async () => {
    api.edgeEvidence = vi.fn().mockResolvedValue({ available: false, reason: 'module offline' });
    render(<EdgeEvidence mode="PHYSICAL" variant="panel" />);
    const el = await screen.findByText(/not reporting/);
    expect(el.closest('[title]').getAttribute('title')).toBe('module offline');
  });
  it('fails soft when the client function is absent', async () => {
    api.edgeEvidence = undefined;
    render(<EdgeEvidence mode="PHYSICAL" variant="panel" />);
    expect(await screen.findByText(/not reporting/)).toBeTruthy();
  });
  it('error boundary contains a thrown render', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const Boom = () => { throw new Error('render fault'); };
    render(<div><EdgeEvidenceBoundary><Boom /></EdgeEvidenceBoundary><p>host page</p></div>);
    expect(screen.getByText('host page')).toBeTruthy();
    expect(screen.getByTestId('edge-evidence-failed')).toBeTruthy();
    spy.mockRestore();
  });
  it('malformed payload does not crash the page', async () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    api.edgeEvidence = vi.fn().mockResolvedValue({ available: true, corroboration: { open_incidents: 'bad' } });
    render(<div><EdgeEvidence mode="PHYSICAL" variant="panel" /><p>host page</p></div>);
    await waitFor(() => expect(screen.getByText(/not reporting/)).toBeTruthy());
    expect(screen.getByText('host page')).toBeTruthy();
    spy.mockRestore();
  });
  it('stops polling when unmounted', async () => {
    const { unmount } = render(<EdgeEvidence mode="PHYSICAL" variant="chip" />);
    await screen.findByTestId('edge-statement');
    unmount();
    const n = api.edgeEvidence.mock.calls.length;
    await new Promise((r) => setTimeout(r, 30));
    expect(api.edgeEvidence.mock.calls.length).toBe(n);
  });
  it('source wording never labels host results as ESP32', () => {
    for (const s of ['host_firmware_c', 'host_python', 'simulated_input', 'unavailable']) expect(sourceWording(s)).not.toMatch(/Running on the ESP32/);
    expect(sourceWording('esp32s3')).toBe('Running on the ESP32-S3');
  });
});
