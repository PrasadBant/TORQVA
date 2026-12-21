// Simulation clock controls (Simulation Engine V2, docs/architecture/SIMULATION_ENGINE.md sections 6 and 7).
// Virtual time is advanced by the BACKEND clock; this file only sends clock actions (POST /simulation/clock) and shows what the backend
// reports. The simulated motor is driven from the one Direct Manual Control panel (control/MotionPanel.jsx, mode SIMULATION); there is no
// second drive panel. Nothing here calls /device/* or touches a serial port.
import React, { useEffect, useState } from 'react';
import { Play, Pause, RotateCcw, StepForward } from 'lucide-react';
import { fmt, canControl } from '../../components/components.jsx';
import { hasSimOf } from './pipeline.js';
import { finite } from './simUi.jsx';

// Requested rates (backend RATES). 0 is "as fast as the machine allows".
export const RATES = [1, 2, 5, 10, 20, 50, 0];
export const rateLabel = (r) => (r === 0 ? 'Max' : `${r}x`);

/** The clock the backend reports in /status, or null (an older backend reports none). */
export const clockOf = (d) => d?.status?.clock || null;

/** Requested vs achieved rate in words. Never claims a rate the machine did not reach. */
export function rateReport(clock) {
  if (!clock) return { requested: '—', achieved: 'not reported', slow: false, text: null };
  const req = finite(clock.rate) ? clock.rate : null;
  const ach = finite(clock.achieved_rate) ? clock.achieved_rate : null;
  const requested = req === null ? '—' : req === 0 ? 'Max (as fast as the machine allows)' : `${req}x`;
  const achieved = ach === null ? 'not measured' : `${fmt(ach, ach >= 10 ? 0 : 1)}x`;
  const slow = req !== null && req > 0 && ach !== null && clock.state === 'RUNNING' && ach < req * 0.9;
  return { requested, achieved, slow, text: slow ? `The machine reached ${achieved}, not the requested ${req}x. Simulated time is correct; it is only slower than asked.` : null };
}

/** Run, Pause, Step, Reset and the rate of the backend clock, with virtual time against the achieved rate. */
export function ClockControls({ d, role, actions, busy, stale, stepSeconds = 5, life }) {
  const s = d.status || {};
  const hasSim = hasSimOf(s);
  const clock = clockOf(d);
  const running = clock?.state === 'RUNNING';
  const ctl = canControl(role);
  const [rate, setRate] = useState(finite(clock?.rate) ? clock.rate : 5);
  useEffect(() => { if (finite(clock?.rate)) setRate(clock.rate); }, [clock?.rate]);
  const off = !ctl || !hasSim || stale || busy || !actions.clock;
  const rep = rateReport(clock);
  const t = finite(clock?.t) ? clock.t : finite(s.t) ? s.t : null;
  const ended = !running && t !== null && finite(clock?.duration_s) && t >= clock.duration_s;
  const wallEq = t !== null && finite(clock?.achieved_rate) && clock.achieved_rate > 0 ? t / clock.achieved_rate : null;
  const pickRate = (v) => {
    const r = Number(v);
    setRate(r);
    if (running) actions.clock?.({ action: 'run', rate: r });         // a running clock changes rate at once; a paused one applies it on Run
  };
  return (
    <div data-testid="sim-clock">
      <div className="tq-row tq-scn-run" role="group" aria-label="Simulation time">
        {running
          ? <button type="button" className="tq-btn" onClick={() => actions.clock({ action: 'pause' })} disabled={off}><Pause size={14} aria-hidden="true" /> Pause</button>
          : <button type="button" className="tq-btn tq-primary" onClick={() => actions.clock({ action: 'run', rate })} disabled={off}><Play size={14} aria-hidden="true" /> Run</button>}
        <button type="button" className="tq-btn" onClick={() => actions.clock({ action: 'step', steps: stepSeconds })} disabled={off || running}
          title={running ? 'Pause first: time is already advancing' : undefined}><StepForward size={14} aria-hidden="true" /> Step {stepSeconds} s</button>
        <button type="button" className="tq-btn" onClick={() => actions.clock({ action: 'reset' })} disabled={off} title="Back to t = 0 with the same scenario"><RotateCcw size={14} aria-hidden="true" /> Reset</button>
        <label className="tq-inline">Rate
          <select aria-label="Simulation rate" value={rate} onChange={(e) => pickRate(e.target.value)} disabled={off} data-testid="sim-rate">
            {RATES.map((r) => <option key={r} value={r}>{rateLabel(r)}</option>)}
          </select></label>
      </div>
      <dl className="tq-sx-kv tq-mt" data-testid="sim-clock-readout">
        <div><dt>Clock</dt><dd><strong>{clock ? clock.state : hasSim ? 'not reported' : 'IDLE'}</strong></dd></div>
        <div><dt>Virtual time</dt><dd><strong className="tq-num">{t === null ? '—' : `${fmt(t, 0)} s`}</strong></dd></div>
        <div><dt>Requested rate</dt><dd>{rep.requested}</dd></div>
        <div><dt>Achieved rate</dt><dd className="tq-num" data-testid="sim-achieved">{rep.achieved}</dd></div>
        <div><dt>Wall-clock equivalent</dt><dd className="tq-num">{wallEq === null ? '—' : `about ${fmt(wallEq, 0)} s (derived: virtual time ÷ achieved rate)`}</dd></div>
        {finite(clock?.steps_total) && <div><dt>Windows run</dt><dd className="tq-num">{clock.steps_total}</dd></div>}
      </dl>
      {rep.text && <p className="tq-sx-warn tq-small tq-mt" role="status" data-testid="sim-rate-slow">{rep.text}</p>}
      {ended && <p className="tq-callout info tq-small tq-mt" role="status" data-testid="sim-ended">The scenario reached its duration ({fmt(clock.duration_s, 0)} s): time stops here. Reset runs it again from t = 0; Scenario Studio loads another.</p>}
      <p className="tq-muted tq-small">{life?.detail} STOP (Direct Manual Control, below) stops the simulated motor only.{!ctl ? ` Your role (${role}) can press STOP only.` : ''}</p>
    </div>
  );
}
