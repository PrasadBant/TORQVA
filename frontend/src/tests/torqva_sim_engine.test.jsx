// Simulation Engine V2 UI (docs/architecture/SIMULATION_ENGINE.md section 7): backend-clock playback, the simulated manual drive, the scenario editor,
// the live sensors with the ground-truth panel kept apart, the Digital Twin's fault highlighting and the engineering lab. The backend routes are mocked.
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

vi.mock('../shared/download.js', () => ({ downloadJson: vi.fn(), downloadText: vi.fn(), downloadBlob: vi.fn() }));

import { downloadJson, downloadText, downloadBlob } from '../shared/download.js';
import TorqvaApp from '../app/TorqvaApp.jsx';
import { setToken } from '../access/token.js';
import { ScenarioPage } from '../pages/simulation/scenario.jsx';
import { ClockControls, rateReport } from '../pages/simulation/clock.jsx';
import { LivePage } from '../pages/simulation/pages.jsx';
import { SensorTiles, GroundTruthPanel, bucketMinMax } from '../pages/simulation/liveSensors.jsx';
import { simTwin, faultPart } from '../pages/simulation/twin.jsx';
import EVAL_RESULT from './fixtures/sim_evaluation_result.json';
import { EngineeringLab, ResultView, jobOf, metricRows, NOT_PHYSICAL } from '../pages/simulation/engineLab.jsx';
import { simErrorText, validationLines } from '../pages/simulation/simErrors.js';
import { validateScenario, scenarioBody, blankScenario, readAccelSamples, splitScenarios, normalizeEngine } from '../pages/simulation/engineModel.js';
import { lifecycle } from '../pages/simulation/pipeline.js';
import { ApiError } from '../shared/api.js';

const W = { t: 120, rpm: 1495, setpoint: 1500, duty: 38, voltage: 11.8, current: 1.4, housing: 31, vib_rms: 0.05, valid: true, ina219_valid: true, adxl345_valid: true, ds18b20_valid: true, sound_valid: true, hall_valid: true,
  hall_pulses: 49, sound_dbfs: -40, power: 16.5 };
const CLOCK = (o = {}) => ({ state: 'PAUSED', rate: 5, achieved_rate: null, t: 120, steps_total: 120, ...o });
const STATUS = (o = {}) => ({ mode: 'SIMULATION', provenance: 'SIMULATED', t: 120, scenario: { name: 'Healthy baseline', seed: 1 }, device: { estop: false, setpoint_rpm: 1500 }, incident: null, pending_approval: null,
  last_window: W, models: {}, closed_incidents: 0, clock: CLOCK(), engine: { mode: 'bench_12v', label: 'Physics engine (12 V bench)', version: '2.0' },
  drive: { mode: 'CLOSED', requested_rpm: 1500, requested_duty: 40, applied_duty: 31.5, ramp_up: 30, ramp_down: 30, operating_mode: 'REGULAR' }, ground_truth: null, faults: [], ...o });
const D = (o = {}) => ({ status: STATUS(o), telemetry: { samples: [] }, log: [] });
const acts = (o = {}) => ({ clock: vi.fn(), step: vi.fn(), stop: vi.fn(), drive: vi.fn(async () => ({ accepted: true })), loadScenario: vi.fn(async () => true), ...o });
const ok = (j) => ({ ok: true, status: 200, json: async () => j });
const bad = (status, detail) => ({ ok: false, status, json: async () => ({ detail }) });

// A fetch table keyed by "METHOD /path" (query string ignored). Unlisted routes answer 404, as a missing route would.
function stubFetch(table) {
  const calls = [];
  const fn = vi.fn(async (url, o = {}) => {
    const path = String(url).replace('/api/torqva', '').split('?')[0];
    const method = o.method || 'GET';
    calls.push({ path, method, body: o.body ? JSON.parse(o.body) : undefined, url: String(url) });
    const h = table[`${method} ${path}`];
    if (!h) return bad(404, `no route ${path}`);
    return typeof h === 'function' ? h(o.body ? JSON.parse(o.body) : undefined) : ok(h);
  });
  vi.stubGlobal('fetch', fn);
  return calls;
}

beforeEach(() => { window.localStorage.setItem('torqva.mode', 'SIMULATION'); setToken('tok'); vi.clearAllMocks(); });
afterEach(() => { vi.unstubAllGlobals(); setToken(''); });

describe('backend clock playback', () => {
  it('says the scenario ended when virtual time reached its duration, and not before', () => {
    const d = D({ clock: { ...CLOCK(), state: 'PAUSED', t: 300, duration_s: 300 } });
    const { unmount } = render(<ClockControls d={d} role="operator" actions={acts()} busy={false} stale={false} life={lifecycle(d, false, false)} />);
    expect(screen.getByTestId('sim-ended')).toHaveTextContent('reached its duration (300 s)');
    unmount();
    const d2 = D({ clock: { ...CLOCK(), state: 'PAUSED', t: 120, duration_s: 300 } });
    render(<ClockControls d={d2} role="operator" actions={acts()} busy={false} stale={false} life={lifecycle(d2, false, false)} />);
    expect(screen.queryByTestId('sim-ended')).toBeNull();
  });

  it('sends clock actions with the chosen rate, and Step is a number of one-second windows', () => {
    const a = acts();
    render(<ClockControls d={D()} role="operator" actions={a} busy={false} stale={false} stepSeconds={5} life={lifecycle(D(), false, false)} />);
    fireEvent.click(screen.getByRole('button', { name: /^Run/ }));
    expect(a.clock).toHaveBeenLastCalledWith({ action: 'run', rate: 5 });
    fireEvent.change(screen.getByLabelText('Simulation rate'), { target: { value: '20' } });
    expect(a.clock).toHaveBeenCalledTimes(1);                                        // paused: the rate is applied on Run, not sent now
    fireEvent.click(screen.getByRole('button', { name: /^Run/ }));
    expect(a.clock).toHaveBeenLastCalledWith({ action: 'run', rate: 20 });
    fireEvent.change(screen.getByLabelText('Simulation rate'), { target: { value: '0' } });
    fireEvent.click(screen.getByRole('button', { name: /^Run/ }));
    expect(a.clock).toHaveBeenLastCalledWith({ action: 'run', rate: 0 });           // 0 = Max
    fireEvent.click(screen.getByRole('button', { name: /Step 5 s/ }));
    expect(a.clock).toHaveBeenLastCalledWith({ action: 'step', steps: 5 });
    fireEvent.click(screen.getByRole('button', { name: /Reset/ }));
    expect(a.clock).toHaveBeenLastCalledWith({ action: 'reset' });
  });

  it('while the backend clock runs it offers Pause, disables Step, and a rate change is sent at once', () => {
    const a = acts();
    const d = D({ clock: CLOCK({ state: 'RUNNING', rate: 10, achieved_rate: 9.8 }) });
    render(<ClockControls d={d} role="operator" actions={a} busy={false} stale={false} stepSeconds={5} life={lifecycle(d, true, false)} />);
    expect(screen.queryByRole('button', { name: /^Run/ })).toBeNull();
    expect(screen.getByRole('button', { name: /Step 5 s/ })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Simulation rate'), { target: { value: '50' } });
    expect(a.clock).toHaveBeenLastCalledWith({ action: 'run', rate: 50 });
    fireEvent.click(screen.getByRole('button', { name: /Pause/ }));
    expect(a.clock).toHaveBeenLastCalledWith({ action: 'pause' });
  });

  it('says plainly when the achieved rate is below the requested one, and never claims a rate that was not measured', () => {
    expect(rateReport(CLOCK({ state: 'RUNNING', rate: 10, achieved_rate: 3.2 })).text).toMatch(/reached 3.2x, not the requested 10x/);
    expect(rateReport(CLOCK({ state: 'RUNNING', rate: 10, achieved_rate: 9.9 })).slow).toBe(false);
    expect(rateReport(CLOCK({ state: 'PAUSED', rate: 10, achieved_rate: null })).achieved).toBe('not measured');
    expect(rateReport(CLOCK({ state: 'RUNNING', rate: 0, achieved_rate: 41 })).requested).toMatch(/Max/);
    expect(rateReport(CLOCK({ state: 'RUNNING', rate: 0, achieved_rate: 41 })).slow).toBe(false);   // Max has no target to fall short of
    const d = D({ clock: CLOCK({ state: 'RUNNING', rate: 10, achieved_rate: 3.2 }) });
    render(<ClockControls d={d} role="operator" actions={acts()} busy={false} stale={false} life={lifecycle(d, true, false)} />);
    expect(screen.getByTestId('sim-rate-slow')).toHaveTextContent('The machine reached 3.2x, not the requested 10x');
    expect(screen.getByTestId('sim-achieved')).toHaveTextContent('3.2x');
  });

  it('a viewer sees the clock but cannot change it', () => {
    // This test used to also click a STOP button inside ClockControls. That button duplicated the motor controls and was removed (No-Legacy): the one
    // STOP is in Direct Manual Control (torqva_manual_control_sim.test.jsx pins the viewer's STOP route), so the clock row carries no motor control.
    render(<ClockControls d={D()} role="viewer" actions={acts()} busy={false} stale={false} life={lifecycle(D(), false, false)} />);
    expect(screen.getByRole('button', { name: /^Run/ })).toBeDisabled();
    expect(screen.queryByRole('button', { name: /Stop motor/ })).toBeNull();
  });

  it('lifecycle says the backend clock advances time (not this page)', () => {
    expect(lifecycle(D(), true, false).detail).toMatch(/backend clock/);
  });
});

describe('the app: running comes from status.clock, the browser never steps time', () => {
  const table = (clock, extra = {}) => ({
    'GET /me': { user: 'tester', role: 'operator' }, 'GET /status': STATUS({ clock }), 'GET /telemetry': { provenance: 'SIMULATED', samples: [] },
    'GET /incidents': [], 'GET /decisions': [], 'GET /predictions': [], 'GET /commands': [], 'GET /outcomes': [], 'GET /cases': [], 'GET /log': [], 'GET /prediction-checks': [],
    'GET /simulation/scenarios': { templates: [], saved: [] }, 'GET /simulation/engine': { parameters: [] }, 'POST /simulation/clock': { ok: true }, ...extra,
  });

  it('polls only to refresh, sends no step while the clock runs, and Run posts a clock action', async () => {
    const calls = stubFetch(table(CLOCK({ state: 'RUNNING', rate: 5, achieved_rate: 4.9 })));
    render(<TorqvaApp pollMs={40} />);
    await screen.findByText(/tester · /);
    await waitFor(() => expect(calls.filter((c) => c.path === '/status').length).toBeGreaterThan(2));       // it keeps polling
    expect(calls.filter((c) => c.method === 'POST' && c.path.startsWith('/simulation/'))).toEqual([]);      // and never advances time itself
    fireEvent.click(screen.getByRole('button', { name: /^Live Monitor/ }));
    expect(await screen.findByText('running')).toBeInTheDocument();                                          // derived from status.clock.state
  });

  it('Pause from the Scenario Studio posts {action: pause} to the backend clock', async () => {
    const calls = stubFetch(table(CLOCK({ state: 'RUNNING', rate: 5, achieved_rate: 4.9 })));
    render(<TorqvaApp pollMs={100000} />);
    await screen.findByText(/tester · /);
    fireEvent.click(screen.getByRole('button', { name: /^Scenario Studio/ }));
    fireEvent.click(await screen.findByRole('button', { name: /Pause/ }));
    await waitFor(() => expect(calls.find((c) => c.method === 'POST' && c.path === '/simulation/clock')?.body).toEqual({ action: 'pause' }));
  });

  it('no simulation control calls a /device route', async () => {
    const calls = stubFetch(table(CLOCK()));
    render(<TorqvaApp pollMs={100000} />);
    await screen.findByText(/tester · /);
    fireEvent.click(screen.getByRole('button', { name: /^Scenario Studio/ }));
    fireEvent.click(await screen.findByRole('button', { name: /^Run/ }));
    // The simulated drive is Direct Manual Control now (it was the DrivePanel's START). The mocked status has the loop closed, so the same button reads "Apply PWM".
    fireEvent.click(await screen.findByRole('button', { name: /^(START|Apply PWM)$/ }));
    await waitFor(() => expect(calls.some((c) => c.path === '/simulation/drive')).toBe(true));
    expect(calls.filter((c) => c.path.startsWith('/device/') && c.method !== 'GET')).toEqual([]);
  });
});

// The 'simulated manual drive' tests that were here pinned DrivePanel, a second motor-control panel that Scenario Studio carried next to the
// physical Direct Manual Control. It was removed (No-Legacy): MotionPanel now drives the simulator in Simulation mode, and torqva_manual_control_sim.test.jsx
// pins the same behaviour (command shapes, ack and rejection wording, viewer STOP route, out-of-range refusal, never a /device call) against the
// REAL /simulation/drive replies captured from the review backend instead of the guessed `{accepted: true}` shapes used here.

describe('error wording', () => {
  it('409, 403 and 422 become sentences; a 422 list names each field', () => {
    expect(simErrorText(new ApiError(409, 'no simulation running'))).toMatch(/^No simulation is running/);
    expect(simErrorText(new ApiError(403, 'x'), { what: 'Starting a job' })).toBe('Starting a job needs the operator role. Your role can view the simulation and press STOP, but not change it.');
    const e = Object.assign(new ApiError(422, '[]'), { detail: [{ loc: ['body', 'faults', 0, 'severity'], msg: 'must be <= 1' }, { loc: ['body', 'seed'], msg: 'not an integer' }] });
    expect(simErrorText(e)).toBe('The backend rejected the values: faults.0.severity: must be <= 1; seed: not an integer.');
    expect(validationLines('[{"loc":["query","last"],"msg":"too big"}]')).toEqual(['last: too big']);
  });
});

describe('scenario model', () => {
  it('a blank scenario is valid, and each visible mistake is named', () => {
    expect(validateScenario(blankScenario())).toEqual([]);
    const sc = blankScenario();
    sc.seed = -1; sc.duration_s = 0; sc.initial.load_torque_nm = 2;
    sc.stages = [{ at_s: 100, command: 'STOP' }, { at_s: 50, command: 'SET_SPEED', rpm: 9000 }, { at_s: 10 }];
    sc.faults = [{ kind: 'sensor_drift', severity: 1.5, start_s: 10 }, { kind: 'nonsense', severity: 0.5, start_s: 0 }];
    const m = validateScenario(sc).map((x) => x.msg).join(' | ');
    expect(m).toMatch(/Seed must be a whole number/);
    expect(m).toMatch(/Duration must be above 0/);
    expect(m).toMatch(/Load torque must be 0 to 0.5/);
    expect(m).toMatch(/Stage 2: it is earlier than the stage before it/);
    expect(m).toMatch(/Stage 2: SET_SPEED needs a speed above 0 and at most 3000 rpm/);
    expect(m).toMatch(/Stage 3: it changes nothing/);
    expect(m).toMatch(/Fault 1: severity must be above 0 and at most 1/);
    expect(m).toMatch(/Fault 1: sensor drift needs the sensor it affects/);
    expect(m).toMatch(/Fault 2: choose a fault kind/);
  });

  it('the body leaves empty optional fields out and keeps numbers numeric', () => {
    const sc = blankScenario();
    sc.faults = [{ kind: 'rotor_imbalance', severity: '0.5', start_s: 60, ramp_s: 30, duration_s: '', intermittent_period_s: '' }];
    sc.stages = [{ at_s: 0, command: 'SET_SPEED', rpm: 1500 }, { at_s: 10, load_torque_nm: 0.02 }];
    const b = scenarioBody(sc);
    expect(b.faults[0]).toEqual({ kind: 'rotor_imbalance', severity: 0.5, start_s: 60, ramp_s: 30 });
    expect(b.stages[1]).toEqual({ at_s: 10, load_torque_nm: 0.02 });
    expect(b).not.toHaveProperty('id');
  });

  it('reads the scenario list and the engine descriptor in the shapes the backend may use', () => {
    expect(splitScenarios({ templates: [{ id: 'a' }], saved: [{ id: 'b' }] })).toEqual({ templates: [{ id: 'a' }], saved: [{ id: 'b' }] });
    expect(splitScenarios([{ id: 'a', is_template: true }, { id: 'b' }])).toEqual({ templates: [{ id: 'a', is_template: true }], saved: [{ id: 'b' }] });
    const e = normalizeEngine({ parameters: { R_a: { value: 0.65, unit: 'ohm', provenance: 'fitted' } }, fault_catalogue: [{ kind: 'rotor_imbalance' }], equations: ['L di/dt = V - R i'] });
    expect(e.parameters[0]).toMatchObject({ name: 'R_a', provenance: 'FITTED' });
    expect(e.faultKinds).toEqual(['rotor_imbalance']);
    expect(e.equations[0].text).toBe('L di/dt = V - R i');
    expect(normalizeEngine(null).faultKinds.length).toBe(16);        // the contract's catalogue until the backend sends its own
  });

  it('reads high-rate samples in each shape and keeps the extremes when it decimates', () => {
    expect(readAccelSamples({ samples: [{ t: 0, x: 0.1, y: 0, z: 1 }, { t: 0.00125, x: 0.2, y: 0, z: 1 }] })).toHaveLength(2);
    expect(readAccelSamples({ rate_hz: 800, x: [0, 1], y: [0, 0], z: [1, 1] })[1].t).toBeCloseTo(0.00125, 6);
    expect(readAccelSamples({ samples: [[0, 1, 2, 3]] })[0]).toEqual({ t: 0, x: 1, y: 2, z: 3 });
    // The real response of GET /simulation/samples?sensor=adxl345 (seen in the browser check: the earlier reader returned nothing for it).
    const real = readAccelSamples({ mode: 'SIMULATION', provenance: 'SIMULATED', samples: { adxl345: { fs: 800, t0: 299, x: Array(800).fill(0.01), y: Array(800).fill(0), z: Array(800).fill(1) } } });
    expect(real).toHaveLength(800);
    expect(real[0].t).toBe(299);
    expect(real[799].t).toBeCloseTo(299 + 799 / 800, 6);
    expect(readAccelSamples(null)).toEqual([]);
    const rows = Array.from({ length: 2000 }, (_, i) => ({ t: i / 800, x: i === 1234 ? 9 : 0, y: 0, z: 1 }));
    const dec = bucketMinMax(rows, 'x', 100);
    expect(dec.length).toBeLessThanOrEqual(200);
    expect(Math.max(...dec.map((r) => r.x))).toBe(9);                  // the spike survives decimation
  });
});

describe('scenario editor', () => {
  const tpl = (id, name, extra = {}) => ({ schema: 'torqva.sim.scenario/1', id, name, engine: 'bench_12v', seed: 1, duration_s: 300, stages: [{ at_s: 0, command: 'SET_SPEED', rpm: 1500 }], faults: [], ...extra });
  const LIST = { templates: [tpl('healthy_baseline', 'Healthy baseline'), tpl('rotor_imbalance', 'Rotor imbalance', { faults: [{ kind: 'rotor_imbalance', severity: 0.5, start_s: 60, ramp_s: 30 }] })], saved: [tpl('mine_1', 'Mine')] };
  const setup = (a = acts(), role = 'operator', extra = {}) => {
    const calls = stubFetch({
      'GET /simulation/scenarios': LIST, 'GET /simulation/engine': { parameters: [{ name: 'R_a', value: 0.65, unit: 'ohm', provenance: 'FITTED' }], fault_catalogue: ['rotor_imbalance', 'sensor_drift', 'bearing_degradation'] },
      'POST /simulation/scenarios': (b) => ok({ ...b, id: 'saved_9' }), 'POST /simulation/scenarios/import': (b) => ok({ ...b, id: 'imp_1' }),
      'GET /simulation/scenarios/mine_1/export': () => ({ ok: true, status: 200, text: async () => '{"raw":"byte for byte"}', json: async () => ({}) }),
      'POST /simulation/scenarios/mine_1/duplicate': ok({ ...tpl('mine_2', 'Mine copy') }), 'DELETE /simulation/scenarios/mine_1': ok({ ok: true }), ...extra,
    });
    render(<ScenarioPage d={D()} role={role} actions={a} running={false} busy={false} error={null} stale={false} go={() => {}} />);
    return { calls, a };
  };
  const pick = async (id) => { await waitFor(() => expect(within(screen.getByTestId('scn-template')).getAllByRole('option').length).toBeGreaterThan(3)); fireEvent.change(screen.getByTestId('scn-template'), { target: { value: id } }); };

  it('lists the templates and saved scenarios, and offers both engines', async () => {
    setup();
    await pick('rotor_imbalance');
    const opts = within(screen.getByTestId('scn-template')).getAllByRole('option').map((o) => o.textContent);
    expect(opts).toEqual(expect.arrayContaining(['Healthy baseline', 'Rotor imbalance', 'Mine']));
    expect(within(screen.getByTestId('scn-engine')).getAllByRole('option').map((o) => o.textContent)).toEqual(['Physics engine (12 V bench)', 'Research baseline (24 V compatibility)']);
    expect(screen.getByLabelText('Fault 1 kind')).toHaveValue('rotor_imbalance');
  });

  it('loads an unchanged template straight into the live run, without saving anything', async () => {
    const { calls, a } = setup();
    await pick('healthy_baseline');
    fireEvent.click(screen.getByTestId('scn-load'));
    await waitFor(() => expect(a.loadScenario).toHaveBeenCalledWith('healthy_baseline'));
    expect(calls.filter((c) => c.method === 'POST')).toEqual([]);
    expect(await screen.findByTestId('scn-msg')).toHaveTextContent('Loaded into the live run');
  });

  it('an edit that is invalid blocks save and load with the reason; a valid edit saves as a copy of the template', async () => {
    const { calls, a } = setup();
    await pick('rotor_imbalance');
    fireEvent.change(screen.getByLabelText('Fault 1 severity'), { target: { value: '2' } });
    expect(screen.getByTestId('scn-validation')).toHaveTextContent('Fault 1: severity must be above 0 and at most 1');
    expect(screen.getByTestId('scn-load')).toBeDisabled();
    expect(screen.getByTestId('scn-save')).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Fault 1 severity'), { target: { value: '0.7' } });
    expect(screen.queryByTestId('scn-validation')).toBeNull();
    expect(screen.getByTestId('scn-save')).toHaveTextContent('Save as a copy');
    fireEvent.click(screen.getByTestId('scn-save'));
    await waitFor(() => expect(calls.find((c) => c.method === 'POST' && c.path === '/simulation/scenarios')).toBeTruthy());
    const body = calls.find((c) => c.method === 'POST' && c.path === '/simulation/scenarios').body;
    expect(body).not.toHaveProperty('id');                                              // a template is never overwritten
    expect(body).toMatchObject({ template: 'rotor_imbalance', engine: 'bench_12v' });
    expect(body.faults[0]).toMatchObject({ kind: 'rotor_imbalance', severity: 0.7 });
    fireEvent.click(await screen.findByTestId('scn-load'));
    await waitFor(() => expect(a.loadScenario).toHaveBeenCalledWith('saved_9'));         // an edited scenario was saved first
  });

  it('adds, reorders and removes stages, and a sensor fault needs its sensor', async () => {
    setup();
    await pick('healthy_baseline');
    fireEvent.click(screen.getByRole('button', { name: /Add stage/ }));
    expect(screen.getByTestId('stage-1')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Stage 2 command'), { target: { value: 'SET_SPEED' } });
    fireEvent.click(screen.getByLabelText('Move stage 2 up'));
    expect(within(screen.getByTestId('stage-0')).getByLabelText('Stage 1 command')).toHaveValue('SET_SPEED');
    fireEvent.click(screen.getByLabelText('Remove stage 2'));
    expect(screen.queryByTestId('stage-1')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Add fault/ }));
    fireEvent.change(screen.getByLabelText('Fault 1 kind'), { target: { value: 'sensor_drift' } });
    expect(screen.getByTestId('scn-validation')).toHaveTextContent('needs the sensor it affects');
    fireEvent.change(screen.getByLabelText('Fault 1 sensor'), { target: { value: 'ina219' } });
    expect(screen.queryByTestId('scn-validation')).toBeNull();
  });

  it('exports a saved scenario byte for byte, an edited one from the editor, and imports a file', async () => {
    const { calls } = setup();
    await pick('mine_1');
    fireEvent.click(screen.getByTestId('scn-export'));
    await waitFor(() => expect(downloadText).toHaveBeenCalledWith('mine_1.json', '{"raw":"byte for byte"}', 'application/json'));
    fireEvent.change(screen.getByLabelText('Scenario name'), { target: { value: 'Edited' } });
    fireEvent.click(screen.getByTestId('scn-export'));
    await waitFor(() => expect(downloadJson).toHaveBeenCalled());
    expect(downloadJson.mock.calls[0][1]).toMatchObject({ name: 'Edited' });
    const file = new File([JSON.stringify(tpl('x', 'Imported'))], 'x.json', { type: 'application/json' });
    fireEvent.change(screen.getByTestId('scn-import'), { target: { files: [file] } });
    await waitFor(() => expect(calls.find((c) => c.path === '/simulation/scenarios/import')?.body).toMatchObject({ name: 'Imported' }));
    expect(await screen.findByTestId('scn-msg')).toHaveTextContent('Imported "Imported"');
    const bad = new File(['not json'], 'y.json', { type: 'application/json' });
    fireEvent.change(screen.getByTestId('scn-import'), { target: { files: [bad] } });
    expect(await screen.findByTestId('sim-error')).toHaveTextContent('not valid JSON');
  });

  it('shows the backend 422 detail field by field when a save is refused', async () => {
    setup(acts(), 'operator', { 'POST /simulation/scenarios': () => bad(422, [{ loc: ['body', 'duration_s'], msg: 'too long' }]) });
    await pick('healthy_baseline');
    fireEvent.change(screen.getByLabelText('Scenario name'), { target: { value: 'Other' } });
    fireEvent.click(screen.getByTestId('scn-save'));
    expect(await screen.findByTestId('sim-error')).toHaveTextContent('duration_s: too long');
  });

  it('a viewer can look and export but not edit, save or load', async () => {
    setup(acts(), 'viewer');
    await pick('healthy_baseline');
    expect(screen.getByTestId('scn-load')).toBeDisabled();
    expect(screen.getByTestId('scn-save')).toBeDisabled();
    expect(screen.getByTestId('scn-export')).toBeEnabled();
    expect(screen.getByLabelText('Scenario name')).toBeDisabled();
  });

  it('the motor parameters sit behind a disclosure and carry their provenance label', async () => {
    setup();
    const adv = screen.getByTestId('scn-advanced');
    expect(adv.open).toBe(false);
    adv.open = true; fireEvent(adv, new Event('toggle'));
    const table = await screen.findByTestId('param-table');
    expect(within(table).getAllByText('FITTED').length).toBeGreaterThan(0);          // the row's label (the legend repeats the word)
    expect(within(table).getByText('R_a')).toBeInTheDocument();
  });
});

describe('Live Monitor: sensors and ground truth', () => {
  const GT = { true_rpm: 1488.25, active_faults: [{ id: 'f1', kind: 'rotor_imbalance', level: 0.5, hypothesis: 'IMBALANCE' }], energies: { e_in: 120.5, e_cu: 20.25 } };

  it('shows the ground truth only in the panel titled "Ground truth (hidden from AI)", never in the measurement tiles', () => {
    const d = D({ ground_truth: GT, faults: [{ id: 'f1', kind: 'rotor_imbalance', severity: 0.5, start_s: 60, level: 0.5 }] });
    render(<><SensorTiles d={d} stale={false} /><GroundTruthPanel d={d} /></>);
    const gt = screen.getByTestId('ground-truth');
    expect(within(gt).getByRole('heading', { name: /Ground truth \(hidden from AI\)/ })).toBeInTheDocument();
    expect(within(gt).getByText(/1488\.3 rpm/)).toBeInTheDocument();
    expect(within(gt).getByTestId('gt-active-faults')).toHaveTextContent('rotor imbalance');
    expect(within(gt).getByTestId('gt-energies')).toHaveTextContent('120.500 J');
    expect(within(screen.getByTestId('sim-sensors')).queryByText(/1488/)).toBeNull();
    expect(within(screen.getByTestId('sim-sensors')).queryByText(/ground truth/i)).toBeNull();
  });

  it('says so when there is no ground truth, and does not invent one', () => {
    render(<GroundTruthPanel d={D({ ground_truth: null })} />);
    expect(screen.getByTestId('ground-truth')).toHaveTextContent('No ground truth for this run');
    expect(screen.getByTestId('ground-truth')).not.toHaveTextContent('True shaft speed');
  });

  it('each sensor shows its measurements and validity; an invalid sensor reads UNAVAILABLE, not a number', () => {
    const d = D({ last_window: { ...W, ina219_valid: false, pwm_saturated: true, sound_clipping: true } });
    render(<SensorTiles d={d} stale={false} />);
    const ina = screen.getByTestId('sensor-ina219');
    expect(within(ina).getByText('invalid')).toBeInTheDocument();
    expect(within(ina).queryByText('11.80')).toBeNull();
    expect(within(ina).getAllByText('UNAVAILABLE').length).toBeGreaterThan(0);
    expect(within(screen.getByTestId('sensor-hall')).getByText('valid')).toBeInTheDocument();
    expect(within(screen.getByTestId('sensor-hall')).getByText('49')).toBeInTheDocument();                // hall_pulses, when present
    expect(screen.getByTestId('sensor-hall')).toHaveTextContent('cannot reach the requested speed');
    expect(screen.getByTestId('sensor-inmp441')).toHaveTextContent('uncalibrated dBFS, not dB SPL');
    expect(screen.getByTestId('sensor-rc522')).toHaveTextContent('no events');
  });

  it('tolerates a window without the new sensor fields', () => {
    render(<SensorTiles d={D({ last_window: { t: 1, rpm: 100, voltage: 12, current: 1, housing: 25, vib_rms: 0.1, valid: true } })} stale={false} />);
    expect(within(screen.getByTestId('sensor-hall')).getByText('validity not reported')).toBeInTheDocument();
    expect(within(screen.getByTestId('sensor-hall')).queryByText(/Pulses/)).toBeNull();
  });

  it('LivePage fetches the newest ADXL345 window only in simulation mode, and draws it decimated', async () => {
    const calls = stubFetch({ 'GET /simulation/samples': { rate_hz: 800, x: Array.from({ length: 800 }, (_, i) => Math.sin(i / 5) * 0.2), y: Array(800).fill(0), z: Array(800).fill(1) } });
    render(<LivePage d={{ ...D(), telemetry: { samples: [{ t: 120, rpm: 1495, setpoint: 1500, housing: 31, vib_rms: 0.05, current: 1.4, voltage: 11.8, score: 0.4 }] } }} role="viewer" actions={{}} busy={false} stale={false} go={() => {}} />);
    expect(await screen.findByTestId('accel-chart')).toBeInTheDocument();
    expect(calls.find((c) => c.path === '/simulation/samples').url).toContain('sensor=adxl345&last=1');
    expect(screen.getByTestId('ground-truth')).toBeInTheDocument();
    expect(document.querySelectorAll('[data-testid="accel-chart"] polyline')).toHaveLength(3);
    const pts = document.querySelector('[data-testid="accel-chart"] polyline').getAttribute('points').split(' ').length;
    expect(pts).toBeLessThanOrEqual(600);                                                            // 800 samples drawn as at most 2 x 300 points
  });

  it('when the samples route fails, the card says so and the page keeps working', async () => {
    stubFetch({});
    render(<LivePage d={D()} role="viewer" actions={{}} busy={false} stale={false} go={() => {}} />);
    expect(await screen.findByTestId('accel-unavailable')).toBeInTheDocument();
    expect(screen.getByTestId('sim-sensors')).toBeInTheDocument();
  });
});

describe('Digital Twin from simulated state', () => {
  it('highlights the part of each active ground-truth fault, and a sensor fault follows its sensor', () => {
    const st = STATUS({ ground_truth: { active_faults: [{ id: 'a', kind: 'bearing_degradation', level: 0.4 }, { id: 'b', kind: 'sensor_drift', level: 0.3 }, { id: 'c', kind: 'cooling_degradation', level: 0 }] },
      faults: [{ id: 'b', kind: 'sensor_drift', sensor: 'ina219', severity: 0.3, start_s: 10 }] });
    const m = simTwin({ status: st, telemetry: { samples: [] }, log: [] }, { running: true });
    expect(m.alerts.map((x) => x.part).sort()).toEqual(['ina', 'shaft']);   // level 0 is not active
    expect(m.alerts.every((x) => x.kind === 'truth')).toBe(true);
    expect(m.clock.label).toBe('advancing at 5x');
    expect(faultPart({ kind: 'packet_loss' })).toMatchObject({ part: 'controller' });
    expect(faultPart({ kind: 'supply_fluctuation' })).toMatchObject({ part: 'psu' });
    expect(faultPart({ kind: 'nope' })).toBeNull();
  });

  it('speed comes from the measured window, not from ground truth', () => {
    const m = simTwin({ status: STATUS({ ground_truth: { true_rpm: 777, active_faults: [] } }), telemetry: { samples: [] }, log: [] }, { running: true });
    expect(m.motion.rpm).toBe(1495);
  });
});

describe('Engineering Lab', () => {
  const JOBS = [
    { id: 'j1', kind: 'sweep', status: 'RUNNING', progress: 0.4, message: 'point 2 of 5' },
    { id: 'j2', kind: 'evaluation', status: 'DONE', progress: 1, result: { metrics: { precision: 0.91, recall: 0.8, f1: 0.85 }, n_per_class: { healthy: 40, rotor_imbalance: 12 },
      confusion_matrix: { labels: ['healthy', 'rotor_imbalance'], matrix: [[38, 2], [3, 9]] }, note: 'ok' } },
  ];
  const setup = (role = 'operator', jobs = JOBS, strict = false) => {
    const calls = stubFetch({
      'GET /simulation/engine': { parameters: [{ name: 'J', value: 0.0004, unit: 'kg m2', provenance: 'ASSUMED' }, { name: 'R_a', value: 0.65, unit: 'ohm', provenance: 'FITTED' }], equations: [{ name: 'Electrical', text: 'L di/dt = V_term - R_a i - K_e w' }], calibrated_to_physical_rig: false },
      'GET /simulation/scenarios': { templates: [{ id: 'healthy_baseline', name: 'Healthy baseline' }, { id: 'rotor_imbalance', name: 'Rotor imbalance' }], saved: [] },
      'GET /simulation/jobs': jobs, 'GET /simulation/datasets': [{ id: 'ds1', name: 'First set', rows: 1200, created: '2026-12-20' }],
      'POST /simulation/jobs': ok({ job_id: 'j9' }), 'POST /simulation/jobs/j1/cancel': ok({ ok: true }),
      'GET /simulation/datasets/ds1/export': () => ({ ok: true, status: 200, blob: async () => new Blob(['a,b']), json: async () => ({}) }),
    });
    render(strict ? <React.StrictMode><EngineeringLab role={role} /></React.StrictMode> : <EngineeringLab role={role} />);
    return calls;
  };

  it('shows the equations and the parameter table with provenance labels', async () => {
    setup();
    const phys = await screen.findByTestId('lab-physics');
    expect((await within(phys).findAllByText('ASSUMED')).length).toBeGreaterThan(0);
    expect(within(phys).getAllByText('FITTED').length).toBeGreaterThan(0);
    expect(within(phys).getByTestId('lab-equations')).toHaveTextContent('L di/dt = V_term - R_a i - K_e w');
    expect(phys).toHaveTextContent('No value is a manufacturer specification');
  });

  // The dev build runs under React.StrictMode (src/main.jsx), which mounts, unmounts and mounts again: the Lab once dropped every response then
  // (a mounted-flag set false by the first cleanup and never set back), so the browser showed no scenarios and no jobs while every test passed.
  it('under React.StrictMode the Lab still shows the scenarios and jobs it fetched', async () => {
    setup('operator', JOBS, true);
    await screen.findByTestId('job-j1');
    await waitFor(() => expect(within(screen.getByLabelText('Sweep scenario')).getAllByRole('option').length).toBe(3));
  });

  it('lists jobs with a progress bar and Cancel, and cancel posts to the job', async () => {
    const calls = setup();
    const j1 = await screen.findByTestId('job-j1');
    expect(within(j1).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '40');
    fireEvent.click(within(j1).getByRole('button', { name: /Cancel job j1/ }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.path === '/simulation/jobs/j1/cancel')).toBe(true));
    expect(within(screen.getByTestId('job-j2')).queryByRole('button', { name: /Cancel/ })).toBeNull();     // a finished job cannot be cancelled
  });

  // The specs are the backend's own shapes (integration with the real backend): run_sweep in simulation/experiments.py, DatasetSpec in
  // simulation/datasets.py and run_evaluation in analysis/sim_evaluation.py. The first version of this test pinned shapes guessed before
  // those modules existed ({scenario_id, start, stop, steps} and {scenario_ids}); the backend never accepted them.
  it('starts a sweep, a dataset and an evaluation with the backend spec shapes', async () => {
    const calls = setup();
    await screen.findByTestId('job-j1');
    await waitFor(() => expect(within(screen.getByLabelText('Sweep scenario')).getAllByRole('option').length).toBeGreaterThan(1));
    fireEvent.change(screen.getByLabelText('Sweep scenario'), { target: { value: 'healthy_baseline' } });
    fireEvent.click(screen.getByTestId('job-start'));
    const posts = () => calls.filter((c) => c.method === 'POST' && c.path === '/simulation/jobs');
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(posts()[0].body).toEqual({ kind: 'sweep', spec: { base: 'healthy_baseline', parameter: 'initial.load_torque_nm', values: [0, 0.01, 0.02, 0.03], seeds: [1, 2], duration_s: 120 } });
    fireEvent.change(screen.getByLabelText('Job kind'), { target: { value: 'dataset' } });
    fireEvent.change(screen.getByLabelText('Number of experiments'), { target: { value: '40' } });
    fireEvent.click(screen.getByTestId('job-start'));
    await waitFor(() => expect(posts()).toHaveLength(2));
    expect(posts()[1].body).toEqual({ kind: 'dataset', spec: { n_experiments: 40, duration_s: 120, base_seed: 1 } });
    fireEvent.change(screen.getByLabelText('Job kind'), { target: { value: 'evaluation' } });
    fireEvent.click(screen.getByTestId('job-start'));
    await waitFor(() => expect(posts()).toHaveLength(3));
    expect(posts()[2].body).toEqual({ kind: 'evaluation', spec: { dataset: { n_experiments: 40, duration_s: 120, base_seed: 1 }, mode: 'both' } });
    fireEvent.change(screen.getByLabelText('Evaluation dataset'), { target: { value: 'ds1' } });
    fireEvent.change(screen.getByLabelText('Evaluation mode'), { target: { value: 'engine_fitted' } });
    fireEvent.click(screen.getByTestId('job-start'));
    await waitFor(() => expect(posts()).toHaveLength(4));
    expect(posts()[3].body).toEqual({ kind: 'evaluation', spec: { dataset_id: 'ds1', mode: 'engine_fitted' } });
  });

  it('the spec can be edited as JSON, and invalid JSON blocks the start', async () => {
    const calls = setup();
    await screen.findByTestId('job-j1');
    fireEvent.change(screen.getByLabelText('Job kind'), { target: { value: 'dataset' } });
    fireEvent.change(screen.getByLabelText('Job spec JSON'), { target: { value: '{"n_experiments":12,"fault_classes":["rotor_imbalance"]}' } });
    fireEvent.click(screen.getByTestId('job-start'));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.path === '/simulation/jobs')).toBe(true));
    expect(calls.find((c) => c.method === 'POST' && c.path === '/simulation/jobs').body.spec).toEqual({ n_experiments: 12, fault_classes: ['rotor_imbalance'] });
    fireEvent.change(screen.getByLabelText('Job spec JSON'), { target: { value: '{oops' } });
    expect(screen.getByTestId('job-start')).toBeDisabled();
  });

  it('renders the backend evaluation schema per mode with the computed numbers, and not computed only where a value is absent', () => {
    const mode = {
      n_experiments_by_class: { healthy: 5, rotor_imbalance: 5 },
      window_level: { precision: 0.547, recall: 0.653, f1: 0.595, fpr: 0.313, fnr: 0.347, scored_windows: 8466 },
      event_level: { events: 35, detected: 16, event_recall: 0.457, false_alarm_episodes_per_healthy_hour: 4.1 },
      detection_latency_s: { n: 16, median: 7 },
      classification: { confusion: { truth: ['imbalance'], columns: ['imbalance', 'abstain', 'not_decided', 'missed'], matrix: [[5, 0, 0, 0]] },
        accuracy_when_confident: 1.0, confident_decisions: 11, abstention_rate: 0.1 },
      forecast: { forecaster: 'InterventionPredictor', groups: { all: { housing: { model: { mae: 0.68, rmse: 0.9, coverage: 0.73 }, persistence: { mae: 1.53 } } } } },
      recovery: { eligible_runs: 7, returned_to_normal: 2, fraction_returned: 2 / 7 },
    };
    render(<ResultView result={{ label: 'SIMULATION PERFORMANCE — not physical validation', dataset_id: 'simds_x', results: { engine_fitted: mode, as_deployed: { window_level: {} } } }} />);
    const fitted = screen.getByTestId('eval-mode-engine_fitted');
    expect(within(fitted).getByTestId('metric-precision')).toHaveTextContent('0.547');
    expect(within(fitted).getByTestId('metric-latency')).toHaveTextContent('7.0 s (n=16)');
    expect(within(fitted).getByTestId('metric-rec')).toHaveTextContent('2 of 7');
    expect(within(fitted).getByTestId('eval-confusion')).toHaveTextContent('abstain');
    expect(fitted).toHaveTextContent('0.680');
    const deployed = screen.getByTestId('eval-mode-as_deployed');
    expect(within(deployed).getByTestId('metric-f1')).toHaveTextContent('not computed');
    expect(screen.getByTestId('not-physical')).toHaveTextContent('not physical validation');
  });

  // A real result: the Lab form's default evaluation body run through SimulationService.submit_job on 20 Dec 2026 (24 experiments x 120 s,
  // both modes; SIMULATED). Every value the backend computed must be shown; "not computed" only where the backend sent null.
  it('renders a real backend evaluation result without hiding any computed value', () => {
    render(<ResultView result={EVAL_RESULT} />);
    for (const [mode, r] of Object.entries(EVAL_RESULT.results)) {
      const box = screen.getByTestId(`eval-mode-${mode}`);
      const paths = { precision: r.window_level.precision, f1: r.window_level.f1, fpr: r.window_level.fpr, fnr: r.window_level.fnr,
        latency: r.detection_latency_s.median, rec: r.recovery.fraction_returned };
      for (const [id, v] of Object.entries(paths)) {
        const cellText = within(box).getByTestId(`metric-${id}`).textContent;
        if (v === null || v === undefined) expect(cellText).toContain('not computed');
        else expect(cellText).not.toContain('not computed');
      }
      expect(within(box).getByTestId('eval-n').tagName).toBe('UL');
      const sig = Object.entries(r.forecast.groups.all).filter(([, v]) => v && typeof v === 'object' && v.model);
      expect(sig.length).toBeGreaterThan(0);
      for (const [k, v] of sig) if (v.model.mae !== null) expect(box.textContent).toContain(Number(v.model.mae).toFixed(3));
    }
  });

  it('renders a sweep result as a table of steady-state means over seeds', () => {
    render(<ResultView result={{ schema: 'torqva.sim.sweep/1', parameter: 'initial.load_torque_nm', seeds: [1, 2], metrics: ['rpm', 'current_a'],
      results: [{ value: 0, metrics: { rpm: { mean: 1500, std: 2, n: 2 }, current_a: { mean: 0.8, std: 0.01, n: 2 } } }, { value: 0.02, metrics: { rpm: { mean: null, std: null, n: 0 }, current_a: { mean: 1.1, std: 0, n: 2 } } }] }} />);
    const t = screen.getByTestId('sweep-table');
    expect(t).toHaveTextContent('1500.000 ± 2.000');
    expect(t).toHaveTextContent('not computed');
  });

  it('exports a dataset as CSV, JSON or ZIP through the authenticated blob route', async () => {
    const calls = setup();
    fireEvent.click(await screen.findByRole('button', { name: 'Export ds1 as ZIP' }));
    await waitFor(() => expect(downloadBlob).toHaveBeenCalledWith('ds1.zip', expect.anything()));
    expect(calls.find((c) => c.path === '/simulation/datasets/ds1/export').url).toContain('format=zip');
  });

  it('a viewer sees jobs and datasets but cannot start or cancel', async () => {
    setup('viewer');
    const j1 = await screen.findByTestId('job-j1');
    expect(within(j1).getByRole('button', { name: /Cancel job j1/ })).toBeDisabled();
    expect(screen.getByTestId('job-start')).toBeDisabled();
  });

  it('a 403 on cancel is explained as a role problem', async () => {
    stubFetch({ 'GET /simulation/scenarios': { templates: [], saved: [] }, 'GET /simulation/engine': {}, 'GET /simulation/jobs': JOBS, 'GET /simulation/datasets': [], 'POST /simulation/jobs/j1/cancel': () => bad(403, 'operator role required') });
    render(<EngineeringLab role="operator" />);
    fireEvent.click(within(await screen.findByTestId('job-j1')).getByRole('button', { name: /Cancel job j1/ }));
    expect(await screen.findByTestId('sim-error')).toHaveTextContent('needs the operator role');
  });

  it('labels the evaluation as simulation performance, shows n per class, and prints "not computed" for what is missing', async () => {
    setup();
    fireEvent.click(await screen.findByRole('button', { name: 'Show result' }));
    const jobs = screen.getByTestId('job-j2');
    const res = within(jobs).getByTestId('job-result');
    expect(within(res).getByTestId('not-physical')).toHaveTextContent(NOT_PHYSICAL);
    expect(within(res).getByTestId('metric-precision')).toHaveTextContent('0.910');
    expect(within(res).getByTestId('metric-f1')).toHaveTextContent('0.850');
    for (const k of ['fpr', 'fnr', 'latency', 'mae', 'rmse', 'cov', 'rec']) expect(within(res).getByTestId(`metric-${k}`)).toHaveTextContent('not computed');
    expect(within(res).getByTestId('eval-n')).toHaveTextContent('healthy: 40');
    expect(within(res).getByTestId('eval-n')).toHaveTextContent('rotor imbalance: 12');
    expect(within(res).getByTestId('eval-confusion')).toHaveTextContent('38');
    expect(screen.getByTestId('lab-eval-results')).toHaveTextContent(NOT_PHYSICAL);
  });

  it('a result of an unknown shape degrades to "not computed" and key/value text, never to made-up numbers', () => {
    render(<ResultView result={{ weird: 'shape', count: 3 }} />);
    expect(screen.getByTestId('metric-precision')).toHaveTextContent('not computed');
    expect(screen.getByTestId('eval-n')).toHaveTextContent('not reported');
    expect(screen.getByTestId('eval-confusion')).toHaveTextContent('not computed');
    expect(screen.getByText('weird')).toBeInTheDocument();
    expect(metricRows({ f1_score: 0.5 }).find((m) => m.key === 'f1').value).toBe(0.5);
    expect(jobOf({ job_id: 'q', state: 'running', progress: 40 })).toMatchObject({ id: 'q', status: 'RUNNING', running: true, progress: 0.4 });
  });
});

describe('ramp bounds follow the engine', () => {
  it('defaults the ramp to the firmware value and accepts the backend range, refusing values outside it', async () => {
    const m = await import('../pages/simulation/engineModel.js');
    expect(m.blankScenario().initial.ramp_pct_per_s).toBe(300);                  // firmware/src/main.cpp: lim.ramp_pct_per_s = 300
    expect(m.PROVENANCE.FIRMWARE_DERIVED).toBeTruthy();
    const ok = m.blankScenario(); ok.initial.ramp_pct_per_s = 300;
    ok.stages = [{ at_s: 0, command: 'SET_RAMP', ramp_up: 300, ramp_down: 300 }];
    expect(m.validateScenario(ok).map((x) => x.path).filter((k) => /ramp/.test(k))).toEqual([]);
    const bad = m.blankScenario(); bad.initial.ramp_pct_per_s = 2000;
    bad.stages = [{ at_s: 0, command: 'SET_RAMP', ramp_up: 0, ramp_down: 300 }];
    const keys = m.validateScenario(bad).map((x) => x.path);
    expect(keys.some((k) => /ramp_pct_per_s/.test(k))).toBe(true);
    expect(keys.some((k) => /ramp_up/.test(k))).toBe(true);
  });
});

describe('the Lab ramp constants are copies of one source', () => {
  // engineModel.js cannot import Python or C++; this test is the parity check that keeps its copies equal to the firmware value
  // (firmware/src/main.cpp, the motor build) and to the backend's validated range (backend/torqva/simulation/experiments.py RAMP_RANGE).
  const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8');
  it('matches main.cpp, sim.FIRMWARE_RAMP_PCT_PER_S and experiments.RAMP_RANGE', async () => {
    const m = await import('../pages/simulation/engineModel.js');
    const fw = Number(read('../../../firmware/src/main.cpp').match(/lim\.ramp_pct_per_s\s*=\s*([\d.]+)f/)[1]);
    const sim = Number(read('../../../backend/torqva/simulation/sim.py').match(/^FIRMWARE_RAMP_PCT_PER_S\s*=\s*([\d.]+)/m)[1]);
    const [lo, hi] = read('../../../backend/torqva/simulation/experiments.py').match(/^RAMP_RANGE\s*=\s*\(([\d.]+),\s*([\d.]+)\)/m).slice(1).map(Number);
    expect(m.FIRMWARE_RAMP_PCT_PER_S).toBe(fw);
    expect(m.FIRMWARE_RAMP_PCT_PER_S).toBe(sim);
    const at = (v) => { const sc = m.blankScenario(); sc.initial.ramp_pct_per_s = v; return m.validateScenario(sc).some((x) => x.path === 'initial.ramp_pct_per_s'); };
    expect([at(lo), at(hi), at(lo / 2), at(hi * 1.01)]).toEqual([false, false, true, true]);
  });
});
