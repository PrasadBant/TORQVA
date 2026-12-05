import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { DiagnosticInvestigationPage } from '../pages/investigation/DiagnosticInvestigationPage.jsx';
import { api } from '../shared/api.js';

const MOCK_PHYS_STATE = {
  mode: 'PHYSICAL',
  generated_at: 1800000010,
  online: true,
  device_id: 'RIG-1',
  session_id: 'physical-live',
  investigation_id: 'INV-PHY-0001',
  incident_id: 'PHY-INC-0001',
  overall: { state: 'INVESTIGATION_ACTIVE', label: 'Leading hypothesis: Increased mechanical resistance or shaft load demand (Moderate support)', tone: 'warn' },
  summary: {
    what: '2 explanation(s) evaluated from shared anomaly, prediction & Page 4 handoff',
    leading: 'Increased mechanical resistance or shaft load demand — Moderate support (supported)',
    alternatives: ['Abnormal electrical demand (BTS7960 / winding draw)'],
    contradicting: [],
    missing: ['Shaft torque sensor or free-spin manual drag inspection (unmeasured on bench rig)'],
    next: 'Inspect bus voltage vs terminal load & free-spin current',
  },
  selected_hypothesis_id: 'HYP-PHY-0001',
  hypotheses: [
    {
      hypothesis_id: 'HYP-PHY-0001',
      category: 'mechanical_resistance_demand',
      title: 'Increased mechanical resistance or shaft load demand',
      explanation: 'Elevated current paired with reduced shaft speed under normal bus voltage suggests mechanical drag — not a confirmed bearing failure.',
      engineering_rationale: 'DC motor torque rises with current while opposing mechanical friction slows steady RPM.',
      status: 'SUPPORTED',
      qualitative_support: 'Moderate support',
      support_score: 0.72,
      probability_calibrated: false,
      calibrated_probability: null,
      independent_evidence_groups: ['electrical_demand', 'mechanical_speed'],
      contradicting_groups: [],
      supporting_evidence: [
        { summary: 'Motor current 3.4 A elevated', relation: 'SUPPORTS', evidence_group: 'electrical_demand', signal: 'current', provenance: 'MEASURED' },
        { summary: 'Measured speed 940 rpm depressed under drive', relation: 'SUPPORTS', evidence_group: 'mechanical_speed', signal: 'rpm', provenance: 'MEASURED' },
      ],
      contradicting_evidence: [],
      missing_evidence: ['Shaft torque sensor or free-spin manual drag inspection'],
      evidence_dependencies: ['Derived input power grouped with current/voltage'],
      method_used: 'engineering_rule + multisensor_dependency',
      prior_assumptions: 'Qualitative evidence-group priors (no empirical physical fault probabilities exist yet)',
      suggested_diagnostic_evidence: ['Manually inspect shaft coupling drag with power off'],
      related_historical_cases: ['S-PHYS-01'],
      limitations: ['No shaft torque sensor installed'],
      rank: 1,
    },
    {
      hypothesis_id: 'HYP-PHY-0002',
      category: 'abnormal_electrical_demand',
      title: 'Abnormal electrical demand (BTS7960 / winding draw)',
      explanation: 'Excess electrical draw could stem from winding or driver loss.',
      engineering_rationale: 'Electrical drive inefficiencies raise INA219 current.',
      status: 'SUSPECTED',
      qualitative_support: 'Limited support',
      support_score: 0.41,
      probability_calibrated: false,
      calibrated_probability: null,
      independent_evidence_groups: ['electrical_demand'],
      contradicting_groups: [],
      supporting_evidence: [{ summary: 'Elevated current 3.4 A', relation: 'SUPPORTS', evidence_group: 'electrical_demand', signal: 'current', provenance: 'MEASURED' }],
      contradicting_evidence: [],
      missing_evidence: ['No-load decoupled current baseline'],
      evidence_dependencies: [],
      method_used: 'engineering_rule + multisensor_dependency',
      prior_assumptions: 'Qualitative',
      suggested_diagnostic_evidence: ['Measure no-load current'],
      related_historical_cases: [],
      limitations: ['Needs decoupled check'],
      rank: 2,
    },
  ],
  knowledge_graph: {
    width: 1120,
    height: 360,
    nodes: [
      { id: 'anom:A1', type: 'observed_anomaly', label: 'High current anomaly', detail: '3.4 A observed', x: 90, y: 48, layer: 'col0' },
      { id: 'sig:current', type: 'sensor_measurement', label: 'Motor current: 3.4 A', detail: 'source=MEASURED', x: 295, y: 48, layer: 'col1', provenance: 'MEASURED' },
      { id: 'ev:1', type: 'supporting_evidence', label: 'Motor current 3.4 A elevated', detail: 'electrical_demand', x: 520, y: 48, layer: 'col2', hypothesis_id: 'HYP-PHY-0001' },
      { id: 'HYP-PHY-0001', type: 'candidate_hypothesis', label: 'Mechanical resistance', detail: 'Drag hypothesis', x: 745, y: 48, layer: 'col3', hypothesis_id: 'HYP-PHY-0001', support_score: 0.72, qualitative_support: 'Moderate support' },
    ],
    edges: [
      { id: 'E-001', source: 'sig:current', target: 'ev:1', type: 'derived_from', label: 'signal' },
      { id: 'E-002', source: 'ev:1', target: 'HYP-PHY-0001', type: 'supports', label: 'supports', hypothesis_id: 'HYP-PHY-0001' },
    ],
  },
  evidence_matrix: {
    rows: ['Increased mechanical resistance'],
    row_ids: ['HYP-PHY-0001'],
    columns: ['Current', 'RPM', 'Voltage', 'Temp', 'Motion', 'Temporal', 'Quality', 'History', 'Operator'],
    values: [[0.85, 0.85, 0.45, 0.0, 0.0, 0.0, 1.0, 0.45, null]],
    cell_notes: [['Motor current 3.4 A elevated', 'Measured speed 940 rpm depressed', 'Bus voltage steady', 'Neutral', 'Neutral', 'No cue', 'High quality', 'Case S-PHYS-01', 'No operator note']],
    cell_states: [['SUPPORTS', 'SUPPORTS', 'CONTEXT_DEPENDENT', 'NEUTRAL', 'NEUTRAL', 'NEUTRAL', 'SUPPORTS', 'CONTEXT_DEPENDENT', 'MISSING']],
  },
  temporal_analysis: { available: true, cues: ['Current surge preceded thermal rise by 4.0 s'], onsets: [] },
  bayesian_inference: { available: false, probability_calibrated: false, reason: 'Physical Bayesian priors unavailable (0 verified physical fault recordings).' },
  next_evidence_plan: [{ action: 'Inspect bus voltage vs terminal load & free-spin current', separates: ['Mechanical resistance', 'Electrical demand'], rationale: 'Separates load vs winding draw' }],
  methods: [{ method_id: 'engineering_rules', name: 'Engineering domain rule reasoning', purpose: 'Maps physical channels', applicable: true, status: 'ACTIVE', limitations: 'Cannot prove cause alone', cost: '< 1 ms' }],
  similar_cases: { cases: [{ case_id: 'S-PHYS-01', provenance: 'PHYSICAL_UNVERIFIED', verified_physical: false, similarity_score: 0.84, qualitative_match: 'High', matching_features: ['current', 'rpm'], different_features: [], previous_conclusion: 'Drag check', verified_outcome: 'UNVERIFIED' }], note: 'Feature proximity only' },
  revisions: [{ revision_id: 'REV-PHY-0001', at: 1800000010, trigger: 'evidence_update', changes: ['Mechanical resistance: SUSPECTED -> SUPPORTED'] }],
  initial_vs_current: { initial_leading: 'Mechanical resistance', initial_status: 'SUSPECTED', current_leading: 'Mechanical resistance', current_status: 'SUPPORTED', revision_count: 1 },
  observations: [],
  experiments: [],
  timeline: [],
  sensor_quality: { missing_signals: [], stale_signals: [] },
  page4_handover: { contract: 'page5-investigation-evidence-v1', selected_recommendation_id: 'REC-PHY-0001', suspected_only: true },
  page6_handover: { contract_version: 'page6-investigation-outcome-v1', hypothesis_id: 'HYP-PHY-0001', hypothesis_status: 'SUPPORTED', verification_required: true, remaining_uncertainty: ['Needs verification'] },
};

describe('Page 5 — DiagnosticInvestigationPage UI & interactions', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('renders competing hypotheses, interactive graph node/table/filter, matrix cell selection, and observation logging', async () => {
    vi.spyOn(api, 'invState').mockResolvedValue(MOCK_PHYS_STATE);
    const invObserve = vi.spyOn(api, 'invObserve').mockResolvedValue({
      observation: { observation_id: 'OBS-PHY-0001', provenance: 'OPERATOR_REPORTED' },
      investigation: { ...MOCK_PHYS_STATE, observations: [{ observation_id: 'OBS-PHY-0001', category: 'visual_inspection', observation: 'Checked coupling rub', at: 1800000020 }] },
    });

    render(<DiagnosticInvestigationPage mode="PHYSICAL" stream={{ snap: { handshake: true, origin: 'physical_device', telemetry_fresh: true } }} role="operator" />);
    expect(await screen.findByTestId('investigation-page')).toBeInTheDocument();
    expect(screen.getByTestId('inv5-hyp-mechanical_resistance_demand')).toBeInTheDocument();

    // Graph node selection + table toggle inside collapsed fault knowledge graph disclosure
    fireEvent.click(screen.getByTestId('inv5-graph-disclosure').querySelector('summary'));
    fireEvent.click(screen.getByTestId('inv5-node-sig:current'));
    expect(screen.getByTestId('inv5-graph-selection')).toHaveTextContent('Motor current: 3.4 A');
    fireEvent.click(screen.getByTestId('inv5-graph-table-toggle'));
    expect(screen.getByTestId('inv5-graph-table')).toBeInTheDocument();

    // Methodology & priors inside AdvancedDisclosure
    fireEvent.click(screen.getByText(/Methodology, Bayesian priors, analytical weighting & recovery handover/i));
    expect(screen.getByTestId('inv5-engineer-detail')).toHaveTextContent('electrical_demand');

    // Observation submission directly accessible on main workspace
    fireEvent.change(screen.getByTestId('inv5-obs-input'), { target: { value: 'Checked coupling rub physically' } });
    fireEvent.click(screen.getByTestId('inv5-obs-submit'));
    await waitFor(() => expect(invObserve).toHaveBeenCalledTimes(1));

    // Permanently disabled physical Experiments tab is cleanly omitted in Physical mode
    expect(screen.queryByRole('tab', { name: /Experiments/i })).toBeNull();
  });

  it('shows the five status words, a status key and a matrix colour key, and explains a cell in plain language', async () => {
    vi.spyOn(api, 'invState').mockResolvedValue(MOCK_PHYS_STATE);
    render(<DiagnosticInvestigationPage mode="PHYSICAL" stream={{ snap: { handshake: true, origin: 'physical_device', telemetry_fresh: true } }} role="operator" />);
    const row = await screen.findByTestId('inv5-hyp-mechanical_resistance_demand');
    // the backend status is shown as a word, never as the raw enum
    expect(row).toHaveTextContent('Supported');
    expect(row.textContent).not.toMatch(/SUSPECTED|STRONGLY_SUPPORTED|INSUFFICIENT_EVIDENCE/);
    // nothing is called confirmed without a documented confirmation
    expect(screen.getByTestId('investigation-page').querySelector('[data-testid="inv5-hypothesis-list"]').textContent).not.toMatch(/Confirmed/);
    // status key: five meanings
    const key = screen.getByTestId('inv5-status-key');
    for (const w of ['Suspected', 'Supported', 'Confirmed', 'Contradicted', 'Insufficient evidence']) expect(key).toHaveTextContent(w);
    expect(key).toHaveTextContent(/never set automatically/i);
    // matrix key with the matrix's own colours
    const legend = screen.getByTestId('inv5-matrix-legend');
    expect(legend.querySelectorAll('li')).toHaveLength(4);
    expect(legend).toHaveTextContent(/missing or unavailable/i);
    // cell readout
    const cell = screen.getByTestId('inv5-evidence-matrix').querySelector('[role="gridcell"]');
    fireEvent.click(cell);
    const detail = await screen.findByTestId('inv5-matrix-cell-detail');
    expect(detail.textContent).not.toMatch(/\b(SUPPORTS|CONTEXT_DEPENDENT|NEUTRAL|MISSING)\b/);
    expect(detail.textContent.length).toBeGreaterThan(40);
  });

  it('supports Simulation Mode experiments via isolated /investigation/experiments endpoint', async () => {
    const simState = { ...MOCK_PHYS_STATE, mode: 'SIMULATION', bayesian_inference: { available: true, probability_calibrated: true, scope: 'SIMULATION_SYNTHETIC_ONLY', top: 'overload', label: 'confident', note: 'Simulation Bayes' } };
    vi.spyOn(api, 'invState').mockResolvedValue(simState);
    const invExp = vi.spyOn(api, 'invExperiment').mockResolvedValue({
      experiment: { experiment_id: 'EXP-SIM-0001', pattern: 'T1', status: 'COMPLETED', reason: 'Updated overload posterior' },
      investigation: simState,
    });

    render(<DiagnosticInvestigationPage mode="SIMULATION" d={{ status: { t: 25 } }} role="operator" />);
    await screen.findByTestId('investigation-page');
    fireEvent.click(screen.getByRole('tab', { name: /Simulation Experiments/i }));
    fireEvent.click(screen.getByTestId('inv5-exp-run'));
    await waitFor(() => expect(invExp).toHaveBeenCalledTimes(1));
    expect(await screen.findByTestId('inv5-exp-result')).toHaveTextContent('EXP-SIM-0001');
  });
});
