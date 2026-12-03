import React, { useEffect, useMemo, useState } from 'react';
import { KeyRound, ShieldCheck, Trash2, Loader2 } from 'lucide-react';
import { api } from '../shared/api.js';
import { Card, Empty, Pill, MetricList } from '../components/components.jsx';
import { ago } from '../telemetry/devicePresentation.js';

const WINDOWS = [10, 20, 30, 60];
const RESULT = {
  KEY_ENROLLED: ['ok', 'Key enrolled. It is saved on the device and survives a restart.'],
  ALREADY_ENROLLED: ['warn', 'That key was already registered; nothing changed.'],
  KEY_LIST_FULL: ['crit', 'The key list is full (8). Remove a key first.'],
};
const errText = (e) => String(e?.message || e);

/** RFID key management (Hardware Manager). Enrolment is an authenticated device command that opens a short window: the first card presented in it is registered.
 *  Nothing here starts, stops or changes the motor. Keys are shown only as the device's pseudonymous 16-character identifiers. */
export function RfidManagerCard({ snap, operator }) {
  const rf = snap?.rfid || {};
  const keys = rf.keys && !rf.keys.stale ? rf.keys : null;
  const list = keys?.keys || [];
  const events = Array.isArray(rf.events) ? rf.events : [];
  const lastTap = events.length ? events[events.length - 1] : null;
  const [windowS, setWindowS] = useState(20);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);                    // { tone, text }
  const [armedAt, setArmedAt] = useState(null);
  const running = !!snap && snap.drive && snap.drive !== 'IDLE';
  const connected = snap?.handshake && snap?.connection === 'CONNECTED';
  const readerOk = rf.health === 1;
  const enrolling = !!keys?.enrolling;

  // Result of the enrolment, from the device's own tap event (never assumed from the command receipt).
  const enrolEvent = useMemo(() => (armedAt ? events.find((e) => e.action === 'ENROLL' && (e.received_unix || 0) >= armedAt) : null), [events, armedAt]);
  useEffect(() => {
    if (!enrolEvent) return;
    const [tone, text] = RESULT[enrolEvent.reason] || ['warn', `Enrolment finished: ${enrolEvent.reason}`];
    setMsg({ tone, text }); setArmedAt(null);
  }, [enrolEvent]);
  useEffect(() => {                                           // window ran out without a card
    if (armedAt && keys && !keys.enrolling && Date.now() / 1000 - armedAt > windowS + 3 && !enrolEvent) { setMsg({ tone: 'warn', text: 'The enrolment window closed without a card. Nothing was registered.' }); setArmedAt(null); }
  }, [keys, armedAt, windowS, enrolEvent]);

  const run = async (fn, okText) => {
    setBusy(true); setMsg(null);
    try {
      const rec = await fn();
      if (['REJECTED', 'FAILED'].includes(rec?.state)) setMsg({ tone: 'crit', text: `The device did not accept it: ${[...(rec.reasons || []), rec.ack_reason].filter(Boolean).join(', ') || rec.state}` });
      else setMsg({ tone: 'info', text: okText });
      return rec;
    } catch (e) { setMsg({ tone: 'crit', text: errText(e) }); return null; } finally { setBusy(false); }
  };
  const start = async () => {
    const rec = await run(() => api.rfidEnroll(windowS), `Enrolment open for ${windowS} s. Present the key to the reader once.`);
    if (rec && !['REJECTED', 'FAILED'].includes(rec.state)) setArmedAt(Date.now() / 1000);
  };

  return (
    <Card title="RFID keys" id="c-rfidkeys" icon={KeyRound} className="tq-mt" testid="dev-rfid-manager"
      sub={`Authorized keys request START at ${rf.default_target_rpm ?? 1500} RPM (closed-loop); any key requests STOP. Enrolment never moves the motor.`}
      right={<Pill tone={readerOk ? 'ok' : connected ? 'warn' : 'off'}>{readerOk ? 'READER ONLINE' : rf.health === 2 ? 'READER MISSING' : 'READER UNKNOWN'}</Pill>}>
      <MetricList label="RFID status" items={[
        { key: 'rdr', label: 'Reader (RC522)', value: readerOk ? 'online' : rf.health === 2 ? 'not detected' : null, missingText: 'no report yet' },
        { key: 'last', label: 'Last detected key', value: lastTap?.tag_hash ? `${lastTap.tag_hash} · ${lastTap.action === 'ENROLL' ? 'enrolment' : String(lastTap.action || '').toLowerCase()} · ${lastTap.received_unix ? ago(lastTap.received_unix) : ''}` : null, missingText: 'none yet' },
        { key: 'enr', label: 'Enrolment', value: enrolling ? `OPEN, ${keys.left_s} s left` : 'closed' },
        { key: 'cnt', label: 'Registered keys', value: keys ? `${keys.count} of ${keys.max}` : null, missingText: 'not reported (older firmware?)' },
        { key: 'sv', label: 'Saved on the device', value: keys ? (keys.persisted ? 'yes' : 'NO — the last save failed') : null, missingText: '—' },
      ]} />
      {!operator ? <p className="tq-small tq-muted tq-mt">Key management needs the operator role.</p> : (
        <div className="tq-row tq-mt" style={{ flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
          <label className="tq-small">Window&nbsp;
            <select value={windowS} onChange={(e) => setWindowS(Number(e.target.value))} aria-label="Enrolment window" disabled={enrolling || busy}>
              {WINDOWS.map((w) => <option key={w} value={w}>{w} s</option>)}</select></label>
          {!enrolling
            ? <button type="button" className="tq-btn tq-primary" onClick={start} disabled={busy || !connected || !readerOk || running || !keys} data-testid="rfid-enrol">
              {busy ? <Loader2 size={14} className="tq-spin" aria-hidden="true" /> : <ShieldCheck size={14} aria-hidden="true" />}Enrol a key</button>
            : <button type="button" className="tq-btn" onClick={() => run(() => api.rfidCancel(), 'Enrolment cancelled.')} disabled={busy} data-testid="rfid-cancel">Cancel enrolment</button>}
          {!readerOk && <span className="tq-small tq-muted">The reader must be online.</span>}
          {running && <span className="tq-small tq-muted">Stop the motor first: a tap has to be able to stop a running motor.</span>}
        </div>)}
      {enrolling && <p className="tq-callout info tq-small tq-mt" role="status" data-testid="rfid-armed">Present the key to the reader now. The first key presented is registered, then the window closes.</p>}
      {msg && <p className={`tq-callout ${msg.tone} tq-small tq-mt`} role={msg.tone === 'crit' ? 'alert' : 'status'} data-testid="rfid-msg">{msg.text}</p>}
      <h4 className="tq-dg-label tq-mt">Registered keys</h4>
      {!list.length ? <Empty>No key is registered. Without one, a card can stop the motor but cannot start it.</Empty> : (
        <ul className="tq-feed tq-small" aria-label="Registered RFID keys" data-testid="rfid-keys">
          {list.map((h, i) => (
            <li key={h} style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <span className="tq-num">#{i + 1}</span><span className="tq-num">{h}</span>
              {operator && <button type="button" className="tq-btn tq-sm" style={{ marginLeft: 'auto' }} disabled={busy}
                onClick={() => run(() => api.rfidRemove(i + 1), `Key #${i + 1} removed.`)}
                aria-label={`Remove key ${h}`}><Trash2 size={13} aria-hidden="true" />Remove</button>}
            </li>))}
        </ul>)}
    </Card>
  );
}
