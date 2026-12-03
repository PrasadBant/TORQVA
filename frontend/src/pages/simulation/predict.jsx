// Predictions, simulation mode: compare up to three REDUCE_SPEED targets (Action A, B, C) against the CONTINUE_MONITORING and STOP
// references. Every number shown for a candidate is the backend predictor's output for exactly that target (POST /simulation/workbench/predict);
// changing a target marks its card pending until a prediction computed for the new value arrives. Selecting an action is a proposal for
// review on Interventions: nothing is sent from this page.
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { RefreshCw, CheckCircle2, LineChart, AlertTriangle } from 'lucide-react';
import { api } from '../../shared/api.js';
import { Card, Empty, Pill, ProvBadge, fmt, fmtRpm, title, pct } from '../../components/components.jsx';
import { ResponseChart } from '../../shared/lazyCharts.jsx';
import { PredictionChecks, StatusPill } from './c2c4.jsx';
import { usePlan } from './workbench.js';
import { CounterfactualLab } from './counterfactual.jsx';
import { TraceLink } from './trace.jsx';
import { FailurePredictionPage } from '../predictions/FailurePredictionPage.jsx';
import { AdvancedDisclosure, useAnalysisContext } from '../../shared/IntelligenceWorkspace.jsx';

const LABELS = ['A', 'B', 'C'];
const SIG = {
  housing: ['Housing temperature', '°C', 1],
  current: ['Current', 'A', 2],
  rpm: ['Speed', 'rpm', 0],
  vib_rms: ['Vibration RMS (simulator model)', 'g', 3],
};
const key = (ts) => ts.map((t) => Number(t)).join('|');
const finite = (v) => typeof v === 'number' && Number.isFinite(v);
// The backend reports targets to 0.1 rpm; requests and matching use the same resolution, so a typed 1400.04 is the 1400.0 that was predicted.
const tenth = (v) => Math.round(Number(v) * 10) / 10;

/** Target-RPM chooser for one candidate: suggested targets from the backend plus a validated custom value. */
export function TargetRPMSelector({ label, value, onChange, suggestions, envelope, currentRpm, disabled }) {
  const n = Number(value);
  const set = value !== '' && Number.isFinite(n);
  const inEnv = set && envelope && n >= envelope[0] && n < envelope[1];
  const red = set && finite(currentRpm) ? currentRpm - n : null;
  return (
    <div className="tq-tgt" data-testid={`target-${label}`}>
      <div className="tq-prof-quick" role="group" aria-label={`Suggested targets for action ${label}`}>
        {suggestions.map((sg) => <button key={sg.target_rpm} type="button" className="tq-qbtn" aria-pressed={n === sg.target_rpm} title={sg.why} disabled={disabled} onClick={() => onChange(String(sg.target_rpm))}>{fmtRpm(sg.target_rpm)}</button>)}
      </div>
      <label>Target rpm for action {label}<input type="number" step="any" min={envelope ? Math.ceil(envelope[0]) : 1} max={envelope ? envelope[1] : 3000} value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled} aria-invalid={set && !inEnv} placeholder="not compared" /></label>
      {set && (
        <p className="tq-small tq-num">
          {fmtRpm(currentRpm)} → <strong>{fmtRpm(n)}</strong> rpm{red !== null ? ` · ${red >= 0 ? '−' : '+'}${fmtRpm(Math.abs(red))} rpm${currentRpm > 0 ? ` (${pct(Math.abs(red) / currentRpm, 0)})` : ''}` : ''}
        </p>)}
      {set && !inEnv && envelope && <p className="tq-small tq-warn-text">Outside the Safety Supervisor's reduce envelope ({fmtRpm(envelope[0])}–{fmtRpm(envelope[1])} rpm, below the setpoint): it can be predicted but not executed.</p>}
    </div>
  );
}

const at = (p, s, i) => p?.mean?.[s]?.[i];
const band = (p, s, i) => (finite(p?.lo?.[s]?.[i]) && finite(p?.hi?.[s]?.[i]) ? [p.lo[s][i], p.hi[s][i]] : null);

/** Plain-language reading of one prediction, built only from the returned numbers. */
export function explainPrediction(p, cont, cur) {
  if (!p) return [];
  const out = [];
  if (p.action === 'REDUCE_SPEED') out.push(`Evaluates reducing the setpoint to ${fmtRpm(p.target_rpm)} rpm; speed is predicted at ${fmtRpm(at(p, 'rpm', 0))} rpm after 30 s.`);
  if (p.action === 'STOP') out.push(`Evaluates a coast stop; speed is predicted at ${fmtRpm(at(p, 'rpm', 0))} rpm after 30 s.`);
  if (p.action === 'CONTINUE_MONITORING') out.push('Reference: no change to the setpoint.');
  const h = at(p, 'housing', 2), hc = at(cont, 'housing', 2), b = band(p, 'housing', 2);
  if (finite(h)) out.push(`Housing at +120 s: ${fmt(h, 1)} °C${b ? ` (90 % interval ${fmt(b[0], 1)}–${fmt(b[1], 1)})` : ''}${finite(hc) && p.action !== 'CONTINUE_MONITORING' ? `, ${h <= hc ? `${fmt(hc - h, 1)} °C below` : `${fmt(h - hc, 1)} °C above`} continuing` : ''}; now ${fmt(cur?.housing, 1)} °C.`);
  const v = at(p, 'vib_rms', 2), vc = at(cont, 'vib_rms', 2);
  if (finite(v)) out.push(`Vibration at +120 s: ${fmt(v, 3)} g${finite(vc) && p.action !== 'CONTINUE_MONITORING' ? ` vs ${fmt(vc, 3)} g continuing` : ''}.`);
  if (finite(p.risk)) out.push(`Predicted risk of crossing a warning limit within 120 s: ${pct(p.risk, 0)}${cont && p.action !== 'CONTINUE_MONITORING' && finite(cont.risk) ? ` (continuing: ${pct(cont.risk, 0)})` : ''}.`);
  if (p.status !== 'supported') out.push(`The predictor marks this prediction ${title(p.status)}${p.status_reasons?.length ? ` (${p.status_reasons.map(title).join(', ')})` : ''}: it cannot drive a decision.`);
  return out;
}

function MiniResponse({ p, signal, cur, domain }) {
  const sigDef = SIG[signal] || SIG.housing;
  const data = useMemo(() => ([
    { h: 0, mean: cur?.[signal] ?? null },
    ...[30, 60, 120].map((h, i) => ({
      h,
      mean: at(p, signal, i) ?? null,
      band: band(p, signal, i),
    })),
  ]), [p, signal, cur]);
  const nowV = cur?.[signal];
  const endV = at(p, signal, 2);
  return (
    <div data-testid={`mini-resp-${signal}`}>
      <div role="img" aria-label={`Predicted ${sigDef[0]} with 90 percent interval`} className="tq-chart">
        <ResponseChart key={signal} data={data} height={170} yDomain={domain} digits={sigDef[2]} unit={sigDef[1]} />
      </div>
      <p className="tq-small tq-muted tq-num" style={{ margin: '4px 0 8px' }}>
        {sigDef[0]}: {finite(nowV) ? fmt(nowV, sigDef[2]) : '—'} → <strong>{finite(endV) ? fmt(endV, sigDef[2]) : '—'} {sigDef[1]}</strong> (+120 s)
      </p>
    </div>
  );
}

export function SimPredictionsPage({ d, go, wb, setWb, stale, role, embedded = false }) {
  const { plan } = usePlan(d);
  const [, setCtx] = useAnalysisContext('SIMULATION');
  const s = d.status || {};
  const hasSim = s.t !== undefined && s.t !== null;
  const post = plan?.posterior;
  const env = plan?.limits?.reduce_envelope_rpm;
  const sugg = plan?.suggested_targets || [];
  const [targets, setTargets] = useState(['', '', '']);
  const [res, setRes] = useState(null);
  const [pending, setPending] = useState(false);
  const [err, setErr] = useState(null);
  const [signal, setSignal] = useState('housing');
  const seeded = useRef(false);
  const reqKey = useRef('');
  useEffect(() => { // first time a plan with suggestions arrives: one suggestion per slot
    if (!seeded.current && sugg.length) { seeded.current = true; setTargets(LABELS.map((_, i) => (sugg[i] ? String(sugg[i].target_rpm) : ''))); }
  }, [sugg]);
  const valid = useMemo(() => targets.filter((t) => t !== '' && Number(t) > 0 && Number(t) <= 3000).map(tenth).filter((t, i, a) => a.indexOf(t) === i), [targets]);
  const request = async (ts) => {
    if (!ts.length) return;
    const k = key(ts); reqKey.current = k;
    setPending(true); setErr(null);
    try { const r = await api.wbPredict(ts); if (reqKey.current === k) setRes({ ...r, _key: k }); }
    catch (e) { if (reqKey.current === k) setErr(e); }
    finally { if (reqKey.current === k) setPending(false); }
  };
  useEffect(() => { // a changed target is re-predicted after a short pause in typing
    if (!post || !valid.length || (res && res._key === key(valid))) return undefined;
    const id = setTimeout(() => request(valid), 450);
    return () => clearTimeout(id);
  }, [post, key(valid)]); // eslint-disable-line react-hooks/exhaustive-deps

  const age = res && hasSim ? s.t - res.basis.t : null;
  const isStale = !!(res && (age > res.max_age_s || Math.abs((s.device?.setpoint_rpm ?? -1) - res.basis.setpoint_rpm) > 0.5 || (post && post.top !== res.basis.posterior_top) || (post && post.label !== res.basis.posterior_label)));
  const forTarget = (t) => (t === '' ? undefined : res?.candidates?.find((c) => c.target_rpm === tenth(t)));
  const all = [...(res?.candidates || []), ...(res?.references || [])];
  const valsForSig = [
    ...all.flatMap((p) => [...(p.lo?.[signal] || []), ...(p.hi?.[signal] || []), ...(p.mean?.[signal] || [])]),
    res?.current?.[signal],
  ].filter(finite);
  const lo = valsForSig.length ? Math.min(...valsForSig) : Infinity;
  const hi = valsForSig.length ? Math.max(...valsForSig) : -Infinity;
  const domain = finite(lo) && finite(hi) && hi > lo ? [Math.floor(lo * 100) / 100, Math.ceil(hi * 100) / 100] : undefined;
  const sel = wb?.selection;
  const select = (label, p) => {
    setWb((x) => ({
      ...x,
      selection: {
        label,
        candidate_id: p.candidate_id,
        action: p.action,
        target_rpm: p.target_rpm,
        prediction: p,
        basis: p.basis,
        request_id: res.request_id,
        selected_at: s.t,
      },
    }));
    setCtx({
      wbSelection: p.candidate_id || `${p.action}:${p.target_rpm ?? ''}`,
      focusLabel: `Action ${label}: ${p.action === 'STOP' ? 'STOP (coast)' : `reduce to ${fmtRpm(p.target_rpm)} rpm`}`,
      sourcePage: 'predictions',
    });
  };
  const canSelect = (p) => p && !isStale && !pending && p.status === 'supported' && p.within_supervisor_envelope;
  const why = (p) => (!p ? 'no prediction for this target yet' : isStale ? 'the prediction is stale' : p.status !== 'supported' ? `prediction ${title(p.status)}` : !p.within_supervisor_envelope ? 'outside the Safety Supervisor envelope' : '');
  const label = s.models?.c2_label || 'Intervention Outcome Prediction (unvalidated)';

  // Pipeline predictions snapshot (read-only historical records from backend /predictions)
  const pipelineAll = d.predictions || [];
  const latestAt = pipelineAll.length ? pipelineAll[pipelineAll.length - 1].predicted_at : null;
  const pipelinePreds = pipelineAll.filter((p) => p.predicted_at === latestAt);

  const banner = (
    <div className="tq-alertpanel tq-warn" role="note" data-testid="c2-model-warning">
      <span className="tq-alertpanel-icon" aria-hidden="true"><AlertTriangle size={20} /></span>
      <div className="tq-alertpanel-body"><strong>{label}</strong><div className="tq-alertpanel-text"><p>PRED values are model estimates, never measurements and never evidence of recovery; they are not validated on hardware. An unsupported prediction never authorises an action.{s.models?.c2_variant && s.models.c2_variant !== 'control' ? ` Experimental variant in use (opt-in): ${s.models.c2_variant}.` : ''}</p></div></div>
    </div>
  );

  const simTabSection = (
    <div className="tq-an-page" data-testid="sim-whatif-tab">
      <Card
        title="Action candidate comparison (A / B / C)"
        icon={LineChart}
        sub="Compare up to three reduce-speed targets on the simulated motor before reviewing on Action Recommendations"
        right={<ProvBadge kind="PREDICTED" />}
      >
        {err && <p className="tq-error" role="alert">{String(err?.message || err)}</p>}
        {isStale && (
          <div className="tq-callout warn" role="status" data-testid="pred-stale">
            These predictions were computed for an earlier state ({age > res.max_age_s ? `${fmt(age, 0)} s ago` : 'the state changed'}). Recalculate before selecting.
            <button type="button" className="tq-btn" onClick={() => request(valid)}><RefreshCw size={14} aria-hidden="true" /> Recalculate</button>
          </div>
        )}
        <div className="tq-pr3-targets" role="group" aria-label="Candidate response signal" data-testid="c2-signal-switcher">
          {Object.entries(SIG).map(([k, [lbl, unit]]) => (
            <button
              key={k}
              type="button"
              aria-pressed={signal === k}
              onClick={() => setSignal(k)}
              data-testid={`c2-sig-${k}`}
            >
              {lbl} ({unit})
            </button>
          ))}
        </div>
        <div className="tq-cands tq-prediction-comparison" data-testid="candidates">
          {LABELS.map((l, i) => {
            const t = targets[i]; const p = forTarget(t);
            const waiting = t !== '' && !p;
            return (
              <article key={l} className={`tq-cand ${sel?.candidate_id && p && sel.candidate_id === p.candidate_id ? 'is-selected' : ''}`} data-testid={`cand-${l}`}>
                <header className="tq-cand-head"><strong>Action {l}</strong><span className="tq-row">{p && <StatusPill status={p.status} />}{p && <span className="tq-muted tq-small tq-num">{p.candidate_id}</span>}</span></header>
                <TargetRPMSelector label={l} value={t} onChange={(v) => setTargets((x) => x.map((y, j) => (j === i ? v : y)))} suggestions={sugg} envelope={env} currentRpm={res?.current?.rpm ?? s.last_window?.rpm} />
                {t === '' ? <Empty>Not compared. Choose a target to add this action.</Empty> : waiting ? <p className="tq-empty" data-testid={`pending-${l}`}>{pending ? `Calculating the prediction for ${fmtRpm(t)} rpm…` : `Not yet predicted for ${fmtRpm(t)} rpm.`}</p> : (
                  <MiniResponse p={p} signal={signal} cur={res.current} domain={domain} />
                )}
                <button type="button" className="tq-btn tq-primary" disabled={!canSelect(p) || !t} onClick={() => select(l, p)} title={why(p)}>
                  <CheckCircle2 size={14} aria-hidden="true" /> {`Select Action ${l}${t ? ` — target ${fmtRpm(t)} rpm` : ''}`}
                </button>
              </article>
            );
          })}
        </div>
      </Card>

      <CounterfactualLab targets={valid} role={role} stale={stale} hasRanking={!!post} hasSim={hasSim} />

      <AdvancedDisclosure
        title="Pipeline predictions & predicted-vs-observed checks"
        summary={`${pipelinePreds.length} pipeline prediction(s) · ${(d.predictionChecks || []).length} check(s)`}
        testId="c2-pipeline"
      >
        <div className="tq-stack">
          <Card title="Pipeline predictions" sub="Evaluated automatically when an incident reaches action evaluation" right={<ProvBadge kind="PREDICTED" />}>
            {!pipelinePreds.length ? (
              <Empty>No predictions yet. This list holds only the pipeline's own comparisons, made when an incident reaches action evaluation.</Empty>
            ) : (
              <div className="tq-stack" role="group" aria-label="Pipeline predictions">
                {pipelinePreds.map((x, idx) => (
                  <button type="button" key={`${x.action}-${idx}`} className="tq-select-card" aria-pressed={false}>
                    <div className="tq-option-title"><strong>{title(x.action)}</strong><StatusPill status={x.status} /></div>
                    <div className="tq-option-meta">risk of crossing a limit {fmt((x.risk ?? 0) * 100, 0)}% · speed @120 s <span className="tq-num">{fmt(x.mean_at_30_60_120?.rpm?.[2], 0)} rpm</span></div>
                    {x.status_reasons?.length > 0 && <div className="tq-option-meta">{x.status_reasons.map(title).join(', ')}</div>}
                  </button>
                ))}
              </div>
            )}
          </Card>
          <PredictionChecks checks={d.predictionChecks || []} />
        </div>
      </AdvancedDisclosure>

      <TraceLink go={go} setWb={setWb} stages={['prediction']} testid="c2-trace" />
    </div>
  );

  return <FailurePredictionPage mode="SIMULATION" d={d} go={go} stale={stale} role={role} banner={banner} simTabSection={simTabSection} embedded={embedded} />;
}
