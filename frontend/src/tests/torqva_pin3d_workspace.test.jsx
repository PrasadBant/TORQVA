// Pin Mapping → 3D wiring workspace, React side. jsdom has no WebGL, so the 3D engine is replaced by a recorder with the engine's API (Contract D5) and WebGL 2 is
// reported present; what is tested is the page logic: the workspace never blocks (cached pin table, compact waiting notice), the connection indicator, the live layer
// (chips only from valid readings), the hover card, search by keyboard, and the side panel for every selection kind.
// The pin table and inventory are captured backend payloads (fixtures/hw_*.json), not shapes written for the test.
import React from 'react';
import { render, screen, fireEvent, waitFor, within, cleanup, act } from '@testing-library/react';
import { vi, describe, it, expect, afterEach, beforeEach } from 'vitest';
import pins from './fixtures/hw_pins.json';
import descriptor from './fixtures/hw_descriptor.json';
import statesGood from './fixtures/hw_states_good.json';
import states from './fixtures/hw_states.json';

const m = vi.hoisted(() => ({ api: {}, engines: [] }));
vi.mock('../shared/api.js', () => ({ api: m.api }));
vi.mock('../shared/twin3d/support.js', () => ({ webgl2Available: () => true }));
vi.mock('../hardware/pin3d/engine.js', () => ({
  PinTwinEngine: class {
    constructor(host, layer, handlers) {
      this.h = handlers; this.preset = 'iso';
      for (const k of ['setModel', 'setStates', 'setMode', 'setSelection', 'setTheme', 'setShowAll', 'setInsets', 'focus', 'fit', 'reset', 'view', 'releaseFraming', 'dispose', 'setLiveChips', 'setGizmo', 'setProjection']) this[k] = vi.fn();
      this.setQuality = vi.fn((k) => (k === 'auto' ? 'balanced' : k)); this.snapshot = vi.fn(() => 'data:image/png;base64,AAAA'); this.preset_q = { key: 'balanced' };
      m.engines.push(this);
    }
  },
}));

import { PinMapping } from '../hardware/PinMapping.jsx';
import { PINS_CACHE_KEY, resetInventoryCache, composeInventory } from '../hardware/hwUtil.js';
import { buildSceneModel } from '../hardware/pin3d/scene.js';
import { netOfHole } from '../hardware/pin3d/breadboard.js';

const NODEV = { connection: 'DISCONNECTED', handshake: false, origin: 'none', telemetry_fresh: false, values: {}, counters: {} };
const LIVE = { connection: 'CONNECTED', handshake: true, identity: 'verified', origin: 'physical_device', device_id: 'TORQVA-01', telemetry_fresh: true, counters: {},
  values: { rpm: { value: 1480.4, valid: true }, voltage: { value: 0, valid: false }, current: { value: 1.234, valid: true }, housing: { value: NaN, valid: true }, acceleration: { value: 1.0004, valid: true }, microphone: { value: null, valid: false } } };
const stream = (snap = NODEV, extra = {}) => ({ snap, events: [], ws: 'open', error: null, refresh: () => {}, ...extra });
const down = () => Promise.reject(new Error('Failed to fetch'));
const engine = () => m.engines[m.engines.length - 1];

function install(over = {}) {
  for (const k of Object.keys(m.api)) delete m.api[k];
  Object.assign(m.api, { hwPins: vi.fn(async () => pins), hwDescriptor: vi.fn(async () => descriptor), hwStates: vi.fn(async () => states), hwPinsExport: vi.fn(async () => '') }, over);
}
const show = (snap, extra) => render(<PinMapping stream={stream(snap, extra)} />);

beforeEach(() => { localStorage.clear(); resetInventoryCache(); m.engines.length = 0; install(); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('the workspace never blocks', () => {
  it('a good read is saved as the cache, with its time', async () => {
    show();
    await screen.findByTestId('pin3d');
    await waitFor(() => expect(localStorage.getItem(PINS_CACHE_KEY)).not.toBeNull());
    const c = JSON.parse(localStorage.getItem(PINS_CACHE_KEY));
    expect(Number.isFinite(c.saved_at)).toBe(true);
    expect(c.data.pin_signature).toBe(pins.pin_signature);
  });

  it('backend lost: the full workspace renders from the cache, says so in the toolbar, and live data replaces it on reconnection without a reload', async () => {
    localStorage.setItem(PINS_CACHE_KEY, JSON.stringify({ saved_at: Date.now() - 3 * 60000, data: pins }));
    install({ hwPins: vi.fn(down) });
    show();
    expect(await screen.findByTestId('pin3d')).toBeInTheDocument();                 // the 3D workspace, not an error page
    await waitFor(() => expect(screen.getByTestId('pin3d-conn')).toHaveTextContent('Backend unreachable · pin table cached 3 min ago'));
    expect(screen.getByTestId('pin3d-conn')).toHaveAttribute('aria-live', 'polite');
    expect(screen.getByTestId('pin-offline')).toHaveTextContent(/Showing the saved pin table/);
    expect(document.querySelector('.tq-error')).toBeNull();                       // no full error box
    expect(screen.getByRole('tab', { name: 'Wiring Diagram' })).toBeInTheDocument();
    // the backend answers again
    m.api.hwPins = vi.fn(async () => pins);
    fireEvent.click(screen.getByTestId('pin-retry'));
    await waitFor(() => expect(screen.getByTestId('pin3d-conn')).toHaveTextContent('No device · source configuration only'));
    expect(screen.queryByTestId('pin-offline')).toBeNull();
    expect(m.engines.length).toBe(1);                                              // the same workspace, not a remount
  });

  it('no cache and no backend: the workspace shell with a compact waiting notice and Retry, never a full-page error; the table appears when the backend answers', async () => {
    install({ hwPins: vi.fn(down) });
    show();
    const wait = await screen.findByTestId('pin-waiting');
    await waitFor(() => expect(wait).toHaveTextContent('Waiting for the backend to send the pin table · retrying'));
    expect(screen.getByTestId('hw-pin-card')).toBeInTheDocument();
    expect(screen.getByTestId('pin-conn')).toHaveTextContent(/Backend unreachable/);
    expect(document.querySelector('.tq-error')).toBeNull();
    m.api.hwPins = vi.fn(async () => pins);
    fireEvent.click(screen.getByTestId('pin-retry'));
    expect(await screen.findByTestId('pin3d')).toBeInTheDocument();
  });

  it('a cache of the wrong shape is ignored and removed', async () => {
    localStorage.setItem(PINS_CACHE_KEY, JSON.stringify({ saved_at: Date.now(), data: { rows: 'not a list' } }));
    install({ hwPins: vi.fn(down) });
    show();
    expect(await screen.findByTestId('pin-waiting')).toBeInTheDocument();
    expect(localStorage.getItem(PINS_CACHE_KEY)).toBeNull();
    expect(screen.queryByTestId('pin3d')).toBeNull();
  });
});

describe('connection indicator', () => {
  it.each([
    [LIVE, 'Live · telemetry fresh'],
    [{ ...LIVE, telemetry_fresh: false }, 'Device connected · telemetry stale'],
    [NODEV, 'No device · source configuration only'],
    [{ ...LIVE, origin: 'device_firmware_simulation' }, 'Simulation · simulated values'],
  ])('toolbar shows %#', async (snap, text) => {
    show(snap);
    await waitFor(() => expect(screen.getByTestId('pin3d-conn')).toHaveTextContent(text));
  });

  it('the 2D views carry it in their header, and the stream reporting the backend unreachable counts too', async () => {
    show(LIVE, { unreachable: true });
    await screen.findByTestId('pin3d');
    fireEvent.click(screen.getByRole('tab', { name: 'Wiring Diagram' }));
    await waitFor(() => expect(screen.getByTestId('pin-conn')).toHaveTextContent(/Backend unreachable · pin table cached/));
    fireEvent.click(screen.getByRole('tab', { name: 'Pin Table' }));
    expect(screen.getByTestId('pin-conn')).toBeInTheDocument();
  });
});

describe('live values', () => {
  it('on by default with a live device: the chips carry only valid, finite readings; toggling off clears them', async () => {
    install({ hwStates: vi.fn(async () => statesGood) });
    show(LIVE);
    const btn = await screen.findByTestId('pin3d-live');
    await waitFor(() => expect(btn).toHaveAttribute('aria-pressed', 'true'));
    await waitFor(() => expect(engine().setLiveChips.mock.calls.some(([c]) => c && c.a3144)).toBe(true));
    const chips = engine().setLiveChips.mock.calls.filter(([c]) => c && c.a3144).at(-1)[0];
    expect(chips.a3144.text).toBe('1480 rpm');
    expect(chips.ina219.text).toBe('1.23 A');                  // the voltage is marked invalid by the device: no "0.00 V"
    expect(chips.ds18b20).toBeUndefined();                      // NaN: no chip at all
    expect(chips.inmp441).toBeUndefined();                      // null and invalid: no chip
    expect(JSON.stringify(chips)).not.toMatch(/0\.00 V|NaN/);
    fireEvent.click(btn);
    expect(btn).toHaveAttribute('aria-pressed', 'false');
    await waitFor(() => expect(engine().setLiveChips).toHaveBeenLastCalledWith(null));
  });

  it('off by default without a device, still toggleable (and then shows nothing, because there is nothing valid)', async () => {
    install({ hwStates: vi.fn(async () => statesGood) });
    show(NODEV);
    const btn = await screen.findByTestId('pin3d-live');
    expect(btn).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(btn);
    expect(btn).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(engine().setLiveChips.mock.calls.some(([c]) => c && typeof c === 'object')).toBe(true));
    const last = engine().setLiveChips.mock.calls.filter(([c]) => c).at(-1)[0];
    expect(last).toEqual({});
  });
});

describe('panel, hover and search', () => {
  it('an invalid reading never shows a number in the panel', async () => {
    install({ hwStates: vi.fn(async () => statesGood) });
    show(LIVE);
    await screen.findByTestId('pin3d');
    await waitFor(() => expect(m.api.hwDescriptor).toHaveBeenCalled());
    await act(async () => { engine().h.onSelect({ component: 'ina219' }); });
    const panel = await screen.findByTestId('pin3d-component');
    await waitFor(() => expect(within(panel).getByTestId('pin3d-read-voltage')).toBeInTheDocument());
    expect(within(panel).getByTestId('pin3d-read-voltage')).toHaveTextContent('—');
    expect(within(panel).getByTestId('pin3d-read-voltage')).not.toHaveTextContent(/0\.00/);
    expect(within(panel).getByTestId('pin3d-read-current')).toHaveTextContent('1.23 A');
  });

  it('the hover card shows what the engine reports under the pointer and disappears when it leaves', async () => {
    show();
    await screen.findByTestId('pin3d');
    await act(async () => { engine().h.onHover({ kind: 'component', sel: { component: 'ina219' }, label: 'INA219', x: 40, y: 60 }); await new Promise((r) => requestAnimationFrame(r)); });
    const card = await screen.findByTestId('pin3d-hover');
    expect(card).toHaveTextContent('INA219');
    expect(card).toHaveTextContent('Component');
    expect(card).toHaveTextContent(/I²C|I2C/);
    await act(async () => { engine().h.onHover(null); await new Promise((r) => requestAnimationFrame(r)); });
    expect(screen.queryByTestId('pin3d-hover')).toBeNull();
  });

  // V2 studio: the 'full' mode was replaced by Overview (which now draws every connection), and the legend names signal CATEGORIES of the studio's colour convention
  // (power, ground, 24 V motor power, PWM, SDA, SCL, …) instead of signal classes; the honesty lines are kept and the colour convention is stated.
  it('legend and filters: documented power styles, passives and the honesty lines; the documented filter is offered and says what it is', async () => {
    show();
    await screen.findByTestId('pin3d');
    fireEvent.click(screen.getByTestId('pin3d-mode-overview'));
    const legend = await screen.findByTestId('pin3d-legend');
    if (!legend.querySelector('ul')) fireEvent.click(screen.getByTestId('pin3d-legend-toggle'));
    for (const t of ['Power (+)', 'Ground', '24 V motor power', 'I²C SDA (data)', 'I²C SCL (clock)', 'resistor / capacitor', 'dashed = not physically verified', 'not the real wire colours', 'firmware records no power/ground; drawn from docs']) expect(screen.getByTestId('pin3d-legend')).toHaveTextContent(t);
    const filter = screen.getByTestId('pin3d-filter');
    expect(within(filter).getByRole('option', { name: 'Documented power & passives' })).toBeInTheDocument();
    expect(screen.getByTestId('pin3d-count')).toHaveTextContent(/of \d+ wires · \d+ power jumpers/);
    fireEvent.change(filter, { target: { value: 'power' } });
    expect(screen.getByTestId('pin3d-count')).toHaveTextContent(/^0 of \d+ wires · \d+ power jumpers.* cables$/);    // documented power, never a firmware signal wire
    expect(screen.getByTestId('pin3d-power-note')).toHaveTextContent(/firmware records no power or ground connection/);
  });

  it('search: the placeholder names every kind; arrows move the active option, Enter chooses it, Escape closes the list', async () => {
    const view = show();
    const input = await screen.findByTestId('pin3d-search');
    expect(input).toHaveAttribute('placeholder', 'Find a part, GPIO, signal, protocol, hole (12e), net (3.3 V)…');   // V2: protocol search added
    fireEvent.change(input, { target: { value: 'IN' } });
    const list = await screen.findByRole('listbox');
    const opts = within(list).getAllByRole('option');
    expect(opts.length).toBeGreaterThan(1);
    expect(input).toHaveAttribute('aria-expanded', 'true');
    expect(input).toHaveAttribute('aria-activedescendant', opts[0].id);
    expect(opts[0]).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    expect(input).toHaveAttribute('aria-activedescendant', opts[1].id);
    expect(within(list).getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(input, { key: 'ArrowUp' });
    expect(input).toHaveAttribute('aria-activedescendant', opts[0].id);
    fireEvent.keyDown(input, { key: 'ArrowUp' });                                      // wraps to the last
    expect(input).toHaveAttribute('aria-activedescendant', opts[opts.length - 1].id);
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(input).toHaveAttribute('aria-expanded', 'false');
    fireEvent.keyDown(input, { key: 'ArrowDown' });                                    // reopens
    expect(screen.getByRole('listbox')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: 'INA219' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(await screen.findByTestId('pin3d-panel')).toBeInTheDocument();
    expect(input).toHaveValue('');
    view.unmount();
  });
});

describe('the side panel for every selection kind (real model from the captured pin table, whose wiring the backend documents)', () => {
  // The inventory loads first, so the model the page builds is the one computed here (same pins, same inventory).
  const model = buildSceneModel(pins, composeInventory(descriptor, states));
  const ready = async () => {
    show();
    await screen.findByTestId('pin3d');
    await waitFor(() => expect(m.api.hwDescriptor).toHaveBeenCalled());
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  };
  const pick = async (sel) => { await act(async () => { engine().h.onSelect(sel); }); };

  it('the fixture really carries documented wiring (otherwise these tests would prove nothing)', () => {
    expect(pins.wiring?.status).toBe('documented_not_verified');
    expect(model.nets.v3v3?.documented).toBe(true);
    expect(model.placements.ina219?.pins?.length).toBeGreaterThan(0);
  });

  it('hole: board, column/row, its 5-hole strip, the net, ILLUSTRATIVE always; an empty strip says "no connection"', async () => {
    const hole = model.placements.ina219.pins.find((p) => p.net).holeId;
    const net = netOfHole(model, hole);
    await ready();
    await pick({ hole });
    const p = await screen.findByTestId('pin3d-hole');
    expect(p).toHaveTextContent('ILLUSTRATIVE');
    expect(p).toHaveTextContent(model.boards.find((b) => hole.startsWith(`${b.id}:`)).label);
    expect(p).toHaveTextContent(/column \d+, row [a-j]/);
    expect(within(p).getByTestId('pin3d-hole-strip').querySelectorAll('button').length).toBe(5);
    expect(within(p).getByTestId('pin3d-hole-net')).toHaveTextContent(model.nets[net].label);
    expect(p).toHaveTextContent(/illustrative/i);
    fireEvent.click(within(p).getByTestId('pin3d-hole-net'));                     // every item selects what it names
    expect(await screen.findByTestId('pin3d-net')).toHaveTextContent(model.nets[net].label);
    // an empty strip
    const b = model.boards[0];
    const empty = Array.from({ length: b.cols }, (_, i) => `${b.id}:${i + 1}a`).find((h) => netOfHole(model, h) === null && !(model.holeUse?.[h]));
    await pick({ hole: empty });
    const e = await screen.findByTestId('pin3d-hole');
    expect(within(e).getByTestId('pin3d-hole-nonet')).toHaveTextContent('No connection: nothing is placed in this strip');
    expect(e).toHaveTextContent('ILLUSTRATIVE');
  });

  it('net (3.3 V): label, voltage, kind, every member selectable, documented source path + section + quote, "not verified", and the firmware records no power', async () => {
    await ready();
    await pick({ net: 'v3v3' });
    const p = await screen.findByTestId('pin3d-net');
    expect(p).toHaveTextContent('3.3 V logic');
    expect(p).toHaveTextContent('3.3 V');
    expect(p).toHaveTextContent('Power');
    expect(p).toHaveTextContent('Documented intent, not verified');
    expect(within(p).getByTestId('pin3d-net-firmware')).toHaveTextContent('The firmware records no power or ground connection');
    const src = within(p).getByTestId('pin3d-source');
    expect(src).toHaveTextContent('docs/architecture/PROJECT_OVERVIEW.md');
    expect(src).toHaveTextContent('Power Architecture');
    expect(src).toHaveTextContent(pins.wiring.nets.find((n) => n.id === 'v3v3').source.quote);
    const members = within(p).getByTestId('pin3d-net-members');
    expect(members).toHaveTextContent('VCC');
    fireEvent.click(within(members).getAllByRole('button').find((x) => /DS18B20/.test(x.textContent)));
    expect(await screen.findByTestId('pin3d-component')).toHaveTextContent('DS18B20');
    expect(within(screen.getByTestId('pin3d-component')).getByTestId('pin3d-comp-nets')).toHaveTextContent('3.3 V logic');
  });

  it('passive: value, purpose, both ends, documented source, placement illustrative', async () => {
    const r = pins.wiring.passives.find((x) => x.id === 'r-ds18b20-pullup');
    await ready();
    await pick({ passive: r.id });
    const p = await screen.findByTestId('pin3d-passive');
    expect(p).toHaveTextContent(r.value);
    expect(p).toHaveTextContent(r.label);
    expect(p).toHaveTextContent('Documented intent, not verified');
    expect(p).toHaveTextContent('ILLUSTRATIVE');
    expect(p).toHaveTextContent(/position illustrative/);
    const ends = within(p).getByTestId('pin3d-passive-ends');
    expect(ends).toHaveTextContent('DS18B20');
    expect(ends).toHaveTextContent('3.3 V logic');
    expect(within(p).getByTestId('pin3d-source')).toHaveTextContent(r.source.path);
    expect(within(p).getByTestId('pin3d-source')).toHaveTextContent(r.source.quote);
  });

  it('cable: from/to, its net (or that the docs name none), the source and the documented path ambiguity', async () => {
    const c = pins.wiring.motor_power.cables.find((x) => x.id === 'cab-ina219-motor');
    await ready();
    await pick({ cable: c.id });
    const p = await screen.findByTestId('pin3d-cable');
    expect(p).toHaveTextContent('INA219');
    expect(p).toHaveTextContent(/RS-775|motor/i);
    expect(p).toHaveTextContent('not named in the docs');                       // net null in the docs: not invented
    expect(within(p).getByTestId('pin3d-cable-note')).toHaveTextContent('The firmware records no power or ground connection');
    expect(within(p).getByTestId('pin3d-cable-ambiguity')).toHaveTextContent('NOT VERIFIED');
    expect(within(p).getByTestId('pin3d-source')).toHaveTextContent(c.source.quote);
  });

  it('wire: the breadboard path GPIO pad → jumper → hole strip → module pin, and the reading of the component at its end, labelled as that component\'s', async () => {
    install({ hwStates: vi.fn(async () => statesGood) });
    render(<PinMapping stream={stream(LIVE)} />);
    await screen.findByTestId('pin3d');
    await waitFor(() => expect(m.api.hwDescriptor).toHaveBeenCalled());
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    await pick({ gpio: 8, component: 'ina219', signal: 'INA_SCL' });
    const p = await screen.findByTestId('pin3d-wire');
    const path = within(p).getByTestId('pin3d-wire-path');
    const steps = within(path).getAllByRole('listitem').map((li) => li.textContent);
    expect(steps[0]).toMatch(/GPIO 8 pad/);
    expect(steps[1]).toMatch(/Jumper/);
    expect(steps[2]).toMatch(/Hole \d+[a-j]/);
    expect(steps[3]).toMatch(/INA219 pin INA_SCL/);
    expect(p).toHaveTextContent('ILLUSTRATIVE');
    await waitFor(() => expect(within(p).getByTestId('pin3d-readsof-ina219')).toHaveTextContent('Reading of INA219'));
    expect(within(p).getByTestId('pin3d-read-current')).toHaveTextContent('1.23 A');
    expect(within(p).getByTestId('pin3d-read-voltage')).toHaveTextContent('—');          // marked invalid by the device: no number
  });
});
