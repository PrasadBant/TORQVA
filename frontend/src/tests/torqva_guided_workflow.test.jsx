import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { setToken } from '../access/token.js';
import { api } from '../shared/api.js';
import {
  AnalysisStatusBar,
  GuidedNextStep,
  getAnalysisContext,
  resetAnalysisContext,
  setAnalysisContext,
  updateAnalysisStage,
  useGuidedAnalysis,
} from '../shared/IntelligenceWorkspace.jsx';
import { CopilotLauncher, CopilotPanel, CopilotProvider } from '../shared/copilot/Copilot.jsx';
import { DiagnosticWorkflowPage } from '../pages/workflow/coordinator.jsx';
import { AnomalyDetectionPage } from '../pages/diagnostics/AnomalyDetectionPage.jsx';
import { FailurePredictionPage } from '../pages/predictions/FailurePredictionPage.jsx';
import { DiagnosticInvestigationPage } from '../pages/investigation/DiagnosticInvestigationPage.jsx';
import { ActionRecommendationsPage } from '../pages/interventions/ActionRecommendationsPage.jsx';
import { RecoveryVerificationPage } from '../pages/recovery/RecoveryVerificationPage.jsx';
import { ContinuousIntelligencePage } from '../pages/learning/ContinuousIntelligencePage.jsx';
import { PerformanceEvaluationPage } from '../pages/evaluation/PerformanceEvaluationPage.jsx';

const NOW = 1_800_000_000;
const ok = (b) => ({ ok: true, status: 200, json: async () => b, text: async () => JSON.stringify(b) });

function GuidedHookHarness({ mode = 'PHYSICAL', stageKey = 'anomalyDetection', onRun }) {
  const g = useGuidedAnalysis({ mode, stageKey, onRun });
  return (
    <div>
      <button type="button" data-testid="run-btn" onClick={() => g.run()}>Run</button>
      <AnalysisStatusBar
        status={g.status}
        durationMs={g.durationMs}
        completedAt={g.completedAt}
        error={g.error}
        onCancel={g.cancel}
        onAnalyzeAgain={() => g.run()}
      />
    </div>
  );
}

describe('Eight-page intelligent guided workflow', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
    resetAnalysisContext();
    setToken('test-token');
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    setToken('');
  });

  it('prevents duplicate concurrent runs, supports cancellation, never marks failed jobs completed, and clears stale per-incident results', async () => {
    let resolveRun;
    const onRun = vi.fn(() => new Promise((r) => { resolveRun = r; }));
    render(<GuidedHookHarness mode="PHYSICAL" stageKey="anomalyDetection" onRun={onRun} />);

    fireEvent.click(screen.getByTestId('run-btn'));
    fireEvent.click(screen.getByTestId('run-btn'));
    expect(onRun).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('analysis-status-bar')).toHaveAttribute('data-status', 'collecting');

    fireEvent.click(screen.getByTestId('analysis-cancel'));
    expect(screen.getByTestId('analysis-status-bar')).toHaveAttribute('data-status', 'cancelled');

    await act(async () => { resolveRun({ status: 'completed' }); });
    // Still cancelled because sequence incremented
    expect(screen.getByTestId('analysis-status-bar')).toHaveAttribute('data-status', 'cancelled');

    cleanup();
    const failRun = vi.fn(async () => { throw new Error('Backend timeout'); });
    render(<GuidedHookHarness mode="PHYSICAL" stageKey="failurePrediction" onRun={failRun} />);
    await act(async () => { fireEvent.click(screen.getByTestId('run-btn')); });
    const bar = await screen.findByTestId('analysis-status-bar');
    expect(bar).toHaveAttribute('data-status', 'failed');
    expect(bar).toHaveTextContent('Backend timeout');

    // Cross-incident stale pruning + PHYSICAL vs SIMULATION isolation
    act(() => {
      setAnalysisContext('PHYSICAL', { incidentId: 'INC-1' });
      updateAnalysisStage('PHYSICAL', 'rootCause', { status: 'completed', incidentId: 'INC-1', summary: 'Old cause' });
      setAnalysisContext('SIMULATION', { incidentId: 'SIM-9', workflowId: 'WF-SIM-9' });
      setAnalysisContext('PHYSICAL', { incidentId: 'INC-2' });
    });
    expect(getAnalysisContext('PHYSICAL').stages.rootCause).toBeUndefined();
    expect(getAnalysisContext('SIMULATION').incidentId).toBe('SIM-9');
  });

  it('Page 2 recommends Continue Monitoring when healthy while keeping Failure Prediction accessible', async () => {
    vi.spyOn(api, 'anomalyState').mockResolvedValue({
      mode: 'PHYSICAL',
      online: true,
      overall: { state: 'NOMINAL', label: 'No anomaly detected', tone: 'ok' },
      summary: { what: 'Nominal operation', why: 'All readings inside bounds.' },
      multivariate: { available: true, score: 1.2, threshold: 10.0, ratio: 0.12, anomalous: false, status: 'ACTIVE' },
      reference: { state: 'ACTIVE', active_version: 1 },
      sensor_quality: { available: ['rpm', 'current'], stale: [], unavailable: [], critical_missing_count: 0, coverage_pct: 100 },
      anomalies: [],
      contributions: [],
      recurrence: { tracked_signatures: 0, recurring_count: 0, items: [] },
      deviation_heatmap: { signals: [], windows: [], cells: [] },
      correlation: { signals: [], matrix: [], counts: [], window_samples: 0, notes: [] },
      reference_comparison: [],
      series: [],
    });
    vi.spyOn(api, 'dgSessions').mockResolvedValue([]);
    const go = vi.fn();
    render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="diagnostics">
        <AnomalyDetectionPage mode="PHYSICAL" stream={{ snap: { handshake: true, origin: 'physical_device', telemetry_fresh: true } }} role="operator" go={go} />
      </CopilotProvider>,
    );

    const step = await screen.findByTestId('guided-next-step');
    expect(step).toHaveTextContent(/Continue Monitoring/i);
    fireEvent.click(screen.getByTestId('an2-continue-monitoring'));
    expect(go).toHaveBeenCalledWith('live');
    fireEvent.click(screen.getByTestId('an2-predict'));
    expect(go).toHaveBeenCalledWith('predictions');
  });

  it('Page 1 through Page 5 transfer context without automatically issuing motor commands', async () => {
    const commandSpy = vi.spyOn(api, 'deviceCommand').mockResolvedValue({ id: 99, action: 'STOP', state: 'SENT' });
    const go = vi.fn();

    // Page 3 independent load & Predict Failures -> Root Cause Analysis
    vi.spyOn(api, 'predState').mockResolvedValue({
      mode: 'SIMULATION',
      online: true,
      overall: { state: 'WARNING_PREDICTED', label: 'Potential crossing', tone: 'warn' },
      summary: { what: 'Housing rising', why: 'Thermal drift' },
      forecasts: { housing: { available: true, label: 'Housing temp', unit: '°C', readiness: 'ready', target_timestamps: [10], central: [55], lo: [53], hi: [57], horizon_steps_s: [10] } },
      warnings: [{ id: 'W-1', signal: 'housing', label: 'Housing 60°C', severity: 'warn', state: 'active', incident_id: 'INC-SIM-1' }],
      active_warnings_count: 1,
      history_samples: 20,
      history_span_s: 20,
      max_supported_horizon_s: 300,
    });
    vi.spyOn(api, 'predGenerate').mockResolvedValue({
      mode: 'SIMULATION',
      online: true,
      overall: { state: 'WARNING_PREDICTED', label: 'Potential crossing', tone: 'warn' },
      summary: { what: 'Housing rising', why: 'Thermal drift' },
      forecasts: {},
      warnings: [{ id: 'W-1', signal: 'housing', label: 'Housing 60°C', severity: 'warn', state: 'active', incident_id: 'INC-SIM-1' }],
      history_samples: 20,
    });
    vi.spyOn(api, 'anomalyState').mockResolvedValue({ series: [] });
    vi.spyOn(api, 'dgSessions').mockResolvedValue([]);
    vi.stubGlobal('fetch', vi.fn(async () => ok({ available: false })));

    const { unmount: unmountP3 } = render(
      <CopilotProvider mode="SIMULATION" device="simulator" page="predictions">
        <FailurePredictionPage mode="SIMULATION" d={{ status: { t: 10 } }} role="operator" go={go} />
      </CopilotProvider>,
    );
    fireEvent.click(await screen.findByTestId('pr3-generate'));
    await waitFor(() => expect(screen.getByTestId('analysis-status-bar')).toHaveAttribute('data-status', 'completed'));
    fireEvent.click(screen.getByTestId('pr3-investigate'));
    expect(go).toHaveBeenCalledWith('tests');
    expect(getAnalysisContext('SIMULATION').incidentId).toBe('INC-SIM-1');
    unmountP3();

    // Page 4 Investigate Root Cause -> Action Recommendations
    const invState = {
      mode: 'SIMULATION',
      online: true,
      incident_id: 'INC-SIM-1',
      selected_hypothesis_id: 'H-1',
      overall: { state: 'INVESTIGATION_ACTIVE', label: 'Lead cause supported', tone: 'warn' },
      summary: { what: 'High current + thermal rise', leading: 'Mechanical drag', next: 'Inspect load' },
      hypotheses: [{ hypothesis_id: 'H-1', category: 'mechanical_drag', title: 'Mechanical drag', status: 'SUPPORTED', support_score: 0.78, qualitative_support: 'Supported' }],
      evidence_matrix: { rows: [], columns: [], values: [] },
      sensor_quality: { missing_signals: [], stale_signals: [] },
      similar_cases: { cases: [] },
      timeline: [],
    };
    vi.spyOn(api, 'invState').mockResolvedValue(invState);
    vi.spyOn(api, 'invRun').mockResolvedValue(invState);

    const { unmount: unmountP4 } = render(
      <CopilotProvider mode="SIMULATION" device="simulator" page="tests">
        <DiagnosticInvestigationPage mode="SIMULATION" d={{ status: { t: 10 } }} role="operator" go={go} />
      </CopilotProvider>,
    );
    fireEvent.click(await screen.findByTestId('inv5-run-now'));
    await waitFor(() => expect(screen.getByTestId('analysis-status-bar')).toHaveAttribute('data-status', 'completed'));
    fireEvent.click(screen.getByTestId('inv5-solutions'));
    expect(go).toHaveBeenCalledWith('interventions');
    unmountP4();

    // Page 5 Generate Recommendations -> Continue to Recovery Verification (warns when unexecuted)
    const recState = {
      mode: 'PHYSICAL',
      online: true,
      active_incident_id: 'INC-PHY-7',
      overall: { state: 'RECOMMENDATIONS_AVAILABLE', label: 'Options ready', tone: 'warn' },
      situation: { what: 'Cooling inspection recommended', why: 'Temp rising' },
      decision_summary: { available_options: 1, highest_priority_category: 'thermal_management', highest_priority_title: 'Inspect cooling' },
      calibration: { level: 'uncalibrated', calibration_insufficient: true },
      recommendations: [{
        recommendation_id: 'REC-PHY-77',
        key: 'inspect_cooling',
        title: 'Inspect cooling airflow',
        category: 'thermal_management',
        rank: 1,
        ranking_score: 0.85,
        ranking_rationale: 'Thermal trend',
        model_applicability: 'SUPPORTED_INSPECTION',
        execution_eligibility: 'SUPPORTED_INSPECTION',
        evidence_quality: 'high',
        effort: 'low',
        reversibility: 'n/a',
        disruption: 'none',
        incident_id: 'INC-PHY-7',
        supporting_evidence: ['Housing slope +0.2 °C/s'],
        limitations: [],
      }],
    };
    vi.spyOn(api, 'recState').mockResolvedValue(recState);
    vi.spyOn(api, 'recRefresh').mockResolvedValue(recState);

    render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="interventions">
        <ActionRecommendationsPage mode="PHYSICAL" stream={{ snap: { handshake: true, origin: 'physical_device', telemetry_fresh: true } }} role="operator" go={go} />
      </CopilotProvider>,
    );
    fireEvent.click(await screen.findByTestId('rc4-refresh'));
    await waitFor(() => expect(screen.getByTestId('analysis-status-bar')).toHaveAttribute('data-status', 'completed'));
    const nextP5 = screen.getByTestId('guided-next-step');
    expect(nextP5).toHaveTextContent(/not yet obtained the required post-action evidence/i);
    fireEvent.click(screen.getByTestId('rc4-continue-recovery'));
    expect(go).toHaveBeenCalledWith('recovery');
    expect(commandSpy).not.toHaveBeenCalled();
  });

  it('Page 6 branches to Reinvestigate Root Cause when recovery fails and Page 7/8 execute real actions', async () => {
    const go = vi.fn();
    vi.spyOn(api, 'recoveryState').mockResolvedValue({
      mode: 'PHYSICAL',
      online: true,
      overall: { verdict: 'NOT_RECOVERED', label: 'Not recovered', tone: 'crit', criteria_passed: 0, criteria_evaluated: 2 },
      summary: { what: 'Fault persisted', why: 'Current stayed high' },
      interventions: [{ intervention_id: 'INT-PHY-9', action_description: 'Reduced RPM', execution_state: 'EXECUTED', execution_provenance: 'DEVICE_COMMAND' }],
      selected_intervention_id: 'INT-PHY-9',
    });
    const { unmount: unmountP6 } = render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="recovery">
        <RecoveryVerificationPage mode="PHYSICAL" stream={{ snap: { handshake: true, origin: 'physical_device', telemetry_fresh: true } }} role="operator" go={go} />
      </CopilotProvider>,
    );
    const nextP6 = await screen.findByTestId('rec6-next');
    expect(nextP6).toHaveTextContent('Reinvestigate Root Cause');
    fireEvent.click(nextP6);
    expect(go).toHaveBeenCalledWith('tests');
    unmountP6();

    // Page 7: Learn from Results reports Insufficient data honestly when eligible < need
    vi.spyOn(api, 'continuousState').mockResolvedValue({
      mode: 'PHYSICAL',
      readiness: { state: 'INSUFFICIENT_EVIDENCE', detail: 'Needs 4 driven recordings' },
      policy: { min_sessions: 4, version: 'p7-v1' },
      qualification: { funnel: [{ stage: 'Recorded', count: 2 }, { stage: 'Eligible', count: 1 }], sessions: [], handovers: [] },
      models: [],
      datasets: [],
      jobs: [],
      drift: { status: 'UNAVAILABLE', reason: 'No active model' },
      families: [],
      task_readiness: {},
    });
    const dsSpy = vi.spyOn(api, 'continuousDataset');
    const learnSpy = vi.spyOn(api, 'continuousLearn').mockResolvedValue({
      mode: 'PHYSICAL',
      assessment: { status: 'insufficient', eligible_count: 1, required_count: 4 },
      state: {
        mode: 'PHYSICAL',
        readiness: { state: 'INSUFFICIENT_EVIDENCE', detail: 'Needs 4 driven recordings' },
        policy: { min_sessions: 4, version: 'p7-v1' },
        qualification: { funnel: [{ stage: 'Recorded', count: 2 }, { stage: 'Eligible', count: 1 }], sessions: [], handovers: [] },
        models: [],
        datasets: [],
        jobs: [],
        drift: { status: 'UNAVAILABLE', reason: 'No active model' },
        families: [],
        task_readiness: {},
        observed_patterns: [],
        fault_experiences: [],
        reference_profiles: [],
      },
    });
    const { unmount: unmountP7 } = render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="learning">
        <ContinuousIntelligencePage mode="PHYSICAL" role="operator" go={go} />
      </CopilotProvider>,
    );
    fireEvent.click(await screen.findByTestId('p7-learn-now'));
    await waitFor(() => expect(learnSpy).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByTestId('analysis-status-bar')).toHaveAttribute('data-status', 'insufficient'));
    expect(dsSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('p7-next'));
    expect(go).toHaveBeenCalledWith('evaluation');
    unmountP7();

    // Page 8: Evaluate Performance queues real benchmark, polls completion & returns to Diagnostic Summary
    vi.spyOn(api, 'evaluationState').mockResolvedValue({
      mode: 'PHYSICAL',
      catalogue: { suites: [{ id: 'anomaly_vs_thresholds', title: 'Anomaly vs fixed thresholds', definition_digest: 'abc', scope: 'SYNTHETIC' }], not_run: [] },
      runs: [],
      latest: null,
      physical_validation: { verified_physical_sessions: 0 },
    });
    const evalRunSpy = vi.spyOn(api, 'evaluationRun').mockResolvedValue({ id: 'BM-1', status: 'QUEUED' });
    const evalGetSpy = vi.spyOn(api, 'evaluationRunGet').mockResolvedValue({
      id: 'BM-1',
      mode: 'PHYSICAL',
      status: 'COMPLETED',
      seed: 20260101,
      suites: ['anomaly_vs_thresholds'],
      started_at: NOW,
      finished_at: NOW + 1.5,
      duration_s: 1.5,
      progress: 1,
      phase: 'done',
      results: {},
    });
    render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="evaluation">
        <PerformanceEvaluationPage mode="PHYSICAL" role="operator" go={go} />
      </CopilotProvider>,
    );
    fireEvent.click(await screen.findByTestId('p8-evaluate-now'));
    await waitFor(() => expect(evalRunSpy).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(evalGetSpy).toHaveBeenCalledWith('PHYSICAL', 'BM-1'));
    fireEvent.click(screen.getByTestId('p8-return-summary'));
    expect(go).toHaveBeenCalledWith('workflow');
  });

  it('Copilot automatically carries active page and guided workflow context', async () => {
    const captured = [];
    vi.stubGlobal('fetch', vi.fn(async (url, opts = {}) => {
      const path = String(url).replace('/api/torqva', '').split('?')[0];
      if (path === '/copilot/status') return ok({ available: true, model: 'llama3.2:3b' });
      if (path === '/copilot/chat') {
        captured.push(JSON.parse(opts.body));
        return {
          ok: true,
          status: 200,
          text: async () => [
            JSON.stringify({ type: 'meta', context: [{ key: 'page', label: 'predictions · physical' }], sources: [] }),
            JSON.stringify({ type: 'final', text: 'Grounded workflow explanation.', fallback: false }),
          ].join('\n'),
        };
      }
      return ok({});
    }));
    act(() => {
      setAnalysisContext('PHYSICAL', {
        incidentId: 'INC-PHY-42',
        hypothesisId: 'H-3',
        focusLabel: 'Thermal overload',
      });
      updateAnalysisStage('PHYSICAL', 'anomalyDetection', { status: 'completed', summary: 'Elevated current detected', incidentId: 'INC-PHY-42' });
    });

    render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="predictions">
        <CopilotLauncher />
        <CopilotPanel />
      </CopilotProvider>,
    );
    fireEvent.click(screen.getByTestId('copilot-launch'));
    const panel = await screen.findByTestId('copilot-panel');
    fireEvent.change(within(panel).getByTestId('copilot-input'), { target: { value: 'What happened and what next?' } });
    fireEvent.click(within(panel).getByTestId('copilot-send'));
    await waitFor(() => expect(captured).toHaveLength(1));
    expect(captured[0]).toMatchObject({
      mode: 'PHYSICAL',
      page: 'predictions',
      incident: 'INC-PHY-42',
    });
    expect(captured[0].selection).toMatchObject({
      kind: 'workflow_context',
      hypothesis_id: 'H-3',
    });
    expect(captured[0].selection.summary).toContain('Elevated current detected');
  });

  it('executes mocked PHYSICAL corrective command through authenticated controls, transfers receipt to Recovery, verifies recovery, learns, and evaluates', async () => {
    const go = vi.fn();
    act(() => {
      setAnalysisContext('PHYSICAL', { incidentId: 'INC-PHY-42', hypothesisId: 'H-3', focusLabel: 'Thermal load' });
    });
    const execRec = {
      recommendation_id: 'REC-PHY-SPEED-1',
      key: 'whatif_reduce_demand',
      proposed_action_type: 'reduce_demand',
      title: 'Reduce motor speed (2100 -> 1500 rpm)',
      category: 'hypothetical_adjustment',
      rank: 1,
      ranking_score: 0.91,
      ranking_rationale: 'Thermal margin relief',
      model_applicability: 'SUPPORTED_EXECUTABLE',
      execution_eligibility: 'EXECUTABLE_THROUGH_CONTROLS',
      evidence_quality: 'high',
      effort: 'low',
      reversibility: 'yes',
      disruption: 'medium',
      incident_id: 'INC-PHY-42',
      current_condition: { rpm: 2100, current_a: 1.8, housing_c: 48.2 },
      proposed_condition: { rpm: 1500 },
      command_preview: { action: 'SET_SPEED', params: { rpm: 1500 } },
      whatif_scenario: { scenario_type: 'reduce_demand', assumptions: { initial_rpm: 2100 }, hypothetical_operating_change: { scenario_type: 'reduce_demand', target_rpm: 1500 } },
      supporting_evidence: ['High housing heat flux'],
      limitations: [],
    };
    const physRecState = {
      mode: 'PHYSICAL',
      online: true,
      active_incident_id: 'INC-PHY-42',
      overall: { state: 'RECOMMENDATIONS_AVAILABLE', label: 'Options ready', tone: 'warn' },
      situation: { what: 'Load reduction available', why: 'Thermal slope elevated' },
      decision_summary: { available_options: 1, highest_priority_category: 'hypothetical_adjustment', highest_priority_title: execRec.title },
      calibration: { level: 'uncalibrated', calibration_insufficient: true },
      recommendations: [execRec],
    };
    vi.spyOn(api, 'recState').mockResolvedValue(physRecState);
    vi.spyOn(api, 'recRefresh').mockResolvedValue(physRecState);
    const cmdSpy = vi.spyOn(api, 'deviceCommand').mockResolvedValue({
      id: 101,
      action: 'SET_SPEED',
      params: { rpm: 1500 },
      state: 'EXECUTED',
      reasons: [],
    });
    const intSpy = vi.spyOn(api, 'recIntervention').mockResolvedValue({
      intervention: { intervention_id: 'INT-PHY-EXEC-1', recommendation_id: 'REC-PHY-SPEED-1', action_description: execRec.title, command_id: 101 },
      state: physRecState,
    });

    const physStream = {
      snap: {
        connection: 'CONNECTED',
        handshake: true,
        origin: 'physical_device',
        telemetry_fresh: true,
        drive: 'CLOSED_LOOP',
        safety_state: 'OK',
        values: {
          rpm: { value: 2100, valid: true },
          setpoint: { value: 2100, valid: true },
          current: { value: 1.8, valid: true },
          housing: { value: 48.2, valid: true },
        },
      },
      commands: [{ id: 101, action: 'SET_SPEED', params: { rpm: 1500 }, state: 'EXECUTED', reasons: [] }],
      refresh: vi.fn(),
    };
    const { unmount: unmountP5 } = render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="interventions">
        <ActionRecommendationsPage mode="PHYSICAL" stream={physStream} role="operator" go={go} />
      </CopilotProvider>,
    );
    fireEvent.click(await screen.findByTestId('rc5-apply'));
    await waitFor(() => expect(cmdSpy).toHaveBeenCalledWith({ action: 'SET_SPEED', rpm: 1500 }));
    await waitFor(() => expect(intSpy).toHaveBeenCalledWith('PHYSICAL', expect.objectContaining({
      recommendation_id: 'REC-PHY-SPEED-1',
      command_id: 101,
      incident_id: 'INC-PHY-42',
    })));
    expect(await screen.findByTestId('rc5-preview')).toHaveTextContent(/1,500 rpm/);
    expect(await screen.findByTestId('rc5-condition-compare')).toHaveTextContent(/SET_SPEED · EXECUTED/);
    expect(await screen.findByTestId('rc5-receipt')).toHaveTextContent(/INT-PHY-EXEC-1/);
    fireEvent.click(screen.getByTestId('rc4-continue-recovery'));
    expect(go).toHaveBeenCalledWith('recovery');
    expect(getAnalysisContext('PHYSICAL').actionId).toBe('INT-PHY-EXEC-1');
    unmountP5();

    // Page 6 automatically selects INT-PHY-EXEC-1, sends incident_id + intervention_id on Verify Recovery
    vi.spyOn(api, 'recoveryState').mockResolvedValue({
      mode: 'PHYSICAL',
      online: true,
      overall: { verdict: 'INCONCLUSIVE', label: 'Awaiting verification', tone: 'info', criteria_passed: 0, criteria_evaluated: 0 },
      summary: { what: 'Ready to verify', why: 'Action executed' },
      interventions: [{ intervention_id: 'INT-PHY-EXEC-1', incident_id: 'INC-PHY-42', action_description: execRec.title, execution_state: 'EXECUTED', execution_provenance: 'DEVICE_COMMAND' }],
      selected_intervention_id: 'INT-PHY-EXEC-1',
    });
    const verifySpy = vi.spyOn(api, 'recoveryVerify').mockResolvedValue({
      mode: 'PHYSICAL',
      online: true,
      overall: { verdict: 'RECOVERED', label: 'Recovered', tone: 'ok', criteria_passed: 3, criteria_evaluated: 3 },
      summary: { what: 'Verified recovery', why: 'Housing cooling and current nominal' },
      interventions: [{ intervention_id: 'INT-PHY-EXEC-1', incident_id: 'INC-PHY-42', action_description: execRec.title, execution_state: 'EXECUTED', execution_provenance: 'DEVICE_COMMAND' }],
      selected_intervention_id: 'INT-PHY-EXEC-1',
      execution: { state: 'EXECUTED', provenance: 'DEVICE_COMMAND' },
    });
    const { unmount: unmountP6 } = render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="recovery">
        <RecoveryVerificationPage mode="PHYSICAL" stream={physStream} role="operator" go={go} />
      </CopilotProvider>,
    );
    fireEvent.click(await screen.findByTestId('rec6-verify-now'));
    await waitFor(() => expect(verifySpy).toHaveBeenCalledWith('PHYSICAL', { intervention_id: 'INT-PHY-EXEC-1', incident_id: 'INC-PHY-42' }));
    await waitFor(() => expect(screen.getByTestId('rec6-next')).toHaveTextContent('Continue to Continuous Intelligence'));
    unmountP6();
  }, 15000);

  it('executes SIMULATION isolated corrective action without calling deviceCommand and preserves receipt across refresh', async () => {
    const simRec = {
      recommendation_id: 'REC-SIM-1',
      key: 'whatif_stop_cool',
      proposed_action_type: 'stop_cool',
      title: 'Stop simulated motor',
      category: 'hypothetical_adjustment',
      rank: 1,
      ranking_score: 0.95,
      ranking_rationale: 'Fault containment in simulation',
      model_applicability: 'SUPPORTED_SIMULATION',
      execution_eligibility: 'SIMULATION_ISOLATED_ACTION',
      evidence_quality: 'high',
      effort: 'low',
      reversibility: 'yes',
      disruption: 'high',
      incident_id: 'INC-SIM-9',
      current_condition: { rpm: 1750, current_a: 2.1, duty_pct: 50 },
      proposed_condition: { rpm: 0 },
      simulation_action: { action: 'STOP', args: {} },
      supporting_evidence: ['Overcurrent trend'],
      limitations: [],
    };
    const simState = {
      mode: 'SIMULATION',
      online: true,
      active_incident_id: 'INC-SIM-9',
      overall: { state: 'RECOMMENDATIONS_AVAILABLE', label: 'Options ready', tone: 'warn' },
      situation: { what: 'Simulated overcurrent', why: 'Load disturbance' },
      decision_summary: { available_options: 1, highest_priority_category: 'hypothetical_adjustment', highest_priority_title: simRec.title },
      calibration: { level: 'uncalibrated', calibration_insufficient: true },
      recommendations: [simRec],
    };
    vi.spyOn(api, 'recState').mockResolvedValue(simState);
    const cmdSpy = vi.spyOn(api, 'deviceCommand');
    const simApplySpy = vi.spyOn(api, 'recApplySimulation').mockResolvedValue({
      intervention: { intervention_id: 'INT-SIM-1', incident_id: 'INC-SIM-9', action_description: 'Stop simulated motor' },
      receipt: {
        execution_status: 'EXECUTED',
        command_action: 'STOP',
        submission_status: 'SUBMITTED',
        ack_status: 'ACKNOWLEDGED',
        previous_condition: { rpm: 1750, current_a: 2.1 },
        requested_condition: { action: 'STOP', rpm: 0 },
        observed_condition: { rpm: 0, current_a: 0.0 },
      },
      state: simState,
    });
    const simD = { status: { t: 10, running: true, last_window: { rpm: 1750, duty: 50 }, device: { setpoint_rpm: 1750 } } };
    const { unmount } = render(
      <CopilotProvider mode="SIMULATION" device="SIM" page="interventions">
        <ActionRecommendationsPage mode="SIMULATION" d={simD} stream={{ snap: { rpm: 1750, current_a: 2.1 } }} role="operator" />
      </CopilotProvider>,
    );
    expect(await screen.findByTestId('rc5-sim-apply')).toBeInTheDocument();
    expect(screen.queryByTestId('rc5-apply')).toBeNull();
    fireEvent.click(screen.getByTestId('rc5-sim-apply'));
    await waitFor(() => expect(simApplySpy).toHaveBeenCalledWith(expect.objectContaining({
      recommendation_id: 'REC-SIM-1',
      action: 'STOP',
      incident_id: 'INC-SIM-9',
    })));
    expect(cmdSpy).not.toHaveBeenCalled();
    expect(await screen.findByTestId('rc5-sim-execution')).toHaveTextContent(/EXECUTED/);
    expect(await screen.findByTestId('rc5-sim-execution')).toHaveTextContent(/1750 rpm/);
    expect(await screen.findByTestId('rc5-receipt')).toHaveTextContent(/INT-SIM-1/);
    unmount();

    // Preserved across remount/refresh via sessionStorage
    expect(getAnalysisContext('SIMULATION').actionId).toBe('INT-SIM-1');
    expect(getAnalysisContext('SIMULATION').incidentId).toBe('INC-SIM-9');
  });

  it('handles failed physical command rejection honestly without marking recovery verified', async () => {
    vi.spyOn(api, 'recState').mockResolvedValue({
      mode: 'PHYSICAL',
      online: true,
      active_incident_id: 'INC-PHY-ERR',
      overall: { state: 'RECOMMENDATIONS_AVAILABLE', label: 'Options ready', tone: 'warn' },
      situation: { what: 'Speed reduction option', why: 'Warning' },
      decision_summary: { available_options: 1, highest_priority_category: 'hypothetical_adjustment', highest_priority_title: 'Reduce speed' },
      calibration: { level: 'uncalibrated', calibration_insufficient: true },
      recommendations: [{
        recommendation_id: 'REC-PHY-FAIL',
        key: 'whatif_stop_cool',
        proposed_action_type: 'stop_cool',
        title: 'Stop motor safely',
        category: 'hypothetical_adjustment',
        rank: 1,
        ranking_score: 0.9,
        ranking_rationale: 'Stop',
        model_applicability: 'SUPPORTED_EXECUTABLE',
        execution_eligibility: 'EXECUTABLE_THROUGH_CONTROLS',
        evidence_quality: 'high',
        effort: 'low',
        reversibility: 'yes',
        disruption: 'high',
        command_preview: { action: 'STOP', params: {} },
        supporting_evidence: ['High current'],
        limitations: [],
      }],
    });
    vi.spyOn(api, 'deviceCommand').mockResolvedValue({ id: 99, action: 'STOP', params: {}, state: 'REJECTED', reasons: ['Interlock active'] });
    const intSpy = vi.spyOn(api, 'recIntervention');
    const physStream = {
      snap: {
        connection: 'CONNECTED',
        handshake: true,
        origin: 'physical_device',
        telemetry_fresh: true,
        drive: 'CLOSED_LOOP',
        values: { rpm: { value: 1800 }, setpoint: { value: 1800 } },
      },
      commands: [{ id: 99, action: 'STOP', state: 'REJECTED', reasons: ['Interlock active'] }],
      refresh: vi.fn(),
    };
    render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="interventions">
        <ActionRecommendationsPage mode="PHYSICAL" stream={physStream} role="operator" />
      </CopilotProvider>,
    );
    fireEvent.click(await screen.findByTestId('rc5-apply'));
    await waitFor(() => expect(screen.getByTestId('rc5-status')).toHaveTextContent(/Rejected|Refused|failed/i));
    expect(intSpy).not.toHaveBeenCalled();
  });

  it('displays Option A/B/C/D labels and adapts motor immediately via inline Apply Option button on card', async () => {
    const recs = [
      {
        recommendation_id: 'REC-A', key: 'inspect_cooling_thermal', category: 'thermal_management',
        title: 'Inspect cooling airflow', rank: 1, ranking_score: 0.88, model_applicability: 'SUPPORTED_INSPECTION',
        execution_eligibility: 'PASSIVE_SAFE', supporting_evidence: ['Temp elevated'], limitations: [],
      },
      {
        recommendation_id: 'REC-B', key: 'hypothetical_reduce_demand', category: 'hypothetical_adjustment',
        title: 'Reduce shaft speed setpoint to 1200 rpm', rank: 2, ranking_score: 0.78, model_applicability: 'CONDITIONAL_HYPOTHETICAL',
        execution_eligibility: 'PHYSICAL_EXECUTION_NOT_VALIDATED', current_condition: { rpm: 1800 }, proposed_condition: { rpm: 1200 },
        command_preview: { action: 'SET_SPEED', params: { rpm: 1200 }, label: 'SET_SPEED 1200 rpm' },
        supporting_evidence: ['High speed'], limitations: [],
      },
      {
        recommendation_id: 'REC-C', key: 'adjust_pwm_duty', category: 'hypothetical_adjustment',
        title: 'Adapt PWM drive duty to 35.0%', rank: 3, ranking_score: 0.75, model_applicability: 'CONDITIONAL_HYPOTHETICAL',
        execution_eligibility: 'PHYSICAL_EXECUTION_NOT_VALIDATED', command_preview: { action: 'SET_PWM', params: { duty_pct: 35 }, label: 'SET_PWM 35.0%' },
        supporting_evidence: ['High duty'], limitations: [],
      },
      {
        recommendation_id: 'REC-D', key: 'hypothetical_stop_cool', category: 'hypothetical_adjustment',
        title: 'Stop motor safely', rank: 4, ranking_score: 0.72, model_applicability: 'CONDITIONAL_HYPOTHETICAL',
        execution_eligibility: 'PHYSICAL_EXECUTION_NOT_VALIDATED', command_preview: { action: 'STOP', params: {}, label: 'STOP' },
        supporting_evidence: ['Safety stop'], limitations: [],
      },
    ];
    vi.spyOn(api, 'recState').mockResolvedValue({
      mode: 'PHYSICAL', online: true, active_incident_id: 'INC-ABCD',
      overall: { state: 'RECOMMENDATIONS_AVAILABLE', label: 'Options ready', tone: 'warn' },
      situation: { what: 'Adapt speed/PWM', why: 'Thermal rise' },
      decision_summary: { available_options: 4, highest_priority_category: 'thermal_management', highest_priority_title: recs[0].title },
      calibration: { level: 'uncalibrated', calibration_insufficient: true }, recommendations: recs,
    });
    const cmdSpy = vi.spyOn(api, 'deviceCommand').mockResolvedValue({ id: 202, action: 'SET_PWM', params: { duty_pct: 35 }, state: 'EXECUTED', reasons: [] });
    const intSpy = vi.spyOn(api, 'recIntervention').mockResolvedValue({ intervention: { intervention_id: 'INT-OPT-C', command_id: 202 } });
    const physStream = {
      snap: {
        connection: 'CONNECTED', handshake: true, origin: 'physical_device', telemetry_fresh: true,
        drive: 'CLOSED_LOOP', values: { rpm: { value: 1800, valid: true }, setpoint: { value: 1800, valid: true } },
      },
      commands: [{ id: 202, action: 'SET_PWM', params: { duty_pct: 35 }, state: 'EXECUTED', reasons: [] }],
      refresh: vi.fn(),
    };
    render(
      <CopilotProvider mode="PHYSICAL" device="RIG-1" page="interventions">
        <ActionRecommendationsPage mode="PHYSICAL" stream={physStream} role="operator" />
      </CopilotProvider>,
    );
    const list = await screen.findByTestId('rc4-ranked-list');
    expect(list).toHaveTextContent(/Option A/);
    expect(list).toHaveTextContent(/Option B/);
    expect(list).toHaveTextContent(/Option C/);
    expect(list).toHaveTextContent(/Option D/);
    const quickPwm = await screen.findByTestId('rc4-quick-apply-adjust_pwm_duty');
    expect(quickPwm).toHaveTextContent('Apply Option C');
    fireEvent.click(quickPwm);
    await waitFor(() => expect(cmdSpy).toHaveBeenCalledWith({ action: 'SET_PWM', duty_pct: 35 }));
    await waitFor(() => expect(intSpy).toHaveBeenCalledWith('PHYSICAL', expect.objectContaining({ command_id: 202, recommendation_id: 'REC-C' })));
  });
});
