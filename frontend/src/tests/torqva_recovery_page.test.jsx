import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { RecoveryVerificationPage } from '../pages/recovery/RecoveryVerificationPage.jsx';
import { api } from '../shared/api.js';
import { getAnalysisContext, resetAnalysisContext, setAnalysisContext } from '../shared/IntelligenceWorkspace.jsx';

const MOCK_RECOVERED_STATE = {
  mode: 'PHYSICAL',
  generated_at: 1800000100,
  online: true,
  device_id: 'RIG-1',
  session_id: 'phys-live',
  overall: {
    verdict: 'RECOVERED',
    label: 'Recovery criteria met on comparable loaded run — monitor for sustained recurrence',
    tone: 'ok',
    attribution_scope: 'operator_reported_comparable',
  },
  summary: {
    what: 'All mandatory post-intervention criteria passed against pre-baseline and healthy ref v1',
    why: 'Current settled from 2.85 A to 1.06 A and speed restored to 1802 rpm at 50% duty.',
    changed: 'Current -1.79 A · Gap closure 99% · No Page 2 recurrence',
    next: 'Continue passive monitoring for long-term recurrence.',
  },
  selected_intervention_id: 'INT-PHY-0001',
  interventions: [
    {
      intervention_id: 'INT-PHY-0001',
      source: 'page4_intervention',
      category: 'mechanical_resistance',
      action_description: 'Aligned coupling & cleaned bearing drag',
      actual_intervention_at: 1800000030,
      execution_state: 'EXECUTED',
      execution_provenance: 'OPERATOR_REPORTED',
    },
  ],
  investigation_snapshot: {
    snapshot_id: 'HO-PHY-0001',
    hypothesis_title: 'Increased mechanical resistance or shaft drag',
    hypothesis_status: 'SUPPORTED',
    confirmation_provenance: 'UNCONFIRMED',
  },
  current_record: {
    recovery_id: 'REC-PHY-0001',
    intervention_id: 'INT-PHY-0001',
    incident_id: 'PHY-INC-0001',
    verdict: 'RECOVERED',
    evaluated_at: 1800000100,
    record_version: 1,
    evidence_digest: 'sha256:abc123',
    execution_provenance: 'OPERATOR_REPORTED',
    comparability: {
      classification: 'COMPARABLE',
      comparable: true,
      reasons: ['Duty 50% matched before and after intervention.'],
    },
    pre_window: { start_t: 1800000000, end_t: 1800000028, n_samples: 18 },
    post_window: { start_t: 1800000038, end_t: 1800000100, n_samples: 60 },
  },
  stages: {
    immediate: { state: 'PASSED', detail: 'Current and speed normalized within 20s' },
    sustained: { state: 'PASSED', detail: 'Steady stability verified over 60s window' },
    long_term: { state: 'MONITORING', detail: 'Long-term recurrence tracking active' },
  },
  before_after: [
    {
      signal: 'current',
      label: 'Motor Current',
      unit: 'A',
      provenance: 'MEASURED',
      before: { n: 18, n_eff: 12.4, median: 2.85, iqr: 0.14, mad: 0.05 },
      after: { n: 60, n_eff: 41.2, median: 1.06, iqr: 0.04, mad: 0.02, slope_per_min: -0.01 },
      abs_delta_median: -1.79,
      pct_delta_median: -62.8,
      reference_median: 1.05,
      reference_gap_closure: 0.994,
    },
    {
      signal: 'rpm',
      label: 'Shaft Speed',
      unit: 'rpm',
      provenance: 'MEASURED',
      before: { n: 18, n_eff: 11.0, median: 1340, iqr: 35, mad: 14 },
      after: { n: 60, n_eff: 45.0, median: 1802, iqr: 10, mad: 4, slope_per_min: 0.4 },
      abs_delta_median: 462,
      pct_delta_median: 34.5,
      reference_median: 1800,
      reference_gap_closure: 1.004,
    },
  ],
  three_way_comparison: {
    available: true,
    reference_version: 1,
    reference_provenance: 'MEASURED',
    signals: [
      { signal: 'current', label: 'Motor Current', unit: 'A', pre_median: 2.85, post_median: 1.06, reference_median: 1.05, reference_tol: 0.15, gap_closure: 0.994, still_elevated: false, n_eff_post: 41.2, provenance: 'MEASURED' },
      { signal: 'rpm', label: 'Shaft Speed', unit: 'rpm', pre_median: 1340, post_median: 1802, reference_median: 1800, reference_tol: 35, gap_closure: 1.004, still_elevated: false, n_eff_post: 45.0, provenance: 'MEASURED' },
    ],
  },
  criteria: [
    {
      criterion_id: 'CRIT-CUR-DEMAND',
      name: 'Abnormal current demand reduction',
      signal: 'current',
      direction: 'decrease_to_regime',
      unit: 'A',
      mandatory: true,
      status: 'PASSED',
      observed_before: 2.85,
      observed_after: 1.06,
      reference_value: 1.05,
      effect: -1.79,
      rationale: 'Current dropped from 2.85 A to 1.06 A matching healthy baseline 1.05 A.',
    },
  ],
  heatmap: {
    rows: ['Motor Current', 'Shaft Speed'],
    columns: ['Immediate delta', 'Healthy gap', 'Sustained trend'],
    values: [[0.92, 0.99, 0.85], [0.88, 0.99, 0.9]],
    cell_notes: [
      ['Current normalized by -1.79 A', 'Gap closure 99%', 'Steady'],
      ['Speed recovered +462 rpm', 'Matched 1800 rpm ref', 'Steady'],
    ],
  },
  predicted_vs_actual: {
    available: true,
    expected_benefit: 'Expected current drop ~1.5 A if mechanical drag is relieved',
    rows: [
      { signal: 'Motor Current', expected_label: 'Drop to ~1.2 A', actual_label: 'Settled to 1.06 A', match_status: 'MATCHED' },
    ],
  },
  stability: {
    available: true,
    note: 'Effective sample counts adjusted for lag-1 autocorrelation.',
    windows: [
      { t: 1800000050, signals: { current: { median: 1.08, mad: 0.03 } } },
      { t: 1800000080, signals: { current: { median: 1.06, mad: 0.02 } } },
    ],
  },
  series: [
    { t: 1800000010, current: 2.85, rpm: 1340 },
    { t: 1800000020, current: 2.82, rpm: 1350 },
    { t: 1800000050, current: 1.08, rpm: 1800 },
    { t: 1800000090, current: 1.06, rpm: 1802 },
  ],
  timeline: [
    { at: 1800000030, kind: 'intervention', summary: 'Intervention INT-PHY-0001 recorded' },
    { at: 1800000100, kind: 'verdict', summary: 'Verdict RECOVERED on REC-PHY-0001' },
  ],
  history: [
    { recovery_id: 'REC-PHY-0001', intervention_id: 'INT-PHY-0001', incident_id: 'PHY-INC-0001', verdict: 'RECOVERED', evaluated_at: 1800000100, execution_provenance: 'OPERATOR_REPORTED' },
  ],
  revisions: [
    { revision_id: 'REV-001', at: 1800000100, trigger: 'passive_monitor', from_verdict: 'WAITING_FOR_POST_EVIDENCE', to_verdict: 'RECOVERED', recovery_id: 'REC-PHY-0001' },
  ],
  healthy_reference: { available: true, validated: true, compatible: true, version: 1, provenance: 'MEASURED' },
  page7_handover: {
    contract_version: 'page7-recovery-learning-evidence-v1',
    learning_suitability: 'caution_operator_reported_only',
    eligible_for_physical_model_training: false,
    eligible_candidate_healthy_reference: true,
    auto_retrain_permitted: false,
    investigation_snapshot_id: 'HO-PHY-0001',
    confirmation_provenance: 'UNCONFIRMED',
    evidence_digest: 'sha256:abc123',
    policy_version: 'torqva-rec-policy-v2',
  },
  engine_meta: { version: 'page6-rec-v2', policy_version: 'torqva-rec-policy-v2', page4_contract: 'page6-intervention-contract-v1', page5_contract: 'page6-investigation-outcome-v1', page7_contract: 'page7-recovery-learning-evidence-v1', physical_autonomy_enabled: false },
};

describe('Page 6 — RecoveryVerificationPage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it('shows offline physical telemetry waiting alert while keeping controls clean', async () => {
    vi.spyOn(api, 'recoveryState').mockResolvedValue({ ...MOCK_RECOVERED_STATE, online: false, overall: { verdict: 'WAITING_FOR_INTERVENTION', label: 'Waiting', tone: 'off' }, current_record: null, criteria: [], before_after: [] });
    render(<RecoveryVerificationPage mode="PHYSICAL" stream={{ status: { connection: 'DISCONNECTED', handshake: false } }} role="operator" />);
    await waitFor(() => expect(screen.getByTestId('layer-C5')).toBeInTheDocument());
    expect(screen.getByText(/WAITING FOR VALID PHYSICAL TELEMETRY/i)).toBeInTheDocument();
  });

  it('renders recovered 3-way evidence, interactive criteria, engineer stats, and report/handover tabs', async () => {
    vi.spyOn(api, 'recoveryState').mockResolvedValue(MOCK_RECOVERED_STATE);
    const verifySpy = vi.spyOn(api, 'recoveryVerify').mockResolvedValue(MOCK_RECOVERED_STATE);
    const reportSpy = vi.spyOn(api, 'recoveryReport').mockResolvedValue({ report_schema: 'page6-rec-v2', section_a_identity: { recovery_id: 'REC-PHY-0001' } });

    render(<RecoveryVerificationPage mode="PHYSICAL" stream={{ status: { connection: 'CONNECTED', handshake: true, device_id: 'RIG-1' } }} role="operator" />);

    await waitFor(() => expect(screen.getByTestId('rec6-tile-verdict')).toBeInTheDocument());
    expect(screen.getAllByText(/RECOVERED/i).length).toBeGreaterThan(0);

    // Selecting an intervention never triggers POST /recovery/verify automatically
    const recGetSpy = vi.spyOn(api, 'recoveryRecord').mockResolvedValue(MOCK_RECOVERED_STATE.current_record);
    fireEvent.change(screen.getByTestId('rec6-int-select'), { target: { value: 'INT-PHY-0001' } });
    expect(verifySpy).not.toHaveBeenCalled();

    // Trigger manual verify explicitly
    fireEvent.click(screen.getByTestId('rec6-verify-now'));
    await waitFor(() => expect(verifySpy).toHaveBeenCalledTimes(1));

    // Open AdvancedDisclosure to inspect n_eff & statistical summary table + custom window
    fireEvent.click(screen.getByText(/Advanced stability diagnostics, custom window/i));
    await waitFor(() => expect(screen.getByTestId('rec6-engineer-stats')).toBeInTheDocument());
    expect(screen.getAllByText(/n_eff/i).length).toBeGreaterThan(0);

    globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock');
    globalThis.URL.revokeObjectURL = vi.fn();

    // Header JSON export button calls recoveryReport
    fireEvent.click(screen.getByTestId('rec6-export-json'));
    await waitFor(() => expect(reportSpy).toHaveBeenCalledWith('PHYSICAL', { recovery_id: 'REC-PHY-0001', format: 'json' }));

    // Open Page 7 handover disclosure
    fireEvent.click(screen.getByText(/Continuous intelligence learning handover & provenance metadata/i));
    await waitFor(() => expect(screen.getByTestId('rec6-p7-handover')).toBeInTheDocument());
    expect(screen.getAllByText(/caution_operator_reported_only/i).length).toBeGreaterThan(0);

    // Exploratory custom time window calls /recovery/verify with bounds
    fireEvent.change(screen.getByTestId('rec6-win-start'), { target: { value: '1800000040' } });
    fireEvent.change(screen.getByTestId('rec6-win-end'), { target: { value: '1800000095' } });
    fireEvent.click(screen.getByTestId('rec6-win-apply'));
    await waitFor(() => expect(verifySpy).toHaveBeenLastCalledWith('PHYSICAL', expect.objectContaining({ window_start_t: 1800000040, window_end_t: 1800000095 })));
    recGetSpy.mockRestore();
  });

  it('never uses green verdict or duration badges for insufficient or interrupted recovery', async () => {
    vi.spyOn(api, 'recoveryState').mockResolvedValue({
      ...MOCK_RECOVERED_STATE,
      online: false,
      overall: { verdict: 'MONITORING_INTERRUPTED', label: 'Interrupted', tone: 'off', criteria_passed: 0, criteria_evaluated: 1 },
      current_record: { ...MOCK_RECOVERED_STATE.current_record, verdict: 'MONITORING_INTERRUPTED', post_coverage_s: 25.0 },
    });
    const { container } = render(<RecoveryVerificationPage mode="PHYSICAL" stream={{ status: { connection: 'DISCONNECTED', handshake: false } }} role="operator" />);
    await waitFor(() => expect(screen.getByTestId('rec6-tile-verdict')).toBeInTheDocument());
    expect(container.querySelectorAll('.tq-tile-ok, .tq-pill-ok')).toHaveLength(0);
  });

  it('preserves simulation legacy disclosure and simulator provenance', async () => {
    vi.spyOn(api, 'recoveryState').mockResolvedValue({ ...MOCK_RECOVERED_STATE, mode: 'SIMULATION' });
    render(
      <RecoveryVerificationPage
        mode="SIMULATION"
        role="operator"
        simWorkbenchNode={<div data-testid="legacy-c5-sim">C5 Legacy Simulator View</div>}
      />,
    );
    await waitFor(() => expect(screen.getByTestId('rec6-tile-verdict')).toBeInTheDocument());
    expect(screen.getAllByText(/SIMULATED/i).length).toBeGreaterThan(0);
    expect(screen.getByTestId('legacy-c5-sim')).toBeInTheDocument();
  });

  it('displays Edge Neural acoustic comparison alongside EdgeEvidence and marks stopped/invalid inputs not assessable', async () => {
    vi.spyOn(api, 'recoveryState').mockResolvedValue({
      ...MOCK_RECOVERED_STATE,
      edge_comparison: {
        available: true,
        advisory: true,
        verdict: 'lower',
        before: 2.4,
        after: 0.72,
        before_state: 'ANOMALY',
        after_state: 'NORMAL',
        same_regime: true,
        pre_samples: 16,
        post_samples: 45,
        delta: -1.68,
        note: 'Supporting acoustic neural context only; never alters the recovery verdict.',
      },
    });
    render(<RecoveryVerificationPage mode="PHYSICAL" stream={{ status: { connection: 'CONNECTED', handshake: true } }} role="operator" />);
    const cmpBox = await screen.findByTestId('rec6-edge-comparison');
    expect(cmpBox).toHaveTextContent('2.40');
    expect(cmpBox).toHaveTextContent('0.72');
    expect(cmpBox).toHaveTextContent(/Supporting acoustic neural context/i);
    expect(screen.getByTestId('edge-evidence')).toBeInTheDocument();

    vi.restoreAllMocks();
    vi.spyOn(api, 'recoveryState').mockResolvedValue({
      ...MOCK_RECOVERED_STATE,
      overall: { verdict: 'NOT_COMPARABLE', label: 'Stopped motor', tone: 'warn', criteria_passed: 0, criteria_evaluated: 1 },
      current_record: { ...MOCK_RECOVERED_STATE.current_record, verdict: 'NOT_COMPARABLE' },
      edge_comparison: {
        available: true,
        advisory: true,
        verdict: 'not_assessable',
        reason: 'the after-action result is a stopped motor or an unusable input; that is not recovery',
        before: 2.4,
        after: null,
        after_state: 'NOT_RUNNING',
      },
    });
    const { container } = render(<RecoveryVerificationPage mode="PHYSICAL" stream={{ status: { connection: 'CONNECTED', handshake: true } }} role="operator" />);
    const naBox = await screen.findByTestId('rec6-edge-not-assessable');
    expect(naBox).toHaveTextContent(/Not assessable/i);
    expect(naBox).toHaveTextContent(/stopped motor or an unusable input/i);
    expect(container.querySelectorAll('.tq-pill-ok')).toHaveLength(0);
  });

  it('keeps the incident the person is working on, even when the action it opens on belongs to an earlier incident', async () => {
    // The newest recorded action is opened by default and its record may belong to an earlier incident (found in the browser scenarios, 5 Dec).
    resetAnalysisContext('PHYSICAL');
    setAnalysisContext('PHYSICAL', { incidentId: 'PHY-INC-0009' });
    vi.spyOn(api, 'recoveryState').mockResolvedValue(MOCK_RECOVERED_STATE);        // its record is for PHY-INC-0001
    render(<RecoveryVerificationPage mode="PHYSICAL" stream={{ status: { connection: 'CONNECTED', handshake: true, device_id: 'RIG-1' } }} role="operator" />);
    await waitFor(() => expect(screen.getByTestId('rec6-tile-verdict')).toBeInTheDocument());
    await waitFor(() => expect(getAnalysisContext('PHYSICAL').sourcePage).toBe('recovery'));     // the page did write its own focus, so its effect ran
    expect(getAnalysisContext('PHYSICAL').incidentId).toBe('PHY-INC-0009');
  });

  it('adopts the incident of the action shown only when none is selected', async () => {
    resetAnalysisContext('PHYSICAL');
    vi.spyOn(api, 'recoveryState').mockResolvedValue(MOCK_RECOVERED_STATE);
    render(<RecoveryVerificationPage mode="PHYSICAL" stream={{ status: { connection: 'CONNECTED', handshake: true, device_id: 'RIG-1' } }} role="operator" />);
    await waitFor(() => expect(getAnalysisContext('PHYSICAL').incidentId).toBe('PHY-INC-0001'));
  });

  it('automatically monitors post-action telemetry with "Collecting motor response data" and upgrades without duplicate verify jobs', async () => {
    vi.useFakeTimers();
    try {
      resetAnalysisContext('SIMULATION');
      setAnalysisContext('SIMULATION', { incidentId: 'SIM-INC-0001', actionId: 'INT-SIM-0001' });
      const monitoringState = {
        ...MOCK_RECOVERED_STATE,
        mode: 'SIMULATION',
        online: true,
        overall: { verdict: 'MONITORING', label: 'Monitoring post-intervention behavior (3s elapsed)', tone: 'info', criteria_passed: 0, criteria_evaluated: 2 },
        summary: { what: 'Intervention INT-SIM-0001: SET_SPEED 1320 rpm', why: 'Collecting post window', changed: '—', next: 'Continue passive monitoring for sustained persistence.' },
        selected_intervention_id: 'INT-SIM-0001',
        interventions: [{ ...MOCK_RECOVERED_STATE.interventions[0], intervention_id: 'INT-SIM-0001', mode: 'SIMULATION', execution_provenance: 'SIMULATED_EXECUTION', command_action: 'SET_SPEED', command_params: { rpm: 1320 } }],
        current_record: { ...MOCK_RECOVERED_STATE.current_record, recovery_id: 'REC6-SIM-0001', intervention_id: 'INT-SIM-0001', incident_id: 'SIM-INC-0001', verdict: 'MONITORING', post_n_samples: 4, post_coverage_s: 3.0, post_n_eff: 1.8 },
        criteria: [{ ...MOCK_RECOVERED_STATE.criteria[0], required_duration_s: 20, observed_duration_s: 3.0, status: 'MONITORING' }],
      };
      const settledState = {
        ...MOCK_RECOVERED_STATE,
        mode: 'SIMULATION',
        online: true,
        overall: { verdict: 'RECOVERED', label: 'Simulated recovery verified across 22s', tone: 'ok', criteria_passed: 2, criteria_evaluated: 2 },
        selected_intervention_id: 'INT-SIM-0001',
        interventions: monitoringState.interventions,
        current_record: { ...MOCK_RECOVERED_STATE.current_record, recovery_id: 'REC6-SIM-0001', intervention_id: 'INT-SIM-0001', incident_id: 'SIM-INC-0001', verdict: 'RECOVERED', post_n_samples: 24, post_coverage_s: 23.0, post_n_eff: 12.0 },
      };
      const stateSpy = vi.spyOn(api, 'recoveryState')
        .mockResolvedValueOnce(monitoringState)
        .mockResolvedValue(settledState);
      const verifySpy = vi.spyOn(api, 'recoveryVerify').mockResolvedValue(settledState);

      const { rerender } = render(
        <RecoveryVerificationPage mode="SIMULATION" d={{ status: { t: 28 } }} role="operator" go={vi.fn()} />,
      );
      await act(async () => { await Promise.resolve(); await vi.advanceTimersByTimeAsync(20); });
      expect(screen.getByTestId('analysis-status-bar')).toHaveTextContent(/Collecting motor response data/i);
      expect(screen.getByTestId('rec6-collecting-requirement')).toHaveTextContent(/4 post-action sample\(s\).*12–20 s/i);
      expect(verifySpy).not.toHaveBeenCalled();

      // New telemetry tick arrives -> refreshes via GET /recovery/state without calling POST /recovery/verify
      rerender(<RecoveryVerificationPage mode="SIMULATION" d={{ status: { t: 48 } }} role="operator" go={vi.fn()} />);
      await act(async () => { await vi.advanceTimersByTimeAsync(2700); await Promise.resolve(); });
      expect(screen.getByTestId('analysis-status-bar')).toHaveAttribute('data-status', 'completed');
      expect(screen.getByTestId('rec6-next')).toHaveTextContent('Continue to Continuous Intelligence');
      expect(stateSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
      expect(verifySpy).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});
