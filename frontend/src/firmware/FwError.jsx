// An error of the Firmware Manager in plain words. A backend error code (INCOMPLETE_TRANSFER, STALE_REVISION, BUSY, ...) becomes a title and an explanation of what it means and
// what to do; the backend's own message stays visible underneath, so nothing is hidden. An error without a known code is shown exactly as before.
import React from 'react';
import { AlertPanel, ErrorBox } from '../components/components.jsx';
import { explainError } from './fwUtil.js';

const WARN = new Set(['BUSY', 'STALE_REVISION', 'LARGE_SHRINK']);

export function FwError({ error, testid = 'fw-error' }) {
  if (!error) return null;
  const x = explainError(error);
  if (!x) return <ErrorBox error={error} />;
  return (
    <AlertPanel tone={WARN.has(x.code) ? 'warn' : 'crit'} title={x.title} role="alert" testid={testid}>
      {x.text}
      {x.detail && <span className="fw-err-detail tq-small" data-testid="fw-error-detail"><code>{x.code}</code> {x.detail}</span>}
    </AlertPanel>);
}
