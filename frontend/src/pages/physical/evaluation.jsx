// Performance Evaluation (Page 8). Physical mode keeps the measured-statistics view as a tab; Simulation keeps its benchmark view as a tab.
import React from 'react';
import { PerformanceEvaluationPage } from '../evaluation/PerformanceEvaluationPage.jsx';
import { PhysicalEvaluationHonest } from './honest.jsx';

export function PhysicalEvaluation({ simView, role, go, stale = false, banner = null, physicalMode = true }) {
  const simNode = React.isValidElement(simView) ? React.cloneElement(simView, { embedded: true }) : simView;
  return (
    <PerformanceEvaluationPage
      mode={physicalMode ? 'PHYSICAL' : 'SIMULATION'}
      role={role}
      go={go}
      stale={stale}
      banner={banner}
      legacyLabel={physicalMode ? 'Measured statistics' : 'Simulation benchmark'}
      legacyNode={physicalMode ? <PhysicalEvaluationHonest embedded /> : simNode}
    />
  );
}
