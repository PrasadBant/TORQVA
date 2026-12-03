// Edge Neural AI: a read-only, advisory workspace (plus explicit, admin-gated bounded acoustic capture in Physical mode).
// Never commands the motor, deploys, trains, or activates a model.
import React, { useEffect, useMemo, useState } from 'react';
import { Activity, Cpu, FlaskConical, ShieldAlert } from 'lucide-react';
import { api } from '../../shared/api.js';
import { AlertPanel, PageHead, Tabs, TabPanel } from '../../components/components.jsx';
import { ConclusionBanner, RelatedPagesBar, useAnalysisContext } from '../../shared/IntelligenceWorkspace.jsx';
import { useLoad, usePoll } from './hooks.js';
import { BoundedCapturePanel, SourceBadge } from './parts.jsx';
import { OverviewTab } from './OverviewTab.jsx';
import { SignalTab } from './SignalTab.jsx';
import { AnomalyTab } from './AnomalyTab.jsx';
import { ModelPicker, ModelTab } from './ModelTab.jsx';
import { EvaluationTab } from './EvaluationTab.jsx';
import { ScenariosTab } from './ScenariosTab.jsx';
import { AcousticLive, LevelsPanel, PipelinePanel } from './AcousticLevels.jsx';
import { MODELS, f, int, num, qualityOf, sourceOf, stateOf } from './vocab.js';
import '../../app/styles/edge_ai.css';

const TABS = [
  { key: 'live', label: 'Live Acoustic Analysis', icon: Activity },
  { key: 'detection', label: 'Neural Detection', icon: ShieldAlert },
  { key: 'capture_model', label: 'Capture & Model', icon: Cpu },
  { key: 'evaluation', label: 'Scientific Evaluation', icon: FlaskConical },
];

export function EdgeAiPage({ mode = 'PHYSICAL', go, role: roleProp }) {
  const [tab, setTab] = useState('live');
  const [versionSel, setVersionSel] = useState({ mode, version: '' });
  const [modelState, setModelState] = useState({ mode, version: '', data: null, error: null, loading: false });
  const [detectedRole, setDetectedRole] = useState(roleProp || 'viewer');
  const [analysisCtx] = useAnalysisContext(mode);

  const ov = usePoll(() => api.edgeOverview(mode), { ms: 2000, deps: [mode] });
  const models = useLoad(() => api.edgeModels(), []);
  // Progressive availability: live acoustic measurements and the per-level status are polled independently of neural inference.
  const ac = usePoll(() => (typeof api.edgeAcoustic === 'function' ? api.edgeAcoustic(mode, 240) : Promise.resolve(null)), { ms: 2000, deps: [mode] });
  const acoustic = ac.data;
  const liveAcoustic = !!acoustic?.available;
  const reading = ov.data?.available ? ov.data.reading : null;

  useEffect(() => {
    if (roleProp !== undefined) {
      setDetectedRole(roleProp);
      return undefined;
    }
    if (typeof api.me !== 'function') return undefined;
    let alive = true;
    Promise.resolve()
      .then(() => api.me())
      .then((u) => {
        if (alive && u?.role) setDetectedRole(u.role);
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [roleProp]);

  // Reset selected version and clear stale model details whenever mode switches (PHYSICAL <-> SIMULATION).
  useEffect(() => {
    setVersionSel({ mode, version: '' });
    setModelState({ mode, version: '', data: null, error: null, loading: false });
  }, [mode]);

  const role = roleProp ?? detectedRole;
  const version = versionSel.mode === mode ? versionSel.version : '';
  const setVersion = (nextVersion) => setVersionSel({ mode, version: nextVersion });
  const activeVersion = version || (mode === 'SIMULATION' ? 'ea-sim-0.1.0' : (models.data?.device_model_version || 'ea-0.1.0'));

  // Fetch model details once per (mode, activeVersion) and pass down to Signal, Model, Evaluation, and Resources.
  useEffect(() => {
    if (!activeVersion || typeof api.edgeModel !== 'function') {
      setModelState({ mode, version: '', data: null, error: null, loading: false });
      return undefined;
    }
    let alive = true;
    setModelState((prev) => ({
      mode,
      version: activeVersion,
      data: prev.mode === mode && prev.version === activeVersion ? prev.data : null,
      error: null,
      loading: true,
    }));
    api.edgeModel(activeVersion)
      .then((data) => {
        if (alive) setModelState({ mode, version: activeVersion, data, error: null, loading: false });
      })
      .catch((error) => {
        if (alive) setModelState({ mode, version: activeVersion, data: null, error, loading: false });
      });
    return () => { alive = false; };
  }, [activeVersion, mode]);

  const currentModelData = modelState.mode === mode && modelState.version === activeVersion ? modelState.data : null;
  const currentModelError = modelState.mode === mode && modelState.version === activeVersion ? modelState.error : null;
  const currentModelLoading = modelState.mode === mode && modelState.version === activeVersion ? modelState.loading : true;
  const modelBlurb = MODELS.find((x) => x.version === activeVersion)?.blurb;

  const conclusion = useMemo(() => {
    const data = ov.data;
    const available = !!(data?.available && reading);
    const deployed = models.data?.physically_deployed_versions || [];
    const boundary = deployed.length > 0
      ? `Physical deployment reported for ${deployed.join(', ')}.`
      : 'No physical ESP32-S3 deployment yet; synthetic/host boundary only.';

    if (!available && liveAcoustic) {
      const levels = acoustic.levels || [];
      const reached = levels.filter((lv) => lv.status === 'AVAILABLE' || lv.status === 'PARTIAL').map((lv) => lv.id);
      const l = acoustic.latest || {};
      return {
        tone: 'info',
        headline: `Live acoustic monitoring active (${reached.join(', ') || 'L1'}); neural inference not reporting`,
        what: `Latest microphone reading ${f(l.dbfs, 1)} dBFS${l.clipping ? ' (clipped)' : ''}, dominant ${num(l.dominant_hz) ? `${Math.round(l.dominant_hz)} Hz` : '—'}. ${data?.reason ? `Neural: ${data.reason.replace(/[.\s]*$/, '')}.` : ''}`.trim(),
        why: 'Microphone measurements and classical features are usable now; a neural unfamiliarity score needs a validated model running on the device.',
        reliability: `Acoustic origin: ${acoustic.origin || 'unknown'}. ${boundary}`,
        next: 'See each level below for what is available and what is missing.',
      };
    }

    if (!available) {
      const src = sourceOf('unavailable');
      return {
        tone: 'warn',
        headline: 'Edge Neural AI inactive — no acoustic window reported',
        what: data?.reason
          ? `${data.reason.replace(/[.\s]*$/, '')}. No acoustic score is produced or estimated.`
          : 'Waiting for Edge Neural AI status from the backend.',
        why: 'Advisory acoustic unfamiliarity monitoring is paused; unavailable windows are never shown as healthy.',
        reliability: `Provenance: ${src.label}. ${boundary}`,
        next: mode === 'PHYSICAL'
          ? 'Connect firmware reporting Edge AI telemetry or switch to Simulation mode to inspect host scoring.'
          : 'Start a simulation run to score simulated acoustic windows on the host model.',
      };
    }

    const st = stateOf(reading.edge_anomaly_state, reading.edge_state_code);
    const src = sourceOf(reading.edge_execution_source || data.execution_source);
    const q = qualityOf(reading.edge_input_quality);
    const modelVer = reading.edge_model_version || '—';

    if (st.abstain) {
      return {
        tone: 'neutral',
        headline: `Edge AI abstaining (${st.label}) — no score claimed`,
        what: `${st.note} Input quality: ${q.label}.`,
        why: 'Safe abstention withholds anomaly claims when the motor is stopped or the acoustic window is unusable.',
        reliability: `Provenance: ${src.label} (${modelVer}). ${boundary}`,
        next: 'Inspect acoustic input quality or abstention gates in Neural Detection.',
        actionLabel: tab === 'detection' ? undefined : 'Inspect abstention gates',
        onAction: tab === 'detection' ? undefined : () => setTab('detection'),
      };
    }

    const scoreTxt = f(reading.edge_anomaly_score, 2);
    const elevated = st.key === 'ANOMALY' || st.key === 'SUSPECT';
    return {
      tone: st.tone,
      headline: elevated
        ? `Acoustic unfamiliarity ${st.label.toLowerCase()} (${scoreTxt}× vs 1.0 threshold)`
        : `Acoustic signature within healthy reference (${scoreTxt}×)`,
      what: `${st.note} Score ${scoreTxt} against the 1.0 healthy-reference threshold at ${int(reading.edge_rpm)} RPM.`,
      why: 'Advisory unfamiliarity score only — measures deviation from healthy sound and never names or locates a fault.',
      reliability: `Provenance: ${src.label} (${modelVer}). ${boundary}`,
      next: elevated
        ? 'Corroborate with vibration, current, and temperature in Diagnostic Workflow or Anomaly Detection.'
        : 'Review the score trend in Neural Detection or inspect INT8 benchmarks in Scientific Evaluation.',
      actionLabel: elevated ? 'Inspect anomaly trend' : 'View benchmarks',
      onAction: () => setTab(elevated ? 'detection' : 'evaluation'),
    };
  }, [ov.data, reading, models.data, mode, tab, acoustic, liveAcoustic]);

  return (
    <>
      <PageHead
        title="Edge Neural AI"
        sub="An acoustic anomaly model that measures how unfamiliar the sound is. Advisory only: it never names a fault and never commands the motor."
        right={<SourceBadge source={ov.data?.available ? (reading?.edge_execution_source || ov.data.execution_source) : 'unavailable'} />}
      />
      <div className="eai" data-testid="edge-ai-page" data-mode={mode}>
        <ConclusionBanner
          tone={conclusion.tone}
          headline={conclusion.headline}
          what={conclusion.what}
          why={conclusion.why}
          reliability={conclusion.reliability}
          next={conclusion.next}
          actionLabel={conclusion.actionLabel}
          onAction={conclusion.onAction}
          testId="eai-conclusion"
        />
        <Tabs tabs={TABS} value={tab} onChange={setTab} label="Edge Neural AI workspaces" idBase="eai" />
        <TabPanel tab={tab} idBase="eai">
          {tab === 'live' && (
            <div className="eai-stack" data-testid="eai-tab-live">
              <LevelsPanel acoustic={acoustic} err={ac.error} />
              {ac.error && !acoustic ? (
                <p className="eai-fine" data-testid="eai-levels-endpoint-missing">
                  The acoustic levels endpoint did not answer on this backend (it may need a restart to load it); the device summary below comes from /edge-ai/signal.
                </p>
              ) : <AcousticLive acoustic={acoustic} />}
              <OverviewTab ov={ov.data} err={ov.error} models={models.data} mode={mode} />
              <PipelinePanel acoustic={acoustic} />
              {/* Physical mode: the live acoustic section above supersedes the summary card, so it is only a fallback when /acoustic is unavailable */}
              {((ov.data?.available && reading && !(mode === 'PHYSICAL' && liveAcoustic)) || (mode === 'PHYSICAL' && !liveAcoustic)) && (
                <SignalTab
                  mode={mode}
                  reading={reading}
                  modelData={currentModelData}
                  modelLoading={currentModelLoading}
                  activeVersion={activeVersion}
                />
              )}
            </div>
          )}
          {tab === 'detection' && (
            <div className="eai-stack" data-testid="eai-tab-detection">
              {ov.data?.available && reading ? (
                <AnomalyTab mode={mode} reading={reading} go={go} />
              ) : (
                <AlertPanel tone="warn" title="No neural detection window available" role="note" testid="eai-detection-unavailable">
                  {(ov.data?.reason || 'No acoustic window is reported').replace(/[.\s]*$/, '')}. Unavailable windows are never drawn as healthy.
                </AlertPanel>
              )}
            </div>
          )}
          {tab === 'capture_model' && (
            <div className="eai-stack" data-testid="eai-tab-capture-model">
              <BoundedCapturePanel mode={mode} role={role} />
              <div className="eai-eval-bar">
                <ModelPicker value={activeVersion} onChange={setVersion} label="Model version" />
                {modelBlurb && <p className="eai-fine" data-testid="eai-model-blurb">{modelBlurb}</p>}
              </div>
              <ModelTab
                version={activeVersion}
                setVersion={setVersion}
                models={models.data}
                model={currentModelData}
                modelError={currentModelError}
                modelLoading={currentModelLoading}
                showPicker={false}
              />
            </div>
          )}
          {tab === 'evaluation' && (
            <div className="eai-stack" data-testid="eai-tab-evaluation">
              <EvaluationTab
                version={activeVersion}
                setVersion={setVersion}
                model={currentModelData}
                modelLoading={currentModelLoading}
                showPicker
              />
              <ScenariosTab />
            </div>
          )}
        </TabPanel>
        <RelatedPagesBar
          mode={mode}
          currentRoute="edgeai"
          go={go}
          summary={analysisCtx?.incidentId
            ? `Edge Neural AI is advisory acoustic evidence alongside active incident ${analysisCtx.incidentId}.`
            : 'Edge Neural AI is advisory acoustic evidence; corroborate with multi-sensor workflows and anomaly detection.'}
          links={[
            { route: 'workflow', label: 'Diagnostic Workflow', primary: true },
            { route: 'diagnostics', label: 'Anomaly Detection' },
          ]}
        />
      </div>
    </>
  );
}

export default EdgeAiPage;
