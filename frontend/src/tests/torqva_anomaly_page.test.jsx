import React from 'react';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { AnomalyDetectionPage } from '../pages/diagnostics/AnomalyDetectionPage.jsx';
import { CopilotProvider } from '../shared/copilot/Copilot.jsx';

const ok = (body) => ({ ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body) });

function sampleState(overrides = {}) {
  return {
    mode: 'PHYSICAL',
    online: true,
    generated_at: 1800000100,
    device_id: 'RIG-1',
    session_id: '20261129_010000_physical',
    operating_context: { operating_state: 'DRIVEN_STEADY', regime_key: 'mid_speed', label: 'Medium speed (900–1800 rpm)', in_startup_grace: false },
    overall: { state: 'ANOMALY_DETECTED', label: 'Abnormal behaviour detected', tone: 'warn' },
    summary: {
      what: 'Elevated current with reduced shaft speed',
      why: 'Motor current rose while speed dropped relative to reference v1.',
      next: 'Inspect affected signals and deviation heatmap.',
      limitations: ['Physical hardware reports acceleration magnitude variability, not vibration RMS.'],
    },
    multivariate: { available: true, method: 'Subspace Mahalanobis distance (4 signals)', score: 19.4, threshold: 12.6, ratio: 1.54, anomalous: true, status: 'ACTIVE', max_abs_z: 4.1 },
    reference: { state: 'ACTIVE', detail: 'Reference v1 active', active_version: 1, comparable: true },
    healthy_reference_gate: { eligible_for_healthy_learning: false, reason: 'Active anomaly blocks learning' },
    sensor_quality: { available: ['rpm', 'current', 'voltage', 'housing'], stale: [], unavailable: [{ signal: 'acceleration', label: 'Acceleration magnitude', reason: 'not reported' }], critical_missing_count: 0, coverage_pct: 80.0, limitations: ['Acceleration unavailable.'] },
    contributions: [
      { signal: 'current', label: 'Motor current', unit: 'A', z_score: 4.1, share_pct: 68.5, value: 2.45 },
      { signal: 'rpm', label: 'Shaft speed', unit: 'rpm', z_score: -2.7, share_pct: 29.8, value: 1020.0 },
    ],
    anomalies: [
      {
        id: 'ANOM-PHY-0001',
        signature: 'ANOMALY_ELECTRO_MECH_COUPLE',
        layer: 'Layer C (Multisensor)',
        method: 'Current–speed coupled divergence',
        title: 'Elevated current with reduced shaft speed',
        severity: 'warn',
        affected_signals: ['current', 'rpm'],
        measured: { current: 2.45, rpm: 1020 },
        reference_val: { current: 1.2, rpm: 1200 },
        deviation: 'I +4.1σ, RPM -2.7σ',
        persistence_count: 4,
        persistence_s: 4.0,
        episodes: 1,
        lifecycle: 'persistent',
        first_seen: 1800000090,
        last_seen: 1800000094,
        summary: 'Current elevated while speed fell.',
        evidence: ['current_z = +4.10', 'rpm_z = -2.70'],
        incident_id: 'PHY-INC-0001',
        acknowledged: null,
      },
    ],
    recurrence: {
      tracked_signatures: 1,
      recurring_count: 0,
      items: [{ id: 'ANOM-PHY-0001', signature: 'ANOMALY_ELECTRO_MECH_COUPLE', episodes: 1, seen_count: 4, active: true, lifecycle: 'persistent', last_seen: 1800000094 }],
    },
    deviation_heatmap: {
      signals: [{ key: 'current', label: 'Motor current', unit: 'A' }, { key: 'rpm', label: 'Shaft speed', unit: 'rpm' }],
      windows: [{ t: 1800000090, label: '00:01:30' }, { t: 1800000095, label: '00:01:35' }],
      cells: [[1.1, 4.1], [-0.4, -2.7]],
    },
    correlation: {
      signals: [{ key: 'current', label: 'Motor current', unit: 'A' }, { key: 'rpm', label: 'Shaft speed', unit: 'rpm' }],
      matrix: [[1.0, -0.82], [-0.82, 1.0]],
      counts: [[10, 10], [10, 10]],
      window_samples: 10,
      notes: [],
    },
    reference_comparison: [
      { signal: 'current', label: 'Motor current', unit: 'A', source: 'MEASURED', observed: 2.45, reference_mean: 1.2, reference_std: 0.06, robust_z: 4.1 },
    ],
    series: [
      { t: 1800000090, score: 4.2, threshold: 12.6, current: 1.25, rpm: 1195 },
      { t: 1800000095, score: 19.4, threshold: 12.6, current: 2.45, rpm: 1020 },
    ],
    detector_meta: { architecture: '4-layer hybrid adaptive', model_version: 'torqva-anomaly-v2.0+ref-v1', score_definition: 'Subspace Mahalanobis squared deviation' },
    ...overrides,
  };
}

describe('Page 2 — AnomalyDetectionPage', () => {
  beforeEach(() => { window.localStorage.clear(); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it('renders active anomalies, heatmap, contributions, reference comparison and audience switcher without internal C1-C6 prose', async () => {
    const mockFetch = vi.fn(async (url, opts) => {
      const u = String(url);
      if (u.includes('/anomaly/state')) return ok(sampleState());
      if (u.includes('/diagnostics/sessions')) return ok([{ id: '20261128_0001_physical', mode: 'PHYSICAL', class: 'VERIFIED_PHYSICAL' }]);
      if (u.includes('/anomaly/sessions/') && opts?.method === 'POST') {
        return ok({ mode: 'PHYSICAL', session_id: '20261128_0001_physical', provenance_trust: 'VERIFIED_PHYSICAL', samples: 30, duration_s: 29, anomalies: [], series: [{ t: 1800000000, score: 1.1, current: 1.2 }], summary: { what: 'Clean recording', why: 'No rules fired.' } });
      }
      return ok({});
    });
    vi.stubGlobal('fetch', mockFetch);

    render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="diagnostics">
        <AnomalyDetectionPage mode="PHYSICAL" stream={{ snap: { handshake: true, origin: 'physical_device', telemetry_fresh: true, last_rx_unix: 100 } }} role="operator" go={() => {}} />
      </CopilotProvider>
    );

    expect(await screen.findByTestId('an2-detail')).toBeInTheDocument();
    expect(screen.getByTestId('an2-tile-score')).toHaveTextContent('19.40 / 12.60');
    expect(screen.getByTestId('anomaly-page').textContent).not.toMatch(/\bC[1-6]\b/);

    // TimeSeriesChart signal toggle and zoom buttons work without errors on default Live Anomaly View
    fireEvent.click(screen.getByRole('button', { name: 'Signal trajectory' }));
    expect(screen.getByLabelText('Select signal trajectory')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'Zoom in' })[0]);

    // Switch to Contributors & Regime tab to inspect channel contributions, matrix & reference table
    fireEvent.click(screen.getByRole('tab', { name: /Contributors & Regime/i }));
    expect(screen.getByTestId('an2-contributions')).toHaveTextContent('Motor current');
    expect(screen.getByTestId('an2-ref-table')).toHaveTextContent('2.45 A');

    // Clicking a heatmap cell surfaces selected deviation info
    fireEvent.click(screen.getByRole('gridcell', { name: /Motor current, 00:01:35/ }));
    expect(await screen.findByTestId('an2-heat-detail')).toHaveTextContent('4.10 σ');

    // Open AdvancedDisclosure to inspect correlation matrix, model internals & click a correlation cell
    fireEvent.click(screen.getByTestId('an2-advanced').querySelector('summary'));
    fireEvent.click(screen.getByRole('gridcell', { name: /Current, Speed/ }));
    expect(await screen.findByTestId('an2-corr-detail')).toHaveTextContent('-0.820');
    expect(screen.getByText(/torqva-anomaly-v2.0/)).toBeInTheDocument();

    // Switch to Signal & Model Details tab for historical analysis
    fireEvent.click(screen.getByRole('tab', { name: /Signal & Model Details/i }));

    // Historical analysis action triggers POST /anomaly/sessions/{sid}/analyze
    fireEvent.click(screen.getByTestId('an2-hist-run'));
    expect(await screen.findByTestId('an2-hist-result')).toHaveTextContent('Clean recording');
  });

  it('honestly shows waiting panel and unavailable score when disconnected in physical mode', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (String(url).includes('/anomaly/state')) return ok(sampleState({ online: false, anomalies: [], multivariate: { available: false, score: null, threshold: null, reason: 'Offline' }, overall: { state: 'WAITING_FOR_TELEMETRY', label: 'Waiting for telemetry', tone: 'off' } }));
      if (String(url).includes('/diagnostics/sessions')) return ok([]);
      return ok({});
    }));

    render(
      <CopilotProvider mode="PHYSICAL" device="" page="diagnostics">
        <AnomalyDetectionPage mode="PHYSICAL" stream={{ snap: { handshake: false } }} role="viewer" go={() => {}} />
      </CopilotProvider>
    );

    expect(await screen.findByTestId('layer-C1')).toHaveTextContent('WAITING FOR VALID PHYSICAL TELEMETRY');
    expect(screen.getByTestId('an2-tile-score')).toHaveTextContent('Unavailable');
    expect(screen.getByTestId('anomaly-page').textContent).not.toMatch(/%$/);
  });

  it('renders 400 Hz FIFO vibration, uncalibrated acoustic channels, 0-3000 rpm envelope, unfamiliar regime, and calibration readiness without C1-C6 prose', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (String(url).includes('/anomaly/state')) {
        return ok(sampleState({
          anomalies: [],
          operating_context: { operating_state: 'DRIVEN_STEADY', regime_key: 'high_speed', label: 'High speed (2000–3000 rpm)', in_startup_grace: false },
          overall: { state: 'MONITORING_UNREFERENCED', label: 'Rules pass; awaiting healthy reference', tone: 'info' },
          multivariate: { available: false, score: null, threshold: null, status: 'UNFAMILIAR_OPERATING_CONDITION', reason: 'Unfamiliar speed band' },
          reference: { state: 'NO_REFERENCE', detail: 'No reference yet', comparable: false },
          calibration_readiness: { state: 'COLLECTING', detail: '2 of 4 sessions' },
          signals: {
            vib_rms: { key: 'vib_rms', label: 'Vibration RMS', unit: 'g', source: 'DERIVED', value: 0.014 },
            vib_dom_freq: { key: 'vib_dom_freq', label: 'Vibration dominant frequency', unit: 'Hz', source: 'DERIVED', value: 49.2 },
            vib_o1: { key: 'vib_o1', label: 'Vibration at 1x shaft speed (RMS)', unit: 'g', source: 'DERIVED', value: 0.011 },
            sound_dbfs: { key: 'sound_dbfs', label: 'Acoustic level (relative uncalibrated)', unit: 'dBFS', source: 'MEASURED', value: -37.0 },
            sound_dom_freq: { key: 'sound_dom_freq', label: 'Acoustic dominant frequency', unit: 'Hz', source: 'MEASURED', value: 295.0 },
          },
          reference_comparison: [
            { signal: 'rpm', label: 'Shaft speed', unit: 'rpm', source: 'MEASURED', observed: 2950.0, rolling_median: null, reference_mean: null, reference_std: null, robust_z: null, basis: 'unfamiliar_operating_regime' },
          ],
        }));
      }
      if (String(url).includes('/diagnostics/sessions')) return ok([]);
      return ok({});
    }));

    render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="diagnostics">
        <AnomalyDetectionPage mode="PHYSICAL" stream={{ snap: { handshake: true, origin: 'physical_device', telemetry_fresh: true, last_rx_unix: 100 } }} role="operator" go={() => {}} />
      </CopilotProvider>
    );

    expect(await screen.findByTestId('an2-tile-state')).toHaveTextContent('0–3000 rpm envelope');
    expect(screen.getByTestId('an2-tile-ref')).toHaveTextContent(/calibration Collecting/i);
    expect(screen.getByTestId('anomaly-page').textContent).not.toMatch(/\bC[1-6]\b/);

    fireEvent.click(screen.getByRole('button', { name: 'Signal trajectory' }));
    const sel = screen.getByLabelText('Select signal trajectory');
    expect(sel.textContent).toContain('400 Hz FIFO Vibration RMS');
    expect(sel.textContent).toContain('INMP441 Acoustic (uncalibrated)');

    fireEvent.click(screen.getByRole('tab', { name: /Contributors & Regime/i }));
    expect(screen.getByTestId('an2-ref-table')).toHaveTextContent('Unfamiliar regime');

    fireEvent.click(screen.getByRole('tab', { name: /Signal & Model Details/i }));
    const pageText = screen.getByTestId('anomaly-page').textContent;
    expect(pageText).toContain('vib_rms');
    expect(pageText).toContain('vib_dom_freq');
    expect(pageText).toContain('vib_o1');
    expect(pageText).toContain('sound_dbfs (uncalibrated)');
    expect(pageText).toContain('sound_dom_freq (uncalibrated)');
  });
});

describe('Page 2 — which detector the result came from', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it('shows the backend authority explanation and no internal stage codes', async () => {
    const authority = { mode: 'PHYSICAL', online: true, detector: 'page2_layers_a_to_d', explanation: 'In PHYSICAL mode the four detection layers on this page are the only anomaly detector: the simulation detector does not run on physical telemetry.' };
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      const u = String(url);
      if (u.includes('/anomaly/state')) return ok(sampleState({ authority }));
      if (u.includes('/diagnostics/sessions')) return ok([]);
      return ok({});
    }));
    render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="diagnostics">
        <AnomalyDetectionPage mode="PHYSICAL" stream={{ snap: { handshake: true, origin: 'physical_device', telemetry_fresh: true, last_rx_unix: 100 } }} role="operator" go={() => {}} />
      </CopilotProvider>
    );
    const note = await screen.findByTestId('an2-authority');
    expect(note).toHaveTextContent(/only anomaly detector/);
    expect(note).toHaveTextContent(/draws it/);
    expect(note.getAttribute('data-detector')).toBe('page2_layers_a_to_d');
    expect(screen.getByTestId('anomaly-page').textContent).not.toMatch(/\bC[1-6]\b/);
  });

  it('in Simulation shows insufficient evidence as no verdict, and lists supporting observations apart from the result', async () => {
    const state = sampleState({
      mode: 'SIMULATION', anomalies: [],
      overall: { state: 'INSUFFICIENT_EVIDENCE', label: 'Insufficient evidence to assess this run', tone: 'info' },
      summary: { what: 'Insufficient evidence to assess this run', why: 'This run is outside the conditions the active simulation detector was fitted on.', next: '', limitations: [] },
      supporting_observations: [{ signature: 'ANOMALY_STAT_RPM', title: 'Speed deviates', deviation: '6.0 sigma', layer: 'Layer B (Statistical)', operational: false }],
    });
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      const u = String(url);
      if (u.includes('/anomaly/state')) return ok(state);
      if (u.includes('/diagnostics/sessions')) return ok([]);
      return ok({});
    }));
    render(
      <CopilotProvider mode="SIMULATION" device="SIM" page="diagnostics">
        <AnomalyDetectionPage mode="SIMULATION" stream={{ snap: {} }} role="operator" go={() => {}} />
      </CopilotProvider>
    );
    expect(await screen.findByTestId('an2-supporting')).toHaveTextContent(/1 supporting observation\(s\), not the operational result/);
    const page = screen.getByTestId('anomaly-page').textContent;
    expect(page).toContain('No verdict: the active detector cannot assess this run.');
    expect(page).toContain('No verdict for this run');
    expect(page).not.toContain('No anomaly detected');
    expect(page).not.toContain('No rule, statistical, or drift alerts active');
    expect(page).not.toContain('No anomaly alerts are currently active');
    expect(screen.queryByTestId('an2-item-ANOMALY_STAT_RPM')).toBeNull();
  });
});
