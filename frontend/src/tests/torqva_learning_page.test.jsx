import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { ContinuousIntelligencePage } from '../pages/learning/ContinuousIntelligencePage.jsx';
import { api } from '../shared/api.js';

// Explicitly labelled test FIXTURES. Nothing here is measured data.
const POLICY = { version: 'p7-policy-v1', min_sessions: 4 };
const TASK_KEYS = ['healthy_reference', 'anomaly_model', 'forecast_calibration', 'fault_model', 'recommendation_outcomes'];
const sessionRow = (name, cls, eligible, reasons) => ({
  session: name, class: cls, class_reason: 'fixture', device_id: null, duration_s: 60,
  quality: { rows: 240, duration_s: 60, valid_fraction: 1, driven_fraction: 1, rpm_cv_pct: 0.5, driven_rows: 240 },
  duplicate_of: null, rejected: !eligible,
  tasks: Object.fromEntries(TASK_KEYS.map((t) => [t, { eligible: (t === 'healthy_reference' || t === 'anomaly_model') ? eligible : false, scope: 'PHYSICAL', label_status: 'x', reasons }])),
});
const BASE = {
  mode: 'PHYSICAL', engine: 'continuous-intelligence-v1', policy: POLICY, generated_at: 1800000000,
  readiness: { state: 'INSUFFICIENT_EVIDENCE', detail: '0 of 4 eligible sessions needed before a dataset can be built' },
  qualification: {
    class_counts: { PHYSICAL_UNVERIFIED: 2, TEST_GENERATED_PHYSICAL: 1 }, handovers: [],
    funnel: [
      { stage: 'Recorded sessions', count: 3, detail: '3 physical recordings found' }, { stage: 'Provenance accepted', count: 0, detail: 'VERIFIED_PHYSICAL' },
      { stage: 'Quality accepted', count: 0, detail: 'q' }, { stage: 'De-duplicated', count: 0, detail: 'd' },
      { stage: 'Eligible for reference learning', count: 0, detail: 'e' }, { stage: 'Recovery handovers', count: 0, detail: 'h' },
    ],
    sessions: [
      sessionRow('20261120_193809_physical', 'PHYSICAL_UNVERIFIED', false, ['recording class PHYSICAL_UNVERIFIED: nothing records which device produced it (physical learning needs VERIFIED_PHYSICAL)']),
      sessionRow('t_fixture', 'TEST_GENERATED_PHYSICAL', false, ['written by a test']),
    ],
  },
  datasets: [], jobs: [], models: [], active_model: null, shadow: [], history: [], knowledge: [],
  drift: { status: 'UNAVAILABLE', reason: 'no active reference model; there is nothing to measure drift against', never_modifies_model: true },
  forecast_calibration: { status: 'UNAVAILABLE', reason: 'Page 3 has no verified forecast history yet', scope: 'SIMULATION results do not transfer to the physical motor' },
  limitations: ['there are zero VERIFIED_PHYSICAL recordings; physical learning is unavailable until verified evidence exists', 'detection recall is unavailable without independently labelled faults'],
  families: [{ family: 'robust_reference', supported: true, description: 'per-speed-bin reference' }, { family: 'fault_model', supported: false, reason: 'no independently confirmed fault labels' }],
};
const MODEL = {
  id: 'MDL-PHY-0001', family: 'robust_reference', version: 1, state: 'VALIDATED', created_at: 1800000000, dataset_id: 'DS-PHY-0001', dataset_fingerprint: 'abcdef1234567890',
  validation: {
    criteria: [{ id: 'V1', name: 'validation covered', passed: true, detail: '120 rows' }, { id: 'V2', name: 'validation false-alarm rate', passed: true, detail: '1.0 %' }],
    passed: true, false_alarm: { rate: 0.01 }, detection_recall: { status: 'UNAVAILABLE', reason: 'no independently labelled fault recordings exist' },
  },
  holdout: null, limitations: ['learned from unconfirmed-healthy candidate windows'], artifact: { digest: 'd'.repeat(64), threshold_z: 3.1, bin_rows: { 6: 400 }, bin_rpm: 250 },
};
const ELIGIBLE = { ...BASE, readiness: { state: 'CANDIDATES_ONLY', detail: 'candidate models exist; none is active' }, models: [MODEL] };

describe('Page 7 — ContinuousIntelligencePage', () => {
  beforeEach(() => { vi.restoreAllMocks(); localStorage.clear(); });

  it('a failed state load shows the error and no invented readiness, 0 / N counts or next step', async () => {
    vi.spyOn(api, 'continuousState').mockRejectedValue(new Error('forced failure'));
    render(<ContinuousIntelligencePage mode="SIMULATION" role="operator" go={() => {}} />);
    expect(await screen.findByText(/forced failure/)).toBeInTheDocument();
    expect(screen.queryByTestId('p7-tile-ready')).toBeNull();
    expect(screen.queryByTestId('p7-tile-eligible')).toBeNull();
    expect(screen.queryByTestId('p7-next')).toBeNull();
  });

  it('states honestly that physical learning has no verified evidence, and shows no model', async () => {
    vi.spyOn(api, 'continuousState').mockResolvedValue(BASE);
    const { container } = render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" />);
    expect(await screen.findByTestId('p7-tile-ready')).toHaveTextContent(/Insufficient Evidence/i);
    expect(screen.getByTestId('p7-tile-eligible')).toHaveTextContent('0 / 4');
    expect(screen.getByTestId('p7-tile-active')).toHaveTextContent('None');
    expect(screen.getByTestId('p7-what')).toHaveTextContent(/waiting for verified evidence/i);
    expect(screen.getByTestId('p7-limits')).toHaveTextContent(/zero VERIFIED_PHYSICAL/);
    expect(screen.getByTestId('p7-tile-drift')).toHaveTextContent(/Unavailable/i);
    expect(container.textContent).not.toMatch(/\b(99|100)\s?%/);
  });

  it('explains why a recording is rejected when its session is selected', async () => {
    vi.spyOn(api, 'continuousState').mockResolvedValue(BASE);
    render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Learning & Calibration/i }));
    const btn = await screen.findByRole('button', { name: /20261120_193809_physic/i });
    fireEvent.click(btn);
    const why = await screen.findByTestId('p7-why');
    expect(why).toHaveTextContent(/Not eligible/);
    expect(why).toHaveTextContent(/physical learning needs VERIFIED_PHYSICAL/);
  });

  it('reports a refused dataset without pretending training happened', async () => {
    vi.spyOn(api, 'continuousState').mockResolvedValue(BASE);
    const ds = vi.spyOn(api, 'continuousDataset').mockResolvedValue({ id: null, status: 'INSUFFICIENT_EVIDENCE', message: '0 eligible verified physical sessions; at least 4 are required' });
    render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Learning & Calibration/i }));
    fireEvent.click(await screen.findByTestId('p7-build-dataset'));
    await waitFor(() => expect(ds).toHaveBeenCalledWith('PHYSICAL', { task: 'healthy_reference' }));
    expect(await screen.findByTestId('p7-notice')).toHaveTextContent(/at least 4 are required/);
    expect(screen.getByText(/No dataset yet/)).toBeInTheDocument();
  });

  it('viewers cannot start jobs or change models', async () => {
    vi.spyOn(api, 'continuousState').mockResolvedValue(ELIGIBLE);
    render(<ContinuousIntelligencePage mode="PHYSICAL" role="viewer" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Learning & Calibration/i }));
    expect(await screen.findByTestId('p7-train')).toBeDisabled();
    expect(screen.getByTestId('p7-build-dataset')).toBeDisabled();
    fireEvent.click(screen.getByRole('tab', { name: /Models & Validation/i }));
    fireEvent.click(await screen.findByTestId('p7-model-MDL-PHY-0001'));
    expect(screen.getByTestId('p7-activate-btn')).toBeDisabled();
    expect(screen.getByTestId('p7-reject-btn')).toBeDisabled();
  });

  it('a validated model cannot be activated until the champion comparison passes, then activation requires confirmation', async () => {
    const st = vi.spyOn(api, 'continuousState').mockResolvedValue(ELIGIBLE);
    const passed = { verdict: 'ELIGIBLE_NO_CHAMPION', reason: 'no champion exists; the candidate meets the absolute holdout policy', challenger: { false_alarm: { rate: 0.012 } }, champion: null, checks: [{ id: 'H1', name: 'holdout false-alarm within policy', passed: true, detail: '1.20 %' }], holdout_sessions: 1, holdout_rows: 240 };
    const cmp = vi.spyOn(api, 'continuousCompare').mockImplementation(async () => {
      st.mockResolvedValue({ ...ELIGIBLE, models: [{ ...MODEL, holdout: passed }] });
      return {};
    });
    const act = vi.spyOn(api, 'continuousActivate').mockResolvedValue({});
    render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Models & Validation/i }));
    fireEvent.click(await screen.findByTestId('p7-model-MDL-PHY-0001'));
    expect(screen.getByTestId('p7-recall-unavail')).toHaveTextContent(/UNAVAILABLE/);
    expect(screen.getByTestId('p7-activate-btn')).toBeDisabled();
    fireEvent.click(screen.getByTestId('p7-compare-btn'));
    await waitFor(() => expect(cmp).toHaveBeenCalledWith('PHYSICAL', 'MDL-PHY-0001'));
    await waitFor(() => expect(screen.getByTestId('p7-activate-btn')).toBeEnabled());
    expect(screen.getByTestId('p7-compare')).toHaveTextContent(/no champion exists/i);
    fireEvent.click(screen.getByTestId('p7-activate-btn'));
    expect(act).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByTestId('p7-confirm-activate'));
    await waitFor(() => expect(act).toHaveBeenCalledWith('PHYSICAL', 'MDL-PHY-0001', { reason: 'operator activation' }));
  });

  it('a retained champion keeps Activate disabled and says why', async () => {
    const holdout = {
      verdict: 'CHAMPION_RETAINED', reason: 'no false-alarm regression not satisfied — the champion is retained', challenger: { false_alarm: { rate: 0.05 } },
      champion: { model: 'MDL-PHY-0000', false_alarm: { rate: 0.01 } }, checks: [{ id: 'H2', name: 'no false-alarm regression', passed: false, detail: 'Δ +4.00 pp' }], holdout_sessions: 1, holdout_rows: 240,
    };
    vi.spyOn(api, 'continuousState').mockResolvedValue({ ...ELIGIBLE, models: [{ ...MODEL, holdout }] });
    render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Models & Validation/i }));
    fireEvent.click(await screen.findByTestId('p7-model-MDL-PHY-0001'));
    expect(screen.getByTestId('p7-activate-btn')).toBeDisabled();
    expect(screen.getByTestId('p7-compare')).toHaveTextContent(/champion is retained/);
  });

  it('shows real job progress and a cancel control while training runs', async () => {
    vi.spyOn(api, 'continuousState').mockResolvedValue({ ...BASE, jobs: [{ id: 'TJ-PHY-0001', status: 'RUNNING', phase: 'fitting reference on train sessions only', progress: 0.45, created_at: 1800000000 }] });
    const cancel = vi.spyOn(api, 'continuousCancel').mockResolvedValue({});
    render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Learning & Calibration/i }));
    const bar = await screen.findByRole('progressbar');
    expect(bar).toHaveAttribute('aria-valuenow', '45');
    fireEvent.click(screen.getByTestId('p7-cancel'));
    await waitFor(() => expect(cancel).toHaveBeenCalledWith('PHYSICAL', 'TJ-PHY-0001'));
  });

  it('simulation mode is labelled research and keeps the attestation section under Models & Validation', async () => {
    vi.spyOn(api, 'continuousState').mockResolvedValue({ ...BASE, mode: 'SIMULATION' });
    render(<ContinuousIntelligencePage mode="SIMULATION" role="operator" legacyLabel="Simulation attestation" legacyNode={<div data-testid="legacy-node">attestation</div>} />);
    expect(await screen.findByText(/Simulation research — never physical proof/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: /Models & Validation/i }));
    expect(await screen.findByTestId('legacy-node')).toBeInTheDocument();
    expect(screen.getByTestId('learning-page')).toHaveAttribute('data-mode', 'SIMULATION');
  });

  it('drift summary separates drift from operating context and never offers to change the model', async () => {
    const drift = {
      status: 'SIGNIFICANT', psi: 0.41, thresholds: { psi_moderate: 0.1, psi_significant: 0.25 }, method: 'population stability index',
      suggestion: 'collect qualified evidence; the active model is not changed automatically', operating_context: { familiar_rows: 90, unfamiliar_rows: 10 },
    };
    vi.spyOn(api, 'continuousState').mockResolvedValue({ ...ELIGIBLE, drift });
    render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" />);
    expect(await screen.findByTestId('p7-drift-card')).toHaveTextContent(/PSI 0.41/);
    expect(screen.getByTestId('p7-drift-card')).toHaveTextContent(/never acted on/);
    expect(screen.getByTestId('p7-context-card')).toHaveTextContent(/Unfamiliar speed bins/);
    expect(screen.queryByRole('button', { name: /retrain|replace|overwrite/i })).toBeNull();
  });

  it('renders a non-blocking 5-stage Learning Flow & Readiness Strip with live counts and direct tab jumps', async () => {
    vi.spyOn(api, 'continuousState').mockResolvedValue(BASE);
    const { container } = render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" />);
    const strip = await screen.findByTestId('p7-flow-strip');
    expect(strip).toBeInTheDocument();

    for (const [id, text] of [
      ['select', '1. Select recording'],
      ['suitability', '2. Check suitability'],
      ['prepare', '3. Prepare learning'],
      ['validate', '4. Validate results'],
      ['manage', '5. Manage model'],
    ]) {
      const btn = screen.getByTestId(`p7-stage-${id}`);
      expect(btn).toHaveTextContent(text);
      expect(btn).toBeEnabled();
    }

    expect(screen.getByTestId('p7-flow-next')).toHaveTextContent(/What to do next/i);
    expect(screen.getByTestId('p7-flow-completed')).toHaveTextContent('Recordings: 0 / 4 eligible (3 recorded)');
    expect(screen.getByTestId('p7-flow-completed')).toHaveTextContent('Datasets: 0');
    expect(screen.getByTestId('p7-flow-completed')).toHaveTextContent('Trained models: 0');
    expect(screen.getByTestId('p7-flow-completed')).toHaveTextContent('Champion comparison: Not run');
    expect(screen.getByTestId('p7-flow-unavailable')).toHaveTextContent('Active model: None');
    expect(screen.getByTestId('p7-flow-unavailable')).toHaveTextContent('Detection recall: UNAVAILABLE');
    expect(screen.getByTestId('p7-flow-unavailable')).toHaveTextContent('Physical calibration prerequisites pending');

    // Stage jumps switch tabs cleanly without blocking.
    fireEvent.click(screen.getByTestId('p7-stage-select'));
    expect(screen.getByRole('tab', { name: /Learning & Calibration/i })).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(screen.getByTestId('p7-stage-suitability'));
    expect(screen.getByRole('tab', { name: /Overview & Readiness/i })).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(screen.getByTestId('p7-stage-validate'));
    expect(screen.getByRole('tab', { name: /Models & Validation/i })).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(screen.getByTestId('p7-stage-prepare'));
    expect(screen.getByRole('tab', { name: /Learning & Calibration/i })).toHaveAttribute('aria-selected', 'true');

    // Zero C1-C6 labels in visible text.
    expect(container.textContent).not.toMatch(/\bC[1-6]\b/);
  });

  it('distinguishes statistical reference learning from neural/candidate training and keeps secondary details in AdvancedDisclosure', async () => {
    const withPlan = {
      ...BASE,
      calibration_plan: {
        channel_coverage: { with_vib_rms: 0, with_acoustic: 0, total_sessions: 2, max_rpm_observed: 0 },
        tasks: [
          { task: 'healthy_reference', title: 'Healthy reference', eligible_count: 0, required_count: 4, status: 'INSUFFICIENT_EVIDENCE', ready: false, blocking_prerequisites: ['needs 4 driven runs'] },
        ],
      },
    };
    vi.spyOn(api, 'continuousState').mockResolvedValue(withPlan);
    render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" legacyNode={<div data-testid="phys-legacy">ref capture</div>} />);

    const fam = await screen.findByTestId('p7-families');
    expect(fam).toHaveTextContent(/Statistical reference learning/i);
    expect(fam).toHaveTextContent(/Neural \/ candidate model training/i);
    expect(screen.getByTestId('p7-split-disclosure')).not.toHaveAttribute('open');
    expect(screen.getByTestId('p7-calibration-disclosure')).not.toHaveAttribute('open');

    fireEvent.click(screen.getByTestId('p7-stage-prepare'));
    expect(await screen.findByTestId('p7-neural-learning-section')).toHaveTextContent(/Neural \/ Candidate Model Training/i);

    fireEvent.click(screen.getByTestId('p7-stage-manage'));
    expect(await screen.findByTestId('p7-candidate-models-section')).toHaveTextContent(/Neural \/ Candidate Model Training/i);
    expect(screen.getByTestId('p7-attestation-section')).toHaveTextContent(/Statistical Reference Learning/i);
    expect(screen.getByTestId('phys-legacy')).toBeInTheDocument();
  });

  it('requires two-step confirmation for rollback when an active model exists', async () => {
    const activeModel = { ...MODEL, state: 'ACTIVE' };
    vi.spyOn(api, 'continuousState').mockResolvedValue({
      ...ELIGIBLE,
      readiness: { state: 'ACTIVE_MODEL', detail: 'active model present' },
      active_model: activeModel,
      models: [activeModel],
    });
    const rb = vi.spyOn(api, 'continuousRollback').mockResolvedValue({});
    render(<ContinuousIntelligencePage mode="PHYSICAL" role="operator" />);
    fireEvent.click(await screen.findByTestId('p7-stage-manage'));
    fireEvent.click(await screen.findByTestId('p7-rollback'));
    expect(rb).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByTestId('p7-confirm-rollback'));
    await waitFor(() => expect(rb).toHaveBeenCalledWith('PHYSICAL', { reason: 'operator rollback' }));
  });
});
