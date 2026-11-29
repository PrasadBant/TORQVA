// Physical Anomaly Detection, Failure Prediction, Action Recommendations and Diagnostic Investigation.
// These pages used to compute an anomaly score, fault probabilities, thermal predictions and a recommendation in the browser from default readings
// (0 rpm, 12 V, 25 °C) and fixed "normal" bands. They now show the shared, honest readiness (pages/physical/honest.jsx) until each page is redesigned.
import React from 'react';
import { AnomalyDetectionPage } from '../diagnostics/AnomalyDetectionPage.jsx';
import { FailurePredictionPage } from '../predictions/FailurePredictionPage.jsx';
import { ActionRecommendationsPage } from '../interventions/ActionRecommendationsPage.jsx';
import { DiagnosticInvestigationPage } from '../investigation/DiagnosticInvestigationPage.jsx';

export function PhysicalDiagnosticsPage({ stream, go, role }) {
  return <AnomalyDetectionPage mode="PHYSICAL" stream={stream} go={go} role={role} />;
}
export function PhysicalPredictionsPage({ stream, go, role }) {
  return <FailurePredictionPage mode="PHYSICAL" stream={stream} go={go} role={role} />;
}
export function PhysicalInterventionsPage({ stream, go, role }) {
  return <ActionRecommendationsPage mode="PHYSICAL" stream={stream} go={go} role={role} />;
}
export function PhysicalTestsPage({ stream, go, role }) {
  return <DiagnosticInvestigationPage mode="PHYSICAL" stream={stream} go={go} role={role} />;
}
