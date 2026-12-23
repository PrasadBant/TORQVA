// @vitest-environment node
// Graphics quality presets (pin3d/quality.js) and the wire colour convention (pinStyle.js signalCategory).
import { describe, expect, it } from 'vitest';
import { AUTO, AutoQuality, QUALITY_KEYS, QUALITY_PRESETS, QUALITY_STORAGE_KEY, readQuality, resolvePreset, writeQuality } from '../hardware/pin3d/quality.js';
import { CATEGORY_ORDER, SIGNAL_CATEGORY, signalCategory } from '../hardware/pinStyle.js';

const memStore = () => { const d = {}; return { getItem: (k) => (k in d ? d[k] : null), setItem: (k, v) => { d[k] = String(v); }, d }; };
const run = (a, n, dt, t0) => { let t = t0; for (let i = 0; i < n; i += 1) { t += dt; a.frame(dt, t); } return t; };

describe('quality presets', () => {
  it('offers Auto, Performance, Balanced and Ultra; each concrete preset only changes resolution and shadows', () => {
    expect(QUALITY_KEYS).toEqual(['auto', 'performance', 'balanced', 'ultra']);
    Object.values(QUALITY_PRESETS).forEach((p) => expect(Object.keys(p).sort()).toEqual(['hint', 'key', 'label', 'ratioCap', 'shadowMap', 'shadowRadius']));
    expect(QUALITY_PRESETS.performance.ratioCap).toBeLessThan(QUALITY_PRESETS.balanced.ratioCap);
    expect(QUALITY_PRESETS.balanced.shadowMap).toBeLessThan(QUALITY_PRESETS.ultra.shadowMap);
  });

  it('persists the choice and tolerates a missing, foreign or failing storage', () => {
    const s = memStore();
    expect(readQuality(s)).toBe('auto');
    writeQuality(s, 'ultra'); expect(s.d[QUALITY_STORAGE_KEY]).toBe('ultra'); expect(readQuality(s)).toBe('ultra');
    writeQuality(s, 'bogus'); expect(readQuality(s)).toBe('ultra');
    s.d[QUALITY_STORAGE_KEY] = 'nonsense'; expect(readQuality(s)).toBe('auto');
    expect(readQuality(null)).toBe('auto');
    expect(readQuality({ getItem: () => { throw new Error('blocked'); } })).toBe('auto');
    expect(() => writeQuality({ setItem: () => { throw new Error('blocked'); } }, 'balanced')).not.toThrow();
  });

  it('Auto starts at Balanced, never chooses Ultra, steps down only after a sustained slow run', () => {
    const a = new AutoQuality();
    expect(resolvePreset('auto', a).key).toBe('balanced');
    let t = run(a, AUTO.downFrames - 5, 40, 0);
    expect(a.level).toBe('balanced');                                // not yet sustained
    t = run(a, 40, 40, t);
    expect(a.level).toBe('performance');
    run(a, 2000, 5, t); expect(['performance', 'balanced']).toContain(a.level);
  });

  it('has hysteresis: no step up before the cool-down, even when fast; a pause is not a measurement', () => {
    const a = new AutoQuality();
    let t = run(a, AUTO.downFrames + 40, 40, 0);
    expect(a.level).toBe('performance'); const changes = a.changes;
    t = run(a, AUTO.upFrames + 20, 5, t);                            // fast, but only ~1.8 s after the change: stays
    expect(a.level).toBe('performance'); expect(a.changes).toBe(changes);
    a.frame(5000, t + 5000);                                          // a hidden-tab pause: ignored
    t = run(a, AUTO.upFrames + 20, 70, t + AUTO.coolMs);              // after the cool-down, still fast enough? 70 ms frames are slow: no step up
    expect(a.level).toBe('performance');
    a.idle(); t = run(a, AUTO.upFrames + 20, 5, t + AUTO.coolMs);
    expect(a.level).toBe('balanced');
  });

  it('a mid-range frame time (between the thresholds) never changes anything', () => {
    const a = new AutoQuality(); run(a, 5000, (AUTO.slowMs + AUTO.fastMs) / 2, 0); expect(a.changes).toBe(0);
  });
});

describe('the wire colour convention', () => {
  it('follows the studio table: red power, black ground, yellow PWM, green SDA, blue SCL, purple SPI, orange digital', () => {
    expect(signalCategory({ kind: 'power' }).key).toBe('power');
    expect(signalCategory({ kind: 'ground' }).key).toBe('ground');
    expect(signalCategory({ kind: 'motor_power' }).key).toBe('motor_power');
    expect(signalCategory({ class: 'pwm', signal: 'RPWM' }).key).toBe('pwm');
    expect(signalCategory({ class: 'i2c', signal: 'SDA', pin_name: 'INA_SDA' }).key).toBe('sda');
    expect(signalCategory({ cls: 'i2c', signal: 'SCL', pinName: 'ADXL_SCL' }).key).toBe('scl');
    expect(signalCategory({ class: 'spi', signal: 'MOSI' }).key).toBe('spi');
    expect(signalCategory({ class: 'pulse', signal: 'OUT' }).key).toBe('digital');
    expect(signalCategory({ class: 'gpio_out', signal: 'LED1' }).key).toBe('digital');
    expect(signalCategory({ class: 'i2s', signal: 'WS' }).key).toBe('i2s');
    expect(signalCategory({ class: 'onewire', signal: 'DQ' }).key).toBe('onewire');
  });

  it('every category has a text tag and a distinct colour, so nothing depends on colour alone', () => {
    const cats = CATEGORY_ORDER.map((k) => SIGNAL_CATEGORY[k]);
    expect(cats).toHaveLength(Object.keys(SIGNAL_CATEGORY).length);
    cats.forEach((c) => { expect(c.tag).toBeTruthy(); expect(c.hex).toMatch(/^#[0-9a-f]{6}$/i); });
    expect(new Set(cats.map((c) => c.hex)).size).toBe(cats.length);
  });
});
