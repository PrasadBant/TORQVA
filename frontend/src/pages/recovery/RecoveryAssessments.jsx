// Page 6, upper workspace: the three separate questions behind "did it work?".
import React, { useMemo } from 'react';
import { Pill } from '../../components/components.jsx';
import { engineeringAssessment, executionAssessment, observedResponse } from './assessments.js';

const TONE_PILL = { ok: 'ok', warn: 'warn', crit: 'crit', info: 'info', neutral: 'off' };

function Card({ letter, title, question, tone, headline, testid, children }) {
  return (
    <section className={`dv2-trio-card tone-${tone || 'neutral'}`} data-testid={testid} aria-label={`${letter}. ${title}`}>
      <header>
        <span className="dv2-eyebrow">{letter} · {title}</span>
        <h4>{headline}</h4>
        <p className="dv2-sub">{question}</p>
      </header>
      {children}
    </section>
  );
}

export default function RecoveryAssessments({ intervention, baRows, verdict, comparability, p7 }) {
  const exec = useMemo(() => executionAssessment(intervention, baRows), [intervention, baRows]);
  const seen = useMemo(() => observedResponse(baRows), [baRows]);
  const eng = useMemo(() => engineeringAssessment({ verdict, comparability, observed: seen, p7, hasAction: !!intervention }), [verdict, comparability, seen, p7, intervention]);
  const shown = seen.rows.filter((r) => r.practical || ['vib_rms', 'current', 'housing', 'rpm'].includes(r.signal)).slice(0, 5);

  return (
    <div className="dv2-trio" data-testid="rec6-assessments" role="group" aria-label="Three separate assessments of the action">
      <Card letter="A" title="Corrective action" question="Did the action run, and was the requested speed reached?" tone={exec.tone} headline={exec.headline} testid="rec6-a-exec">
        {exec.lines.map((l, i) => <p key={i} className="dv2-trio-line" data-testid={i === 0 ? 'rec6-a-line' : undefined}>{l}</p>)}
      </Card>

      <Card letter="B" title="What the sensors show" question="How did the readings change between before and after?" tone="info"
        headline={seen.any ? (seen.symptom ? `${seen.symptom.label} fell` : 'Readings compared') : 'No before-and-after readings yet'} testid="rec6-b-sensors">
        {seen.any ? (
          <ul className="dv2-trio-list" data-testid="rec6-b-list">
            {shown.map((r) => (
              <li key={r.signal} className={`is-${r.direction}`}>
                <span>{r.text}</span>
              </li>
            ))}
          </ul>
        ) : <p className="dv2-trio-line">No valid readings exist on both sides of the action, so nothing is compared.</p>}
        <p className="dv2-trio-foot" data-testid="rec6-b-caveat">A descriptive comparison of readings. It is not proof that the fault is repaired, or that the action caused the change.</p>
      </Card>

      <Card letter="C" title="Engineering recovery assessment" question="What does the recovery engine conclude?" tone={eng.tone} headline={eng.word} testid="rec6-c-engine">
        {eng.classification && <p className="dv2-trio-line"><Pill tone={TONE_PILL[eng.tone] || 'info'}>{String(eng.classification).toLowerCase().replaceAll('_', ' ')}</Pill></p>}
        {eng.lines.map((l, i) => <p key={i} className="dv2-trio-line" data-testid={i === 0 ? 'rec6-c-line' : undefined}>{l}</p>)}
        {eng.next && <p className="dv2-trio-line" data-testid="rec6-c-next"><strong>Next:</strong> {eng.next}</p>}
        <p className="dv2-trio-foot" data-testid="rec6-c-learning">{eng.learning.text}</p>
      </Card>
    </div>
  );
}
