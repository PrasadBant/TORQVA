// The corrective-action executor of Action Recommendations (page 5).
//
// It sends nothing except the explicit request of the person pressing the button, through the existing authenticated POST /device/commands
// (api.deviceCommand), the same call Live Monitor's motor control uses. There is no second motor controller, no model decides to send, nothing
// is retried, queued or replayed, and a command that is not known to have failed is never sent again for the same recommendation.
//
// What survives a refresh, a navigation or a reconnect is the command's identifier only (ctx.commandId). Its state is always read back from the
// device bridge's own command log, never remembered by the page, and nothing in this file can send because a page mounted.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../../shared/api.js';
import { interventionCategoryFor, liveDrive, planAction, proposalOf, progressOf } from './actionPlan.js';

const TERMINAL_OK_TO_RESEND = ['failed'];          // only a command that is known not to have changed the motor may be requested again

export function useActionExecutor({ mode, stream, rec, canControl, ctx, setCtx, incidentId, onRecorded }) {
  const physical = mode === 'PHYSICAL';
  const snap = stream?.snap || null;
  const commands = stream?.commands || [];
  // Live values are read from refs at the moment of the click, never from the render that created the button.
  const live = useRef({ snap, commands, rec, mode, canControl, incidentId });
  live.current = { snap, commands, rec, mode, canControl, incidentId };

  const [local, setLocal] = useState(null);              // 'requested' while the POST is outstanding, 'uncertain' | 'refused' after a failure
  const [error, setError] = useState(null);
  const [blocked, setBlocked] = useState(null);          // the plan that was refused at click time, so the reasons stay on screen
  const [saved, setSaved] = useState({ state: 'idle' });
  const [stopBusy, setStopBusy] = useState(false);
  const [stopResult, setStopResult] = useState(null);
  const inflight = useRef(false);
  const stopInflight = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const recId = rec?.recommendation_id || null;
  // The remembered command belongs to the recommendation it was sent for; another recommendation starts clean.
  const [sentFor, setSentFor] = useState(() => (ctx?.commandId != null ? { recId: ctx.commandRecommendationId || null, commandId: ctx.commandId } : null));
  useEffect(() => { // a context change from elsewhere (back/forward, another tab of the session) is followed, still without sending anything
    if (ctx?.commandId != null && (!sentFor || sentFor.commandId !== ctx.commandId)) setSentFor({ recId: ctx.commandRecommendationId || null, commandId: ctx.commandId });
  }, [ctx?.commandId, ctx?.commandRecommendationId]); // eslint-disable-line react-hooks/exhaustive-deps
  const mine = !!(sentFor && sentFor.commandId != null && sentFor.recId && sentFor.recId === recId);     // strict: a command with no known recommendation belongs to none
  const commandId = mine ? sentFor.commandId : null;

  const cmd = useMemo(() => (commandId == null ? null : commands.find((c) => String(c.id) === String(commandId)) || null), [commands, commandId]);
  const target = cmd?.params?.rpm ?? proposalOf(rec).target ?? null;
  // Fresh speed readings of the last few seconds, so "target reached" can require that the speed STAYED inside the band (shared/targetReached.js). Held in a ref and
  // fed from each new snapshot; a stale or missing reading is never added, and nothing here sends anything.
  const history = useRef({ snap: null, samples: [] });
  const progress = useMemo(() => {
    if (commandId == null && !local) return null;
    const nowMs = Date.now();
    if (snap && history.current.snap !== snap) {
      const d = liveDrive(snap);
      history.current.snap = snap;
      if (d.fresh && d.rpmFeedback && d.rpm !== null) history.current.samples.push({ t: nowMs, rpm: d.rpm });
      else history.current.samples = [];                                   // a gap in fresh readings restarts the sustained check
      history.current.samples = history.current.samples.filter((x) => nowMs - x.t <= 15000);
    }
    return progressOf({ cmd, commands, target, snap, local: cmd ? null : local, history: history.current.samples, nowMs });
  }, [cmd, commands, target, snap, local, commandId]);
  const plan = useMemo(() => planAction({ mode, rec, snap, canControl }), [mode, rec, snap, canControl]);

  const canSend = physical && !!plan.executable && !local && (commandId == null || TERMINAL_OK_TO_RESEND.includes(progress?.key));

  const saveRecord = useCallback(async (id, p) => {
    const rc = live.current.rec;
    setSaved({ state: 'saving' });
    try {
      const desc = p.kind === 'stop'
        ? `Stopped the drive (device command #${id}): ${rc?.title || 'recommended stop'}`
        : `Reduced the speed target to ${Math.round(p.preview.target)} rpm from ${p.preview.setpoint != null ? `${Math.round(p.preview.setpoint)} rpm` : 'the previous setpoint'} (device command #${id}): ${rc?.title || 'recommended reduction'}`;
      const out = await api.recIntervention('PHYSICAL', {
        category: interventionCategoryFor(rc),
        action_description: desc,
        intended_result: p.kind === 'stop' ? 'Stop the drive to remove the load while the cause is investigated' : 'Reduce the load on the motor to relieve the observed condition',
        recommendation_id: rc?.recommendation_id || null,
        incident_id: rc?.incident_id || live.current.incidentId || null,
        observations: '',
        planned_only: false,
        command_id: Number(id),
        idempotency_key: `cmd-${id}`,
      });
      const actionId = out?.intervention?.intervention_id || null;
      if (alive.current) setSaved({ state: 'saved', actionId });
      setCtx({ actionId, commandId: id, commandRecommendationId: rc?.recommendation_id || null, recommendationId: rc?.recommendation_id || null, ...(rc?.incident_id || live.current.incidentId ? { incidentId: rc?.incident_id || live.current.incidentId } : {}), sourcePage: 'interventions' });
      onRecorded?.(out);
    } catch (e) {
      if (alive.current) setSaved({ state: 'failed', error: e, plan: p });
    }
  }, [setCtx, onRecorded]);

  /** Send the planned command. Revalidated against the live snapshot at this moment; a second press while one is outstanding does nothing. */
  const execute = useCallback(async () => {
    if (inflight.current) return;
    const L = live.current;
    if (L.mode !== 'PHYSICAL') return;
    const p = planAction({ mode: 'PHYSICAL', rec: L.rec, snap: L.snap, canControl: L.canControl });
    const sameRec = sentFor && sentFor.commandId != null && sentFor.recId && sentFor.recId === L.rec?.recommendation_id;
    if (sameRec) {
      const prev = progressOf({ cmd: L.commands.find((c) => String(c.id) === String(sentFor.commandId)) || null, commands: L.commands, target: sentFor.target, snap: L.snap });
      if (!TERMINAL_OK_TO_RESEND.includes(prev.key)) return;
    }
    if (!p.executable) { setBlocked(p); return; }
    setBlocked(null); setError(null); setSaved({ state: 'idle' });
    inflight.current = true;
    setLocal('requested');
    try {
      const res = await api.deviceCommand(p.body);
      if (!alive.current) {                          // the page was left while the request was outstanding: the command was still sent, so its receipt and record are still saved
        setCtx({ commandId: res.id, commandRecommendationId: L.rec?.recommendation_id || null, recommendationId: L.rec?.recommendation_id || null, sourcePage: 'interventions' });
        if (!['REJECTED', 'FAILED'].includes(String(res.state))) await saveRecord(res.id, p);
        return;
      }
      setSentFor({ recId: L.rec?.recommendation_id || null, commandId: res.id, target: p.body.rpm ?? 0 });
      setLocal(null);
      setCtx({ commandId: res.id, commandRecommendationId: L.rec?.recommendation_id || null, recommendationId: L.rec?.recommendation_id || null, sourcePage: 'interventions' });
      if (['REJECTED', 'FAILED'].includes(String(res.state))) { setError(new Error((res.reasons && res.reasons[0]) || res.ack_reason || 'The command was refused')); return; }
      await saveRecord(res.id, p);
    } catch (e) {
      // A reply with a 4xx status means the server refused the request before anything was written. Anything else (a dropped connection, a
      // timeout, a 5xx) may have happened after the command left, so it is uncertain and is NOT sent again.
      if (alive.current) { setError(e); setLocal(typeof e?.status === 'number' && e.status < 500 ? 'refused' : 'uncertain'); }
    } finally {
      inflight.current = false;
    }
  }, [sentFor, setCtx, saveRecord]);

  /** STOP: never locked by a pending reduction, never gated by the plan, available to every role the backend allows. */
  const stop = useCallback(async () => {
    if (stopInflight.current) return;
    stopInflight.current = true; setStopBusy(true);
    try { const r = await api.deviceCommand({ action: 'STOP' }); if (alive.current) setStopResult(r); } catch (e) { if (alive.current) setStopResult({ state: 'FAILED', reasons: [String(e?.message || e)] }); }
    finally { stopInflight.current = false; if (alive.current) setStopBusy(false); stream?.refresh?.(); }
  }, [stream]);

  const retrySave = useCallback(() => { if (saved.state === 'failed' && commandId != null) saveRecord(commandId, saved.plan || plan); }, [saved, commandId, plan, saveRecord]);

  /** Record that the person carried this out themselves. Provenance is OPERATOR_REPORTED: nothing claims the device did it. */
  const recordManual = useCallback(async (note) => {
    const rc = live.current.rec;
    if (!rc) return null;
    setSaved({ state: 'saving' });
    try {
      const out = await api.recIntervention(live.current.mode, {
        category: interventionCategoryFor(rc),
        action_description: `Carried out manually: ${rc.title}`.slice(0, 600),
        intended_result: '',
        recommendation_id: rc.recommendation_id,
        incident_id: rc.incident_id || live.current.incidentId || null,
        observations: String(note || '').slice(0, 1000),
        planned_only: false,
        idempotency_key: `${live.current.mode.slice(0, 3)}-manual-${rc.recommendation_id}-${Math.floor(Date.now() / 4000)}`,
      });
      const actionId = out?.intervention?.intervention_id || null;
      if (alive.current) setSaved({ state: 'saved', actionId, manual: true });
      setCtx({ actionId, recommendationId: rc.recommendation_id, ...(rc.incident_id || live.current.incidentId ? { incidentId: rc.incident_id || live.current.incidentId } : {}), sourcePage: 'interventions' });
      onRecorded?.(out);
      return out;
    } catch (e) {
      if (alive.current) setSaved({ state: 'failed', error: e, manual: true });
      return null;
    }
  }, [setCtx, onRecorded]);

  return { plan, blocked, canSend, execute, stop, stopBusy, stopResult, progress, commandId, cmd, error, saved, retrySave, recordManual, sending: local === 'requested' };
}
