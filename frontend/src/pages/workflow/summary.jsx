// Diagnostic Summary (page 1), upper workspace. It re-presents what GET /diagnostics/overview already computed: the condition, the situation, the
// measurements with their source, the specialist findings and the recommended next steps. It calculates no score, health figure or condition of its
// own. A condition that is not "normal" because analysis is unavailable is shown as unavailable, never as normal.
import { readableCodes } from '../../telemetry/devicePresentation.js';
import React, { useMemo, useState } from 'react';
import { Activity } from 'lucide-react';
import { TimeSeriesChart } from '../../shared/viz/charts.jsx';
import { Assessment, Findings, Measure, MeasureGrid, NextAction, Panel, UpperSplit, Matrix } from '../../shared/v2/blocks.jsx';
import { useSignalSeries } from '../../shared/v2/useSignal.js';
import { AskCopilot } from '../../shared/copilot/Copilot.jsx';

export const PAGE_NAME = {
  live: 'Live Monitor', diagnostics: 'Anomaly Detection', predictions: 'Failure Prediction', interventions: 'Action Recommendations', tests: 'Root Cause Analysis',
  recovery: 'Recovery Verification', learning: 'Continuous Intelligence', evaluation: 'Performance Evaluation', device: 'Hardware Manager', scenario: 'Scenario Studio',
};
const SRC_WORD = { MEASURED: 'Measured', DERIVED: 'Derived', ESTIMATED: 'Estimated', SIMULATED: 'Simulated', STALE: 'Stale', UNAVAILABLE: 'Unavailable', COMMANDED: 'Commanded', PREDICTED: 'Predicted' };
const FEATURED = ['rpm', 'vib_rms', 'current', 'housing', 'voltage'];       // the measurements a first-time reader asks about, in this order, when present
const TONE = { ok: 'ok', warn: 'warn', crit: 'crit', info: 'info', off: 'off', wait: 'wait', neutral: 'neutral' };
const num = (v, digits) => (Number.isFinite(v) ? v.toLocaleString('en-US', { maximumFractionDigits: digits }) : null);
const digitsFor = (key) => (key === 'vib_rms' || key === 'current' ? 2 : key === 'housing' || key === 'voltage' ? 1 : 0);
const ago = (s) => (Number.isFinite(s) ? (s < 1 ? 'just now' : `${s < 10 ? s.toFixed(1) : Math.round(s)} s ago`) : null);

/** Which specialist page the user should open next, chosen only from backend findings and the condition state. */
export function nextAction(ov, act) {
  const cond = ov?.condition || {};
  const byKey = Object.fromEntries((ov?.findings || []).map((f) => [f.key, f]));
  const hot = (f) => f && (f.tone === 'warn' || f.tone === 'crit');
  const primary = ov?.next_steps?.[0] || null;
  const open = (page) => () => act({ type: 'navigate', page });
  const secondary = [];
  // The backend's own recommended steps stay available as secondary actions (Analyze now is already the page's header button).
  const backendSteps = (ov?.next_steps || []).filter((st) => st.action?.type !== 'analyze')
    .map((st) => ({ label: st.label, onClick: () => act(st.action), testid: `dg-step-${st.id}`, disabled: false }));
  const withSteps = (list, skipLabel) => [...list, ...backendSteps.filter((b) => b.label !== skipLabel)].slice(0, 2);
  if (cond.state === 'TELEMETRY_UNAVAILABLE') {
    return { title: 'Restore measurements first', text: ov?.situation?.next || 'No fresh measurements are available, so no condition can be assessed.',
      label: primary?.label || 'Open Hardware Manager', onClick: primary ? () => act(primary.action) : open('device'),
      secondary: withSteps([{ label: 'Continue to Anomaly Detection', onClick: open('diagnostics'), testid: 'dv2-next-diagnostics' }], primary?.label || 'Open Hardware Manager'),
      goTestid: primary ? `dg-step-${primary.id}` : undefined };
  }
  if ((ov?.active_incidents || 0) > 0 || hot(byKey.detection)) {
    if (hot(byKey.prediction)) secondary.push({ label: 'Continue to Failure Prediction', onClick: open('predictions'), testid: 'dv2-next-predictions' });
    if (byKey.investigation && byKey.investigation.tone !== 'off') secondary.push({ label: 'Review possible causes', onClick: open('tests'), testid: 'dv2-next-tests' });
    return { title: 'Abnormalities or active findings detected', text: 'Continue to Anomaly Detection to inspect rule checks, multivariate deviations, and sensor contributions.',
      label: 'Continue to Anomaly Detection', onClick: open('diagnostics'), secondary: withSteps(secondary) };
  }
  if (hot(byKey.prediction)) return { title: 'A concern is forecast', text: byKey.prediction.detail || byKey.prediction.headline, label: 'Continue to Anomaly Detection', onClick: open('diagnostics'), secondary: withSteps([{ label: 'Continue to Failure Prediction', onClick: open('predictions'), testid: 'dv2-next-predictions' }]) };
  if (byKey.investigation && byKey.investigation.tone !== 'off' && byKey.investigation.headline && !/nothing under/i.test(byKey.investigation.headline)) {
    return { title: 'An investigation exists', text: byKey.investigation.headline, label: 'Continue to Anomaly Detection', onClick: open('diagnostics'), secondary: withSteps([{ label: 'Review possible causes', onClick: open('tests'), testid: 'dv2-next-tests' }]) };
  }
  if (cond.state === 'INSUFFICIENT_EVIDENCE') {
    return { title: 'More evidence is needed', text: ov?.situation?.next || 'The available checks found nothing abnormal, but they do not cover everything.', label: 'Continue to Anomaly Detection', onClick: open('diagnostics'), secondary: withSteps(primary ? [{ label: primary.label, onClick: () => act(primary.action), testid: `dg-step-${primary.id}` }] : []), goTestid: 'dv2-next-go' };
  }
  return { title: 'Operating baseline healthy — verify anomaly window', text: 'No immediate abnormality was found; inspect the anomaly timeline or continue live monitoring.', label: 'Continue to Anomaly Detection', onClick: open('diagnostics'), secondary: withSteps([{ label: 'Continue Monitoring', onClick: open('live'), testid: 'dv2-next-live' }]) };
}

export function SummaryUpper({ ov, mode, d, act, selectedIncident, onIncident }) {
  const physical = mode === 'PHYSICAL';
  const cond = ov.condition || {};
  const sit = ov.situation || {};
  const values = ov.measurements?.values || {};
  const featured = FEATURED.filter((k) => values[k]).slice(0, 4);
  const [picked, setPicked] = useState(null);
  const signal = picked && values[picked] ? picked : (featured[0] || null);
  const series = useSignalSeries({ mode, signal, d });
  const m = signal ? values[signal] : null;
  const chartSeries = useMemo(() => (m ? [{ id: signal, label: m.label, unit: m.unit, source: m.source, color: 'var(--tq-viz-1)', data: series.data }] : []), [m, signal, series.data]);
  const na = nextAction(ov, act);
  const quiet = (f) => f.tone === 'off' || (f.tone === 'info' && /^(no |nothing|awaiting|continue monitoring)/i.test(f.headline || ''));
  const items = (ov.findings || []).filter((f) => !quiet(f));
  const findingItems = (items.length ? items : (ov.findings || []).slice(0, 2)).slice(0, 3).map((f) => ({
    id: f.key, testid: `dg-find-${f.key}`, title: plainHeadline(f.headline), text: [f.label, readableCodes(withoutRepeat(f.headline, f.detail))].filter(Boolean).join(' · '), tone: f.tone === 'warn' || f.tone === 'crit' ? f.tone : undefined,
    action: f.page ? { label: `Open ${PAGE_NAME[f.page] || f.page}`, onClick: () => act({ type: 'navigate', page: f.page }) } : undefined,
  }));
  const liveWord = physical ? 'Physical device telemetry' : 'Simulated telemetry (not hardware evidence)';

  return (
    <>
      <Assessment tone={TONE[cond.tone] || 'neutral'} state={cond.state} testid="dg-condition" title={cond.label || 'Diagnostic overview'}
        actions={<AskCopilot selection={{ kind: 'situation', label: 'Current situation', headline: sit.what, summary: sit.why }} question="Explain the current situation in plain language" testid="dg-ask-situation" />}>
        {(sit.what || '') !== (cond.label || '') && <span data-testid="dg-what">{sit.what || cond.explanation || 'Monitoring active telemetry.'}</span>}
        {(sit.what || '') === (cond.label || '') && <span data-testid="dg-what" hidden>{sit.what}</span>}
        {sit.why && sit.why !== sit.what ? `${(sit.what || cond.explanation) && (sit.what || '') !== (cond.label || '') ? '. ' : ''}${sentence(readableCodes(withoutRepeat(sit.what, sit.why)))}` : ''}
      </Assessment>

      <MeasureGrid cols={Math.max(2, Math.min(5, featured.length + 1))}>
        {featured.map((k) => {
          const v = values[k];
          const val = num(v.value, digitsFor(k));
          return <Measure key={k} label={v.label} value={val} unit={v.unit} selected={k === signal} onClick={() => setPicked(k)} testid={`dv2-measure-${k}`}
            note={val == null ? `Unavailable${v.reason ? `: ${v.reason}` : ''}` : [SRC_WORD[v.source] || v.source, ago(v.age_s)].filter(Boolean).join(' · ')} />;
        })}
        <Measure label="Open incidents" value={String(ov.active_incidents ?? 0)} testid="dg-active" tone={ov.active_incidents ? 'warn' : undefined}
          note={`${(ov.incidents || []).length} recorded${ov.last_assessment ? '' : ' · no manual analysis yet'}`} />
      </MeasureGrid>

      <UpperSplit
        main={
          <Panel title={m ? `${m.label} trend` : 'Trend'} sub={`${liveWord}. Select a measurement above to change the trend.`} testid="dv2-trend"
            right={m ? <span className="dv2-chip"><Activity size={13} aria-hidden="true" />{m.unit}</span> : null}>
            {m ? (
              <TimeSeriesChart title={`${m.label} (${m.unit})`} description="Recorded readings; a gap is shown as a gap, never as zero" series={chartSeries} height={300}
                timeKind={series.timeKind} state={series.state} stateMessage={series.state === 'unavailable' ? `No ${m.label.toLowerCase()} history is available.` : undefined}
                filename={`torqva-summary-${signal}`} />
            ) : <p className="dv2-empty">No measurement is available to chart. {ov.measurements?.reason || ''}</p>}
          </Panel>
        }
        aside={
          <Panel title="What you need to know" testid="dv2-know">
            <Findings items={findingItems} empty="No findings yet." />
            <NextAction title={na.title} text={na.text} label={na.label} onClick={na.onClick} secondary={na.secondary} goTestid={na.goTestid} />
          </Panel>
        }
      />
    </>
  );
}

const sentence = (s) => (s ? `${s[0].toUpperCase()}${s.slice(1)}${/[.!?]$/.test(s) ? '' : '.'}` : '');
/** The backend names a simulated incident twice ("... S1/INC-003" then "... INC-003 in session S1 is ..."): the second naming becomes "It". */
const withoutRepeat = (what, why) => {
  const m = /^Simulated incident (\S+)\/(\S+)$/.exec(what || '');
  const lead = m ? `Simulated incident ${m[2]} in session ${m[1]} is ` : null;
  return lead && String(why || '').startsWith(lead) ? `It is ${why.slice(lead.length)}` : why;
};
/** "stop: risk 0.00" (action code and score) in words. */
const plainHeadline = (h) => {
  const m = /^([a-z][a-z ]*): risk ([\d.]+)$/i.exec(h || '');
  return m ? `${sentence(m[1]).slice(0, -1)}: predicted risk ${m[2]}` : h;
};

/** One compact index of the specialist findings, with each page's own state; it duplicates no calculation. */
export function FindingsMatrix({ ov }) {
  const READY = Object.fromEntries((ov.readiness || []).map((r) => [r.key, r]));
  const rows = (ov.findings || []).map((f) => {
    const r = READY[f.key];
    const tone = f.tone === 'warn' || f.tone === 'crit' ? f.tone : f.tone === 'ok' ? 'ok' : 'none';
    return {
      key: f.key, label: f.label,
      cells: [
        { text: f.headline || 'No finding', tone, detail: f.detail || 'This page reported no further detail.' },
        { text: SRC_WORD[f.source] || (f.source ? String(f.source) : 'No source'), tone: 'none', detail: f.source ? `The evidence behind this finding is ${String(SRC_WORD[f.source] || f.source).toLowerCase()}.` : 'The page recorded no evidence source for this finding.' },
        { text: r ? String(r.label || r.state).replace(/_/g, ' ') : 'Not reported', tone: r && /AVAILABLE|VALIDATED/.test(r.state) ? 'ok' : 'warn', detail: r ? `${r.label}: ${String(r.state).replace(/_/g, ' ').toLowerCase()}${r.detail ? `. ${r.detail}` : ''}` : 'The overview carries no readiness entry for this page.' },
      ],
      page: f.page,
    };
  });
  return (
    <Matrix title="Diagnostic findings matrix" sub="One line per specialist page. Select a cell to read the detail; each page keeps its own full analysis."
      corner="Area" columns={['Finding', 'Evidence source', 'Analysis availability']} rows={rows} testid="dg-matrix"
      legend={[['warn', 'Needs attention'], ['ok', 'Available'], ['none', 'Not assessed']]} emptyText="The overview has no findings yet." />
  );
}
