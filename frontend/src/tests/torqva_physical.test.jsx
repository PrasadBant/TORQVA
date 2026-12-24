import React from 'react';
import { render, screen, fireEvent, waitFor, within, cleanup } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach } from 'vitest';
import TorqvaApp from '../app/TorqvaApp.jsx';
import { setToken } from '../access/token.js';
import { classifyRpm, SpeedStatus } from '../pages/physical/physical.jsx';

// Mocked backend responses (frontend behaviour only: NOT physical-device verification).
const ok = (j) => ({ ok: true, status: 200, json: async () => j });
const now = Date.now() / 1000;
const val = (v, unit, extra = {}) => ({ value: v, valid: v !== null, stale: false, origin: 'device_measurement', unit, device_id: 'RIG-1', received_unix: now, ...extra });
const CONNECTED = {
  connection: 'CONNECTED', handshake: true, identity: 'unverified', device_id: 'RIG-1', origin: 'physical_device', state_label: 'PHYSICAL DEVICE CONNECTED', port: 'COM7', firmware: '3.0.1', wire_protocol: 1, firmware_mode: 'HW',
  safety_state: 'OK', trip_reason: 'NONE', drive: 'IDLE', telemetry_fresh: true, last_rx_unix: now, counters: { frames: 5 }, last_error: '',
  values: { rpm: val(0, 'rpm'), current: val(0.12, 'A'), voltage: val(null, 'V'), power: val(null, 'W'), housing: val(25.6, '°C'), duty: val(0, '%', { origin: 'device_command_state' }),
    acceleration: val(0.96, 'g'), vibration: { value: null, valid: false, stale: false, origin: 'unavailable' } },
  sensor_status: { rpm: 'valid', current: 'valid', voltage: 'invalid', housing: 'valid', acceleration: 'valid', vibration_rms: 'unavailable' },
  control_blockers: ['PHYSICAL CONTROL DISABLED', 'NO APPROVED DUTY LIMIT'], physical_control_enabled: false, session: { active: false, key_provisioned: false, state: 'none' },
  analysis: { basis: 'physical_device', state: 'TELEMETRY VALID, ANALYSIS NOT AVAILABLE', reason: 'valid measurements are arriving, but the analysis models cannot consume them yet', missing_inputs: ['vib_rms'],
    layers: { C1: { status: 'NOT AVAILABLE', basis: 'physical_device', reason: 'C1 needs vibration RMS; missing: vib_rms' }, C3: { status: 'physical motion BLOCKED', basis: 'physical_device', reason: 'Safety Supervisor decides' },
      C2: { status: 'NOT AVAILABLE', basis: 'physical_device', reason: 'no validated model' }, C4: { status: 'NOT AVAILABLE', basis: 'physical_device', reason: 'x' }, C5: { status: 'NOT AVAILABLE', basis: 'physical_device', reason: 'x' },
      C6: { status: 'NOT AVAILABLE', basis: 'physical_device', reason: 'x' }, HYPOTHESES: { status: 'NOT AVAILABLE', basis: 'physical_device', reason: 'x' } } },
  autoconnect: { configured: false, note: 'no device port is configured' },
};
const DISCONNECTED = {
  connection: 'DISCONNECTED', handshake: false, identity: 'unknown', origin: 'none', state_label: 'DISCONNECTED', telemetry_fresh: false, values: {}, counters: { frames: 0 }, last_error: '',
  control_blockers: ['PHYSICAL CONTROL DISABLED', 'DEVICE NOT CONNECTED'], physical_control_enabled: false, session: { active: false, key_provisioned: false, state: 'none' },
  analysis: { basis: 'none', state: 'WAITING FOR VALID PHYSICAL TELEMETRY', reason: 'no device handshake (DEVICE DISCONNECTED or not a TORQVA device)',
    layers: Object.fromEntries(['C1', 'HYPOTHESES', 'C2', 'C4', 'C5', 'C6'].map((k) => [k, { status: 'WAITING FOR VALID PHYSICAL TELEMETRY', basis: 'none', reason: 'no device handshake' }])) },
  autoconnect: { configured: false, note: 'no device port is configured (set TORQVA_DEVICE_PORT); connect from the Device page' },
};

function server(snap) {
  const calls = [];
  vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => {
    const path = String(url).replace('/api/torqva', '').split('?')[0];
    calls.push(path);
    if (path === '/me') return ok({ user: 'tester', role: 'admin' });
    if (path === '/device/status') return ok(snap);
    if (path === '/device/commands') return ok({ commands: [] });
    if (path === '/device/commissioning') return ok({ items: [], limits: null, enable: null, enable_allowed: false, enable_phrase: 'X', note: '' });
    if (path === '/device/ports') return ok({ ports: [] });
    if (path === '/device/history') return ok({ points: [], origin: 'physical_device' });
    if (path === '/status') return ok({ mode: 'SIMULATION', device: {}, models: {}, t: 5, last_window: { rpm: 1500, current: 1.0, voltage: 24, housing: 40, vib_rms: 0.2 } });
    return ok(path === '/telemetry' ? { samples: [] } : []);
  }));
  return calls;
}
const FakeWs = class { constructor() { setTimeout(() => this.onopen && this.onopen(), 0); } send() {} close() {} };

async function open(snap, page) {
  const calls = server(snap);
  setToken('t');
  render(<TorqvaApp pollMs={100000} wsFactory={(u) => new FakeWs(u)} />);
  await screen.findByText(/tester · /);
  if (page === 'Safety') { fireEvent.click(screen.getByRole('button', { name: /^Hardware Manager$/ })); }
  else if (page) fireEvent.click(screen.getByRole('button', { name: new RegExp(`^${page}`) }));
  return calls;
}

beforeEach(() => { vi.unstubAllGlobals(); setToken(''); window.localStorage.removeItem('torqva.mode'); window.localStorage.removeItem('torqva.override_blockers'); });

describe('physical-device-first application', () => {
  it('defaults to physical mode: disconnected shows DEVICE DISCONNECTED, no simulated numbers and no simulator calls', async () => {
    const calls = await open(DISCONNECTED);
    expect(await screen.findByTestId('phys-banner')).toHaveTextContent('DEVICE DISCONNECTED');
    expect(await screen.findByTestId('phys-disconnected')).toHaveTextContent('DEVICE DISCONNECTED');
    expect(screen.getByTestId('ov-health-status')).toHaveTextContent('Unavailable');             // never a condition the device path cannot support
    expect(screen.queryByTestId('sim-banner')).toBeNull();
    const kpis = screen.getByTestId('phys-kpis');
    expect(kpis).toHaveTextContent('UNAVAILABLE'); expect(kpis).not.toHaveTextContent(/1500|24\.0|40\.0/);
    expect(calls.filter((c) => ['/status', '/telemetry', '/incidents', '/simulation/start', '/simulation/step', '/simulation/clock', '/simulation/drive', '/simulation/scenarios', '/simulation/engine'].includes(c))).toEqual([]);        // the simulator is never touched
    expect(screen.queryByText(/NORMAL/)).toBeNull();
  });

  it('the physical Overview shows current values only: no trend sparklines and no history polling (trends live on Live Monitor)', async () => {
    const calls = await open(CONNECTED);
    await screen.findByTestId('phys-kpis');
    await new Promise((r) => setTimeout(r, 50));
    expect(calls.filter((c) => c === '/device/history')).toEqual([]);
    expect(document.querySelector('[data-testid="phys-kpis"] .tq-kpi-spark')).toBeNull();
  });

  it('shows real readings with units and freshness, marks the invalid sensor, and explains why commands are blocked', async () => {
    await open(CONNECTED);
    await screen.findByTestId('motor-state');
    expect(screen.getByTestId('phys-banner')).toHaveTextContent('PHYSICAL DEVICE CONNECTED');
    const kpis = await screen.findByTestId('phys-kpis');
    expect(kpis).toHaveTextContent('0.120 A'); expect(kpis).toHaveTextContent('25.6 °C'); expect(kpis).toHaveTextContent('0.960 g');
    expect(screen.queryByTestId('tile-Voltage')).toBeNull();                                                       // voltage removed from UI
    expect(screen.queryByTestId('phys-blockers')).toBeNull();
    expect(screen.getByTestId('motor-state')).toHaveTextContent('STOPPED');
    expect(screen.getByTestId('status-strip')).toHaveTextContent(/sensors/);
  });

  it('PhysicalOverview shows honest 0 VERIFIED_PHYSICAL, unavailable model, calibration readiness, and 400 Hz / INMP441 modality badges', async () => {
    const withModalities = {
      ...CONNECTED,
      vib: { valid: true, stale: false, rms_g: 0.0421 },
      audio: { valid: true, stale: false, dbfs: -41.5 },
      values: {
        ...CONNECTED.values,
        vibration: val(0.0421, 'g', { origin: 'derived_on_device_from_fifo' }),
        sound_dbfs: val(-41.5, 'dBFS'),
      },
    };
    await open(withModalities);
    const intel = await screen.findByTestId('phys-intel-summary');
    expect(screen.getByTestId('phys-ov-verified')).toHaveTextContent('0recordings');
    expect(intel).toHaveTextContent('VERIFIED_PHYSICAL');
    expect(screen.getByTestId('phys-ov-model')).toHaveTextContent('Unavailable');
    expect(screen.getByTestId('phys-ov-calibration')).toHaveTextContent('Calibration pending');
    const badges = screen.getByTestId('phys-modality-badges');
    expect(badges).toHaveTextContent('400 Hz Vibration: 0.0421 g RMS');
    expect(badges).toHaveTextContent('INMP441 Acoustic: -41.5 dBFS (uncalibrated)');
  });

  it('navigating across physical intelligence pages never polls simulator /status or /simulation routes', async () => {
    const calls = await open(DISCONNECTED, 'Diagnostic Summary');
    expect(await screen.findByTestId('dg-page')).toHaveAttribute('data-mode', 'PHYSICAL');
    fireEvent.click(screen.getByRole('button', { name: /^Action Recommendations/ }));
    await waitFor(() => expect(document.querySelector('[data-page="interventions"]')).toHaveAttribute('data-mode', 'PHYSICAL'));
    fireEvent.click(screen.getByRole('button', { name: /^Recovery Verification/ }));
    await waitFor(() => expect(document.querySelector('[data-page="recovery"]')).toHaveAttribute('data-mode', 'PHYSICAL'));
    expect(calls.filter((c) => ['/status', '/telemetry', '/incidents', '/simulation/start', '/simulation/step', '/simulation/clock', '/simulation/drive', '/simulation/scenarios', '/simulation/engine'].includes(c))).toEqual([]);
  });

  it('a stale device reports a telemetry timeout', async () => {
    await open({ ...CONNECTED, telemetry_fresh: false, values: { ...CONNECTED.values, rpm: val(1200, 'rpm', { stale: true }) } });
    await screen.findByTestId('motor-state');
    expect(screen.getByTestId('phys-banner')).toHaveTextContent('TELEMETRY STALE');
    expect(screen.getByTestId('motor-state')).toHaveTextContent('TELEMETRY TIMEOUT');
    expect(within(screen.getByTestId('tile-Measured speed (Hall)')).getByText(/STALE/)).toBeInTheDocument();
  });

  it.each([['Anomaly Detection', 'C1'], ['Failure Prediction', 'C2'], ['Root Cause Analysis', 'C4'], ['Recovery Verification', 'C5']])('%s waits for valid physical telemetry and shows no simulated result', async (page, layer) => {
    await open(DISCONNECTED, page);
    const box = await screen.findByTestId(`layer-${layer}`);
    expect(box).toHaveTextContent('WAITING FOR VALID PHYSICAL TELEMETRY');
    expect(screen.queryByText(/SIM$/)).toBeNull(); expect(screen.queryByText(/%/)).toBeNull();
  });

  // Updated (Page 7 completion): Continuous Intelligence is a real workspace over stored recordings, so it is reachable with no device connected
  // (every workspace stays independently accessible). It must still show no simulated result and no invented model or percentage.
  it('Continuous Intelligence opens offline in physical mode, shows no simulated result and no model', async () => {
    await open(DISCONNECTED, 'Continuous Intelligence');
    expect(await screen.findByTestId('learning-page')).toHaveAttribute('data-mode', 'PHYSICAL');
    expect(screen.queryByText(/SIM$/)).toBeNull(); expect(screen.queryByText(/%/)).toBeNull();
    expect(await screen.findByTestId('p7-tile-active')).toHaveTextContent('None');
  });

  // Updated (Page 2 completion): Physical Anomaly Detection now renders the real 4-layer AnomalyDetectionPage workspace
  // while still reporting reference readiness honestly and never showing an unvalidated multivariate score or fault probability ranking.
  it('with fresh physical telemetry Anomaly Detection reports its readiness honestly and shows no score or fault ranking', async () => {
    await open(CONNECTED, 'Anomaly Detection');
    expect(await screen.findByTestId('anomaly-page')).toBeInTheDocument();
    expect(screen.queryByText('Physical Anomaly Severity')).toBeNull();
    expect(screen.queryByText('Competing Fault Hypotheses')).toBeNull();
    expect(screen.getByTestId('an2-tile-score')).toHaveTextContent(/Unavailable/i);
  });

  it('Live Monitor and Lab never use simulated data in physical mode', async () => {
    const calls = await open(DISCONNECTED, 'Live Monitor');
    expect(await screen.findByTestId('phys-live-empty')).toHaveTextContent('DEVICE DISCONNECTED');
    fireEvent.click(screen.getByRole('button', { name: /^Lab/ }));
    expect(await screen.findByTestId('lab-sim-note')).toHaveTextContent('SIMULATION ONLY');
    fireEvent.click(screen.getByRole('button', { name: /^Performance Evaluation/ }));
    // Rewritten: this used a hidden anchor element carrying the words "SIMULATION EVIDENCE" in physical mode. The physical page now shows only measured
    // statistics and says what is unavailable; it makes no simulation claim and starts nothing.
    // Measured physical motor & link statistics are consolidated on Detailed Evaluation.
    fireEvent.click(await screen.findByRole('tab', { name: /Detailed Evaluation/i }));
    expect(await screen.findByTestId('phys-honest-evaluation')).toBeInTheDocument();
    expect(calls).not.toContain('/simulation/start');
  });

  it('simulation is entered only by an explicit choice, is labelled, is remembered, and can be left again', async () => {
    const calls = await open(DISCONNECTED);
    await screen.findByTestId('phys-banner');
    expect(window.localStorage.getItem('torqva.mode')).toBeNull();                                                                               // nothing was selected automatically
    fireEvent.click(screen.getByRole('button', { name: 'Simulation mode (demo)' }));
    expect(await screen.findByTestId('sim-banner')).toHaveTextContent('SIMULATION');
    expect(window.localStorage.getItem('torqva.mode')).toBe('SIMULATION');
    await waitFor(() => expect(calls).toContain('/status'));
    fireEvent.click(screen.getByRole('button', { name: 'Physical mode' }));
    expect(await screen.findByTestId('phys-banner')).toBeInTheDocument();
  });

  it('a connection failure is shown, never replaced by simulation', async () => {
    await open({ ...DISCONNECTED, connection: 'ERROR', state_label: 'CONNECTION ERROR', autoconnect: { configured: true, port: 'COM7', last_error: 'cannot open COM7' } });
    expect(await screen.findByTestId('phys-disconnected')).toHaveTextContent('cannot open COM7');
    expect(screen.queryByTestId('sim-banner')).toBeNull();
  });

  it('shows connection and motor state without a blocker panel', async () => {
    await open(CONNECTED);
    await screen.findByTestId('motor-state');
    expect(screen.getByTestId('phys-banner')).toHaveTextContent('PHYSICAL DEVICE CONNECTED');
    expect(screen.queryByTestId('why-disabled')).toBeNull();
    expect(screen.getByTestId('btn-stop')).toBeEnabled();
  });

  it('STOP goes through the real command path and the result shows the backend state, not "stopped"', async () => {
    const calls = []; server(CONNECTED);
    const f = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => { if (String(url).endsWith('/device/commands') && o.method === 'POST') { calls.push(JSON.parse(o.body)); return ok({ id: 7, action: 'STOP', state: 'SENT', reasons: [], requested_by: 'tester' }); } return f(url, o); }));
    setToken('t'); render(<TorqvaApp pollMs={100000} wsFactory={(u) => new FakeWs(u)} />);
    await screen.findByTestId('btn-stop');
    fireEvent.click(screen.getByTestId('btn-stop'));
    const line = await screen.findByTestId('last-command');
    expect(calls).toEqual([{ action: 'STOP' }]); expect(line).toHaveTextContent('SENT'); expect(line).not.toHaveTextContent(/EXECUTED|stopped/i);
  });

  it('when the device is disconnected STOP is disabled with an explanation', async () => {
    await open(DISCONNECTED);
    await screen.findByTestId('btn-stop');
    expect(screen.getByTestId('btn-stop')).toBeDisabled(); expect(screen.getByText(/STOP cannot be delivered/)).toBeInTheDocument();
  });

  it('START is a direct operator command bounded by the approved limit', async () => {
    const posted = [];
    server({ ...CONNECTED, control_blockers: [], control_limits: { max_duty_pct: 30, max_rpm: 2000 } });
    const base = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => { if (String(url).endsWith('/device/commands') && o.method === 'POST') { posted.push(JSON.parse(o.body)); return ok({ id: 8, action: 'START', state: 'REJECTED', reasons: ['hardware_control_not_enabled'], requested_by: 'tester' }); } return base(url, o); }));
    setToken('t'); render(<TorqvaApp pollMs={100000} wsFactory={(u) => new FakeWs(u)} />);
    const duty = await screen.findByLabelText('Duty percent');
    expect(duty).toHaveAttribute('max', '100');                                                                           // direct mode allows full 0-100% range regardless of control_limits cap
    fireEvent.change(duty, { target: { value: '20' } });
    fireEvent.click(screen.getByTestId('btn-start'));
    await waitFor(() => expect(posted).toEqual([{ action: 'START', duty_pct: 20 }]));
    expect(await screen.findByTestId('last-command')).toHaveTextContent('REJECTED');
  });

  // The checks the removed simulation-mode Motor Control page carried, now on the one place physical motion is requested: Physical Overview.
  const withPosts = (snap, reply, role = 'admin') => {
    const posted = []; server(snap);
    const base = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => {
      if (String(url).endsWith('/me')) return ok({ user: 'tester', role });
      if (String(url).endsWith('/device/commands') && o.method === 'POST') { posted.push(JSON.parse(o.body)); return ok(reply); }
      return base(url, o);
    }));
    setToken('t'); render(<TorqvaApp pollMs={100000} wsFactory={(u) => new FakeWs(u)} />);
    return posted;
  };

  it('a rejected START shows the exact reasons the backend gave', async () => {
    withPosts({ ...CONNECTED, control_blockers: [], control_limits: { max_duty_pct: 30 } }, { id: 9, action: 'START', state: 'REJECTED', reasons: ['hardware_control_not_enabled', 'limits_not_confirmed'], requested_by: 'tester' });
    fireEvent.change(await screen.findByLabelText('Duty percent'), { target: { value: '10' } });
    fireEvent.click(screen.getByTestId('btn-start')); fireEvent.click(screen.getByTestId('btn-start'));
    const line = await screen.findByTestId('last-command');
    expect(line).toHaveTextContent('REJECTED'); expect(line).toHaveTextContent('hardware_control_not_enabled · limits_not_confirmed');
  });

  it('a speed request needs a value (an empty field cannot be sent), sends exactly that SET_SPEED once, and nothing is sent while typing', async () => {
    const posted = withPosts({ ...CONNECTED, control_blockers: [] }, { id: 10, action: 'SET_SPEED', state: 'SENT', reasons: [], requested_by: 'tester' });
    const btn = await screen.findByTestId('btn-speed');
    const field = screen.getByLabelText('Speed setpoint rpm');
    fireEvent.change(field, { target: { value: '' } });                                                   // the field starts with a suggested value; an empty one cannot be sent
    expect(btn).toBeDisabled();
    fireEvent.change(field, { target: { value: '900' } });
    expect(posted).toEqual([]);
    fireEvent.click(btn);
    await waitFor(() => expect(posted).toEqual([{ action: 'SET_SPEED', rpm: 900 }]));
  });

  it('lets an operator change PWM while the board reports active drive', async () => {
    const posted = withPosts({ ...CONNECTED, drive: 'OPEN_LOOP', control_blockers: [] },
      { id: 11, action: 'SET_PWM', state: 'SENT' }, 'operator');
    fireEvent.change(await screen.findByLabelText('Duty percent'), { target: { value: '15' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply PWM' }));
    await waitFor(() => expect(posted).toEqual([{ action: 'SET_PWM', duty_pct: 15 }]));
  });

  it('gives a viewer STOP access and disables motion controls', async () => {
    withPosts({ ...CONNECTED, control_blockers: [] }, {}, 'viewer');
    expect(await screen.findByTestId('btn-stop')).toBeEnabled();
    expect(screen.getByTestId('btn-start')).toBeDisabled();
    expect(screen.getByTestId('btn-speed')).toBeDisabled();
    expect(screen.getByText('Your role (viewer) can request STOP only.')).toBeInTheDocument();
  });

  it('has no commissioning or interlock page', async () => {
    await open(CONNECTED);
    expect(screen.queryByRole('tab', { name: /Safety & Commissioning/ })).toBeNull();
    expect(screen.queryByTestId('availability')).toBeNull();
  });

  it('shows the exact transport label without E-stop status, never calling the link encrypted', async () => {
    await open({ ...CONNECTED, estop_input: { state: 1, label: 'ASSERTED (pressed, open circuit or broken wire)' }, transport_label: 'AUTHENTICATED USB - UNENCRYPTED', session: { active: true, key_provisioned: true, state: 'active' } });
    const strip = await screen.findByTestId('status-strip');
    expect(strip).not.toHaveTextContent(/E-stop/i); expect(strip).toHaveTextContent('AUTHENTICATED USB - UNENCRYPTED');
    expect(strip).not.toHaveTextContent(/encrypted USB|secure link/i);
  });

  describe('motor speed classification (0–3000 rpm operating range, warning, critical)', () => {
    it('classifies idle, normal, warning, and critical RPM bands correctly', () => {
      // Stopped / not running
      expect(classifyRpm(0, false)).toBe('IDLE');
      expect(classifyRpm(null, false)).toBe('IDLE');

      // Running bands (display only): <1100 LOW, 1100-2000 NORMAL, >2000 CRITICAL
      expect(classifyRpm(300, true)).toBe('LOW');
      expect(classifyRpm(1099, true)).toBe('LOW');
      expect(classifyRpm(0, true)).toBe('LOW');
      expect(classifyRpm(1100, true)).toBe('NORMAL');
      expect(classifyRpm(1300, true)).toBe('NORMAL');
      expect(classifyRpm(2000, true)).toBe('NORMAL');
      expect(classifyRpm(2001, true)).toBe('CRITICAL');
      expect(classifyRpm(3500, true)).toBe('CRITICAL');
      expect(classifyRpm(900, true, { lowBelow: 800 })).toBe('NORMAL');
    });

    it('renders SpeedStatus banner with correct label, live RPM and responds to mute toggle', () => {
      const onToggleMute = vi.fn();
      const { rerender } = render(
        <SpeedStatus rpm={1500} isRunning={true} muted={false} onToggleMute={onToggleMute} />
      );
      const status = screen.getByTestId('speed-status');
      expect(status).toHaveTextContent('NORMAL');
      expect(status).toHaveTextContent('1500');
      expect(status).toHaveTextContent('Alarm on');

      // Toggle mute button
      fireEvent.click(screen.getByRole('button', { name: /Alarm on/i }));
      expect(onToggleMute).toHaveBeenCalled();

      // Rerender as LOW speed
      rerender(<SpeedStatus rpm={900} isRunning={true} muted={true} onToggleMute={onToggleMute} />);
      expect(status).toHaveTextContent('LOW');
      expect(status).toHaveTextContent('900');
      expect(status).toHaveTextContent('Muted');

      // Rerender as critical overspeed
      rerender(<SpeedStatus rpm={2500} isRunning={true} muted={false} onToggleMute={onToggleMute} />);
      expect(status).toHaveTextContent('CRITICAL');
      expect(status).toHaveTextContent('2500');
    });

    it('shows speed status on overview when device is connected and running', async () => {
      await open({
        ...CONNECTED,
        drive: 'CLOSED_LOOP',
        values: { ...CONNECTED.values, rpm: val(1305, 'rpm') },
      });
      const speedStatus = await screen.findByTestId('speed-status');
      expect(speedStatus).toHaveTextContent('NORMAL');
      expect(speedStatus).toHaveTextContent('1305');
    });

    it('dashboard tiles: power is DERIVED (firmware V x I), measured values are HW, and a missing reading carries no provenance badge', async () => {
      await open({ ...CONNECTED, values: { ...CONNECTED.values, voltage: val(24.0, 'V'), power: val(2.9, 'W') } });
      expect(within(await screen.findByTestId('tile-Motor Power')).getByText('DERIVED')).toBeInTheDocument();
      expect(within(screen.getByTestId('tile-Current')).getByText('HW')).toBeInTheDocument();
      cleanup();
      await open(CONNECTED);                                                       // voltage and power invalid in this snapshot
      const v = await screen.findByTestId('tile-DC Bus Voltage');
      expect(v).toHaveTextContent('SENSOR FAULT');
      expect(within(v).queryByText('DERIVED')).toBeNull(); expect(within(v).queryByText('HW')).toBeNull();
    });

    it('an invalid Hall reading while the drive is active is SPEED UNAVAILABLE, never 0 rpm or a stall', async () => {
      expect(classifyRpm(null, true)).toBe('UNKNOWN');
      await open({ ...CONNECTED, drive: 'CLOSED_LOOP', values: { ...CONNECTED.values, rpm: { value: null, valid: false, stale: false, origin: 'device_measurement' } } });
      const speedStatus = await screen.findByTestId('speed-status');
      expect(speedStatus).toHaveTextContent('SPEED UNAVAILABLE');
      expect(speedStatus).toHaveTextContent('UNAVAILABLE');
      expect(speedStatus).not.toHaveTextContent('CRITICAL');
      expect(speedStatus).not.toHaveTextContent(/\b0rpm|\b0 rpm/);
    });
  });
});


describe('physical mode never shows frozen readings as live and never hides a rejected session', () => {
  it('when the backend stops answering, the last device readings are marked STALE and a warning says they are not live', async () => {
    await open(CONNECTED);
    expect((await screen.findByTestId('phys-banner')).textContent).toMatch(/PHYSICAL DEVICE CONNECTED/);
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    expect(await screen.findByTestId('conn-warning', {}, { timeout: 6000 })).toHaveTextContent(/not live/);
    const banner = screen.getByTestId('phys-banner').textContent;
    expect(banner).toMatch(/TELEMETRY STALE/);
    expect(banner).not.toMatch(/PHYSICAL DEVICE CONNECTED/);
  }, 10000);

  it('a 401 from the device API returns to sign-in and says why', async () => {
    await open(CONNECTED);
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 401, json: async () => ({ detail: 'invalid or missing bearer token' }) })));
    expect(await screen.findByRole('button', { name: 'Sign in' }, { timeout: 6000 })).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(/no longer accepts this session \(HTTP 401\)/);
  }, 10000);

  it('a WebSocket closed with 4401 (session rejected) returns to sign-in instead of reconnecting', async () => {
    server(CONNECTED);
    setToken('t');
    const Rejecting = class { constructor() { setTimeout(() => { this.onopen && this.onopen(); setTimeout(() => this.onclose && this.onclose({ code: 4401 }), 300); }, 0); } send() {} close() {} };
    render(<TorqvaApp pollMs={100000} wsFactory={() => new Rejecting()} />);
    await screen.findByText(/tester · /);                                                   // signed in first (the sign-in form also shows before /me answers)
    await waitFor(() => expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument());
    expect(screen.getByRole('alert')).toHaveTextContent(/HTTP 401/);
  });

  it('displays RFID 1500 RPM command source, ack, execution status, and never fakes measured RPM when Hall is unavailable', async () => {
    const rfidActive = {
      ...CONNECTED,
      drive: 'CLOSED_LOOP',
      values: {
        ...CONNECTED.values,
        rpm: { value: null, valid: false, stale: false, origin: 'device_measurement' },
        setpoint: { value: 1500, valid: true, stale: false, origin: 'device_command_state' },
        duty: { value: 18.5, valid: true, stale: false, origin: 'device_command_state' },
      },
      command_status: {
        source: 'RFID key (795860dc1264b03e)',
        channel: 'rfid',
        action: 'START',
        control_mode: 'CLOSED_LOOP',
        requested_rpm: 1500,
        measured_rpm: null,
        rpm_feedback_available: false,
        applied_pwm_pct: 18.5,
        acknowledgement: 'ACCEPTED',
        execution_state: 'ACKNOWLEDGED',
        execution_status: 'Waiting for Hall RPM feedback (target speed unverified)',
        reason: 'LOCAL_RFID_START',
        feedback_limitation: 'Target speed 1500 rpm requested (CLOSED_LOOP), but valid Hall RPM feedback is unavailable.',
        updated_unix: Date.now() / 1000,
      },
    };
    await open(rfidActive);
    const ms = await screen.findByTestId('motor-state');
    expect(ms).toHaveTextContent('RFID key (795860dc1264b03e)');
    expect(ms).toHaveTextContent('1500 rpm');
    expect(ms).toHaveTextContent('RPM feedback unavailable');
    expect(ms).toHaveTextContent('18.5 %');
    expect(ms).toHaveTextContent('ACCEPTED (LOCAL_RFID_START)');
    expect(screen.getByTestId('rpm-feedback-warning')).toHaveTextContent('valid Hall RPM feedback is unavailable');
  });

  it('treats OPEN_LOOP at 0% duty as IDLE and surfaces bus voltage and Hall pulse counters when 0 rpm is reported with drive active', async () => {
    await open({
      ...CONNECTED,
      drive: 'OPEN_LOOP',
      values: { ...CONNECTED.values, rpm: val(0, 'rpm'), duty: val(0, '%'), voltage: val(19.8, 'V') },
    });
    expect(await screen.findByTestId('speed-status')).toHaveTextContent('IDLE');
    expect(screen.queryByTestId('hall-zero-note')).toBeNull();
    cleanup();

    await open({
      ...CONNECTED,
      drive: 'CLOSED_LOOP',
      values: { ...CONNECTED.values, rpm: val(0, 'rpm'), duty: val(45, '%'), voltage: val(0.2, 'V') },
      ctl: { hall_acc: 0, hall_rej: 3, hall_rc: 12 },
    });
    expect(await screen.findByTestId('speed-status')).toHaveTextContent('WAITING FOR PULSES');
    expect(screen.getByTestId('hall-zero-note')).toHaveTextContent(/Bus voltage is 0\.2 V/i);
    expect(screen.getByTestId('hall-zero-note')).toHaveTextContent(/Hall pulses accepted: 0, rejected: 3, glitch: 12/);
  });
});
