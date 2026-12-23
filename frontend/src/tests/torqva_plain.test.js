// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { plainText, plainify, plainifyJson, plainLabel } from '../shared/plain.js';

describe('product wording for backend text', () => {
  it('replaces internal layer ids in prose with the product names', () => {
    expect(plainText('C5 decides from fresh windows after the ack.')).toBe('Recovery Verification decides from fresh windows after the ack.');
    expect(plainText('C2 predictions are conditional on a ranking')).toBe('predictions are conditional on a ranking');
    expect(plainText('No C2/C4 study result found')).toBe('No prediction and diagnostic-test study result found');
    expect(plainText('refused by the C3 path: stale')).toBe('refused by the analyst approval path: stale');
  });
  it('never touches identifiers, keys or text without a layer id', () => {
    expect(plainText('C1')).toBe('C1');
    expect(plainText('C12 bearing')).toBe('C12 bearing');
    const v = plainify({ layers: { C1: { status: 'NOT AVAILABLE', reason: 'C1 needs vibration RMS' } }, layer: 'C2', n: 3 });
    expect(Object.keys(v.layers)).toEqual(['C1']);
    expect(v.layer).toBe('C2');
    expect(v.n).toBe(3);
    expect(v.layers.C1.reason).toBe('Anomaly Detection needs vibration RMS');
  });
});

describe('identifiers shown as labels', () => {
  it('turns audit event kinds into words with product names, in either case', () => {
    expect(plainLabel('c2_ranking')).toBe('Failure Prediction ranking');
    expect(plainLabel('C5_verdict')).toBe('Recovery verdict');
    expect(plainLabel('c1')).toBe('Anomaly Detection');
    expect(plainLabel('commissioning_enabled')).toBe('Commissioning enabled');
    expect(plainLabel('rc1_x')).toBe('Rc1 x');                 // not a layer id: unchanged apart from the spacing
    expect(plainLabel(null)).toBe('');
  });
});

describe('plainify copy-on-write fast path', () => {
  it('returns identical references without cloning when no prose contains layer tags', () => {
    const payload = {
      series: [[1, 1200], [2, 1250], [3, null]],
      meta: { layer: 'C1', status: 'OK', note: 'Motor speed nominal' },
    };
    const out = plainify(payload);
    expect(out).toBe(payload);
    expect(out.series).toBe(payload.series);
    expect(out.meta).toBe(payload.meta);
  });

  it('clones only the changed branch and preserves sibling references when a tag is present', () => {
    const bigArray = Array.from({ length: 100 }, (_, i) => [i, i * 10]);
    const payload = {
      series: bigArray,
      summary: { note: 'C1 score elevated' },
    };
    const out = plainify(payload);
    expect(out).not.toBe(payload);
    expect(out.series).toBe(bigArray);
    expect(out.summary.note).toBe('anomaly severity elevated');
  });

  it('plainifyJson skips tree traversal when raw JSON has no layer tags and rewrites when present', () => {
    const clean = plainifyJson('{"series":[[1,100]],"note":"healthy"}');
    expect(clean).toEqual({ series: [[1, 100]], note: 'healthy' });
    const tagged = plainifyJson('{"note":"C5 verdict ok"}');
    expect(tagged).toEqual({ note: 'recovery verdict ok' });
  });
});
