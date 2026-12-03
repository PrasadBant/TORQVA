import React from 'react';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { EdgeAiPage } from '../pages/edge_ai/EdgeAiPage.jsx';
import { api } from '../shared/api.js';

// Explicitly labelled test FIXTURES (shapes of /edge-ai/*). Numbers are fixture values, not measurements.
const ADVISORY = 'Advisory only: the score measures how unfamiliar the sound is compared with a healthy reference.';
const LIFE = (deployed = false) => [
  { stage: 'development_prototype', reached: true, note: 'software-only prototype' },
  { stage: 'synthetic_trained', reached: true, note: 'trained on synthetic sessions only' },
  { stage: 'validated', reached: false, note: 'independent evaluation exists on SYNTHETIC data only; no physical validation' },
  { stage: 'exported_artifact', reached: true, note: 'FP32 ONNX, INT8 parameters and the firmware header are generated' },
  { stage: 'firmware_integrated', reached: true, note: 'source compiles for the ESP32-S3 target and passes host parity tests; not flashed' },
  { stage: 'physically_deployed', reached: deployed, note: 'requires a real device to report this model version; none has' },
];
const ARCH = { type: 'speed-conditioned dense autoencoder', dims: [23, 8, 3, 8, 22], parameters: 449, fp32_bytes: 1796, int8_artifact_bytes: 736, operators: ['Gemm', 'Relu'] };
const STATUS = { trained_on: 'synthetic acoustic sessions only', physically_calibrated: false, physically_deployed: false, firmware_integrated: true, validated: 'synthetic_independent_evaluation_only' };
const summary = (version, deployed = false) => ({ version, feature_version: 'edge_feat_v1', stage: version === 'ea-0.1.0' ? 'synthetic_prototype' : 'simulation_reference', architecture: ARCH, dataset_origin: 'synthetic', status: STATUS, lifecycle: LIFE(deployed) });
const MODELS = (deployedVersions = []) => ({ available: true, models: [summary('ea-0.1.0', deployedVersions.includes('ea-0.1.0')), summary('ea-sim-0.1.0')], device_model_version: 'ea-0.1.0', physically_deployed_versions: deployedVersions });
const BANDS = Array.from({ length: 14 }, (_, i) => -60 + i);
const DETAIL = (version = 'ea-0.1.0') => ({
  available: true, version, feature_version: 'edge_feat_v1', stage: 'synthetic_prototype', status: STATUS, architecture: ARCH, summary: summary(version),
  training: { epochs_run: 70, best_val_loss: 0.126, train_windows: 15000, val_windows: 3000, seed: 7, wall_seconds: 5.8 },
  training_curve: [{ epoch: 1, train_loss: 0.8, val_loss: 0.5 }, { epoch: 2, train_loss: 0.4, val_loss: 0.3 }],
  normalizer: { mean: Array(22).fill(-50), std: Array(22).fill(6), rpm_mean: 1642, rpm_std: 658 },
  dataset: { manifest: { splits: { train: { sessions: 300 } } }, provenance: { origin: 'synthetic', generator: 'synth.py', split: 'train', verified_physical: false, note: 'synthetic acoustic sessions; not a physical recording' } },
  integrity_notes: ['fixture integrity note'], host_timing_ms_per_window: { feature_extraction: 0.06, int8_inference: 0.001, fp32_inference: 0.003, source: 'host_python' },
  healthy_signature: { 2: { rpm_range: [1500, 2100], band_db_mean: BANDS.map((b) => b - 1), band_db_std: BANDS.map(() => 2), windows: 1000 } },
  verification: {
    parity_python_vs_firmware_c: { features: { windows: 301, max_rel_overall: 0.0005 }, model: { vectors: 3000, accumulators_bit_identical: 3000 }, state_machine: { windows: 5500, state_mismatches: 0 } },
    not_measured: ['inference latency on the ESP32-S3', 'runtime heap, internal RAM and PSRAM use'],
    firmware_builds: { baseline: { static_ram_bytes: 71464, static_ram_total: 327680, flash_bytes: 1006889, flash_total: 3342336 }, edge_ai: { static_ram_bytes: 90152, static_ram_total: 327680, flash_bytes: 1017649, flash_total: 3342336 }, added_static_ram_bytes: 18688, added_flash_bytes: 10760, note: 'linker figures at compile time; not runtime heap, stack or PSRAM measurements' },
  },
});
const reading = (over = {}) => ({
  edge_ai_available: true, edge_ai_valid: true, edge_model_version: 'ea-sim-0.1.0', edge_anomaly_score: 0.49, edge_anomaly_state: 'NORMAL', edge_state_code: 2, edge_severity: 0, edge_speed_bin: 2,
  edge_inference_ms: 0.15, edge_feature_ms: 0.32, edge_window_timestamp: 150, edge_input_quality: 'OK', edge_dropped_windows: 0, edge_execution_source: 'simulated_input', edge_rpm: 1800, stage: 'simulation_reference', ...over,
});
const OV_SIM = { available: true, mode: 'SIMULATION', execution_source: 'simulated_input', advisory: ADVISORY, reading: reading() };
const OV_OFF = { available: false, mode: 'PHYSICAL', execution_source: 'unavailable', advisory: ADVISORY, reason: 'the connected firmware does not report Edge AI, or no device is connected' };
const SIG_SIM = {
  available: true, mode: 'SIMULATION', origin: 'SIMULATED', waveform_label: "Synthesised from the simulator's acoustic summary for host inference; not a measured waveform", sample_rate_hz: 16000,
  waveform: Array.from({ length: 64 }, (_, i) => Math.sin(i / 3) * 0.01), waveform_step: 2, spectrum_db: Array.from({ length: 64 }, (_, i) => -80 + (i === 10 ? 30 : 0)), bin_hz: 15.625,
  band_db: BANDS, band_edges_hz: Array.from({ length: 15 }, (_, i) => 100 * (i + 1)), features: { dbfs: -41.3, crest: 3.4, centroid_hz: 2235, flatness: 0.4, rolloff_hz: 5515 }, clipping: false,
};
const SIG_PHYS = { available: true, mode: 'PHYSICAL', origin: 'PHYSICAL_SUMMARY', waveform: null, waveform_label: 'summary only', summary: { rms: 0.01, dbfs: -40, peak: 0.1, crest_factor: 3, dominant_hz: 300, spectral_centroid_hz: 900, band_low_pct: 60, band_mid_pct: 30, band_high_pct: 10, clipping: false }, relative_level_note: 'dBFS is relative to digital full scale and uncalibrated: it is not dB SPL' };
const HIST = { available: true, mode: 'SIMULATION', execution_source: 'simulated_input', time_unit: 'simulated_s', rows: Array.from({ length: 12 }, (_, i) => ({ t: 100 + i, score: i < 8 ? 0.5 : 1.8, state: i < 8 ? 'NORMAL' : 'ANOMALY', state_code: i < 8 ? 2 : 4, rpm: 1800, quality: 'OK' })) };
const EVID = { available: true, mode: 'SIMULATION', source: 'simulated_input', state: 'NORMAL', score: 0.49, model_version: 'ea-sim-0.1.0', statement: 'The sound matches the healthy reference for this speed (by the host model on simulated input).', label: 'SIMULATED acoustic window, HOST inference', limitations: ['Trained and evaluated on synthetic data only.'], corroboration: { open_incidents: [], note: 'Reported alongside, not merged into the neural score.' } };
const method = (auroc, extra = {}) => ({
  overall: { n_windows: 15000, n_fault: 10000, n_healthy: 5000, auroc, precision: 0.9, recall: 0.7, f1: 0.8, false_positive_rate: 0.02, confusion: { tp: 7000, fp: 100, fn: 3000, tn: 4900 } },
  by_fault: { imbalance: { recall: 0.8, n_fault: 2000 } }, by_severity: { '0.25': { recall: 0.3 } },
  sessions: { healthy_sessions: 100, healthy_false_alarm_sessions: 1, nuisance: { clipping: { sessions: 20, alarm_sessions: 0, windows: 1000 } }, onset: { sessions: 50, detected: 44, median_delay_s: 2.1 } },
  nuisance_windows: { clipping: { nuisance_windows: 515, scored: 0, abstained: 515, window_alarm_rate_among_scored: null } }, ...extra,
});
const CURVE = { roc: { fpr: [0, 0.5, 1], tpr: [0, 0.8, 1] }, pr: { recall: [0, 0.5, 1], precision: [1, 0.9, 0.6] } };
const EVAL = {
  available: true, version: 'ea-0.1.0', origin: 'synthetic',
  splits: { test_main: { sessions: 410, windows: 22000, origin: 'synthetic', frozen_spec_sha256: 'abcdef0123456789abcdef', quantization: { windows: 21000, decision_agreement: 0.98, spearman_rank_correlation: 0.97, mean_abs_norm_score_diff: 0.26, auroc_fp32: 0.918, auroc_int8: 0.912, f1_fp32: 0.84, f1_int8: 0.83, precision_fp32: 0.99, precision_int8: 0.99, recall_fp32: 0.73, recall_int8: 0.71, false_positive_rate_fp32: 0.018, false_positive_rate_int8: 0.018 },
    methods: { fixed_threshold: method(0.651, CURVE), statistical_acoustic: method(0.923, CURVE), neural_int8: method(0.912, CURVE), fusion_multisensor: method(0.99, CURVE) } } },
};
const SCENARIOS = { available: true, origin: 'synthetic', execution_source: 'simulated_input', label: 'Controlled synthetic scenarios, scored by the host INT8 model.', scenarios: [{ id: 'conflicting_evidence', title: 'Conflicting evidence (acoustic only)', note: 'Sensors disagree.' }, { id: 'healthy_steady', title: 'Healthy, steady speed', note: 'Baseline.' }] };
const SCN = { available: true, id: 'conflicting_evidence', title: 'Conflicting evidence (acoustic only)', note: 'Sensors disagree.', execution_source: 'simulated_input', origin: 'synthetic', model_version: 'ea-0.1.0', ground_truth_note: 'fault_present and nuisance are hidden labels used only to draw the shaded evidence.',
  series: Array.from({ length: 20 }, (_, i) => ({ i, rpm: 1100, score: i < 10 ? 0.4 : 5, state: i < 10 ? 'NORMAL' : 'ANOMALY', quality: 'OK', severity: 0, vib_rms_g: 0.03, fault_present: i >= 10, nuisance: false })) };
const DATASETS = { available: true, audit: { sessions: 340, physical: 203, simulation: 137, acoustic_summary_physical: 8, acoustic_summary_simulation: 17, with_raw_audio: 0, suitable_for_acoustic_training: false, notes: ['no recording contains raw audio'] }, future_physical_collection: { raw_capture: 'not implemented on the device', records: ['experiment id', 'microphone placement'] } };

// /edge-ai/acoustic fixtures (progressive availability). Fixture values, not measurements.
const LV = (over = {}) => [
  { id: 'L1', key: 'live_acoustic_monitoring', title: 'Live acoustic monitoring', status: 'AVAILABLE', reason: 'Fresh microphone summaries arrive from the device about twice a second.', evidence: { firmware: '3.3.0', readings_in_history: 12 } },
  { id: 'L2', key: 'classical_acoustic_intelligence', title: 'Classical acoustic intelligence', status: 'PARTIAL', reason: 'Dominant frequency, centroid and band split trends are available; no spectrum array is sent.' },
  { id: 'L3', key: 'neural_candidate_training', title: 'Neural candidate training', status: 'NOT_READY', reason: 'No qualified physical raw-window captures exist.', missing: ['20 more verified healthy sessions', 'healthy data in 3 more speed regimes'], evidence: { capture_sessions: 0, verified_healthy_sessions: 0 } },
  { id: 'L4', key: 'validated_neural_intelligence', title: 'Validated neural intelligence', status: 'NOT_AVAILABLE', reason: 'Every registered model is synthetic-trained; no reconstruction error on physical validation data exists.' },
  { id: 'L5', key: 'physical_embedded_inference', title: 'Physical embedded inference', status: 'NOT_AVAILABLE', reason: 'The connected firmware sends no edge inference frames.' },
].map((l) => ({ ...l, ...(over[l.id] || {}) }));
const AC_ROWS = Array.from({ length: 12 }, (_, i) => ({ t: 1796175000 + i * 0.5, dbfs: -46 + (i % 3), rms: 0.005, dominant_hz: 249, centroid_hz: 490 + i }));
const AC_DETAIL = Array.from({ length: 6 }, (_, i) => ({ t: 1796175000 + i, peak: 0.027, crest_factor: 5.2, band_low_pct: 45, band_mid_pct: 53, band_high_pct: 2, clipping: false, quality: 'OK' }));
const PIPE = [
  { stage: 'INMP441 microphone and I2S capture', status: 'WORKING', evidence: 'valid audio frames, quality OK' },
  { stage: 'Acoustic spectrum array', status: 'MISSING', evidence: 'no spectrum frame type in the deployed protocol' },
  { stage: 'On-device neural inference (edge frames)', status: 'NOT_DEPLOYED', evidence: 'status.edge is null' },
];
const ACOUSTIC_PHYS = {
  available: true, mode: 'PHYSICAL', origin: 'PHYSICAL_DEVICE', provenance: 'Features computed on the ESP32-S3; trends and statistics computed on the host.',
  latest: { valid: true, quality: 'OK', quality_code: 1, clipping: false, rms: 0.00516, dbfs: -45.75, peak: 0.0268, crest_factor: 5.2, dominant_hz: 249.1, spectral_centroid_hz: 492.3, band_low_pct: 45.8, band_mid_pct: 52.7, band_high_pct: 1.5, rpm: 0, age_s: 0.3, stale: false },
  history: { rows: AC_ROWS, source: 'device model audio history' }, detail: { rows: AC_DETAIL, note: 'sampled when the page polls' },
  stats: { available: false, reason: 'Motor below running speed: statistical change detection abstains on idle room sound.' },
  spectrum: null, spectrum_reason: 'The deployed firmware sends band features only (low/mid/high percentages); no spectrum array and no raw samples.', spectrogram: null,
  levels: LV(), pipeline: PIPE,
};
const ACOUSTIC_SPEC = { ...ACOUSTIC_PHYS, spectrum: { db: Array.from({ length: 32 }, (_, i) => -70 + (i === 5 ? 25 : 0)), f1: 0, df: 250, unit: 'dB' },
  spectrogram: { rows: Array.from({ length: 4 }, () => Array.from({ length: 32 }, (_, i) => -70 + i)), unit: 'dB' }, levels: LV({ L2: { status: 'AVAILABLE', reason: 'Device spectrum frames arrive.' } }) };
const ACOUSTIC_OFF = { available: false, mode: 'PHYSICAL', origin: 'none', reason: 'no device is connected', latest: null, levels: LV({ L1: { status: 'NOT_AVAILABLE', reason: 'no device is connected' }, L2: { status: 'NOT_AVAILABLE', reason: 'needs live acoustic measurements' } }), pipeline: [] };
const ACOUSTIC_SIM = { ...ACOUSTIC_PHYS, mode: 'SIMULATION', origin: 'SIMULATED', pipeline: [] };

function mock({ overview = OV_SIM, signal = SIG_SIM, models = MODELS(), acoustic = ACOUSTIC_SIM } = {}) {
  vi.spyOn(api, 'edgeAcoustic').mockResolvedValue(acoustic);
  vi.spyOn(api, 'edgeOverview').mockResolvedValue(overview);
  vi.spyOn(api, 'edgeSignal').mockResolvedValue(signal);
  vi.spyOn(api, 'edgeHistory').mockResolvedValue(HIST);
  vi.spyOn(api, 'edgeEvidence').mockResolvedValue(EVID);
  vi.spyOn(api, 'edgeModels').mockResolvedValue(models);
  vi.spyOn(api, 'edgeModel').mockImplementation((v) => Promise.resolve(DETAIL(v)));
  vi.spyOn(api, 'edgeEvaluation').mockResolvedValue(EVAL);
  vi.spyOn(api, 'edgeDatasets').mockResolvedValue(DATASETS);
  vi.spyOn(api, 'edgeScenarios').mockResolvedValue(SCENARIOS);
  vi.spyOn(api, 'edgeScenario').mockResolvedValue(SCN);
}
const open = async (name) => { fireEvent.click(await screen.findByRole('tab', { name })); };
const bodyText = () => document.body.textContent || '';

describe('Edge Neural AI page', () => {
  beforeEach(() => { vi.restoreAllMocks(); });
  afterEach(() => cleanup());

  it('shows the unavailable state with the backend reason and never a healthy result', async () => {
    mock({ overview: OV_OFF, signal: SIG_PHYS, acoustic: ACOUSTIC_OFF });
    render(<EdgeAiPage mode="PHYSICAL" />);
    expect(await screen.findByTestId('eai-unavailable')).toHaveTextContent('the connected firmware does not report Edge AI');
    expect(screen.queryByTestId('eai-score')).toBeNull();
    expect(screen.getAllByTestId('eai-source')[0]).toHaveTextContent('Not available');
    expect(bodyText()).not.toMatch(/Normal/);
  });

  it('labels the execution source with the contract wording and shows score against the 1.0 threshold', async () => {
    mock();
    render(<EdgeAiPage mode="SIMULATION" />);
    expect(await screen.findByTestId('eai-score')).toHaveTextContent('0.49');
    expect(screen.getAllByTestId('eai-source')[0]).toHaveTextContent('Simulated input, host model');
    expect(bodyText()).toMatch(/threshold 1\.0/);
    expect(bodyText()).not.toMatch(/ESP32-S3 \(/);
    expect(screen.queryByText('Running on the ESP32-S3')).toBeNull();
  });

  it('an abstaining state is not shown as healthy and has no score', async () => {
    mock({ overview: { ...OV_SIM, reading: reading({ edge_anomaly_state: 'NOT_RUNNING', edge_state_code: 1, edge_anomaly_score: null, edge_input_quality: 'MOTOR_STOPPED' }) } });
    render(<EdgeAiPage mode="SIMULATION" />);
    expect(await screen.findByTestId('eai-state-note')).toHaveTextContent('not a healthy result');
    expect(screen.getByTestId('eai-score')).toHaveTextContent('—');
  });

  it('physical mode draws no waveform, spectrum or FFT and says raw samples stay on the device', async () => {
    mock({ overview: { ...OV_SIM, mode: 'PHYSICAL', execution_source: 'esp32s3', reading: reading({ edge_execution_source: 'esp32s3' }) }, signal: SIG_PHYS, acoustic: ACOUSTIC_OFF });
    render(<EdgeAiPage mode="PHYSICAL" />);
    expect(await screen.findByTestId('eai-signal-phys')).toBeInTheDocument();
    expect(screen.queryByTestId('eai-waveform')).toBeNull();
    expect(screen.queryByTestId('eai-spectrum')).toBeNull();
    expect(screen.getByTestId('eai-no-waveform')).toHaveTextContent(/Raw audio samples do not leave the device/);
    expect(screen.getByTestId('eai-level-note')).toHaveTextContent('not dB SPL');
    expect(document.querySelectorAll('.eai-share').length).toBe(3);
  });

  it('simulation mode draws the waveform, spectrum and bands and always shows the waveform label', async () => {
    mock();
    render(<EdgeAiPage mode="SIMULATION" />);
    expect(await screen.findByTestId('eai-waveform')).toBeInTheDocument();
    expect(screen.getByTestId('eai-spectrum')).toBeInTheDocument();
    expect(screen.getByTestId('eai-waveform-label-text')).toHaveTextContent('not a measured waveform');
    await waitFor(() => expect(screen.getByTestId('eai-bands').textContent).toMatch(/Healthy reference from model ea-sim-0.1.0/));
  });

  it('renders 4 focused workspace tabs and keeps Live Acoustic Analysis concise without stacking other workspaces', async () => {
    mock();
    render(<EdgeAiPage mode="SIMULATION" />);
    const tabs = screen.getAllByRole('tab').map((t) => t.textContent);
    expect(tabs).toEqual([
      'Live Acoustic Analysis',
      'Neural Detection',
      'Capture & Model',
      'Scientific Evaluation',
    ]);
    expect(await screen.findByTestId('eai-tab-live')).toBeInTheDocument();
    expect(screen.queryByTestId('eai-score-chart')).toBeNull();
    expect(screen.queryByTestId('eai-capture')).toBeNull();
    expect(screen.queryByTestId('eai-lifecycle')).toBeNull();
    expect(screen.queryByTestId('eai-method-table')).toBeNull();
  });

  it('neural detection tab draws ScoreMeter, score trend with 1.0 threshold, timeline, verbatim evidence and gates without repeating overview cards', async () => {
    mock();
    render(<EdgeAiPage mode="SIMULATION" />);
    await open(/Neural Detection/i);
    expect(await screen.findByTestId('eai-score-meter-card')).toHaveTextContent('0.49');
    expect(await screen.findByTestId('eai-score-chart')).toHaveTextContent('threshold 1.0');
    expect(await screen.findByTestId('eai-statement')).toHaveTextContent(EVID.statement);
    expect(screen.getByTestId('eai-timeline')).toBeInTheDocument();
    expect(screen.getByTestId('eai-quick-actions')).toHaveTextContent('Diagnostic Workflow');
    expect(screen.getByTestId('eai-quick-actions')).toHaveTextContent('Anomaly Detection');
    expect(screen.getByTestId('eai-quality')).toBeInTheDocument();
    expect(screen.queryByTestId('eai-details')).toBeNull();
    expect(document.querySelector('[data-series="score"]')).not.toBeNull();
  });

  it('the lifecycle never shows physically deployed as reached unless the API lists the version', async () => {
    mock();
    render(<EdgeAiPage mode="SIMULATION" />);
    await open(/Capture & Model/i);
    const life = await screen.findByTestId('eai-lifecycle');
    const step = life.querySelector('[data-stage="physically_deployed"]');
    expect(step.getAttribute('data-reached')).toBe('false');
    expect(step).toHaveTextContent('Not reached');
    expect(step).toHaveTextContent('requires a real device to report this model version; none has');
    cleanup(); vi.restoreAllMocks();
    mock({ models: MODELS(['ea-0.1.0']) });
    vi.spyOn(api, 'edgeModel').mockImplementation((v) => Promise.resolve({ ...DETAIL(v), summary: summary(v, true) }));
    render(<EdgeAiPage mode="SIMULATION" />);
    await open(/Capture & Model/i);
    fireEvent.click(await screen.findByTestId('eai-pick-ea-0.1.0'));
    await waitFor(() => expect(screen.getByTestId('eai-lifecycle').querySelector('[data-stage="physically_deployed"]').getAttribute('data-reached')).toBe('true'));
  });

  it('capture & model tab shows bounded capture, both models, fetches model details once, and collapses curve & 23-input schema', async () => {
    mock();
    vi.spyOn(api, 'edgeCaptureStatus').mockResolvedValue({ available: true, state: 'idle' });
    vi.spyOn(api, 'edgeCaptureSessions').mockResolvedValue({ sessions: [] });
    render(<EdgeAiPage mode="SIMULATION" />);
    await open(/Capture & Model/i);
    expect(await screen.findByTestId('eai-capture')).toBeInTheDocument();
    expect(await screen.findByTestId('eai-pick-ea-0.1.0')).toHaveTextContent('Firmware reference');
    expect(screen.getByTestId('eai-pick-ea-sim-0.1.0')).toHaveTextContent('Simulation reference');
    expect(await screen.findByTestId('eai-compat')).toHaveTextContent(/Embedded compatible/);
    expect(await screen.findByTestId('eai-data-readiness')).toHaveTextContent('340 (203 physical, 137 simulation)');
    expect(api.edgeModel).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('eai-curve-disclosure').hasAttribute('open')).toBe(false);
    expect(screen.getByTestId('eai-features').hasAttribute('open')).toBe(false);
    fireEvent.click(screen.getByText(/Normalizer feature schema/i));
    expect(screen.getByTestId('eai-features').textContent).toMatch(/band13_db/);
  });

  it('resets selected model version across mode changes', async () => {
    mock();
    const { rerender } = render(<EdgeAiPage mode="SIMULATION" />);
    await open(/Capture & Model/i);
    fireEvent.click(await screen.findByTestId('eai-pick-ea-0.1.0'));
    await waitFor(() => expect(screen.getByTestId('eai-pick-ea-0.1.0').getAttribute('aria-pressed')).toBe('true'));
    rerender(<EdgeAiPage mode="PHYSICAL" />);
    await waitFor(() => expect(screen.getByTestId('eai-pick-ea-0.1.0').getAttribute('aria-pressed')).toBe('true'));
    rerender(<EdgeAiPage mode="SIMULATION" />);
    await waitFor(() => expect(screen.getByTestId('eai-pick-ea-sim-0.1.0').getAttribute('aria-pressed')).toBe('true'));
  });

  it('evaluation shows the origin label, every method (including ones that beat the neural model) and compile-time figures inside collapsed disclosures', async () => {
    mock();
    render(<EdgeAiPage mode="SIMULATION" />);
    await open(/Scientific Evaluation/i);
    expect(await screen.findByTestId('eai-eval-origin')).toHaveTextContent(/SYNTHETIC/);
    expect(screen.getByTestId('eai-eval-origin')).toHaveTextContent(/not accuracy on the real motor/);
    const table = screen.getByTestId('eai-method-table');
    ['Fixed threshold', 'Statistical acoustic', 'Neural INT8', 'Fusion: multi-sensor'].forEach((n) => expect(table).toHaveTextContent(n));
    expect(screen.getByTestId('eai-better')).toHaveTextContent(/Higher AUROC than neural INT8 on this split: .*Statistical acoustic.*Fusion: multi-sensor/);
    expect(table.querySelector('.eai-row-neural')).not.toBeNull();
    expect(screen.getByTestId('eai-roc')).toBeInTheDocument();
    expect(screen.getByTestId('eai-provenance-disclosure').hasAttribute('open')).toBe(false);
    expect(screen.getByTestId('eai-resource-card').hasAttribute('open')).toBe(false);
    expect(screen.getByTestId('eai-judges').hasAttribute('open')).toBe(false);
    fireEvent.click(screen.getByText(/Host parity & resource diagnostics/i));
    const res = await screen.findByTestId('eai-resources');
    await waitFor(() => expect(res).toHaveTextContent('+18,688 B'));
    expect(res).toHaveTextContent('+10,760 B');
    expect(res).toHaveTextContent(/COMPILE-TIME/);
    expect(res).toHaveTextContent('Not measured on hardware');
    expect(screen.getByTestId('eai-not-measured')).toHaveTextContent('inference latency on the ESP32-S3');
  });

  it('scenario chart draws with hidden labels as shading only and is labelled synthetic and host', async () => {
    mock();
    render(<EdgeAiPage mode="SIMULATION" />);
    await open(/Scientific Evaluation/i);
    expect(await screen.findByTestId('eai-scn-label')).toHaveTextContent('SYNTHETIC INPUT, HOST MODEL');
    fireEvent.click(await screen.findByTestId('eai-scn-conflicting_evidence'));
    const chart = await screen.findByTestId('eai-scenario-chart');
    expect(chart.querySelector('[data-series="score"]')).not.toBeNull();
    expect(chart).toHaveTextContent('threshold 1.0');
    expect(chart).toHaveTextContent(/Hidden label: fault present \(shading only\)/);
    expect(screen.getByTestId('eai-scenario-vib')).toHaveTextContent(/synthetic/i);
    expect(screen.getByTestId('eai-scenario-run')).toHaveTextContent('HOST MODEL');
  });

  it('the judge walkthrough has 9 steps inside its disclosure and states that nothing is physically validated', async () => {
    mock();
    render(<EdgeAiPage mode="SIMULATION" />);
    await open(/Scientific Evaluation/i);
    fireEvent.click(await screen.findByText(/Explain for judges/i));
    const j = await screen.findByTestId('eai-judges');
    expect(j.querySelectorAll('.eai-steps > li').length).toBe(9);
    expect(screen.getByTestId('eai-judges-status')).toHaveTextContent(/Physically validated today: none/);
    expect(j.querySelectorAll('.eai-levels .is-on').length).toBeGreaterThan(0);
    expect(j.textContent).not.toMatch(/Physically validated(?! today)(?!\s*\(no\))/);
  });

  it('never renders a fault probability or a percentage chance, offers no motor control, and never auto-starts capture', async () => {
    mock();
    const capStart = vi.spyOn(api, 'edgeCaptureStart').mockResolvedValue({ capturing: true });
    vi.spyOn(api, 'edgeCaptureStatus').mockResolvedValue({ capturing: false });
    vi.spyOn(api, 'edgeCaptureSessions').mockResolvedValue({ sessions: [] });
    render(<EdgeAiPage mode="SIMULATION" role="admin" />);
    for (const t of [/Live Acoustic Analysis/i, /Neural Detection/i, /Capture & Model/i, /Scientific Evaluation/i]) {
      await open(t);
      await waitFor(() => expect(document.querySelector('[role="tabpanel"]')).not.toBeNull());
      await new Promise((r) => setTimeout(r, 20));
    }
    const text = bodyText();
    expect(text).not.toMatch(/fault probability/i);
    expect(text).not.toMatch(/probability of (a )?fault/i);
    expect(text).not.toMatch(/fault (detected|confirmed)/i);
    expect(text).not.toMatch(/\bC[1-6]\b/);
    expect(capStart).not.toHaveBeenCalled();
    const labels = [...document.querySelectorAll('button')].map((b) => b.textContent.toLowerCase()).join('|');
    expect(labels).not.toMatch(/\b(deploy|train|activate|start motor|stop motor|flash)\b/);
  });

  it('stops polling when unmounted', async () => {
    mock();
    const { unmount } = render(<EdgeAiPage mode="SIMULATION" />);
    await screen.findByTestId('eai-score');
    const calls = api.edgeOverview.mock.calls.length;
    unmount();
    await new Promise((r) => setTimeout(r, 2300));
    expect(api.edgeOverview.mock.calls.length).toBe(calls);
  });
  describe('progressive availability', () => {
    it('shows live microphone levels and each level with its own status when no neural model reports', async () => {
      mock({ overview: OV_OFF, signal: SIG_PHYS, acoustic: ACOUSTIC_PHYS });
      render(<EdgeAiPage mode="PHYSICAL" />);
      expect(await screen.findByTestId('eai-acoustic-live')).toHaveAttribute('data-origin', 'PHYSICAL_DEVICE');
      expect(screen.getByTestId('eai-acoustic-latest')).toHaveTextContent('-45.8');
      expect(screen.getByTestId('eai-acoustic-latest')).toHaveTextContent('dBFS, not dB SPL');
      expect(screen.getByTestId('eai-acoustic-amplitude')).toBeInTheDocument();
      expect(screen.getByTestId('eai-level-L1')).toHaveAttribute('data-status', 'AVAILABLE');
      expect(screen.getByTestId('eai-level-L2')).toHaveAttribute('data-status', 'PARTIAL');
      expect(screen.getByTestId('eai-level-L3-missing')).toHaveTextContent('20 more verified healthy sessions');
      expect(screen.getByTestId('eai-level-L4')).toHaveTextContent('synthetic-trained');
      expect(screen.getByTestId('eai-level-L5')).toHaveAttribute('data-status', 'NOT_AVAILABLE');
      // the neural section still states its own reason and draws no score
      expect(screen.getByTestId('eai-unavailable')).toHaveTextContent('the connected firmware does not report Edge AI');
      expect(screen.queryByTestId('eai-score')).toBeNull();
      expect(screen.getByTestId('eai-conclusion')).toHaveTextContent('Live acoustic monitoring active');
      // no spectrum is invented from the band percentages
      expect(screen.getByTestId('eai-spectrum-reason')).toHaveTextContent('band features only');
      expect(screen.queryByTestId('eai-acoustic-spectrum-chart')).toBeNull();
      expect(screen.queryByTestId('eai-spectrogram')).toBeNull();
      expect(screen.getByTestId('eai-stats-abstain')).toHaveTextContent('abstains');
      expect(screen.queryByTestId('eai-signal-phys')).toBeNull();
      expect(document.querySelectorAll('.eai-share').length).toBe(3);
      expect(bodyText()).not.toMatch(/Normal/);
    });

    it('draws the spectrum and spectrogram only when the device reports a spectrum array', async () => {
      mock({ overview: OV_OFF, signal: SIG_PHYS, acoustic: ACOUSTIC_SPEC });
      render(<EdgeAiPage mode="PHYSICAL" />);
      expect(await screen.findByTestId('eai-acoustic-spectrum-chart')).toBeInTheDocument();
      expect(screen.getByTestId('eai-spectrogram')).toBeInTheDocument();
      expect(screen.queryByTestId('eai-spectrum-reason')).toBeNull();
      expect(screen.getByTestId('eai-level-L2')).toHaveAttribute('data-status', 'AVAILABLE');
    });

    it('with no acoustic source it states the reason and shows no acoustic value', async () => {
      mock({ overview: OV_OFF, signal: SIG_PHYS, acoustic: ACOUSTIC_OFF });
      render(<EdgeAiPage mode="PHYSICAL" />);
      expect(await screen.findByTestId('eai-acoustic-unavailable')).toHaveTextContent('no device is connected');
      expect(screen.queryByTestId('eai-acoustic-latest')).toBeNull();
      expect(screen.getByTestId('eai-level-L1')).toHaveAttribute('data-status', 'NOT_AVAILABLE');
    });

    it('lists the pipeline stages with their status and evidence', async () => {
      mock({ overview: OV_OFF, signal: SIG_PHYS, acoustic: ACOUSTIC_PHYS });
      render(<EdgeAiPage mode="PHYSICAL" />);
      await screen.findByTestId('eai-pipeline');
      const st = screen.getAllByTestId('eai-pipeline-stage').map((r) => r.getAttribute('data-status'));
      expect(st).toEqual(['WORKING', 'MISSING', 'NOT_DEPLOYED']);
    });

    it('when the levels endpoint is missing (older backend) the device summary still renders and nothing is claimed unavailable', async () => {
      mock({ overview: OV_OFF, signal: SIG_PHYS });
      const e = Object.assign(new Error('Not Found'), { status: 404 });
      vi.spyOn(api, 'edgeAcoustic').mockRejectedValue(e);
      render(<EdgeAiPage mode="PHYSICAL" />);
      expect(await screen.findByTestId('eai-signal-phys')).toHaveTextContent('-40.0');
      expect(screen.getByTestId('eai-levels-endpoint-missing')).toBeInTheDocument();
      expect(screen.getByTestId('eai-levels-error')).toHaveTextContent('404');
      expect(screen.queryByTestId('eai-acoustic-unavailable')).toBeNull();
    });

    it('a simulated acoustic source is labelled simulated', async () => {
      mock();
      render(<EdgeAiPage mode="SIMULATION" />);
      expect(await screen.findByTestId('eai-acoustic-live')).toHaveAttribute('data-origin', 'SIMULATED');
      expect(screen.getByTestId('eai-acoustic-live')).toHaveTextContent('SIMULATED acoustic summary');
    });
  });
});
