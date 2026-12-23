// @vitest-environment node
// Chart axis and number display: a reading that rounds to zero never prints a sign, and a nearly flat trace never gets several ticks that print the same number.
import { describe, it, expect } from 'vitest';
import { fixed, axisScale } from '../shared/charts.jsx';
import { fmt } from '../components/components.jsx';

describe('number display', () => {
  it('never prints -0 for a value that rounds to zero, and keeps real negatives', () => {
    expect(fixed(-0.001, 2)).toBe('0.00');
    expect(fmt(-0.0004, 2)).toBe('0.00');
    expect(fixed(-0.02, 2)).toBe('-0.02');
    expect(fmt(-1.5, 1)).toBe('-1.5');
    expect(fmt(null)).toBe('—');
  });
});

describe('axisScale', () => {
  const printed = (digits, rows) => { const s = axisScale(rows, ['v'], digits); return s.ticks.map((t) => fixed(t, digits, true)); };
  it('prints distinct tick labels for a flat or almost flat trace', () => {
    for (const rows of [[{ v: 0 }, { v: 0 }], [{ v: -0.004 }, { v: 0.001 }], [{ v: 25.7 }, { v: 25.9 }], [{ v: 0.3 }, { v: 0.31 }]]) {
      const labels = printed(2, rows);
      expect(new Set(labels).size).toBe(labels.length);
    }
  });
  it('covers the data and ignores gaps', () => {
    const s = axisScale([{ v: 1.2 }, { v: null }, { v: 7.9 }], ['v'], 1);
    expect(s.domain[0]).toBeLessThanOrEqual(1.2);
    expect(s.domain[1]).toBeGreaterThanOrEqual(7.9);
  });
  it('leaves the default when nothing is finite', () => {
    expect(axisScale([{ v: null }], ['v'], 2)).toEqual({});
    expect(axisScale(undefined, ['v'], 2)).toEqual({});
  });
});
