// Status API failure (HTTP 500): the physical Live Monitor and both Digital Twins say the state is unavailable (with Retry) instead of
// "DEVICE DISCONNECTED" or an endless "Loading"; twin KPI labels are never truncated.
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { vi, describe, it, expect, afterEach } from 'vitest';
import { PhysicalLive } from '../pages/physical/physical.jsx';
import { PhysTwinPage } from '../pages/physical/twin.jsx';
import { SimTwinPage } from '../pages/simulation/twin.jsx';
import { ApiError } from '../shared/api.js';

afterEach(() => { vi.unstubAllGlobals(); });
const err = new ApiError(500, 'Internal Server Error');

describe('status API failure', () => {
  it('Live Monitor: unavailable, not DEVICE DISCONNECTED, Retry refreshes', () => {
    const refresh = vi.fn();
    render(<PhysicalLive stream={{ snap: null, error: err, refresh }} go={() => {}} />);
    expect(screen.getByTestId('phys-live-unavailable')).toHaveTextContent(/unavailable/i);
    expect(screen.queryByText(/DEVICE DISCONNECTED/)).toBeNull();
    fireEvent.click(screen.getByTestId('phys-live-retry'));
    expect(refresh).toHaveBeenCalled();
  });

  it('physical twin: error state with Retry instead of Loading', () => {
    const refresh = vi.fn();
    render(<PhysTwinPage stream={{ snap: null, error: err, unreachable: false, refresh }} go={() => {}} />);
    expect(screen.getByTestId('twin-unavailable')).toHaveTextContent(/unavailable/i);
    expect(screen.queryByText(/Loading the current state/)).toBeNull();
    fireEvent.click(screen.getByTestId('twin-retry'));
    expect(refresh).toHaveBeenCalled();
  });

  it('simulation twin: a failing /status shows the error state with Retry', async () => {
    const fetchMock = vi.fn(async () => ({ ok: false, status: 500, statusText: 'Internal Server Error', json: async () => ({ detail: 'boom' }), text: async () => 'boom' }));
    vi.stubGlobal('fetch', fetchMock);
    render(<SimTwinPage d={{}} running={false} stale={false} go={() => {}} />);
    expect(await screen.findByTestId('twin-unavailable')).toHaveTextContent(/unavailable/i);
    expect(screen.queryByText(/Loading the current state/)).toBeNull();
    const n = fetchMock.mock.calls.length;
    fireEvent.click(screen.getByTestId('twin-retry'));
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(n));
  });
});
