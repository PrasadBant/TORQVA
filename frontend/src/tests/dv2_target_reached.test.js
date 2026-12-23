// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { TARGET_BAND, deviationOf, deviationText, sustainedAtTarget, targetBand, windowAtTarget } from '../shared/targetReached.js';

describe('the reached band: the larger of 2 % of the target and the controller exit band (deadband 0.4 % clamped 3..12 rpm, plus 50 % hysteresis)', () => {
  it('values', () => {
    expect(targetBand(1000)).toBe(20);
    expect(targetBand(1480)).toBeCloseTo(29.6, 5);
    expect(targetBand(3000)).toBe(60);
    expect(targetBand(500)).toBe(10);
    expect(targetBand(100)).toBe(4.5);        // deadband floor 3 rpm x 1.5
    expect(targetBand(-1000)).toBe(20);
    expect(targetBand('x')).toBeNull();
  });
  it('is never looser than the figure it replaced at the speeds this rig runs, and never below the controller\'s own exit band', () => {
    for (const t of [100, 500, 1000, 1480, 2400, 3000]) {
      expect(targetBand(t)).toBeLessThan(Math.max(40, 0.03 * t));
      const db = Math.min(12, Math.max(3, t * 0.004));
      expect(targetBand(t)).toBeGreaterThanOrEqual(db * 1.5);
    }
  });
});

describe('deviation', () => {
  it('signed, in rpm and percent, against the band', () => {
    expect(deviationOf(1000, 1036)).toMatchObject({ deltaRpm: 36, band: 20, within: false });
    expect(deviationOf(1000, 975)).toMatchObject({ deltaRpm: -25, within: false });
    expect(deviationOf(1000, 1019.9).within).toBe(true);
    expect(deviationOf(1000, null)).toBeNull();
    expect(deviationOf(0, 5).deltaPct).toBeNull();
  });
  it('is written out in full', () => {
    expect(deviationText(deviationOf(1000, 1036))).toBe('Requested 1000 rpm, measured 1036 rpm, deviation +36 rpm (+3.6 %); reached means within ±20 rpm and staying there.');
    expect(deviationText(deviationOf(1000, 975))).toContain('deviation −25 rpm (−2.5 %)');
  });
});

describe('sustained', () => {
  const at = (rpm, ago) => ({ t: 10_000 - ago, rpm });
  it('needs at least 3 fresh samples spanning at least 2 s, all inside the band', () => {
    expect(sustainedAtTarget([at(1001, 2400), at(999, 1200), at(1002, 0)], 1000, 10_000).sustained).toBe(true);
    expect(sustainedAtTarget([at(1001, 1200), at(999, 600), at(1002, 0)], 1000, 10_000)).toMatchObject({ sustained: false, reason: 'not enough fresh readings yet' });
    expect(sustainedAtTarget([at(1001, 0), at(1000, 0)], 1000, 10_000).sustained).toBe(false);
    expect(sustainedAtTarget(null, 1000, 10_000).sustained).toBe(false);
  });
  it('one sample outside the band inside the window defeats it; an old one does not', () => {
    expect(sustainedAtTarget([at(1050, 2400), at(1001, 1200), at(1000, 0)], 1000, 10_000).sustained).toBe(false);
    expect(sustainedAtTarget([at(1050, 3500), at(1001, 2400), at(1000, 1200), at(1002, 0)], 1000, 10_000).sustained).toBe(true);
  });
  it('polling every 3 s widens the window to about three polls, and still refuses a speed that has not stayed', () => {
    const polled = [at(1002, 9000), at(1001, 6000), at(1003, 3000), at(1001, 0)];
    expect(sustainedAtTarget(polled, 1000, 10_000)).toMatchObject({ sustained: true, n: 3 });          // the last three polls
    expect(sustainedAtTarget([at(1002, 9000), at(1060, 6000), at(1003, 3000), at(1001, 0)], 1000, 10_000).sustained).toBe(false);     // a 1,060 reading among the last three polls
    expect(sustainedAtTarget([at(1001, 3000), at(1001, 0)], 1000, 10_000).sustained).toBe(false);                                     // two polls are not three samples
  });
  it('ignores garbage samples', () => {
    expect(sustainedAtTarget([{ t: 1, rpm: NaN }, { t: 'x', rpm: 1 }, null], 1000, 10_000).n).toBe(0);
  });
  it('the window constants are the documented ones', () => {
    expect(TARGET_BAND).toMatchObject({ sustainSeconds: 3, minSamples: 3, minSpanSeconds: 2, fractionOfTarget: 0.02 });
  });
});

describe('a window summarised by median and spread', () => {
  it('reached only when inside the band and not itself still moving', () => {
    expect(windowAtTarget(1000, 1004, 3)).toMatchObject({ within: true, settled: true, reached: true });
    expect(windowAtTarget(1000, 1004, 180)).toMatchObject({ within: true, settled: false, reached: false });
    expect(windowAtTarget(1000, 1036, 3)).toMatchObject({ within: false, reached: false });
    expect(windowAtTarget(1000, 1004, undefined).reached).toBe(true);     // no spread reported: the median alone is judged, as before
  });
});
