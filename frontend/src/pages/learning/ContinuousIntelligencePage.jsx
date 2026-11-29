// Page 7 — Continuous Intelligence. Evidence qualification, session-split datasets, bounded training jobs, model governance, drift.
// Every number comes from /continuous/state; nothing here is invented. Models are never activated automatically.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, Boxes, Brain, CheckCircle2, Database, FlaskConical, History, Layers, ListChecks, Loader2, RefreshCw, RotateCcw, ShieldCheck, Sparkles, XCircle,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import {
  AlertPanel, Card, DataTable, Disclosure, Empty, ErrorBox, PageHead, Pill, ProvBadge, StatGrid, StatTile, TabPanel, Tabs, canControl, fmt, title,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { BenchmarkChart, Heatmap } from '../../shared/viz/charts.jsx';
import '../../app/styles/learning.css';

const LEVELS = [['beginner', 'Beginner'], ['operator', 'Operator'], ['engineer', 'Engineer']];
const READY_TONE = { ACTIVE_MODEL: 'ok', READY_TO_TRAIN: 'info', CANDIDATES_ONLY: 'warn', INSUFFICIENT_EVIDENCE: 'off' };
const MODEL_TONE = { ACTIVE: 'ok', VALIDATED: 'info', SUPERSEDED: 'off', REJECTED: 'crit' };
const JOB_TONE = { COMPLETED: 'ok', RUNNING: 'info', QUEUED: 'info', FAILED: 'crit', CANCELLED: 'off', INSUFFICIENT_DATA: 'warn' };
const DRIFT_TONE = { STABLE: 'ok', MODERATE: 'warn', SIGNIFICANT: 'crit', UNAVAILABLE: 'off', INSUFFICIENT_LIVE_DATA: 'off' };
const TASKS = [['healthy_reference', 'Healthy reference'], ['anomaly_model', 'Anomaly model'], ['forecast_calibration', 'Forecast calibration'], ['fault_model', 'Fault model'], ['recommendation_outcomes', 'Recommendation outcomes']];
const MIN_GAP_MS = 2500;
const pct1 = (v) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? '—' : `${(Number(v) * 100).toFixed(1)} %`);
const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—');
const dlPdf = (out) => { const bin = atob(out.pdf_base64); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i += 1) u[i] = bin.charCodeAt(i); const url = URL.createObjectURL(new Blob([u], { type: 'application/pdf' })); const a = document.createElement('a'); a.href = url; a.download = out.filename; a.click(); URL.revokeObjectURL(url); };
const dl = (name, text, type) => { const u = URL.createObjectURL(new Blob([text], { type })); const a = document.createElement('a'); a.href = u; a.download = name; a.click(); URL.revokeObjectURL(u); };

export function ContinuousIntelligencePage({ mode = 'PHYSICAL', role = 'viewer', go, stale = false, banner = null, legacyNode = null, legacyLabel = 'Healthy reference' }) {
  const physical = mode === 'PHYSICAL';
  const ctl = canControl(role);
  const cp = useCopilot();
  const [level, setLevel] = useState(() => localStorage.getItem('torqva.p7.level') || 'operator');
  // Simulation keeps its established attestation view as the default tab (no change for existing simulation users); Physical leads with the new workspace.
  const [tab, setTab] = useState(!physical && legacyNode ? 'legacy' : 'overview');
  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [selModel, setSelModel] = useState(null);
  const [selSession, setSelSession] = useState(null);
  const [filter, setFilter] = useState('');
  const [notice, setNotice] = useState(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const load = useCallback(async () => {
    try { const s = await api.continuousState(mode); if (alive.current) { setState(s); setErr(null); } } catch (e) { if (alive.current) setErr(e); }
  }, [mode]);
  useEffect(() => { load(); }, [load]);

  const jobs = state?.jobs || [];
  const running = jobs.some((j) => j.status === 'RUNNING' || j.status === 'QUEUED');
  const lastLoad = useRef(0);
  useEffect(() => {
    const id = setInterval(() => { if (Date.now() - lastLoad.current > MIN_GAP_MS) { lastLoad.current = Date.now(); load(); } }, running ? 1000 : 8000);
    return () => clearInterval(id);
  }, [load, running]);

  const act = async (key, fn, okMsg) => {
    if (!ctl) return;
    setBusy(key); setNotice(null);
    try {
      const out = await fn();
      if (out?.status === 'INSUFFICIENT_EVIDENCE' || out?.status === 'INSUFFICIENT_DATA') setNotice({ tone: 'warn', text: out.message || out.error || 'Not enough qualified evidence.' });
      else if (out?.status === 'FAILED') setNotice({ tone: 'crit', text: out.error || 'The action failed.' });
      else if (okMsg) setNotice({ tone: 'ok', text: okMsg });
      await load();
    } catch (e) { if (alive.current) setErr(e); } finally { if (alive.current) setBusy(null); }
  };

  const ask = (kind, question) => (cp ? (s) => cp.ask({ selection: { ...s, kind, page: 'learning', label: s?.label || `${s?.row ?? ''} ${s?.column ?? ''}`.trim() } }, question) : undefined);
  const changeLevel = (l) => { setLevel(l); try { localStorage.setItem('torqva.p7.level', l); } catch { /* ignore */ } };

  const readiness = state?.readiness || { state: 'INSUFFICIENT_EVIDENCE', detail: 'Loading…' };
  const q = state?.qualification;
  const funnel = q?.funnel || [];
  const eligible = funnel.find((f) => f.stage.startsWith('Eligible'))?.count ?? 0;
  const need = state?.policy?.min_sessions ?? 4;
  const models = state?.models || [];
  const active = state?.active_model;
  const drift = state?.drift || {};
  const sel = models.find((m) => m.id === selModel) || null;
  const sessions = useMemo(() => (q?.sessions || []).filter((s) => !filter || s.session.toLowerCase().includes(filter.toLowerCase()) || s.class.toLowerCase().includes(filter.toLowerCase())), [q, filter]);

  const tabs = [
    { key: 'overview', label: 'Overview', icon: Brain },
    { key: 'evidence', label: 'Evidence', icon: ListChecks, count: q?.sessions?.length },
    { key: 'training', label: 'Datasets & training', icon: Database, count: jobs.length || undefined },
    { key: 'models', label: 'Models', icon: Boxes, count: models.length || undefined },
    { key: 'drift', label: 'Drift', icon: Activity },
    { key: 'history', label: 'Knowledge & history', icon: History },
    ...(legacyNode ? [{ key: 'legacy', label: legacyLabel, icon: Layers }] : []),
  ];

  const summary = physical
    ? (eligible >= need ? `${eligible} verified physical recordings qualify; a candidate model can be prepared and validated before anything is activated.`
      : `Physical learning is waiting for verified evidence: ${eligible} of ${need} qualifying recordings. Nothing is learned from unverified, test-generated or simulated recordings.`)
    : `Simulation research only: ${eligible} clean simulation recordings qualify. Results here say nothing about the physical motor.`;

  return (
    <>
      <PageHead
        title="Continuous Intelligence"
        sub="What the system has learned from qualified evidence, and whether a new model genuinely improves on the current one."
        right={(
          <div className="tq-p7-head-actions">
            <div className="tq-p7-seg" role="group" aria-label="Detail level">
              {LEVELS.map(([k, l]) => <button key={k} type="button" aria-pressed={level === k} onClick={() => changeLevel(k)} data-testid={`p7-level-${k}`}>{l}</button>)}
            </div>
            <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
            <button type="button" className="tq-btn" onClick={load} data-testid="p7-refresh"><RefreshCw size={14} /> Refresh</button>
            {cp && <AskCopilot selection={{ kind: 'page', page: 'learning', label: 'Continuous Intelligence overview', summary }} label="Ask Copilot" testid="p7-ask-page" />}
          </div>
        )}
      />
      <div className="tq-p7" data-testid="learning-page" data-mode={mode}>
        {banner}
        {err && !state && <ErrorBox title="Continuous Intelligence backend error" error={err} />}
        {stale && <AlertPanel tone="warn" title="Backend telemetry stalled">Showing the last captured learning state.</AlertPanel>}
        <AlertPanel tone={physical ? 'info' : 'sim'} icon={physical ? ShieldCheck : FlaskConical} title={physical ? 'Learning from verified physical evidence only' : 'Simulation research — never physical proof'}>
          {physical
            ? 'Recordings are qualified by provenance, quality and uniqueness. A model is only a candidate until it passes held-out validation and a champion comparison, and activating one never changes motor protection, firmware or manual control.'
            : 'Simulation learning is labelled research evidence. It cannot activate physical intelligence and is never reported as hardware validation.'}
        </AlertPanel>
        {notice && <AlertPanel tone={notice.tone} title={notice.tone === 'ok' ? 'Done' : 'Notice'} testid="p7-notice">{notice.text}</AlertPanel>}

        <StatGrid label="Continuous intelligence summary">
          <StatTile icon={Brain} tone={READY_TONE[readiness.state] || 'info'} label="Learning readiness" value={title(readiness.state)} sub={readiness.detail} testid="p7-tile-ready" />
          <StatTile icon={ListChecks} tone={eligible >= need ? 'ok' : 'off'} label="Qualifying recordings" value={`${eligible} / ${need}`} sub={physical ? 'verified physical, measured, steady, unique' : 'clean simulation, measured, steady, unique'} testid="p7-tile-eligible" />
          <StatTile icon={Boxes} tone={active ? 'ok' : 'off'} label="Active reference model" value={active ? active.id : 'None'} sub={active ? `validation false-alarm ${pct1(active.validation?.false_alarm?.rate)}` : `${models.length} candidate${models.length === 1 ? '' : 's'} in registry`} testid="p7-tile-active" />
          <StatTile icon={Activity} tone={DRIFT_TONE[drift.status] || 'off'} label="Drift" value={title(drift.status || 'UNAVAILABLE')} sub={drift.psi != null ? `PSI ${drift.psi}` : (drift.reason || '—')} testid="p7-tile-drift" />
        </StatGrid>

        <Tabs tabs={tabs} value={tab} onChange={setTab} label="Continuous intelligence sections" idBase="p7" />

        <TabPanel tab={tab} idBase="p7">
          {tab === 'overview' && (
            <div className="tq-p7-grid2">
              <div className="tq-p7-col">
              <Card title="What has been learned" icon={Brain} testid="p7-summary">
                <p className="tq-p7-what" data-testid="p7-what">{summary}</p>
                {level !== 'engineer' && <p className="tq-muted">A recording becomes learning evidence only if it is verified, fully measured, steady, driven and not a duplicate. A model trained on it is validated on whole recordings it never saw, compared with the current model, and only then can an operator activate it.</p>}
                {level === 'engineer' && <p className="tq-muted">Splits are session-level (train / calibration / validation / holdout). Bin edges, medians and MAD are fitted on train only; the alarm threshold is calibrated on calibration only; validation gates the candidate; holdout is evaluated once for champion vs challenger. Policy {state?.policy?.version}.</p>}
                <ul className="tq-p7-limits" data-testid="p7-limits">{(state?.limitations || []).map((l) => <li key={l}>{l}</li>)}</ul>
              </Card>
              <Card title="Supported model families" icon={Layers} testid="p7-families">
                <ul className="tq-p7-fam">{(state?.families || []).map((f) => (
                  <li key={f.family}><span><strong>{title(f.family)}</strong><small>{f.supported ? f.description : f.reason}</small>{f.readiness && <small data-testid={`p7-ready-${f.family}`}>Evidence: {Object.entries(f.readiness).filter(([, v]) => typeof v === 'number').map(([k, v]) => `${title(k)} ${v}`).join(' · ')} — needs {f.readiness.needed}</small>}</span><Pill tone={f.supported ? 'ok' : 'off'}>{f.supported ? 'Supported' : 'Unavailable'}</Pill></li>))}</ul>
              </Card>
              </div>
              <div className="tq-p7-col">
              <Card title="Evidence qualification funnel" icon={ListChecks} testid="p7-funnel-card">
                <BenchmarkChart title="Recordings at each stage" digits={0} items={funnel.map((f) => ({ label: f.stage, value: f.count, kind: 'p7_stage', detail: f.detail }))} unit="" askCopilot={ask('p7_stage', 'Explain this stage of the evidence funnel.')}
                  onSelect={(i) => setSelSession({ kind: 'p7_stage', label: i.label, detail: i.detail })} />
                {selSession?.kind === 'p7_stage' && <p className="tq-p7-detail" data-testid="p7-stage-detail">{selSession.label}: {selSession.detail}</p>}
              </Card>
              <Card title="Recording classes" icon={Database} testid="p7-classes">
                <BenchmarkChart title="Recordings by provenance class" digits={0} items={Object.entries(q?.class_counts || {}).map(([k, v]) => ({ label: title(k), value: v }))} />
              </Card>
              </div>
            </div>
          )}

          {tab === 'evidence' && (
            <div className="tq-p7-stack">
              <Card title="Learning eligibility by task" icon={ListChecks} testid="p7-evidence-card"
                right={<input className="tq-input" placeholder="Filter sessions or class" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter sessions" data-testid="p7-filter" />}>
                {sessions.length === 0 ? <Empty>No recordings for this mode.</Empty> : (
                  <Heatmap title="Task eligibility (1 = eligible, 0 = not)" rows={sessions.slice(0, 14).map((s) => s.session.slice(0, 22))} columns={TASKS.map(([, l]) => l)}
                    values={sessions.slice(0, 14).map((s) => TASKS.map(([k]) => (s.tasks[k].eligible ? 1 : 0)))} domain={[0, 1]} unit="" digits={0} filename="torqva-p7-eligibility"
                    onSelect={(c) => { const s = sessions.find((x) => x.session.startsWith(c.row)); const t = TASKS.find(([, l]) => l === c.column); setSelSession({ kind: 'p7_heatmap_cell', label: `${c.row} · ${c.column}`, session: s?.session, task: t?.[0] }); }}
                    askCopilot={ask('p7_heatmap_cell', 'Why is this recording eligible or not eligible for this learning task?')} />)}
                {sessions.length > 14 && <p className="tq-muted">Showing the first 14 of {sessions.length} recordings in the matrix; the table below lists every one.</p>}
              </Card>
              {selSession?.session && (() => {
                const s = (q?.sessions || []).find((x) => x.session === selSession.session);
                const t = s?.tasks?.[selSession.task || 'healthy_reference'];
                return s ? (
                  <Card title={`Why: ${s.session}`} icon={CheckCircle2} testid="p7-why">
                    <p><Pill tone={t.eligible ? 'ok' : 'warn'}>{t.eligible ? 'Eligible' : 'Not eligible'}</Pill> <span className="tq-muted">{title(selSession.task || 'healthy_reference')} · class {title(s.class)} · scope {t.scope}</span></p>
                    <ul className="tq-p7-limits">{t.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
                    {cp && <AskCopilot selection={{ kind: 'p7_session', label: s.session, session: s.session }} label="Why was this rejected?" testid="p7-ask-session" />}
                  </Card>) : null;
              })()}
              <Card title="Recordings" icon={Database} testid="p7-sessions">
                <DataTable caption="Recordings and qualification" rowKey={(r) => r.session} empty="No recordings." maxRows={40} columns={[
                  { key: 'session', label: 'Session', render: (r) => <button type="button" className="tq-linkbtn" onClick={() => setSelSession({ kind: 'p7_session', label: r.session, session: r.session, task: 'healthy_reference' })}>{r.session}</button> },
                  { key: 'class', label: 'Class', render: (r) => <Pill tone={r.class === 'VERIFIED_PHYSICAL' || r.class === 'SIMULATION' ? 'ok' : 'off'}>{title(r.class)}</Pill> },
                  { key: 'duration_s', label: 'Duration', render: (r) => `${fmt(r.duration_s, 0)} s` },
                  { key: 'valid', label: 'Measured', render: (r) => pct1(r.quality.valid_fraction) },
                  { key: 'cv', label: 'Speed CV', render: (r) => (r.quality.rpm_cv_pct == null ? '—' : `${r.quality.rpm_cv_pct} %`) },
                  { key: 'dup', label: 'Duplicate', render: (r) => (r.duplicate_of ? `of ${r.duplicate_of}` : '—') },
                  { key: 'ok', label: 'Reference learning', render: (r) => <Pill tone={r.tasks.healthy_reference.eligible ? 'ok' : 'off'}>{r.tasks.healthy_reference.eligible ? 'Eligible' : 'No'}</Pill> },
                ]} />
              </Card>
              <Card title="Recovery handovers from Page 6" icon={Layers} testid="p7-handovers">
                {(q?.handovers || []).length === 0 ? <Empty>No recovery handovers yet. Page 6 produces them after an intervention is verified.</Empty> : (
                  <DataTable caption="Recovery handovers" rowKey={(r) => r.recovery_id} columns={[
                    { key: 'recovery_id', label: 'Recovery' }, { key: 'verdict', label: 'Verdict', render: (r) => title(r.verdict) },
                    { key: 'phys', label: 'Physical training', render: (r) => (r.p7.eligible_for_physical_model_training ? 'eligible' : 'not eligible') },
                    { key: 'why', label: 'Reason', render: (r) => r.reasons[0] }]} rows={q.handovers} />)}
              </Card>
            </div>
          )}

          {tab === 'training' && (
            <div className="tq-p7-stack">
              <Card title="Build a dataset and train a candidate" icon={Database} testid="p7-train-card">
                <p className="tq-muted">A dataset needs at least {need} qualifying recordings so that train, calibration, validation and holdout each hold a whole recording. Training runs as one bounded, cancellable job and never activates a model.</p>
                <div className="tq-p7-actions">
                  <button type="button" className="tq-btn" disabled={!ctl || busy === 'ds'} onClick={() => act('ds', () => api.continuousDataset(mode, { task: 'healthy_reference' }), 'Dataset built from qualified recordings.')} data-testid="p7-build-dataset">
                    {busy === 'ds' ? <Loader2 size={14} className="tq-spin" /> : <Database size={14} />} Build dataset</button>
                  <button type="button" className="tq-btn tq-primary" disabled={!ctl || busy === 'train' || running} onClick={() => act('train', () => api.continuousTrain(mode, {}), 'Training job queued.')} data-testid="p7-train">
                    {busy === 'train' ? <Loader2 size={14} className="tq-spin" /> : <Sparkles size={14} />} Train candidate</button>
                  {!ctl && <span className="tq-muted">Operator role required.</span>}
                </div>
              </Card>
              <Card title="Datasets" icon={Database} testid="p7-datasets">
                {(state?.datasets || []).length === 0 ? <Empty>No dataset yet. {eligible < need ? `Only ${eligible} of ${need} qualifying recordings exist.` : 'Build one above.'}</Empty> : (
                  <DataTable caption="Datasets" rowKey={(r) => r.id} rows={state.datasets} columns={[
                    { key: 'id', label: 'Dataset' }, { key: 'scope', label: 'Scope', render: (r) => title(r.scope) },
                    { key: 'sessions', label: 'Recordings', render: (r) => r.sessions.length },
                    { key: 'split', label: 'Train / cal / val / holdout', render: (r) => ['train', 'calibration', 'validation', 'holdout'].map((k) => Object.values(r.split_manifest).filter((v) => v === k).length).join(' / ') },
                    { key: 'fp', label: 'Fingerprint', render: (r) => r.content_fingerprint.slice(0, 10) }]} />)}
                {level === 'engineer' && state?.datasets?.[0] && <Disclosure summary="Latest split manifest"><pre className="tq-p7-pre">{JSON.stringify(state.datasets[0].split_manifest, null, 1)}</pre></Disclosure>}
              </Card>
              <Card title="Training jobs" icon={Loader2} testid="p7-jobs">
                {jobs.length === 0 ? <Empty>No training job has run.</Empty> : (
                  <ul className="tq-p7-jobs">{jobs.slice(0, 8).map((j) => (
                    <li key={j.id} data-testid={`p7-job-${j.id}`}>
                      <div className="tq-p7-job-head"><strong>{j.id}</strong><Pill tone={JOB_TONE[j.status] || 'info'}>{title(j.status)}</Pill><span className="tq-muted">{j.phase} · {when(j.created_at)}</span>
                        {(j.status === 'RUNNING' || j.status === 'QUEUED') && ctl && <button type="button" className="tq-btn tq-btn-sm" onClick={() => act(`c-${j.id}`, () => api.continuousCancel(mode, j.id), 'Cancellation requested.')} data-testid="p7-cancel">Cancel</button>}</div>
                      <div className="tq-p7-bar" role="progressbar" aria-valuenow={Math.round(j.progress * 100)} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${Math.round(j.progress * 100)}%` }} /></div>
                      {j.error && <p className="tq-muted">{j.error}</p>}
                      {j.model_id && <p className="tq-muted">Result: {j.model_id} ({title(j.result_state || '')})</p>}
                    </li>))}</ul>)}
              </Card>
            </div>
          )}

          {tab === 'models' && (
            <div className="tq-p7-grid2">
              <Card title="Model registry" icon={Boxes} testid="p7-models-card"
                right={ctl && active ? <button type="button" className="tq-btn tq-btn-sm" disabled={busy === 'rb'} onClick={() => act('rb', () => api.continuousRollback(mode, { reason: 'operator rollback' }), 'Rolled back to the previous version.')} data-testid="p7-rollback"><RotateCcw size={13} /> Roll back</button> : null}>
                {models.length === 0 ? <Empty>No model exists. Candidates appear here after a training job completes.</Empty> : (
                  <ul className="tq-p7-models">{models.map((m) => (
                    <li key={m.id}><button type="button" className={`tq-p7-model ${selModel === m.id ? 'is-selected' : ''}`} onClick={() => setSelModel(m.id)} data-testid={`p7-model-${m.id}`}>
                      <span><strong>{m.id}</strong><small>v{m.version} · {title(m.family)} · {when(m.created_at)}</small></span><Pill tone={MODEL_TONE[m.state] || 'info'}>{title(m.state)}</Pill></button></li>))}</ul>)}
              </Card>
              <Card title={sel ? `${sel.id} — validation and comparison` : 'Select a model'} icon={ShieldCheck} testid="p7-model-detail">
                {!sel ? <Empty>Select a model to see its validation, champion comparison and actions.</Empty> : (
                  <>
                    <ul className="tq-p7-crit">{sel.validation.criteria.map((c) => <li key={c.id}>{c.passed ? <CheckCircle2 size={14} className="ok" /> : <XCircle size={14} className="bad" />}<span><strong>{c.id} {c.name}</strong><small>{c.detail}</small></span></li>)}</ul>
                    <p className="tq-muted" data-testid="p7-recall-unavail">Detection recall: {sel.validation.detection_recall.status} — {sel.validation.detection_recall.reason}</p>
                    {sel.holdout ? (
                      <div className="tq-p7-cmp" data-testid="p7-compare">
                        <p><Pill tone={sel.holdout.verdict === 'CHAMPION_RETAINED' || sel.holdout.verdict === 'NOT_ELIGIBLE' || sel.holdout.verdict === 'INSUFFICIENT_EVIDENCE' ? 'warn' : 'ok'}>{title(sel.holdout.verdict)}</Pill> {sel.holdout.reason}</p>
                        <BenchmarkChart title="Holdout false-alarm rate (lower is better)" unit="" items={[{ label: `Challenger ${sel.id}`, value: sel.holdout.challenger.false_alarm.rate }, ...(sel.holdout.champion ? [{ label: `Champion ${sel.holdout.champion.model}`, value: sel.holdout.champion.false_alarm.rate }] : [])]} />
                        <ul className="tq-p7-crit">{sel.holdout.checks.map((c) => <li key={c.id}>{c.passed ? <CheckCircle2 size={14} className="ok" /> : <XCircle size={14} className="bad" />}<span><strong>{c.id} {c.name}</strong><small>{c.detail}</small></span></li>)}</ul>
                        <p className="tq-muted">Holdout: {sel.holdout.holdout_sessions} recording(s), {sel.holdout.holdout_rows} rows. Evaluated once. Agreement between models is not ground truth.</p>
                      </div>) : <p className="tq-muted">No champion comparison yet. It uses the holdout recordings, once.</p>}
                    <div className="tq-p7-actions">
                      <button type="button" className="tq-btn" disabled={!ctl || busy === 'cmp' || !!sel.holdout} onClick={() => act('cmp', () => api.continuousCompare(mode, sel.id), 'Champion comparison complete.')} data-testid="p7-compare-btn">Compare with champion</button>
                      <button type="button" className="tq-btn" disabled={!ctl || busy === 'sh'} onClick={() => act('sh', () => api.continuousShadow(mode, sel.id), 'Passive shadow evaluation recorded.')} data-testid="p7-shadow-btn">Shadow evaluate</button>
                      <button type="button" className="tq-btn tq-primary" disabled={!ctl || busy === 'act' || sel.state === 'ACTIVE' || sel.state === 'REJECTED' || !sel.holdout || !['CHALLENGER_BETTER', 'ELIGIBLE_NO_CHAMPION'].includes(sel.holdout.verdict)} onClick={() => act('act', () => api.continuousActivate(mode, sel.id, { reason: 'operator activation' }), 'Model activated.')} data-testid="p7-activate-btn">Activate</button>
                      <button type="button" className="tq-btn" disabled={!ctl || busy === 'rej' || sel.state === 'ACTIVE'} onClick={() => act('rej', () => api.continuousReject(mode, sel.id, { reason: 'operator rejected' }), 'Model rejected.')} data-testid="p7-reject-btn">Reject</button>
                      {cp && <AskCopilot selection={{ kind: 'p7_model', label: sel.id, id: sel.id }} label="Compare champion and challenger" testid="p7-ask-model" />}
                    </div>
                    {!ctl && <p className="tq-muted">Operator role required to compare, activate or reject.</p>}
                    <Disclosure summary="Limitations of this model"><ul className="tq-p7-limits">{sel.limitations.map((l) => <li key={l}>{l}</li>)}</ul></Disclosure>
                    {level === 'engineer' && <p className="tq-muted" data-testid="p7-artifact">Artifact {sel.artifact.digest?.slice(0, 16)} · threshold z {sel.artifact.threshold_z?.toFixed?.(2)} · dataset {sel.dataset_id} ({sel.dataset_fingerprint?.slice(0, 10)})</p>}
                  </>)}
              </Card>
              <Card title="Operating-condition coverage of the selected or active model" icon={Layers} testid="p7-coverage">
                {(sel || active)?.artifact?.bin_rows ? (
                  <BenchmarkChart title="Training rows per speed bin" digits={0} items={Object.entries((sel || active).artifact.bin_rows).map(([b, n]) => ({ label: `${Number(b) * ((sel || active).artifact.bin_rpm || 250)}–${(Number(b) + 1) * ((sel || active).artifact.bin_rpm || 250)} rpm`, value: n }))} />
                ) : <Empty>No model selected.</Empty>}
              </Card>
              <Card title="Shadow evaluations" icon={Activity} testid="p7-shadow">
                {(state?.shadow || []).length === 0 ? <Empty>No shadow evaluation yet. It scores the same live data with a candidate and the active model, passively.</Empty> : (
                  <DataTable caption="Shadow evaluations" rowKey={(r) => r.id} rows={state.shadow} columns={[
                    { key: 'id', label: 'Run' }, { key: 'candidate', label: 'Candidate' }, { key: 'status', label: 'Status', render: (r) => title(r.status) },
                    { key: 'agreement', label: 'Agreement', render: (r) => pct1(r.agreement) }, { key: 'comparable_rows', label: 'Rows' }]} />)}
              </Card>
            </div>
          )}

          {tab === 'drift' && (
            <div className="tq-p7-grid2">
              <Card title="Data drift" icon={Activity} testid="p7-drift-card">
                <p><Pill tone={DRIFT_TONE[drift.status] || 'off'}>{title(drift.status || 'UNAVAILABLE')}</Pill> <span data-testid="p7-drift-status">{drift.reason || drift.suggestion}</span></p>
                {drift.psi != null && <p className="tq-p7-what">PSI {drift.psi} <small className="tq-muted">(moderate ≥ {drift.thresholds?.psi_moderate}, significant ≥ {drift.thresholds?.psi_significant})</small></p>}
                <p className="tq-muted">Method: {drift.method}. Drift is reported, never acted on: it does not change the active model or any reference.</p>
                {drift.suggestion && <p>{drift.suggestion}</p>}
              </Card>
              <Card title="Operating context" icon={Layers} testid="p7-context-card">
                {drift.operating_context ? (
                  <BenchmarkChart title="Driven rows by familiarity" digits={0} items={[{ label: 'Familiar speed bins', value: drift.operating_context.familiar_rows }, { label: 'Unfamiliar speed bins', value: drift.operating_context.unfamiliar_rows }]} />
                ) : <Empty>Needs an active model and live driven telemetry.</Empty>}
                <p className="tq-muted">A different speed or demand is a change of operating context, not degradation, so unfamiliar bins are counted apart from drift.</p>
              </Card>
              <Card title="Forecast calibration (Page 3)" icon={FlaskConical} testid="p7-calib">
                <p><Pill tone="off">{title(state?.forecast_calibration?.status || 'UNAVAILABLE')}</Pill> {state?.forecast_calibration?.reason}</p>
                <p className="tq-muted">{state?.forecast_calibration?.scope}</p>
              </Card>
            </div>
          )}

          {tab === 'history' && (
            <div className="tq-p7-grid2">
              <Card title="Learning and activation history" icon={History} testid="p7-history">
                {(state?.history || []).length === 0 ? <Empty>No learning events yet.</Empty> : (
                  <ul className="tq-p7-hist">{state.history.slice(0, 40).map((h, i) => <li key={`${h.at}-${i}`}><strong>{title(h.event)}</strong><span>{h.by}</span><small>{when(h.at)}</small></li>)}</ul>)}
              </Card>
              <Card title="Qualified knowledge" icon={Brain} testid="p7-knowledge">
                <p className="tq-muted">Only validated model reports and qualified, non-duplicate recovery outcomes can become retrievable knowledge. Operator notes and model text cannot. This is retrieval material, not training.</p>
                {(state?.knowledge || []).length === 0 ? <Empty>No qualified knowledge published.</Empty> : <ul className="tq-p7-hist">{state.knowledge.map((k) => <li key={k.id} data-testid={`p7-kb-${k.id}`}><strong>{k.title}</strong><span>{k.status === 'REVOKED' ? 'REVOKED' : `${k.reliability} · v${k.version || 1}`}</span><small>{k.summary}{ctl && k.status !== 'REVOKED' ? <> · <button type="button" className="tq-linkbtn" onClick={() => act(`kr-${k.id}`, () => api.continuousKnowledgeRevoke(mode, k.id, { reason: 'operator revoked' }), 'Knowledge entry revoked; it is no longer retrievable.')} data-testid={`p7-kb-revoke-${k.id}`}>Revoke</button></> : null}</small></li>)}</ul>}
                {ctl && models[0] && <button type="button" className="tq-btn" disabled={busy === 'kb'} onClick={() => act('kb', () => api.continuousKnowledge(mode, { kind: 'model_validation', ref: (sel || models[0]).id }), 'Validation report published as knowledge.')} data-testid="p7-publish-kb">Publish {(sel || models[0]).id} validation report</button>}
              </Card>
            </div>
          )}

          {tab === 'legacy' && legacyNode}
        </TabPanel>
        {state && <p className="tq-muted tq-p7-foot">Policy {state.policy?.version} · engine {state.engine} · generated {when(state.generated_at)} · <button type="button" className="tq-linkbtn" onClick={() => dl(`torqva-p7-${mode.toLowerCase()}.json`, JSON.stringify(state, null, 2), 'application/json')} data-testid="p7-export">export state JSON</button> · <button type="button" className="tq-linkbtn" onClick={async () => { try { dlPdf(await api.continuousReport(mode, 'pdf')); } catch (e) { setErr(e); } }} data-testid="p7-export-pdf">report PDF</button></p>}
      </div>
    </>
  );
}
