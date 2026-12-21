// The Simulation workspace shows the state of the simulation models (not initialised / fitting / ready / failed) and the validated-domain verdict, and asks the
// backend to prepare the models when it opens with none (Physical mode never fits any).
import React from 'react';
import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { SimStatusStrip } from '../pages/simulation/overview.jsx';
import { api } from '../shared/api.js';

const d = (extra) => ({ status: { mode: 'SIMULATION', simulation: null, ...extra } });

describe('simulation model status tile', () => {
  beforeEach(() => { vi.restoreAllMocks(); });

  it('asks the backend to warm the models once when none is initialised, and says so', () => {
    const warm = vi.spyOn(api, 'simModelsWarm').mockResolvedValue({});
    render(<SimStatusStrip d={d({ model_status: { state: 'not_initialised', live_detector: { models: [] }, research_set: { state: 'not_initialised' } }, domain: null })} running={false} stale={false} />);
    expect(screen.getByTestId('sim-cell-models').textContent).toMatch(/not initialised/i);
    expect(warm).toHaveBeenCalledTimes(1);
  });

  it('shows ready with the supply and where the model came from, and no warm request', () => {
    const warm = vi.spyOn(api, 'simModelsWarm').mockResolvedValue({});
    render(<SimStatusStrip d={d({ model_status: { state: 'ready', live_detector: { models: [{ state: 'ready', supply_v: 12, source: 'cache' }] }, research_set: { state: 'ready' } }, domain: { validated: true, reasons: [] } })} running={false} stale={false} />);
    const t = screen.getByTestId('sim-cell-models').textContent;
    expect(t).toMatch(/ready/i); expect(t).toMatch(/12 V cache/);
    expect(t).not.toMatch(/outside validated domain/i);
    expect(warm).not.toHaveBeenCalled();
  });

  it('shows the failure reason and the outside-validated-domain mark', () => {
    vi.spyOn(api, 'simModelsWarm').mockResolvedValue({});
    render(<SimStatusStrip d={d({ model_status: { state: 'failed', live_detector: { models: [{ state: 'failed', supply_v: 12, error: 'ModelUnavailable: boom' }] }, research_set: { state: 'ready' } }, domain: { validated: false, reasons: ['load_torque_nonzero'] } })} running={false} stale={false} />);
    const t = screen.getByTestId('sim-cell-models').textContent;
    expect(t).toMatch(/failed/i); expect(t).toMatch(/boom/); expect(t).toMatch(/outside validated domain/i);
  });
});
