// Page 4: the words used for a possible cause and for one cell of the evidence matrix.
// The backend assigns the status; this file only turns it into plain language. It never raises a status:
// "Confirmed" is shown only for the backend's CONFIRMED, which exists only after an operator documented independent verification.

/** Five meanings, in the order the page explains them. */
export const CAUSE_STATUS_KEY = [
  { label: 'Suspected', tone: 'info', meaning: 'A possible explanation with thin evidence. Nothing here is confirmed.' },
  { label: 'Supported', tone: 'warn', meaning: 'The evidence favours it. It is still an explanation, not a finding.' },
  { label: 'Confirmed', tone: 'ok', meaning: 'Independently verified and documented by an operator (source and reference). Never set automatically.' },
  { label: 'Contradicted', tone: 'off', meaning: 'The evidence argues against it.' },
  { label: 'Insufficient evidence', tone: 'wait', meaning: 'Not enough evidence to say either way. Missing measurements are never counted as a contradiction.' },
];

const BY_STATUS = {
  SUSPECTED: ['Suspected', 'info', CAUSE_STATUS_KEY[0].meaning],
  SUPPORTED: ['Supported', 'warn', CAUSE_STATUS_KEY[1].meaning],
  STRONGLY_SUPPORTED: ['Supported (strong)', 'warn', 'Several independent kinds of evidence agree and none contradicts it. It is still not confirmed.'],
  CONFIRMED: ['Confirmed', 'ok', CAUSE_STATUS_KEY[2].meaning],
  CONTRADICTED: ['Contradicted', 'off', CAUSE_STATUS_KEY[3].meaning],
  INSUFFICIENT_EVIDENCE: ['Insufficient evidence', 'wait', CAUSE_STATUS_KEY[4].meaning],
  UNRESOLVED: ['Insufficient evidence', 'wait', 'The evidence does not point to a specific cause.'],
};

/** Label, tone and meaning for a backend status. An unknown status is shown as received, with no claim attached. */
export function causeStatus(status) {
  const hit = BY_STATUS[String(status || '').toUpperCase()];
  if (hit) return { label: hit[0], tone: hit[1], meaning: hit[2], known: true };
  const raw = String(status || '').trim();
  return { label: raw ? raw.charAt(0) + raw.slice(1).toLowerCase().replaceAll('_', ' ') : 'Not assessed', tone: 'wait', meaning: 'The backend returned a status this page has no wording for. No claim is made about it.', known: false };
}

const CELL = {
  SUPPORTS: ['Supports', 'This evidence is consistent with the cause. Consistent is not the same as confirmed.'],
  PARTIALLY_SUPPORTS: ['Partly supports', 'This evidence fits the cause only in part.'],
  CONTEXT_DEPENDENT: ['Depends on context', 'It fits only under some operating conditions.'],
  CONTRADICTS: ['Contradicts', 'This evidence argues against the cause.'],
  NEUTRAL: ['Not decisive', 'The measurement exists but does not tell this cause apart from the others.'],
  MISSING: ['Missing', 'No evidence was recorded. Missing is not a contradiction.'],
  UNAVAILABLE: ['Unavailable', 'The channel gave no usable value. It is never treated as normal or as a contradiction.'],
  LOW_QUALITY: ['Low quality', 'The channel is stale or degraded, so it is not used as evidence.'],
};

/** Label and meaning for one matrix cell state. */
export function cellState(state) {
  const hit = CELL[String(state || '').toUpperCase()];
  if (hit) return { label: hit[0], meaning: hit[1] };
  return { label: state ? String(state).charAt(0) + String(state).slice(1).toLowerCase().replaceAll('_', ' ') : 'Cell', meaning: 'No wording is defined for this cell state.' };
}

/** What each colour of the matrix means. `u` is the position on the purple-orange scale (1 = +1, 0.5 = 0, 0 = -1), so the key uses the matrix's own colours. */
export const MATRIX_LEGEND = [
  { u: 1, label: 'Supports (towards +1)', meaning: 'Consistent with the cause.' },
  { u: 0.5, label: 'Not decisive (around 0)', meaning: 'Does not tell the causes apart.' },
  { u: 0, label: 'Contradicts (towards −1)', meaning: 'Argues against the cause.' },
  { u: null, label: 'Dash: missing or unavailable', meaning: 'No usable evidence. Not a contradiction and not normal.' },
];
