// Corrective action (page 5, upper workspace): what the selected recommendation would do to the motor, whether it can be sent now, the button
// that sends it, and the honest status of what happened afterwards. Everything is decided by actionPlan.js and carried out by useActionExecutor.js.
import React, { useState } from 'react';
import { ArrowRight, Loader2, Octagon, Send, ClipboardCheck } from 'lucide-react';
import { Panel } from '../../shared/v2/blocks.jsx';
import { useActionExecutor } from './useActionExecutor.js';
import { deviationText } from '../../shared/targetReached.js';

const rpmText = (v) => (v === null || v === undefined ? 'Unavailable' : `${Math.round(v).toLocaleString('en-US')} rpm`);
const STEPS = [['sent', 'Sent'], ['acknowledged', 'Acknowledged'], ['executed', 'Executed'], ['target_reached', 'Target reached']];

function Preview({ plan }) {
  const p = plan.preview;
  const how = ['How it runs', plan.executable ? 'Can be sent now' : plan.simulation ? 'Simulation only' : 'Manual'];
  const rows = plan.kind === 'manual'
    ? [['Command', 'None (manual action)'], how]
    : plan.simulation
      ? [['Target', plan.kind === 'stop' ? 'Stopped (0 rpm)' : rpmText(p.target)], ['Command', p.commandType || 'None'], how]
      : [
        ['Current speed', rpmText(p.currentRpm)],
        ['Setpoint', rpmText(p.setpoint)],
        ['Target', plan.kind === 'stop' ? 'Stopped (0 rpm)' : rpmText(p.target)],
        ['Command', p.commandType || 'None (manual action)'],
        ['Control mode', p.controlMode || 'Unavailable'],
        how,
      ];
  return (
    <dl className="dv2-preview" data-testid="rc5-preview">
      {rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd className={k === 'How it runs' ? (plan.executable ? 'is-ok' : 'is-off') : undefined}>{v}</dd></div>)}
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

export function ActionWorkspace({ mode, stream, rec, canControl, ctx, setCtx, incidentId, go, onRecorded, onOpenSimGate }) {
  const x = useActionExecutor({ mode, stream, rec, canControl, ctx, setCtx, incidentId, onRecorded });
  const [note, setNote] = useState('');
  const physical = mode === 'PHYSICAL';
  const plan = x.blocked || x.plan;
  const motor = plan.kind === 'reduce' || plan.kind === 'stop';
  const reasons = plan.blockers;
  const recorded = x.saved.state === 'saved';
  const label = plan.kind === 'stop' ? 'Stop the motor' : `Reduce speed to ${plan.preview.target != null ? Math.round(plan.preview.target).toLocaleString('en-US') : '…'} rpm`;

  return (
    <Panel title="Corrective action" testid="rc5-action"
      sub={rec ? `${rec.title}` : 'Select an option below to see exactly what it would do.'}
      right={physical ? <span className="dv2-chip">Physical · direct operator control</span> : <span className="dv2-chip">Simulation · never reaches the motor</span>}>
      {!rec ? <p className="dv2-empty">No option is selected.</p> : (
        <>
          <Preview plan={plan} />

          {reasons.length > 0 && (
            <ul className="dv2-reasons" id="rc5-blockers" data-testid="rc5-blockers" aria-label="Why this cannot be sent">
              {reasons.map((b) => <li key={b.code} data-code={b.code}>{b.text}</li>)}
            </ul>
          )}
          {plan.preview.note && <p className="dv2-sub" role="note">{plan.preview.note}</p>}

          <div className="dv2-actions">
            {physical && motor && (
              <button type="button" className="tq-btn tq-primary" onClick={x.execute} disabled={!x.canSend} data-testid="rc5-apply" aria-describedby={reasons.length ? 'rc5-blockers' : undefined}>
                {x.sending ? <Loader2 size={15} className="tq-spin" /> : <Send size={15} />} {x.sending ? 'Sending…' : label}
              </button>
            )}
            {!physical && motor && onOpenSimGate && (
              <button type="button" className="tq-btn tq-primary" onClick={onOpenSimGate} data-testid="rc5-sim-gate">Open the simulation decision gate <ArrowRight size={15} aria-hidden="true" /></button>
            )}
            {physical && (
              <button type="button" className="tq-btn tq-danger" onClick={x.stop} disabled={x.stopBusy} data-testid="rc5-stop" title="Sends STOP now. This page never holds it back behind a pending action.">
                {x.stopBusy ? <Loader2 size={15} className="tq-spin" /> : <Octagon size={15} />} STOP motor
              </button>
            )}
          </div>
          {x.stopResult && <p className="dv2-sub" role="status" data-testid="rc5-stop-result">STOP {String(x.stopResult.state || '').toLowerCase().replace(/_/g, ' ')}{x.stopResult.reasons?.[0] ? ` (${x.stopResult.reasons[0]})` : ''}.</p>}

          <Progress progress={x.progress} error={x.error} />

          {(x.commandId != null || recorded || x.saved.state === 'failed') && (
            <div className="dv2-receipt" data-testid="rc5-receipt">
              {x.commandId != null && <span>Command receipt <strong className="tq-num">#{x.commandId}</strong></span>}
              {recorded && <span>Action record <strong className="tq-num">{x.saved.actionId}</strong>{x.saved.manual ? ' · operator reported' : ''}</span>}
              {x.saved.state === 'saving' && <span>Saving the action record…</span>}
              {x.saved.state === 'failed' && (
                <span role="alert">The action record could not be saved{x.saved.error?.message ? `: ${x.saved.error.message}` : ''}. {x.commandId != null ? 'The command was still sent and is not resent. ' : ''}
                  {x.commandId != null && <button type="button" className="dv2-link" onClick={x.retrySave} data-testid="rc5-retry-save">Save the record again</button>}</span>
              )}
            </div>
          )}

          {canControl && !recorded && (
            <details className="dv2-manual" data-testid="rc5-manual">
              <summary><ClipboardCheck size={14} aria-hidden="true" /> I did this myself</summary>
              <label className="dv2-field"><span>What did you do? (optional)</span>
                <input className="tq-input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="For example: cleared the vent and checked the fan" data-testid="rc5-manual-note" /></label>
              <button type="button" className="tq-btn" onClick={() => x.recordManual(note)} disabled={x.saved.state === 'saving'} data-testid="rc5-manual-record">Record as done manually</button>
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
