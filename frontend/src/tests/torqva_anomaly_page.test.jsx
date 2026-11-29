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
    expect(screen.getByTestId('an2-contributions')).toHaveTextContent('Motor current');
    expect(screen.getByTestId('an2-ref-table')).toHaveTextContent('2.45 A');
    expect(screen.getByTestId('anomaly-page').textContent).not.toMatch(/\bC[1-6]\b/);

    // Clicking a heatmap cell surfaces selected deviation info
    fireEvent.click(screen.getByRole('gridcell', { name: /Motor current, 00:01:35/ }));
    expect(await screen.findByTestId('an2-heat-detail')).toHaveTextContent('4.10 σ');

    // Clicking a correlation cell surfaces Pearson r readout
    fireEvent.click(screen.getByRole('gridcell', { name: /Current, Speed/ }));
    expect(await screen.findByTestId('an2-corr-detail')).toHaveTextContent('-0.820');

    // TimeSeriesChart signal toggle and zoom buttons work without errors
    fireEvent.click(screen.getByRole('button', { name: 'Signal trajectory' }));
    expect(screen.getByLabelText('Select signal trajectory')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'Zoom in' })[0]);

    // Switching level to Engineer exposes model metadata pills
    fireEvent.click(screen.getByTestId('an2-level-engineer'));
    expect(screen.getByText(/torqva-anomaly-v2.0/)).toBeInTheDocument();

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
});
