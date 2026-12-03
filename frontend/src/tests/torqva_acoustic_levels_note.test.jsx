import React from 'react';
import { render, screen, cleanup } from '@testing-library/react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import AcousticLevelsNote from '../shared/AcousticLevelsNote.jsx';
import { api } from '../shared/api.js';

// Test FIXTURES shaped like /edge-ai/acoustic?view=summary; nothing here is measured data.
const lv = (id, status, evidence) => ({ id, status, reason: 'r', title: id, evidence });
const D = (over = {}) => ({
  available: true, advisory: 'Relative dBFS, uncalibrated.', spectrum_available: false,
  latest: { dbfs: -45.7, stale: false }, stats: { available: true, state: 'WITHIN_RANGE', speed_regime: '1500' },
  embedded: { embedded_inference: false, execution_source: null },
  levels: [lv('L1', 'AVAILABLE'), lv('L2', 'PARTIAL'), lv('L3', 'NOT_READY', { capture_sessions: 0, verified_healthy_sessions: 0, verified_healthy_windows: 0 }), lv('L4', 'NOT_AVAILABLE'), lv('L5', 'NOT_AVAILABLE')],
  ...over,
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('AcousticLevelsNote', () => {
  it('shows classical levels, never calls WITHIN_RANGE healthy, shows no neural score', async () => {
    api.edgeAcousticSummary = vi.fn().mockResolvedValue(D());
    render(<AcousticLevelsNote mode="PHYSICAL" context="anomaly" />);
    const el = await screen.findByTestId('acoustic-levels');
    expect(el).toHaveTextContent('L1 live monitoring available');
    expect(el).toHaveTextContent('not a healthy finding');
    expect(el).not.toHaveTextContent(/neural score|probability|unfamiliar/i);
    expect(el).not.toHaveTextContent('running on the ESP32-S3');
  });
  it('claims embedded only for esp32s3', async () => {
    api.edgeAcousticSummary = vi.fn().mockResolvedValue(D({ embedded: { embedded_inference: true, execution_source: 'host_firmware_c' } }));
    render(<AcousticLevelsNote mode="PHYSICAL" context="anomaly" />);
    expect(await screen.findByTestId('acoustic-levels')).not.toHaveTextContent('running on the ESP32-S3');
    cleanup();
    api.edgeAcousticSummary = vi.fn().mockResolvedValue(D({ embedded: { embedded_inference: true, execution_source: 'esp32s3' } }));
    render(<AcousticLevelsNote mode="PHYSICAL" context="anomaly" />);
    expect(await screen.findByTestId('acoustic-levels')).toHaveTextContent('running on the ESP32-S3');
  });
  it('degrades to one muted line when the endpoint is missing', async () => {
    api.edgeAcousticSummary = vi.fn().mockRejectedValue(new Error('404'));
    render(<AcousticLevelsNote mode="PHYSICAL" context="workflow" />);
    const el = await screen.findByTestId('acoustic-levels');
    expect(el).toHaveAttribute('data-available', 'false');
    expect(el).toHaveTextContent('not reporting');
  });
  it('renders nothing in simulation mode (physical and simulated evidence stay separate)', async () => {
    api.edgeAcousticSummary = vi.fn().mockResolvedValue(D());
    const { container } = render(<AcousticLevelsNote mode="SIMULATION" context="workflow" />);
    await new Promise((r) => setTimeout(r, 20));
    expect(container.textContent).toBe('');
  });
  it('learning context states L3 readiness from real session counts', async () => {
    api.edgeAcousticSummary = vi.fn().mockResolvedValue(D());
    render(<AcousticLevelsNote mode="PHYSICAL" context="learning" coverage={{ eligible_with_acoustic: 0, with_acoustic: 3, total_sessions: 9 }} />);
    const el = await screen.findByTestId('acoustic-levels-l3');
    expect(el).toHaveTextContent('0 qualified physical session(s) with acoustic features (3 of 9');
    expect(el).toHaveTextContent('Not ready to train');
  });
});
