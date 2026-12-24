// Digital Twin views: the remembered quality choice, the motor part panel (no value of its own), the study legends for current, stale and missing
// readings, presentation mode giving everything back, and the toolbar menus by keyboard. The 3D engine is mocked.
import React from 'react';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { render, screen, fireEvent, act, within, cleanup } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach, afterEach } from 'vitest';

const engines = [];
vi.mock('../shared/twin3d/engine.js', () => {
  class FakeEngine {
    constructor(opts) {
      this.opts = opts; this.calls = []; engines.push(this);
      for (const m of ['setSelection', 'setMotion', 'setIndicators', 'setStates', 'setOptions', 'setStudy', 'setTheme', 'setHover', 'invalidate', 'requestProjection', 'view', 'fit', 'focus', 'nudge', 'settle', 'restoreCamera', 'setDemo', 'inspect', 'reframe']) this[m] = (...a) => this.calls.push([m, ...a]);
      this.cameraState = () => ({ mark: 'before presentation' });
      this.sectionDefault = () => 0.5; this.snapshot = () => null; this.dispose = () => {};
      opts.onStatus?.('ready');
    }
  }
  return { TwinEngine: FakeEngine, PRESETS: { iso: { label: 'Isometric' }, front: { label: 'Front' } } };
});

const { default: Viewport } = await import('../shared/twin3d/viewport.jsx');
const { studyView } = await import('../shared/twin3d/viewModes.js');
const { PhysTwinPage } = await import('../pages/physical/twin.jsx');
const { QUALITY_KEY, readQuality } = await import('../shared/twin3d/presets.js');
const { MOTOR_PARTS } = await import('../shared/twinParts.js');
const { initialView } = await import('../shared/twinExplore.js');
/** The viewport with the view state its page owns. */
const TwinViewport = (props) => { const [opts, setOpts] = React.useState(() => initialView(readQuality())); return <Viewport opts={opts} setOpts={setOpts} {...props} />; };

const housing = { key: 'housing', value: 31.4, unit: '°C', digits: 1, status: 'ok', prov: 'SIMULATED' };
const vib = { key: 'vib_rms', value: 0.07, unit: 'g', digits: 3, status: 'ok', prov: 'SIMULATED' };
const base = { items: [], motion: { spinning: true, rpm: 1500 }, freshness: 'live', source: 'SIMULATION', alerts: [], selected: null, onSelect: () => {}, housing, vib };
const last = (name) => engines[0].calls.filter(([n]) => n === name).pop();
const options = () => last('setOptions')[1];

beforeEach(() => { engines.length = 0; localStorage.clear(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('quality choice', () => {
  it('starts from the remembered preset, stores a new one, and sends no old quality switches', () => {
    localStorage.setItem(QUALITY_KEY, 'high');
    const { unmount } = render(<TwinViewport {...base} />);
    expect(options()).toMatchObject({ quality: 'high' });
    fireEvent.click(screen.getByTestId('t3-quality-eco'));
    expect(options()).toMatchObject({ quality: 'eco' });
    expect(options()).not.toHaveProperty('lowPower'); expect(options()).not.toHaveProperty('ultra');
    expect(localStorage.getItem(QUALITY_KEY)).toBe('eco');
    unmount(); engines.length = 0;
    render(<TwinViewport {...base} />);
    expect(options()).toMatchObject({ quality: 'eco' });
  });
});

describe('studies restate one reading each', () => {
  it('current, stale and missing: what is said, and when the model may shake', () => {
    expect(studyView('thermal', { housing }).value).toBe('Housing sensor: 31.4 °C (simulated)');
    expect(studyView('thermal', { housing: { ...housing, prov: 'MEASURED', status: 'stale' } }).value).toBe('Housing sensor: 31.4 °C (last received)');
    const none = studyView('thermal', { housing: { ...housing, value: null, status: 'unavailable' } });
    expect(none.value).toBe('No housing temperature: nothing is coloured'); expect(none.marker).toBeNull(); expect(none.engine.housingC).toBeNull();
    expect(studyView('thermal', { housing: { ...housing, value: 95 } })).toMatchObject({ marker: 1, value: 'Housing sensor: 95.0 °C (simulated)' });
    expect(studyView('vibration', { vib, spinning: true })).toMatchObject({ animate: true, note: null, value: 'Vibration RMS 0.070 g (simulated)' });
    expect(studyView('vibration', { vib: { ...vib, status: 'stale' }, spinning: true })).toMatchObject({ animate: false, note: expect.stringMatching(/not current/) });
    expect(studyView('vibration', { vib, spinning: false }).animate).toBe(false);
    expect(studyView('vibration', { vib, spinning: true, reduced: true }).note).toMatch(/reduced motion/);
    expect(studyView('vibration', { spinning: true })).toMatchObject({ animate: false, value: 'No vibration RMS value' });
  });

  it('the legend says it, the engine gets the reading, and one click closes it', () => {
    render(<TwinViewport {...base} />);
    expect(screen.queryByTestId('t3-study')).toBeNull();
    fireEvent.click(screen.getByTestId('t3-study-thermal'));
    expect(options()).toMatchObject({ study: 'thermal' });
    expect(last('setStudy')[1]).toEqual({ housingC: 31.4, housingState: 'ok', vibG: 0.07, vibState: 'ok', amps: null, ampsState: 'unavailable' });
    expect(screen.getByTestId('t3-study')).toHaveTextContent(/it is not a temperature field and internal parts are not measured/);
    fireEvent.click(screen.getByTestId('t3-study-close'));
    expect(options()).toMatchObject({ study: null });
    fireEvent.click(screen.getByTestId('t3-study-vibration'));
    expect(screen.getByTestId('t3-study')).toHaveTextContent(/not a measured displacement/);
  });
});

describe('presentation view', () => {
  it('shows the model alone at cinematic quality and gives options, camera and quality choice back', () => {
    render(<div><TwinViewport {...base} /></div>);
    fireEvent.click(screen.getByTestId('t3-explode'));
    fireEvent.click(screen.getByTestId('t3-study-thermal'));
    const before = options();
    fireEvent.click(screen.getByTestId('t3-present'));
    expect(options()).toMatchObject({ quality: 'cinematic', grid: false, markers: false, overlays: false, study: null, explode: true, turntable: false });
    expect(screen.getByTestId('t3-caption')).toHaveTextContent('3D render, not a photograph. Drawn from the motor type, not measured on this rig.');
    expect(screen.queryByTestId('t3-part-m-can')).toBeNull();
    fireEvent.click(screen.getByTestId('t3-present-rotate'));
    expect(options()).toMatchObject({ turntable: true });
    fireEvent.keyDown(screen.getByTestId('t3-present-exit'), { key: 'Escape' });
    expect(screen.queryByTestId('t3-present-exit')).toBeNull();
    expect(options()).toEqual(before);
    expect(last('restoreCamera')[1]).toEqual({ mark: 'before presentation' });
    expect(localStorage.getItem(QUALITY_KEY)).toBeNull();
  });
});

describe('toolbar menus', () => {
  it('open with focus inside, move with the arrows, close with Escape back to the button or with a press outside', () => {
    const escaped = vi.fn();
    window.addEventListener('keydown', escaped);
    render(<TwinViewport {...base} />);
    const btn = screen.getByTestId('t3-menu-quality');
    expect(btn).toHaveAttribute('aria-expanded', 'false'); expect(btn).toHaveAttribute('aria-haspopup', 'menu');
    fireEvent.click(btn);
    expect(btn).toHaveAttribute('aria-expanded', 'true');
    expect(document.activeElement).toBe(screen.getByTestId('t3-quality-balanced'));
    fireEvent.keyDown(document.activeElement, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(screen.getByTestId('t3-quality-high'));
    fireEvent.keyDown(document.activeElement, { key: 'Escape' });
    expect(btn).toHaveAttribute('aria-expanded', 'false'); expect(document.activeElement).toBe(btn);
    expect(escaped.mock.calls.filter(([e]) => e.key === 'Escape')).toEqual([]);              // the page's part selection is not cleared by closing a menu
    fireEvent.click(btn);
    act(() => { document.body.dispatchEvent(new Event('pointerdown', { bubbles: true })); });
    expect(btn).toHaveAttribute('aria-expanded', 'false');
    window.removeEventListener('keydown', escaped);
  });

  it('labels the outside of the closed motor and every part once it is opened, and picking one selects it', () => {
    const onSelect = vi.fn();
    render(<TwinViewport {...base} onSelect={onSelect} />);
    expect(screen.queryByTestId('t3-part-m-brushes')).toBeNull();
    fireEvent.click(screen.getByTestId('t3-subject-motor'));
    expect(options()).toMatchObject({ subject: 'motor' });
    expect(screen.getByTestId('t3-part-m-ring')).toBeInTheDocument();
    expect(screen.queryByTestId('t3-part-m-brushes')).toBeNull();                // hidden inside the closed casing: no tag that points at the casing instead
    fireEvent.click(screen.getByTestId('t3-cutaway'));
    for (const p of MOTOR_PARTS) expect(screen.getByTestId(`t3-part-${p.id}`)).toHaveAccessibleName(`Motor part: ${p.name}`);
    fireEvent.click(screen.getByTestId('t3-part-m-brushes'));
    expect(onSelect).toHaveBeenLastCalledWith('m-brushes');
  });
});

describe('motor part panel', () => {
  const DISCONNECTED = { connection: 'DISCONNECTED', handshake: false, origin: 'none', telemetry_fresh: false, values: {}, control_blockers: [], analysis: { layers: {} } };

  it('describes the part, shows only related sensor readings (none invented) and steps back with Escape', () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) })));
    render(<PhysTwinPage stream={{ snap: DISCONNECTED, unreachable: false }} go={() => {}} />);
    for (const p of MOTOR_PARTS) expect(screen.queryByRole('button', { name: p.name, pressed: false })).toBeNull();   // not among the part chips
    fireEvent.change(screen.getByTestId('twin-search'), { target: { value: 'windings' } });
    fireEvent.click(screen.getByTestId('twin-tree-m-windings'));
    const d = screen.getByTestId('twin-detail');
    for (const t of ['How it works', 'Why it matters', 'Signs of trouble', 'Material', 'How the shape is drawn', 'Not measured on this unit', 'No evidence names the motor or the shaft']) expect(d).toHaveTextContent(t);
    expect(within(d).getByTestId('twin-guide-reads')).toHaveTextContent('UNAVAILABLE');
    expect(d.textContent).not.toMatch(/\d(\.\d+)?\s?(°C|%|g\b|rpm|A\b|V\b)|healthy|probability/i);
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(within(screen.getByTestId('twin-detail')).getByText('DC motor')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('twin-detail')).toBeNull();
    fireEvent.change(screen.getByTestId('twin-search'), { target: { value: 'm-can' } });
    fireEvent.click(screen.getByTestId('twin-tree-m-can'));
    fireEvent.click(screen.getByTestId('twin-back-rig'));
    expect(screen.queryByTestId('twin-detail')).toBeNull();
  });
});

describe('source guard', () => {
  it('the new view modules fetch and send nothing', () => {
    const dir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'shared', 'twin3d');
    for (const f of ['viewModes.js', 'PartCard.jsx', 'TourCard.jsx', 'streams.js', 'wires.js', '../twinExplore.js', '../twinGuide.js', '../twinExplorer.jsx']) {
      const src = fs.readFileSync(path.join(dir, f), 'utf8');
      expect(src, f).not.toMatch(/\bfetch\(|WebSocket|XMLHttpRequest|sendBeacon|EventSource|api\.\w+\(/);
    }
  });
});
