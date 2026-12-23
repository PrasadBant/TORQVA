// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { CAUSE_STATUS_KEY, MATRIX_LEGEND, causeStatus, cellState } from '../pages/investigation/causeStatus.js';

describe('Page 4 status vocabulary', () => {
  it('maps every backend status to one of the five specified words, and only CONFIRMED reads as confirmed', () => {
    const want = { SUSPECTED: 'Suspected', SUPPORTED: 'Supported', STRONGLY_SUPPORTED: 'Supported (strong)', CONFIRMED: 'Confirmed', CONTRADICTED: 'Contradicted', INSUFFICIENT_EVIDENCE: 'Insufficient evidence', UNRESOLVED: 'Insufficient evidence' };
    for (const [k, v] of Object.entries(want)) expect(causeStatus(k).label).toBe(v);
    for (const k of Object.keys(want)) if (k !== 'CONFIRMED') expect(causeStatus(k).label).not.toMatch(/^Confirmed/);
    expect(CAUSE_STATUS_KEY.map((k) => k.label)).toEqual(['Suspected', 'Supported', 'Confirmed', 'Contradicted', 'Insufficient evidence']);
  });
  it('says a strong or plain support is not confirmation', () => {
    expect(causeStatus('STRONGLY_SUPPORTED').meaning).toMatch(/not confirmed/i);
    expect(causeStatus('SUPPORTED').meaning).toMatch(/not a finding/i);
    expect(causeStatus('CONFIRMED').meaning).toMatch(/documented/i);
  });
  it('shows an unknown status as received, without a claim', () => {
    const u = causeStatus('RETIRED_BY_X');
    expect(u.known).toBe(false);
    expect(u.label).toBe('Retired by x');
    expect(causeStatus(null).label).toBe('Not assessed');
  });
  it('explains every matrix cell state and never calls missing a contradiction', () => {
    for (const s of ['SUPPORTS', 'CONTRADICTS', 'NEUTRAL', 'MISSING', 'UNAVAILABLE', 'LOW_QUALITY', 'CONTEXT_DEPENDENT', 'PARTIALLY_SUPPORTS']) expect(cellState(s).meaning.length).toBeGreaterThan(10);
    expect(cellState('MISSING').meaning).toMatch(/not a contradiction/i);
    expect(cellState('UNAVAILABLE').meaning).toMatch(/never treated as normal or as a contradiction/i);
    expect(MATRIX_LEGEND).toHaveLength(4);
    expect(MATRIX_LEGEND.find((k) => k.u === null).meaning).toMatch(/not a contradiction/i);
  });
});
