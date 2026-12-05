import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach, afterEach } from 'vitest';
import TorqvaApp from '../app/TorqvaApp.jsx';
import { setToken } from '../access/token.js';
import { inflightReads } from '../shared/api.js';

const ok = (j) => ({ ok: true, status: 200, json: async () => j });
const window60 = { t: 60, rpm: 1795, duty: 0.5, voltage: 12, current: 1.3, housing: 24.5, vib_rms: 0.08, valid: true };
function server({ down = false } = {}) {
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (down) throw new TypeError('Failed to fetch');
    const path = String(url).replace('/api/torqva', '').split('?')[0];
    if (path === '/me') return ok({ user: 'tester', role: 'operator' });
    if (path === '/status') return ok({ mode: 'SIMULATION', t: 60, device: { estop: false, setpoint_rpm: 1800 }, last_window: window60, models: { c2_label: 'Intervention Outcome Prediction (unvalidated)' }, scenario: { fault: null } });
    if (path === '/telemetry') return ok({ samples: [{ t: 59, rpm: 1796, setpoint: 1800, housing: 24.4, vib_rms: 0.07, current: 1.3, score: 0.4 }, { t: 60, rpm: 1795, setpoint: 1800, housing: 24.5, vib_rms: 0.08, current: 1.3, score: 0.5 }] });
    if (path === '/attestation/references') return ok({ versions: [], active_version: null });
    if (path === '/attestation/warmup') return ok({ active: false });
    return ok([]);
  }));
}
beforeEach(() => { window.history.replaceState(null, '', '#/overview'); window.localStorage.setItem('torqva.mode', 'SIMULATION'); vi.unstubAllGlobals(); setToken(''); });
// Identical in-flight GETs are shared (shared/api.js); a read left pending by one test would otherwise be reused by the next and stall its polling.afterEach(async () => { await waitFor(() => expect(inflightReads()).toBe(0), { timeout: 3000 }).catch(() => {}); });


// The four tests that click through every page do 1-2 s of work on their own (measured alone); the default 5 s is not enough when the whole suite runs in parallel.
// The limit is raised for these tests only, with the reason, instead of for the whole suite.
const PAGE_SWEEP_MS = 15000;
describe('redesigned application shell', () => {
  it('overview shows simulated telemetry with SIM provenance and the software-simulator environment', async () => {
    server(); setToken('t'); render(<TorqvaApp pollMs={100000} />);
    await screen.findByText(/tester · /);
    expect(await screen.findByText('1795')).toBeInTheDocument();
    expect(screen.getAllByText('SIM').length).toBeGreaterThanOrEqual(4);
    expect(screen.getByText(/software simulator \(no hardware\)/)).toBeInTheDocument();
    expect(screen.queryByTestId('conn-warning')).toBeNull();
  });

  it('a missing sensor reads UNAVAILABLE, never zero', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      const path = String(url).replace('/api/torqva', '').split('?')[0];
      if (path === '/me') return ok({ user: 'tester', role: 'viewer' });
      if (path === '/status') return ok({ mode: 'SIMULATION', t: 5, device: {}, last_window: { ...window60, vib_rms: null }, models: {} });
      return ok(path === '/telemetry' ? { samples: [] } : []);
    }));
    setToken('t'); render(<TorqvaApp pollMs={100000} />);
    await screen.findByText(/tester · /);
    expect(await screen.findByText('UNAVAILABLE')).toBeInTheDocument();
  });

  it('shows a stale-data warning when the backend becomes unreachable', async () => {
    server(); setToken('t'); render(<TorqvaApp pollMs={50} />);
    await screen.findByText(/tester · /);
    await screen.findByText('1795');
    server({ down: true });
    expect(await screen.findByTestId('conn-warning', {}, { timeout: 3000 })).toHaveTextContent(/STALE/);
  });

  it('every page is reachable from the navigation and the physical device is shown as not connected', async () => {
    server(); setToken('t'); render(<TorqvaApp pollMs={100000} />);
    await screen.findByText(/tester · /);
    for (const n of ['Live Monitor', 'Anomaly Detection', 'Failure Prediction', 'Root Cause Analysis', 'Action Recommendations', 'Recovery Verification', 'Continuous Intelligence', 'Performance Evaluation', 'Hardware Manager']) {
      fireEvent.click(screen.getByRole('button', { name: new RegExp(`^${n}`) }));
      await waitFor(() => expect(screen.getByRole('button', { name: new RegExp(`^${n}`) })).toHaveAttribute('aria-current', 'page'));
    }
    expect(await screen.findByTestId('hw-availability')).toHaveTextContent(/not connected/i);       // Connections is the default tab and says so
  }, PAGE_SWEEP_MS);

  it('no page ever labels simulator data as physical-device data (no HW badge while the backend says SIMULATED)', async () => {
    server(); setToken('t'); render(<TorqvaApp pollMs={100000} />);
    await screen.findByText(/tester · /);
    for (const n of ['Overview', 'Live Monitor', 'Anomaly Detection', 'Failure Prediction', 'Root Cause Analysis', 'Action Recommendations', 'Recovery Verification', 'Continuous Intelligence', 'Performance Evaluation', 'Hardware Manager']) {
      fireEvent.click(screen.getByRole('button', { name: new RegExp(`^${n}`) }));
      await waitFor(() => expect(screen.getByRole('button', { name: new RegExp(`^${n}`) })).toHaveAttribute('aria-current', 'page'));
      expect(screen.queryAllByText('HW'), n).toHaveLength(0);
      expect(screen.getByTestId('sim-banner')).toHaveTextContent(/No physical motor is connected or controlled/);
    }
  }, PAGE_SWEEP_MS);

  it('evaluation page tolerates an older run without regime sections and lists the available runs', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      const path = String(url).replace('/api/torqva', '').split('?')[0];
      if (path === '/me') return ok({ user: 'tester', role: 'viewer' });
      if (path === '/status') return ok({ mode: 'SIMULATION', device: {}, models: {} });
      if (path === '/evaluation/latest') return ok({ file: 'eval_sim_run1.json', selection: 'highest run number in the file name', run: { schema: 'EvaluationRun/1', WARNING: 'Simulation only.', git_sha: 'abc', c1: {}, hypotheses: {}, c2: {}, c5: {} },
        available_runs: [{ file: 'eval_sim_run1.json', git_sha: 'abc', runtime_s: 4.5, has_regimes: false }, { file: 'eval_sim_run2.json', git_sha: 'def', runtime_s: 16.8, has_regimes: true }] });
      if (path === '/evaluation/c2c4') return { ok: false, status: 404, json: async () => ({ detail: 'none' }) };
      return ok(path === '/telemetry' ? { samples: [] } : []);
    }));
    setToken('t'); render(<TorqvaApp pollMs={100000} />);
    await screen.findByText(/tester · /);
    fireEvent.click(screen.getByRole('button', { name: /^Performance Evaluation/ }));
    fireEvent.click(await screen.findByRole('tab', { name: /Method Comparison/i }));
    expect(await screen.findByRole('table', { name: 'Available evaluation runs' })).toBeInTheDocument();
    expect(screen.getAllByText('unavailable').length).toBeGreaterThan(3);      // missing metrics are labelled, never blank or zero
    expect(screen.getByText(/Shown:/)).toBeInTheDocument();
  });

  it('a slow older response never overwrites a newer one (out-of-order polling)', async () => {
    let statusCalls = 0;
    const hung = [];                                                          // released at the end so no shared in-flight read outlives the test
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      const path = String(url).replace('/api/torqva', '').split('?')[0];
      if (path === '/me') return ok({ user: 'tester', role: 'viewer' });
      if (path === '/status') {
        statusCalls += 1;
        const n = statusCalls;
        if (n === 1) await new Promise((r) => setTimeout(r, 400));          // the FIRST request is slow and carries the OLD value
        if (n >= 3) await new Promise((r) => hung.push(r));                              // later polls never answer, so only the two responses above can reach the screen
        return ok({ mode: 'SIMULATION', t: n, device: {}, last_window: { ...window60, rpm: n === 1 ? 1111 : 2222 }, models: {} });
      }
      return ok(path === '/telemetry' ? { samples: [] } : []);
    }));
    setToken('t'); render(<TorqvaApp pollMs={40} />);
    await screen.findByText(/tester · /);
    try {
      await screen.findByText('2222');
      await new Promise((r) => setTimeout(r, 600));                             // let the slow first response land
      expect(screen.queryByText('1111')).toBeNull();
      expect(screen.getByText('2222')).toBeInTheDocument();
    } finally { hung.forEach((r) => r()); }
  });
});

describe('application shell behaviour (audit)', () => {
  // The full sidebar, in order: one entry per page in both modes (Device & Safety holds the device, safety and audit sections).
  const NAV_SIM = ['Overview', 'Live Monitor', 'Digital Twin', 'Diagnostic Summary', 'Anomaly Detection', 'Failure Prediction', 'Root Cause Analysis', 'Action Recommendations', 'Recovery Verification', 'Continuous Intelligence', 'Performance Evaluation', 'Scenario Studio', 'Lab', 'Hardware Manager', 'Firmware Manager'];
  const navButton = (n) => {
    const nav = screen.getByRole('navigation', { name: /TORQVA sections/i });
    return within(nav).getByRole('button', { name: new RegExp(`^${n}$`) });
  };
  const simCalls = () => fetch.mock.calls.map(([u]) => String(u)).filter((u) => /\/api\/torqva\/(status|telemetry|simulation)/.test(u)).length;

  it('every page in both modes renders its own heading (no blank page, no silent fallback to another screen)', async () => {
    for (const mode of ['SIMULATION', 'PHYSICAL']) {
      window.localStorage.setItem('torqva.mode', mode);
      server(); setToken('t');
      const { unmount } = render(<TorqvaApp pollMs={100000} />);
      await screen.findByText(/tester · /);
      const seen = new Set();
      const list = NAV_SIM;
      expect(screen.queryByRole('button', { name: /^Motor Control/ })).toBeNull();
      expect(screen.queryByRole('button', { name: /^Safety & Commissioning/ })).toBeNull();      // a section of Device & Safety, not a separate page
      for (const n of list) {
        fireEvent.click(navButton(n));
        await waitFor(() => expect(navButton(n)).toHaveAttribute('aria-current', 'page'));
        await waitFor(() => expect(document.querySelector('main h2')).not.toBeNull(), { timeout: 5000 });      // lazy pages (Digital Twin, workspaces) load first
        const h = document.querySelector('main h2')?.textContent || '';
        expect(h.trim().length, `${mode} ${n}`).toBeGreaterThan(0);
        seen.add(h);
      }
      expect(seen.size, mode).toBeGreaterThanOrEqual(list.length - 1);                       // distinct pages, not one fallback screen
      unmount(); vi.unstubAllGlobals(); setToken('');
    }
  }, PAGE_SWEEP_MS);

  it('no page shows an internal layer identifier (C1–C6) in text, labels or tooltips', async () => {
    const ID = /\b[Cc][1-6]\b/;   // either case: evaluation files key detectors as c1
    for (const mode of ['SIMULATION', 'PHYSICAL']) {
      window.localStorage.setItem('torqva.mode', mode);
      server(); setToken('t');
      const { unmount } = render(<TorqvaApp pollMs={100000} />);
      await screen.findByText(/tester · /);
      for (const n of NAV_SIM) {
        fireEvent.click(navButton(n));
        await waitFor(() => expect(document.querySelector('main h2')).not.toBeNull(), { timeout: 5000 });
        const tabs = [...document.querySelectorAll('main [role=tab]')];
        for (const t of tabs.length ? tabs : [null]) {
          if (t) fireEvent.click(t);
          const text = document.body.textContent || '';
          const attrs = [...document.querySelectorAll('[aria-label],[title],[placeholder]')].flatMap((e) => ['aria-label', 'title', 'placeholder'].map((a) => e.getAttribute(a) || ''));
          const hit = [text, ...attrs].find((x) => ID.test(x));
          expect(hit && hit.slice(Math.max(0, hit.search(ID) - 60), hit.search(ID) + 40), `${mode} ${n}${t ? ` / ${t.textContent}` : ''}`).toBeUndefined();
        }
      }
      unmount(); vi.unstubAllGlobals(); setToken('');
    }
  }, PAGE_SWEEP_MS);

  it('sign-out ends the session: the token is cleared and polling stops', async () => {
    server(); setToken('t');
    render(<TorqvaApp pollMs={40} />);
    await screen.findByText(/tester · /);
    fireEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    expect(window.sessionStorage.getItem('torqva.token')).toBeNull();
    const before = fetch.mock.calls.length;
    await new Promise((r) => setTimeout(r, 250));
    expect(fetch.mock.calls.length).toBe(before);
  });

  it('switching the theme keeps the current page', async () => {
    server(); setToken('t'); render(<TorqvaApp pollMs={100000} />);
    await screen.findByText(/tester · /);
    fireEvent.click(navButton('Recovery Verification'));
    const theme = document.documentElement.getAttribute('data-theme');
    fireEvent.click(screen.getByRole('button', { name: 'Toggle theme' }));
    expect(document.documentElement.getAttribute('data-theme')).not.toBe(theme);
    expect(navButton('Recovery Verification')).toHaveAttribute('aria-current', 'page');
    await waitFor(() => expect(document.querySelector("main h2")?.textContent).toMatch(/Recovery/));
  });

  it('switching from simulation to physical mode stops polling and stepping the simulator', async () => {
    server(); setToken('t'); render(<TorqvaApp pollMs={40} />);
    await screen.findByText(/tester · /);
    await waitFor(() => expect(simCalls()).toBeGreaterThan(2));                                  // the simulator is polled in simulation mode
    fireEvent.click(screen.getByRole('button', { name: /Physical mode/ }));
    await screen.findByTestId('phys-banner');
    const before = simCalls();
    await new Promise((r) => setTimeout(r, 300));
    expect(simCalls()).toBe(before);
    expect(screen.queryByTestId('sim-banner')).toBeNull();
  });
});
