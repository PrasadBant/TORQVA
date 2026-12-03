// Edge AI, Scenarios and the judge walkthrough. Scenarios are SYNTHETIC input scored by the HOST model; the hidden labels only shade the chart.
import React, { useMemo, useState } from 'react';
import { AlertPanel, Card, Empty, Pill } from '../../components/components.jsx';
import { api } from '../../shared/api.js';
import { AdvancedDisclosure, ChartGuide, WorkspaceSection } from '../../shared/IntelligenceWorkspace.jsx';
import { LineChart } from './charts.jsx';
import { useLoad } from './hooks.js';
import { SourceBadge } from './parts.jsx';
import { codeOf, f, num, segments, stateOf } from './vocab.js';

const LEVELS = [['simulation', 'Simulation'], ['historical', 'Historical data'], ['host', 'Host inference'], ['embedded', 'Embedded inference'], ['physical', 'Physically validated']];
// Each step says honestly which kinds of evidence exist today. `physical` is never set: no physical ESP32 demonstration has happened.
export const JUDGE_STEPS = [
  { title: 'Acoustic acquisition', text: 'A microphone window of 1024 samples is the input. Today the window is synthesised from the simulator, or replayed from scenarios. Recorded physical sessions hold only 1 Hz acoustic summaries, no raw audio.', today: 'Simulated input. Historical data has summaries only.', on: ['simulation', 'historical'] },
  { title: 'Feature extraction', text: '22 features describe each window: level, crest factor, zero-crossing rate, kurtosis, centroid, flatness, entropy, roll-off and 14 band energies.', today: 'Runs on the host. The firmware C version is checked against the host version on the laptop; it has not run on the board.', on: ['simulation', 'host'] },
  { title: 'Neural network processing', text: 'A small speed-conditioned autoencoder (449 parameters, INT8) rebuilds the features of a healthy sound.', today: 'Host inference only. The embedded model has not run on an ESP32-S3.', on: ['host'] },
  { title: 'Anomaly scoring', text: 'The rebuild error is divided by the healthy reference for the current speed. 1.0 or more means unfamiliar sound. Four windows in a row make an anomaly.', today: 'Host inference on simulated or synthetic input.', on: ['simulation', 'host'] },
  { title: 'Supporting vibration and electrical evidence', text: 'Other sensors are shown beside the score, not merged into it, so the same cause is not counted twice.', today: 'Simulated in Simulation mode. Vibration, current and temperature are synthetic in the evaluations.', on: ['simulation'] },
  { title: 'Edge telemetry transmission', text: 'The device sends a compact edge frame over the authenticated link. The backend decodes it and tags where the result was produced.', today: 'The frame and its decoding exist in code and tests. No physical device has sent one.', on: [] },
  { title: 'Dashboard visualisation', text: 'This page draws the score, state, signal and evidence, and labels the execution source on every reading.', today: 'Shows simulation and host results.', on: ['simulation', 'host'] },
  { title: 'Existing diagnostic investigation', text: 'The Edge AI result is advisory evidence for the existing diagnostic pages. It never names a fault or a location and never commands the motor.', today: 'Advisory only, in both modes.', on: ['simulation'] },
  { title: 'Neural versus conventional comparison', text: 'The evaluation compares the neural model with fixed limits, statistical and fused methods on frozen test sets. The neural model does not win every comparison.', today: 'Synthetic and simulation test sets only, never real-motor accuracy.', on: ['simulation', 'host'] },
];

function Judges() {
  return (
    <AdvancedDisclosure title="Explain for judges" summary="9 steps, with what is real today" testId="eai-judges">
      <p className="eai-fine" data-testid="eai-judges-status"><strong>Physically validated today: none.</strong> No physical ESP32 demonstration of Edge AI has happened. Each step lists the evidence that exists.</p>
      <ol className="eai-steps">
        {JUDGE_STEPS.map((s, i) => (
          <li key={s.title}>
            <span className="eai-step-n" aria-hidden="true">{i + 1}</span>
            <div>
              <strong>{s.title}</strong>
              <p>{s.text}</p>
              <p className="eai-step-today"><b>Today:</b> {s.today}</p>
              <div className="eai-levels" aria-label={`Evidence level for ${s.title}`}>{LEVELS.map(([k, label]) => <span key={k} className={s.on.includes(k) ? 'is-on' : 'is-off'}>{label}{s.on.includes(k) ? '' : ' (no)'}</span>)}</div>
            </div>
          </li>
        ))}
      </ol>
    </AdvancedDisclosure>
  );
}

function ScenarioRun({ id }) {
  const { data, error, loading } = useLoad(() => api.edgeScenario(id), [id]);
  const model = useMemo(() => {
    const series = data?.series || [];
    const score = [{ id: 'score', label: 'Normalised score', color: 'var(--tq-chart-1)', width: 2, points: series.map((r) => [r.i, stateOf(r.state).abstain || !num(r.score) ? null : r.score]) }];
    const vib = series.some((r) => num(r.vib_rms_g)) ? [{ id: 'vib', label: 'Vibration RMS (synthetic)', color: 'var(--tq-chart-2)', width: 1.8, points: series.map((r) => [r.i, num(r.vib_rms_g) ? r.vib_rms_g : null]) }] : null;
    const rows = series.map((r) => ({ t: r.i, state: r.state, state_code: codeOf(r.state) }));
    const segs = segments(rows);
    const bands = []; let c = 0;
    segs.forEach((s) => {
      const x0 = rows[c].t; c += s.n; const x1 = c < rows.length ? rows[c].t : rows[rows.length - 1].t + 1;
      if (s.code === 3) bands.push({ x0, x1, color: 'var(--tq-warn)', opacity: 0.2 });
      else if (s.code === 4) bands.push({ x0, x1, color: 'var(--tq-crit)', opacity: 0.2 });
      else if (s.code < 2) bands.push({ x0, x1, hatch: true });
    });
    const ranges = (key) => { const out = []; series.forEach((r, i) => { if (r[key]) { const last = out[out.length - 1]; if (last && last[1] === r.i) last[1] = r.i + 1; else out.push([r.i, r.i + 1]); } else if (i < 0) return; }); return out; };
    const lanes = [];
    if (series.some((r) => r.fault_present)) lanes.push({ label: 'Hidden label: fault present (shading only)', color: 'var(--tq-crit)', ranges: ranges('fault_present') });
    if (series.some((r) => r.nuisance)) lanes.push({ label: 'Hidden label: nuisance condition (shading only)', color: 'var(--tq-sim)', ranges: ranges('nuisance') });
    const max = Math.max(2, ...series.map((r) => (num(r.score) ? r.score : 0)));
    const finalState = series.length ? stateOf(series[series.length - 1].state) : null;
    const changes = Math.max(0, segs.length - 1);
    return { score, vib, bands, lanes, max, n: series.length, finalState, changes };
  }, [data]);
  if (loading && !data) return <Empty loading>Running the scenario on the host model…</Empty>;
  if (error) return <AlertPanel tone="warn" title="The scenario could not be run" role="note">{String(error.message || error)}</AlertPanel>;
  if (!data?.available) return <AlertPanel tone="warn" title="Scenario not available" role="note">{data?.reason || 'No result.'}</AlertPanel>;
  return (
    <div className="eai-scn-run" data-testid="eai-scenario-run">
      <div className="eai-scn-head">
        <div><h3>{data.title}</h3><p className="eai-fine">{data.note}</p></div>
        <div className="eai-scn-tags"><Pill tone="info">SYNTHETIC INPUT</Pill><Pill tone="info">HOST MODEL</Pill><SourceBadge source={data.execution_source} /></div>
      </div>
      <div>
        <LineChart
          title="Normalised score per window"
          description={`${model.n} windows scored by ${data.model_version}. ${model.changes} state change${model.changes === 1 ? '' : 's'}; final state ${model.finalState?.label}.`}
          series={model.score}
          xLabel="window"
          yLabel="× healthy reference"
          yDomain={[0, model.max * 1.1]}
          hlines={[{ y: 1, label: 'threshold 1.0', color: 'var(--tq-warn)' }]}
          bands={model.bands}
          lanes={model.lanes}
          height={250 + model.lanes.length * 14}
          testid="eai-scenario-chart"
          xFormat={(v) => `${Math.round(v)}`}
          yFormat={(v) => `${+v.toFixed(1)}`}
          bandLegend={[{ label: 'Suspect', color: 'var(--tq-warn)' }, { label: 'Anomaly', color: 'var(--tq-crit)' }, { label: 'Abstained (rejected window, not healthy)', hatch: true }]}
        />
        <ChartGuide
          title="How to read the Scenario Run Chart"
          shows="Window-by-window host INT8 score against the 1.0 threshold, shaded state zones, hatched abstentions, and hidden generator label lanes below."
          howToRead="The bottom shading lanes reveal hidden fault/nuisance intervals for visual verification only — the model never receives those labels."
          reading={`${model.n} windows · ${model.changes} state change${model.changes === 1 ? '' : 's'} · final state ${model.finalState?.label || '—'}.`}
          limitations="Controlled synthetic input scored by the host INT8 model; not a physical motor or ESP32-S3 bench test."
        />
      </div>
      {model.vib && <LineChart title="Vibration RMS (synthetic)" description="Shown for comparison. It is not an input to the neural model." series={model.vib} xLabel="window" yLabel="g" height={150} xFormat={(v) => `${Math.round(v)}`} yFormat={(v) => f(v, 3)} testid="eai-scenario-vib" />}
      <p className="eai-fine">{data.ground_truth_note}</p>
    </div>
  );
}

export function ScenariosTab() {
  const list = useLoad(() => api.edgeScenarios(), []);
  const [id, setId] = useState(null);
  const items = list.data?.scenarios || [];
  return (
    <div className="eai-scn" data-testid="eai-scenarios">
      <WorkspaceSection
        stepLabel="Controlled Replay"
        title="Synthetic scenario replay & walkthrough"
        summary="Inspect how the host INT8 model scores staged synthetic acoustic trajectories alongside hidden label shading."
        compact
      >
        <AlertPanel tone="info" title="SYNTHETIC INPUT, HOST MODEL" role="note" testid="eai-scn-label">
          {list.data?.label || 'Controlled synthetic scenarios, scored by the host INT8 model.'} Nothing here comes from the physical motor or the ESP32-S3.
        </AlertPanel>
        <div className="eai-scn-grid">
          <Card title="Scenarios" sub="Select one to run it" testid="eai-scn-list">
            {list.loading && <Empty loading>Loading…</Empty>}
            {list.error && <Empty>The scenario list could not be loaded.</Empty>}
            <ul className="eai-scn-items">
              {items.map((s) => (
                <li key={s.id}>
                  <button type="button" aria-pressed={id === s.id} onClick={() => setId(s.id)} data-testid={`eai-scn-${s.id}`}>
                    <strong>{s.title}</strong><small>{s.note}</small>
                  </button>
                </li>
              ))}
            </ul>
          </Card>
          <div className="eai-scn-out">
            {id ? <ScenarioRun id={id} /> : <Card title="Scenario result" testid="eai-scn-empty"><Empty>Select a scenario to run it on the host model and draw the score per window.</Empty></Card>}
          </div>
        </div>
      </WorkspaceSection>
      <Judges />
    </div>
  );
}
