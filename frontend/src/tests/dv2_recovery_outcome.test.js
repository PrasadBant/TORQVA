// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { OUTCOME_WORD, nextStep } from '../pages/recovery/outcome.js';

describe('Page 6 outcome routing', () => {
  it('a failed outcome never routes to learning; it goes back to the cause and offers another action', () => {
    for (const v of ['NOT_RECOVERED', 'DETERIORATED', 'RECURRING']) {
      const n = nextStep(v);
      expect(n.route).toBe('tests');
      expect(n.route).not.toBe('learning');
      expect(n.secondary.map((s) => s.route)).toEqual(['interventions']);
    }
  });

  it('only a verified RECOVERED outcome leads to learning', () => {
    expect(nextStep('RECOVERED').route).toBe('learning');
    for (const v of Object.keys(OUTCOME_WORD).filter((k) => k !== 'RECOVERED')) {
      expect(nextStep(v).route).not.toBe('learning');
      expect((nextStep(v).secondary || []).every((s) => s.route !== 'learning')).toBe(true);
    }
  });

  it('improved, partial and early results keep monitoring; inconclusive ones verify again and never read as success', () => {
    for (const v of ['IMPROVED', 'PARTIAL_RECOVERY', 'EARLY_IMPROVEMENT', 'MONITORING']) expect(nextStep(v).kind).toBe('verify');
    for (const v of ['INCONCLUSIVE', 'NOT_COMPARABLE', 'INSUFFICIENT_EVIDENCE']) {
      expect(nextStep(v).kind).toBe('verify');
      expect(OUTCOME_WORD[v]).toMatch(/Inconclusive/);
    }
  });

  it('with no recorded action the next step is to choose one', () => {
    expect(nextStep('WAITING_FOR_INTERVENTION').route).toBe('interventions');
    expect(nextStep('RECOVERED', { hasAction: false }).route).toBe('interventions');
  });

  it('every outcome the brief names has its own wording, and improved is never called recovered', () => {
    for (const w of ['Recovered', 'Improved', 'Partially recovered', 'Not recovered', 'Deteriorated', 'Recurring']) expect(Object.values(OUTCOME_WORD)).toContain(w);
    expect(OUTCOME_WORD.IMPROVED).not.toMatch(/recovered/i);
    expect(OUTCOME_WORD.MONITORING).toBe('Monitoring');
  });
});
