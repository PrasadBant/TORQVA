// Continuous Intelligence (Page 7). Physical mode keeps the healthy-reference lifecycle as a tab; Simulation keeps its attestation view as a tab.
import React from 'react';
import { ContinuousIntelligencePage } from '../learning/ContinuousIntelligencePage.jsx';
import { PhysicalReferencesHonest } from './honest.jsx';

export function PhysicalLearningPage({ role, simView, go, stale = false, banner = null, physicalMode = true }) {
  return (
    <ContinuousIntelligencePage
      mode={physicalMode ? 'PHYSICAL' : 'SIMULATION'}
      role={role}
      go={go}
      stale={stale}
      banner={banner}
      legacyLabel={physicalMode ? 'Healthy reference' : 'Simulation attestation'}
      legacyNode={physicalMode ? <PhysicalReferencesHonest role={role} embedded /> : simView}
    />
  );
}
