import React from 'react';
import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import ScenarioExplorer, { scenarioView } from '../pages/predictions/ScenarioExplorer.jsx';

const ok = (body) => ({ ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body) });

const sc = (type, label, end, extra = {}) => ({
  scenario_id: `WIF-SIM-${type.toUpperCase()}`, scenario_type: type, label, provenance: 'PREDICTED (SIMULATED)', comparison_eligible: true,
  applicability: 'Simulated grey-box & thermal dynamics (never hardware proof)',
  model_applicability: { eligible: true, reason: 'Simulated grey-box & thermal dynamics (never hardware proof)' },
  assumptions: { target_rpm: extra.rpm ?? 1480, initial_rpm: 1480 },
  hypothetical_operating_change: { explicit_assumptions: `Steady voltage (24 V), target ${extra.rpm ?? 1480} rpm from shared t0.` },
  steps_s: [30, 60],
  trajectories: { housing: [end - 1, end], housing_lo: [end - 2, end - 1.5], housing_hi: [end, end + 1.5], current: [2.4, 2.2], rpm: [1480, extra.rpm ?? 1480], power: [50, 48] },
  predicted_differences: { delta_housing_c: extra.d ?? 0 }, predicted_energy_j: extra.e ?? 3000,
  warnings: extra.warn || [], uncertainty: { status: 'EMPIRICAL_OR_RC_ESTIMATE', note: 'Thermal RC spread; not a guaranteed 90% interval.' },
  limitations: ['Virtual scenario comparison only.'], ...extra.over,
});
const RES = () => ({
  available: true, mode: 'SIMULATION', horizon_s: 60, initial_state: { rpm: 1480, current: 2.5, housing: 61 },
  scenarios: [
    sc('continue_current', 'Continue', 64.2, { warn: ['Housing predicted to exceed 62.0 °C warning limit within 60 s.'] }),
    sc('reduce_demand', 'Reduce', 58.1, { rpm: 1000, d: -6.1, e: 2400 }),
    sc('stop_cool', 'Stop', 52.4, { rpm: 0, d: -11.8, e: 90 }),
  ],
});

function stubFetch(handler) {
  const spy = vi.fn(async (url, init) => handler(String(url), init));
  vi.stubGlobal('fetch', spy);
  return spy;
}

describe('Page 3 scenario explorer', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it('shows continue / reduce speed / stop from one engine response, with assumptions and uncertainty, and sends nothing to the motor', async () => {
    const spy = stubFetch((u) => (u.includes('/prediction/what-if') ? ok(RES()) : ok({})));
    render(<ScenarioExplorer mode="SIMULATION" online horizon={60} />);
    expect(await screen.findByTestId('pr3-sc-result')).toBeInTheDocument();
    // default selection is the reduction
    expect(screen.getByTestId('pr3-sc-reduce_demand')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('pr3-sc-end')).toHaveTextContent('58.1 °C');
    expect(screen.getByTestId('pr3-sc-sentence')).toHaveTextContent('6.1 °C compared with continuing');
    expect(screen.getByTestId('pr3-sc-assume')).toHaveTextContent('target 1000 rpm');
    expect(screen.getByTestId('pr3-sc-uncertainty')).toHaveTextContent('not a guaranteed 90% interval');
    // switch to stop, then continue
    fireEvent.click(screen.getByTestId('pr3-sc-stop_cool'));
    expect(screen.getByTestId('pr3-sc-end')).toHaveTextContent('52.4 °C');
    expect(screen.getByTestId('pr3-sc-sentence')).toHaveTextContent('Speed settles near 0 rpm');
    fireEvent.click(screen.getByTestId('pr3-sc-continue_current'));
    expect(screen.getByTestId('pr3-sc-end')).toHaveTextContent('64.2 °C');
    expect(screen.getByTestId('pr3-sc-warn')).toHaveTextContent('exceed 62.0');
    // exactly one what-if request, and no request other than the read-only prediction one
    const urls = spy.mock.calls.map(([u]) => String(u));
    expect(urls.filter((u) => u.includes('/prediction/what-if'))).toHaveLength(1);
    expect(urls.some((u) => /device\/commands|\/control\//.test(u))).toBe(false);
    // no control to apply a scenario
    expect(screen.getByTestId('pr3-scenarios').textContent).toMatch(/nothing is sent to the motor/i);
    expect(screen.queryByRole('button', { name: /apply|execute|send|start|run motor/i })).toBeNull();
  });

  it('does not ask the engine while telemetry is offline and says why', async () => {
    const spy = stubFetch(() => ok({}));
    render(<ScenarioExplorer mode="PHYSICAL" online={false} horizon={60} />);
    expect(screen.getByTestId('pr3-sc-state')).toHaveTextContent(/waiting for live telemetry/i);
    expect(screen.queryByTestId('pr3-sc-result')).toBeNull();
    expect(screen.getByTestId('pr3-sc-refresh')).toBeDisabled();
    await new Promise((r) => setTimeout(r, 50));
    expect(spy).not.toHaveBeenCalled();
  });

  it('labels a physical scenario with no validated model as illustrative only', async () => {
    const res = RES();
    res.mode = 'PHYSICAL';
    res.scenarios[1] = sc('reduce_demand', 'Reduce', 58.1, { rpm: 1000, d: -6.1, over: { comparison_eligible: false, provenance: 'EXPERIMENTAL_HYPOTHETICAL', model_applicability: { eligible: false, reason: 'No validated physical action-conditioned model exists for this motor yet.' } } });
    stubFetch((u) => (u.includes('/prediction/what-if') ? ok(res) : ok({})));
    render(<ScenarioExplorer mode="PHYSICAL" online horizon={60} />);
    const basis = await screen.findByTestId('pr3-sc-basis');
    expect(basis).toHaveTextContent('Illustrative only');
    expect(basis).toHaveTextContent('Do not use it to choose a correction');
  });

  it('never invents a number: a missing temperature or a missing scenario is shown as missing', async () => {
    const res = RES();
    res.scenarios = res.scenarios.filter((s) => s.scenario_type !== 'stop_cool');
    res.scenarios[1].trajectories.housing = [null, null];
    res.scenarios[1].trajectories.housing_lo = [];
    res.scenarios[1].trajectories.housing_hi = [];
    res.scenarios[1].predicted_differences = { delta_housing_c: null };
    stubFetch((u) => (u.includes('/prediction/what-if') ? ok(res) : ok({})));
    render(<ScenarioExplorer mode="SIMULATION" online horizon={60} />);
    expect(await screen.findByTestId('pr3-sc-end')).toHaveTextContent('Not available');
    expect(screen.getByTestId('pr3-sc-sentence')).toHaveTextContent(/no housing temperature is available/i);
    fireEvent.click(screen.getByTestId('pr3-sc-stop_cool'));
    expect(screen.getByTestId('pr3-sc-missing')).toHaveTextContent(/no result for this scenario/i);
  });

  it('says plainly when a reduce-speed target is above the current speed', async () => {
    const res = RES();
    res.scenarios[1] = sc('reduce_demand', 'Reduce', 66, { rpm: 1800, d: 1.8 });
    stubFetch((u) => (u.includes('/prediction/what-if') ? ok(res) : ok({})));
    render(<ScenarioExplorer mode="SIMULATION" online horizon={60} />);
    expect(await screen.findByTestId('pr3-sc-notreduction')).toHaveTextContent(/not a reduction/i);
  });

  it('reports an engine refusal instead of showing scenarios', async () => {
    stubFetch((u) => (u.includes('/prediction/what-if') ? ok({ available: false, reason: 'Live telemetry is required as initial conditions for what-if comparison.', scenarios: [] }) : ok({})));
    render(<ScenarioExplorer mode="SIMULATION" online horizon={60} />);
    await waitFor(() => expect(screen.getByTestId('pr3-sc-state')).toHaveTextContent(/telemetry is required/i));
    expect(screen.queryByTestId('pr3-sc-result')).toBeNull();
  });

  it('scenarioView is null for an unavailable response', () => {
    expect(scenarioView({ available: false, scenarios: [] }, 'stop_cool')).toBeNull();
    expect(scenarioView(null, 'stop_cool')).toBeNull();
  });
});
