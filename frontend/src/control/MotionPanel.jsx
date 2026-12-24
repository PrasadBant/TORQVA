import React, { useRef, useState } from 'react';
import { Octagon, Play, SlidersHorizontal } from 'lucide-react';
import { api } from '../shared/api.js';
import { Card, ErrorBox, Pill, ProvBadge, fmt, title } from '../components/components.jsx';
import { STATE_TONE, ago, getOperatingMode, readingOf, transportOf } from '../telemetry/devicePresentation.js';
import { fromSimResponse, toSimBody } from './simDriveAdapter.js';
import { simErrorText } from '../pages/simulation/simErrors.js';

// Plain wording for any remaining error codes.
const REASON_TEXT = {
  RPM_OUT_OF_RANGE: 'the requested speed must be a valid non-negative number',
  DUTY_OUT_OF_RANGE: 'the requested PWM duty must be in 0–100%',
  RAMP_OUT_OF_RANGE: 'the requested ramp must be at least 0.001%/s',
  TEST_ACTIVE: 'a firmware test is running: stop it first',
  NOT_IN_HARDWARE_CONTROL: 'the board is not in hardware-control mode',
};
export const reasonText = (r) => REASON_TEXT[r] || r;

/** Direct Manual Control: the ONE manual motor-control surface, in both modes. Connection and STOP first, followed by state and operating controls.
 *  Physical mode (default): every request goes to /device/commands -> firmware; fully direct operator control.
 *  Simulation mode (`mode="SIMULATION"`): every request goes to POST /simulation/drive -> the simulated device and never to /device/*; `stream.snap`
 *  is then the simulation snapshot built by simSnapshot(). The transport is chosen from the explicit mode AT SEND TIME (modeRef), a command is sent
 *  once and never retried or queued, and a result that arrives after the mode changed is not shown against the other mode. */
export function MotionPanel({ stream, role, mode = 'PHYSICAL', simDrive = null, simStop = null }) {
  const { snap, commands } = stream;
  const simulated = mode === 'SIMULATION';
  const modeRef = useRef(mode);
  modeRef.current = mode;
  const [duty, setDuty] = useState(mode === 'SIMULATION' ? '20' : '0');
  const [rpm, setRpm] = useState('1200');
  const [modeBusy, setModeBusy] = useState(false);
  const [rampUp, setRampUp] = useState('');
  const [rampDown, setRampDown] = useState('');
  const [busy, setBusy] = useState(false);
  const [stopBusy, setStopBusy] = useState(false);   // STOP has its own in-flight state: a pending START or speed request never holds STOP back
  const [err, setErr] = useState(null);
  const [last, setLastAnswer] = useState(null);
  // The "last command" is the one sent last, not the one answered last: a slow answer to a speed request must not cover a STOP that was sent after it.
  const sent = useRef(0); const shownSeq = useRef(0);
  const setLast = (seq, res) => { if (seq >= shownSeq.current) { shownSeq.current = seq; setLastAnswer(res); } };
  const operator = !role || role === 'operator' || role === 'admin';
  const connected = !stream.unreachable && snap?.connection && !['DISCONNECTED', 'ERROR'].includes(snap.connection);
  const fresh = connected && snap.telemetry_fresh;
  const [localMode, setLocalMode] = useState(null);
  const om = getOperatingMode(snap, localMode);
  const { regularMaxRpm, extendedMaxRpm } = om;
  const maxDuty = 100;
  const maxRpm = om.maxRpm;
  const pwmOptions = [80, 90, 100];
  const requestedRpmNum = Number(rpm);
  const targetTierLabel = !Number.isFinite(requestedRpmNum) || rpm === '' || requestedRpmNum < 0
    ? 'Invalid'
    : 'Direct';
  const targetTierTone = targetTierLabel === 'Direct' ? 'ok' : 'off';

  // The single transport switch. `body` is always the physical shape; the simulation branch translates it at the adapter seam.
  const dispatch = async (body) => {
    const via = modeRef.current;
    if (via === 'SIMULATION') return { ...fromSimResponse(await (simDrive || api.simDrive)(toSimBody(body)), body), _via: via };
    const res = await api.deviceCommand(body);
    return res ? { ...res, _via: via } : res;
  };

  const send = (body) => async () => {
    const seq = ++sent.current;
    setBusy(true);
    setErr(null);
    try {
      setLast(seq, await dispatch(body));
    } catch (e) {
      setErr(e);
    } finally {
      setBusy(false);
      stream.refresh();
    }
  };

  // Mode switch: a pure configuration change. It never starts or accelerates the motor and needs no approval step.
  const selectMode = async (mode) => {
    if (mode === om.mode || modeBusy) return;
    const seq = ++sent.current;
    setModeBusy(true);
    setErr(null);
    try {
      const res = await dispatch({ action: 'SET_OPMODE', mode });
      setLast(seq, res);
      if (!res?.state || !['REJECTED', 'FAILED'].includes(res.state)) setLocalMode(mode);
    } catch (e) {
      setErr(e);
    } finally {
      setModeBusy(false);
      stream.refresh();
    }
  };

  const sendStop = async () => {
    const seq = ++sent.current;
    setStopBusy(true);
    setErr(null);
    try {
      // A viewer may not use the operator drive route; their STOP goes through the existing stop route (simulation only).
      if (modeRef.current === 'SIMULATION' && !operator && simStop) { await simStop(); setLast(seq, null); } else setLast(seq, await dispatch({ action: 'STOP' }));
    } catch (e) {
      setErr(e);
    } finally {
      setStopBusy(false);
      stream.refresh();
    }
  };

  const lastHere = last && last._via === mode ? last : null;       // a result from the other transport is never shown here
  const rec = (lastHere && (commands || []).find((c) => c.id === lastHere.id)) || lastHere;
  const cmdSt = snap?.command_status || null;
  const rfidNewer = !!(cmdSt && cmdSt.channel === 'rfid' && (!rec || (cmdSt.updated_unix || 0) >= (rec.created_unix || 0)));
  const shownCmd = rfidNewer ? {
    id: 'RFID',
    action: cmdSt.action,
    state: cmdSt.acknowledgement === 'REJECTED' ? 'REJECTED' : (cmdSt.execution_state || 'EXECUTED'),
    ack_reason: cmdSt.reason,
    reasons: cmdSt.acknowledgement === 'REJECTED' && cmdSt.reason ? [cmdSt.reason] : [],
    source: cmdSt.source,
    requested_rpm: cmdSt.requested_rpm,
  } : rec;
  const vals = snap?.values || {};
  const motor = stream.unreachable ? 'BACKEND UNREACHABLE' : snap?.connection === 'CONNECTING' ? 'CONNECTING' : !connected ? (simulated ? 'NO SIMULATION LOADED' : 'DEVICE OFFLINE')
    : !fresh ? 'TELEMETRY TIMEOUT' : snap.drive === 'IDLE' ? 'STOPPED' : snap.drive ? 'DRIVE ACTIVE' : 'UNKNOWN';
  const running = motor === 'DRIVE ACTIVE';
  const rpmMeasured = fresh && !vals.rpm?.stale ? readingOf(vals.rpm) : null;
  const rpmFeedbackAvailable = Number.isFinite(rpmMeasured);
  const dutyBad = duty === '' || !(Number(duty) >= 0 && Number(duty) <= maxDuty);
  const value = (key, decimals, unit, unavailable = 'Unavailable') => {
    const reading = fresh && !vals[key]?.stale ? readingOf(vals[key]) : null;
    return Number.isFinite(reading) ? `${fmt(reading, decimals)} ${unit}` : unavailable;
  };
  const rpmValidityLabel = !fresh
    ? 'UNAVAILABLE'
    : vals.rpm?.stale
      ? 'STALE'
      : vals.rpm?.origin === 'unavailable' || !vals.rpm
        ? 'UNAVAILABLE'
        : vals.rpm?.valid
          ? 'VALID'
          : 'INVALID';
  const rpmValidityTone = rpmValidityLabel === 'VALID' ? 'ok' : rpmValidityLabel === 'STALE' ? 'warn' : 'off';
  const targetRpmNum = fresh && !vals.setpoint?.stale && readingOf(vals.setpoint) !== null
    ? readingOf(vals.setpoint)
    : (fresh && Number.isFinite(cmdSt?.requested_rpm) ? cmdSt.requested_rpm : null);
  const targetRpmText = Number.isFinite(targetRpmNum) ? `${fmt(targetRpmNum, 0)} rpm` : 'Unavailable';
  const rpmErrorNum = fresh && snap?.drive === 'CLOSED_LOOP' && rpmFeedbackAvailable && Number.isFinite(targetRpmNum)
    ? (Number.isFinite(cmdSt?.rpm_error) ? cmdSt.rpm_error : (targetRpmNum - rpmMeasured))
    : null;
  const rpmErrorText = Number.isFinite(rpmErrorNum)
    ? `${rpmErrorNum > 0 ? '+' : ''}${fmt(rpmErrorNum, 0)} rpm`
    : 'Unavailable';
  const controlModeLabel = fresh ? (snap?.drive || cmdSt?.control_mode || 'UNKNOWN') : 'UNAVAILABLE';
  const cmdSourceLabel = cmdSt?.source && cmdSt.source !== 'None'
    ? cmdSt.source
    : (rec ? `Website (${rec.requested_by || 'operator'})` : (snap?.stop_reason === 'LOCAL_RFID_STOP' ? 'RFID key' : 'None'));
  const cmdAckLabel = cmdSt?.acknowledgement && cmdSt.acknowledgement !== 'NONE'
    ? `${cmdSt.acknowledgement}${cmdSt.reason ? ` (${cmdSt.reason})` : ''}`
    : (rec ? `${rec.state}${rec.ack_reason ? ` (${rec.ack_reason})` : ''}` : 'None');
  const execStatusLabel = cmdSt?.execution_status
    || (running ? (snap.drive === 'CLOSED_LOOP' ? (rpmFeedbackAvailable ? 'Closed-loop tracking' : 'Waiting for Hall RPM feedback') : 'Active (OPEN_LOOP)') : connected ? 'Stopped (IDLE)' : 'Unknown');          // no link: nobody can say that the motor is stopped
  const dutyVal = fresh && !vals.duty?.stale ? readingOf(vals.duty) : null;
  const effMaxDuty = Number.isFinite(cmdSt?.max_duty_pct) ? cmdSt.max_duty_pct : maxDuty;
  const pwmSaturated = Boolean(
    running && snap?.drive === 'CLOSED_LOOP' && fresh && (
      cmdSt?.pwm_saturated ||
      (rpmFeedbackAvailable && Number.isFinite(rpmErrorNum) && rpmErrorNum > Math.max(40, 0.03 * (targetRpmNum || 0)) && dutyVal !== null && dutyVal >= effMaxDuty - 0.5)
    )
  );

  return (
    <Card title="Direct Manual Control" id="p-motion" icon={SlidersHorizontal} className="tq-mon-motion" testid={simulated ? 'sim-manual-control' : undefined}
      sub={simulated ? 'Direct operator control of the SIMULATED motor. No physical motor is commanded.' : 'Direct operator motor control.'}
      right={<>{simulated && <ProvBadge kind="SIMULATED" />}<Pill tone={running ? 'ok' : motor === 'STOPPED' ? 'info' : 'off'}>{motor}</Pill></>}>
      {/* Connection status precedes the primary controls. */}
      <div className="tq-row tq-small">
        <Pill tone={stream.unreachable ? 'crit' : stream.ws === 'open' ? 'ok' : 'off'}>
          {stream.unreachable ? 'Backend unreachable' : stream.ws === 'open' ? 'Backend live stream' : stream.ws === 'connecting' ? 'Connecting to backend stream' : 'Backend status checks'}
        </Pill>
        <Pill tone={fresh ? 'ok' : connected && !simulated ? 'warn' : 'off'}>{simulated ? (connected ? 'Simulated device (software only)' : 'No simulation loaded')
          : fresh ? `ESP32 link live${transportOf(snap) ? ` (${transportOf(snap)})` : ''}` : connected ? 'ESP32 link: telemetry stale' : 'ESP32 link unavailable'}</Pill>
        {fresh && snap.last_rx_unix != null && <span>Last received {ago(snap.last_rx_unix)}</span>}
      </div>
      {/* Operating mode: minimal segmented control. Switching is configuration only; it never starts or accelerates the motor. */}
      <div className="tq-row tq-small" style={{ alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }} data-testid="opmode-bar">
        <span className="tq-muted">Operating mode</span>
        <div role="radiogroup" aria-label="Operating mode" style={{ display: 'inline-flex', border: '1px solid var(--tq-border, #3a4152)', borderRadius: 6, overflow: 'hidden' }}>
          {[['REGULAR', `Regular · 0–${regularMaxRpm} rpm`], ['EXTENDED', `Extended · ${extendedMaxRpm} rpm`]].map(([m, label]) => (
            <button key={m} type="button" role="radio" aria-checked={om.mode === m} data-testid={`mode-${m.toLowerCase()}`}
              className={`tq-btn tq-small${om.mode === m ? ' tq-primary' : ' tq-ghost'}`}
              style={{ borderRadius: 0, margin: 0 }}
              disabled={!operator || !connected || modeBusy || stopBusy}
              onClick={() => selectMode(m)}>{label}</button>
          ))}
        </div>
        <span className="tq-muted" data-testid="opmode-note">
          Direct mode: 0–100% PWM and direct RPM commands are enabled in all modes.
        </span>
      </div>
      {/* 2. STOP: enabled whenever the device is connected, for every signed-in role */}
      <div className="tq-motion-stop-bar">
        <button
          type="button"
          className="tq-btn tq-danger tq-stop-prominent"
          disabled={!connected || stopBusy}
          onClick={sendStop}
          data-testid="btn-stop"
          aria-label="Stop motor"
        >
          <Octagon size={18} aria-hidden="true" />
          <span>STOP MOTOR</span>
        </button>
      </div>
      {simulated
        ? <p className="tq-stop-note">{connected ? 'STOP stops the simulated motor only. It is available to all signed-in roles.' : 'STOP cannot be delivered: no simulation is loaded.'}</p>
        : connected ? <p className="tq-stop-note">STOP is available to all signed-in roles while the device is connected.</p>
          : <p className="tq-stop-note">STOP cannot be delivered: device is disconnected.</p>}

      <div className="tq-motor-state-box" data-testid="motor-state">
        <div className="tq-motor-state-header">
          <span className="tq-motor-state-label">Motor State</span>
          <strong className={`tq-motor-state-value ${motor.toLowerCase()}`}>
            {motor}{running && snap.drive ? ` (${snap.drive})` : ''}
          </strong>
        </div>
        <div className="tq-motor-state-grid">
          <div className="tq-motor-state-item">
            <span className="tq-muted">Command Source</span>
            <strong data-testid="cmd-source">{cmdSourceLabel}</strong>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">Control Mode</span>
            <strong data-testid="ctrl-mode">{controlModeLabel}</strong>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">Target RPM</span>
            <strong data-testid="target-rpm">{targetRpmText}</strong>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">Actual Measured RPM</span>
            <strong data-testid="actual-rpm">{value('rpm', 0, 'rpm', 'RPM feedback unavailable')}</strong>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">RPM Error (Target - Actual)</span>
            <strong className="tq-num" data-testid="rpm-error">{rpmErrorText}</strong>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">Actual PWM Duty</span>
            <span>
              <strong className="tq-num" data-testid="applied-pwm">{value('duty', 1, '%')}</strong>
              {pwmSaturated && <span style={{ marginLeft: '6px' }} data-testid="pwm-sat-pill"><Pill tone="warn">SATURATED ({fmt(effMaxDuty, 0)}% cap)</Pill></span>}
            </span>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">Feedback Validity</span>
            <span data-testid="rpm-validity-pill"><Pill tone={rpmValidityTone}>{rpmValidityLabel}</Pill></span>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">Command Acknowledgement</span>
            <strong data-testid="cmd-ack">{cmdAckLabel}</strong>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">Execution Status</span>
            <strong data-testid="cmd-exec-status">{execStatusLabel}</strong>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">Requested PWM</span>
            <strong>{fresh && snap.drive === 'CLOSED_LOOP' ? 'RPM mode (FF + PI)' : value('pwm_req', 1, '%')}</strong>
          </div>
          <div className="tq-motor-state-item">
            <span className="tq-muted">Drive Direction</span>
            <span>Forward Only (Unidirectional)</span>
          </div>
        </div>
      </div>
      {running && snap.drive === 'CLOSED_LOOP' && !rpmFeedbackAvailable && (
        <p className="tq-callout warn tq-small" role="status" data-testid="rpm-feedback-warning">
          {cmdSt?.feedback_limitation || `Target speed ${value('setpoint', 0, 'rpm')} requested (CLOSED_LOOP), but valid Hall RPM feedback is unavailable — target speed is unverified.`}
        </p>
      )}
      {pwmSaturated && (
        <p className="tq-callout warn tq-small" role="status" data-testid="pwm-saturation-warning">
          {cmdSt?.saturation_reason || `Controller saturated at ${fmt(effMaxDuty, 1)}% max PWM of the active mode — requested ${targetRpmText} cannot be reached under current electrical/duty limits (measuring ${value('rpm', 0, 'rpm')}).`}
        </p>
      )}

      {motor === 'STOPPED' && snap.stop_reason && snap.stop_reason !== 'NONE' && <p>Stopped by {title(snap.stop_reason)}</p>}
      {/* Information only: the controls stay enabled. A command sent now is refused by the backend ("device not connected", shown below) and is never queued or replayed. */}
      {!connected && operator && simulated && (
        <p className="tq-muted tq-small" role="status" data-testid="motion-offline-note">
          No simulation is loaded. A command sent now is refused by the backend and nothing is queued: load a scenario in Scenario Studio first.
        </p>
      )}
      {!connected && operator && !simulated && (
        <p className="tq-muted tq-small" role="status" data-testid="motion-offline-note">
          No device is connected. The controls stay enabled, but a command sent now is not delivered, and nothing is queued: it will not run when the device reconnects.
        </p>
      )}
      <div className="tq-motion-controls-grid">
        {/* CARD 1: DUTY CYCLE (OPEN LOOP) FIRST */}
        <div className="tq-control-card">
          <div className="tq-control-card-header">
            <strong>Duty cycle (open loop) — Direct Manual Control</strong>
            <span className="tq-muted" data-testid="pwm-capability">0 – 100% (Direct)</span>
          </div>
          <div className="tq-control-card-inputs">
            <label>
              <span className="tq-muted">Duty Percentage (%)</span>
              <div className="tq-input-pair">
                <input type="number" min="0" max={maxDuty} step="1" value={duty} disabled={!operator}
                  onChange={(e) => { setDuty(e.target.value); }} aria-label="Duty percent" />
                <input type="range" min="0" max={maxDuty} step="1" value={duty === '' ? 0 : duty} disabled={!operator}
                  onChange={(e) => { setDuty(e.target.value); }} aria-label="Duty slider (submit to apply)" />
              </div>
            </label>
            <div className="tq-row">
              <button type="button" className="tq-btn tq-primary" data-testid="btn-start"
                disabled={busy || stopBusy || !operator || dutyBad || (!running && Number(duty) === 0)}
                onClick={send({ action: running ? 'SET_PWM' : 'START', duty_pct: Number(duty) })}>
                <Play size={14} aria-hidden="true" />
                {running ? 'Apply PWM' : 'START'}
              </button>
              {!running && operator && duty !== '' && Number(duty) === 0 && <span className="tq-muted tq-small" data-testid="start-hint">Set a duty above 0 % to start.</span>}
            </div>
            <div className="tq-row" style={{ gap: '0.35rem', marginTop: '0.5rem', flexWrap: 'wrap', alignItems: 'center' }}>
              <span className="tq-muted" style={{ fontSize: '0.75rem' }}>Presets:</span>
              {[10, 20, 25, 30, 40, 50, 60, 70, ...pwmOptions].map((d) => (
                <button
                  key={d}
                  type="button"
                  className="tq-btn tq-small"
                  style={{ padding: '0.15rem 0.45rem', fontSize: '0.75rem' }}
                  disabled={busy || stopBusy || !operator || d > maxDuty}
                  onClick={() => { setDuty(String(d)); send({ action: running ? 'SET_PWM' : 'START', duty_pct: d })(); }}
                >
                  {d}%
                </button>
              ))}
            </div>
            <p className="tq-muted tq-small" style={{ marginTop: '0.35rem', marginBottom: 0 }}>
              Direct mode: 0–100% PWM duty applied directly without mode or protection caps.
            </p>
          </div>
        </div>

        {/* CARD 2: TARGET SPEED (CLOSED LOOP PI CONTROLLER) */}
        <div className="tq-control-card">
          <div className="tq-control-card-header">
            <strong>Target speed (closed-loop RPM)</strong>
            <span className="tq-muted">Direct RPM (0+)</span>
          </div>
          <div className="tq-control-card-inputs">
            <label>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                <span className="tq-muted" style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                  Target RPM
                  <Pill tone={targetTierTone}>{targetTierLabel}</Pill>
                </span>
              </div>
              <div className="tq-input-pair">
                <input type="number" min="0" step="10" value={rpm} disabled={!operator}
                  onChange={(e) => setRpm(e.target.value)} aria-label="Speed setpoint rpm" placeholder="e.g. 1200" />
                <input type="range" min="0" max={maxRpm} step="25" value={rpm === '' ? 0 : Math.min(Number(rpm), maxRpm)} disabled={!operator}
                  onChange={(e) => setRpm(e.target.value)} aria-label="Speed slider" />
              </div>
            </label>
            <button type="button" className="tq-btn tq-primary" data-testid="btn-speed"
              disabled={busy || stopBusy || !operator || rpm === '' || !Number.isFinite(Number(rpm)) || Number(rpm) < 0}
              onClick={send({ action: 'SET_SPEED', rpm: Number(rpm) })}>
              <Play size={14} aria-hidden="true" />
              {Number(rpm) === 0 ? 'Set speed (0 rpm — Stop)' : running ? `Update speed to ${rpm} rpm` : `Set speed (${rpm} rpm)`}
            </button>
            <div className="tq-row" style={{ gap: '0.35rem', marginTop: '0.5rem', flexWrap: 'wrap', alignItems: 'center' }}>
              <span className="tq-muted" style={{ fontSize: '0.75rem' }}>Presets:</span>
              {[600, 1000, 1200, 1500, 1800, 2400, 3000].map((p) => (
                <button
                  key={p}
                  type="button"
                  className="tq-btn tq-small"
                  style={{ padding: '0.15rem 0.45rem', fontSize: '0.75rem' }}
                  disabled={busy || stopBusy || !operator}
                  onClick={() => { setRpm(String(p)); send({ action: 'SET_SPEED', rpm: p })(); }}
                >
                  {p}
                </button>
              ))}
            </div>
            <p className="tq-muted tq-small" style={{ marginTop: '0.35rem', marginBottom: 0 }}>
              Achievable RPM tracks supply voltage (V_bus sag) and load current (0–100% PWM available).
            </p>
          </div>
        </div>
      </div>

      <div className="tq-control-card">
        <strong>Acceleration and deceleration</strong>
        <p>Active PWM ramp up {value('ramp_up', 3, '%/s')} / ramp down {value('ramp_down', 3, '%/s')}</p>
        <div className="tq-row">
          <label>Ramp up (%/s) <input type="number" min="0.001" step="0.001" value={rampUp} onChange={(e) => setRampUp(e.target.value)} /></label>
          <label>Ramp down (%/s) <input type="number" min="0.001" step="0.001" value={rampDown} onChange={(e) => setRampDown(e.target.value)} /></label>
          <button type="button" className="tq-btn" disabled={busy || stopBusy || !operator || !(Number(rampUp) >= 0.001 && Number(rampDown) >= 0.001)}
            onClick={send({ action: 'SET_RAMP', ramp_up: Number(rampUp), ramp_down: Number(rampDown) })}>Apply ramp rates</button>
        </div>
      </div>
      {!operator && <p className="tq-muted tq-small">Your role ({role}) can request STOP only.</p>}
      <ErrorBox error={simulated && err ? simErrorText(err, { what: 'Driving the simulated motor' }) : err} />
      {shownCmd && (
        <div className="tq-callout" data-testid="last-command">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px', flexWrap: 'wrap', gap: '6px' }}>
            <div>
              <strong>{shownCmd.id === 'RFID' ? `RFID ${shownCmd.action}${shownCmd.requested_rpm ? ` (${fmt(shownCmd.requested_rpm, 0)} rpm)` : ''}:` : `Command #${shownCmd.id} ${shownCmd.action}:`}</strong>{' '}
              <Pill tone={STATE_TONE[shownCmd.state] || 'info'} title={shownCmd.state}>{String(shownCmd.state).replace(/_/g, ' ')}</Pill>
              {shownCmd.source && <span className="tq-small tq-muted" style={{ marginLeft: 8 }}>{shownCmd.source}</span>}
            </div>
            <div className="tq-cmd-progress" data-testid="cmd-progress-steps" style={{ display: 'inline-flex', gap: '6px', alignItems: 'center', fontSize: '0.75rem' }}>
              <span style={{ fontWeight: (shownCmd.state === 'SENT' || shownCmd.state === 'ACKNOWLEDGED' || shownCmd.state === 'EXECUTED') ? 700 : 400, color: (shownCmd.state === 'SENT' || shownCmd.state === 'ACKNOWLEDGED' || shownCmd.state === 'EXECUTED') ? 'var(--tq-ok)' : 'var(--tq-muted)' }}>1. Sent</span>
              <span className="tq-muted">→</span>
              <span style={{ fontWeight: (shownCmd.state === 'ACKNOWLEDGED' || shownCmd.state === 'EXECUTED') ? 700 : 400, color: (shownCmd.state === 'ACKNOWLEDGED' || shownCmd.state === 'EXECUTED') ? 'var(--tq-ok)' : 'var(--tq-muted)' }}>2. Acked</span>
              <span className="tq-muted">→</span>
              <span style={{ fontWeight: shownCmd.state === 'EXECUTED' ? 700 : 400, color: shownCmd.state === 'EXECUTED' ? 'var(--tq-ok)' : 'var(--tq-muted)' }}>3. Completed</span>
              {shownCmd.state === 'REJECTED' && <span style={{ color: 'var(--tq-crit)', fontWeight: 700 }}>(Rejected)</span>}
              {shownCmd.state === 'FAILED' && <span style={{ color: 'var(--tq-crit)', fontWeight: 700 }}>(Failed)</span>}
            </div>
          </div>
          {((shownCmd.reasons || []).map(reasonText).join(' · ')) || reasonText(shownCmd.ack_reason) || ''}
        </div>
      )}
    </Card>
  );
}
