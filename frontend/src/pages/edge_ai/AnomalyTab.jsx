// Edge AI, Neural detection: normalised score meter vs 1.0 ceiling, score trend (with RPM in tooltip), detection timeline, supporting evidence, quick actions and input quality gates.
import React, { useMemo } from 'react';
import { ArrowRight, Gauge } from 'lucide-react';
import { AlertPanel, Card, Empty, Pill } from '../../components/components.jsx';
import { api } from '../../shared/api.js';
import { ChartGuide, TermHelp, WorkspaceSection } from '../../shared/IntelligenceWorkspace.jsx';
import { LineChart, ScoreMeter } from './charts.jsx';
import { usePoll } from './hooks.js';
import { SourceBadge } from './parts.jsx';
import { STATES, f, num, qualityOf, segments, severityOf, stateOf } from './vocab.js';

const BAND = { 2: { color: 'var(--tq-ok)', opacity: 0.07 }, 3: { color: 'var(--tq-warn)', opacity: 0.2 }, 4: { color: 'var(--tq-crit)', opacity: 0.2 }, 0: { hatch: true }, 1: { hatch: true } };
const SEG_COLOR = { 0: 'var(--tq-off)', 1: 'var(--tq-off)', 2: 'var(--tq-ok)', 3: 'var(--tq-warn)', 4: 'var(--tq-crit)' };

function Timeline({ segs, span, unit }) {
  const total = Math.max(1e-9, span);
  return (
    <div className="eai-timeline" data-testid="eai-timeline">
      <div className="eai-tl-strip" role="img" aria-label={`Detection timeline: ${segs.map((s) => `${STATES[s.code].label} for ${s.n} windows`).join(', then ')}`}>
        {segs.map((s, i) => <i key={i} className={`is-s${s.code}`} style={{ flexGrow: Math.max(s.n, 0.5), background: SEG_COLOR[s.code] }} title={`${STATES[s.code].label}: ${s.n} windows`} />)}
      </div>
      <ol className="eai-tl-list">
        {segs.slice(-8).map((s, i) => <li key={i}><i style={{ background: SEG_COLOR[s.code] }} /><strong>{STATES[s.code].label}</strong><span>{s.n} window{s.n === 1 ? '' : 's'}</span></li>)}
      </ol>
      <p className="eai-fine">Not running and unavailable are abstentions: the model gave no judgement, which is not the same as healthy. Showing the {Math.min(8, segs.length)} most recent of {segs.length} state periods in about {f(total, 0)} {unit}.</p>
    </div>
  );
}

export function AnomalyTab({ mode, reading, go }) {
  const hist = usePoll(() => api.edgeHistory(mode, 240), { ms: 2000, deps: [mode] });
  const evid = usePoll(() => api.edgeEvidence(mode), { ms: 4000, deps: [mode] });
  const h = hist.data;
  const rows = useMemo(() => (h?.available ? h.rows || [] : []), [h]);
  const tLast = rows.length ? rows[rows.length - 1].t : 0;
  const sim = h?.time_unit === 'simulated_s';
  const unit = sim ? 'simulated s' : 's';

  const model = useMemo(() => {
    const abstain = (r) => (Number.isInteger(r.state_code) ? r.state_code < 2 : stateOf(r.state).abstain);
    const score = [{ id: 'score', label: 'Normalised score', color: 'var(--tq-chart-1)', width: 2, points: rows.map((r) => [r.t - tLast, abstain(r) || !num(r.score) ? null : r.score]) }];
    const segs = segments(rows);
    const raw = rows.map((r) => r.t);
    const bands = [];
    let cursor = 0;
    segs.forEach((s) => {
      const from = raw[cursor] - tLast; cursor += s.n;
      const to = (cursor < raw.length ? raw[cursor] : raw[raw.length - 1]) - tLast;
      const b = BAND[s.code]; if (b) bands.push({ x0: from, x1: to, ...b });
    });
    const real = rows.filter((r) => !(Number.isInteger(r.state_code) ? r.state_code < 2 : stateOf(r.state).abstain) && num(r.score)).map((r) => r.score).sort((a, b) => a - b);
    const top = real.length ? real[real.length - 1] : 0;
    const p95 = real.length ? real[Math.floor(real.length * 0.95)] : 0;
    const cap = Math.min(10, Math.max(3, p95 * 1.3));
    const maxScore = top > cap ? cap : Math.max(2, top);
    const clipped = top > cap ? top : null;
    return { score, segs, bands, maxScore, clipped, top, p95, scoredCount: real.length, span: rows.length > 1 ? raw[raw.length - 1] - raw[0] : 0 };
  }, [rows, tLast]);

  const stateAt = useMemo(() => {
    const byT = new Map(rows.map((r) => [r.t - tLast, r]));
    return (x) => {
      const r = byT.get(x);
      if (!r) return [];
      const notes = [`State: ${stateOf(r.state, r.state_code).label}`];
      if (num(r.rpm)) notes.push(`Speed: ${Math.round(r.rpm)} RPM`);
      notes.push(`Quality: ${qualityOf(r.quality).label}`);
      return notes;
    };
  }, [rows, tLast]);

  const ev = evid.data;
  const q = qualityOf(reading?.edge_input_quality ?? ev?.quality);
  const latestState = rows.length ? stateOf(rows[rows.length - 1].state, rows[rows.length - 1].state_code) : null;
  const st = reading ? stateOf(reading.edge_anomaly_state, reading.edge_state_code) : null;
  const score = reading?.edge_anomaly_score;
  const execSource = reading?.edge_execution_source || h?.execution_source || 'unavailable';

  const navHandler = (route) => (e) => {
    if (typeof go === 'function') {
      e.preventDefault();
      go(route);
    }
  };

  return (
    <div className="eai-stack" data-testid="eai-anomaly">
      {reading && st && (
        <Card
          title={<>Normalised anomaly score meter <TermHelp term="reconstruction_error" /></>}
          icon={Gauge}
          testid="eai-score-meter-card"
          right={<span className="eai-card-right"><Pill tone={st.tone}>{st.label}</Pill><SourceBadge source={execSource} /></span>}
        >
          <div className="eai-meter-head">
            <div className="eai-meter-readout">
              <strong className="tq-num eai-score-value" data-testid="eai-meter-score">{st.abstain ? '—' : f(score, 2)}</strong>
              <span className="eai-score-unit">{st.abstain ? 'no score for this window' : 'times the healthy reference (threshold 1.0)'}</span>
            </div>
            <span className="eai-score-sev">{st.abstain ? 'Severity: not applicable' : `Severity: ${severityOf(reading.edge_severity)}`}</span>
          </div>
          {!st.abstain ? (
            <ScoreMeter
              value={score}
              max={4}
              tone={st.tone}
              label={`Score ${f(score, 2)} against the threshold 1.0`}
              marks={[{ at: 1, label: '1.0 threshold' }, { at: 2, label: '2' }, { at: 4, label: '4' }]}
            />
          ) : (
            <p className="eai-note" data-testid="eai-meter-abstain">{st.note}</p>
          )}
        </Card>
      )}
      <div className="eai-an">
      <div className="eai-an-main">
        {h && !h.available && <AlertPanel tone="warn" title="No score history" role="note" testid="eai-history-unavailable">{h.reason || 'The history is not available.'}</AlertPanel>}
        {h?.available && !rows.length && <Empty>No windows have been scored yet in this session.</Empty>}
        {(!h || rows.length > 0) && (
          <WorkspaceSection
            stepLabel="Neural Trend"
            title="Normalised anomaly score & operating regime"
            helpTerm="reconstruction_error"
            summary="Tracks unfamiliarity relative to the speed-conditioned 1.0 healthy ceiling (hover or use arrow keys for RPM and input quality)."
            compact
          >
            <div>
              <LineChart
                title={<>Normalised anomaly score <TermHelp term="reconstruction_error" /></>}
                description={`Unfamiliarity compared with the healthy reference for the current speed. ${rows.length} window${rows.length === 1 ? '' : 's'}.${model.clipped ? ` Values above ${f(model.maxScore * 1.1, 0)} are cut off at the top edge (largest ${f(model.clipped, 1)}).` : ''}`}
                series={model.score}
                xLabel={`${unit} before the latest window`}
                yLabel="× healthy reference"
                yDomain={[0, model.maxScore * 1.1]}
                yFormat={(v) => `${+v.toFixed(1)}`}
                xFormat={(v) => `${Math.round(v)}`}
                hlines={[{ y: 1, label: 'threshold 1.0', color: 'var(--tq-warn)' }]}
                bands={model.bands}
                tipNotes={stateAt}
                height={230}
                testid="eai-score-chart"
                bandLegend={[{ label: 'Normal', color: 'var(--tq-ok)' }, { label: 'Suspect', color: 'var(--tq-warn)' }, { label: 'Anomaly', color: 'var(--tq-crit)' }, { label: 'Abstained (not running or unavailable)', hatch: true }]}
                right={h?.execution_source && <SourceBadge source={h.execution_source} />}
              />
              <ChartGuide
                title="How to read the Normalised Anomaly Score"
                shows="Window reconstruction error divided by the healthy reference ceiling (1.0) for the active speed regime. Tooltips include RPM and window quality."
                howToRead="The dashed 1.0 line is the healthy ceiling. Shaded bands show Normal, Suspect, and Anomaly periods. Hatched gaps are abstentions (stopped motor or unusable input) and are never treated as healthy."
                reading={latestState ? `${rows.length} plotted windows · latest state: ${latestState.label}.` : 'Waiting for scored windows.'}
                limitations="Measures acoustic unfamiliarity only; it never names a fault or replaces multi-sensor corroboration."
              />
            </div>
            {model.segs.length > 0 && (
              <Card title="Detection timeline" sub="State changes over the plotted period" testid="eai-timeline-card">
                <Timeline segs={model.segs} span={model.span} unit={unit} />
              </Card>
            )}
          </WorkspaceSection>
        )}
      </div>
      <div className="eai-an-side">
        <Card title="Supporting evidence & quick actions" testid="eai-evidence" right={ev?.model_version && <Pill tone="info">{ev.model_version}</Pill>}>
          {!ev ? <Empty loading>Loading…</Empty> : (
            <>
              <p className="eai-statement" data-testid="eai-statement">{ev.statement}</p>
              {ev.label && <p className="eai-fine">{ev.label}</p>}
              <h4 className="eai-h4">Corroboration</h4>
              {(ev.corroboration?.open_incidents || []).length
                ? <ul className="eai-inc">{ev.corroboration.open_incidents.map((i) => <li key={i.signature}><strong>{i.title}</strong><small>{i.signature} · severity {i.severity}</small></li>)}</ul>
                : <p className="eai-fine" data-testid="eai-no-incidents">No open incidents from the other sensors.</p>}
              {ev.corroboration?.note && <p className="eai-fine">{ev.corroboration.note}</p>}
              {(ev.limitations || []).length > 0 && <ul className="eai-lims">{ev.limitations.map((l) => <li key={l}>{l}</li>)}</ul>}
              <h4 className="eai-h4">Quick actions</h4>
              <div className="eai-quick-actions" data-testid="eai-quick-actions">
                <a href="#/workflow" onClick={navHandler('workflow')} className="tq-btn tq-sm tq-primary" data-testid="eai-link-workflow">
                  Diagnostic Workflow <ArrowRight size={12} aria-hidden="true" />
                </a>
                <a href="#/diagnostics" onClick={navHandler('diagnostics')} className="tq-btn tq-sm" data-testid="eai-link-diagnostics">
                  Anomaly Detection <ArrowRight size={12} aria-hidden="true" />
                </a>
              </div>
            </>
          )}
        </Card>
        <Card title={<>Input quality &amp; abstention gates <TermHelp term="abstention" /></>} testid="eai-quality">
          <div className="eai-q"><Pill tone={q.ok ? 'ok' : 'warn'}>{q.label}</Pill></div>
          <p className="eai-fine">
            Abstention gates withhold scores whenever the motor is stopped (&lt;150 RPM), the microphone clips, or features fail validation.
            Dropped windows: {num(reading?.edge_dropped_windows) ? reading.edge_dropped_windows : '—'}. Rejected windows appear as gaps, never as a healthy score.
          </p>
        </Card>
      </div>
      </div>
    </div>
  );
}
