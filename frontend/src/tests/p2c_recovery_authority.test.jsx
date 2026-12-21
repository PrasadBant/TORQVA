import React from 'react';
import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import RecoveryAuthority from '../pages/recovery/RecoveryAuthority.jsx';

const closure = { implies_recovery: false, note: 'Closing an incident ends its workflow. It is not evidence that the fault recovered.' };

describe('Recovery outcome and authoritative engine', () => {
  it('shows the five-word outcome, names the authoritative engine and says why the engines differ', () => {
    const authority = {
      authoritative: 'c5', authoritative_label: "The incident pipeline's verifier (the verdict of the simulated incident loop)", agree: false,
      page6: { verdict: 'INCONCLUSIVE', assessment: 'INSUFFICIENT_EVIDENCE' }, c5: { outcome: 'RECOVERED', assessment: 'RECOVERY_SUPPORTED', reasons: [] },
      reason: 'The two engines reach different outcomes for this intervention. Different evidence, different settle times and different criteria, so they can disagree.',
      evidence: 'On 64 frozen simulation episodes the pipeline was correct on 34 and this workspace on 20.',
    };
    render(<RecoveryAuthority overall={{ verdict: 'INCONCLUSIVE', assessment: 'INSUFFICIENT_EVIDENCE', assessment_label: 'Insufficient evidence' }} authority={authority} closure={closure} />);
    expect(screen.getByTestId('rec6-assessment')).toHaveTextContent('Insufficient evidence');
    expect(screen.getByTestId('rec6-authoritative')).toHaveTextContent(/Authoritative engine:.*incident pipeline/i);
    expect(screen.getByTestId('rec6-engine-c5')).toHaveTextContent('Recovery supported by the evidence');
    expect(screen.getByTestId('rec6-engine-page6')).toHaveTextContent('Insufficient evidence');
    expect(screen.getByTestId('rec6-authoritative')).toHaveTextContent(/can disagree/);
    expect(screen.getByTestId('rec6-engine-evidence')).toHaveTextContent(/34.*20/);
  });

  it('in Physical mode this workspace is the only engine and no comparison list is drawn', () => {
    const authority = { authoritative: 'page6', authoritative_label: 'This recovery workspace', agree: null, page6: { verdict: 'RECOVERED', assessment: 'RECOVERY_SUPPORTED' }, c5: null, reason: 'In PHYSICAL mode this workspace is the only recovery engine.', evidence: null };
    render(<RecoveryAuthority overall={{ verdict: 'RECOVERED', assessment: 'RECOVERY_SUPPORTED', assessment_label: 'Recovery supported by the evidence' }} authority={authority} closure={closure} />);
    expect(screen.getByTestId('rec6-authoritative')).toHaveTextContent('only recovery engine');
    expect(screen.queryByTestId('rec6-engines')).toBeNull();
  });

  it('a closed incident is never read as recovered: the note says so and a missing outcome is "not evaluated"', () => {
    render(<RecoveryAuthority overall={{}} authority={null} closure={closure} />);
    expect(screen.getByTestId('rec6-assessment')).toHaveTextContent('Recovery not evaluated');
    expect(screen.getByTestId('rec6-closure-note')).toHaveTextContent(/not evidence that the fault recovered/);
  });
});
