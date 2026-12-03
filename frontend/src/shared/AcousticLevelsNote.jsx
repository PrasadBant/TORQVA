// Acoustic availability levels (L1 to L5) as one compact, read-only note on the intelligence pages that already show or use acoustic evidence.
// Source: GET /edge-ai/acoustic?view=summary (a bounded digest of the cached build). Rules: L1/L2 are classical device-measured evidence and are
// never labelled neural; inference counts as embedded only when L5 reports execution_source esp32s3; a statistical WITHIN_RANGE is agreement with
// recent readings, never "healthy"; no neural score is shown; a missing endpoint or level degrades to one muted line. Physical mode only.
import React from 'react';
import { api } from './api.js';
import { EdgeEvidenceBoundary, useEdgeData } from './EdgeEvidence.jsx';

const STATUS = { AVAILABLE: 'available', PARTIAL: 'partly available', NOT_READY: 'not ready', NOT_AVAILABLE: 'not available' };
const ROLE = {
  workflow: 'Context for the assessment: it does not change it.',
  anomaly: 'Shown beside the anomaly checks, not added to any score.',
  investigation: 'Supporting context only: an acoustic change alone never confirms a fault or names a location.',
  prediction: 'Context only: it is not an input to the forecast.',
  recommendation: 'Context only: it is never a standalone action trigger.',
  recovery: 'Context only: it does not change the recovery verdict.',
  learning: 'Training readiness for a future acoustic model.',
  evaluation: 'Live physical acoustic availability. The acoustic benchmark results on this page are synthetic and are not shown here.',
};
const n0 = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : 0);

export function AcousticLevelsView({ d, context, coverage }) {
  const lv = Object.fromEntries((d.levels || []).map((l) => [l.id, l]));
  const st = (id) => STATUS[lv[id]?.status] || 'not reported';
  const l = d.latest;
  const stats = d.stats || {};
  const emb = d.embedded?.embedded_inference === true && d.embedded?.execution_source === 'esp32s3';
  const l3 = lv.L3?.evidence || {};
  return (
    <div className="tq-card" data-testid="acoustic-levels" data-context={context} data-available="true" style={{ padding: '8px 12px', margin: '8px 0' }}>
      <p className="tq-small" style={{ margin: 0 }}>
        <strong>Acoustic evidence levels (classical, device-measured):</strong>{' '}
        L1 live monitoring {st('L1')}
        {l && l.dbfs != null ? ` (${l.dbfs.toFixed(1)} dBFS uncalibrated${l.stale ? ', stale' : ''})` : ''}
        {' · '}L2 classical features {st('L2')}{d.spectrum_available ? ' (device spectrum present)' : ' (band features only, no spectrum)'}
        {' · '}L3 training readiness {st('L3')}
        {' · '}L4 validated neural {st('L4')}
        {' · '}L5 embedded inference {emb ? 'running on the ESP32-S3' : st('L5')}.
      </p>
      {stats.available && (
        <p className="tq-small tq-muted" style={{ margin: '4px 0 0' }} data-testid="acoustic-levels-stats">
          {stats.state === 'CHANGED'
            ? `Statistical change versus this session's recent readings in speed regime ${stats.speed_regime}${stats.changed_features?.length ? ` (${stats.changed_features.join(', ')})` : ''}: a change, not a diagnosed fault.`
            : "Within this session's recent readings only. The baseline is not a verified healthy reference, so this is not a healthy finding."}
        </p>
      )}
      {!stats.available && lv.L2 && stats.reason && <p className="tq-small tq-muted" style={{ margin: '4px 0 0' }}>Statistical change check abstains: {stats.reason}</p>}
      {context === 'learning' && (
        <p className="tq-small" style={{ margin: '4px 0 0' }} data-testid="acoustic-levels-l3">
          <strong>L3 readiness (real data):</strong>{' '}
          {coverage
            ? `${n0(coverage.eligible_with_acoustic)} qualified physical session(s) with acoustic features (${n0(coverage.with_acoustic)} of ${n0(coverage.total_sessions)} sessions have INMP441 acoustic summaries). `
            : 'Session coverage is not reported by this backend. '}
          Raw-window captures: {n0(l3.capture_sessions)} session(s), {n0(l3.verified_healthy_sessions)} verified healthy, {n0(l3.verified_healthy_windows)} windows.
          {lv.L3?.status !== 'AVAILABLE' ? ' Not ready to train a neural candidate.' : ''}
        </p>
      )}
      <p className="tq-small tq-muted" style={{ margin: '4px 0 0' }}>{ROLE[context] || ''} {d.advisory || ''}</p>
    </div>
  );
}

function Inner({ mode, context, coverage }) {
  const ev = useEdgeData(async () => {
    const r = await api.edgeAcousticSummary(mode);
    // levels stay meaningful (L3, L4) when the live microphone is not: only a reply without levels is unavailable
    return Array.isArray(r?.levels) && r.levels.length ? { ...r, live: r.available, available: true } : { available: false, reason: r?.reason };
  }, [mode], 10000);
  if (mode !== 'PHYSICAL' || ev.status === 'loading') return null;
  if (ev.status !== 'ok' || !Array.isArray(ev.data?.levels) || !ev.data.levels.length) {
    return (
      <div className="tq-small tq-muted" data-testid="acoustic-levels" data-context={context} data-available="false" title={ev.reason || undefined} style={{ margin: '6px 0' }}>
        Acoustic evidence levels: not reporting{ev.reason ? ` (${ev.reason})` : ''}.
        {context === 'learning' && coverage ? ` Sessions with acoustic features: ${n0(coverage.eligible_with_acoustic)} qualified physical of ${n0(coverage.with_acoustic)} with acoustic.` : ''}
      </div>
    );
  }
  return <AcousticLevelsView d={ev.data} context={context} coverage={coverage} />;
}

export default function AcousticLevelsNote({ mode = 'PHYSICAL', context, coverage }) {
  return <EdgeEvidenceBoundary><Inner mode={mode} context={context} coverage={coverage} /></EdgeEvidenceBoundary>;
}
