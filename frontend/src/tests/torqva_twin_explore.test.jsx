// Explore mode of the Digital Twin: the component tree and its search, hiding, isolating and restoring, the ways of opening the motor, the two tours, the
// plain-language card with live, stale and missing readings, and the physics and wiring behind the moving drawings. The 3D engine is mocked.
import React from 'react';
import { render, screen, fireEvent, cleanup, within, act } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach, afterEach } from 'vitest';

const engines = [];
vi.mock('../shared/twin3d/engine.js', () => {
  class FakeEngine {
    constructor(opts) {
      this.opts = opts; this.calls = []; engines.push(this);
      for (const m of ['setSelection', 'setMotion', 'setIndicators', 'setStates', 'setOptions', 'setStudy', 'setTheme', 'setHover', 'setDemo', 'inspect', 'reframe', 'invalidate', 'requestProjection', 'view', 'fit', 'focus', 'nudge', 'settle', 'restoreCamera']) this[m] = (...a) => this.calls.push([m, ...a]);
      this.cameraState = () => ({}); this.sectionDefault = () => 0.5; this.snapshot = () => null; this.dispose = () => {};
      opts.onStatus?.('ready');
    }
  }
  return { TwinEngine: FakeEngine, PRESETS: { iso: { label: 'Isometric' }, front: { label: 'Front' } } };
});
vi.mock('../shared/twin3d/support.js', async (orig) => ({ ...(await orig()), webglSupport: () => ({ ok: true }), webgl2Available: () => true }));

const { COMPONENT, MOTOR_PARTS, RIG_PARTS, COMPONENTS } = await import('../shared/twinParts.js');
const { GUIDE, HOW_STEPS, INSPECT_STEPS, PRESENCE, SIGNAL, guideReadings } = await import('../shared/twinGuide.js');
const X = await import('../shared/twinExplore.js');
const { studyView } = await import('../shared/twin3d/viewModes.js');
const S = await import('../shared/twin3d/streams.js');
const { POWER_WIRES, signalWires, USB_WIRE } = await import('../shared/twin3d/wires.js');
const { physTwin, PhysTwinPage } = await import('../pages/physical/twin.jsx');
const { simTwin } = await import('../pages/simulation/twin.jsx');

const now = Date.now() / 1000;
const val = (v, extra = {}) => ({ value: v, valid: v !== null, stale: false, origin: 'device_measurement', received_unix: now, ...extra });
const VALUES = { rpm: val(1210), current: val(0.8), voltage: val(23.9), power: val(19.1), housing: val(29.5), duty: val(30, { origin: 'device_command_state' }), setpoint: val(1200, { origin: 'device_command_state' }) };
const LIVE = { connection: 'CONNECTED', handshake: true, origin: 'physical_device', telemetry_fresh: true, last_rx_unix: now, safety_state: 'OK', drive: 'RUNNING', control_blockers: [], values: VALUES, analysis: { layers: {} } };
const STALE = { ...LIVE, telemetry_fresh: false, values: Object.fromEntries(Object.entries(VALUES).map(([k, v]) => [k, { ...v, stale: true }])) };
const NONE = { connection: 'DISCONNECTED', handshake: false, origin: 'none', telemetry_fresh: false, values: {}, control_blockers: [], analysis: { layers: {} } };
const W = { t: 120, rpm: 1500, duty: 34, voltage: 23.6, current: 1.25, housing: 31.4, vib_rms: 0.07, valid: true };
const SIM = { status: { mode: 'SIMULATION', t: 120, scenario: { fault: null, seed: 7 }, device: { estop: false, estop_reason: '', setpoint_rpm: 1500 }, incident: null, pending_approval: null, last_window: W, models: {}, closed_incidents: 0, sim_hardware: { sensor_health_leds: [1, 1, 1, 1, 1], microphone: { dbfs: -40, level_dbfs: -40, sound_dbfs: -40 } } }, telemetry: { samples: [] } };

const t = (id) => screen.getByTestId(id), click = (id) => fireEvent.click(t(id));
const last = (name) => engines[engines.length - 1].calls.filter(([n]) => n === name).pop();
const options = () => last('setOptions')[1];
async function open(snap = LIVE) {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ points: [] }) })));
  const r = render(<PhysTwinPage stream={{ snap, unreachable: false }} go={() => {}} />);
  await screen.findByTestId('t3-explode', {}, { timeout: 8000 });
  return r;
}
beforeEach(() => { engines.length = 0; localStorage.clear(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('every component is listed, numbered and explained', () => {
  const ids = Object.keys(COMPONENT);
  it('has one number and one place in the tree', () => {
    const listed = X.TREE.flatMap((g) => g.items).flatMap((i) => [i.id, ...i.children.map((c) => c.id)]);
    expect([...listed].sort()).toEqual([...ids].sort());
    expect(Object.values(X.NUMBER).sort((a, b) => a - b)).toEqual(ids.map((_, i) => i + 1));
  });
  it('has a complete, short explanation, and never claims a measurement a part does not make', () => {
    const measures = ['hall', 'temp', 'accel', 'ina', 'mic', 'rfid'];
    for (const id of ids) {
      const g = GUIDE[id]; expect(g, id).toBeTruthy();
      for (const k of ['where', 'what', 'how', 'why']) { expect(g[k].length, `${id}.${k}`).toBeGreaterThan(12); expect(g[k].length, `${id}.${k}`).toBeLessThan(260); }
      expect(g.signs.length, id).toBeGreaterThan(0); expect(PRESENCE[g.presence], id).toBeTruthy(); expect(SIGNAL[g.signal], id).toBeTruthy();
      if (g.signal === 'measured') expect(measures, id).toContain(id);
      if (COMPONENT[id].kind === 'motorpart') { expect(g.signal, id).not.toBe('measured'); expect(['internal', 'outline'], id).toContain(g.presence); }
    }
  });
  it('names no part that is not fitted: no ambient sensor, no E-stop', () => {
    const text = JSON.stringify([COMPONENT, GUIDE, HOW_STEPS, INSPECT_STEPS]);
    expect(text).not.toMatch(/ambient|e-?stop|emergency/i);
  });
  it('every reading it refers to exists in both modes, and is the page\'s own object', () => {
    for (const m of [physTwin(LIVE), simTwin(SIM)]) for (const id of ids) for (const r of guideReadings(id, m.parts)) {
      expect(r.reading, `${m.source} ${id} ${r.keys}`).toBeTruthy();
      expect(m.parts.find((p) => p.id === r.part).readings).toContain(r.reading);
    }
  });
});

describe('view state', () => {
  const v0 = { ...X.initialView('balanced'), explore: true };
  it('search finds by name, type, number and purpose, and says when nothing fits', () => {
    const found = (q) => X.searchTree(q).flatMap((g) => g.items).flatMap((i) => [...(i.hit ? [i.id] : []), ...i.children.map((c) => c.id)]);
    expect(found('brushes')).toContain('m-brushes'); expect(found('ADXL345')).toEqual(['accel']); expect(found('ds18b20')).toContain('temp');
    expect(found(String(X.NUMBER.psu))).toContain('psu'); expect(found('zzz')).toEqual([]); expect(X.searchTree('  ')).toBe(X.TREE);
  });
  it('hide, show again, show all; showing a piece brings its hidden component back', () => {
    let v = X.hide(v0, 'motor'); expect(X.isHidden(v, 'm-brushes')).toBe(true); expect(X.isWhole(v)).toBe(false);
    v = X.unhide(v, 'm-brushes'); expect(X.isHidden(v, 'motor')).toBe(false);
    v = X.showAll(X.hide(X.hide(v0, 'ina'), 'hall')); expect(v.hidden).toEqual([]);
  });
  it('selecting an inside part opens the motor, a rig part brings the rig back, a hidden part is shown', () => {
    const inside = X.reveal(v0, 'm-brushes'); expect(inside).toMatchObject({ cutaway: true, subject: 'motor' });
    expect(X.reveal(inside, 'hall')).toMatchObject({ subject: 'rig' });
    expect(X.reveal(X.hide(v0, 'oled'), 'oled').hidden).toEqual([]);
    expect(X.reveal({ ...v0, explode: true }, 'm-brushes')).toMatchObject({ explode: true, cutaway: false, subject: 'rig' });
    expect(X.reveal({ ...v0, explode: true, wiring: false }, 'w-motor')).toMatchObject({ explode: false, wiring: true });
  });
  it('one step back to the whole model from any state, keeping the quality and explore mode', () => {
    const v = X.wholeModel({ ...X.toStep(v0, 'how', 4), hidden: ['ina'], study: 'flow', explodeAmount: 0.3 });
    expect(X.isWhole(v)).toBe(true); expect(v).toMatchObject({ quality: 'balanced', explore: true, explodeAmount: 1 }); expect(v.home).toBe(v0.home + 1);
  });
  it('numbers the top level on the closed rig, and adds the pieces of the component looked at', () => {
    expect(X.numbered(v0, null)).toEqual(X.TOP_LEVEL);
    expect(X.numbered(v0, 'base')).toEqual(expect.arrayContaining(['b-plate', 'b-bracket', 'b-cradle']));
    expect(X.numbered(X.hide(v0, 'ina'), null)).not.toContain('ina');
    expect(X.numbered({ ...v0, explore: false }, null)).toEqual([]);
  });
  it('tour steps name real components and can be visited in any order', () => {
    for (const [name, { steps }] of Object.entries(X.TOURS)) steps.forEach((s, i) => {
      if (s.focus) expect(COMPONENT[s.focus], `${name} ${s.id}`).toBeTruthy();
      const a = X.toStep(v0, name, i), b = X.toStep(X.toStep(v0, name, steps.length - 1), name, i);
      expect(b).toEqual(a);
      if (s.focus) expect(X.reveal(a, s.focus), `${name} ${s.id}`).toMatchObject({ tour: name, step: i, hidden: [] });
      if (name === 'how') expect(S.DEMOS[s.demo], s.id).toBeTypeOf('function');
    });
  });
});

describe('the moving drawings', () => {
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]].map((x) => x + 0);
  const dirOf = (s) => { const a = s.pts[0], b = s.pts[s.pts.length - 1], d = b.map((x, i) => x - a[i]), n = Math.hypot(...d); return d.map((x) => Math.round(x / n) + 0); };
  it('field, current and push obey F = I x B, and the push turns the shaft the way it is drawn', () => {
    const top = cross(S.CURRENT_TOP, S.FIELD_DIR);
    expect(top).toEqual([0, 0, 1]);
    const { streams } = S.DEMOS.force();
    const force = streams.filter((s) => s.color === 'force'), field = streams.filter((s) => s.color === 'field');
    for (const s of field) expect(dirOf(s)).toEqual(S.FIELD_DIR);
    for (const s of force) expect(dirOf(s)).toEqual(s.pts[0][1] > 58 ? top : top.map((x) => -x + 0));
    // a push towards +z above the axis is a positive turn about +x: the direction in which the tour turns the shaft
    expect(cross([0, 1, 0], top)).toEqual(S.TURN_AXIS); expect(S.DEMO_TURN).toBeGreaterThan(0);
    const coil = S.DEMOS.contact().streams[0].pts.map((p, i, a) => [p, a[i + 1]]).filter(([p, q]) => q && Math.abs(p[1] - 58) > 11 && Math.abs(q[1] - 58) > 11 && Math.abs(q[0] - p[0]) > 5);
    for (const [p, q] of coil) expect(Math.sign(q[0] - p[0]), `coil side at y ${p[1]}`).toBe(p[1] > 58 ? S.CURRENT_TOP[0] : -S.CURRENT_TOP[0]);
  });
  it('the current overlay moves only the wires whose current is measured', () => {
    expect(S.flowStreams(null, true)).toEqual([]);
    const of = (a, live) => { const l = S.flowStreams(a, live); return { supply: l.filter((s) => s.gap !== 20), motor: l.filter((s) => s.gap === 20) }; };
    expect(of(1, true).supply.every((s) => s.speed > 0)).toBe(true); expect(of(1, true).motor.every((s) => s.speed === 0 && s.color === 'still')).toBe(true);
    expect(of(4, true).supply[0].speed).toBeGreaterThan(of(1, true).supply[0].speed);
    expect(of(1, false).supply.every((s) => s.speed === 0 && s.color === 'still')).toBe(true); expect(of(0, true).supply.every((s) => s.speed === 0)).toBe(true);
  });
  it('its legend states value, unit, origin and what is missing', () => {
    const current = { key: 'current', value: 0.605, unit: 'A', digits: 3, status: 'ok', prov: 'SIMULATED' };
    expect(studyView('flow', { current })).toMatchObject({ value: 'Supply current 0.605 A (simulated)', animate: true, legend: true });
    expect(studyView('flow', { current: { ...current, prov: 'MEASURED', status: 'stale' } })).toMatchObject({ value: 'Supply current 0.605 A (last received)', animate: false, stale: true });
    expect(studyView('flow', { current: { ...current, value: null, status: 'unavailable' } })).toMatchObject({ value: 'No supply current reading', animate: false, note: expect.stringMatching(/no flow is drawn/) });
    expect(studyView('flow', { current, wires: false }).note).toMatch(/assembled rig/);
  });
  it('every plugged wire has a pin of its own', () => {
    const at = signalWires().flatMap((w) => w.plugs).map((p) => p.map((v) => v.toFixed(1)).join());
    expect(new Set(at).size).toBe(at.length); expect(at.length).toBeGreaterThan(30);
  });
  it('no wire goes through the base plate, and power wires of the two poles do not touch', async () => {
    const { CatmullRomCurve3, Vector3 } = await import('three');
    const pts = (w) => new CatmullRomCurve3(w.pts.map((p) => new Vector3(...p)), false, 'centripetal').getSpacedPoints(160);
    for (const w of [...POWER_WIRES, ...signalWires()]) for (const p of pts(w)) expect(p.y - w.r, w.id).toBeGreaterThan(-0.05);
    for (const p of pts(USB_WIRE)) if (p.z > -110) expect(p.y - USB_WIRE.r, 'usb').toBeGreaterThan(-0.05);
    const red = POWER_WIRES.filter((w) => w.mat === 'wireRed'), black = POWER_WIRES.filter((w) => w.mat === 'wireBlack');
    for (const a of red) for (const b of black) { const B = pts(b); let d = Infinity; for (const p of pts(a)) for (const q of B) d = Math.min(d, p.distanceTo(q)); expect(d, `${a.id} / ${b.id}`).toBeGreaterThan(a.r + b.r - 0.1); }
  });
});

describe('exploring on the page', () => {
  it('opens and closes, lists every component and gives every one a number on the model', async () => {
    await open();
    expect(screen.queryByTestId('twin-tree')).toBeNull();
    click('twin-explore');
    expect(options()).toMatchObject({ explore: true });
    for (const c of COMPONENTS) { expect(t(`twin-tree-${c.id}`)).toHaveTextContent(c.name); expect(t(`t3-num-${c.id}`)).toHaveTextContent(String(X.NUMBER[c.id])); }
    click('twin-explore');
    expect(options()).toMatchObject({ explore: false }); expect(screen.queryByTestId('twin-tree')).toBeNull();
  });

  it('selects from the tree, from a number and from the model, and moves the camera each time', async () => {
    await open(); click('twin-explore');
    click('twin-tree-ina'); expect(last('inspect')[1]).toBe('ina'); expect(t('twin-detail')).toHaveTextContent('Voltage and current');
    click('t3-num-hall'); expect(last('inspect')[1]).toBe('hall'); expect(t('twin-tree-hall')).toHaveAttribute('aria-pressed', 'true');
    act(() => engines[0].opts.onPick('s-magnet', { double: false })); expect(last('inspect')[1]).toBe('s-magnet');
    expect(t('twin-detail')).toHaveTextContent(COMPONENT['s-magnet'].name);
    fireEvent.keyDown(window, { key: 'Escape' }); expect(t('twin-tree-shaft')).toHaveAttribute('aria-pressed', 'true');
  });

  it('search narrows the tree, works by keyboard, and can be cleared', async () => {
    await open(); click('twin-explore');
    const box = t('twin-search');
    fireEvent.change(box, { target: { value: 'commutator' } });
    expect(screen.queryByTestId('twin-tree-psu')).toBeNull(); expect(t('twin-search-count')).toHaveTextContent(/found/);
    fireEvent.keyDown(box, { key: 'ArrowDown' }); expect(document.activeElement).toHaveAttribute('data-row');
    click('twin-tree-m-commutator'); expect(options()).toMatchObject({ cutaway: true, subject: 'motor' });
    fireEvent.keyDown(box, { key: 'Escape' }); expect(box).toHaveValue(''); expect(t('twin-tree-m-commutator')).toHaveAttribute('aria-pressed', 'true');   // clearing keeps the selection
    fireEvent.change(box, { target: { value: 'xyzzy' } }); expect(t('twin-search-count')).toHaveTextContent(/Nothing found/);
  });

  it('isolate, hide, show all and whole model', async () => {
    await open(); click('twin-explore');
    expect(t('t3-isolate')).toBeDisabled(); expect(t('t3-hide')).toBeDisabled();
    click('twin-tree-driver'); click('t3-isolate'); expect(options()).toMatchObject({ isolate: true });
    click('t3-hide'); expect(options()).toMatchObject({ isolate: false, hidden: ['driver'] }); expect(screen.queryByTestId('t3-num-driver')).toBeNull();
    click('twin-eye-ina'); expect(options().hidden).toEqual(['driver', 'ina']); expect(t('t3-show-all')).toHaveTextContent('(2)');
    click('t3-show-all'); expect(options().hidden).toEqual([]);
    click('twin-eye-psu'); click('t3-explode'); click('t3-restore');
    expect(options()).toMatchObject({ hidden: [], explode: false, isolate: false }); expect(last('view')).toEqual(['view', 'iso']); expect(screen.queryByTestId('twin-detail')).toBeNull();
  });

  it('assembled, transparent, cutaway and exploded, with the slider from together to apart', async () => {
    await open(); click('twin-explore');
    click('t3-xray'); expect(options()).toMatchObject({ xray: true });
    click('t3-assembled'); expect(options()).toMatchObject({ xray: false, cutaway: false, explode: false });
    click('t3-cutaway'); expect(options()).toMatchObject({ cutaway: true }); click('t3-assembled');
    click('t3-explode');
    for (const pct of [0, 35, 100]) { fireEvent.change(t('t3-explode-amount'), { target: { value: String(pct) } }); expect(options()).toMatchObject({ explode: true, explodeAmount: pct / 100 }); }
    for (const p of MOTOR_PARTS) expect(t(`t3-part-${p.id}`)).toHaveTextContent(String(X.NUMBER[p.id]));
  });

  it('guided inspection goes one component at a time and ends with the whole model', async () => {
    await open(); click('twin-tour-inspect');
    INSPECT_STEPS.forEach((s, i) => {
      expect(t('t3-tour')).toHaveAttribute('data-step', s.id); expect(t('twin-detail')).toHaveTextContent(COMPONENT[s.id].name); expect(last('setDemo')?.[1] ?? null).toBeNull();
      expect(t('t3-tour-back').disabled).toBe(i === 0);
      click('t3-tour-next');
    });
    expect(screen.queryByTestId('t3-tour')).toBeNull(); expect(X.isWhole(options())).toBe(true); expect(screen.queryByTestId('twin-detail')).toBeNull();
  });

  it('How it works is marked as an illustration at every step, sends its drawing to the engine only, and Escape ends it', async () => {
    const { unmount } = await open(NONE); click('twin-tour-how');
    HOW_STEPS.forEach((s, i) => {
      expect(t('t3-tour-note')).toHaveTextContent('Illustration, not live data'); expect(t('t3-tour-title')).toHaveTextContent(s.title); expect(last('setDemo')[1]).toBe(s.demo);
      if (i < HOW_STEPS.length - 1) click('t3-tour-next');
    });
    expect(last('setMotion')).toEqual(['setMotion', false, null, false]);          // the reported motion is untouched: unknown stays unknown
    fireEvent.keyDown(t('t3-tour'), { key: 'ArrowLeft' }); expect(t('t3-tour')).toHaveAttribute('data-step', HOW_STEPS[HOW_STEPS.length - 2].id);
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('t3-tour')).toBeNull(); expect(last('setDemo')[1]).toBeNull();
    unmount();
  });

  it('the 2D drawing has no explore controls: switching to it ends exploring and any tour', async () => {
    await open(); click('twin-tour-how'); click('twin-view-2d');
    for (const id of ['t3-quick', 'twin-tree', 't3-tour', 'twin-eye-motor']) expect(screen.queryByTestId(id), id).toBeNull();
    fireEvent.change(t('twin-search'), { target: { value: 'hall' } }); expect(t('twin-tree-hall')).toBeInTheDocument(); expect(screen.queryByTestId('twin-eye-hall')).toBeNull();
  });

  it('choosing another component ends a running tour', async () => {
    await open(); click('twin-tour-how'); click('twin-tree-oled');
    expect(screen.queryByTestId('t3-tour')).toBeNull(); expect(last('setDemo')[1]).toBeNull(); expect(t('twin-detail')).toHaveTextContent('OLED');
  });
});

describe('readings on the plain-language card', () => {
  const card = async (snap, id) => { const r = await open(snap); click('twin-explore'); const p = COMPONENT[id].parent; if (p) click(`twin-tree-${p}`); click(`twin-tree-${id}`); return r; };
  it('live: value, unit and where it comes from; for an inside part only as a hint', async () => {
    await card(LIVE, 'hall'); expect(t('twin-guide-reads')).toHaveTextContent(/1210/); expect(t('twin-guide-status')).toHaveTextContent(/wiring and the position on the rig are not verified/);
    click('twin-tree-motor'); click('twin-tree-m-brushes');
    expect(t('twin-guide-reads')).toHaveTextContent(/hint, not proof/); expect(within(t('twin-guide-reads')).getAllByRole('button').length).toBeGreaterThan(0);
  });
  it('stale: marked as such', async () => { await card(STALE, 'hall'); expect(t('twin-guide-reads')).toHaveTextContent(/stale/i); expect(last('setMotion')[1]).toBe(false); });
  it('no device: unavailable, no number, no switch to simulation', async () => {
    await card(NONE, 'ina');
    expect(t('twin-guide-reads')).toHaveTextContent('UNAVAILABLE'); expect(t('twin-guide-reads').textContent).not.toMatch(/\d/);
    expect(t('twin-page')).toHaveAttribute('data-source', expect.not.stringMatching(/simulation/i));
  });
  it('exploring sends no request that could change anything', async () => {
    await open(); fetch.mockClear();
    for (const id of ['twin-explore', 'twin-tree-driver', 't3-isolate', 't3-hide', 't3-show-all', 't3-explode', 't3-cutaway', 't3-study-flow', 't3-restore', 'twin-tour-how', 't3-tour-next', 't3-tour-end', 'twin-tour-inspect', 't3-tour-end']) click(id);
    expect(fetch.mock.calls.filter(([, o]) => o?.method && o.method !== 'GET')).toEqual([]);
  });
});

it('the rig pieces have a parent that is drawn', () => { for (const p of RIG_PARTS) expect(COMPONENT[p.parent], p.id).toBeTruthy(); });
