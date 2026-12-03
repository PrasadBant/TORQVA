// Edge AI, Model: INT8 identity, architecture, provenance, lifecycle, data readiness, plus collapsible Training curve and 23-row normalizer feature schema.
import React, { useMemo } from 'react';
import { CheckCircle2, CircleDashed } from 'lucide-react';
import { AlertPanel, Card, DataTable, Empty, Pill } from '../../components/components.jsx';
import { api } from '../../shared/api.js';
import { AdvancedDisclosure, ChartGuide, TermHelp, WorkspaceSection } from '../../shared/IntelligenceWorkspace.jsx';
import { LineChart } from './charts.jsx';
import { useLoad } from './hooks.js';
import { Facts, OriginBadge } from './parts.jsx';
import { FEATURE_NAMES, LIFECYCLE_LABEL, MODELS, bytes, f, int, ms, num, stageOf } from './vocab.js';

export function ModelPicker({ value, onChange, label = 'Model' }) {
  return (
    <div className="eai-picker" role="group" aria-label={label}>
      {MODELS.map((m) => (
        <button key={m.version} type="button" aria-pressed={value === m.version} onClick={() => onChange(m.version)} data-testid={`eai-pick-${m.version}`}>
          <strong>{m.version}</strong><span>{m.name}</span>
        </button>
      ))}
    </div>
  );
}

/** Six lifecycle stages, rendered as given. "Physically deployed" can only show as reached when the API says so for this version. */
export function Lifecycle({ lifecycle = [], version, deployedVersions = [] }) {
  return (
    <ol className="eai-life" aria-label="Model lifecycle" data-testid="eai-lifecycle">
      {lifecycle.map((s) => {
        const reached = s.stage === 'physically_deployed' ? !!s.reached && deployedVersions.includes(version) : !!s.reached;
        const I = reached ? CheckCircle2 : CircleDashed;
        return (
          <li key={s.stage} className={reached ? 'is-reached' : 'is-open'} data-stage={s.stage} data-reached={reached ? 'true' : 'false'}>
            <span className="eai-life-mark" aria-hidden="true"><I size={16} /></span>
            <span className="eai-life-text"><strong>{LIFECYCLE_LABEL[s.stage] || s.stage}</strong><em>{reached ? 'Reached' : 'Not reached'}</em><small>{s.note}</small></span>
          </li>
        );
      })}
    </ol>
  );
}

function DataReadiness() {
  const { data, error, loading } = useLoad(() => api.edgeDatasets(), []);
  if (loading) return <Empty loading>Loading the data audit…</Empty>;
  if (error || !data?.available) return <Empty>The data audit is not available.</Empty>;
  const a = data.audit || {};
  return (
    <div className="eai-dr" data-testid="eai-data-readiness">
      <Facts label="Recorded sessions audit" rows={[
        ['Recorded sessions', `${int(a.sessions)} (${int(a.physical)} physical, ${int(a.simulation)} simulation)`],
        ['With raw audio', int(a.with_raw_audio)],
        ['Physical sessions with 1 Hz acoustic summaries', int(a.acoustic_summary_physical)],
        ['Simulation sessions with acoustic summaries', int(a.acoustic_summary_simulation)],
        ['Suitable for acoustic training', a.suitable_for_acoustic_training ? 'Yes' : 'No'],
      ]} />
      <ul className="eai-lims">{(a.notes || []).map((n) => <li key={n}>{n}</li>)}</ul>
      <h4 className="eai-h4">Needed before physical training or validation</h4>
      <p className="eai-fine">{data.future_physical_collection?.raw_capture}</p>
      <ul className="eai-lims">{(data.future_physical_collection?.records || []).map((r) => <li key={r}>Record: {r}</li>)}</ul>
    </div>
  );
}

export function ModelTab({
  version,
  setVersion,
  models,
  model: modelProp,
  modelError: modelErrorProp = null,
  modelLoading: modelLoadingProp = false,
  showPicker = true,
}) {
  const managed = modelProp !== undefined;
  const fallback = useLoad(!managed && version ? () => api.edgeModel(version) : null, [managed, version]);
  const m = managed ? modelProp : fallback.data;
  const error = managed ? modelErrorProp : fallback.error;
  const loading = managed ? modelLoadingProp : fallback.loading;

  const summary = (models?.models || []).find((x) => x.version === version);
  const meta = MODELS.find((x) => x.version === version);
  const deployed = models?.physically_deployed_versions || [];
  const curve = useMemo(() => {
    const c = m?.training_curve || [];
    return [
      { id: 'train', label: 'Training loss', color: 'var(--tq-chart-1)', points: c.map((r) => [r.epoch, r.train_loss]) },
      { id: 'val', label: 'Validation loss', color: 'var(--tq-chart-2)', points: c.map((r) => [r.epoch, r.val_loss]) },
    ];
  }, [m]);
  const rows = useMemo(() => {
    const n = m?.normalizer;
    return FEATURE_NAMES.map((name, i) => ({ name, mean: n?.mean?.[i], std: n?.std?.[i], i }));
  }, [m]);
  const a = m?.architecture || summary?.architecture;
  const ops = a?.operators || [];
  const embedded = ops.length > 0 && ops.every((o) => o === 'Gemm' || o === 'Relu');
  const inFirmware = !!(m?.status || summary?.status)?.firmware_integrated;
  const st = m?.status || summary?.status || {};
  const ht = m?.host_timing_ms_per_window;

  const archCard = m && (
    <Card title={<>Identity and architecture <TermHelp term="int8_quantization" /></>} testid="eai-arch" right={<OriginBadge origin={m.dataset?.provenance?.origin || summary?.dataset_origin} />}>
      <Facts label="Model identity" rows={[
        ['Version', m.version], ['Stage', stageOf(m.stage)], ['Feature version', m.feature_version],
        ['Architecture', a?.type], ['Layer sizes', (a?.dims || []).join(' → ')], ['Parameters', int(a?.parameters)],
        ['FP32 size', bytes(a?.fp32_bytes)], ['INT8 artifact size', bytes(a?.int8_artifact_bytes)], ['ONNX file', bytes(m.onnx?.bytes)],
        ['Quantisation', 'INT8, weights stored as 8-bit integers'], ['Operators', ops.join(', ') || '—'],
      ]} />
      <p className="eai-compat" data-testid="eai-compat">
        <Pill tone={embedded ? 'ok' : 'warn'}>{embedded ? 'Embedded compatible' : 'Not embedded compatible'}</Pill>
        {embedded ? ' Only Gemm and ReLU operators, INT8.' : ' Uses operators outside Gemm and ReLU.'}{!inFirmware && ' This model is host only and is not built into the firmware.'}
      </p>
    </Card>
  );

  const lifecycleCard = m && (
    <Card title="Lifecycle" testid="eai-lifecycle-card">
      <Lifecycle lifecycle={m.summary?.lifecycle || summary?.lifecycle || []} version={version} deployedVersions={deployed} />
    </Card>
  );

  const provAndTrain = m && (
    <div className="eai-grid2">
      <Card title={<>Dataset provenance <TermHelp term="reference_calibration" /></>} testid="eai-prov">
        <Facts label="Dataset provenance" rows={[
          ['Origin', String(m.dataset?.provenance?.origin || '—').toUpperCase()], ['Trained on', st.trained_on], ['Generator', m.dataset?.provenance?.generator],
          ['Verified physical data', m.dataset?.provenance?.verified_physical ? 'Yes' : 'No'], ['Physically calibrated', st.physically_calibrated ? 'Yes' : 'No'],
          ['Training sessions', int(m.dataset?.manifest?.splits?.[m.dataset?.provenance?.split]?.sessions)],
        ]} />
        <p className="eai-fine">{m.dataset?.provenance?.note}</p>
        <p className="eai-fine"><strong>Validation:</strong> {String(st.validated || '').replaceAll('_', ' ') || 'not reported'}. No physical validation exists.</p>
      </Card>
      <Card title="Training" testid="eai-training">
        <Facts label="Training summary" rows={[
          ['Epochs run', int(m.training?.epochs_run)], ['Best validation loss', f(m.training?.best_val_loss, 4)], ['Training windows', int(m.training?.train_windows)],
          ['Validation windows', int(m.training?.val_windows)], ['Seed', m.training?.seed], ['Training time', num(m.training?.wall_seconds) ? `${f(m.training.wall_seconds, 1)} s (host)` : '—'],
          ...(ht ? [
            ['Host feature timing', ms(ht.feature_extraction)],
            ['Host INT8 timing', ms(ht.int8_inference)],
            ['Host FP32 timing', ms(ht.fp32_inference)],
          ] : []),
        ]} />
      </Card>
    </div>
  );

  return (
    <div className="eai-model" data-testid="eai-model">
      {showPicker && (
        <>
          <ModelPicker value={version} onChange={setVersion} />
          <p className="eai-fine" data-testid="eai-model-blurb">{meta?.blurb}</p>
        </>
      )}
      {loading && !m && <Empty loading>Loading model details…</Empty>}
      {error && <AlertPanel tone="warn" title="Model details could not be loaded" role="note">{String(error.message || error)}</AlertPanel>}
      {m && (
        <WorkspaceSection
          stepLabel="INT8 Model Summary"
          title="Architecture, lifecycle & synthetic provenance"
          helpTerm="int8_quantization"
          summary="Tracks model footprint, embedded operator compatibility, and whether physical deployment has occurred."
          compact
        >
          <div className="eai-grid2">
            {archCard}
            {lifecycleCard}
          </div>
          {provAndTrain}
          <AdvancedDisclosure
            title="Training curve"
            summary={m.training ? `Best val loss ${f(m.training.best_val_loss, 4)} across ${int(m.training.epochs_run)} epochs (healthy windows only)` : 'Loss per epoch, healthy windows only'}
            testId="eai-curve-disclosure"
          >
            <LineChart title="Training curve" description="Loss per epoch, healthy windows only" series={curve} xLabel="epoch" yLabel="loss" xFormat={(v) => `${Math.round(v)}`} yFormat={(v) => `${+v.toFixed(2)}`} height={270} testid="eai-curve" />
            <ChartGuide
              title="How to read the Training Curve"
              shows="Autoencoder reconstruction loss per epoch on healthy-only training and validation windows."
              howToRead="Training and validation curves should fall and plateau together without validation loss climbing back up."
              reading={m.training ? `Best validation loss ${f(m.training.best_val_loss, 4)} across ${int(m.training.epochs_run)} epochs (healthy windows only).` : undefined}
              limitations="Trained exclusively on synthetic healthy sessions; physical calibration requires recorded raw motor audio."
            />
          </AdvancedDisclosure>
          <AdvancedDisclosure
            title="Normalizer feature schema (23 model inputs)"
            summary="22 acoustic features plus normalised speed context"
            testId="eai-features"
          >
            <p className="eai-fine">The network takes 23 inputs: the 22 features below, normalised with the training mean and standard deviation, plus the normalised speed (RPM) as context.</p>
            <DataTable
              caption="Model input features"
              columns={[
                { key: 'name', label: 'Feature', render: (r) => <code>{r.name}</code> },
                { key: 'mean', label: 'Training mean', align: 'num', render: (r) => f(r.mean, 2) },
                { key: 'std', label: 'Training std', align: 'num', render: (r) => f(r.std, 2) },
              ]}
              rows={[...rows, { name: 'speed context (RPM, normalised)', mean: m.normalizer?.rpm_mean, std: m.normalizer?.rpm_std, i: 22 }]}
              rowKey={(r) => r.i}
            />
          </AdvancedDisclosure>
        </WorkspaceSection>
      )}
      <Card title={<>Data readiness <TermHelp term="reference_calibration" /></>} sub="What recorded data exists for training a physical model" testid="eai-readiness-data">
        <DataReadiness />
      </Card>
    </div>
  );
}
