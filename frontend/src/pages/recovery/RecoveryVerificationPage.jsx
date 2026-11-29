import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, ArrowLeftRight, ArrowRight, CheckCircle2, Clock, Compass, Download,
  FileSearch, FlaskConical, History, Layers, ListChecks, Loader2, RefreshCw, ShieldCheck, WifiOff,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import {
  AlertPanel, Card, Disclosure, Empty, ErrorBox, PageHead, Pill, ProvBadge,
  StatGrid, StatTile, TabPanel, Tabs, canControl, fmt, title,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { Heatmap, TimeSeriesChart } from '../../shared/viz/charts.jsx';
import { SCALES } from '../../shared/viz/scale.js';
import '../../app/styles/recovery.css';

const LEVELS = [['beginner', 'Beginner'], ['operator', 'Operator'], ['engineer', 'Engineer']];
const SIGNAL_CHOICES = [
  ['current', 'Current', 'A', 2],
  ['rpm', 'Shaft Speed', 'rpm', 0],
  ['housing', 'Housing Temp', '°C', 1],
  ['voltage', 'Bus Voltage', 'V', 2],
  ['power', 'Input Power', 'W', 1],
];

const VERDICT_TONE = {
  RECOVERED: 'ok',
  IMPROVED: 'ok',
  EARLY_IMPROVEMENT: 'info',
  MONITORING: 'info',
  PARTIAL_RECOVERY: 'warn',
  NOT_RECOVERED: 'crit',
  DETERIORATED: 'crit',
  RECURRING: 'crit',
  NOT_COMPARABLE: 'warn',
  INCONCLUSIVE: 'warn',
  MONITORING_INTERRUPTED: 'off',
  WAITING_FOR_POST_EVIDENCE: 'wait',
  WAITING_FOR_INTERVENTION: 'off',
  INSUFFICIENT_EVIDENCE: 'off',
};

const CRIT_TONE = {
  PASSED: 'ok',
  FAILED: 'crit',
  MONITORING: 'info',
  UNAVAILABLE: 'off',
  NOT_APPLICABLE: 'off',
  INCONCLUSIVE: 'warn',
};

const STAGE_TONE = {
  PASSED: 'ok',
  RECOVERED: 'ok',
  RECOVERED_IN_SESSION: 'ok',
  RECOVERED_MULTI_SESSION: 'ok',
  EARLY_IMPROVEMENT: 'info',
  MONITORING: 'info',
  MONITORING_ACROSS_SESSIONS: 'info',
  PARTIAL: 'warn',
  PARTIAL_RECOVERY: 'warn',
  FAILED: 'crit',
  NOT_RECOVERED: 'crit',
  DETERIORATED: 'crit',
  RECURRING: 'crit',
  NOT_COMPARABLE: 'warn',
  LIMITED: 'warn',
  INCONCLUSIVE: 'warn',
  INTERRUPTED: 'off',
  WAITING: 'wait',
  UNAVAILABLE: 'off',
};

const MIN_GAP_MS = 2500;
const numFmt = (v, d = 2) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? '—' : fmt(v, d));
const clock = (ts) => (ts ? new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—');
const downloadJson = (name, obj) => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
};
const downloadCsvText = (name, csvText) => {
  const url = URL.createObjectURL(new Blob([csvText], { type: 'text/csv' }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
};

export function RecoveryVerificationPage({
  mode = 'PHYSICAL',
  stream,
  d,
  role = 'viewer',
  go,
  stale = false,
  banner = null,
  simWorkbenchNode = null,
}) {
  const physical = mode === 'PHYSICAL';
  const ctl = canControl(role);
  const cp = useCopilot();

  const [level, setLevel] = useState(() => localStorage.getItem('torqva.rec6.level') || 'operator');
  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [pickIntId, setPickIntId] = useState('');
  const [sigTab, setSigTab] = useState('current');
  const [selCrit, setSelCrit] = useState(null);
  const [matCell, setMatCell] = useState(null);
  const [bottomTab, setBottomTab] = useState('history');
  const [histFilter, setHistFilter] = useState('');
  const [histVerdict, setHistVerdict] = useState('');
  const [reportPreview, setReportPreview] = useState(null);
  const [winStart, setWinStart] = useState('');
  const [winEnd, setWinEnd] = useState('');

  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const changeLevel = (lvl) => {
    setLevel(lvl);
    try { localStorage.setItem('torqva.rec6.level', lvl); } catch { /* ignore */ }
  };

  const load = useCallback(async () => {
    try {
      const s = await api.recoveryState(mode);
      if (alive.current) {
        setState(s);
        setErr(null);
        if (s.selected_intervention_id) {
          setPickIntId((old) => old || s.selected_intervention_id);
        }
      }
    } catch (e) {
      if (alive.current) setErr(e);
    }
  }, [mode]);

  useEffect(() => { load(); }, [load]);

  const tickKey = physical ? stream?.snap?.last_rx_unix : d?.status?.t;
  const lastRefresh = useRef(0);
  useEffect(() => {
    if (tickKey === undefined) return undefined;
    const wait = Math.max(0, MIN_GAP_MS - (Date.now() - lastRefresh.current));
    const id = setTimeout(() => { lastRefresh.current = Date.now(); load(); }, wait);
    return () => clearTimeout(id);
  }, [tickKey, load]);

  const snapOnline = physical
    ? !!(stream?.snap?.handshake && stream?.snap?.origin === 'physical_device' && stream?.snap?.telemetry_fresh)
    : (d?.status?.t != null);
  const online = state ? !!state.online : snapOnline;

  const verifyNow = async (overrideIntId = null, customWindow = null) => {
    if (!ctl) return;
    setBusy('verify');
    try {
      const targetId = overrideIntId || pickIntId || state?.selected_intervention_id || undefined;
      const body = { intervention_id: targetId };
      if (customWindow && customWindow.start != null && customWindow.end != null) {
        body.window_start_t = customWindow.start;
        body.window_end_t = customWindow.end;
        body.custom_label = `Exploratory window (${customWindow.start}–${customWindow.end})`;
      }
      const res = await api.recoveryVerify(mode, body);
      if (alive.current) {
        setState(res);
        setErr(null);
        if (res.selected_intervention_id) setPickIntId(res.selected_intervention_id);
      }
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const reevaluate = async (rid) => {
    if (!ctl || !rid) return;
    setBusy(`reeval-${rid}`);
    try {
      const res = await api.recoveryReevaluate(mode, rid, { note: 'Manual historical policy check' });
      if (alive.current) setState(res);
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const exportReport = async (fmtType = 'json') => {
    try {
      const rid = state?.current_record?.recovery_id || '';
      const out = await api.recoveryReport(mode, { recovery_id: rid, format: fmtType });
      if (fmtType === 'pdf' && out?.pdf_base64) {
        const bin = atob(out.pdf_base64); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i += 1) u[i] = bin.charCodeAt(i);
        const url = URL.createObjectURL(new Blob([u], { type: 'application/pdf' })); const a = document.createElement('a'); a.href = url; a.download = out.filename; a.click(); URL.revokeObjectURL(url);
      } else if (fmtType === 'csv' && out?.csv) {
        downloadCsvText(out.filename || `torqva-recovery-${mode.toLowerCase()}.csv`, out.csv);
      } else {
        setReportPreview(out);
        if (fmtType === 'json') {
          downloadJson(`torqva-recovery-${mode.toLowerCase()}-${rid || 'report'}.json`, out);
        }
      }
    } catch (e) {
      if (alive.current) setErr(e);
    }
  };

  const overall = state?.overall || {
    verdict: 'WAITING_FOR_INTERVENTION',
    label: online ? 'Evaluating recovery readiness' : 'Waiting for telemetry',
    tone: online ? 'info' : 'off',
    criteria_passed: 0,
    criteria_evaluated: 0,
  };
  const summary = state?.summary || { what: 'Awaiting intervention context', why: 'Passive recovery monitoring active', changed: '—', next: 'Record or select an intervention', comparability: '—' };
  const interventions = state?.interventions || [];
  const selectedInt = state?.selected_intervention || interventions.find((x) => x.intervention_id === state?.selected_intervention_id) || null;
  const rec = state?.current_record || null;
  const invSnap = state?.investigation_snapshot || null;
  const baRows = state?.before_after || [];
  const threeWay = state?.three_way_comparison || { available: false, signals: [] };
  const criteria = state?.criteria || [];
  const mat = state?.heatmap || { rows: [], columns: [], values: [], cell_notes: [] };
  const pva = state?.predicted_vs_actual || { available: false, rows: [] };
  const stability = state?.stability || { available: false, windows: [] };
  const histRows = useMemo(() => {
    const q = histFilter.trim().toLowerCase();
    return (state?.history || []).filter((h) => {
      if (histVerdict && String(h.verdict || '').toUpperCase() !== histVerdict) return false;
      if (q && !JSON.stringify(h).toLowerCase().includes(q)) return false;
      return true;
    });
  }, [state, histFilter, histVerdict]);
  const revisions = state?.revisions || [];
  const p7 = state?.page7_handover || null;

  const tIntSeries = physical
    ? (selectedInt?.actual_intervention_at || rec?.pre_window?.end_t || null)
    : (selectedInt?.actual_intervention_sim_t ?? rec?.pre_window?.end_t ?? (rec?.actual_intervention_at != null && rec.actual_intervention_at < 1e7 ? rec.actual_intervention_at : null));

  // Build time-series comparison traces cleanly preserving missing gaps and reference band
  const chartSeries = useMemo(() => {
    const raw = state?.series || [];
    const motKey = physical ? 'accel_variability' : 'vib_rms';
    const validK = sigTab === 'motion' ? motKey : sigTab;
    const prePts = [];
    const postPts = [];
    raw.forEach((row) => {
      const val = row?.[validK];
      const pt = [row.t, val == null || !Number.isFinite(Number(val)) ? null : Number(val)];
      if (tIntSeries != null && row.t <= tIntSeries) prePts.push(pt);
      else if (tIntSeries != null) postPts.push(pt);
      else prePts.push(pt);
    });
    const sigInfo = SIGNAL_CHOICES.find((x) => x[0] === sigTab) || ['motion', physical ? 'Accel Variability' : 'Vibration RMS', 'g', 3];
    const unitStr = sigInfo[2];
    const rv = (threeWay.signals || []).find((s) => s.signal === validK) || (baRows.find((r) => r.signal === validK));
    const refMed = rv?.reference_median ?? null;
    const refTol = rv?.reference_tol ?? (refMed != null ? Math.abs(refMed) * 0.08 : null);
    const out = [];
    if (prePts.length) {
      out.push({ id: 'pre', label: `Pre-intervention ${sigInfo[1]}`, unit: unitStr, source: physical ? 'MEASURED' : 'SIMULATED', color: 'var(--tq-warn)', data: prePts, gapSeconds: 4 });
    }
    if (postPts.length) {
      out.push({ id: 'post', label: `Post-intervention ${sigInfo[1]}`, unit: unitStr, source: physical ? 'MEASURED' : 'SIMULATED', color: 'var(--tq-ok)', data: postPts, gapSeconds: 4 });
    }
    if (refMed != null && (prePts.length || postPts.length)) {
      const allT = [...prePts, ...postPts].map((p) => p[0]);
      const t0 = Math.min(...allT);
      const t1 = Math.max(...allT);
      out.push({
        id: 'ref',
        label: 'Validated healthy reference',
        unit: unitStr,
        source: threeWay.reference_provenance || 'REFERENCE',
        color: 'var(--tq-accent)',
        dashed: true,
        data: [[t0, refMed], [t1, refMed]],
        lower: refTol != null ? [[t0, refMed - refTol], [t1, refMed - refTol]] : undefined,
        upper: refTol != null ? [[t0, refMed + refTol], [t1, refMed + refTol]] : undefined,
      });
    }
    return out;
  }, [state, sigTab, tIntSeries, physical, threeWay, baRows]);

  const chartEvents = useMemo(() => {
    const out = [];
    if (tIntSeries != null && selectedInt) {
      out.push({ id: 'int-ts', t: tIntSeries, kind: 'intervention', label: `Intervention ${selectedInt.intervention_id}` });
    }
    return out;
  }, [tIntSeries, selectedInt]);

  const stabSeries = useMemo(() => {
    const wins = stability.windows || [];
    if (!wins.length) return [];
    const sk = sigTab === 'motion' ? (physical ? 'accel_variability' : 'vib_rms') : sigTab;
    const medPts = [];
    const loPts = [];
    const hiPts = [];
    wins.forEach((w) => {
      const sv = w.signals?.[sk];
      if (!sv || sv.median == null) return;
      medPts.push([w.t, sv.median]);
      loPts.push([w.t, sv.median - (sv.mad || 0)]);
      hiPts.push([w.t, sv.median + (sv.mad || 0)]);
    });
    if (!medPts.length) return [];
    return [{ id: 'stab', label: `Rolling median ± MAD (${sk})`, unit: '', source: physical ? 'DERIVED' : 'SIMULATED', color: 'var(--tq-accent)', data: medPts, lower: loPts, upper: hiPts }];
  }, [stability, sigTab, physical]);

  return (
    <>
      <PageHead
        title="Recovery Verification"
        sub="Evidence-based corrective effectiveness, pre/post/reference comparison, sustained stability & Page 7 learning readiness"
        right={(
          <div className="tq-rec6-head-actions">
            <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
            <div className="tq-rec6-seg" role="group" aria-label="Explanation detail level">
              {LEVELS.map(([k, lbl]) => (
                <button key={k} type="button" aria-pressed={level === k} onClick={() => changeLevel(k)} data-testid={`rec6-level-${k}`}>{lbl}</button>
              ))}
            </div>
            {interventions.length > 0 && (
              <>
                <label className="tq-sr" htmlFor="rec6-int-sel">Select intervention</label>
                <select
                  id="rec6-int-sel"
                  className="tq-input"
                  value={pickIntId}
                  onChange={(e) => {
                    const id = e.target.value;
                    setPickIntId(id);
                    if (ctl) verifyNow(id);
                  }}
                  data-testid="rec6-int-select"
                >
                  {interventions.map((iv) => (
                    <option key={iv.intervention_id} value={iv.intervention_id}>
                      {iv.intervention_id} · {String(iv.action_description || '').slice(0, 36)} ({iv.execution_state})
                    </option>
                  ))}
                </select>
              </>
            )}
            <button
              type="button"
              className="tq-btn tq-primary"
              onClick={() => verifyNow()}
              disabled={!ctl || busy === 'verify'}
              data-testid="rec6-verify-now"
            >
              {busy === 'verify' ? <Loader2 size={14} className="tq-spin" /> : <RefreshCw size={14} />}
              Verify Recovery
            </button>
            <button type="button" className="tq-btn" onClick={() => exportReport('json')} data-testid="rec6-export-json">
              <Download size={14} /> Report JSON
            </button>
            <button type="button" className="tq-btn" onClick={() => exportReport('csv')} data-testid="rec6-export-csv">
              <Download size={14} /> CSV
            </button>
            <button type="button" className="tq-btn" onClick={() => exportReport('pdf')} data-testid="rec6-export-pdf">
              <Download size={14} /> PDF
            </button>
            {cp && (
              <AskCopilot
                selection={{ kind: 'page', page: 'recovery', label: 'Recovery Verification overview', summary: summary.what, detail: summary.why }}
                incident={rec?.incident_id || undefined}
                label="Ask Copilot"
                testid="rec6-ask-page"
              />
            )}
          </div>
        )}
      />

      <div className="tq-rec6" data-testid="recovery-page" data-mode={mode}>
        {physical && !online && (
          <AlertPanel
            tone="off"
            icon={WifiOff}
            title="WAITING FOR VALID PHYSICAL TELEMETRY"
            testid="layer-C5"
            action={go ? <button type="button" className="tq-btn" onClick={() => go('device')}>Open Hardware Manager</button> : null}
          >
            Physical Recovery Verification remains passive when disconnected or stale. Historical recovery records remain reviewable without commanding the motor.
          </AlertPanel>
        )}

        {banner}
        {err && !state && <ErrorBox title="Recovery Verification backend error" error={err} />}
        {stale && <AlertPanel tone="warn" title="Backend telemetry stalled">Displaying latest captured recovery state.</AlertPanel>}

        <AlertPanel
          tone={physical ? 'info' : 'sim'}
          icon={physical ? ShieldCheck : FlaskConical}
          title={physical ? 'Passive Evidence-Based Recovery Verification — Zero Device Writes' : 'Simulation Recovery Verification — Never Physical Proof'}
        >
          {physical
            ? 'Evaluates pre/post measured windows around recorded interventions without fabricating improvements. Unconfirmed or stopped-motor data never passes operational recovery.'
            : 'Evaluates simulated interventions and legacy simulator outcomes on software runs only. Simulator recoveries never substitute for real motor validation.'}
        </AlertPanel>

        {/* Overview KPI Grid (No fake overall percentage!) */}
        <StatGrid label="Recovery verification summary">
          <StatTile
            icon={ShieldCheck}
            tone={VERDICT_TONE[overall.verdict] || 'info'}
            label="Recovery verdict"
            value={title(overall.verdict)}
            sub={overall.attribution_scope ? `Scope: ${overall.attribution_scope.replaceAll('_', ' ')}` : 'Passive evaluation'}
            testid="rec6-tile-verdict"
          />
          <StatTile
            icon={Compass}
            tone={selectedInt ? 'info' : 'off'}
            label="Selected intervention"
            value={selectedInt ? selectedInt.intervention_id : 'None recorded'}
            sub={selectedInt ? `${selectedInt.execution_state} · ${selectedInt.execution_provenance}` : 'Optional: manual controls stay unblocked'}
            testid="rec6-tile-int"
          />
          <StatTile
            icon={ListChecks}
            tone={overall.criteria_evaluated > 0 && overall.criteria_passed === overall.criteria_evaluated ? 'ok' : (overall.criteria_passed > 0 ? 'warn' : 'info')}
            label="Criteria satisfied"
            value={`${overall.criteria_passed ?? 0} / ${overall.criteria_evaluated ?? 0}`}
            sub={rec?.comparability ? `Regime: ${rec.comparability.classification.replaceAll('_', ' ').toLowerCase()}` : 'Awaiting evaluation window'}
            testid="rec6-tile-criteria"
          />
          <StatTile
            icon={Clock}
            tone={rec && rec.post_coverage_s >= 20 ? ((overall.verdict === 'RECOVERED' || overall.verdict === 'IMPROVED') ? 'ok' : 'info') : 'wait'}
            label="Observation duration"
            value={rec ? `${numFmt(rec.post_coverage_s, 1)} s` : '0.0 s'}
            sub={rec ? `n=${rec.post_n_samples} samples · n_eff=${numFmt(rec.post_n_eff, 1)}` : 'Time duration (not recovery probability)'}
            testid="rec6-tile-duration"
          />
        </StatGrid>

        {/* Section C: Plain-Language Verdict & Cross-Page Handovers */}
        <Card
          title="Did the corrective intervention work?"
          icon={FileSearch}
          sub="Plain-language verification combining Page 4 interventions, Page 5 frozen investigation snapshots & Page 2 recurrence"
          right={<Pill tone={VERDICT_TONE[overall.verdict] || 'info'}>{overall.verdict}</Pill>}
        >
          <div className="tq-rec6-summary">
            <div>
              <p className="tq-rec6-what" data-testid="rec6-summary-what">{summary.what}</p>
              <p className="tq-small"><strong>Assessment:</strong> {summary.why}</p>
              <p className="tq-small tq-muted"><strong>Observed changes:</strong> {summary.changed}</p>
              {state?.contract_mismatches?.length > 0 && (
                <p className="tq-small" style={{ color: 'var(--tq-crit)' }}><strong>Contract mismatch:</strong> {state.contract_mismatches.join(' · ')}</p>
              )}
              <div className="tq-rec6-meta-row" style={{ marginTop: 10 }}>
                {rec?.incident_id && <Pill tone="warn">Incident {rec.incident_id}</Pill>}
                {invSnap?.snapshot_id && <Pill tone="info">Page 5 snapshot {invSnap.snapshot_id} ({invSnap.confirmation_provenance})</Pill>}
                {p7 && <Pill tone={p7.eligible_for_physical_model_training ? 'ok' : 'wait'}>Page 7: {p7.learning_suitability}</Pill>}
                {go && (
                  <>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('diagnostics')}>View anomaly detection</button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('interventions')}>View action recommendations</button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('tests')}>View diagnostic investigation</button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('learning')}>View continuous intelligence <ArrowRight size={13} /></button>
                  </>
                )}
              </div>
            </div>
            <div className="tq-rec6-side">
              <strong style={{ fontSize: 12 }}>Next recommended check &amp; boundaries</strong>
              <p className="tq-small" style={{ margin: 0 }}>{summary.next}</p>
              <p className="tq-small tq-muted" style={{ margin: 0 }}>
                <strong>Healthy reference:</strong> {threeWay.available ? `${threeWay.reference_version} (${threeWay.reference_provenance || (physical ? 'MEASURED' : 'SIMULATED')})` : (threeWay.note || 'No validated physical reference active.')}
              </p>
              {rec?.limitations?.length > 0 && (
                <p className="tq-small tq-muted" style={{ margin: 0 }}><strong>Limitations:</strong> {rec.limitations[0]}</p>
              )}
            </div>
          </div>
        </Card>

        {/* Section E & F: Three-Way Chart + Dynamic Recovery Criteria */}
        <div className="tq-rec6-grid2">
          <Card
            title="Before, after & healthy-reference comparison"
            icon={ArrowLeftRight}
            sub="Gaps preserved across missing data; dashed target shows active validated reference when comparable"
          >
            <div className="tq-rec6-tabs-sig" role="group" aria-label="Select comparison signal">
              {[...SIGNAL_CHOICES, ['motion', physical ? 'Accel Var' : 'Vib RMS', 'g', 3]].map(([k, lbl]) => (
                <button key={k} type="button" className="tq-rec6-chip" aria-pressed={sigTab === k} onClick={() => setSigTab(k)} data-testid={`rec6-sig-${k}`}>{lbl}</button>
              ))}
            </div>
            {rec && (
              <div className="tq-rec6-filters" style={{ marginBottom: 8 }} data-testid="rec6-window-bar">
                <Pill tone={rec.verification_method === 'custom_window_exploratory' ? 'warn' : 'info'}>
                  {rec.verification_method === 'custom_window_exploratory'
                    ? 'Exploratory custom window'
                    : ((rec.post_window?.start_t != null && rec.pre_window?.end_t != null && rec.post_window.start_t > rec.pre_window.end_t + 1.0)
                      ? 'Settled post window (transient cut applied)'
                      : 'Initial causal post window')}
                </Pill>
                {ctl && selectedInt && (
                  <>
                    <label className="tq-sr" htmlFor="rec6-win-start">Custom window start timestamp</label>
                    <input id="rec6-win-start" className="tq-input" style={{ maxWidth: 115 }} placeholder="Start t" value={winStart} onChange={(e) => setWinStart(e.target.value)} data-testid="rec6-win-start" />
                    <label className="tq-sr" htmlFor="rec6-win-end">Custom window end timestamp</label>
                    <input id="rec6-win-end" className="tq-input" style={{ maxWidth: 115 }} placeholder="End t" value={winEnd} onChange={(e) => setWinEnd(e.target.value)} data-testid="rec6-win-end" />
                    <button
                      type="button"
                      className="tq-btn tq-btn-sm"
                      disabled={busy === 'verify' || !Number.isFinite(Number(winStart)) || !Number.isFinite(Number(winEnd)) || Number(winEnd) <= Number(winStart)}
                      onClick={() => verifyNow(selectedInt.intervention_id, { start: Number(winStart), end: Number(winEnd) })}
                      data-testid="rec6-win-apply"
                    >
                      Inspect window
                    </button>
                    {rec.verification_method === 'custom_window_exploratory' && (
                      <button
                        type="button"
                        className="tq-btn tq-btn-sm"
                        onClick={() => { setWinStart(''); setWinEnd(''); verifyNow(selectedInt.intervention_id, null); }}
                        data-testid="rec6-win-reset"
                      >
                        Reset causal
                      </button>
                    )}
                  </>
                )}
              </div>
            )}
            <TimeSeriesChart
              title={`Pre vs. Post Intervention (${sigTab})`}
              description={selectedInt ? `Vertical marker at ${clock(selectedInt.actual_intervention_at)}` : 'Passive baseline observation'}
              series={chartSeries}
              events={chartEvents}
              state={!chartSeries.length ? (online ? 'empty' : 'unavailable') : 'ready'}
              stateMessage={!online ? 'Waiting for live/historical telemetry around intervention.' : undefined}
              askCopilot={cp ? (sel) => cp.ask({ selection: { kind: 'three_way_signal', page: 'recovery', signal: sigTab, ...sel }, incident: rec?.incident_id || undefined }, `Compare before and after values for ${sigTab}.`) : undefined}
              filename={`torqva-recovery-${sigTab}`}
            />

            {baRows.length > 0 && (
              <div className="tq-table-wrap" style={{ marginTop: 12 }}>
                <table className="tq-table tq-small" data-testid="rec6-ba-table">
                  <thead>
                    <tr>
                      <th scope="col">Signal</th>
                      <th scope="col" className="tq-th-num">Before (med)</th>
                      <th scope="col" className="tq-th-num">After (med)</th>
                      <th scope="col" className="tq-th-num">Delta</th>
                      <th scope="col" className="tq-th-num">Ref</th>
                      <th scope="col" className="tq-th-num">Gap closure</th>
                    </tr>
                  </thead>
                  <tbody>
                    {baRows.map((r) => (
                      <tr key={r.signal}>
                        <th scope="row">{r.label} <span className="tq-muted">({r.unit})</span></th>
                        <td className="tq-num tq-td-num">{numFmt(r.before?.median, r.signal === 'rpm' ? 0 : 2)}</td>
                        <td className="tq-num tq-td-num">{numFmt(r.after?.median, r.signal === 'rpm' ? 0 : 2)}</td>
                        <td className="tq-num tq-td-num">
                          {r.abs_delta_median != null ? `${r.abs_delta_median > 0 ? '+' : ''}${numFmt(r.abs_delta_median, r.signal === 'rpm' ? 0 : 3)}` : '—'}
                          {!r.near_zero_denominator && r.pct_delta_median != null && level !== 'beginner' && (
                            <span className="tq-muted"> ({r.pct_delta_median > 0 ? '+' : ''}{numFmt(r.pct_delta_median, 1)}%)</span>
                          )}
                        </td>
                        <td className="tq-num tq-td-num">{r.reference_median != null ? numFmt(r.reference_median, r.signal === 'rpm' ? 0 : 2) : '—'}</td>
                        <td className="tq-num tq-td-num">{r.gap_closure != null ? `${numFmt(r.gap_closure * 100, 1)}%` : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card
            title="Fault-specific recovery criteria"
            icon={CheckCircle2}
            sub="Missing sensors become UNAVAILABLE and never pass mandatory checks"
            right={<Pill tone={VERDICT_TONE[overall.verdict] || 'info'}>{overall.criteria_evaluated ? `${overall.criteria_passed ?? 0}/${overall.criteria_evaluated} passed` : 'Waiting'}</Pill>}
          >
            {!criteria.length ? (
              <Empty>No active intervention criteria yet. Record or verify an intervention to evaluate fault-specific criteria.</Empty>
            ) : (
              <ul className="tq-rec6-crit-list" data-testid="rec6-criteria-list">
                {criteria.map((c) => {
                  const isSel = selCrit?.criterion_id === c.criterion_id;
                  return (
                    <li key={c.criterion_id}>
                      <button
                        type="button"
                        className={`tq-rec6-crit-item ${isSel ? 'is-selected' : ''}`}
                        onClick={() => setSelCrit(c)}
                        data-testid={`rec6-crit-${c.criterion_id}`}
                        aria-pressed={isSel}
                      >
                        <div className="tq-rec6-crit-head">
                          <span><strong>{c.name}</strong> {c.mandatory && <Pill tone="info">mandatory</Pill>}</span>
                          <Pill tone={CRIT_TONE[c.status] || 'info'}>{c.status}</Pill>
                        </div>
                        <div className="tq-small tq-muted">{c.rationale}</div>
                        <div className="tq-small tq-num">
                          Before {c.observed_before ?? '—'} → After {c.observed_after ?? '—'} {c.unit} · Duration {numFmt(c.observed_duration_s, 0)}/{numFmt(c.required_duration_s, 0)} s
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}

            {selCrit && (
              <div className="tq-rec6-inspect" style={{ marginTop: 10 }} data-testid="rec6-crit-detail">
                <div>
                  <strong>{selCrit.criterion_id}: {selCrit.name}</strong> · <Pill tone={CRIT_TONE[selCrit.status] || 'info'}>{selCrit.status}</Pill>
                  <div className="tq-muted tq-small">Policy {selCrit.policy_version} · Missing: {selCrit.missing_info || 'None'}</div>
                </div>
                {cp && (
                  <AskCopilot
                    selection={{ kind: 'recovery_criterion', page: 'recovery', criterion_id: selCrit.criterion_id, label: selCrit.name, status: selCrit.status, signal: selCrit.target_measurement }}
                    incident={rec?.incident_id || undefined}
                    label="Explain criterion"
                    testid="rec6-ask-crit"
                  />
                )}
              </div>
            )}
          </Card>
        </div>

        {/* Section G: Interactive Recovery Evidence Heatmap */}
        <Card
          title="Recovery evidence matrix"
          icon={Layers}
          sub={mat.scale_note || 'Pre/post effect size, healthy reference gap closure, statistical stability, and coverage'}
        >
          {!(mat.rows?.length && (mat.values || []).some((row) => (row || []).some((v) => v != null))) ? (
            <Empty>Verify or collect post-intervention telemetry to populate the recovery evidence matrix.</Empty>
          ) : (
            <div data-testid="rec6-heatmap">
              <Heatmap
                title="Signal & criterion recovery matrix"
                description={mat.scale_note}
                rows={mat.rows || []}
                columns={mat.columns || []}
                values={mat.values || []}
                unit=""
                domain={[-1, 1]}
                center={0}
                scale={SCALES.puor}
                state="ready"
                provenance={physical ? 'MEASURED' : 'SIMULATED'}
                filename="torqva-recovery-matrix"
                onSelect={(cell) => {
                  const rIdx = (mat.rows || []).indexOf(cell.row);
                  const cIdx = (mat.columns || []).indexOf(cell.column);
                  const note = rIdx >= 0 && cIdx >= 0 ? mat.cell_notes?.[rIdx]?.[cIdx] : '';
                  setMatCell({ ...cell, note });
                }}
                askCopilot={cp ? (cell) => cp.ask(
                  { selection: { kind: 'recovery_heatmap_cell', page: 'recovery', ...cell }, incident: rec?.incident_id || undefined },
                  `Explain recovery heatmap cell "${cell.row} / ${cell.column}" (score ${cell.value ?? 'unavailable'}).`,
                ) : undefined}
              />
              {matCell && (
                <div className="tq-rec6-inspect" style={{ marginTop: 10 }} data-testid="rec6-matrix-detail">
                  <span><strong>{matCell.row}</strong> · {matCell.column}: {matCell.value != null ? numFmt(matCell.value, 2) : 'Unavailable (—)'}{matCell.note ? ` — ${matCell.note}` : ''}</span>
                </div>
              )}
            </div>
          )}
        </Card>

        {/* Section H, I & J: Immediate/Sustained/Long-term Stages + Predicted-vs-Actual + Statistical Stability */}
        {rec && (
          <Card title="Verification horizon stages" icon={Activity} sub="Immediate, sustained, and long-term verification remain distinct; short windows never auto-promote">
            <div className="tq-rec6-stages" data-testid="rec6-stages">
              {[
                ['Level 1 · Immediate', rec.immediate_assessment],
                ['Level 2 · Sustained', rec.sustained_assessment],
                ['Level 3 · Long-term', rec.long_term_assessment],
              ].map(([lbl, stg]) => (
                <div key={lbl} className="tq-rec6-stage-box">
                  <div className="tq-rec6-stage-head">
                    <span>{lbl}</span>
                    <Pill tone={STAGE_TONE[stg?.state] || 'info'}>{stg?.state || 'WAITING'}</Pill>
                  </div>
                  <div className="tq-small tq-muted">{stg?.detail || '—'}</div>
                </div>
              ))}
            </div>
          </Card>
        )}

        <div className="tq-rec6-equal2">
          <Card title="Statistical stability &amp; autocorrelation" icon={Activity} sub="Rolling non-overlapping medians ± MAD with Bartlett n_eff adjustment">
            {stabSeries.length > 0 ? (
              <TimeSeriesChart
                title={`Rolling stability (${sigTab})`}
                description={`Window size ${stability.window_size} samples`}
                series={stabSeries}
                height={240}
                filename={`torqva-stability-${sigTab}`}
              />
            ) : (
              <Empty>Collecting at least 6 valid post-intervention observations to render rolling stability segments.</Empty>
            )}
            {level === 'engineer' && baRows.length > 0 && (
              <div className="tq-table-wrap" style={{ marginTop: 10 }} data-testid="rec6-engineer-stats">
                <table className="tq-table tq-small">
                  <thead><tr><th scope="col">Signal</th><th scope="col" className="tq-th-num">n / n_eff</th><th scope="col" className="tq-th-num">Lag-1 r</th><th scope="col" className="tq-th-num">Slope/min</th><th scope="col" className="tq-th-num">Effect (MAD)</th></tr></thead>
                  <tbody>
                    {baRows.map((r) => (
                      <tr key={r.signal}>
                        <th scope="row">{r.label}</th>
                        <td className="tq-num tq-td-num">{r.after ? `${r.after.n} / ${r.after.n_eff}` : '—'}</td>
                        <td className="tq-num tq-td-num">{r.after ? numFmt(r.after.lag1_r, 2) : '—'}</td>
                        <td className="tq-num tq-td-num">{r.after?.slope_per_min != null ? numFmt(r.after.slope_per_min, 3) : '—'}</td>
                        <td className="tq-num tq-td-num">{r.effect_size_mad != null ? numFmt(r.effect_size_mad, 2) : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card title="Predicted vs. actual outcome" icon={FlaskConical} sub={pva.thermal_coverage_note || 'Predictions are contextual only, never proof of recovery'}>
            {!pva.rows?.length ? (
              <Empty>{pva.reason || 'No directly comparable Page 3/4 prediction bound matches this intervention.'}</Empty>
            ) : (
              <div className="tq-table-wrap" data-testid="rec6-pva-table">
                <table className="tq-table tq-small">
                  <thead><tr><th scope="col">Signal</th><th scope="col" className="tq-th-num">Predicted</th><th scope="col" className="tq-th-num">Interval</th><th scope="col" className="tq-th-num">Actual post</th><th scope="col">Inside band</th></tr></thead>
                  <tbody>
                    {pva.rows.map((p, i) => (
                      <tr key={i}>
                        <th scope="row">{p.signal}</th>
                        <td className="tq-num tq-td-num">{numFmt(p.predicted, 2)} {p.unit}</td>
                        <td className="tq-num tq-td-num">{Array.isArray(p.band) ? `${numFmt(p.band[0], 1)}–${numFmt(p.band[1], 1)}` : '—'}</td>
                        <td className="tq-num tq-td-num">{numFmt(p.observed_after ?? p.observed, 2)}</td>
                        <td><Pill tone={p.inside_band ? 'ok' : 'warn'}>{p.inside_band ? 'yes' : 'no'}</Pill></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </div>

        {/* Bottom Workspace Tabs: History + Revisions | Auditable Report | Page 7 Handover */}
        <Tabs
          label="Recovery workspace tabs"
          idBase="rec6-tabs"
          value={bottomTab}
          onChange={setBottomTab}
          tabs={[
            { key: 'history', label: 'Recovery History & Timeline', count: histRows.length || undefined },
            { key: 'report', label: 'Auditable Recovery Report (Sections A–G)' },
            { key: 'learning', label: 'Page 7 Learning Evidence Handover' },
          ]}
        />

        {bottomTab === 'history' && (
          <TabPanel tab="history" idBase="rec6-tabs">
            <div className="tq-rec6-hist-grid">
              <Card title="Recovery verification records" icon={History}>
                <div className="tq-rec6-filters">
                  <input className="tq-input" placeholder="Search records…" value={histFilter} onChange={(e) => setHistFilter(e.target.value)} data-testid="rec6-hist-search" />
                  <select className="tq-input" value={histVerdict} onChange={(e) => setHistVerdict(e.target.value)} data-testid="rec6-hist-verdict">
                    <option value="">All verdicts</option>
                    {Object.keys(VERDICT_TONE).map((v) => <option key={v} value={v}>{v}</option>)}
                  </select>
                </div>
                {!histRows.length ? (
                  <Empty>No historical recovery records match the current filter.</Empty>
                ) : (
                  <div className="tq-table-wrap" data-testid="rec6-hist-table">
                    <table className="tq-table tq-small">
                      <thead><tr><th scope="col">ID</th><th scope="col">Verdict</th><th scope="col">Intervention</th><th scope="col">Re-evaluate</th></tr></thead>
                      <tbody>
                        {histRows.slice(0, 12).map((h) => (
                          <tr key={h.recovery_id}>
                            <th scope="row">{h.recovery_id} <span className="tq-muted">v{h.record_version || 1}</span></th>
                            <td><Pill tone={VERDICT_TONE[h.verdict] || 'info'}>{h.verdict}</Pill></td>
                            <td>{h.intervention_id} · {numFmt(h.post_coverage_s, 0)}s</td>
                            <td>
                              {ctl && (
                                <button type="button" className="tq-btn tq-btn-sm" onClick={() => reevaluate(h.recovery_id)} disabled={busy === `reeval-${h.recovery_id}`}>
                                  Re-evaluate
                                </button>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>

              <Card title="Verification event timeline &amp; revisions" icon={Clock}>
                {!(state?.timeline?.length || revisions.length) ? (
                  <Empty>No recovery events recorded yet.</Empty>
                ) : (
                  <ul className="tq-rec6-timeline" data-testid="rec6-timeline-list">
                    {revisions.slice(0, 6).map((r) => (
                      <li key={r.revision_id} className="tq-rec6-ev">
                        <span><strong>{r.revision_id}</strong> ({clock(r.at)}, {r.trigger}): {r.from_verdict || 'INIT'} → <strong>{r.to_verdict}</strong></span>
                        <Pill tone={VERDICT_TONE[r.to_verdict] || 'info'}>{r.recovery_id}</Pill>
                      </li>
                    ))}
                    {(state?.timeline || []).slice(-6).reverse().map((ev, i) => (
                      <li key={i} className="tq-rec6-ev">
                        <span><strong>{clock(ev.at)}</strong> · {ev.summary}</span>
                        <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
                      </li>
                    ))}
                  </ul>
                )}
              </Card>
            </div>
          </TabPanel>
        )}

        {bottomTab === 'report' && (
          <TabPanel tab="report" idBase="rec6-tabs">
            <Card
              title="Internal Recovery Verification Report (Sections A–G)"
              icon={FileSearch}
              sub="Digest verifies internal record consistency; never constitutes a legal safety certificate"
              right={(
                <div className="tq-rec6-meta-row">
                  <button type="button" className="tq-btn tq-btn-sm" onClick={() => exportReport('json')}>Load / Download JSON</button>
                  <button type="button" className="tq-btn tq-btn-sm" onClick={() => exportReport('csv')}>Download CSV</button>
                </div>
              )}
            >
              {reportPreview ? (
                <pre className="tq-small" style={{ overflowX: 'auto', maxHeight: 360 }} data-testid="rec6-report-pre">{JSON.stringify(reportPreview, null, 2)}</pre>
              ) : (
                <pre className="tq-small" style={{ overflowX: 'auto', maxHeight: 360 }} data-testid="rec6-report-pre">{JSON.stringify({ record: rec, page4_contract: state?.engine_meta?.page4_contract, page5_contract: state?.engine_meta?.page5_contract, digest: rec?.evidence_digest }, null, 2)}</pre>
              )}
            </Card>
          </TabPanel>
        )}

        {bottomTab === 'learning' && (
          <TabPanel tab="learning" idBase="rec6-tabs">
            <Card title="Page 7 Continuous Intelligence Handover (page7-recovery-learning-evidence-v1)" icon={Layers} sub="Unverified physical observations & operator-reported notes never become automatic training references">
              {!p7 ? (
                <Empty>No learning evidence handover generated yet.</Empty>
              ) : (
                <div className="tq-rec6-inspect" data-testid="rec6-p7-handover">
                  <div>
                    <p className="tq-small" style={{ margin: '0 0 6px' }}>
                      <strong>Suitability:</strong> <Pill tone={p7.eligible_for_physical_model_training ? 'ok' : 'wait'}>{p7.learning_suitability}</Pill>{' '}
                      · <strong>Physical model training eligible:</strong> {String(p7.eligible_for_physical_model_training)}{' '}
                      · <strong>Candidate healthy ref eligible:</strong> {String(p7.eligible_candidate_healthy_reference)}{' '}
                      · <strong>Auto-retrain permitted:</strong> {String(p7.auto_retrain_permitted)}
                    </p>
                    <p className="tq-small tq-muted" style={{ margin: 0 }}>
                      Snapshot {p7.investigation_snapshot_id || '—'} ({p7.confirmation_provenance}) · Digest {p7.evidence_digest || '—'} · Policy {p7.policy_version}
                    </p>
                  </div>
                </div>
              )}
            </Card>
          </TabPanel>
        )}

        {!physical && simWorkbenchNode && (
          <Disclosure summary="Legacy Simulator Recovery Outcomes & Prediction Checks" meta="Simulated orchestrator records only">
            {simWorkbenchNode}
          </Disclosure>
        )}
      </div>
    </>
  );
}
