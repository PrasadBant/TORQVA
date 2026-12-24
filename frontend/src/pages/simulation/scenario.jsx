// Scenario Studio (simulation mode): build a scenario (engine, template, initial conditions, stages, faults), load it into the live run, advance the
// backend clock, drive the simulated motor by hand and read the result. Every control maps to a /simulation/* route through the shell's `actions`
// or the editor's own calls; nothing here reaches /device/* or hardware, and the simulated motor's STOP is labelled as such.
// A run starts one way only: "Load into live run" (POST /simulation/scenarios/{id}/run). Time is advanced by the backend clock, never by the browser.
import React, { useMemo, useState } from 'react';
import { FlaskConical, Clock, Activity, Workflow, Box, ListChecks, Gauge, Sliders, Radio, Cpu } from 'lucide-react';
import { Card, Empty, ProvBadge, fmt, canControl, PageHead, SourceTag, LinkButton, Pill, Disclosure, MetricList } from '../../components/components.jsx';
import { getToken } from '../../access/token.js';
import { lifecycle, scenarioText, hasSimOf, title, pipelineStages, STAGE_TONE, STAGE_WORD } from './pipeline.js';
import { ClockControls } from './clock.jsx';
import { MotionPanel } from '../../control/MotionPanel.jsx';
import { simSnapshot } from '../../control/simDriveAdapter.js';
import { ScenarioEditor } from './scenarioEditor.jsx';
import { ParameterTable, useEngine } from './engineLab.jsx';
import { SimError } from './simUi.jsx';
import { engineName } from './engineModel.js';

export { canControl };
// The faults the compatibility engine's mid-run controls accept (schemas.Hypothesis; POST /simulation/controls rejects anything else).
export const FAULTS = ['imbalance', 'looseness', 'overload', 'cooling_failure', 'supply_voltage', 'sensor_fault'];
const API_BASE = (import.meta.env && import.meta.env.VITE_API_BASE_URL) || '';

async function simPost(path, body) {
  const res = await fetch(`${API_BASE}/api/torqva${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${getToken()}` },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const j = await res.json().catch(() => ({}));
    throw new Error(typeof j.detail === 'string' ? j.detail : `HTTP ${res.status}`);
  }
  return res.json();
}

async function simGet(path) {
  const res = await fetch(`${API_BASE}/api/torqva${path}`, {
    headers: { Authorization: `Bearer ${getToken()}` },
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

/** Mid-run interactive controls & isolated virtual peripherals (strictly SIMULATED · software only). */
function MidRunControlsCard({ d, role, actions, stale }) {
  const s = d.status || {};
  const hasSim = hasSimOf(s);
  const ctl = canControl(role);
  const dev = s.device || {};
  const hw = s.sim_hardware || {};
  const dropouts = dev.dropouts || {};
  const [speedInput, setSpeedInput] = useState('1500');
  const [faultPick, setFaultPick] = useState('imbalance');
  const [sevPick, setSevPick] = useState('0.5');
  const [localMsg, setLocalMsg] = useState(null);
  const [localErr, setLocalErr] = useState(null);
  const [pending, setPending] = useState(false);

  const sendControls = async (payload, label) => {
    setPending(true); setLocalErr(null);
    try {
      const fn = actions?.controls || ((b) => simPost('/simulation/controls', b));
      await fn(payload);
      setLocalMsg(`SIMULATED: ${label}`);
    } catch (e) {
      setLocalErr(e?.message || 'Control update failed');
    } finally {
      setPending(false);
    }
  };

  const sendRfid = async (authorized) => {
    setPending(true); setLocalErr(null);
    try {
      const fn = actions?.tapRfid || ((b) => simPost('/simulation/rfid/tap', b));
      const res = await fn({ authorized, tag_id: authorized ? 'SIM-795860dc' : 'SIM-unreg' });
      const act = res?.event?.action || (authorized ? 'TAP' : 'DENIED');
      setLocalMsg(`SIMULATED RC522 tap: ${act} (${authorized ? 'registered key' : 'unregistered key'})`);
    } catch (e) {
      setLocalErr(e?.message || 'RFID simulation failed');
    } finally {
      setPending(false);
    }
  };

  const ledLabels = ['Hall', 'DS18B20', 'ADXL345', 'INA219', 'INMP441'];
  const leds = Array.isArray(hw.sensor_health_leds) ? hw.sensor_health_leds : [];
  const oledLines = Array.isArray(hw.oled?.lines) ? hw.oled.lines : [];
  const bz = hw.buzzer || {};
  const rfidEvents = hw.rfid?.events || [];
  const lastRfid = rfidEvents[rfidEvents.length - 1];
  const disabled = !ctl || !hasSim || stale || pending;

  return (
    <Card title="Mid-run controls & virtual peripherals" id="scn-midrun-h" icon={Sliders} testid="scn-midrun-controls"
      right={<ProvBadge kind="SIMULATED" />} sub="SIMULATED · software only (isolated from physical serial & hardware)">
      {!hasSim ? <Empty>Start a simulation to unlock mid-run speed/load steps, sensor dropouts, and virtual RFID taps.</Empty> : (
        <div className="tq-form">
          <div className="tq-row" role="group" aria-label="Mid-run speed step">
            <span className="tq-small tq-muted">Speed step:</span>
            {[900, 1200, 1500, 1800, 2100].map((rpm) => (
              <button key={rpm} type="button" className="tq-btn" disabled={disabled}
                onClick={() => sendControls({ setpoint_rpm: rpm }, `setpoint -> ${rpm} rpm`)}>{rpm}</button>
            ))}
            <button type="button" className="tq-btn" disabled={disabled}
              onClick={() => sendControls({ setpoint_rpm: 0 }, 'coast stop (0 rpm)')}>0 (Coast)</button>
            <input type="number" min="0" max="3000" step="50" aria-label="Custom setpoint rpm" value={speedInput}
              onChange={(e) => setSpeedInput(e.target.value)} style={{ width: '5.5rem' }} disabled={disabled} />
            <button type="button" className="tq-btn" disabled={disabled}
              onClick={() => sendControls({ setpoint_rpm: Number(speedInput) }, `setpoint -> ${speedInput} rpm`)}>Apply</button>
          </div>

          <div className="tq-row" role="group" aria-label="Mid-run load torque step">
            <span className="tq-small tq-muted">Load torque:</span>
            {[0, 0.03, 0.06, 0.12].map((nm) => (
              <button key={nm} type="button" className="tq-btn" disabled={disabled}
                onClick={() => sendControls({ load_torque_nm: nm }, `load -> ${nm.toFixed(2)} N·m`)}>{nm.toFixed(2)} N·m</button>
            ))}
            <span className="tq-small tq-muted">Cooling:</span>
            {[1.0, 0.4].map((cf) => (
              <button key={cf} type="button" className="tq-btn" disabled={disabled}
                onClick={() => sendControls({ cooling_factor: cf }, `cooling -> ${cf.toFixed(1)}×`)}>{cf.toFixed(1)}×</button>
            ))}
          </div>

          <div className="tq-row" role="group" aria-label="Mid-run fault toggle">
            <select aria-label="Mid-run fault" value={faultPick} onChange={(e) => setFaultPick(e.target.value)} disabled={disabled}>
              {FAULTS.map((x) => <option key={x} value={x}>{title(x)}</option>)}
            </select>
            <input type="number" min="0.05" max="1" step="0.05" aria-label="Mid-run fault severity" value={sevPick}
              onChange={(e) => setSevPick(e.target.value)} style={{ width: '4.5rem' }} disabled={disabled} />
            <button type="button" className="tq-btn" disabled={disabled}
              onClick={() => sendControls({ fault: faultPick, severity: Number(sevPick) }, `injected ${faultPick}`)}>Inject fault</button>
            <button type="button" className="tq-btn" disabled={disabled}
              onClick={() => sendControls({ clear_fault: true }, 'cleared fault')}>Clear fault</button>
          </div>

          <div className="tq-row" role="group" aria-label="Simulated sensor dropouts">
            <span className="tq-small tq-muted">Dropouts (SIMULATED):</span>
            {[['hall', 'Hall'], ['accel', 'ADXL345'], ['acoustic', 'INMP441'], ['temp', 'DS18B20'], ['ina', 'INA219']].map(([k, lbl]) => (
              <button key={k} type="button" className="tq-btn" aria-pressed={!!dropouts[k]} disabled={disabled}
                onClick={() => sendControls({ sensor_dropouts: { [k]: !dropouts[k] } }, `${lbl} dropout ${!dropouts[k] ? 'ON' : 'OFF'}`)}>
                {lbl}: {dropouts[k] ? 'DROP' : 'OK'}
              </button>
            ))}
            <button type="button" className="tq-btn" aria-pressed={!!dev.sound_clipping_test} disabled={disabled}
              onClick={() => sendControls({ sound_clipping_test: !dev.sound_clipping_test }, `INMP441 clipping test ${!dev.sound_clipping_test ? 'ON' : 'OFF'}`)}>
              INMP441 Clipping: {dev.sound_clipping_test ? 'ON' : 'OFF'}
            </button>
          </div>

          <div className="tq-row" role="group" aria-label="Virtual RFID tap">
            <Radio size={14} aria-hidden="true" />
            <span className="tq-small tq-muted">SIMULATED · software only:</span>
            <button type="button" className="tq-btn tq-primary" data-testid="sim-rfid-auth" disabled={disabled} onClick={() => sendRfid(true)}>
              Simulate RFID Tap (Registered · 1500 RPM)
            </button>
            <button type="button" className="tq-btn" data-testid="sim-rfid-denied" disabled={disabled} onClick={() => sendRfid(false)}>
              Simulate RFID Tap (Unregistered · Denied)
            </button>
          </div>

          {(leds.length > 0 || oledLines.length > 0) && (
            <div className="tq-motor-state-grid tq-small" data-testid="sim-peripherals-state">
              <div className="tq-motor-state-item"><span className="tq-muted">Sensor LEDs (SIMULATED)</span>
                <span>{leds.map((v, i) => `${ledLabels[i]}:${v ? 'ON' : 'OFF'}`).join(' · ')}</span></div>
              <div className="tq-motor-state-item"><span className="tq-muted">Virtual OLED (SIMULATED)</span>
                <span className="tq-num">{oledLines.join(' | ') || '—'}</span></div>
              <div className="tq-motor-state-item"><span className="tq-muted">Virtual Buzzer (visual only)</span>
                <span>{bz.active ? `ACTIVE (${bz.pattern})` : 'IDLE'}</span></div>
              <div className="tq-motor-state-item"><span className="tq-muted">Last Virtual RFID</span>
                <span>{lastRfid ? `${lastRfid.action} (${lastRfid.authorized ? 'registered' : 'denied'}, ${lastRfid.reason})` : 'none'}</span></div>
            </div>
          )}
          {localMsg && <p className="tq-small tq-muted" role="status">{localMsg}</p>}
          {localErr && <p className="tq-scn-err" role="alert">{localErr}</p>}
        </div>
      )}
    </Card>
  );
}


const finite = (v) => typeof v === 'number' && Number.isFinite(v);
const cap = (x) => (x ? x[0].toUpperCase() + x.slice(1) : x);

/** The current simulation as the backend reports it. */
function SimState({ d, life }) {
  const s = d.status || {};
  const hasSim = hasSimOf(s);
  const sc = s.scenario || {};
  const eng = s.engine || null;
  return (
    <div className="tq-motor-state-box" data-testid="sim-state">
      <div className="tq-motor-state-header">
        <span className="tq-motor-state-label">Current simulation</span>
        <strong className={`tq-motor-state-value ${life.key === 'running' ? 'running' : life.key === 'paused' || life.key === 'ready' ? 'stopped' : ''}`}>{life.label}</strong>
      </div>
      {!hasSim ? <Empty>No simulation is loaded. Pick a scenario in the editor and press Load into live run.</Empty> : (
        <div className="tq-motor-state-grid">
          <div className="tq-motor-state-item"><span className="tq-muted">Simulation time</span><strong className="tq-num">{fmt(s.t, 0)} s</strong></div>
          <div className="tq-motor-state-item"><span className="tq-muted">Scenario</span><strong>{scenarioText(sc)}</strong></div>
          <div className="tq-motor-state-item"><span className="tq-muted">Engine</span><span data-testid="sim-engine">{eng ? `${eng.label || engineName(eng.mode)}${eng.version ? ` · ${/^\d/.test(String(eng.version)) ? `v${eng.version}` : eng.version}` : ''}` : 'not reported'}</span></div>
          <div className="tq-motor-state-item"><span className="tq-muted">Setpoint (simulated)</span><strong className="tq-num">{fmt(s.drive?.requested_rpm ?? s.device?.setpoint_rpm, 0)} rpm</strong></div>
          <div className="tq-motor-state-item"><span className="tq-muted">Seed</span><span className="tq-num">{sc.seed ?? '—'}</span></div>
          <div className="tq-motor-state-item"><span className="tq-muted">Human approval</span><span>{sc.human_approval_required ? 'required' : 'automatic in simulation'}</span></div>
        </div>)}
    </div>
  );
}

/** Plain-language description of the run the backend reports, and where to follow it. */
function RunDescription({ d, go }) {
  const s = d.status || {};
  const sc = s.scenario || {};
  if (!hasSimOf(s)) return <Empty>No simulation is loaded yet. Pick a scenario in the editor, load it, then press Run.</Empty>;
  const faults = Array.isArray(s.faults) ? s.faults : [];
  return (
    <div className="tq-scn-desc" data-testid="scn-description">
      <p>{sc.name ? <><strong>{sc.name}</strong>{sc.description ? `: ${sc.description}` : ''}</> : !sc.fault ? 'Healthy run: no fault is scheduled.' : <>{cap(title(sc.fault))} at severity {fmt(sc.severity, 2)}, scheduled at t = {sc.inject_after_s} s.</>}</p>
      <ul className="tq-scn-facts">
        {faults.length > 0 && <li>{faults.length} fault(s) scheduled: {faults.map((f) => `${title(f.kind)} from t = ${fmt(f.start_s, 0)} s`).join('; ')}.</li>}
        <li>{sc.human_approval_required ? 'Proposed actions wait for an analyst decision on the Action Recommendations page.' : 'Proposed actions are applied without an approval step (simulation only).'}</li>
        <li>Seed {sc.seed ?? '—'}: the same seed and scenario reproduce this run at any clock rate.</li>
      </ul>
      {go && (
        <div className="tq-scn-links">
          <LinkButton onClick={() => go('workflow')} testid="scn-go-workflow">Follow it in the Diagnostic Workflow</LinkButton>
          <LinkButton onClick={() => go('twin')} testid="scn-go-twin">See it on the Digital Twin</LinkButton>
        </div>)}
    </div>
  );
}

/** Optional engineering detail: the engine's parameters with their provenance. Loaded only when the disclosure is first opened. */
function AdvancedEngineering() {
  const [shown, setShown] = useState(false);
  return (
    <details className="tq-disclosure" data-testid="scn-advanced" onToggle={(e) => { if (e.currentTarget.open) setShown(true); }}>
      <summary><span className="tq-disclosure-title">Advanced engineering settings</span><span className="tq-disclosure-meta">motor parameters and where each value comes from</span></summary>
      <div className="tq-disclosure-body">{shown && <AdvancedBody />}</div>
    </details>
  );
}
function AdvancedBody() {
  const { engine, error, loading } = useEngine();
  return (
    <>
      <p className="tq-small tq-muted">What you can change per run (supply, ambient, load, noise, seed) is under Initial conditions in the editor. The table below is the motor model itself; no value is a manufacturer specification.</p>
      {loading && <Empty loading>Loading the engine parameters…</Empty>}
      {error && <SimError error={error} what="Reading the engine" />}
      {engine && <ParameterTable parameters={engine.parameters} />}
    </>
  );
}

// The run's result in the order an analyst asks about it, each line the pipeline's own stage summary (pipelineStages); trends live in Live Monitor.
const RESULT_ROWS = [['c1', 'Detected anomaly'], ['hyp', 'Likely cause'], ['c2', 'Predicted outcome'], ['c3', 'Recommended action'], ['c5', 'After the action']];

/** What happened in this run: latest simulated readings, then detection → cause → prediction → recommendation → outcome. */
function RunResults({ d, stale, go }) {
  const s = d.status || {}; const w = s.last_window;
  const ok = hasSimOf(s) && w && w.valid !== false && !stale;
  const v = (x, dg) => (ok && finite(x) ? fmt(x, dg) : null);
  const { stages } = pipelineStages(d);
  const by = Object.fromEntries(stages.map((x) => [x.key, x]));
  return (
    <Card title="Run results" id="scn-res-h" icon={ListChecks} testid="scn-results" right={<ProvBadge kind="SIMULATED" />}
      foot={go ? <LinkButton onClick={() => go('live')} testid="scn-go-live">Trends in Live Monitor</LinkButton> : null}>
      <MetricList label="Latest simulated readings" testid="scn-readings" items={[
        { key: 'rpm', label: 'Speed', value: v(w?.rpm, 0), unit: 'rpm' },
        { key: 'cur', label: 'Current', value: v(w?.current, 2), unit: 'A' },
        { key: 'hous', label: 'Housing temperature', value: v(w?.housing, 1), unit: '°C' },
        { key: 'vib', label: 'Vibration RMS', value: v(w?.vib_rms, 3), unit: 'g' },
      ].map((m) => ({ ...m, prov: 'SIMULATED', missingText: 'UNAVAILABLE' }))} />
      <dl className="tq-scn-review tq-mt" data-testid="scn-outcome">
        {RESULT_ROWS.map(([k, label]) => by[k] && (
          <div key={k}><dt>{label}</dt><dd><Pill tone={STAGE_TONE[by[k].state]}>{STAGE_WORD[by[k].state]}</Pill> {by[k].summary}</dd></div>))}
      </dl>
    </Card>
  );
}


/** The Scenario Studio page (simulation mode). */
export function ScenarioPage({ d, role, actions, running, busy, error, stale, stepSeconds = 5, go }) {
  const s = d.status || {};
  const ctl = canControl(role);
  const life = lifecycle(d, running, stale);
  const eng = s.engine || null;
  // Direct Manual Control in Simulation mode: the same panel as the physical page, fed by the simulation status (see control/simDriveAdapter.js).
  const driveStream = useMemo(() => ({ snap: simSnapshot(d.status), commands: [], refresh: () => {}, ws: undefined, unreachable: !!stale }), [d.status, stale]);   // no stream here: the status is polled
  return (
    <div className="tq-scn-page" data-testid="scenario-page">
      <PageHead title="Scenario Studio" sub="Build a scenario, load it into the live run, drive it and review it." right={<SourceTag kind="SIMULATED" />} />
      <p className="tq-scn-simnote" role="note"><FlaskConical size={15} aria-hidden="true" /><span><strong>SIMULATED.</strong> Every control and value here belongs to the software simulator{eng ? ` (${eng.label || engineName(eng.mode)})` : ''}. No physical motor is connected or commanded.</span></p>
      <SimError error={error} what="This action" />
      <div className="tq-scn-layout">
        <div className="tq-scn-config tq-stack">
          <ScenarioEditor role={role} actions={actions} stale={stale} busy={busy} />
          <AdvancedEngineering />
        </div>
        <div className="tq-scn-results tq-scn-live" id="scn-s6">
          <Card title="Simulation status" id="scn-status-h" icon={Gauge} right={<ProvBadge kind="SIMULATED" />} testid="scn-status" sub="As the backend reports it">
            <SimState d={d} life={life} />
            <ClockControls d={d} role={role} actions={actions} busy={busy} stale={stale} stepSeconds={stepSeconds} life={life} />
          </Card>
          <MotionPanel mode="SIMULATION" stream={driveStream} role={role} simDrive={actions.drive} simStop={actions.stop} />
          <Disclosure summary="Mid-run environment controls and virtual peripherals" meta="load, cooling, sensor dropouts, RFID taps" testid="scn-midrun-disc">
            <MidRunControlsCard d={d} role={role} actions={actions} stale={stale} />
          </Disclosure>
        </div>
        <div className="tq-scn-results tq-scn-review-col">
          <RunResults d={d} stale={stale} go={go} />
          <Card title="Scenario description" id="scn-desc-h" icon={Activity}>
            <RunDescription d={d} go={go} />
          </Card>
          <Disclosure summary="What happens next" meta="how a run moves through the pipeline">
            <ul className="tq-scn-facts">
              <li><Workflow size={13} aria-hidden="true" /> Anomaly Detection scores each simulated window; a persistent anomaly opens an incident that the Diagnostic Workflow follows through tests, prediction and decision.</li>
              <li><Box size={13} aria-hidden="true" /> The Digital Twin shows the simulated readings on the rig model and, from the ground truth, the part an active fault applies to.</li>
              <li><Cpu size={13} aria-hidden="true" /> For parameter sweeps, datasets and evaluations, use the Engineering Lab in the Lab page.</li>
              <li><FlaskConical size={13} aria-hidden="true" /> For blind, recorded and repeatable runs, use the Lab.</li>
            </ul>
          </Disclosure>
        </div>
      </div>
    </div>
  );
}
