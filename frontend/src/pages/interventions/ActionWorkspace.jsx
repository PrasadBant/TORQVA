// Corrective action (page 5, upper workspace): what the selected recommendation would do to the motor, whether it can be sent now, the button
// that sends it, and the honest status of what happened afterwards. Everything is decided by actionPlan.js and carried out by useActionExecutor.js.
import React, { useState } from 'react';
import { ArrowRight, Loader2, Octagon, Send, ClipboardCheck } from 'lucide-react';
import { Panel } from '../../shared/v2/blocks.jsx';
import { useActionExecutor } from './useActionExecutor.js';
import { deviationText } from '../../shared/targetReached.js';

const rpmText = (v) => (v === null || v === undefined ? 'Unavailable' : `${Math.round(v).toLocaleString('en-US')} rpm`);
const pctText = (v) => (v === null || v === undefined ? 'Unavailable' : `${Number(v).toFixed(1)}%`);
const STEPS = [['sent', 'Sent'], ['acknowledged', 'Acknowledged'], ['executed', 'Executed'], ['target_reached', 'Target reached']];

function condSummary(c) {
  if (!c) return '—';
  const parts = [];
  if (c.rpm != null) parts.push(`${Math.round(c.rpm)} rpm`);
  if (c.duty_pct != null) parts.push(`${Number(c.duty_pct).toFixed(1)}% PWM`);
  if (c.current_a != null) parts.push(`${Number(c.current_a).toFixed(2)} A`);
  if (c.housing_c != null) parts.push(`${Number(c.housing_c).toFixed(1)} °C`);
  if (c.drive_mode) parts.push(c.drive_mode);
  return parts.length ? parts.join(' · ') : 'Unavailable';
}

function targetRow(plan, p) {
  if (plan.kind === 'stop') return ['Target', 'Stopped (0 rpm)'];
  if (plan.kind === 'pwm' || plan.kind === 'start') return ['Requested duty', pctText(p.dutyPct)];
  if (plan.kind === 'ramp') return ['Requested ramp', p.rampUp != null ? `Up ${p.rampUp} / Down ${p.rampDown}` : 'Unavailable'];
  return ['Target', rpmText(p.target)];
}

function ParamEditor({ plan, activePlan, limits, overrides, setOverrides, disabled }) {
  const kind = activePlan?.kind;
  if (!['reduce', 'speed', 'pwm', 'start', 'ramp'].includes(kind)) return null;
  const p = activePlan.preview || {};
  const rpmMin = limits?.rpm_min ?? 300;
  const rpmMax = limits?.rpm_max ?? 3000;
  const dutyMin = limits?.duty_min ?? 5;
  const dutyMax = kind === 'start' ? Math.min(limits?.duty_max ?? 95, 50) : (limits?.duty_max ?? 95);
  const rampMin = limits?.ramp_min ?? 20;
  const rampMax = limits?.ramp_max ?? 500;
  return (
    <div className="tq-rc4-params" data-testid="rc5-params">
      {(kind === 'reduce' || kind === 'speed') && (
        <label className="dv2-field">
          <span><strong>Adjust target speed (rpm)</strong> · Allowed {rpmMin}–{rpmMax} rpm</span>
          <input
            type="number"
            className="tq-input"
            min={rpmMin}
            max={rpmMax}
            step={25}
            disabled={disabled}
            data-testid="rc5-param-rpm"
            value={overrides?.targetRpm ?? (p.target != null ? Math.round(p.target) : '')}
            onChange={(e) => setOverrides((prev) => ({ ...prev, targetRpm: e.target.value }))}
          />
        </label>
      )}
      {(kind === 'pwm' || kind === 'start') && (
        <label className="dv2-field">
          <span><strong>Adjust PWM duty (%)</strong> · Allowed {dutyMin}–{dutyMax}%</span>
          <input
            type="number"
            className="tq-input"
            min={dutyMin}
            max={dutyMax}
            step={1}
            disabled={disabled}
            data-testid="rc5-param-duty"
            value={overrides?.dutyPct ?? (p.dutyPct != null ? Number(p.dutyPct) : '')}
            onChange={(e) => setOverrides((prev) => ({ ...prev, dutyPct: e.target.value }))}
          />
        </label>
      )}
      {kind === 'ramp' && (
        <div className="tq-rc4-form-grid">
          <label className="dv2-field">
            <span><strong>Acceleration ramp</strong> ({rampMin}–{rampMax})</span>
            <input
              type="number"
              className="tq-input"
              min={rampMin}
              max={rampMax}
              step={10}
              disabled={disabled}
              data-testid="rc5-param-ramp-up"
              value={overrides?.rampUp ?? (p.rampUp != null ? Math.round(p.rampUp) : '')}
              onChange={(e) => setOverrides((prev) => ({ ...prev, rampUp: e.target.value }))}
            />
          </label>
          <label className="dv2-field">
            <span><strong>Deceleration ramp</strong> ({rampMin}–{rampMax})</span>
            <input
              type="number"
              className="tq-input"
              min={rampMin}
              max={rampMax}
              step={10}
              disabled={disabled}
              data-testid="rc5-param-ramp-down"
              value={overrides?.rampDown ?? (p.rampDown != null ? Math.round(p.rampDown) : '')}
              onChange={(e) => setOverrides((prev) => ({ ...prev, rampDown: e.target.value }))}
            />
          </label>
        </div>
      )}
    </div>
  );
}

function Preview({ plan, simPlan }) {
  const activePlan = simPlan && simPlan.kind !== 'manual' ? simPlan : plan;
  const p = activePlan.preview;
  const how = [
    'How it runs',
    activePlan.executable ? (activePlan.simulation ? 'Can execute in simulator' : 'Can be sent now') : activePlan.simulation ? 'Simulation only' : 'Manual',
  ];
  const rows = plan.kind === 'manual'
    ? [['Command', 'None (manual action)'], how]
    : activePlan.simulation
      ? [
        ['Current speed', rpmText(p.currentRpm)],
        targetRow(activePlan, p),
        ['Command', p.commandType || 'None'],
        how,
      ]
      : [
        ['Current speed', rpmText(p.currentRpm)],
        ['Setpoint', rpmText(p.setpoint)],
        targetRow(activePlan, p),
        ['Command', p.commandType || 'None (manual action)'],
        ['Control mode', p.controlMode || 'Unavailable'],
        how,
      ];
  return (
    <dl className="dv2-preview" data-testid="rc5-preview">
      {rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd className={k === 'How it runs' ? (activePlan.executable ? 'is-ok' : 'is-off') : undefined}>{v}</dd></div>)}
    </dl>
  );
}

function Progress({ progress, error }) {
  if (!progress) return null;
  const at = STEPS.findIndex(([k]) => k === progress.key);
  const terminalBad = ['failed', 'timed_out', 'uncertain', 'superseded'].includes(progress.key);
  return (
    <div className={`dv2-progress tone-${progress.tone}`} data-testid="rc5-status" data-state={progress.key} role="status" aria-live="polite">
      <div className="dv2-progress-head"><strong>{progress.label}</strong></div>
      <p>{progress.text}{progress.reason ? ` (${progress.reason})` : ''}{error && progress.key === 'failed' ? ` ${String(error.message || error)}` : ''}</p>
      {progress.deviation ? <p className="dv2-progress-dev tq-num" data-testid="rc5-deviation">{deviationText(progress.deviation)}</p> : null}
      {!terminalBad && (
        <ol className="dv2-steps" aria-label="Command progress">
          {STEPS.map(([k, label], i) => <li key={k} className={i < at ? 'is-done' : i === at ? 'is-now' : ''} aria-current={i === at ? 'step' : undefined}>{label}</li>)}
        </ol>
      )}
      <p className="dv2-sub">A command being acknowledged is not the motor reaching its target, and the motor reaching its target is not the fault being fixed. Recovery Verification decides that.</p>
    </div>
  );
}

export function ActionWorkspace({ mode, stream, d, rec, canControl, ctx, setCtx, incidentId, go, onRecorded, onOpenSimGate, executor = null, limits = null }) {
  const internalExec = useActionExecutor({ mode, stream, d, rec, canControl, ctx, setCtx, incidentId, onRecorded, limits });
  const x = executor || internalExec;
  const [note, setNote] = useState('');
  const physical = mode === 'PHYSICAL';
  const plan = x.blocked || x.plan;
  const simPlan = !physical ? (x.blocked || x.simPlan) : null;
  const activePlan = simPlan || plan;
  const motor = ['reduce', 'speed', 'stop', 'pwm', 'ramp', 'start'].includes(plan.kind);
  const reasons = physical
    ? (plan.blockers || [])
    : [...(plan.blockers || []), ...((simPlan?.blockers || []).filter((b) => !(plan.blockers || []).some((p) => p.code === b.code)))];
  const recorded = x.saved.state === 'saved';
  const actionDetail = plan.kind === 'stop'
    ? 'Stop motor'
    : plan.kind === 'start'
      ? `Start ${activePlan.preview.dutyPct != null ? `${activePlan.preview.dutyPct}%` : 'low-duty'}`
      : plan.kind === 'pwm'
        ? `Set PWM ${activePlan.preview.dutyPct != null ? `${activePlan.preview.dutyPct}%` : 'duty'}`
        : plan.kind === 'ramp'
          ? 'Adjust ramp rate'
          : plan.kind === 'speed'
            ? `Set target to ${activePlan.preview.target != null ? Math.round(activePlan.preview.target).toLocaleString('en-US') : '…'} rpm`
            : `Reduce to ${activePlan.preview.target != null ? Math.round(activePlan.preview.target).toLocaleString('en-US') : '…'} rpm`;
  const label = `Apply Selected Action (${actionDetail})`;
  const simR = x.simReceipt;

  return (
    <Panel title="Selected Action Preview & Execute" testid="rc5-action"
      sub={rec ? rec.title : 'Select an option above to preview and apply.'}
      right={physical ? <span className="dv2-chip">Physical · direct operator control</span> : <span className="dv2-chip">Simulation · isolated from hardware</span>}>
      {!rec ? <p className="dv2-empty">Select a recommendation above to see what it changes.</p> : (
        <>
          <Preview plan={plan} simPlan={simPlan} />
          <ParamEditor plan={plan} activePlan={activePlan} limits={x.limits || limits} overrides={x.overrides} setOverrides={x.setOverrides} disabled={x.sending} />

          {reasons.length > 0 && (
            <ul className="dv2-reasons" id="rc5-blockers" data-testid="rc5-blockers" aria-label="Why this cannot be sent">
              {reasons.map((b) => <li key={b.code} data-code={b.code}>{b.text}</li>)}
            </ul>
          )}
          {activePlan.preview?.note && <p className="dv2-sub" role="note">{activePlan.preview.note}</p>}

              <div className="dv2-actions">
            {motor && physical && (
              <button type="button" className="tq-btn tq-primary" onClick={() => x.execute()} disabled={!x.canSend} data-testid="rc5-apply" aria-describedby={reasons.length ? 'rc5-blockers' : undefined}>
                {x.sending ? <Loader2 size={15} className="tq-spin" /> : <Send size={15} />} {x.sending ? 'Sending…' : label}
              </button>
            )}
            {motor && !physical && simPlan && (
              <button type="button" className="tq-btn tq-primary" onClick={() => x.execute()} disabled={!x.canSend} data-testid="rc5-sim-apply" aria-describedby={reasons.length ? 'rc5-blockers' : undefined}>
                {x.sending ? <Loader2 size={15} className="tq-spin" /> : <Send size={15} />} {x.sending ? 'Applying in simulator…' : `Apply Selected Action (Simulated: ${actionDetail})`}
              </button>
            )}
            {!physical && motor && onOpenSimGate && (
              <button type="button" className="tq-btn" onClick={onOpenSimGate} data-testid="rc5-sim-gate">Open decision gate <ArrowRight size={15} aria-hidden="true" /></button>
            )}
            {physical && (
              <button type="button" className="tq-btn tq-danger" onClick={x.stop} disabled={x.stopBusy} data-testid="rc5-stop" title="Sends STOP now. This page never holds it back behind a pending action.">
                {x.stopBusy ? <Loader2 size={15} className="tq-spin" /> : <Octagon size={15} />} STOP motor
              </button>
            )}
          </div>
          {x.stopResult && <p className="dv2-sub" role="status" data-testid="rc5-stop-result">STOP {String(x.stopResult.state || '').toLowerCase().replace(/_/g, ' ')}{x.stopResult.reasons?.[0] ? ` (${x.stopResult.reasons[0]})` : ''}.</p>}

          <Progress progress={x.progress} error={x.error} />

          {simR && (
            <div className="dv2-progress tone-ok" data-testid="rc5-sim-execution" role="status" aria-live="polite">
              <div className="dv2-progress-head"><strong>Simulator execution: {simR.execution_status}</strong></div>
              <dl className="dv2-preview">
                <div><dt>Requested</dt><dd>{simR.command_action} {simR.requested_condition?.rpm != null ? `${Math.round(simR.requested_condition.rpm)} rpm` : (simR.requested_condition?.duty_pct != null ? `${simR.requested_condition.duty_pct}%` : '')}</dd></div>
                <div><dt>Submission / Ack</dt><dd>{simR.submission_status} · {simR.ack_status}</dd></div>
                <div><dt>Previous condition</dt><dd className="tq-num">{condSummary(simR.previous_condition)}</dd></div>
                <div><dt>Observed response</dt><dd className="tq-num">{condSummary(simR.observed_condition)}</dd></div>
              </dl>
              <p className="dv2-sub">Simulator response measured after stepping telemetry; proceed to Recovery Verification to evaluate full engineering recovery.</p>
            </div>
          )}

          {physical && (x.previousCondition || x.cmd || x.progress) && (
            <dl className="dv2-preview" data-testid="rc5-condition-compare" style={{ marginTop: 8 }}>
              {x.previousCondition && <div><dt>Previous motor condition</dt><dd className="tq-num">{condSummary(x.previousCondition)}</dd></div>}
              {x.cmd && <div><dt>Device status</dt><dd>{x.cmd.action} · {x.cmd.state}{x.cmd.reasons?.[0] ? ` (${x.cmd.reasons[0]})` : ''}</dd></div>}
              <div><dt>Observed condition</dt><dd className="tq-num">{condSummary(x.observedCondition)}</dd></div>
            </dl>
          )}

          {(x.commandId != null || recorded || x.saved.state === 'failed') && (
            <div className="dv2-receipt" data-testid="rc5-receipt">
              {x.commandId != null && <span>Command receipt <strong className="tq-num">#{x.commandId}</strong></span>}
              {recorded && <span>Action record <strong className="tq-num">{x.saved.actionId}</strong>{x.saved.manual ? ' · operator reported' : (x.saved.simulation ? ' · simulated execution' : '')}</span>}
              {x.saved.state === 'saving' && <span>Saving the action record…</span>}
              {x.saved.state === 'failed' && (
                <span role="alert">The action record could not be saved{x.saved.error?.message ? `: ${x.saved.error.message}` : ''}. {x.commandId != null ? 'The command was still sent and is not resent. ' : ''}
                  {x.commandId != null && <button type="button" className="dv2-link" onClick={x.retrySave} data-testid="rc5-retry-save">Save the record again</button>}</span>
              )}
            </div>
          )}

          {canControl && !recorded && (
            <details className="dv2-manual" open={plan.kind === 'manual'} data-testid="rc5-manual">
              <summary><ClipboardCheck size={14} aria-hidden="true" /> {plan.kind === 'manual' ? 'Record Inspection / I did this myself' : 'I did this myself'}</summary>
              <label className="dv2-field"><span>What did you do? (optional)</span>
                <input className="tq-input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="For example: cleared the vent and checked the fan" data-testid="rc5-manual-note" /></label>
              <button type="button" className="tq-btn" onClick={() => x.recordManual(note)} disabled={x.saved.state === 'saving'} data-testid="rc5-manual-record">
                {plan.kind === 'manual' ? 'Mark Action Performed & Record' : 'Record as done manually'}
              </button>
              <p className="dv2-sub">Saved as reported by you. Nothing is sent to the motor, and the record does not claim the device did it.</p>
            </details>
          )}

          {recorded && go && (
            <div className="dv2-actions">
              <button type="button" className="tq-btn tq-primary" onClick={() => go('recovery')} data-testid="rc5-verify">Verify recovery <ArrowRight size={15} aria-hidden="true" /></button>
              <span className="dv2-sub">Recovery Verification compares the readings from before and after this action.</span>
            </div>
          )}
        </>
      )}
    </Panel>
  );
}
