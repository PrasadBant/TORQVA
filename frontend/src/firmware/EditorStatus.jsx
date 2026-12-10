// Status line of the Code Editor: the identity (bytes, lines, short SHA-256) of the text the ACTIVE file holds right now, next to the identity the backend last stored.
// Both are computed on the LF-normalised UTF-8 text, so a value that differs between the two is a real difference in content, never in line endings.
// The state word says what the comparison found: the editor text matches the stored text, or it has unsaved changes, or nothing was stored yet.
import React, { useMemo } from 'react';
import { Check, CircleDot, Minus } from 'lucide-react';
import { identityOf } from './fwText.js';

const short = (h) => (h ? String(h).slice(0, 12) : '—');

/** `text` = the live text of the active file; `stored` = { bytes, lines, sha256 } last stored (or null when the file was never stored). */
export function EditorStatus({ text, stored }) {
  const live = useMemo(() => identityOf(text), [text]);
  const state = !stored ? 'unstored' : stored.sha256 === live.sha256 && stored.bytes === live.bytes ? 'match' : 'changed';
  const Glyph = state === 'match' ? Check : state === 'changed' ? CircleDot : Minus;
  const word = state === 'match' ? 'Matches stored' : state === 'changed' ? 'Unsaved changes' : 'Not stored yet';
  return (
    <span className={`fw-statline is-${state}`} data-testid="fw-status" data-state={state} aria-label="Text identity of the active file">
      <span className="fw-stat-state" data-testid="fw-sync" role="status"><Glyph size={12} aria-hidden="true" />{word}</span>
      <span className="fw-stat-group">editor <b data-testid="fw-stat-bytes">{live.bytes}</b> bytes · <b data-testid="fw-stat-lines">{live.lines}</b> lines · sha256 <code data-testid="fw-stat-sha" title={live.sha256}>{short(live.sha256)}</code></span>
      <span className="fw-stat-group">{stored ? <>stored <b data-testid="fw-saved-bytes">{stored.bytes}</b> bytes · sha256 <code data-testid="fw-saved-sha" title={stored.sha256}>{short(stored.sha256)}</code></> : <>stored: <i data-testid="fw-saved-none">not stored yet</i></>}</span>
    </span>);
}
