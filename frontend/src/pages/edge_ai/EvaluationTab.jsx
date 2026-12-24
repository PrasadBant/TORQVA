// Edge AI, Scientific evaluation. Every method is shown as returned (including the ones that beat the neural model). Synthetic or simulated results are never real-motor accuracy.
import React, { useEffect, useMemo, useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { AlertPanel, Card, DataTable, Empty, Pill } from '../../components/components.jsx';
import { api } from '../../shared/api.js';
import { AdvancedDisclosure, ChartGuide, TermHelp, WorkspaceSection } from '../../shared/IntelligenceWorkspace.jsx';
import { ConfusionMatrix } from '../../shared/viz/charts.jsx';
import { LineChart } from './charts.jsx';
import { useLoad } from './hooks.js';
import { ModelPicker } from './ModelTab.jsx';
import { Facts, OriginBadge } from './parts.jsx';
import { bytes, f, int, methodName, methodNote, ms, num } from './vocab.js';

const COLORS = ['var(--tq-viz-1)', 'var(--tq-viz-2)', 'var(--tq-viz-3)', 'var(--tq-viz-4)', 'var(--tq-viz-5)', 'var(--tq-viz-6)', 'var(--tq-viz-7)'];
const NEURAL = 'neural_int8';
// Line pattern per method, so two curves never differ by colour alone.
const DASHES = ['', '7 4', '2 3', '10 3 2 3'];

function Resources({ version, model: modelProp, loading: loadingProp = false }) {
  const managed = modelProp !== undefined;
  const fallback = useLoad(!managed && version ? () => api.edgeModel(version) : null, [managed, version]);
  const m = managed ? modelProp : fallback.data;
  const loading = managed ? loadingProp : fallback.loading;

  if (loading && !m) return <Empty loading>Loading…</Empty>;
  if (!m) return <Empty>Resource figures are not available.</Empty>;
  const t = m.host_timing_ms_per_window || {};
  const v = m.verification;
  const b = v?.firmware_builds;
  const rows = [
    { item: 'Model size in flash (INT8 artifact)', value: bytes(m.architecture?.int8_artifact_bytes), basis: 'model file size' },
    { item: 'Feature extraction per window', value: ms(t.feature_extraction), basis: 'HOST (laptop), not the ESP32-S3' },
    { item: 'INT8 inference per window', value: ms(t.int8_inference), basis: 'HOST (laptop), not the ESP32-S3' },
    { item: 'FP32 inference per window', value: ms(t.fp32_inference), basis: 'HOST (laptop), not the ESP32-S3' },
    { item: 'Inference and feature time on the ESP32-S3', value: 'Not measured on hardware', basis: 'needs a physical bench run' },
    { item: 'Runtime heap, stack and PSRAM on the ESP32-S3', value: 'Not measured on hardware', basis: 'needs a physical bench run' },
    ...(b ? [
      { item: 'Added static RAM in the firmware build', value: `+${int(b.added_static_ram_bytes)} B`, basis: `COMPILE-TIME linker figure (${int(b.baseline?.static_ram_bytes)} B to ${int(b.edge_ai?.static_ram_bytes)} B of ${int(b.edge_ai?.static_ram_total)} B)` },
      { item: 'Added flash in the firmware build', value: `+${int(b.added_flash_bytes)} B`, basis: `COMPILE-TIME linker figure (${int(b.baseline?.flash_bytes)} B to ${int(b.edge_ai?.flash_bytes)} B of ${int(b.edge_ai?.flash_total)} B)` },
    ] : [{ item: 'Firmware build size', value: 'Not available', basis: version === 'ea-sim-0.1.0' ? 'this model is host only and is not in the firmware' : 'no build report' }]),
  ];
  const p = v?.parity_python_vs_firmware_c;
  return (
    <div data-testid="eai-resources">
      <DataTable caption="Resource usage" columns={[{ key: 'item', label: 'Item' }, { key: 'value', label: 'Value', align: 'num' }, { key: 'basis', label: 'Basis' }]} rows={rows} rowKey={(r) => r.item} />
      {b && <p className="eai-fine">{b.note}. These are not runtime measurements.</p>}
      {p && (
        <Facts label="Host parity checks" rows={[
          ['Feature parity (firmware C vs Python, host)', `${int(p.features?.windows)} windows, largest relative difference ${num(p.features?.max_rel_overall) ? p.features.max_rel_overall.toExponential(1) : '—'}`],
          ['Model parity (host)', `${int(p.model?.accumulators_bit_identical)} of ${int(p.model?.vectors)} vectors bit-identical`],
          ['State machine parity (host)', `${int(p.state_machine?.state_mismatches)} mismatches in ${int(p.state_machine?.windows)} windows`],
        ]} />
      )}
      {(v?.not_measured || []).length > 0 && (
        <>
          <h4 className="eai-h4">Still needs a physical bench</h4>
          <ul className="eai-lims" data-testid="eai-not-measured">{v.not_measured.map((n) => <li key={n}>{n}</li>)}</ul>
        </>
      )}
    </div>
  );
}

export function EvaluationTab({
  version,
  setVersion,
  model: modelProp,
  modelLoading: modelLoadingProp = false,
  showPicker = true,
}) {
  const { data, error, loading } = useLoad(() => api.edgeEvaluation(version), [version]);
  const managed = modelProp !== undefined;
  const fallbackModel = useLoad(!managed && version ? () => api.edgeModel(version) : null, [managed, version]);
  const modelMeta = managed ? modelProp : fallbackModel.data;
  const modelLoading = managed ? modelLoadingProp : fallbackModel.loading;

  const splits = data?.splits || {};
  const keys = Object.keys(splits);
  const [split, setSplit] = useState(null);
  useEffect(() => { setSplit((s) => (s && splits[s] ? s : keys[0] || null)); }, [data]); // eslint-disable-line react-hooks/exhaustive-deps
  const sp = split ? splits[split] : null;
  const methods = sp?.methods || {};
  const names = Object.keys(methods);
  const neural = methods[NEURAL];

  const tableRows = useMemo(() => names.map((n) => {
    const o = methods[n].overall || {}; const on = methods[n].sessions?.onset;
    return { name: n, auroc: o.auroc, precision: o.precision, recall: o.recall, f1: o.f1, fpr: o.false_positive_rate, onset: on ? `${on.detected}/${on.sessions}` : '—', delay: on?.median_delay_s, onsetRate: on && on.sessions ? on.detected / on.sessions : null };
  }), [names, methods]);
  const better = useMemo(() => {
    const a = neural?.overall?.auroc;
    return num(a) ? tableRows.filter((r) => r.name !== NEURAL && num(r.auroc) && r.auroc > a).map((r) => methodName(r.name)) : [];
  }, [tableRows, neural]);
  const bestF1 = useMemo(() => {
    const cands = tableRows.filter((r) => num(r.f1));
    if (!cands.length) return null;
    return cands.reduce((best, r) => (r.f1 > best.f1 ? r : best), cands[0]);
  }, [tableRows]);
  const curves = useMemo(() => {
    const roc = []; const pr = [];
    names.forEach((n, i) => {
      const m = methods[n]; const isN = n === NEURAL; const color = isN ? 'var(--tq-text)' : COLORS[i % COLORS.length]; const dash = isN ? undefined : DASHES[i % DASHES.length] || undefined;
      if (m.roc?.fpr) roc.push({ id: n, label: methodName(n), color, dash, width: isN ? 3 : 1.5, faint: !isN, points: m.roc.fpr.map((x, j) => [x, m.roc.tpr[j]]) });
      if (m.pr?.recall) pr.push({ id: n, label: methodName(n), color, dash, width: isN ? 3 : 1.5, faint: !isN, points: m.pr.recall.map((x, j) => [x, m.pr.precision[j]]) });
    });
    return { roc, pr };
  }, [names, methods]);

  const kinds = useMemo(() => [...new Set(names.flatMap((n) => Object.keys(methods[n].by_fault || {})))], [names, methods]);
  const sevs = useMemo(() => [...new Set(names.flatMap((n) => Object.keys(methods[n].by_severity || {})))], [names, methods]);
  const matrixCols = (src) => [{ key: 'k', label: src === 'fault' ? 'Fault kind' : 'Severity' }, ...names.map((n) => ({ key: n, label: methodName(n), align: 'num', render: (r) => f(r[n], 2) }))];
  const matrixRows = (src, list) => list.map((k) => ({ k, ...Object.fromEntries(names.map((n) => [n, methods[n][src === 'fault' ? 'by_fault' : 'by_severity']?.[k]?.recall])) }));
  const q = sp?.quantization;
  const nuis = neural?.sessions?.nuisance || {};
  const nw = neural?.nuisance_windows || {};
  const silent = neural?.acoustically_silent_faults || {};
  const o = neural?.overall;
  const cm = o?.confusion;
  const origin = sp?.origin || data?.origin;
  const buildInfo = modelMeta?.verification?.firmware_builds;

  const breakdownContent = sp && (
    <>
      <div className="eai-stack">
        <Card title="Recall by fault kind" sub="Windows at or above the method's own threshold" testid="eai-byfault">
          <DataTable caption="Recall by fault kind" columns={matrixCols('fault')} rows={matrixRows('fault', kinds)} rowKey={(r) => r.k} empty="No per-fault results." />
        </Card>
        <Card title="Recall by severity" testid="eai-bysev">
          <DataTable caption="Recall by severity" columns={matrixCols('sev')} rows={matrixRows('sev', sevs)} rowKey={(r) => r.k} empty="No per-severity results." />
        </Card>
      </div>
      <div className="eai-grid2">
        <Card title="FP32 versus INT8" sub="What 8-bit quantisation changes" testid="eai-quant">
          {q ? (
            <>
              <DataTable
                caption="Quantisation comparison"
                columns={[{ key: 'm', label: 'Metric' }, { key: 'a', label: 'FP32', align: 'num' }, { key: 'b', label: 'INT8', align: 'num' }]}
                rowKey={(r) => r.m}
                rows={['auroc', 'precision', 'recall', 'f1', 'false_positive_rate'].map((k) => ({
                  m: k === 'false_positive_rate' ? 'False-positive rate' : k === 'auroc' ? 'AUROC' : k === 'f1' ? 'F1' : k[0].toUpperCase() + k.slice(1),
                  a: f(q[`${k}_fp32`], 3),
                  b: f(q[`${k}_int8`], 3),
                }))}
              />
              <Facts label="Quantisation agreement" rows={[['Windows compared', int(q.windows)], ['Decision agreement', f(q.decision_agreement, 3)], ['Rank correlation (Spearman)', f(q.spearman_rank_correlation, 3)], ['Mean absolute score difference', f(q.mean_abs_norm_score_diff, 3)]]} />
            </>
          ) : <Empty>No quantisation comparison for this split.</Empty>}
        </Card>
        <Card title={<>Nuisance conditions <TermHelp term="false_positive_rate" /></>} sub="Neural INT8. Rejected windows are abstentions, not healthy results." testid="eai-nuisance">
          {Object.keys(nuis).length ? (
            <DataTable
              caption="Nuisance results"
              columns={[{ key: 'k', label: 'Condition' }, { key: 's', label: 'Sessions with an alarm', align: 'num' }, { key: 'w', label: 'Windows', align: 'num' }, { key: 'a', label: 'Abstained', align: 'num' }, { key: 'r', label: 'Alarm rate when scored', align: 'num' }]}
              rowKey={(r) => r.k}
              rows={Object.keys(nuis).map((k) => ({ k: k.replaceAll('_', ' '), s: `${nuis[k].alarm_sessions} of ${nuis[k].sessions}`, w: int(nw[k]?.nuisance_windows ?? nuis[k].windows), a: int(nw[k]?.abstained), r: num(nw[k]?.window_alarm_rate_among_scored) ? f(nw[k].window_alarm_rate_among_scored, 2) : 'not scored' }))}
            />
          ) : <Empty>No nuisance results for this split.</Empty>}
          {neural?.sessions && <p className="eai-fine">Healthy sessions with a false alarm: {neural.sessions.healthy_false_alarm_sessions} of {neural.sessions.healthy_sessions}.</p>}
          {Object.keys(silent).length > 0 && (
            <p className="eai-fine" data-testid="eai-silent">
              Faults with no acoustic signature in the simulator ({Object.entries(silent).map(([k, v]) => `${k.replaceAll('_', ' ')}: alarm rate ${f(v.alarm_rate, 3)} over ${int(v.windows)} windows`).join('; ')}). An acoustic model is not expected to detect these.
            </p>
          )}
        </Card>
      </div>
    </>
  );

  return (
    <div className="eai-eval" data-testid="eai-evaluation">
      <div className="eai-eval-bar">
        {showPicker && <ModelPicker value={version} onChange={setVersion} label="Model to evaluate" />}
        {keys.length > 0 && (
          <label className="eai-split">Test split
            <select className="tq-input" value={split || ''} onChange={(e) => setSplit(e.target.value)} data-testid="eai-split">
              {keys.map((k) => <option key={k} value={k}>{k}{splits[k].origin ? ` (${splits[k].origin})` : ''}</option>)}
            </select>
          </label>
        )}
      </div>
      {loading && !data && <Empty loading>Loading the evaluation…</Empty>}
      {error && <AlertPanel tone="warn" title="The evaluation could not be loaded" role="note">{String(error.message || error)}</AlertPanel>}
      {data && !data.available && <AlertPanel tone="warn" title="No evaluation available for this model" role="note" testid="eai-eval-unavailable">{data.reason || 'No evaluation record was found.'}</AlertPanel>}
      {sp && (
        <WorkspaceSection
          stepLabel="Frozen Benchmarks"
          title="Neural INT8 versus baseline methods"
          helpTerm="auroc"
          summary="Compares every evaluated method honestly on frozen synthetic splits — never real-motor accuracy."
          compact
        >
          <AlertPanel tone="warn" icon={AlertTriangle} title={`${String(origin || '').toUpperCase()} data, host model: not accuracy on the real motor`} role="note" testid="eai-eval-origin">
            <OriginBadge origin={origin} /> These results come from {origin === 'simulation' ? 'the software simulator' : 'generated synthetic acoustic sessions'} scored against the generator&apos;s own labels. No physical recording was used, so they say nothing about how well the model works on the real motor.
            {' '}Split <strong>{split}</strong>: {int(sp.sessions)} sessions, {int(sp.windows)} windows{o ? ` (${int(o.n_fault)} fault windows, ${int(o.n_healthy)} healthy windows)` : ''}.
          </AlertPanel>
          <Card title={<>Method comparison <TermHelp term="auroc" /> <TermHelp term="false_positive_rate" /></>} sub="All methods as returned. The neural INT8 row is highlighted, not ranked." testid="eai-methods">
            <DataTable
              caption="Method comparison"
              testid="eai-method-table"
              rowKey={(r) => r.name}
              rowClass={(r) => (r.name === NEURAL ? 'eai-row-neural' : undefined)}
              columns={[
                { key: 'name', label: 'Method', render: (r) => <span className="eai-mname"><strong>{methodName(r.name)}</strong><small>{methodNote(r.name)}</small></span>, sort: (r) => methodName(r.name) },
                { key: 'auroc', label: 'AUROC', align: 'num', render: (r) => f(r.auroc, 3), sort: (r) => r.auroc },
                { key: 'precision', label: 'Precision', align: 'num', render: (r) => f(r.precision, 3), sort: (r) => r.precision },
                { key: 'recall', label: 'Recall', align: 'num', render: (r) => f(r.recall, 3), sort: (r) => r.recall },
                { key: 'f1', label: 'F1', align: 'num', render: (r) => f(r.f1, 3), sort: (r) => r.f1 },
                { key: 'fpr', label: 'False-positive rate', align: 'num', render: (r) => f(r.fpr, 3), sort: (r) => r.fpr },
                { key: 'onset', label: 'Onsets detected', align: 'num', render: (r) => r.onset, sort: (r) => r.onsetRate },
                { key: 'delay', label: 'Median delay', align: 'num', render: (r) => (num(r.delay) ? `${f(r.delay, 2)} s` : '—'), sort: (r) => r.delay },
              ]}
              rows={tableRows}
            />
            <p className="eai-fine" data-testid="eai-better">
              {better.length ? `Higher AUROC than neural INT8 on this split: ${better.join(', ')}.` : 'No other method has a higher AUROC than neural INT8 on this split.'}
              {bestF1 ? ` Best F1 on this split: ${methodName(bestF1.name)} (${f(bestF1.f1, 3)}).` : ''}
              {' '}Vibration, current and temperature inputs are synthetic in these evaluations.
            </p>
          </Card>
          <div>
            <div className="eai-grid3">
              {cm && <ConfusionMatrix title="Confusion matrix, neural INT8" description="Windows. Rows: generator label. Columns: model decision." labels={['Fault present', 'No fault']} values={[[cm.tp, cm.fn], [cm.fp, cm.tn]]} digits={0} filename="edge-ai-confusion" />}
              <LineChart title="ROC curves" description="Neural INT8 is the heavy line" series={curves.roc} xDomain={[0, 1]} yDomain={[0, 1]} xLabel="false-positive rate" yLabel="true-positive rate" height={280} yFormat={(v) => v.toFixed(1)} xFormat={(v) => v.toFixed(1)} testid="eai-roc" />
              <LineChart title="Precision-recall curves" description="Neural INT8 is the heavy line" series={curves.pr} xDomain={[0, 1]} yDomain={[0, 1]} xLabel="recall" yLabel="precision" height={280} yFormat={(v) => v.toFixed(1)} xFormat={(v) => v.toFixed(1)} testid="eai-pr" />
            </div>
            <ChartGuide
              title="How to read ROC, Precision-Recall & Confusion Matrix"
              shows="Confusion matrix counts at the active threshold alongside threshold-independent ROC and Precision-Recall curves across methods."
              howToRead="Higher and farther left on ROC (and higher/farther right on PR) means better separation. Compare the heavy Neural INT8 line directly against simpler baselines."
              reading={o ? `Neural INT8 AUROC ${f(o.auroc, 3)} · Precision ${f(o.precision, 3)} · Recall ${f(o.recall, 3)} · False-positive rate ${f(o.false_positive_rate, 3)}.` : undefined}
              limitations="Evaluated on synthetic or simulation splits scored on the host; never physical motor accuracy."
            />
          </div>
          {breakdownContent}
        </WorkspaceSection>
      )}

      <AdvancedDisclosure
        title="Frozen specification & build provenance"
        summary={sp?.frozen_spec_sha256 ? `Spec ${String(sp.frozen_spec_sha256).slice(0, 16)} · compile-time & integrity checks` : 'Build provenance & integrity checks'}
        testId="eai-provenance-disclosure"
      >
        {sp && (
          <p className="eai-fine eai-hash">
            Frozen test specification <code>{String(sp.frozen_spec_sha256 || '')}</code> <Pill tone="info">frozen</Pill>
          </p>
        )}
        {buildInfo && (
          <Facts
            label="Firmware build provenance"
            rows={[
              ['Added static RAM (compile-time)', `+${int(buildInfo.added_static_ram_bytes)} B (${int(buildInfo.baseline?.static_ram_bytes)} B → ${int(buildInfo.edge_ai?.static_ram_bytes)} B)`],
              ['Added flash (compile-time)', `+${int(buildInfo.added_flash_bytes)} B (${int(buildInfo.baseline?.flash_bytes)} B → ${int(buildInfo.edge_ai?.flash_bytes)} B)`],
              ['Linker basis', buildInfo.note || 'compile-time linker figures'],
            ]}
          />
        )}
        {(modelMeta?.integrity_notes || []).length > 0 && (
          <div data-testid="eai-eval-integrity">
            <h4 className="eai-h4">Integrity notes</h4>
            <ul className="eai-lims">{modelMeta.integrity_notes.map((n) => <li key={n}>{n}</li>)}</ul>
          </div>
        )}
      </AdvancedDisclosure>

      <AdvancedDisclosure
        title="Host parity & resource diagnostics"
        summary="Python vs firmware C parity, host timing & unmeasured ESP32-S3 bench items"
        testId="eai-resource-card"
      >
        <Resources version={version} model={modelMeta} loading={modelLoading} />
      </AdvancedDisclosure>
    </div>
  );
}
