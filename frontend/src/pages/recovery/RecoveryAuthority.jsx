// Recovery Verification: which engine's verdict is authoritative for this action, the outcome in the five-word vocabulary, and, when the incident pipeline's
// verifier and this workspace disagree, why. Pure display of the backend's `authority`, `overall.assessment` and `incident_closure`: nothing is computed here.
import React from 'react';
import { Pill } from '../../components/components.jsx';

const ASSESSMENT_TONE = { RECOVERY_SUPPORTED: 'ok', PARTIAL_RECOVERY: 'warn', NO_RECOVERY: 'crit', INSUFFICIENT_EVIDENCE: 'info', NOT_EVALUATED: 'off' };
const ASSESSMENT_WORD = {
  RECOVERY_SUPPORTED: 'Recovery supported by the evidence',
  PARTIAL_RECOVERY: 'Partial recovery',
  NO_RECOVERY: 'No recovery',
  INSUFFICIENT_EVIDENCE: 'Insufficient evidence',
  NOT_EVALUATED: 'Recovery not evaluated',
};

const word = (a) => ASSESSMENT_WORD[a] || 'Recovery not evaluated';
const plain = (s) => String(s || '').toLowerCase().replaceAll('_', ' ');

export default function RecoveryAuthority({ overall, authority, closure }) {
  const a = overall?.assessment || 'NOT_EVALUATED';
  const both = authority?.c5 && authority?.page6;
  return (
    <section className="dv2-trio-card tone-neutral" data-testid="rec6-authority" aria-label="Which recovery engine is authoritative">
      <header>
        <span className="dv2-eyebrow">Recovery outcome</span>
        <h4 data-testid="rec6-assessment">{overall?.assessment_label || word(a)}</h4>
        <p className="dv2-sub">
          <Pill tone={ASSESSMENT_TONE[a] || 'off'}>{plain(a)}</Pill>
          {overall?.verdict ? <span data-testid="rec6-detail-verdict"> {' '}This workspace&apos;s own verdict: {plain(overall.verdict)}.</span> : null}
        </p>
      </header>
      {authority && (
        <p className="dv2-trio-line" data-testid="rec6-authoritative">
          <strong>Authoritative engine:</strong> {authority.authoritative_label}. {authority.reason}
        </p>
      )}
      {both && (
        <ul className="dv2-trio-list" data-testid="rec6-engines">
          <li data-testid="rec6-engine-c5">Incident pipeline verifier: {word(authority.c5.assessment)} ({plain(authority.c5.outcome)}).</li>
          <li data-testid="rec6-engine-page6">This workspace: {word(authority.page6.assessment)} ({plain(authority.page6.verdict)}).</li>
        </ul>
      )}
      {both && authority.agree === false && authority.evidence && <p className="dv2-trio-foot" data-testid="rec6-engine-evidence">{authority.evidence}</p>}
      {closure && closure.implies_recovery === false && <p className="dv2-trio-foot" data-testid="rec6-closure-note">{closure.note}</p>}
    </section>
  );
}
