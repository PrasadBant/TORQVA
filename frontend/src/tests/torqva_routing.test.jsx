// URL routing: the page lives in the URL hash (#/<page>, #/device/<tab>) so a refresh, a link and Back / Forward open the right page. A route only
// chooses what is shown: the mode is never taken from the URL, Safety & Commissioning never opens in simulation mode, and nothing is sent.
import React from 'react';
import { render, screen, fireEvent, waitFor, act, cleanup } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach, afterEach } from 'vitest';
import TorqvaApp, { parseRoute, routeHash } from '../app/TorqvaApp.jsx';
import { setToken } from '../access/token.js';

const ok = (j) => ({ ok: true, status: 200, json: async () => j });
let posts;
function server() {
  posts = [];
  vi.stubGlobal('fetch', vi.fn(async (url, opts = {}) => {
    const path = String(url).replace('/api/torqva', '').split('?')[0];
    if ((opts.method || 'GET') !== 'GET') posts.push(path);
    if (path === '/me') return ok({ user: 'tester', role: 'admin' });
    if (path === '/status') return ok({ mode: 'SIMULATION', t: 60, device: { estop: false, setpoint_rpm: 1800 }, last_window: { t: 60, rpm: 1795, current: 1.3, voltage: 24, housing: 24.5, vib_rms: 0.08, valid: true }, models: {}, scenario: { fault: null } });
    if (path === '/telemetry') return ok({ samples: [] });
    if (path === '/attestation/references') return ok({ versions: [], active_version: null });
    if (path === '/attestation/warmup') return ok({ active: false });
    return ok([]);
  }));
}
const active = () => document.querySelector('nav [aria-current="page"]')?.textContent;
async function open(hash, mode = 'SIMULATION') {
  window.localStorage.setItem('torqva.mode', mode);
  window.history.replaceState(null, '', `/${hash}`);
  server(); setToken('t');
  const r = render(<TorqvaApp pollMs={100000} />);
  await screen.findByText(/tester · /);
  return r;
}
beforeEach(() => { vi.unstubAllGlobals(); setToken(''); });
afterEach(() => { cleanup(); });

describe('route parsing', () => {
  it('accepts every page id, the device tabs and the old aliases, and nothing else', () => {
    expect(parseRoute('#/live')).toEqual({ view: 'live', tab: null, sub: null });
    expect(parseRoute('#/device')).toEqual({ view: 'device', tab: 'connections', sub: null });
    for (const t of ['connections', 'hardware', 'configuration', 'diagnostics']) expect(parseRoute(`#/device/${t}`)).toEqual({ view: 'device', tab: t, sub: null });
    expect(parseRoute('#/device/configuration/calibration')).toEqual({ view: 'device', tab: 'configuration', sub: 'calibration' });
    // The two tabs of the former Hardware Manager, and the old page ids, still open the section that replaced them.
    expect(parseRoute('#/device/system')).toEqual({ view: 'device', tab: 'connections', sub: null });
    expect(parseRoute('#/device/connection')).toEqual({ view: 'device', tab: 'connections', sub: null });
    expect(parseRoute('#/control')).toEqual({ view: 'device', tab: 'connections', sub: null });
    expect(parseRoute('#/connection')).toEqual({ view: 'device', tab: 'connections', sub: null });
    expect(parseRoute('#/devices')).toEqual({ view: 'device', tab: 'hardware', sub: null });
    // A section exists only under Configuration, and only the four named ones.
    for (const bad of ['', '#', '#/', '#/nope', '#/live/extra', '#/device/nope', '#/LIVE', '#/../x', '#/live?x=1', '#/device/hardware/pins', '#/device/configuration/nope', '#/device/configuration/pins/extra']) expect(parseRoute(bad), bad).toBeNull();
    expect(routeHash('device', 'connections')).toBe('#/device/connections');
    expect(routeHash('device', 'configuration', 'motor')).toBe('#/device/configuration/motor');
    expect(routeHash('device', 'hardware', 'motor')).toBe('#/device/hardware');          // a section belongs to Configuration only
    expect(routeHash('device')).toBe('#/device/connections');
    expect(routeHash('tests')).toBe('#/tests');
  });
});

describe('URL routing in the app', () => {
  it('opens the page named in the URL (a refresh keeps the page) and keeps its group expanded', async () => {
    await open('#/predictions');
    await waitFor(() => expect(active()).toMatch(/^Failure Prediction/));
    expect(screen.getByRole('button', { name: 'Show or hide Diagnose & Recover' })).toHaveAttribute('aria-expanded', 'true');
  });

  it('writes the page to the URL on navigation and follows Back', async () => {
    await open('');
    await waitFor(() => expect(window.location.hash).toBe('#/overview'));          // the first page replaces, it adds no entry
    fireEvent.click(screen.getByRole('button', { name: /^Live Monitor/ }));
    await waitFor(() => expect(window.location.hash).toBe('#/live'));
    fireEvent.click(screen.getByRole('button', { name: /^Lab/ }));
    await waitFor(() => expect(window.location.hash).toBe('#/lab'));
    act(() => { window.history.replaceState(null, '', '/#/live'); window.dispatchEvent(new PopStateEvent('popstate')); });   // what Back does
    await waitFor(() => expect(active()).toMatch(/^Live Monitor/));
  });

  it('an unknown route opens Overview and the URL is corrected', async () => {
    await open('#/not-a-page');
    await waitFor(() => expect(active()).toMatch(/^Overview/));
    await waitFor(() => expect(window.location.hash).toBe('#/overview'));
  });

  it('a Hardware Manager tab and Configuration section are part of the URL', async () => {
    await open('#/device/connection');                                        // the former tab name opens Connections and the URL is corrected
    await waitFor(() => expect(screen.getByRole('tab', { name: /^Connections$/ })).toHaveAttribute('aria-selected', 'true'));
    await waitFor(() => expect(window.location.hash).toBe('#/device/connections'));
    fireEvent.click(screen.getByRole('tab', { name: /^Hardware$/ }));
    await waitFor(() => expect(window.location.hash).toBe('#/device/hardware'));
    fireEvent.click(screen.getByRole('tab', { name: /^Configuration$/ }));
    await waitFor(() => expect(window.location.hash).toBe('#/device/configuration/pins'));       // the section shown is the one in the URL
    fireEvent.click(screen.getByRole('tab', { name: /^Motor Configuration$/ }));
    await waitFor(() => expect(window.location.hash).toBe('#/device/configuration/motor'));
    fireEvent.click(screen.getByRole('tab', { name: /^Diagnostics$/ }));
    await waitFor(() => expect(window.location.hash).toBe('#/device/diagnostics'));
  }, 20000);

  it('a Configuration section in the URL opens that section', async () => {
    await open('#/device/configuration/peripherals');
    await waitFor(() => expect(screen.getByRole('tab', { name: /^Peripherals$/ })).toHaveAttribute('aria-selected', 'true'));
  });

  it('rejects the removed safety route', () => {
    expect(parseRoute('#/device/safety')).toBeNull();
  });

  it.each(['#/scenario', '#/interventions', '#/workflow', '#/device/connections', '#/device/hardware', '#/device/configuration/pins', '#/device/configuration/calibration', '#/device/diagnostics'])(
    'opening %s sends no command and starts nothing', async (h) => {
      const { unmount } = await open(h);
      await act(async () => {
        await new Promise((r) => setTimeout(r, 60));
      });
      expect(posts, h).toEqual([]);
      unmount();
    }, 20000);
});
