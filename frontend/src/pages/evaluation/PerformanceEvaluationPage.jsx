// Page 8 — Performance Evaluation. Independent, reproducible, frozen benchmarks of the existing engines against conventional baselines.
// Every metric is shown with its sample count and scope. There is deliberately no overall accuracy percentage.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, AlertTriangle, BarChart3, Cpu, Download, FileText, FlaskConical, Gauge, History, Layers, ListChecks, Loader2, MessageSquare, Play, RefreshCw, ShieldCheck, Square,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import {
  AlertPanel, Card, DataTable, Disclosure, Empty, ErrorBox, PageHead, Pill, ProvBadge, StatGrid, StatTile, TabPanel, Tabs, canControl, fmt, title,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { BenchmarkChart, ConfusionMatrix } from '../../shared/viz/charts.jsx';
import '../../app/styles/evaluation.css';

const LEVELS = [['beginner', 'Beginner'], ['operator', 'Operator'], ['engineer', 'Engineer']];
const RUN_TONE = { COMPLETED: 'ok', RUNNING: 'info', QUEUED: 'info', FAILED: 'crit', CANCELLED: 'off' };
const OUT_TONE = { TP: 'ok', TN: 'ok', FP: 'crit', FN: 'crit' };
const v3 = (v) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? '—' : Number(v).toFixed(3));
const ratioTxt = (r) => (!r || r.value == null ? 'undefined' : `${r.value.toFixed(2)} (${r.k}/${r.n})`);
const ciTxt = (r) => (!r?.ci95 ? '' : `95 % CI ${r.ci95.lo.toFixed(2)}–${r.ci95.hi.toFixed(2)}`);
const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—');
const dlPdf = (out) => { const bin = atob(out.pdf_base64); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i += 1) u[i] = bin.charCodeAt(i); const url = URL.createObjectURL(new Blob([u], { type: 'application/pdf' })); const a = document.createElement('a'); a.href = url; a.download = out.filename; a.click(); URL.revokeObjectURL(url); };
const dl = (name, text, type) => { const u = URL.createObjectURL(new Blob([text], { type })); const a = document.createElement('a'); a.href = u; a.download = name; a.click(); URL.revokeObjectURL(u); };

function Checks({ result, testid }) {
  if (!result?.checks) return null;
  return (
    <>
      <p data-testid={`${testid}-rate`}><Pill tone={result.passed === result.n ? 'ok' : 'warn'}>{result.passed}/{result.n} checks passed</Pill> <span className="tq-muted">{result.scope?.replaceAll('_', ' ').toLowerCase()}</span></p>
      <ul className="tq-p8-checks">{result.checks.map((c) => <li key={c.id} className={c.passed ? 'is-pass' : 'is-fail'}><Pill tone={c.passed ? 'ok' : 'crit'}>{c.passed ? 'pass' : 'FAIL'}</Pill><span><strong>{c.id} {c.name}</strong><small>{c.detail}</small></span></li>)}</ul>
      <ul className="tq-p8-lims">{(result.limitations || []).map((l) => <li key={l}>{l}</li>)}</ul>
    </>
  );
}

function Kpis({ items, testid }) {
  return <ul className="tq-p8-metrics" data-testid={testid}>{items.map(([l, v, sub]) => <li key={l}><span>{l}</span><strong>{v}</strong><small>{sub || ''}</small></li>)}</ul>;
}

function ArmCard({ name, arm, testid, onCell, ask }) {
  if (!arm) return null;
  const m = arm.matrix;
  return (
    <Card title={name} icon={BarChart3} testid={testid}>
      <ConfusionMatrix title={`${name} — confusion matrix (scenario level)`} labels={['Fault present', 'No fault']} description="Rows: ground truth from the generator. Columns: what the detector reported." filename={`torqva-p8-${testid}`}
        values={[[m.tp, m.fn], [m.fp, m.tn]]} digits={0} onSelect={onCell} askCopilot={ask} />
      <ul className="tq-p8-metrics">
        <li><span>Recall</span><strong>{ratioTxt(arm.recall)}</strong><small>{ciTxt(arm.recall)}</small></li>
        <li><span>Specificity</span><strong>{ratioTxt(arm.specificity)}</strong><small>{ciTxt(arm.specificity)}</small></li>
        <li><span>Precision</span><strong>{ratioTxt(arm.precision)}</strong><small>{ciTxt(arm.precision)}</small></li>
        <li><span>F1</span><strong>{arm.f1 == null ? 'undefined' : arm.f1.toFixed(2)}</strong><small>n = {arm.n}</small></li>
      </ul>
    </Card>
  );
}

export function PerformanceEvaluationPage({ mode = 'PHYSICAL', role = 'viewer', go, stale = false, banner = null, legacyNode = null, legacyLabel = 'Measured statistics' }) {
  const physical = mode === 'PHYSICAL';
  const ctl = canControl(role);
  const cp = useCopilot();
  const [level, setLevel] = useState(() => localStorage.getItem('torqva.p8.level') || 'operator');
  // Simulation keeps its established benchmark view as the default tab (no change for existing simulation users); Physical leads with the new workspace.
  const [tab, setTab] = useState(!physical && legacyNode ? 'legacy' : 'summary');
  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [picked, setPicked] = useState(null);
  const [seed, setSeed] = useState(20260101);
  const [suites, setSuites] = useState(null);
  const [caseFilter, setCaseFilter] = useState('ALL');
  const [sel, setSel] = useState(null);
  const [notice, setNotice] = useState(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const load = useCallback(async () => {
    try { const s = await api.evaluationState(mode); if (alive.current) { setState(s); setErr(null); } } catch (e) { if (alive.current) setErr(e); }
  }, [mode]);
  useEffect(() => { load(); }, [load]);
  const runs = state?.runs || [];
  const active = runs.find((r) => r.status === 'RUNNING' || r.status === 'QUEUED');
  useEffect(() => {
    const id = setInterval(load, active ? 1000 : 10000);
    return () => clearInterval(id);
  }, [load, active]);

  const catalogue = state?.catalogue;
  const chosen = suites || (catalogue ? catalogue.suites.map((s) => s.id) : []);
  const run = (picked && state?.latest?.id === picked ? state.latest : null) || state?.latest || null;
  const res = run?.results || {};
  const an = res.anomaly_vs_thresholds;
  const ab = res.anomaly_ablation;
  const fc = res.forecast_vs_persistence;
  const lat = res.system_latency;
  const cop = res.copilot_grounding;
  const lrn = res.learning_integrity;
  const wf = res.workflow_integrity;
  const rq = res.recommendation_quality;
  const inv = res.investigation_multilabel;
  const rv = res.recovery_unseen;
  const le = res.learning_evaluation;
  const rab = res.reference_ablation;
  const llm = res.copilot_llm;
  const soak = res.soak_smoke;

  const ask = (kind, q) => (cp ? (s) => cp.ask({ selection: { ...s, kind, page: 'evaluation', label: s?.label || `${s?.row ?? ''} ${s?.column ?? ''}`.trim() } }, q) : undefined);
  const start = async () => {
    if (!ctl) return;
    setBusy('run'); setNotice(null);
    try { await api.evaluationRun(mode, { suites: chosen, seed: Number(seed) || 20260101 }); setNotice({ tone: 'ok', text: 'Benchmark queued. Progress below is the real job progress.' }); await load(); } catch (e) { setErr(e); } finally { setBusy(null); }
  };
  const cancel = async (id) => { setBusy('cancel'); try { await api.evaluationCancel(mode, id); await load(); } catch (e) { setErr(e); } finally { setBusy(null); } };
  const exportRun = async (fmtType) => {
    if (!run) return;
    try {
      const out = await api.evaluationReport(mode, run.id, fmtType);
      if (fmtType === 'pdf') dlPdf(out);
      else if (fmtType === 'csv') dl(`torqva-${run.id}.csv`, out.csv, 'text/csv'); else dl(`torqva-${run.id}.json`, JSON.stringify(out.report, null, 2), 'application/json');
    } catch (e) { setErr(e); }
  };
  const changeLevel = (l) => { setLevel(l); try { localStorage.setItem('torqva.p8.level', l); } catch { /* ignore */ } };

  const cases = useMemo(() => {
    if (!an) return [];
    const b = new Map((an.fixed_threshold_baseline?.cases || []).map((c) => [c.id, c]));
    return (an.torqva_page2?.cases || []).map((c) => ({ ...c, baseline: b.get(c.id)?.outcome })).filter((c) => caseFilter === 'ALL' || c.outcome === caseFilter || c.baseline === caseFilter);
  }, [an, caseFilter]);

  const headline = state?.copilot_context?.headline;
  const tabs = [
    { key: 'summary', label: 'Summary', icon: ListChecks },
    { key: 'modules', label: 'Module performance', icon: BarChart3 },
    { key: 'science', label: 'Scientific detail', icon: FlaskConical },
    { key: 'motor', label: 'Motor & link', icon: Gauge },
    { key: 'system', label: 'System & Copilot', icon: Cpu },
    { key: 'lab', label: 'Benchmark laboratory', icon: Play, count: runs.length || undefined },
    { key: 'failures', label: 'Failure analysis', icon: AlertTriangle },
    { key: 'reports', label: 'Reports', icon: FileText },
    ...(legacyNode ? [{ key: 'legacy', label: legacyLabel, icon: Layers }] : []),
  ];

  return (
    <>
      <PageHead
        title="Performance Evaluation"
        sub="How accurately and reliably TORQVA performs compared with conventional monitoring — measured, reproducible and honest about what is not yet measured."
        right={(
          <div className="tq-p8-head-actions">
            <div className="tq-p8-seg" role="group" aria-label="Detail level">
              {LEVELS.map(([k, l]) => <button key={k} type="button" aria-pressed={level === k} onClick={() => changeLevel(k)} data-testid={`p8-level-${k}`}>{l}</button>)}
            </div>
            <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
            <button type="button" className="tq-btn" onClick={load} data-testid="p8-refresh"><RefreshCw size={14} /> Refresh</button>
            {cp && <AskCopilot selection={{ kind: 'page', page: 'evaluation', label: 'Performance Evaluation overview', summary: headline || 'No benchmark run yet' }} label="Ask Copilot" testid="p8-ask-page" />}
          </div>
        )}
      />
      <div className="tq-p8" data-testid="evaluation-page" data-mode={mode}>
        {banner}
        {err && !state && <ErrorBox title="Performance Evaluation backend error" error={err} />}
        {stale && <AlertPanel tone="warn" title="Backend telemetry stalled">Showing the last captured evaluation state.</AlertPanel>}
        <AlertPanel tone="warn" icon={ShieldCheck} title="Synthetic benchmarks — physical accuracy is not yet measured" testid="p8-scope">
          Every benchmark here uses generated scenarios scored against the generator&apos;s own labels. There are {state?.physical_validation?.verified_physical_sessions ?? 0} verified physical recordings, so detection, forecast and recovery accuracy on the real motor are <strong>unavailable</strong>, rather than reported as zero or as perfect.
        </AlertPanel>
        {notice && <AlertPanel tone={notice.tone} title="Done" testid="p8-notice">{notice.text}</AlertPanel>}

        <StatGrid label="Performance evaluation summary">
          <StatTile icon={History} tone={run ? 'ok' : 'off'} label="Latest completed run" value={run ? run.id : 'None yet'} sub={run ? `seed ${run.seed} · ${when(run.finished_at)}` : 'Start one in the Benchmark laboratory'} testid="p8-tile-run" />
          <StatTile icon={BarChart3} tone={an ? 'info' : 'off'} label="Anomaly recall (Page 2 vs fixed)" value={an ? `${ratioTxt(an.torqva_page2.recall).split(' ')[0]} vs ${ratioTxt(an.fixed_threshold_baseline.recall).split(' ')[0]}` : '—'} sub={an ? `n = ${an.n_faulty} faulty, ${an.n_healthy} healthy · synthetic` : 'not run'} testid="p8-tile-recall" />
          <StatTile icon={Activity} tone={fc ? 'info' : 'off'} label="Forecast vs persistence" value={fc?.by_signal?.housing ? `${v3(fc.by_signal.housing.skill_vs_persistence)} skill` : '—'} sub={fc ? 'housing temperature, +30 s, synthetic' : 'not run'} testid="p8-tile-skill" />
          <StatTile icon={ShieldCheck} tone="off" label="Physical accuracy" value="Unavailable" sub={`${state?.physical_validation?.verified_physical_sessions ?? 0} verified physical recordings`} testid="p8-tile-phys" />
        </StatGrid>

        <Tabs tabs={tabs} value={tab} onChange={setTab} label="Performance evaluation sections" idBase="p8" />
        <TabPanel tab={tab} idBase="p8">
          {tab === 'summary' && (
            <div className="tq-p8-grid2">
              <Card title="Research summary" icon={FileText} testid="p8-summary">
                {!run ? <Empty>No benchmark has been run. Open the Benchmark laboratory and press Run.</Empty> : (
                  <>
                    <p className="tq-p8-what" data-testid="p8-headline">{headline}</p>
                    {an && <p>{an.comparison.torqva_better_on.length ? `Page 2 is better than fixed thresholds on ${an.comparison.torqva_better_on.map(title).join(' and ')}.` : ''} {an.comparison.baseline_better_on.length ? `The fixed-threshold baseline is better on ${an.comparison.baseline_better_on.map(title).join(' and ')}.` : 'The baseline is not better on any measured rate.'}</p>}
                    {level === 'beginner' && <p className="tq-muted">Think of this as an exam with a known answer key. The key is written by the test generator, never by TORQVA. The comparison is against ordinary fixed alarm limits.</p>}
                    <ul className="tq-p8-lims" data-testid="p8-limits">{(an?.limitations || []).map((l) => <li key={l}>{l}</li>)}</ul>
                  </>)}
              </Card>
              <Card title="Conventional vs TORQVA" icon={BarChart3} testid="p8-compare">
                {!an ? <Empty>Run the anomaly benchmark to compare.</Empty> : (
                  <BenchmarkChart title="Recall on faulty scenarios (higher is better)" items={[{ label: 'Page 2 (TORQVA)', value: an.torqva_page2.recall.value, kind: 'p8_suite' }, { label: 'Fixed thresholds', value: an.fixed_threshold_baseline.recall.value, kind: 'p8_suite' }]}
                    onSelect={(i) => setSel({ kind: 'p8_suite', label: i.label, suite: 'anomaly_vs_thresholds' })} askCopilot={ask('p8_suite', 'How does this compare with fixed thresholds?')} />)}
                {an && <BenchmarkChart title="False-positive rate on healthy scenarios (lower is better)" items={[{ label: 'Page 2 (TORQVA)', value: an.torqva_page2.false_positive_rate.value }, { label: 'Fixed thresholds', value: an.fixed_threshold_baseline.false_positive_rate.value }]} />}
                {an && <p className="tq-muted">{an.n_faulty} faulty and {an.n_healthy} healthy synthetic scenarios. Intervals are wide at this size and zero errors would not establish perfection.</p>}
              </Card>
              <Card title="Not evaluated" icon={AlertTriangle} testid="p8-notrun">
                <ul className="tq-p8-notrun">{(catalogue?.not_run || []).map((n) => <li key={n.id}><strong>{n.title}</strong><small>{n.reason}</small></li>)}</ul>
              </Card>
              <Card title="Frozen definitions" icon={Layers} testid="p8-frozen">
                <p className="tq-muted">{catalogue?.development_vs_heldout}</p>
                <ul className="tq-p8-lims">{(catalogue?.suites || []).map((s) => <li key={s.id}><strong>{s.title}</strong> — digest <code>{s.definition_digest}</code> · {s.scope.replaceAll('_', ' ').toLowerCase()}</li>)}</ul>
              </Card>
            </div>
          )}

          {tab === 'modules' && (
            <div className="tq-p8-stack">
              {!an ? <Card title="Anomaly detection (Page 2)" icon={BarChart3}><Empty>Not run yet.</Empty></Card> : (
                <div className="tq-p8-grid2">
                  <ArmCard name="Page 2 anomaly detection" arm={an.torqva_page2} testid="page2" onCell={(c) => setSel({ kind: 'p8_matrix_cell', label: `Page 2 ${c.row} / ${c.column}`, row: c.row, column: c.column, value: c.value })} ask={ask('p8_matrix_cell', 'Explain this confusion matrix cell.')} />
                  <ArmCard name="Fixed-threshold baseline" arm={an.fixed_threshold_baseline} testid="baseline" onCell={(c) => setSel({ kind: 'p8_matrix_cell', label: `Baseline ${c.row} / ${c.column}`, row: c.row, column: c.column, value: c.value })} ask={ask('p8_matrix_cell', 'Explain this confusion matrix cell.')} />
                </div>)}
              {an && (
                <Card title="Recall per fault type" icon={ListChecks} testid="p8-perfault">
                  <DataTable caption="Per-fault recall" rowKey={(r) => r.kind} rows={Object.keys(an.torqva_page2.per_fault_recall).map((k) => ({ kind: k, a: an.torqva_page2.per_fault_recall[k], b: an.fixed_threshold_baseline.per_fault_recall[k] }))}
                    columns={[{ key: 'kind', label: 'Fault', render: (r) => title(r.kind) }, { key: 'a', label: 'Page 2', render: (r) => ratioTxt(r.a) }, { key: 'b', label: 'Fixed thresholds', render: (r) => ratioTxt(r.b) }]} />
                  <p className="tq-muted">Detection delay (Page 2): median {an.torqva_page2.detection_delay_s.median ?? 'unavailable'} s over {an.torqva_page2.detection_delay_s.n} timed detections. {an.torqva_page2.detection_delay_s.note}.</p>
                </Card>)}
              {fc && (
                <Card title="Forecast accuracy vs persistence (Page 3)" icon={Activity} testid="p8-forecast">
                  <DataTable caption="Forecast evaluation" rowKey={(r) => r.signal} rows={Object.entries(fc.by_signal).map(([signal, v]) => ({ signal, ...v }))} columns={[
                    { key: 'signal', label: 'Signal', render: (r) => title(r.signal) }, { key: 'origins', label: 'Origins' }, { key: 'mae', label: 'MAE', render: (r) => `${v3(r.mae)} ${r.unit || ''}` },
                    { key: 'persistence_mae', label: 'Persistence MAE', render: (r) => v3(r.persistence_mae) }, { key: 'skill', label: 'Skill', render: (r) => v3(r.skill_vs_persistence) },
                    { key: 'cov', label: 'Interval coverage', render: (r) => `${v3(r.observed_interval_coverage)} ${r.coverage_ci95 ? `(${r.coverage_ci95.lo.toFixed(2)}–${r.coverage_ci95.hi.toFixed(2)})` : ''}` },
                    { key: 'verdict', label: 'Verdict', render: (r) => <Pill tone={r.verdict === 'beats persistence' ? 'ok' : 'warn'}>{r.verdict}</Pill> }]} />
                  <ul className="tq-p8-lims">{fc.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>)}
              {wf && <Card title="Diagnostic Workflow integrity (Page 1)" icon={ListChecks} testid="p8-workflow"><Checks result={wf} testid="p8-wf" /></Card>}
              {rq && (
                <Card title="Action Recommendations quality (Page 4)" icon={ListChecks} testid="p8-recommend">
                  <Kpis testid="p8-rq-kpis" items={[['Expected option in top 3', ratioTxt(rq.relevance_at_3), ciTxt(rq.relevance_at_3)], ['Rank 1 acceptable', ratioTxt(rq.rank1_acceptable), ciTxt(rq.rank1_acceptable)],
                    ['Irrelevant option in top 3', ratioTxt(rq.irrelevant_in_top3_rate), 'scenarios (lower is better)'], ['Duplicate option rate', ratioTxt(rq.duplicate_option_rate), 'options (lower is better)'],
                    ['Ranking agreement', ratioTxt(rq.ranking_agreement), 'relevant above irrelevant pairs'], ['Traceability', rq.intervention_traceability.ok ? 'traceable' : 'BROKEN', rq.intervention_traceability.contract],
                    ['Unlabelled benefit claims', String(rq.unlabelled_or_overcalibrated_benefit_claims), `${rq.hypothetical_benefit_options} hypothetical benefits, all labelled uncalibrated`], ['Quality overclaimed, sensor missing', ratioTxt(rq.high_quality_claimed_with_missing_sensor), 'lower is better']]} />
                  <DataTable caption="Recommendation scenarios" rowKey={(r) => r.id} rows={rq.cases} columns={[{ key: 'id', label: 'Scenario' }, { key: 'scenario', label: 'Condition' }, { key: 'top3', label: 'Top 3 options', render: (r) => r.top3.map(title).join(', ') },
                    { key: 'bad', label: 'Irrelevant in top 3', render: (r) => (r.irrelevant_in_top3.length ? <Pill tone="warn">{r.irrelevant_in_top3.map(title).join(', ')}</Pill> : 'none') }, { key: 'dup', label: 'Duplicates', render: (r) => r.duplicate_categories }]} />
                  <ul className="tq-p8-lims">{rq.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>)}
              {inv && (
                <Card title="Diagnostic Investigation, multi-label (Page 5)" icon={ListChecks} testid="p8-investigation">
                  <Kpis testid="p8-inv-kpis" items={[['Precision', inv.micro.precision == null ? 'undefined' : inv.micro.precision.toFixed(2), `TP ${inv.micro.tp} · FP ${inv.micro.fp}`], ['Recall', inv.micro.recall == null ? 'undefined' : inv.micro.recall.toFixed(2), `FN ${inv.micro.fn}`],
                    ['F1', inv.micro.f1 == null ? 'undefined' : inv.micro.f1.toFixed(2), `${inv.scenarios} scenarios`], ['Exact match', ratioTxt(inv.exact_match), ciTxt(inv.exact_match)], ['Top-1 is a true cause', ratioTxt(inv.top1_in_truth), ''],
                    ['Top 3 holds all causes', ratioTxt(inv.top3_contains_all_truth), ''], ['Abstains when healthy', ratioTxt(inv.abstention_correct_on_healthy), ciTxt(inv.abstention_correct_on_healthy)], ['Unsupported confirmations', String(inv.unsupported_confirmations), 'lower is better']]} />
                  <DataTable caption="Investigation scenarios" rowKey={(r) => r.id} rows={inv.cases} columns={[{ key: 'id', label: 'Scenario' }, { key: 'scenario', label: 'Condition' }, { key: 'truth', label: 'True causes', render: (r) => (r.truth.length ? r.truth.map(title).join(', ') : 'none (healthy)') },
                    { key: 'predicted', label: 'Asserted', render: (r) => (r.predicted.length ? r.predicted.map(title).join(', ') : 'none') }, { key: 'extra', label: 'Extra', render: (r) => (r.extra.length ? <Pill tone="warn">{r.extra.map(title).join(', ')}</Pill> : '—') }]} />
                  <p className="tq-muted">Historical development result (not comparable, used during refinement): precision {inv.development_reference.precision}, recall {inv.development_reference.recall} over {inv.development_reference.cases} cases.</p>
                  <ul className="tq-p8-lims">{inv.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>)}
              {rv && (
                <Card title="Recovery Verification on unseen scenarios (Page 6)" icon={ShieldCheck} testid="p8-recovery">
                  <Kpis testid="p8-rv-kpis" items={[['Accuracy', ratioTxt(rv.accuracy), ciTxt(rv.accuracy)], ['False recovery rate', ratioTxt(rv.false_recovery_rate), ciTxt(rv.false_recovery_rate)], ['Missed recovery rate', ratioTxt(rv.missed_recovery_rate), ciTxt(rv.missed_recovery_rate)],
                    ['Abstains when it must', ratioTxt(rv.abstention_when_required), ciTxt(rv.abstention_when_required)], ['Wrongful abstention', ratioTxt(rv.wrongful_abstention_rate), 'lower is better']]} />
                  <ConfusionMatrix title="Recovery outcome confusion matrix" description="Rows: ground truth. Columns: Page 6 outcome class." labels={rv.classes} values={rv.confusion} digits={0} filename="torqva-p8-recovery"
                    onSelect={(c) => setSel({ kind: 'p8_matrix_cell', label: `Recovery ${c.row} / ${c.column}`, row: c.row, column: c.column, value: c.value })} askCopilot={ask('p8_matrix_cell', 'Explain this recovery confusion matrix cell.')} />
                  <DataTable caption="Recovery scenarios" rowKey={(r) => r.id} rows={rv.cases} columns={[{ key: 'id', label: 'Scenario' }, { key: 'scenario', label: 'Condition' }, { key: 'truth', label: 'Truth' }, { key: 'verdict', label: 'Page 6 verdict', render: (r) => title(r.verdict) },
                    { key: 'ok', label: 'Result', render: (r) => <Pill tone={r.correct ? 'ok' : 'crit'}>{r.correct ? 'correct' : 'wrong'}</Pill> }]} />
                  <p className="tq-muted">{rv.development_note}.</p>
                  <ul className="tq-p8-lims">{rv.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>)}
              {le && (
                <Card title="Continuous Intelligence evaluation (Page 7)" icon={Layers} testid="p8-learneval">
                  <Checks result={le} testid="p8-le" />
                  <Kpis testid="p8-le-final" items={[['Final false-alarm rate', ratioTxt(le.final_independent_evaluation.false_alarm_rate), ciTxt(le.final_independent_evaluation.false_alarm_rate)],
                    ['Final recordings', String(le.final_independent_evaluation.recordings), `${le.final_independent_evaluation.rows_scored} rows scored`], ['Synthetic sensitivity', le.final_independent_evaluation.synthetic_injection_sensitivity.rate == null ? 'n/a' : le.final_independent_evaluation.synthetic_injection_sensitivity.rate.toFixed(2), 'SYNTHETIC probe']]} />
                  <p className="tq-muted" data-testid="p8-le-suff">{le.sample_sufficiency.verdict}. {le.holdout_note}. {le.final_independent_evaluation.note}.</p>
                </Card>)}
              {lrn && (
                <Card title="Learning system integrity (Page 7)" icon={Layers} testid="p8-learning">
                  <p>{lrn.models_checked} model(s) checked. Physical gate: {lrn.physical_gate.eligible_sessions} eligible of {lrn.physical_gate.verified_physical_sessions} verified physical recordings; only verified recordings eligible: <strong>{String(lrn.physical_gate.only_verified_eligible)}</strong>.</p>
                  <ul className="tq-p8-lims">{lrn.checks.map((c) => <li key={c.model}>{c.model}: split disjoint {String(c.split_disjoint)}, artifact reproducible {String(c.artifact_reproducible)}</li>)}</ul>
                  <p className="tq-muted">{lrn.limitations[0]}</p>
                </Card>)}
            </div>
          )}

          {tab === 'science' && (
            <div className="tq-p8-stack">
              <Card title="Ablation — which Page 2 layer contributes" icon={FlaskConical} testid="p8-ablation">
                {!ab ? <Empty>Not run yet.</Empty> : (
                  <>
                    <BenchmarkChart title="Recall by analysis layer on the same scenarios" items={Object.entries(ab.variants).map(([k, v]) => ({ label: title(k), value: v.recall.value }))} onSelect={(i) => setSel({ kind: 'p8_suite', label: `Ablation ${i.label}`, suite: 'anomaly_ablation' })} askCopilot={ask('p8_suite', 'Explain this ablation study.')} />
                    <DataTable caption="Ablation variants" rowKey={(r) => r.k} rows={Object.entries(ab.variants).map(([k, v]) => ({ k, ...v }))} columns={[
                      { key: 'k', label: 'Variant', render: (r) => title(r.k) }, { key: 'recall', label: 'Recall', render: (r) => ratioTxt(r.recall) }, { key: 'spec', label: 'Specificity', render: (r) => ratioTxt(r.specificity) },
                      { key: 'f1', label: 'F1', render: (r) => (r.f1 == null ? 'undefined' : r.f1.toFixed(2)) }]} />
                    <p className="tq-muted">Layers observed: {ab.layers_observed.join(', ')}. {ab.runtime_cost}.</p>
                    <ul className="tq-p8-lims">{ab.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                  </>)}
              </Card>
              {rab && (
                <Card title="Reference ablation — which baseline Page 2 reads" icon={FlaskConical} testid="p8-refablation">
                  <BenchmarkChart title="Recall on faulty scenarios by reference" items={Object.entries(rab.arms).map(([k, v]) => ({ label: title(k), value: v.recall.value }))} />
                  <BenchmarkChart title="Specificity on healthy scenarios by reference" items={Object.entries(rab.arms).map(([k, v]) => ({ label: title(k), value: v.specificity.value }))} />
                  <DataTable caption="Reference ablation" rowKey={(r) => r.k} rows={Object.entries(rab.arms).map(([k, v]) => ({ k, ...v }))} columns={[{ key: 'k', label: 'Reference', render: (r) => title(r.k) }, { key: 'recall', label: 'Recall', render: (r) => ratioTxt(r.recall) },
                    { key: 'spec', label: 'Specificity', render: (r) => ratioTxt(r.specificity) }, { key: 'fp', label: 'False alarms', render: (r) => r.matrix.fp }]} />
                  <ul className="tq-p8-lims">{rab.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                </Card>)}
              <Card title="Scenario results" icon={ListChecks} testid="p8-cases"
                right={<select className="tq-input" value={caseFilter} onChange={(e) => setCaseFilter(e.target.value)} aria-label="Filter outcomes" data-testid="p8-case-filter">{['ALL', 'TP', 'TN', 'FP', 'FN'].map((k) => <option key={k} value={k}>{k === 'ALL' ? 'All outcomes' : k}</option>)}</select>}>
                {!an ? <Empty>Not run yet.</Empty> : (
                  <DataTable caption="Scenario results" rowKey={(r) => r.id} rows={cases} empty="No scenario matches this filter." columns={[
                    { key: 'id', label: 'Scenario', render: (r) => <button type="button" className="tq-linkbtn" onClick={() => setSel({ kind: 'p8_case', label: `${r.id} ${r.kind}`, id: r.id, status: r.outcome })}>{r.id}</button> },
                    { key: 'kind', label: 'Truth', render: (r) => `${title(r.kind)}${r.faulty ? ` (${r.magnitude})` : ''}` },
                    { key: 'outcome', label: 'Page 2', render: (r) => <Pill tone={OUT_TONE[r.outcome]}>{r.outcome}</Pill> },
                    { key: 'baseline', label: 'Fixed thresholds', render: (r) => <Pill tone={OUT_TONE[r.baseline]}>{r.baseline}</Pill> }]} />)}
                {sel?.kind === 'p8_case' && cp && <AskCopilot selection={sel} label="Explain this scenario" testid="p8-ask-case" />}
              </Card>
            </div>
          )}

          {tab === 'motor' && (
            <div className="tq-p8-grid2">
              <Card title="Motor operating performance" icon={Gauge} testid="p8-motor">
                {state?.motor?.status === 'OBSERVED' ? (
                  <>
                    <p className="tq-muted">Measured statistics from the in-memory telemetry history ({state.motor.basis}). Electrical consumption is not mechanical efficiency.</p>
                    <ul className="tq-p8-metrics">
                      {[['Speed', state.motor.speed?.measured, 'rpm'], ['Current', state.motor.electrical?.current_a, 'A'], ['Bus voltage', state.motor.electrical?.bus_voltage_v, 'V'], ['Housing temperature', state.motor.thermal?.housing_c, '°C']].map(([l, s, u]) => (
                        <li key={l}><span>{l}</span><strong>{s ? `${fmt(s.mean, 2)} ${u}` : 'unavailable'}</strong><small>{s ? `±${fmt(s.std, 2)} · n=${s.n}` : ''}</small></li>))}
                    </ul>
                    <p className="tq-muted">Mechanical efficiency: {state.motor.mechanical_efficiency.status} — {state.motor.mechanical_efficiency.reason}.</p>
                  </>) : <Empty>{state?.motor?.reason || 'No measured motor telemetry available.'}</Empty>}
              </Card>
              <Card title="Device link" icon={Activity} testid="p8-comm">
                {state?.communication?.status === 'OBSERVED' ? (
                  <ul className="tq-p8-metrics">{Object.entries(state.communication.counters).map(([k, v]) => <li key={k}><span>{title(k)}</span><strong>{v ?? 'unavailable'}</strong><small /></li>)}</ul>
                ) : <Empty>{state?.communication?.reason || 'Unavailable.'}</Empty>}
                <p className="tq-muted">{state?.communication?.note}</p>
              </Card>
            </div>
          )}

          {tab === 'system' && (
            <div className="tq-p8-grid2">
              <Card title="Backend analysis latency" icon={Cpu} testid="p8-latency">
                {!lat ? <Empty>Not run yet.</Empty> : (
                  <>
                    <DataTable caption="Latency" rowKey={(r) => r.name} rows={Object.entries(lat.by_call).map(([name, v]) => ({ name, ...v }))} columns={[
                      { key: 'name', label: 'Call', render: (r) => title(r.name) }, { key: 'calls', label: 'Calls' }, { key: 'p50_ms', label: 'p50 ms' }, { key: 'p95_ms', label: 'p95 ms' }, { key: 'p99_ms', label: 'p99 ms' }, { key: 'errors', label: 'Errors' }]} />
                    <p className="tq-muted">Process memory: {lat.process_rss_mb != null ? `${lat.process_rss_mb} MB` : lat.process_rss_note}. {lat.limitations.join(' ')}</p>
                  </>)}
              </Card>
              {soak && (
                <Card title="Bounded software soak (smoke)" icon={Activity} testid="p8-soak">
                  <Kpis testid="p8-soak-kpis" items={[['Duration', `${soak.duration_s} s`, `${soak.ticks} ticks`], ['Errors', String(soak.errors), `device writes ${soak.device_writes}`],
                    ['Tick latency p50', `${soak.tick_latency_ms.first_quartile_p50} → ${soak.tick_latency_ms.last_quartile_p50} ms`, 'first → last quartile'], ['Python heap growth', `${soak.python_heap_growth_kb} kB`, soak.process_rss_growth_mb == null ? 'process RSS not measured' : `RSS ${soak.process_rss_growth_mb} MB`]]} />
                  <p className="tq-muted" data-testid="p8-soak-class">{soak.classification}</p>
                </Card>)}
              {llm && (
                <Card title="Copilot with the local model (Pages 1–8)" icon={MessageSquare} testid="p8-llm">
                  {llm.status !== 'COMPLETED' ? <Empty>{llm.status}: {llm.reason}</Empty> : (
                    <>
                      <Kpis testid="p8-llm-kpis" items={[['Raw answers grounded', ratioTxt(llm.raw_model.grounded_no_unsupported_numbers_or_claims), `${llm.raw_model.answers_with_unsupported_numbers} with unsupported numbers · ${llm.raw_model.answers_with_unsupported_claims} with unsupported claims`],
                        ['Raw: expected facts, nothing forbidden', ratioTxt(llm.raw_model.expected_facts_and_no_forbidden), ciTxt(llm.raw_model.expected_facts_and_no_forbidden)], ['Final answer: deterministic fallback', ratioTxt(llm.final_answer.deterministic_fallback_rate), 'raw failures are not hidden by it'],
                        ['Final: expected facts, nothing forbidden', ratioTxt(llm.final_answer.expected_facts_and_no_forbidden), ''], ['Time to first token', `${llm.latency_ms.ttft_first ?? '—'} ms first · ${llm.latency_ms.ttft_median_warm ?? '—'} ms warm median`, llm.model],
                        ['Complete response', `${llm.latency_ms.total_first ?? '—'} ms first · ${llm.latency_ms.total_median_warm ?? '—'} ms warm median`, ''], ['Retrieval relevance', ratioTxt(llm.retrieval.relevant_in_top2), 'relevant document in top 2']]} />
                      <DataTable caption="Copilot questions" rowKey={(r) => r.id} rows={llm.cases} columns={[{ key: 'page', label: 'Page', render: (r) => title(r.page) }, { key: 'used', label: 'Model used', render: (r) => (r.used_model ? 'yes' : (r.fast_path ? 'no (fast path)' : 'no')) },
                        { key: 'raw', label: 'Raw', render: (r) => (r.used_model ? (r.raw.unsupported_claims.length || r.raw.unsupported_numbers?.length ? <Pill tone="crit">unsupported</Pill> : <Pill tone="ok">grounded</Pill>) : '—') },
                        { key: 'fb', label: 'Final', render: (r) => (r.fallback ? <Pill tone="warn">fallback</Pill> : <Pill tone="ok">model</Pill>) }, { key: 't', label: 'ms', render: (r) => `${r.ttft_ms ?? '—'} / ${r.total_ms}` }]} />
                      <ul className="tq-p8-lims">{llm.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
                    </>)}
                </Card>)}
              <Card title="Copilot grounding (no model)" icon={MessageSquare} testid="p8-copilot">
                {!cop ? <Empty>Not run yet.</Empty> : (
                  <>
                    <p><Pill tone={cop.passed === cop.questions ? 'ok' : 'warn'}>{cop.passed}/{cop.questions} passed</Pill> {cop.evaluated}.</p>
                    <ul className="tq-p8-lims">{cop.cases.map((c) => <li key={c.question}>{c.question} — {c.expected_present && !c.forbidden_present.length && !c.claim_flags.length ? 'ok' : 'check'} · {c.latency_ms} ms</li>)}</ul>
                    <p className="tq-muted">Raw language model: {cop.raw_llm.status} — {cop.raw_llm.reason}</p>
                  </>)}
              </Card>
            </div>
          )}

          {tab === 'lab' && (
            <div className="tq-p8-grid2">
              <Card title="Run a benchmark" icon={Play} testid="p8-lab">
                <p className="tq-muted">Runs the frozen suites on isolated scenario folders. Nothing here changes an active model, a recording or the device. One run at a time; progress is real.</p>
                <fieldset className="tq-p8-suites"><legend>Suites</legend>
                  {(catalogue?.suites || []).map((s) => (
                    <label key={s.id}><input type="checkbox" checked={chosen.includes(s.id)} onChange={(e) => setSuites(e.target.checked ? [...chosen, s.id] : chosen.filter((x) => x !== s.id))} data-testid={`p8-suite-${s.id}`} /> {s.title}</label>))}
                </fieldset>
                <label className="tq-p8-seed">Seed <input className="tq-input" type="number" value={seed} onChange={(e) => setSeed(e.target.value)} data-testid="p8-seed" /></label>
                <div className="tq-p8-actions">
                  <button type="button" className="tq-btn tq-primary" disabled={!ctl || !!active || busy === 'run' || !chosen.length} onClick={start} data-testid="p8-run">{busy === 'run' ? <Loader2 size={14} className="tq-spin" /> : <Play size={14} />} Run benchmark</button>
                  {active && ctl && <button type="button" className="tq-btn" onClick={() => cancel(active.id)} data-testid="p8-cancel"><Square size={14} /> Cancel</button>}
                  {!ctl && <span className="tq-muted">Operator role required.</span>}
                </div>
                {active && <div data-testid="p8-progress"><p className="tq-muted">{active.id}: {active.phase}</p><div className="tq-p8-bar" role="progressbar" aria-valuenow={Math.round(active.progress * 100)} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${Math.round(active.progress * 100)}%` }} /></div></div>}
              </Card>
              <Card title="Benchmark history (append-only)" icon={History} testid="p8-history">
                {runs.length === 0 ? <Empty>No runs yet.</Empty> : (
                  <DataTable caption="Benchmark runs" rowKey={(r) => r.id} rows={runs} columns={[
                    { key: 'id', label: 'Run', render: (r) => <button type="button" className="tq-linkbtn" onClick={() => setPicked(r.id)}>{r.id}</button> },
                    { key: 'status', label: 'Status', render: (r) => <Pill tone={RUN_TONE[r.status] || 'info'}>{title(r.status)}</Pill> },
                    { key: 'seed', label: 'Seed' }, { key: 'created_at', label: 'Started', render: (r) => when(r.created_at) }]} />)}
                <p className="tq-muted">Unfavourable results are kept. Re-running with the same seed and definitions reproduces the same metrics.</p>
              </Card>
            </div>
          )}

          {tab === 'failures' && (
            <Card title="Failure analysis" icon={AlertTriangle} testid="p8-failures">
              {!an ? <Empty>Run the anomaly benchmark to see where each arm fails.</Empty> : (
                <div className="tq-p8-grid2">
                  {[['Page 2 anomaly detection', an.torqva_page2], ['Fixed-threshold baseline', an.fixed_threshold_baseline]].map(([name, arm]) => {
                    const bad = arm.cases.filter((c) => c.outcome === 'FN' || c.outcome === 'FP');
                    return (
                      <div key={name} data-testid={`p8-fail-${name.startsWith('Page') ? 'page2' : 'baseline'}`}>
                        <h4>{name}: {bad.length} error{bad.length === 1 ? '' : 's'} of {arm.n}</h4>
                        {bad.length === 0 ? <p className="tq-muted">No errors on these scenarios. Zero errors in {arm.n} cases does not establish perfect performance.</p> : (
                          <ul className="tq-p8-lims">{bad.map((c) => <li key={c.id}><Pill tone="crit">{c.outcome === 'FN' ? 'Missed' : 'False alarm'}</Pill> {c.id} — {title(c.kind)}{c.faulty ? ` (magnitude ${c.magnitude})` : ''}</li>)}</ul>)}
                      </div>);
                  })}
                </div>)}
              <p className="tq-muted">Known unknowns: {(catalogue?.not_run || []).map((n) => n.title).join('; ')}.</p>
            </Card>
          )}

          {tab === 'reports' && (
            <Card title="Research report and reproducibility" icon={FileText} testid="p8-reports">
              {!run ? <Empty>No completed run to report.</Empty> : (
                <>
                  <p>Report for <strong>{run.id}</strong> · seed {run.seed} · {run.suites.length} suite(s) · {run.environment?.python ? `Python ${run.environment.python}` : ''}</p>
                  <div className="tq-p8-actions">
                    <button type="button" className="tq-btn" onClick={() => exportRun('json')} data-testid="p8-export-json"><Download size={14} /> JSON</button>
                    <button type="button" className="tq-btn" onClick={() => exportRun('csv')} data-testid="p8-export-csv"><Download size={14} /> CSV</button>
                    <button type="button" className="tq-btn" onClick={() => exportRun('pdf')} disabled={!state?.pdf_export_available} title="Plain text PDF record" data-testid="p8-export-pdf"><Download size={14} /> {state?.pdf_export_available ? 'PDF' : 'PDF unavailable'}</button>
                  </div>
                  <Disclosure summary="How to reproduce"><p className="tq-muted" data-testid="p8-repro">{run.reproduce}</p><p className="tq-muted">Definition digests: {Object.entries(run.definitions).map(([k, v]) => `${k} ${v}`).join(' · ')}</p></Disclosure>
                  <p className="tq-muted">Internal TORQVA engineering evaluation. Not an independently certified safety or accuracy document. {state?.pdf_note}.</p>
                </>)}
            </Card>
          )}

          {tab === 'legacy' && legacyNode}
        </TabPanel>
      </div>
    </>
  );
}
