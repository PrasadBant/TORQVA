// User-facing wording for text the backend writes. The backend's messages (reasons, notes, summaries, limitations) still name its internal
// layers C1–C6; the interface never shows those identifiers. Only prose is rewritten: a string must contain a space, so bare keys and
// values such as 'C1' (layer ids the code matches on) are never touched, and object keys are left as they are.

const NAMES = { 1: 'Anomaly Detection', 2: 'Failure Prediction', 3: 'Action Recommendations', 4: 'Diagnostic Investigation', 5: 'Recovery Verification', 6: 'Continuous Intelligence' };
// Phrases that read better than a plain substitution, applied first.
const PHRASES = [
  [/\bC2\s*\/\s*C4\b/g, 'prediction and diagnostic-test'],
  [/\bC1\s*\/\s*C2\b/g, 'anomaly detection and prediction'],
  [/\bC1 score\b/g, 'anomaly severity'],
  [/\bC1 threshold\b/g, 'anomaly threshold'],
  [/\bC2 predictions\b/g, 'predictions'],
  [/\bC2 prediction\b/g, 'prediction'],
  [/\bC2's\b/g, "the predictor's"],
  [/\bC2 predictor\b/g, 'predictor'],
  [/\bC5 recovery\b/g, 'recovery'],
  [/\bC5 verdict\b/g, 'recovery verdict'],
  [/\bthe C3 analyst path\b/g, 'the analyst approval path'],
  [/\bthe C3 path\b/g, 'the analyst approval path'],
];
const ID = /\bC([1-6])\b/g;
const HAS_TAG = /\bC[1-6]\b/;

/** One string in plain product language. Strings without a space (identifiers) are returned unchanged. */
export function plainText(s) {
  if (typeof s !== 'string' || !s.includes(' ') || !s.includes('C') || !HAS_TAG.test(s)) return s;
  let out = s;
  for (const [re, to] of PHRASES) out = out.replace(re, to);
  return out.replace(ID, (_, n) => NAMES[n]);
}

/** An identifier shown as a label (an audit event kind such as "c2_ranking"): words, first letter capitalised, any layer id written as its
 *  product name ("Failure Prediction ranking"). Use only for display; the identifier itself is never changed. */
export function plainLabel(k) {
  const words = String(k ?? '').replaceAll('_', ' ').trim().replace(/\b[cC]([1-6])\b/g, 'C$1');
  const out = plainText(`${words} `).trim();
  return out ? out[0].toUpperCase() + out.slice(1) : out;
}

/** Fast pre-check on raw JSON text so large payloads without layer identifiers avoid traversing the parsed object tree. */
export function hasPlainTags(raw) {
  return typeof raw === 'string' && ((raw.includes('C') && HAS_TAG.test(raw)) || raw.includes('\\u0043') || raw.includes('\\u0063'));
}

/** Parses a JSON string and only runs plainify when the raw payload can contain a layer identifier. */
export function plainifyJson(raw) {
  const parsed = JSON.parse(raw);
  return hasPlainTags(raw) ? plainify(parsed) : parsed;
}

/** A parsed API response with every prose string rewritten by plainText. Uses copy-on-write so payloads without layer prose avoid cloning arrays/objects. */
export function plainify(v) {
  if (v === null || typeof v !== 'object') return typeof v === 'string' ? plainText(v) : v;
  if (Array.isArray(v)) {
    let copy = null;
    for (let i = 0; i < v.length; i += 1) {
      const orig = v[i];
      const next = plainify(orig);
      if (next !== orig && copy === null) copy = v.slice(0, i);
      if (copy !== null) copy.push(next);
    }
    return copy || v;
  }
  let copy = null;
  const keys = Object.keys(v);
  for (let i = 0; i < keys.length; i += 1) {
    const k = keys[i];
    const orig = v[k];
    const next = plainify(orig);
    if (next !== orig && copy === null) {
      copy = {};
      for (let j = 0; j < i; j += 1) copy[keys[j]] = v[keys[j]];
    }
    if (copy !== null) copy[k] = next;
  }
  return copy || v;
}
