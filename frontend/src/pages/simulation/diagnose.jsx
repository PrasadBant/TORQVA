// AI Diagnostics (C1), simulation mode: the analyst's investigation workspace. Overview (current status, evidence summary,
// recommended next step) → Hypotheses → Evidence → Details. Everything shown comes from the simulator's records or the workbench plan;
// a hypothesis is a ranking (an AI interpretation), never a confirmed fault, and the scenario's injected fault is shown apart as ground truth.
import React, { useEffect, useState } from 'react';
import { FlaskConical, ArrowRight, Microscope, Compass, Workflow } from 'lucide-react';
import {
  Card, Empty, Pill, ProvBadge, fmt, stateTone, Tabs, TabPanel,
} from '../../components/components.jsx';
import { TEST_SPECS, FEATURE_LABEL, SCORE_STATUS } from '../../shared/diagnostics.js';
import { useAnalysisContext } from '../../shared/IntelligenceWorkspace.jsx';
import { C1ScoreCard, C1TimelineCard } from './analysis.jsx';
import { usePlan, title, pct } from './workbench.js';
import { TraceLink } from './trace.jsx';
import { SufficiencyBadge } from './adaptive.jsx';
import { AnomalyDetectionPage } from '../diagnostics/AnomalyDetectionPage.jsx';

const finite = (v) => typeof v === 'number' && Number.isFinite(v);
const z = (v) => (finite(v) ? `${v > 0 ? '+' : ''}${v.toFixed(1)}σ` : '—');

/** The one-line reading of the current state, from C1 and the simulated device only. Never a binary healthy/faulty verdict. */
export function conditionOf(d, plan, stale) {
  const s = d.status || {}; const w = s.last_window;
  if (stale) return ['crit', 'Uncertain: the backend is not answering', 'The values shown are the last received.'];
  if (s.t === undefined || s.t === null) return ['off', 'No simulation running', 'Start a scenario from the Simulation Overview.'];
  if (!w) return ['off', 'Uncertain: no telemetry window yet', ''];
  if (w.valid === false) return ['crit', 'Uncertain: the latest window is invalid', 'Sensor data is not trusted, so nothing is concluded from it.'];
  const c1 = plan?.c1;
  if (s.incident) return [stateTone(s.incident.state), 'Anomaly under investigation', `Incident ${s.incident.id}: ${title(s.incident.state)}.`];
  if (c1 && c1.score_over_threshold === null) return ['info', 'Uncertain: this window was not scored', SCORE_STATUS[c1.status] || title(c1.status)];
  if (c1?.anomalous) return ['warn', 'Anomaly suspected', `Above the learned threshold for ${c1.anomalous_run} consecutive window(s); an incident opens after ${c1.confirm_windows}.`];
  if (c1) return ['ok', 'Consistent with the learned baseline at this speed', `Score ${fmt(c1.score_over_threshold, 2)} × threshold (${SCORE_STATUS[c1.status] || title(c1.status)}).`];
  return ['info', 'Reading the Anomaly Detection state…', ''];
}

function explain(plan) {
  const c1 = plan?.c1; if (!c1) return null;
  const parts = [];
  if (c1.score_over_threshold !== null) parts.push(`The latest window scores ${fmt(c1.score_over_threshold, 2)} × the threshold learned for this operating-speed range (1 = threshold).`);
  else parts.push(`The latest window was ${SCORE_STATUS[c1.status] || title(c1.status)}.`);
  if (plan.top_features?.length) parts.push(`Across the ${plan.evidence_windows} anomalous evidence window(s), the features furthest from the healthy baseline are ${plan.top_features.slice(0, 3).map((f) => `${FEATURE_LABEL[f.feature] || f.feature} (${z(f.mean_z)})`).join(', ')}.`);
  return parts.join(' ');
}

function Bar({ p }) {
  return <span className="tq-bar-track"><span className="tq-bar-fill" style={{ width: `${Math.max(0, Math.min(1, p ?? 0)) * 100}%` }} /></span>;
}

/** One ranked hypothesis. `compact` = the Overview row; otherwise the full row with the model's own per-feature evidence. */
function HypothesisRow({ h, top, compact, rank }) {
  return (
    <li className={`tq-hyp ${top ? 'is-top' : ''}`} data-testid={`hyp-${h.hypothesis}`}>
      <div className="tq-hyp-head">
        <strong><span className="tq-an-rank tq-num">{rank}</span>{title(h.hypothesis)}</strong>
        <Bar p={h.probability} />
        <span className="tq-num">{h.probability == null ? '—' : pct(h.probability, 1)}</span>
      </div>
      {!compact && (
        <details className="tq-hyp-more" open={top}>
          <summary>Evidence{h.compared_with ? ` compared with ${title(h.compared_with)}` : ''}</summary>
          <div className="tq-hyp-grid">
            <div><span className="tq-section-title">Supports it</span>
              {h.supporting?.length ? <ul className="tq-list">{h.supporting.map((x) => <li key={x.feature}>{FEATURE_LABEL[x.feature] || x.feature}: observed {z(x.observed_z)}, signature {z(x.signature_z)}</li>)}</ul> : <p className="tq-muted">none</p>}</div>
            <div><span className="tq-section-title">Contradicts it</span>
              {h.contradicting?.length ? <ul className="tq-list">{h.contradicting.map((x) => <li key={x.feature}>{FEATURE_LABEL[x.feature] || x.feature}: observed {z(x.observed_z)}, signature {z(x.signature_z)}</li>)}</ul> : <p className="tq-muted">none</p>}</div>
            <div><span className="tq-section-title">Best separating test</span>
              {h.best_separating_test ? <p>{h.best_separating_test.test} against {title(h.best_separating_test.versus)} <span className="tq-muted">(signature separation {fmt(h.best_separating_test.separation, 1)} σ)</span></p> : <p className="tq-muted">none learned</p>}</div>
          </div>
        </details>)}
    </li>
  );
}

const postTone = (post) => (post?.label === 'confident' ? 'ok' : post?.label === 'ambiguous' ? 'warn' : 'info');

export function SimDiagnosticsPage({ d, go, stale, setWb, role = 'viewer', embedded = false }) {
  const { plan, error } = usePlan(d);
  const [ctx, setCtx] = useAnalysisContext('SIMULATION');
  const [tab, setTab] = useState('hypotheses');
  const s = d?.status || {}; const sc = s.scenario || {};
  const hasSim = s.t !== undefined && s.t !== null;
  const [tone, head, detail] = conditionOf(d || {}, plan, stale);
  const injected = sc.fault && finite(s.t) && finite(sc.inject_after_s) && s.t >= sc.inject_after_s;
  const rec = plan?.recommended_test;
  const spec = rec && TEST_SPECS[rec.test];
  const post = plan?.posterior;
  const c1 = plan?.c1;
  const suff = plan?.sufficiency;
  const ranked = post && plan?.hypotheses?.length ? plan.hypotheses : [];
  const configure = () => { setWb?.((x) => ({ ...x, prefill: rec?.worth_running ? rec.test : 'profile' })); go('tests'); };

  useEffect(() => {
    const incId = s.incident?.id;
    if (incId && !ctx?.incidentId) {
      setCtx({ incidentId: incId, sourcePage: 'diagnostics' });
    }
  }, [s.incident?.id, ctx?.incidentId]); // eslint-disable-line react-hooks/exhaustive-deps

  const recommendation = (
    <Card title="Diagnostic test suggestion (simulated)" id="c-next-test" icon={Compass} sub="The most informative next active test in simulation" right={<ProvBadge kind="DERIVED" />}>
      {!post ? <Empty>No hypothesis ranking yet, so no test can be chosen. Hypotheses appear after an anomaly has persisted for {plan?.min_evidence_windows ?? 8} windows.</Empty>
        : !rec ? <Empty>No test is currently allowed for this run (see Safety Supervisor reasons on Diagnostic Investigation).</Empty>
          : !rec.worth_running ? (
            <p data-testid="next-none">No test is expected to remove at least {fmt(rec.gate_min_info_gain_nats, 2)} nats of uncertainty: {rec.test} would remove {fmt(rec.expected_info_gain_nats, 2)} nats.</p>
          ) : (
            <div data-testid="next-test">
              <p><strong>{spec?.name || rec.test}</strong> removes <strong className="tq-num">{fmt(rec.expected_info_gain_nats, 2)}</strong> nats of uncertainty.</p>
              <p className="tq-muted">{spec?.target}</p>
            </div>)}
      <div className="tq-row tq-mt tq-an-actions">
        <button type="button" className="tq-btn tq-primary" onClick={configure} disabled={!hasSim}>
          <FlaskConical size={14} aria-hidden="true" /> Configure in Diagnostic Investigation <ArrowRight size={14} aria-hidden="true" />
        </button>
      </div>
    </Card>);

  const simExtra = (
    <div className="tq-an-page" data-testid="sim-diagnostics-embedded">
      {error && error !== 'unavailable' && hasSim && <p className="tq-callout warn">The workbench plan could not be loaded: {error}</p>}
      <Tabs label="Simulation analyst views" idBase="c1-tab" value={tab} onChange={setTab}
        tabs={[{ key: 'hypotheses', label: 'Hypotheses', count: ranked.length || undefined }, { key: 'evidence', label: 'Simulation evidence' }, { key: 'explain', label: 'Top features & timeline' }]} />
      {tab === 'hypotheses' && (
        <TabPanel tab="hypotheses" idBase="c1-tab">
          <Card title="Fault hypotheses" id="c-hyps-all" icon={Microscope} sub="Posterior hypothesis ranking (simulated model · % probability)"
            right={<span className="tq-an-right">{post && <Pill tone={postTone(post)}>{post.label}{post.ood ? ' · OOD' : ''}</Pill>}<ProvBadge kind="DERIVED" /></span>}>
            {!ranked.length ? <Empty>No hypothesis ranking yet.</Empty> : (
              <ol className="tq-hyps" aria-label="Ranked fault hypotheses">{ranked.map((h, i) => <HypothesisRow key={h.hypothesis} h={h} top={i === 0} rank={i + 1} />)}</ol>)}
          </Card>
          <div className="tq-mt">{recommendation}</div>
        </TabPanel>)}
      {tab === 'evidence' && (
        <TabPanel tab="evidence" idBase="c1-tab">
          <C1ScoreCard d={d} />
          <div className="tq-an-grid tq-mt">
            <Card title="Operating condition & ground truth" id="c-cond" right={<ProvBadge kind="SIMULATED" />}>
              <dl className="tq-kv">
                <dt>Scenario ground truth</dt><dd>{!hasSim ? '—' : !sc.fault ? 'no fault scheduled' : injected ? <Pill tone="info">{`${title(sc.fault)} injected`}</Pill> : `${title(sc.fault)} scheduled at t = ${sc.inject_after_s} s`}</dd>
                <dt>{embedded ? 'Latest window' : 'Condition'}</dt><dd>{embedded ? (detail || head) : `${head} — ${detail}`}</dd>
                <dt>Bin status</dt><dd>{c1 ? SCORE_STATUS[c1.status] || title(c1.status) : '—'}</dd>
                {c1?.score_over_threshold != null && (
                  <><dt>Window ratio</dt><dd className="tq-num">{fmt(c1.score_over_threshold, 2)} × learned threshold</dd></>
                )}
              </dl>
            </Card>
            <Card title="Evidence sufficiency" id="c-unknown" right={suff ? <SufficiencyBadge s={suff} /> : null}>
              {!suff ? <Empty>{hasSim ? 'Waiting for workbench plan.' : 'No simulation running.'}</Empty> : <p>{suff.reason}.</p>}
            </Card>
          </div>
        </TabPanel>)}
      {tab === 'explain' && (
        <TabPanel tab="explain" idBase="c1-tab">
          <Card title="Features furthest from baseline" id="c-how" icon={Workflow} right={<ProvBadge kind="DERIVED" />}>
            {!plan?.top_features?.length ? <Empty>{hasSim ? 'No anomalous evidence windows yet.' : 'No simulation running.'}</Empty> : (
              <div className="tq-table-wrap"><table className="tq-table tq-small"><thead><tr><th scope="col">Feature</th><th scope="col" className="tq-th-num">Mean deviation (σ)</th></tr></thead>
                <tbody>{plan.top_features.map((f) => <tr key={f.feature}><th scope="row">{FEATURE_LABEL[f.feature] || f.feature}</th><td className="tq-num">{z(f.mean_z)}</td></tr>)}</tbody></table></div>)}
          </Card>
          <div className="tq-mt"><C1TimelineCard d={d} /></div>
        </TabPanel>)}
      <TraceLink go={go} setWb={setWb} stages={['observation', 'hypothesis']} testid="c1-trace" />
    </div>
  );

  if (embedded) return simExtra;
  return <AnomalyDetectionPage mode="SIMULATION" d={d} go={go} stale={stale} role={role} setWb={setWb} extraSection={simExtra} />;
}
