import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { AppliedResultsPanel, APPLIED_LABEL } from '../pages/evaluation/AppliedResultsPanel.jsx';

// Explicitly labelled test FIXTURE (shape of torqva.p2.applied.results/1). The numbers are fixture values, not measurements.
const m = (key, label, k, n, extra = {}) => ({ key, label, k, n, value: n ? k / n : null, ci95: n ? [Math.max(0, k / n - 0.1), Math.min(1, k / n + 0.1)] : null, ...extra });
const FIXTURE = {
  schema: 'torqva.p2.applied.results/1',
  provenance: { suite: 'fixture-suite', engine: 'bench_12v', role: 'dev', manifests: [{ name: 'investigation/dev', n_episodes: 190, sha256: 'abcdef0123456789abcdef' }] },
  models: [{ name: 'hypothesis model', version: 1, fitted_on: 'compat_24v (transferred in z-space)' }],
  inference_latency: null,
  benchmarks: [{
    id: 'investigation', title: 'Investigation', question: 'Does information-gain test selection help?',
    arms: [
      { name: 'shipped', role: 'baseline', version: 'v1', metrics: [m('top1', 'Top-1 after investigation', 100, 145), m('false_confident', 'False-confident rate', 80, 145, { lower_is_better: true })] },
      { name: 'candidate', role: 'candidate', version: 'v2', fitted_on: 'bench_12v', metrics: [m('top1', 'Top-1 after investigation', 120, 145), { key: 'false_confident', label: 'False-confident rate', value: null, reason: 'not computed for this arm' }] },
    ],
    per_fault: [{ fault: 'sensor_fault', n: 15, top1_after: 0 }],
    confusion: { labels: ['a', 'b'], matrix: [[3, 1], [0, 4]] },
    latency: { median: 10, p90: 12, n: 20, unit: 's' },
    calibration: { ece: 0.12, n: 145, bins: [{ lo: 0.9, hi: 1.0, n: 140, confidence: 0.99, accuracy: 0.88 }] },
    limitations: ['fixture limitation text'],
  }],
};

describe('AppliedResultsPanel', () => {
  it('always carries the simulation-only label and no composite score', () => {
    render(<AppliedResultsPanel data={FIXTURE} />);
    expect(screen.getByTestId('applied-banner').textContent).toContain(APPLIED_LABEL);
    expect(screen.getByTestId('applied-banner').textContent).toMatch(/no composite score/i);
    expect(screen.queryByText(/overall score|composite accuracy/i)).toBeNull();
  });

  it('shows baseline and candidate side by side with counts and intervals', () => {
    render(<AppliedResultsPanel data={FIXTURE} />);
    const t = screen.getByTestId('arms-investigation');
    expect(within(t).getAllByText('baseline').length).toBe(1);
    expect(within(t).getAllByText('candidate').length).toBeGreaterThan(0);
    expect(t.textContent).toContain('(100/145)');
    expect(t.textContent).toContain('(120/145)');
    expect(t.textContent).toMatch(/\[\d\.\d\d–\d\.\d\d\]/);
    expect(t.textContent).toContain('fitted on bench_12v');
  });

  it('never renders a missing metric as 0 or blank', () => {
    render(<AppliedResultsPanel data={FIXTURE} />);
    expect(screen.getByTestId('arms-investigation').textContent).toContain('not computed (not computed for this arm)');
  });

  it('renders per-fault, confusion, latency median and p90, calibration, versions, provenance and the inference-latency slot', () => {
    render(<AppliedResultsPanel data={FIXTURE} />);
    expect(screen.getByTestId('perfault-investigation').textContent).toMatch(/sensor fault/i);
    expect(screen.getByTestId('confusion-investigation')).toBeTruthy();
    expect(screen.getByTestId('latency-investigation').textContent).toMatch(/median/i);
    expect(screen.getByTestId('latency-investigation').textContent).toMatch(/p90/i);
    expect(screen.getByTestId('calibration-investigation').textContent).toContain('Expected calibration error');
    expect(screen.getByTestId('applied-models').textContent).toContain('compat_24v');
    expect(screen.getByTestId('applied-provenance').textContent).toContain('abcdef0123456789');
    expect(screen.getByTestId('applied-inference-latency').textContent).toContain('not yet measured');
    expect(screen.getByTestId('limits-investigation').textContent).toContain('fixture limitation text');
  });

  it('fills the inference-latency slot when the file carries it', () => {
    render(<AppliedResultsPanel data={{ ...FIXTURE, inference_latency: { median_ms: 1.5, p90_ms: 2.5, n: 100, where: 'host CPU' } }} />);
    expect(screen.getByTestId('applied-inference-latency').textContent).toContain('median 1.50 ms');
  });

  it('says so when there is no file or the load failed', () => {
    const { rerender } = render(<AppliedResultsPanel data={null} />);
    expect(screen.getByText(/No applied-intelligence results file/)).toBeTruthy();
    rerender(<AppliedResultsPanel data={null} error={new Error('x')} />);
    expect(screen.getByText(/could not be loaded/)).toBeTruthy();
  });
  it('renders a rectangular confusion matrix with separate truth-row and decision-column labels', () => {
    const rect = { ...FIXTURE, benchmarks: [{ ...FIXTURE.benchmarks[0], id: 'diag', confusion: { row_labels: ['imbalance', 'overload'], col_labels: ['imbalance', 'overload', 'abstain'], matrix: [[5, 0, 1], [1, 3, 2]] } }] };
    render(<AppliedResultsPanel data={rect} />);
    const t = screen.getByTestId('confusion-diag');
    const heads = within(t).getAllByRole('columnheader').map((h) => h.textContent);
    expect(heads.length).toBe(4);
    expect(heads.join(' ').toLowerCase()).toContain('abstain');
    expect(within(t).getAllByRole('rowheader').length).toBe(2);
  });
  it('renders the committed Phase 2 evidence file (the file the route serves) with every benchmark block and the simulation label', () => {
    const file = resolve(process.cwd(), '..', 'docs', 'reports', 'ai-intelligence-v2', 'evidence', 'applied_results.json');   // vitest runs from frontend/
    const real = JSON.parse(readFileSync(file, 'utf-8'));
    render(<AppliedResultsPanel data={real} />);
    expect(screen.getByTestId('applied-banner').textContent).toContain(APPLIED_LABEL);
    for (const b of real.benchmarks) expect(screen.getByText(b.title)).toBeTruthy();
    expect(screen.getByTestId('confusion-diagnosis')).toBeTruthy();
    expect(screen.getByTestId('calibration-diagnosis')).toBeTruthy();
    expect(screen.getByTestId('applied-inference-latency').textContent).toContain('HOST');
    expect(screen.getAllByText('experimental, not promoted').length).toBeGreaterThan(0);   // candidate arms are never presented as active models
    expect(document.body.textContent).toMatch(/ACTIVE runtime in Simulation/);
  });
});
