import React from 'react';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { ActionRecommendationsPage } from '../pages/interventions/ActionRecommendationsPage.jsx';
import { CopilotProvider } from '../shared/copilot/Copilot.jsx';

const ok = (body) => ({ ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body) });

function sampleRecState(overrides = {}) {
  return {
    mode: 'PHYSICAL',
    online: true,
    generated_at: 1800000100,
    device_id: 'RIG-1',
    session_id: '20261129_020000_physical',
    active_incident_id: 'PHY-INC-0001',
    overall: { state: 'RECOMMENDATIONS_AVAILABLE', label: '3 corrective / investigative option(s) ranked', tone: 'warn' },
    situation: {
      what: 'Inspect cooling airflow, heatsink & sustained thermal rise',
      why: 'For PHY-INC-0001: Sustained heating approaches 50 C diagnostic warning.',
      next: 'Heating rate flattens below 50 C.',
      uncertain: 'Predicted scenario benefits are exploratory due to weak thermal interval calibration.',
    },
    calibration: {
      level: 'CALIBRATION_INSUFFICIENT',
      physically_calibrated: false,
      calibration_insufficient: true,
      uncertainty_type: 'MODEL_DISPERSION_ESTIMATE',
      uncertainty_status: 'CALIBRATION_PENDING',
      observed_thermal_coverage: 0.091,
      verified_forecast_count: 11,
      reasons: ['Observed thermal prediction-interval coverage is 9.1% across 11 verification points.'],
      summary_note: 'Predicted scenario benefits are exploratory/conditional due to incomplete or weak forecast interval calibration.',
    },
    recommendations: [
      {
        recommendation_id: 'REC-PHY-0001',
        key: 'inspect_cooling_thermal',
        version: 1,
        rank: 1,
        ranking_score: 0.84,
        category: 'thermal_management',
        title: 'Inspect cooling airflow, heatsink & sustained thermal rise',
        explanation: 'Check fan airflow, heatsink seating, and ventilation.',
        rationale: 'Reversible inspection under sustained thermal trend.',
        supporting_evidence: ['Housing temp 51.8 C (warn 50 C)', 'Heating rate +1.8 C/min'],
        contradicting_evidence: [],
        missing_evidence: [],
        limitations: ['Weak thermal interval calibration (9.1% coverage).'],
        verification_criteria: ['Heating rate stabilizes below 50 C.'],
        model_applicability: 'SUPPORTED_INSPECTION',
        execution_eligibility: 'PASSIVE_SAFE',
        evidence_quality: 'high',
        effort: 'Low',
        reversibility: 'Fully reversible',
        disruption: 'Minimal',
        status: 'available_for_review',
        comparable_with: [],
        ranking_rationale: 'Rank #1 (supported inspection, score 0.84).',
        ranking_breakdown: {
          evidence_relevance: { score: 0.90, weight: 0.28, weighted_contribution: 0.252 },
          expected_improvement: { score: null, weight: 0.20, weighted_contribution: null, note: 'Unavailable' },
          forecast_reliability: { score: 0.35, weight: 0.14, weighted_contribution: 0.049 },
        },
        incident_id: 'PHY-INC-0001',
      },
      {
        recommendation_id: 'REC-PHY-0002',
        key: 'hypothetical_reduce_demand',
        version: 1,
        rank: 2,
        ranking_score: 0.62,
        category: 'hypothetical_adjustment',
        title: 'Compare hypothetical speed reduction (1050 rpm)',
        explanation: 'Passive counterfactual scenario comparison; never commands physical motor.',
        rationale: 'Exploratory thermal reduction comparison.',
        supporting_evidence: ['Page 3 scenario WIF-PHY-REDUCE_DEMAND (-6.4 C exploratory)'],
        contradicting_evidence: [],
        missing_evidence: ['Validated physical outcome model'],
        limitations: ['Not validated physically.'],
        verification_criteria: ['Verify recovery in fresh post-intervention telemetry.'],
        model_applicability: 'PHYSICAL_EXECUTION_NOT_VALIDATED',
        execution_eligibility: 'PHYSICAL_EXECUTION_NOT_VALIDATED',
        evidence_quality: 'high',
        effort: 'Manual control decision',
        reversibility: 'Reversible',
        disruption: 'Throughput reduction',
        status: 'available_for_review',
        expected_benefit: { delta_housing_c: -6.4, lo_housing_c: 42.1, hi_housing_c: 48.7, calibrated: false },
        whatif_ref: { scenario_id: 'WIF-PHY-REDUCE_DEMAND' },
        incident_id: 'PHY-INC-0001',
      },
    ],
    selected_recommendation_id: 'REC-PHY-0001',
    comparison_matrix: {
      rows: ['Inspect cooling airflow', 'Compare hypothetical speed reduction'],
      row_ids: ['REC-PHY-0001', 'REC-PHY-0002'],
      columns: ['Evidence relevance', 'Expected temp effect'],
      values: [[0.9, null], [0.58, 0.22]],
      cell_notes: [['Norm 0.90', 'Unavailable (neutral)'], ['Norm 0.58', 'Exploratory delta -6.40 C']],
      scale_note: 'Normalized criteria [0-1]; — indicates unavailable value',
    },
    evidence_heatmap: {
      rows: ['RPM', 'Housing temperature'],
      columns: ['Data quality', 'Anomaly z-mag'],
      values: [[1.0, 0.2], [1.0, 0.95]],
    },
    whatif_comparison: {
      available: true,
      contract: 'page4-whatif-contract-v1',
      horizon_s: 60,
      calibration_insufficient: true,
      scenarios: [
        {
          scenario_id: 'WIF-PHY-CONTINUE_CURRENT',
          label: 'Continue current',
          comparison_eligible: true,
          end_values: { housing: 55.2 },
          predicted_differences: { delta_housing_c: 0.0, delta_current_a: 0.0 },
          uncertainty: { lo_housing: [52.0, 58.4] },
        },
        {
          scenario_id: 'WIF-PHY-REDUCE_DEMAND',
          label: 'Reduce speed / demand',
          comparison_eligible: false,
          end_values: { housing: 48.8 },
          predicted_differences: { delta_housing_c: -6.4, delta_current_a: -0.9 },
          uncertainty: { lo_housing: [42.1, 48.7], hi_housing: [45.0, 52.0] },
        },
      ],
    },
    sensor_quality: { completeness_pct: 100.0, missing_signals: [], stale_signals: [] },
    decision_summary: {
      available_options: 2,
      highest_priority_title: 'Inspect cooling airflow, heatsink & sustained thermal rise',
      highest_priority_category: 'thermal_management',
      selected_status: 'available_for_review',
      latest_intervention: null,
      pending_verification_count: 0,
    },
    interventions: [],
    decision_history: [],
    recommendation_history: [],
    timeline: [{ id: 'REC-EV-PHY-0001', at: 1800000100, kind: 'recommendation_generated', summary: 'Generated REC-PHY-0001' }],
    ...overrides,
  };
}

describe('Page 4 — ActionRecommendationsPage', () => {
  beforeEach(() => { window.localStorage.clear(); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it('renders offline disconnected waiting state with restore recommendation and zero hardware calls', async () => {
    const fetchSpy = vi.fn(async (url) => {
      if (url.includes('/recommendations/state')) {
        return ok(sampleRecState({
          online: false,
          overall: { state: 'WAITING_FOR_TELEMETRY', label: 'Waiting for telemetry', tone: 'off' },
          situation: {
            what: 'Live telemetry unavailable',
            why: 'Device disconnected or stale.',
            next: 'Restore device telemetry & inspect last incident',
            uncertain: 'Live motor state cannot be verified while telemetry is absent or stale.',
          },
          recommendations: [{
            recommendation_id: 'REC-PHY-0001',
            key: 'restore_communication',
            rank: 1,
            ranking_score: 0.91,
            category: 'sensor_communication',
            title: 'Restore device telemetry & inspect last incident',
            explanation: 'Live telemetry is unavailable.',
            rationale: 'Restore link first.',
            supporting_evidence: ['Device disconnected'],
            missing_evidence: ['Fresh telemetry'],
            limitations: ['Do not infer recovery from stale state.'],
            verification_criteria: ['Fresh telemetry resumes'],
            model_applicability: 'SUPPORTED_EVIDENCE_COLLECTION',
            execution_eligibility: 'PASSIVE_SAFE',
            evidence_quality: 'unavailable',
            effort: 'Low',
            reversibility: 'Non-intrusive',
            disruption: 'None',
            status: 'available_for_review',
          }],
        }));
      }
      return ok({});
    });
    vi.stubGlobal('fetch', fetchSpy);

    render(
      <CopilotProvider mode="PHYSICAL" page="interventions">
        <ActionRecommendationsPage mode="PHYSICAL" stream={{ snap: { connection: 'DISCONNECTED', handshake: false } }} role="viewer" />
      </CopilotProvider>,
    );

    expect(await screen.findByTestId('rc4-sit-what')).toHaveTextContent(/Live telemetry unavailable|Restore device telemetry/i);
    expect(screen.getByTestId('rc4-opt-restore_communication')).toBeInTheDocument();
    expect(fetchSpy.mock.calls.some(([u]) => String(u).includes('/device/commands'))).toBe(false);
    expect(screen.getByTestId('recommendations-page').textContent.match(/(?<!°)\bC[1-6]\b/g)).toBeNull();
  });

  it('supports option selection, weak-calibration display, decision accept, intervention handover, matrix clicks & filtering', async () => {
    const fetchSpy = vi.fn(async (url) => {
      if (url.includes('/recommendations/state')) return ok(sampleRecState());
      if (url.includes('/decide')) {
        return ok({
          recommendation: { ...sampleRecState().recommendations[0], status: 'accepted' },
          receipt: { decision_id: 'DEC-PHY-0001', action: 'accept' },
        });
      }
      if (url.includes('/recommendations/interventions')) {
        return ok({
          intervention: { intervention_id: 'INT-PHY-0001', execution_state: 'OPERATOR_REPORTED', execution_provenance: 'OPERATOR_REPORTED', verification_status: 'pending_recovery_verification' },
          handover_contract: { contract_version: 'page6-intervention-contract-v1', intervention_id: 'INT-PHY-0001', pre_intervention_window: { sample_count: 25, window_span_s: 25.0 }, verification_status: 'pending_recovery_verification', learning_eligible: false },
        });
      }
      if (url.includes('/recommendations/what-if')) {
        return ok(sampleRecState().whatif_comparison);
      }
      return ok({});
    });
    vi.stubGlobal('fetch', fetchSpy);

    render(
      <CopilotProvider mode="PHYSICAL" page="interventions">
        <ActionRecommendationsPage mode="PHYSICAL" stream={{ snap: { connection: 'CONNECTED', handshake: true, origin: 'physical_device', telemetry_fresh: true, last_rx_unix: 1800000100 } }} role="operator" />
      </CopilotProvider>,
    );

    expect(await screen.findByTestId('rc4-tile-calib')).toHaveTextContent(/Insufficient/i);
    expect(screen.getByTestId('rc4-tile-calib')).toHaveTextContent(/9.1%/);

    // Browsing/selecting an option is strictly read-only (zero POST /decide calls)
    fireEvent.click(screen.getByTestId('rc4-opt-hypothetical_reduce_demand'));
    expect(fetchSpy.mock.calls.some(([u]) => String(u).includes('/decide'))).toBe(false);
    fireEvent.click(screen.getByTestId('rc4-opt-inspect_cooling_thermal'));

    // Switch to Evidence & Trade-Offs tab to inspect counterfactuals, signed direction & matrix cells
    fireEvent.click(screen.getByRole('tab', { name: /Evidence & Trade-Offs/i }));
    expect(screen.getByTestId('rc4-whatif-table')).toHaveTextContent('-6.40 °C');
    expect(screen.getByTestId('rc4-tradeoff-viz')).toHaveTextContent('Cooling');

    // Click decision comparison matrix cell (unavailable benefit cell)
    const cells = screen.getByTestId('rc4-matrix-wrap').querySelectorAll('[role="gridcell"]');
    fireEvent.click(cells[1]);
    await waitFor(() => expect(screen.getByTestId('rc4-matrix-cell-detail')).toHaveTextContent(/Unavailable \(neutral/i));

    // Switch back to Recommended Actions & Log tab and accept top recommendation
    fireEvent.click(screen.getByRole('tab', { name: /Recommended Actions & Log/i }));
    fireEvent.click(screen.getByTestId('rc4-btn-accept'));
    expect(await screen.findByTestId('rc4-dec-banner')).toHaveTextContent('DEC-PHY-0001');

    // Record intervention -> builds page6-intervention-contract-v1 handover
    fireEvent.change(screen.getByTestId('rc4-iv-desc'), { target: { value: 'Cleaned fan grille and checked mounting bolts' } });
    fireEvent.click(screen.getByTestId('rc4-iv-submit'));
    expect(await screen.findByTestId('rc4-iv-recorded')).toHaveTextContent('INT-PHY-0001');
    expect(screen.getByTestId('rc4-handover-preview')).toHaveTextContent('page6-intervention-contract-v1');

    // Zero hardware command calls and zero leaked C1..C6 prose
    expect(fetchSpy.mock.calls.some(([u]) => String(u).includes('/device/commands'))).toBe(false);
    expect(screen.getByTestId('recommendations-page').textContent.match(/(?<!°)\bC[1-6]\b/g)).toBeNull();
  }, 15000);
});
