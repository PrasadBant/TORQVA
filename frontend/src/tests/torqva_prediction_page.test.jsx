import React from 'react';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { FailurePredictionPage } from '../pages/predictions/FailurePredictionPage.jsx';
import { CopilotProvider } from '../shared/copilot/Copilot.jsx';

const ok = (body) => ({ ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body) });

function samplePredState(overrides = {}) {
  return {
    mode: 'PHYSICAL',
    online: true,
    generated_at: 1800000100,
    device_id: 'RIG-1',
    session_id: '20261129_010000_physical',
    requested_horizon_s: 60,
    recommended_horizon_s: 60,
    max_supported_horizon_s: 120,
    history_span_s: 65.0,
    history_samples: 66,
    supported_horizons: [10, 30, 60, 300, 900],
    overall: { state: 'WARNING_PREDICTED', label: 'Potential threshold crossing predicted', tone: 'warn' },
    summary: {
      what: 'Potential crossing in housing temperature (~+45 s)',
      why: 'Housing trajectory approaches 60 C under current current draw based on calibrated 1st-order thermal RC.',
      next: 'Inspect uncertainty bounds or compare passive what-if cooling scenarios.',
      limitations: ['Physical interval coverage calibration is pending empirical forecast residuals; bounds are not guaranteed 90% coverage.'],
    },
    forecasts: {
      housing: {
        forecast_id: 'PRED-PHY-0001',
        device_id: 'RIG-1',
        session_id: '20261129_010000_physical',
        mode: 'PHYSICAL',
        signal: 'housing',
        label: 'Housing temperature',
        unit: '°C',
        available: true,
        observed_now: 53.2,
        observed_source: 'MEASURED',
        requested_horizon_s: 60,
        effective_horizon_s: 60,
        horizon_steps_s: [5, 10, 15, 20, 30, 45, 60],
        target_timestamps: [1800000105, 1800000110, 1800000115, 1800000120, 1800000130, 1800000145, 1800000160],
        central: [53.8, 54.4, 55.1, 55.9, 57.6, 60.1, 62.4],
        lo: [53.3, 53.7, 54.2, 54.8, 56.1, 58.1, 59.9],
        hi: [54.3, 55.1, 56.0, 57.0, 59.1, 62.1, 64.9],
        method: 'Calibrated 1st-order thermal RC',
        model_used: 'Calibrated 1st-order thermal RC',
        model_version: 'torqva-thermal-rc-v2',
        reference_version: 'v1',
        operating_assumptions: 'Steady driven operation (~1,500 rpm)',
        uncertainty_status: 'CALIBRATION_PENDING',
        validation_status: 'UNVALIDATED_EXTRAPOLATION',
        readiness: 'LIMITED_PHYSICAL',
        limitations: ['Bounds widen over time and await empirical calibration residuals.'],
        threshold_check: { state: 'CENTRAL_CROSSING', applicable_limit: 60.0, crossing_h_s: 45, band_crossing_h_s: 40, note: 'Central trajectory crosses 60 °C at +45 s.' },
      },
      accel_variability: {
        forecast_id: 'PRED-PHY-0002',
        signal: 'accel_variability',
        label: 'Acceleration std-dev',
        unit: 'g',
        available: true,
        observed_now: 0.04,
        observed_source: 'MEASURED',
        requested_horizon_s: 60,
        effective_horizon_s: 60,
        horizon_steps_s: [5, 10, 15, 20, 30, 45, 60],
        target_timestamps: [1800000105, 1800000110, 1800000115, 1800000120, 1800000130, 1800000145, 1800000160],
        central: [0.04, 0.041, 0.041, 0.042, 0.042, 0.043, 0.044],
        lo: [0.02, 0.02, 0.02, 0.02, 0.02, 0.02, 0.02],
        hi: [0.06, 0.06, 0.06, 0.065, 0.068, 0.07, 0.072],
        method: 'Persistence with empirical floor',
        model_used: 'Persistence',
        model_version: 'torqva-stat-v2',
        uncertainty_status: 'CALIBRATION_PENDING',
        validation_status: 'STATISTICAL_ONLY',
        readiness: 'LIMITED_PHYSICAL',
        limitations: ['ADXL345 acceleration magnitude variability (std-dev), not vibration RMS.'],
        threshold_check: { state: 'NO_THRESHOLD_CONFIGURED', applicable_limit: null, note: 'No limit' },
      },
    },
    warnings: [
      {
        id: 'PWRN-PHY-0001',
        signature: 'WARN_PRED_HOUSING',
        signal: 'housing',
        label: 'Housing temperature',
        unit: '°C',
        forecast_id: 'PRED-PHY-0001',
        crossing_type: 'CENTRAL_CROSSING',
        severity: 'warn',
        estimated_crossing_h_s: 45,
        estimated_crossing_at: 1800000145,
        applicable_threshold: 60.0,
        supporting_measurement: 53.2,
        uncertainty_status: 'CALIBRATION_PENDING',
        assumptions: 'Steady driven operation (~1,500 rpm)',
        anomaly_id: 'ANOM-PHY-0001',
        incident_id: 'PHY-INC-0001',
        summary: 'Central trajectory crosses 60 °C at +45 s.',
        state: 'newly_generated',
      },
    ],
    active_warnings_count: 1,
    earliest_crossing_h_s: 45,
    risk_heatmap: {
      rows: [{ key: 'housing', label: 'Housing temperature', unit: '°C', limit: 60.0 }],
      columns: ['+5s', '+15s', '+30s', '+60s'],
      cells: [[0.89, 0.92, 0.96, 1.04]],
      metric: 'Ratio of predicted value to applicable warning limit (1.0 = limit)',
    },
    reliability: {
      total_stored: 1,
      verified_count: 1,
      assumption_changed_count: 0,
      by_signal: [
        { signal: 'housing', label: 'Housing temperature', unit: '°C', count: 1, mae: 0.42, rmse: 0.51, bias: -0.12, persistence_mae: 0.78, skill_vs_persistence: 0.46, observed_coverage: 0.91 },
      ],
    },
    history: [
      {
        forecast_id: 'PRED-PHY-0000',
        signal: 'housing',
        label: 'Housing temperature',
        unit: '°C',
        issue_t: 1800000000,
        horizon_s: 30,
        verification_status: 'verified',
        mae: 0.42,
        rmse: 0.51,
        bias: -0.12,
        persistence_mae: 0.78,
        observed_coverage: 0.91,
        assumption_changed: false,
        method: 'Calibrated 1st-order thermal RC',
        verified_rows: [{ horizon_s: 10, observed: 51.8, predicted: 51.4, lo: 50.8, hi: 52.0, error: 0.4, abs_error: 0.4, covered: true }],
      },
    ],
    rul_support: { supported: false, reason: 'No validated component degradation model exists.' },
    model_meta: { architecture: 'Hybrid Statistical + Thermal RC + Uncertainty', model_version: 'torqva-pred-v2.0', anomaly_context_count: 1 },
    ...overrides,
  };
}

describe('Page 3 — FailurePredictionPage', () => {
  beforeEach(() => { window.localStorage.clear(); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it('renders offline disconnected waiting state with honest layer-C2 panel and historical backtest option', async () => {
    const fetchSpy = vi.fn(async (url) => {
      if (url.includes('/prediction/state')) return ok(samplePredState({ online: false, forecasts: {}, warnings: [], active_warnings_count: 0, overall: { state: 'WAITING_FOR_TELEMETRY', label: 'Waiting for telemetry', tone: 'off' } }));
      if (url.includes('/anomaly/state')) return ok({ series: [] });
      if (url.includes('/diagnostics/sessions')) return ok([{ id: '20261129_0001_phys', mode: 'PHYSICAL', class: 'UNVERIFIED_BENCH', sample_count: 80 }]);
      return ok({});
    });
    vi.stubGlobal('fetch', fetchSpy);

    render(
      <CopilotProvider mode="PHYSICAL" page="predictions">
        <FailurePredictionPage mode="PHYSICAL" stream={{ snap: { connection: 'DISCONNECTED', handshake: false } }} role="viewer" />
      </CopilotProvider>,
    );

    const c2 = await screen.findByTestId('layer-C2');
    expect(c2).toHaveTextContent('WAITING FOR VALID PHYSICAL TELEMETRY');
    expect(c2.textContent).not.toMatch(/SIMULATED|%/);
    expect(screen.getByTestId('pr3-bt-select')).toBeInTheDocument();
  });

  it('supports horizons, warnings, risk heatmap click, passive what-if studio, verification, backtest and zero C1-C6 prose', async () => {
    const fetchSpy = vi.fn(async (url) => {
      if (url.includes('/prediction/state')) return ok(samplePredState());
      if (url.includes('/anomaly/state')) return ok({ series: [{ t: 1800000090, housing: 52.0 }, { t: 1800000100, housing: 53.2 }] });
      if (url.includes('/diagnostics/sessions')) return ok([{ id: '20261129_0001_phys', mode: 'PHYSICAL', class: 'UNVERIFIED_BENCH', sample_count: 80 }]);
      if (url.includes('/prediction/what-if')) {
        return ok({
          available: true, mode: 'PHYSICAL', horizon_s: 60,
          initial_state: { rpm: 1500, current: 2.5, housing: 53.2, power: 60.0 },
          scenarios: [
            { scenario_id: 'WIF-1', scenario_type: 'continue_current', label: 'Continue current', provenance: 'PREDICTED (PHYSICAL THERMAL RC)', comparison_eligible: true, assumptions: { target_rpm: 1500 }, steps_s: [10, 60], trajectories: { housing: [54.0, 62.4], rpm: [1500, 1500], current: [2.5, 2.5], power: [60, 60] }, predicted_differences: { delta_housing_c: 0.0 }, predicted_energy_j: 3600, warnings: ['Over 60C'] },
            { scenario_id: 'WIF-2', scenario_type: 'stop_cool', label: 'Stop drive', provenance: 'PREDICTED (PHYSICAL THERMAL RC)', comparison_eligible: true, assumptions: { target_rpm: 0 }, steps_s: [10, 60], trajectories: { housing: [53.1, 51.4], rpm: [120, 0], current: [0.05, 0.05], power: [1.2, 1.2] }, predicted_differences: { delta_housing_c: -11.0 }, predicted_energy_j: 72, warnings: [] },
          ],
        });
      }
      if (url.includes('/backtest')) {
        return ok({
          mode: 'PHYSICAL', session_id: '20261129_0001_phys', horizon_s: 30, evaluated: 12,
          summary: { what: 'Rolling-origin backtest (+30 s) across 80 s of telemetry.' },
          by_signal: [{ signal: 'housing', label: 'Housing temperature', unit: '°C', horizon_s: 30, origins: 12, mae: 0.38, persistence_mae: 0.72, skill_vs_persistence: 0.47, observed_coverage: 0.92 }],
          points: [{ t: 20, observed: 30.1, predicted: 30.0 }, { t: 40, observed: 31.2, predicted: 31.0 }],
        });
      }
      if (url.includes('/copilot/ask')) return ok({ mode: 'deterministic', text: 'Grounded forecast answer', model: 'deterministic', evidence: [] });
      return ok({});
    });
    vi.stubGlobal('fetch', fetchSpy);

    render(
      <CopilotProvider mode="PHYSICAL" page="predictions">
        <FailurePredictionPage mode="PHYSICAL" stream={{ snap: { connection: 'CONNECTED', handshake: true, origin: 'physical_device', telemetry_fresh: true, t: 1800000100 } }} role="operator" />
      </CopilotProvider>,
    );

    expect(await screen.findByTestId('pr3-what')).toHaveTextContent(/Potential crossing in housing temperature/);
    expect(screen.getByTestId('pr3-rul-guard')).toHaveTextContent(/Unsupported.*degradation model/i);

    // Horizon switch & target switch
    fireEvent.click(screen.getByTestId('pr3-h-300'));
    await waitFor(() => expect(fetchSpy.mock.calls.some(([u]) => String(u).includes('horizon_s=300'))).toBe(true));

    fireEvent.click(screen.getByTestId('pr3-tgt-accel_variability'));
    expect(screen.getByTestId('pr3-limitations')).toHaveTextContent(/not vibration RMS/i);

    // Risk heatmap cell click
    fireEvent.click(screen.getByTestId('pr3-heatmap-wrap').querySelector('[role="gridcell"]'));
    await waitFor(() => expect(screen.getByTestId('pr3-heat-detail')).toHaveTextContent(/× limit/i));

    // Passive What-If run
    fireEvent.click(screen.getByTestId('pr3-wf-run'));
    expect(await screen.findByTestId('pr3-wf-table')).toHaveTextContent('Stop drive');
    expect(screen.getByTestId('pr3-wf-table')).toHaveTextContent('-11.00 °C');

    // Verification & reliability
    expect(screen.getByTestId('pr3-verify-detail')).toHaveTextContent('0.400');
    expect(screen.getByTestId('pr3-reliability')).toHaveTextContent('0.42');
    expect(screen.getByTestId('pr3-reliability')).toHaveTextContent('0.46');

    // Rolling-origin session backtest
    await waitFor(() => expect(screen.getByTestId('pr3-bt-run')).toBeEnabled());
    fireEvent.click(screen.getByTestId('pr3-bt-run'));
    expect(await screen.findByTestId('pr3-bt-result')).toHaveTextContent('0.38');

    // Zero leaked C1..C6 prose (ignore concatenated table cells like '°C2.50 A')
    const bodyText = screen.getByTestId('prediction-page').textContent;
    expect(bodyText.match(/(?<!°)\bC[1-6]\b/g)).toBeNull();
  });
});
