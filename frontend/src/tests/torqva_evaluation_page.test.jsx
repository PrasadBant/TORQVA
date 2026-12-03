import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { PerformanceEvaluationPage } from '../pages/evaluation/PerformanceEvaluationPage.jsx';
import { api } from '../shared/api.js';

// Explicitly labelled test FIXTURES (shape of /evaluation/state). Numbers are fixture values, not measurements.
const ratio = (k, n) => ({ value: n ? k / n : null, k, n, ci95: n ? { lo: Math.max(0, k / n - 0.2), hi: Math.min(1, k / n + 0.2) } : null, reason: n ? null : 'undefined' });
const arm = (tp, fp, tn, fn, kinds) => ({
  matrix: { tp, fp, tn, fn }, n: tp + fp + tn + fn, precision: ratio(tp, tp + fp), recall: ratio(tp, tp + fn), specificity: ratio(tn, tn + fp), f1: 0.7,
  false_positive_rate: ratio(fp, fp + tn), false_negative_rate: ratio(fn, fn + tp), per_fault_recall: kinds,
  detection_delay_s: { n: 3, median: 1.5, p90: 3, note: 'only detections at or after the true onset are timed' },
  cases: [
    { id: 'H1', kind: 'healthy', magnitude: 0, faulty: false, detected: false, outcome: 'TN' },
    { id: 'OC1', kind: 'overcurrent_step', magnitude: 0.3, faulty: true, detected: tp > 5, outcome: tp > 5 ? 'TP' : 'FN' },
  ],
});
const RUN = {
  id: 'BM-0001', mode: 'SIMULATION', status: 'COMPLETED', seed: 777, suites: ['anomaly_vs_thresholds'], created_at: 1800000000, finished_at: 1800000100, created_by: 'op', progress: 1, phase: 'done',
  environment: { python: '3.12.0' }, reproduce: 'POST /api/torqva/evaluation/runs?mode=SIMULATION with suites=[...] and seed=777', definitions: { anomaly_vs_thresholds: 'abc123' },
  results: {
    anomaly_vs_thresholds: {
      n_faulty: 11, n_healthy: 6, scope: 'SYNTHETIC',
      torqva_page2: arm(11, 0, 6, 0, { overcurrent_step: ratio(3, 3) }), fixed_threshold_baseline: arm(4, 0, 6, 7, { overcurrent_step: ratio(1, 3) }),
      comparison: { torqva_better_on: ['recall'], baseline_better_on: [] },
      limitations: ['17 synthetic scenarios: intervals are wide and zero errors would not establish perfection', 'no physical accuracy is implied'],
    },
    anomaly_ablation: {
      variants: { engineering_only: { recall: ratio(2, 11), specificity: ratio(6, 6), f1: 0.3 }, statistical_only: { recall: ratio(10, 11), specificity: ratio(6, 6), f1: 0.95 }, hybrid: { recall: ratio(11, 11), specificity: ratio(6, 6), f1: 1 } },
      layers_observed: ['Layer A (Engineering)'], runtime_cost: 'filter', limitations: ['no hardware protection is disabled: variants filter analysis output only'],
    },
    forecast_vs_persistence: {
      by_signal: { housing: { unit: '°C', origins: 20, mae: 0.24, persistence_mae: 0.83, skill_vs_persistence: 0.71, observed_interval_coverage: 0.6, coverage_ci95: { lo: 0.4, hi: 0.77 }, verdict: 'beats persistence' } },
      limitations: ['synthetic dynamics; physical forecast calibration is unvalidated'],
    },
    system_latency: { by_call: { overview: { calls: 25, p50_ms: 8.6, p95_ms: 10.3, p99_ms: 12, max_ms: 12, errors: 0 } }, process_rss_mb: null, process_rss_note: 'psutil is not installed; process memory was not measured', limitations: ['in-process calls'] },
    copilot_grounding: {
      questions: 4, passed: 4, evaluated: 'deterministic no-model answers only',
      cases: [{ question: 'What is the condition right now?', expected_present: true, forbidden_present: [], claim_flags: [], latency_ms: 5 }],
      raw_llm: { status: 'NOT_RUN', reason: 'the language model is optional and was not queried' },
    },
  },
};
const STATE = {
  mode: 'SIMULATION', engine: 'performance-evaluation-v1', generated_at: 1800000200, latest: RUN,
  runs: [{ id: 'BM-0001', mode: 'SIMULATION', status: 'COMPLETED', seed: 777, created_at: 1800000000, suites: ['anomaly_vs_thresholds'], progress: 1, phase: 'done' }],
  catalogue: {
    suites: [
      { id: 'anomaly_vs_thresholds', title: 'Anomaly detection vs fixed thresholds', scope: 'SYNTHETIC', definition_digest: 'abc123' },
      { id: 'forecast_vs_persistence', title: 'Forecast accuracy vs persistence', scope: 'SYNTHETIC', definition_digest: 'def456' },
    ],
    not_run: [
      { id: 'recovery_unseen', title: 'Recovery Verification (Page 6) on unseen scenarios', reason: 'needs intervention-bearing recordings' },
      { id: 'physical_accuracy', title: 'Physical detection / forecast / recovery accuracy', reason: 'there are zero VERIFIED_PHYSICAL recordings' },
    ],
    development_vs_heldout: 'these scenarios were not used to tune any parameter in this release',
  },
  motor: { status: 'UNAVAILABLE', reason: 'simulated motor values are not motor operating performance evidence' },
  communication: { status: 'UNAVAILABLE', reason: 'no device link exists in simulation mode' },
  physical_validation: { status: 'UNAVAILABLE', verified_physical_sessions: 0 }, pdf_export_available: false, pdf_note: 'no PDF generator is installed',
  copilot_context: { headline: 'synthetic anomaly benchmark BM-0001: Page 2 recall 1.00 / FPR 0.00 vs fixed thresholds recall 0.36 / FPR 0.00 (n=17)' },
};
const EMPTY = { ...STATE, runs: [], latest: null, copilot_context: { headline: null } };

describe('Page 8 — PerformanceEvaluationPage', () => {
  beforeEach(() => { vi.restoreAllMocks(); localStorage.clear(); });

  it('with no run: says nothing was measured, keeps physical accuracy unavailable, and shows metric key and not-evaluated disclosures', async () => {
    vi.spyOn(api, 'evaluationState').mockResolvedValue(EMPTY);
    render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" />);
    expect(await screen.findByTestId('p8-tile-run')).toHaveTextContent('None yet');
    expect(screen.getByTestId('p8-tile-phys')).toHaveTextContent(/Unavailable/);
    expect(screen.getByTestId('p8-scope')).toHaveTextContent(/unavailable/i);
    expect(screen.getByTestId('p8-summary')).toHaveTextContent(/No benchmark has been run/);
    expect(screen.getByTestId('p8-phys-gap')).toHaveTextContent(/Physical accuracy: unavailable/);
    expect(screen.getByTestId('p8-phys-gap')).toHaveTextContent(/0 verified physical recordings/);
    const key = screen.getByTestId('p8-metric-key');
    expect(key).toHaveTextContent(/Recall/);
    expect(key).toHaveTextContent(/Higher is better/);
    expect(key).toHaveTextContent(/False-Positive Rate/);
    expect(key).toHaveTextContent(/Lower is better/);
    expect(key).toHaveTextContent(/Forecast MAE/);
    expect(key).toHaveTextContent(/Forecast Skill/);
    expect(key).toHaveTextContent(/Higher \(> 0\) is better/);
    expect(key).toHaveTextContent(/Interval Coverage/);
    expect(key).toHaveTextContent(/Closer to nominal 90% is better/);
    fireEvent.click(screen.getByRole('tab', { name: /Detailed Evaluation/i }));
    expect(await screen.findByTestId('p8-methodology-disclosure')).toBeInTheDocument();
    expect(screen.getByTestId('p8-notrun')).toHaveTextContent(/zero VERIFIED_PHYSICAL/);
  });

  it('default Performance Summary shows Page 2 vs fixed-threshold charts, forecast table, metric key, and keeps extended matrices off the landing tab', async () => {
    vi.spyOn(api, 'evaluationState').mockResolvedValue(STATE);
    const { container } = render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" />);
    expect(await screen.findByTestId('p8-headline')).toHaveTextContent(/n=17/);
    expect(screen.getByTestId('p8-tile-recall')).toHaveTextContent('1.00 vs 0.36');
    expect(screen.getByTestId('p8-compare')).toHaveTextContent(/Fixed thresholds/);
    expect(screen.getByTestId('p8-summary')).toHaveTextContent(/better than fixed thresholds on recall/i);
    expect(screen.getByTestId('p8-limits')).toHaveTextContent(/zero errors would not establish perfection/);
    expect(screen.getByTestId('p8-forecast')).toHaveTextContent(/0\.600 \(0\.40–0\.77\)/);
    expect(screen.getByTestId('p8-forecast')).toHaveTextContent(/unvalidated/);
    expect(screen.queryByTestId('page2')).toBeNull();
    expect(screen.queryByTestId('baseline')).toBeNull();
    expect(screen.queryByTestId('p8-cases')).toBeNull();
    expect(container.textContent).not.toMatch(/\b(99|100)(\.\d+)?\s?%/);
    expect(container.textContent.toLowerCase()).not.toMatch(/overall accuracy/);
  });

  it('Method Comparison tab shows both confusion matrices, per-fault recall, and simulation artifact legacyNode', async () => {
    vi.spyOn(api, 'evaluationState').mockResolvedValue(STATE);
    render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" legacyNode={<div data-testid="sim-legacy">sim</div>} />);
    fireEvent.click(await screen.findByRole('tab', { name: /Method Comparison/i }));
    expect(await screen.findByTestId('page2')).toHaveTextContent(/Recall/);
    expect(screen.getByTestId('baseline')).toHaveTextContent(/4\/11/);
    expect(screen.getByTestId('p8-perfault')).toHaveTextContent(/overcurrent step/i);
    expect(screen.getByTestId('sim-legacy')).toBeInTheDocument();
  });

  it('failure analysis lists the baseline misses and refuses to call zero errors perfection', async () => {
    vi.spyOn(api, 'evaluationState').mockResolvedValue(STATE);
    render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Detailed Evaluation/i }));
    expect(await screen.findByTestId('p8-fail-baseline')).toHaveTextContent(/Missed/);
    expect(screen.getByTestId('p8-fail-page2')).toHaveTextContent(/does not establish perfect performance/);
  });

  it('scenario table filters by outcome', async () => {
    vi.spyOn(api, 'evaluationState').mockResolvedValue(STATE);
    render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Detailed Evaluation/i }));
    expect(await screen.findByTestId('p8-cases')).toHaveTextContent(/H1/);
    fireEvent.change(screen.getByTestId('p8-case-filter'), { target: { value: 'FN' } });
    expect(screen.getByTestId('p8-cases')).toHaveTextContent(/OC1/);
    expect(screen.getByTestId('p8-cases')).not.toHaveTextContent(/H1/);
    expect(screen.getByTestId('p8-ablation')).toHaveTextContent(/hybrid/i);
  });

  it('operators start a run with the chosen suites and seed; viewers cannot', async () => {
    vi.spyOn(api, 'evaluationState').mockResolvedValue(STATE);
    const run = vi.spyOn(api, 'evaluationRun').mockResolvedValue({ id: 'BM-0002' });
    const { unmount } = render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Benchmark History/i }));
    fireEvent.click(await screen.findByTestId('p8-suite-forecast_vs_persistence'));
    fireEvent.change(screen.getByTestId('p8-seed'), { target: { value: '42' } });
    fireEvent.click(screen.getByTestId('p8-run'));
    await waitFor(() => expect(run).toHaveBeenCalledWith('SIMULATION', { suites: ['anomaly_vs_thresholds'], seed: 42 }));
    unmount();
    render(<PerformanceEvaluationPage mode="SIMULATION" role="viewer" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Benchmark History/i }));
    expect(await screen.findByTestId('p8-run')).toBeDisabled();
  });

  it('shows real progress and a cancel control while a run is active, and loads picked historical runs via API', async () => {
    const running = { id: 'BM-0002', status: 'RUNNING', seed: 1, created_at: 1800000300, suites: [], progress: 0.5, phase: 'running forecast_vs_persistence' };
    const earlier = { id: 'BM-0000', status: 'COMPLETED', seed: 7, created_at: 1800000000, suites: ['anomaly_vs_thresholds'] };
    vi.spyOn(api, 'evaluationState').mockResolvedValue({ ...STATE, runs: [running, ...STATE.runs, earlier] });
    const cancel = vi.spyOn(api, 'evaluationCancel').mockResolvedValue({});
    const getRun = vi.spyOn(api, 'evaluationRunGet').mockResolvedValue({ ...RUN, id: 'BM-0000' });
    render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Benchmark History/i }));
    expect(await screen.findByRole('progressbar')).toHaveAttribute('aria-valuenow', '50');
    expect(screen.getByTestId('p8-run')).toBeDisabled();
    fireEvent.click(screen.getByTestId('p8-cancel'));
    await waitFor(() => expect(cancel).toHaveBeenCalledWith('SIMULATION', 'BM-0002'));
    fireEvent.click(screen.getByTestId('p8-pick-BM-0000'));
    await waitFor(() => expect(getRun).toHaveBeenCalledWith('SIMULATION', 'BM-0000'));
  });

  it('reports: JSON export, PDF honestly unavailable, reproduction details', async () => {
    vi.spyOn(api, 'evaluationState').mockResolvedValue(STATE);
    const rep = vi.spyOn(api, 'evaluationReport').mockResolvedValue({ report: { disclaimer: 'Internal' }, csv: 'a,b' });
    global.URL.createObjectURL = vi.fn(() => 'blob:x');
    global.URL.revokeObjectURL = vi.fn();
    render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Benchmark History/i }));
    expect(await screen.findByTestId('p8-export-pdf')).toBeDisabled();
    fireEvent.click(screen.getByTestId('p8-export-json'));
    await waitFor(() => expect(rep).toHaveBeenCalledWith('SIMULATION', 'BM-0001', 'json'));
    expect(screen.getByTestId('p8-reports')).toHaveTextContent(/Not an independently certified/);
  });

  it('shows every extended module evaluation with its sample counts, errors and limitations across Method Comparison and Detailed Evaluation', async () => {
    const R = (k, n) => ratio(k, n);
    const ext = {
      ...RUN.results,
      acoustic_feature_comparison: {
        scenarios: 4,
        ambient_noise_only_false_alarm: false,
        baseline_arm: { recall: R(1, 3) },
        acoustic_arm: { recall: R(3, 3) },
        cases: [
          { id: 'AC1', scenario: 'early bearing rub', truth_fault: true, baseline_detected: false, acoustic_detected: true, top_hypothesis: 'bearing_wear' },
          { id: 'AC2', scenario: 'ambient noise only', truth_fault: false, baseline_detected: false, acoustic_detected: false, top_hypothesis: null },
        ],
        limitations: ['4 synthetic AC1-AC4 probe scenarios only'],
      },
      workflow_integrity: { scope: 'SYNTHETIC', passed: 9, n: 10, pass_rate: R(9, 10), checks: [{ id: 'W1', name: 'healthy opens no incident', passed: true, detail: '0 open' }, { id: 'W6', name: 'no duplicate incidents', passed: false, detail: 'duplicate signatures 1' }], limitations: ['10 scripted checks'] },
      recommendation_quality: { scenarios: 6, relevance_at_3: R(4, 4), rank1_acceptable: R(4, 4), irrelevant_in_top3_rate: R(2, 6), duplicate_option_rate: R(7, 29), ranking_agreement: R(4, 4), unlabelled_or_overcalibrated_benefit_claims: 0, hypothetical_benefit_options: 12,
        high_quality_claimed_with_missing_sensor: R(0, 1), intervention_traceability: { ok: true, contract: 'page6-intervention-contract-v1' }, cases: [{ id: 'R1', scenario: 'mechanical drag', top3: ['mechanical_inspection'], irrelevant_in_top3: ['thermal_management'], duplicate_categories: 1 }], limitations: ['6 scenarios'] },
      investigation_multilabel: { scenarios: 12, micro: { precision: 0.55, recall: 1, f1: 0.71, tp: 11, fp: 9, fn: 0 }, exact_match: R(6, 12), top1_in_truth: R(9, 9), top3_contains_all_truth: R(9, 9), abstention_correct_on_healthy: R(0, 3), unsupported_confirmations: 0,
        cases: [{ id: 'I9', scenario: 'healthy at higher speed', truth: [], predicted: ['mechanical_resistance_demand'], extra: ['mechanical_resistance_demand'], missed: [] }], development_reference: { precision: 0.72, recall: 1, cases: 12 }, limitations: ['extras count as false positives'] },
      recovery_unseen: { scenarios: 13, accuracy: R(12, 13), false_recovery_rate: R(1, 11), missed_recovery_rate: R(0, 2), abstention_when_required: R(6, 6), wrongful_abstention_rate: R(0, 7), classes: ['SUCCESS', 'PARTIAL', 'FAILED', 'WORSE', 'ABSTAIN'],
        confusion: [[2, 0, 0, 0, 0], [1, 0, 0, 0, 0], [0, 0, 1, 0, 0], [0, 0, 0, 3, 0], [0, 0, 0, 0, 6]], cases: [{ id: 'V3', scenario: 'partial recovery', truth: 'PARTIAL', verdict: 'RECOVERED', predicted_class: 'SUCCESS', correct: false }], development_note: 'the earlier 28-scenario benchmark is development evidence', limitations: ['13 scripted scenarios'] },
      learning_evaluation: { scope: 'SYNTHETIC_FIXTURE', passed: 11, n: 11, pass_rate: R(11, 11), checks: [{ id: 'L1', name: 'qualification accepts exactly the eligible recordings', passed: true, detail: 'TP 8 FP 0' }], limitations: ['fixtures'],
        final_independent_evaluation: { recordings: 4, rows_scored: 1200, false_alarm_rate: R(14, 1200), synthetic_injection_sensitivity: { rate: 0.94 }, note: '4 fresh recordings never used for training' }, sample_sufficiency: { verdict: 'INSUFFICIENT for adequate scientific validation' }, holdout_note: 'the holdout is not an untouched final set' },
      reference_ablation: { arms: { rolling_only: { recall: R(3, 3), specificity: R(2, 2), matrix: { fp: 0 } }, existing_registry_reference: { recall: R(3, 3), specificity: R(1, 2), matrix: { fp: 1 } }, page7_qualified_model: { recall: R(3, 3), specificity: R(2, 2), matrix: { fp: 0 } } }, limitations: ['5 scenarios x 3 arms'] },
      soak_smoke: { duration_s: 40.2, ticks: 160, errors: 0, device_writes: 0, tick_latency_ms: { first_quartile_p50: 142, last_quartile_p50: 316 }, python_heap_growth_kb: 1717, process_rss_growth_mb: null, classification: 'SHORT SMOKE/SOAK TEST. It is not long-duration reliability validation.' },
      copilot_llm: { status: 'COMPLETED', model: 'llama3.2:3b', questions: 8, raw_model: { answers: 8, grounded_no_unsupported_numbers_or_claims: R(5, 8), answers_with_unsupported_numbers: 2, answers_with_unsupported_claims: 1, expected_facts_and_no_forbidden: R(6, 8) },
        final_answer: { deterministic_fallback_rate: R(3, 8), expected_facts_and_no_forbidden: R(8, 8) }, latency_ms: { ttft_first: 14500, ttft_median_warm: 700, total_first: 17000, total_median_warm: 4800 },
        cases: [{ id: 'K1', page: 'workflow', used_model: true, fallback: true, raw: { unsupported_claims: [], unsupported_numbers: ['987.65'] }, ttft_ms: 700, total_ms: 4800 }], retrieval: { relevant_in_top2: R(3, 3) }, limitations: ['8 questions'] },
    };
    vi.spyOn(api, 'evaluationState').mockResolvedValue({ ...STATE, latest: { ...RUN, results: ext } });
    const { container } = render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" />);
    expect(await screen.findByTestId('p8-acoustic-summary')).toHaveTextContent(/No false alarm/);
    fireEvent.click(screen.getByRole('tab', { name: /Method Comparison/i }));
    expect(await screen.findByTestId('p8-acoustic')).toHaveTextContent(/early bearing rub/i);
    expect(screen.getByTestId('p8-workflow')).toHaveTextContent(/9\/10 checks passed/);
    expect(screen.getByTestId('p8-workflow')).toHaveTextContent(/FAIL/);
    expect(screen.getByTestId('p8-rq-kpis')).toHaveTextContent(/Irrelevant option in top 30\.33 \(2\/6\)/);
    expect(screen.getByTestId('p8-rq-kpis')).toHaveTextContent(/12 hypothetical benefits, all labelled uncalibrated/);
    expect(screen.getByTestId('p8-inv-kpis')).toHaveTextContent(/Precision0\.55/);
    expect(screen.getByTestId('p8-investigation')).toHaveTextContent(/mechanical resistance demand/i);
    expect(screen.getByTestId('p8-investigation')).toHaveTextContent(/Historical development result.*precision 0\.72/);
    expect(screen.getByTestId('p8-rv-kpis')).toHaveTextContent(/False recovery rate0\.09 \(1\/11\)/);
    expect(screen.getByTestId('p8-recovery')).toHaveTextContent(/development evidence/);
    expect(screen.getByTestId('p8-learneval')).toHaveTextContent(/INSUFFICIENT for adequate scientific validation/);
    expect(screen.getByTestId('p8-learneval')).toHaveTextContent(/not an untouched final set/);
    fireEvent.click(screen.getByRole('tab', { name: /Detailed Evaluation/i }));
    expect(await screen.findByTestId('p8-refablation')).toHaveTextContent(/existing registry reference/i);
    expect(screen.getByTestId('p8-soak-class')).toHaveTextContent(/not long-duration/);
    expect(screen.getByTestId('p8-soak-kpis')).toHaveTextContent(/142 → 316 ms/);
    const llm = screen.getByTestId('p8-llm-kpis');
    expect(llm).toHaveTextContent(/Raw answers grounded0\.63 \(5\/8\)/);
    expect(llm).toHaveTextContent(/2 with unsupported numbers · 1 with unsupported claims/);
    expect(llm).toHaveTextContent(/Final answer: deterministic fallback0\.38 \(3\/8\)/);
    expect(container.textContent).not.toMatch(/\b(99|100)(\.\d+)?\s?%/);
  });

  it('PDF export is offered when the backend supports it and downloads the returned document', async () => {
    vi.spyOn(api, 'evaluationState').mockResolvedValue({ ...STATE, pdf_export_available: true });
    const rep = vi.spyOn(api, 'evaluationReport').mockResolvedValue({ filename: 'torqva-BM-0001.pdf', pdf_base64: btoa('%PDF-1.4 fixture') });
    global.URL.createObjectURL = vi.fn(() => 'blob:x');
    global.URL.revokeObjectURL = vi.fn();
    render(<PerformanceEvaluationPage mode="SIMULATION" role="operator" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Benchmark History/i }));
    const btn = await screen.findByTestId('p8-export-pdf');
    expect(btn).toBeEnabled();
    fireEvent.click(btn);
    await waitFor(() => expect(rep).toHaveBeenCalledWith('SIMULATION', 'BM-0001', 'pdf'));
    await waitFor(() => expect(global.URL.createObjectURL).toHaveBeenCalled());
  });

  it('physical mode keeps the measured-statistics section under Detailed Evaluation and says motor performance is unavailable without telemetry', async () => {
    vi.spyOn(api, 'evaluationState').mockResolvedValue({ ...STATE, mode: 'PHYSICAL', motor: { status: 'UNAVAILABLE', reason: 'no telemetry history' } });
    render(<PerformanceEvaluationPage mode="PHYSICAL" role="operator" legacyLabel="Measured statistics" legacyNode={<div data-testid="legacy-eval">measured</div>} />);
    fireEvent.click(await screen.findByRole('tab', { name: /Detailed Evaluation/i }));
    expect(await screen.findByTestId('p8-motor')).toHaveTextContent(/no telemetry history/);
    expect(await screen.findByTestId('legacy-eval')).toBeInTheDocument();
    expect(screen.getByTestId('p8-measured-section')).toHaveTextContent(/Measured Physical Motor & Link Statistics/);
  });
});
