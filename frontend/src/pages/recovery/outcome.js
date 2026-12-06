// Recovery Verification (page 6): what an outcome is called, and where it sends the person next. Pure and data-free: the verdict itself comes from the
// backend's recovery engine, this only names it and routes by it. A failure never routes to learning, and "improved" is never shown as "recovered".

export const OUTCOME_WORD = {
  RECOVERED: 'Recovered',
  IMPROVED: 'Improved',
  EARLY_IMPROVEMENT: 'Improving, still monitoring',
  MONITORING: 'Monitoring',
  PARTIAL_RECOVERY: 'Partially recovered',
  NOT_RECOVERED: 'Not recovered',
  DETERIORATED: 'Deteriorated',
  RECURRING: 'Recurring',
  INCONCLUSIVE: 'Inconclusive',
  NOT_COMPARABLE: 'Inconclusive: not comparable',
  INSUFFICIENT_EVIDENCE: 'Inconclusive: not enough evidence',
  MONITORING_INTERRUPTED: 'Monitoring interrupted',
  WAITING_FOR_POST_EVIDENCE: 'Waiting for readings after the action',
  WAITING_FOR_INTERVENTION: 'No action to verify yet',
};

const FAILED = ['NOT_RECOVERED', 'DETERIORATED', 'RECURRING'];
const KEEP_WATCHING = ['IMPROVED', 'PARTIAL_RECOVERY', 'EARLY_IMPROVEMENT', 'MONITORING', 'WAITING_FOR_POST_EVIDENCE', 'MONITORING_INTERRUPTED'];

/** The primary next step for a verdict. `kind: 'verify'` runs the page's own verification again; `kind: 'route'` opens another page. */
export function nextStep(verdict, { hasAction = true } = {}) {
  const v = String(verdict || '');
  if (!hasAction || v === 'WAITING_FOR_INTERVENTION') return { kind: 'route', route: 'interventions', label: 'Choose and record an action', secondary: [] };
  if (v === 'RECOVERED') return { kind: 'route', route: 'learning', label: 'Continue to Continuous Intelligence', secondary: [] };
  if (FAILED.includes(v)) {
    return { kind: 'route', route: 'tests', label: 'Reinvestigate Root Cause', secondary: [{ kind: 'route', route: 'interventions', label: 'Choose Another Action' }] };
  }
  if (KEEP_WATCHING.includes(v)) return { kind: 'verify', label: 'Keep monitoring: verify again', secondary: [] };
  // inconclusive, not comparable, not enough evidence: never a success and never learning
  return { kind: 'verify', label: 'Verify again', secondary: [{ kind: 'route', route: 'interventions', label: 'Choose Another Action' }] };
}

/** Plain note shown when the action was a command to the drive: relief at a new operating point is not a repaired fault. */
export const COMMANDED_NOTE = 'This action was a command to the drive. A different speed can ease vibration, current or heat on its own, so a better reading afterwards shows the symptom eased, not that the underlying fault was repaired.';
