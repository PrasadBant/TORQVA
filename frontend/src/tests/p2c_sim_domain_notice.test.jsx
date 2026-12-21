import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { api } from '../shared/api.js';
import SimDomainNotice from '../shared/SimDomainNotice.jsx';

// Fixture payloads in the shape of GET /simulation/models/status (service.model_status); not measurements.
const READY_IN = { state: 'ready', domain: { validated: true, reasons: [] }, physical_mode_fits_models: false };
const OUTSIDE = { state: 'ready', domain: { validated: false, reasons: ['load_torque_nonzero', 'noise_scale_not_default'] }, physical_mode_fits_models: false };

afterEach(() => vi.restoreAllMocks());

describe('SimDomainNotice', () => {
  it('states the validated domain and the simulation-only label on an intelligence page', async () => {
    vi.spyOn(api, 'simModelsStatus').mockResolvedValue(READY_IN);
    render(<SimDomainNotice view="diagnostics" />);
    const n = screen.getByTestId('sim-domain-notice');
    expect(n.textContent).toMatch(/not physical validation/);
    expect(n.textContent).toMatch(/nominal simulated motor at zero load/);
    expect(n.textContent).toMatch(/25–61 %/);
    await waitFor(() => expect(screen.getByTestId('sim-model-state').textContent).toMatch(/ready/));
    expect(screen.queryByTestId('sim-domain-outside')).toBeNull();
  });

  it('flags a run outside the validated domain with readable reasons and no automatic action', async () => {
    vi.spyOn(api, 'simModelsStatus').mockResolvedValue(OUTSIDE);
    render(<SimDomainNotice view="recovery" />);
    const o = await screen.findByTestId('sim-domain-outside');
    expect(o.textContent).toMatch(/load torque nonzero; noise scale not default/);
    expect(o.textContent).toMatch(/insufficient evidence/);
    expect(o.textContent).toMatch(/no corrective action is taken automatically/);
  });

  it('renders nothing and makes no request outside the intelligence pages', () => {
    const spy = vi.spyOn(api, 'simModelsStatus').mockResolvedValue(READY_IN);
    const { container } = render(<SimDomainNotice view="device" />);
    expect(container.textContent).toBe('');
    expect(spy).not.toHaveBeenCalled();
  });

  it('says so when the model status cannot be read', async () => {
    vi.spyOn(api, 'simModelsStatus').mockRejectedValue(new Error('x'));
    render(<SimDomainNotice view="predictions" />);
    await waitFor(() => expect(screen.getByTestId('sim-domain-notice').textContent).toMatch(/Model status unavailable/));
  });
});
