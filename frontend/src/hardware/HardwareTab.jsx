// Hardware: the inventory comes from the backend's registry (one catalog, the firmware's own pin table, the device's own evidence). Nothing is listed
// from memory, and a part is never shown working without firmware evidence.
import React, { useState } from 'react';
import { Cpu, ChevronDown, ShieldCheck } from 'lucide-react';
import { api } from '../shared/api.js';
import { Card, Empty, ErrorBox, Pill, Disclosure } from '../components/components.jsx';
import { stateMeta, PROV_TONE, VERIFY_LABEL, SHAPE, usePoll, useInventory, when, hhmmss } from './hwUtil.js';

function StateChip({ item }) {
  const m = stateMeta(item.state);
  return <span className={`hw-chip hw-${m.tone}`} data-testid={`hw-state-${item.id}`}><i aria-hidden="true">{m.glyph}</i>{item.state_label}</span>;
}

function History({ id }) {
  const ev = usePoll(() => api.hwEvents(20, id), 0, [id], SHAPE.events);
  const rows = ev.data?.events || [];
  if (ev.error) return <ErrorBox error={ev.error} />;
  if (!rows.length) return <p className="tq-small tq-muted">No changes recorded for this part yet.</p>;
  return <ol className="hw-history" aria-label="Change history">{rows.map((e, i) => <li key={i}><span className="tq-num">{when(e.at)}</span> <strong>{e.type.replaceAll('_', ' ')}</strong> — {e.text}</li>)}</ol>;
}

function VerificationBlock({ item, admin, onChange }) {
  const v = item.verification || {};
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const run = (fn) => async () => { setBusy(true); setErr(null); try { await fn(); await onChange(); } catch (e) { setErr(e); } finally { setBusy(false); } };
  const verified = v.status === 'physically_verified';
  return (
    <div className="hw-verify" data-testid={`hw-verify-${item.id}`}>
      <dt>Wiring</dt>
      <dd>
        <Pill tone={verified ? 'ok' : v.status === 'lapsed' ? 'warn' : 'off'}>{VERIFY_LABEL[v.status] || 'Verification required'}</Pill>
        {verified && <span className="tq-small tq-muted"> by {v.by}, {when(v.at)}{v.note ? ` — ${v.note}` : ''}</span>}
        {v.status === 'lapsed' && <span className="tq-small tq-muted"> {v.note || 'The pin table changed after the inspection.'}</span>}
        {!verified && <span className="tq-small tq-muted"> Configured is not the same as physically verified: only a recorded inspection makes this “verified”.</span>}
        {admin && item.id !== 'esp32' && (
          <span className="hw-verify-act">
            {!verified && <><input type="text" value={note} maxLength={300} onChange={(e) => setNote(e.target.value)} placeholder="What you inspected (optional)" aria-label={`Inspection note for ${item.short}`} />
              <button type="button" className="tq-btn tq-small" disabled={busy} onClick={run(() => api.hwVerify(item.id, note))} data-testid={`hw-verify-btn-${item.id}`}><ShieldCheck size={13} aria-hidden="true" /> Record wiring inspection</button></>}
            {verified && <button type="button" className="tq-btn tq-small" disabled={busy} onClick={run(() => api.hwUnverify(item.id))}>Withdraw inspection</button>}
          </span>)}
        <ErrorBox error={err} />
      </dd>
    </div>);
}

/** One short sentence of what the part is for: the first sentence of the registry's own description, never a rewritten claim. */
const purpose = (item) => { const t = String(item.detail || '').split(/(?<=\.)\s/)[0]; return t.length > 110 ? `${t.slice(0, t.lastIndexOf(' ', 107))}…` : t; };
/** The part's model line: the registry name without the short name it starts with ("INA219 voltage and current sensor" under "INA219" reads "voltage and current sensor"); the full name stays as the tooltip. */
const modelOf = (item) => { const n = String(item.name || ''); const s = String(item.short || ''); const rest = s && n.startsWith(s) ? n.slice(s.length).trim() : n; return rest || n; };
const GROUP_LABEL = { Sensors: 'Measurement sensors', 'Motor and drive': 'Motor and driver' };
const GROUP_ORDER = ['Controller', 'Sensors', 'Motor and drive', 'Peripherals'];

function ComponentCard({ item, admin, onChange }) {
  const [open, setOpen] = useState(false);
  return (
    <li className={`hw-comp hw-s-${stateMeta(item.state).tone}`} data-testid={`hw-comp-${item.id}`}>
      <button type="button" className="hw-comp-head" aria-expanded={open} aria-controls={`hw-d-${item.id}`} onClick={() => setOpen((o) => !o)}>
        <span className="hw-comp-name" title={item.name}><strong>{item.short}</strong><span className="tq-small tq-muted">{modelOf(item)}</span></span>
        <StateChip item={item} />
        <ChevronDown size={15} aria-hidden="true" className={open ? 'hw-rot' : ''} />
      </button>
      <p className="hw-comp-purpose">{purpose(item)}</p>
      {item.pins.length > 0 && <p className="hw-comp-pins" aria-label="Pins">{item.pins.map((p) => <code key={p.pin_name} title={`${p.signal} (${p.direction})`}>{p.signal} GPIO {p.gpio}</code>)}</p>}
      <p className="hw-comp-line">{item.state === 'unavailable' || item.state === 'stale' ? item.evidence[0] : item.identity}{item.provenance === 'SIMULATED' && <> · <Pill tone="info">SIMULATED</Pill></>}</p>
      {item.state === 'unidentified' && <p className="tq-callout warn tq-small" role="note">Unidentified hardware — configuration or driver required.</p>}
      {open && (
        <div id={`hw-d-${item.id}`} className="hw-comp-body">
          <p className="tq-small">{item.detail}</p>
          <dl className="tq-kv">
            <dt>State evidence</dt><dd><ul className="tq-list">{item.evidence.map((e) => <li key={e}>{e}</li>)}</ul></dd>
            <dt>Last response</dt><dd>{item.last_response_unix ? `${when(item.last_response_unix)}` : 'none on record'}</dd>
            <dt>Data quality</dt><dd>{item.data_quality}</dd>
            <dt>Protocol</dt><dd>{item.protocol}{item.address ? ` · address ${item.address}` : ''}{item.bus ? ` · bus ${item.bus}` : ''}</dd>
            <dt>Driver</dt><dd>{item.driver}</dd>
            <dt>How it is detected</dt><dd>{item.detection_method}</dd>
            {item.electrical && <><dt>Electrical</dt><dd>{item.electrical}</dd></>}
            <dt>Firmware</dt><dd>{item.firmware_compat?.note}</dd>
            {item.calibration?.applicable && <><dt>Calibration</dt><dd>{item.calibration.label} — {item.calibration.where}</dd></>}
            {item.measurements?.length > 0 && (
              <><dt>Measurements</dt><dd><ul className="tq-list">{item.measurements.map((m) => <li key={m.signal}>{m.label}: {m.status} <Pill tone={PROV_TONE[m.provenance] || 'off'}>{m.provenance}</Pill></li>)}</ul></dd></>)}
            <VerificationBlock item={item} admin={admin} onChange={onChange} />
          </dl>
          <h4 className="tq-mon-subhead">Change history</h4>
          <History id={item.id} />
        </div>)}
    </li>);
}

export function HardwareTab({ stream, role }) {
  const inv = useInventory(stream);
  const events = usePoll(() => api.hwEvents(25), 6000, [], SHAPE.events);
  const admin = role === 'admin';
  const d = inv.data;
  if (!d) return inv.error ? <ErrorBox error={inv.error} /> : <Empty loading>Reading the hardware registry…</Empty>;
  const dev = d.device;
  const counts = Object.entries(d.counts);
  const groups = [...d.groups].sort((x, y) => (GROUP_ORDER.indexOf(x.name) + 1 || 99) - (GROUP_ORDER.indexOf(y.name) + 1 || 99));
  return (
    <div className="hw-page" data-testid="hw-hardware">
      <Card title="Hardware inventory" icon={Cpu} id="hw-inv" sub={`${d.board.module} · ${d.board.flash} flash · ${d.board.psram} PSRAM`}
        right={<Pill tone={dev.simulated ? 'info' : dev.live ? 'ok' : 'off'}>{dev.simulated ? 'Simulated device' : dev.live ? 'Live device' : dev.connection === 'DISCONNECTED' ? 'No device' : 'Device silent'}</Pill>}>
        <div className="hw-chips" aria-label="Component states" data-testid="hw-counts">
          {counts.map(([k, n]) => { const m = stateMeta(k); return <span key={k} className={`hw-chip hw-${m.tone}`}><i aria-hidden="true">{m.glyph}</i>{n} {k.replaceAll('_', ' ')}</span>; })}
        </div>
        {!dev.live && !dev.simulated && <p className="tq-callout tq-small" role="note" data-testid="hw-stale-note">
          {dev.connection === 'DISCONNECTED' || !dev.device_id ? 'No device data. Components are listed from the firmware configuration; none is reported as working.' : 'The device has stopped sending fresh data. Its parts are shown as stale (last known), not removed.'}</p>}
        {d.sync && d.sync.firmware_matches_source === false && <p className="tq-callout warn tq-small" role="alert" data-testid="hw-fw-mismatch">
          The device runs firmware {d.sync.running_firmware}, but this repository's source is {d.sync.source_firmware}. The pin table shown is the source's, so it may not describe the running image.</p>}
        <ErrorBox error={inv.error} />
        {groups.map((g) => (
          <section key={g.name} aria-label={GROUP_LABEL[g.name] || g.name} className="hw-group">
            <h3 className="hw-group-title">{GROUP_LABEL[g.name] || g.name}</h3>
            <ul className="hw-comps">{g.items.map((it) => <ComponentCard key={it.id} item={it} admin={admin} onChange={() => { inv.reload(); events.reload(); stream.refresh?.(); }} />)}</ul>
          </section>))}
        <p className="tq-small tq-muted hw-sync">{d.sync?.note}</p>
      </Card>
      <Disclosure summary="Recent hardware changes" meta={(events.data?.events || []).length ? `${events.data.events.length} recorded` : 'none yet'} testid="hw-changes">
        {!(events.data?.events || []).length ? <Empty>No changes recorded yet. A change is recorded only after it persists, so a flicker is not a change.</Empty> : (
          <ol className="hw-history">{events.data.events.map((e, i) => <li key={i}><span className="tq-num">{hhmmss(e.at)}</span> <strong>{e.type.replaceAll('_', ' ')}</strong>{e.component ? ` · ${e.component}` : ''} — {e.text}</li>)}</ol>)}
      </Disclosure>
      <Disclosure summary="What can be discovered, and what cannot" meta="no probing" testid="hw-discovery">
        <p className="tq-small">Evidence comes from the firmware's own reports ({d.discovery.mode}). TORQVA does not scan buses or switch outputs to look for parts.</p>
        <h4 className="tq-mon-subhead">Identified or validated from the device</h4>
        <ul className="tq-list">{d.discovery.supported.map((t) => <li key={t}>{t}</li>)}</ul>
        <h4 className="tq-mon-subhead">Not possible from software</h4>
        <ul className="tq-list">{d.discovery.not_supported.map((t) => <li key={t}>{t}</li>)}</ul>
        <p className="tq-small tq-muted">{d.discovery.unidentified_text}</p>
      </Disclosure>
    </div>);
}
