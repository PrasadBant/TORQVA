// Hardware Manager: four tabs, one set of facts. The responses used here are real payloads captured from the backend with no device attached
// (fixtures/hw_*.json), so the page is tested against the shapes the backend really sends, not shapes written for the test.
import React, { useState } from 'react';
import { render, screen, fireEvent, waitFor, within, cleanup, act } from '@testing-library/react';
import { vi, describe, it, expect, afterEach, beforeEach } from 'vitest';
import descriptor from './fixtures/hw_descriptor.json';
import states from './fixtures/hw_states.json';
import pins from './fixtures/hw_pins.json';
import calibration from './fixtures/hw_calibration.json';
import motor from './fixtures/hw_motor.json';
import peripherals from './fixtures/hw_peripherals.json';
import comms from './fixtures/hw_comms.json';
import recovery from './fixtures/hw_recovery.json';
import check from './fixtures/hw_check.json';
// Captured with a handshaken device (fresh telemetry), then with an INA219 fault, then a silent board, then firmware simulation: backend output, not hand-written.
import invGood from './fixtures/hw_states_good.json';
import invFault from './fixtures/hw_states_fault.json';
import invStale from './fixtures/hw_states_stale.json';
import invSim from './fixtures/hw_states_sim.json';
import perFault from './fixtures/hw_peripherals_fault.json';
import motorGood from './fixtures/hw_motor_good.json';
import checkGood from './fixtures/hw_check_good.json';
import laptopPlan from './fixtures/hw_laptop_plan.json';
import laptopProblem from './fixtures/hw_laptop_problem.json';

const m = vi.hoisted(() => ({ api: {} }));
vi.mock('../shared/api.js', () => ({ api: m.api }));
vi.mock('../device/wirelessWorkspace.jsx', () => ({ WirelessControlCard: () => <div data-testid="mock-wireless-card" /> }));
vi.mock('../device/wifiProvisioning.jsx', () => ({ WifiProvisioningCard: () => <div data-testid="mock-provisioning-card" /> }));
vi.mock('../device/rfidManager.jsx', () => ({ RfidManagerCard: () => <div data-testid="mock-rfid-card" /> }));
vi.mock('../safety/limits.jsx', () => ({ LimitsPanel: () => <div data-testid="mock-limits" /> }));

import { HardwareManager } from '../hardware/HardwareManager.jsx';
import { HW_TABS, CONFIG_SECTIONS } from '../hardware/hwTabs.js';
import { composeInventory, resetInventoryCache, useInventory } from '../hardware/hwUtil.js';

const WRITES = ['hwCheck', 'hwVerify', 'hwUnverify', 'hwCalCapture', 'hwCalPreview', 'hwCalSave', 'hwCalRestore', 'hwRestore', 'hwRecover', 'deviceConnect', 'deviceDisconnect',
  'netSave', 'netConnect', 'netRemove', 'wifiLinkHold', 'wifiLinkRelease'];

function install(over = {}) {
  const reads = {
    hwDescriptor: vi.fn(async () => descriptor), hwStates: vi.fn(async () => states), hwPins: async () => pins, hwCalibration: async () => calibration, hwMotor: async () => motor, hwPeripherals: async () => peripherals,
    hwComms: async () => comms, hwRecoveryPlan: async () => recovery, hwLogs: async () => ({ logs: [] }), hwEvents: async () => ({ events: [] }),
    portsIdentified: async () => ({ ports: [{ device: 'COM7', description: 'USB Serial', likely_esp32: false, in_use: false }] }),
    netList: async () => ({ networks: [{ id: 'n1', ssid: 'Workshop', has_password: true, active: false, last_result: null }], previous_working: null }),
    netLaptop: async () => laptopPlan,
  };
  for (const k of Object.keys(m.api)) delete m.api[k];
  Object.assign(m.api, reads);
  for (const w of WRITES) m.api[w] = vi.fn(async () => ({}));
  Object.assign(m.api, over);
}

const DISCONNECTED = { connection: 'DISCONNECTED', handshake: false, identity: 'unknown', origin: 'none', label: 'SIMULATION', telemetry_fresh: false, values: {}, counters: {}, last_error: '' };
const stream = (snap = DISCONNECTED) => ({ snap, events: [], ws: 'open', error: null, refresh: () => {} });

function Harness({ role = 'admin', initialTab = 'connections', initialSub = 'pins', snap }) {
  const [tab, setTab] = useState(initialTab);
  const [sub, setSub] = useState(initialSub);
  return <HardwareManager stream={stream(snap)} role={role} user={{ user: 'tester', role }} simMode={false} physicalMode tab={tab} sub={sub} onTab={setTab} onSub={setSub} auditRows={[]} />;
}
const show = (props) => render(<Harness {...props} />);

beforeEach(() => { resetInventoryCache(); install(); });
afterEach(() => { cleanup(); });

describe('Hardware Manager structure', () => {
  it('has exactly four tabs in the specified order and Connections is the default', () => {
    expect(HW_TABS).toEqual(['connections', 'hardware', 'configuration', 'diagnostics']);
    expect(CONFIG_SECTIONS).toEqual(['pins', 'calibration', 'motor', 'peripherals']);
    show();
    const tabs = within(screen.getByRole('tablist', { name: 'Hardware Manager sections' })).getAllByRole('tab').map((t) => t.textContent.trim());
    expect(tabs).toEqual(['Connections', 'Hardware', 'Configuration', 'Diagnostics']);
    expect(screen.getByRole('tab', { name: 'Connections' })).toHaveAttribute('aria-selected', 'true');
  });

  it('opening every tab and every Configuration section sends nothing to the device or the backend', async () => {
    show();
    for (const name of ['Hardware', 'Configuration', 'Diagnostics', 'Connections']) {
      fireEvent.click(screen.getByRole('tab', { name }));
      await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    }
    fireEvent.click(screen.getByRole('tab', { name: 'Configuration' }));
    for (const name of ['Sensor Calibration', 'Motor Configuration', 'Peripherals', 'Pin Mapping']) {
      fireEvent.click(await screen.findByRole('tab', { name }));
      await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    }
    for (const w of WRITES) expect(m.api[w], w).not.toHaveBeenCalled();
  });

  it('a Configuration section shows only under Configuration and the four sections exist', async () => {
    show({ initialTab: 'configuration' });
    for (const name of ['Pin Mapping', 'Sensor Calibration', 'Motor Configuration', 'Peripherals']) expect(await screen.findByRole('tab', { name })).toBeInTheDocument();
  });
});

describe('Hardware inventory', () => {
  it('shows every component with a glyph and a word, never colour alone, and no ESP32 is claimed without a device', async () => {
    show({ initialTab: 'hardware' });
    await screen.findByTestId('hw-hardware');
    await waitFor(() => expect(screen.getAllByTestId(/^hw-state-/).length).toBeGreaterThanOrEqual(10));
    for (const chip of screen.getAllByTestId(/^hw-state-/)) {
      expect(chip.querySelector('i'), chip.textContent).not.toBeNull();            // the glyph
      expect(chip.textContent.replace(/\s/g, '').length).toBeGreaterThan(3);       // and a word
    }
    expect(screen.getByTestId('hw-state-esp32')).toHaveTextContent('No device data');            // the board is not listed as present without evidence
    expect(screen.getByTestId('hw-state-esp32')).not.toHaveTextContent(/Responding|Signal valid|Detected/i);
    for (const id of ['esp32', 'motor', 'bts7960', 'a3144', 'ina219', 'ds18b20', 'adxl345', 'inmp441', 'rc522', 'sh1106', 'leds', 'buzzer']) expect(screen.getByTestId(`hw-comp-${id}`), id).toBeInTheDocument();
  });

  it('output-only parts are never reported as detected: they ask for physical verification instead', async () => {
    show({ initialTab: 'hardware' });
    const led = await screen.findByTestId('hw-comp-sh1106');
    expect(led).toHaveTextContent(/Verification required|Configured/);
    expect(led).not.toHaveTextContent(/Responding|Signal valid/);
  });

  it('an answer in the wrong format is reported and does not crash the page', async () => {
    install({ hwStates: async () => ({ items: 'not a list' }) });
    show({ initialTab: 'hardware' });
    expect(await screen.findByText(/format this page does not understand/)).toBeInTheDocument();
    expect(screen.queryByTestId('hw-boundary')).toBeNull();
    expect(screen.getByRole('tab', { name: 'Diagnostics' })).toBeInTheDocument();       // the rest of the page still works
  });
});

const LIVE = { connection: 'CONNECTED', handshake: true, identity: 'verified', origin: 'physical_device', label: 'PHYSICAL DEVICE', state_label: 'PHYSICAL DEVICE CONNECTED', device_id: 'TORQVA-01',
  firmware: '3.3.2', port: 'COM7', transport: { kind: 'usb', port: 'COM7' }, telemetry_fresh: true, session: { active: true }, values: {}, counters: { frames: 120 } };
const state = (id) => screen.getByTestId(`hw-state-${id}`);

describe('Hardware inventory with a device (behaviour ported from the removed DevicePage tests)', () => {
  it('a healthy device: sensors are Signal valid or Responding, the reader is Detected, the microphone pins are listed, output-only parts stay Configured', async () => {
    install({ hwStates: async () => invGood });
    show({ initialTab: 'hardware', snap: LIVE });
    await screen.findByTestId('hw-hardware');
    await waitFor(() => expect(state('a3144')).toHaveTextContent('Signal valid'));
    expect(state('ina219')).toHaveTextContent('Responding');
    expect(state('inmp441')).toHaveTextContent('Responding');
    expect(state('rc522')).toHaveTextContent('Detected');
    expect(state('esp32')).toHaveTextContent('Responding');
    for (const id of ['sh1106', 'leds', 'buzzer', 'bts7960']) expect(state(id)).toHaveTextContent('Configured');         // never "detected": the firmware cannot read them back
    expect(screen.getByTestId('hw-comp-inmp441')).toHaveTextContent('SD/DIN GPIO 46');
    expect(screen.getByTestId('hw-comp-inmp441')).toHaveTextContent('SCK/BCLK GPIO 47');
  });

  it('an INA219 with invalid voltage and a FAULT LED reads Invalid readings, not Responding, while the other parts stay valid', async () => {
    install({ hwStates: async () => invFault });
    show({ initialTab: 'hardware', snap: LIVE });
    await waitFor(() => expect(state('ina219')).toHaveTextContent('Invalid readings'));
    expect(state('ina219')).not.toHaveTextContent('Responding');
    expect(state('a3144')).toHaveTextContent('Signal valid');
    expect(state('inmp441')).toHaveTextContent('Responding');
    fireEvent.click(within(screen.getByTestId('hw-comp-ina219')).getByRole('button', { name: /INA219/ }));
    const body = screen.getByTestId('hw-comp-ina219');
    expect(body).toHaveTextContent('voltage invalid, current valid');                       // the evidence is shown, not just the verdict
    expect(body).toHaveTextContent('firmware health FAULT');
  });

  it('a silent board leaves every sensor Stale (not removed, not unavailable) and the board itself Stale', async () => {
    install({ hwStates: async () => invStale });
    show({ initialTab: 'hardware', snap: { ...LIVE, connection: 'STALE', telemetry_fresh: false } });
    await waitFor(() => expect(state('esp32')).toHaveTextContent('Stale'));
    for (const id of ['a3144', 'ina219', 'ds18b20', 'adxl345', 'inmp441', 'rc522']) expect(state(id), id).toHaveTextContent('Stale');
    expect(screen.getByTestId('hw-stale-note')).toBeInTheDocument();
    expect(screen.getByTestId('hw-comp-ina219')).toHaveTextContent('last known evidence');
  });

  it('a firmware-simulation device is labelled SIMULATED on every part and never as a physical board', async () => {
    install({ hwStates: async () => invSim });
    show({ initialTab: 'hardware', snap: { ...LIVE, origin: 'device_firmware_simulation', label: 'DEVICE (FIRMWARE SIMULATION MODE)' } });
    await screen.findByTestId('hw-hardware');
    await waitFor(() => expect(within(screen.getByTestId('hw-comp-a3144')).getByText('SIMULATED')).toBeInTheDocument());
    expect(screen.getAllByText('SIMULATED').length).toBeGreaterThanOrEqual(10);
    expect(screen.getByText('Simulated device')).toBeInTheDocument();
  });
});

describe('Configuration with a device', () => {
  it('Peripherals mirror the five health LEDs the device reports, including the fault', async () => {
    install({ hwPeripherals: async () => perFault });
    show({ initialTab: 'configuration', initialSub: 'peripherals', snap: LIVE });
    const leds = await screen.findByLabelText('LED states');
    expect(leds).toHaveTextContent('Hall (LED1): OK');
    expect(leds).toHaveTextContent('INA219 (LED4): fault');
    expect(leds).toHaveTextContent('Microphone (LED5): OK');
    expect(screen.getByTestId('hw-oled')).toHaveTextContent('SH1106');
    expect(screen.getByTestId('mock-rfid-card')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /test/i })).toBeNull();                       // the firmware has no OLED/LED/buzzer test command, so no test button is offered
  });

  it('Motor Configuration shows the firmware speed range as 0 – 3000 rpm and says what is not recorded', async () => {
    install({ hwMotor: async () => motorGood });
    show({ initialTab: 'configuration', initialSub: 'motor', snap: LIVE });
    const row = await screen.findByTestId('hw-motor-rpm');
    expect(row).toHaveTextContent('0 – 3000 rpm');
    expect(row).toHaveTextContent('not recorded in this repository');                          // the rated value is not invented
  });

  it('the Hardware Check with a live device reports what it found and never calls a host-only pass a hardware pass', async () => {
    install({ hwCheck: vi.fn(async () => checkGood) });
    show({ initialTab: 'diagnostics', snap: LIVE });
    fireEvent.click(await screen.findByTestId('hw-check-run'));
    const res = await screen.findByTestId('hw-check-result');
    expect(res).toHaveTextContent(/not confirmed on the device|Attention needed/);
    expect(res).toHaveTextContent(/Non-motion check/);
    expect(within(res).getByTestId('hw-check-notverified')).toBeInTheDocument();
  });
});

describe('Pin mapping', () => {
  it('says the GPIO numbers are firmware source and the physical wiring is NOT VERIFIED', async () => {
    show({ initialTab: 'configuration' });
    expect(await screen.findByTestId('pin-notice')).toHaveTextContent(/NOT VERIFIED/);
  });

  it('opens on the 3D Digital Twin, and without WebGL 2 says so and shows the same pins as text and a diagram', async () => {
    show({ initialTab: 'configuration' });
    expect(await screen.findByRole('tab', { name: '3D Digital Twin' })).toHaveAttribute('aria-selected', 'true');
    const fb = await screen.findByTestId('pin3d-fallback');          // jsdom has no WebGL 2
    expect(fb).toHaveTextContent(/3D view unavailable/);
    expect(fb).toHaveTextContent(/no WebGL 2/);
    expect(within(fb).getByTestId('pin-diagram')).toBeInTheDocument();
    expect(within(fb).getByTestId('pin-board')).toBeInTheDocument();
    fireEvent.click(within(fb).getByTestId('pin3d-retry'));             // a fresh attempt: here it fails the same way, and the page stays usable
    expect(await screen.findByTestId('pin3d-fallback')).toHaveTextContent(/no WebGL 2/);
  });

  it('one selection means the same in every view: a pin chosen in the fallback is highlighted in the Pin Table', async () => {
    show({ initialTab: 'configuration' });
    const fb = await screen.findByTestId('pin3d-fallback');
    fireEvent.click(within(fb).getByTestId('gpio-18'));
    fireEvent.click(screen.getByRole('tab', { name: 'Pin Table' }));
    const table = await screen.findByTestId('pin-table');
    const hit = within(table).getAllByRole('row').filter((r) => r.className.includes('is-sel'));
    expect(hit.length).toBeGreaterThan(0);
    expect(hit.some((r) => within(r).queryByText('R_EN'))).toBe(true);        // the row of the chosen GPIO (its component's other rows are highlighted with it, as before)
  });

  it('the assignment table lists the pins and the search narrows it', async () => {
    show({ initialTab: 'configuration' });
    fireEvent.click(await screen.findByRole('tab', { name: 'Pin Table' }));
    const table = await screen.findByTestId('pin-table');
    const before = within(table).getAllByRole('row').length;
    fireEvent.change(screen.getByTestId('pin-search'), { target: { value: 'RFID' } });
    await waitFor(() => expect(within(screen.getByTestId('pin-table')).getAllByRole('row').length).toBeLessThan(before));
    expect(within(screen.getByTestId('pin-table')).getAllByRole('row').length).toBeGreaterThan(1);
  });

  it('the wiring diagram is an SVG with a text label on every wire', async () => {
    show({ initialTab: 'configuration' });
    fireEvent.click(await screen.findByRole('tab', { name: 'Wiring Diagram' }));
    const d = await screen.findByTestId('pin-diagram');
    expect(d.querySelector('svg')).not.toBeNull();
    expect(d.querySelectorAll('.hw-wire').length).toBeGreaterThan(10);
    expect(d).toHaveTextContent(/GPIO 18/);
  });
});

describe('Diagnostics', () => {
  it('Run Hardware Check calls the check once and says nothing could be tested when no device is connected', async () => {
    install({ hwCheck: vi.fn(async () => check) });
    show({ initialTab: 'diagnostics' });
    fireEvent.click(await screen.findByTestId('hw-check-run'));
    const res = await screen.findByTestId('hw-check-result');
    expect(m.api.hwCheck).toHaveBeenCalledTimes(1);
    expect(res).toHaveTextContent(/Nothing could be checked|no device/i);
    expect(res).not.toHaveTextContent(/No problems found/);                              // a host-only pass never reads as a hardware pass
  });

  it('communication metrics that the device does not report say "not reported", never 0', async () => {
    show({ initialTab: 'diagnostics' });
    await waitFor(() => expect(screen.getByTestId('hw-m-latency_ms')).toHaveTextContent(/not reported/));
    expect(screen.getByTestId('hw-m-latency_ms')).not.toHaveTextContent(/^\s*0/);
  });

  it('viewers are told the audit history is for admins and see no audit table', async () => {
    show({ initialTab: 'diagnostics', role: 'viewer' });
    expect(await screen.findByTestId('audit-admin-only')).toBeInTheDocument();
    expect(screen.queryByTestId('audit-trail-disclosure')).toBeNull();
  });
});

describe('This computer in a network switch', () => {
  it('the Check button reports what this computer would do, read-only, and no longer says following is unsupported', async () => {
    show();
    fireEvent.click(await screen.findByTestId('hw-net-check'));
    const box = await screen.findByTestId('hw-laptop-check');
    expect(within(box).getByTestId('hw-laptop-plan').textContent).toMatch(/follows the board with its Wi-Fi adapter 'Wi-Fi 3'/);
    expect(box.textContent).not.toMatch(/automatic following is not supported|never changes this computer/i);
    for (const w of WRITES) expect(m.api[w]).not.toHaveBeenCalled();
  });
  it('a target that cannot work is explained instead of failing silently', async () => {
    install({ netLaptop: async () => laptopProblem });
    show();
    fireEvent.click(await screen.findByTestId('hw-net-check'));
    expect((await screen.findByTestId('hw-laptop-problem')).textContent).toMatch(/5 GHz only/);
  });
});

describe('Saved networks and secrets', () => {
  it('the password goes to the backend once, the field is cleared, and it is never drawn on the page', async () => {
    const secret = 'correct-horse-battery';
    install({ netSave: vi.fn(async () => ({})) });
    const { container } = show();
    fireEvent.change(await screen.findByTestId('hw-net-ssid'), { target: { value: 'Lab' } });
    const pw = screen.getByTestId('hw-net-password');
    expect(pw).toHaveAttribute('type', 'password');
    fireEvent.change(pw, { target: { value: secret } });
    fireEvent.click(screen.getByTestId('hw-net-save'));
    await waitFor(() => expect(m.api.netSave).toHaveBeenCalledWith('Lab', secret));
    await waitFor(() => expect(screen.getByTestId('hw-net-password')).toHaveValue(''));
    expect(container.textContent).not.toContain(secret);
    expect(container.innerHTML).not.toContain(secret);
  });

  it('a stored network offers Connect & switch only over Wi-Fi, otherwise explains why', async () => {
    show();
    const row = await screen.findByTestId('hw-net');
    const btn = within(row).getByTestId('hw-net-connect');
    expect(btn).toBeDisabled();
    expect(btn.getAttribute('title')).toMatch(/connected over Wi-Fi/);
    fireEvent.click(btn);
    expect(m.api.netConnect).not.toHaveBeenCalled();
  });

  it('operators and viewers see no saved-network or connection controls', async () => {
    show({ role: 'operator' });
    await screen.findByTestId('hw-usb');
    expect(screen.queryByTestId('hw-saved-networks')).toBeNull();
    expect(screen.queryByTestId('hw-usb-connect')).toBeNull();
  });
});

describe('Connections truthfulness', () => {
  it('an open port without a handshake is never shown as a device', async () => {
    show({ snap: { ...DISCONNECTED, connection: 'CONNECTING', port: 'COM7', transport: { kind: 'usb', port: 'COM7' } } });
    expect(await screen.findByTestId('device-connecting')).toBeInTheDocument();
    expect(screen.getByTestId('hw-device-id')).toHaveTextContent('No device');
    expect(screen.getByTestId('hw-availability')).toHaveTextContent('Not connected');
  });
});


describe('The inventory is read as a static descriptor plus small dynamic states', () => {
  const Probe = ({ stream }) => { const inv = useInventory(stream, { heartbeatMs: 20000, fallbackMs: 50 }); return <div data-testid="probe">{inv.data ? `${inv.data.items.length} items · ${inv.data.counts.unavailable ?? 0} unavailable` : 'loading'}</div>; };

  it('composing the two views gives every component exactly once, with its description and its state, and no pin or GPIO invented by the page', () => {
    const inv = composeInventory(descriptor, states);
    expect(inv.items.map((i) => i.id)).toEqual(descriptor.items.map((d) => d.id));
    for (const it of inv.items) {
      const d = descriptor.items.find((x) => x.id === it.id);
      expect(it.pins).toEqual(d.pins);                                                // the GPIO configuration is the backend's, untouched
      expect(it.state).toBe(states.items.find((x) => x.id === it.id).state);
      expect(it.measurements.map((m) => m.signal)).toEqual(d.measures.map((m) => m.signal));
    }
    expect(inv.groups.map((g) => g.name)).toEqual(descriptor.group_order);
    expect(inv.groups.flatMap((g) => g.items).length).toBe(inv.items.length);
    expect(inv.sync.source_firmware).toBe(descriptor.source.firmware);
  });

  it('the descriptor is fetched once and kept: repeated state reads never fetch it again', async () => {
    show({ initialTab: 'hardware' });
    await screen.findByTestId('hw-comp-a3144');
    expect(m.api.hwDescriptor).toHaveBeenCalledTimes(1);
    cleanup();
    show({ initialTab: 'connections' });                                              // another tab, same session
    await screen.findByTestId('hw-connections');
    await waitFor(() => expect(m.api.hwStates.mock.calls.length).toBeGreaterThan(1));
    expect(m.api.hwDescriptor).toHaveBeenCalledTimes(1);
  });

  it('a new descriptor revision is fetched when the states name it', async () => {
    const next = { ...descriptor, revision: 'newer-revision' };
    let rev = descriptor.revision;
    install({ hwStates: vi.fn(async () => ({ ...states, descriptor_revision: rev })), hwDescriptor: vi.fn(async () => (rev === descriptor.revision ? descriptor : next)) });
    const { rerender } = render(<Probe stream={{ ...stream(), ws: 'closed' }} />);
    await waitFor(() => expect(screen.getByTestId('probe').textContent).toMatch(/items/));
    rev = 'newer-revision';
    await waitFor(() => expect(m.api.hwDescriptor).toHaveBeenCalledTimes(2), { timeout: 3000 });
    rerender(<Probe stream={{ ...stream(), ws: 'closed' }} />);
  });

  it('with the live socket open the states are not polled quickly: they are read again when a hardware change arrives', async () => {
    const open = (events) => ({ ...stream(), ws: 'open', events });
    const { rerender } = render(<Probe stream={open([])} />);
    await waitFor(() => expect(screen.getByTestId('probe').textContent).toMatch(/items/));
    const before = m.api.hwStates.mock.calls.length;
    await new Promise((r) => setTimeout(r, 400));
    expect(m.api.hwStates.mock.calls.length).toBe(before);                           // quiet link, no event: no extra reads
    rerender(<Probe stream={open([{ name: 'hardware_change', k: 'e1', total: 1, data: { type: 'communication_lost' } }])} />);
    await waitFor(() => expect(m.api.hwStates.mock.calls.length).toBe(before + 1));  // the event is what triggers the read
  });

  it('without the socket the states are polled instead, so the page still follows the device', async () => {
    render(<Probe stream={{ ...stream(), ws: 'closed' }} />);
    await waitFor(() => expect(m.api.hwStates.mock.calls.length).toBeGreaterThanOrEqual(3), { timeout: 3000 });
  });
});

describe('Calibration load problem', () => {
  it('tells the operator when the saved calibration file was unreadable and was kept aside', async () => {
    install({ hwCalibration: async () => ({ ...calibration, load_problem: 'The saved calibration file could not be read (x). It was kept as c.json.unreadable-1; calibration starts empty.' }) });
    show({ initialTab: 'configuration', initialSub: 'calibration' });
    expect(await screen.findByTestId('hw-cal-load-problem')).toHaveTextContent(/kept as c\.json\.unreadable/);
  });
  it('shows nothing when the record loaded', async () => {
    show({ initialTab: 'configuration', initialSub: 'calibration' });
    await screen.findByTestId('hw-calibration');
    expect(screen.queryByTestId('hw-cal-load-problem')).toBeNull();
  });
});

describe('What needs a firmware change is listed, never offered as a control', () => {
  it('Peripherals lists the missing firmware capabilities and offers no test button for display, LEDs or buzzer', async () => {
    show({ initialTab: 'configuration', initialSub: 'peripherals', snap: LIVE });
    const box = await screen.findByTestId('hw-needs-firmware');
    expect(box).toHaveTextContent(/OLED display/);
    expect(box).toHaveTextContent(/Buzzer test/);
    expect(screen.queryByRole('button', { name: /test (display|led|buzzer)/i })).toBeNull();
  });
  it('Motor configuration lists compile-time values that cannot be changed from the page', async () => {
    show({ initialTab: 'configuration', initialSub: 'motor', snap: LIVE });
    const box = await screen.findByTestId('hw-motor-needs-firmware');
    expect(box).toHaveTextContent(/Motor controller/);
    expect(box).toHaveTextContent(/Physical emergency stop/);
  });
});
