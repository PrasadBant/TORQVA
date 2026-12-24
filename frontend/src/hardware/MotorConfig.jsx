// Motor Configuration: read-only. Four different claims are kept in four columns, because a value in one is not evidence for another:
//   rated (the manufacturer), firmware-configured (what the source sets), effective (what the device reports it applies now), validated (what was physically shown).
// Motor control (START, STOP, speed) stays in Live Monitor; this page has no such control.
import React from 'react';
import { Cog } from 'lucide-react';
import { api } from '../shared/api.js';
import { Card, Disclosure, Empty, ErrorBox, Pill } from '../components/components.jsx';
import { LimitsPanel } from '../safety/limits.jsx';
import { SHAPE, usePoll } from './hwUtil.js';
import { NeedsFirmware } from './Peripherals.jsx';

const pct = (v) => (v === null || v === undefined ? 'not reported' : `${v} %`);
const show = (v) => (Array.isArray(v) ? v.filter((x) => x !== null && x !== undefined).join(' – ') : v);
function Cell({ v, none = 'not reported' }) {
  if (!v || (v.value === null || v.value === undefined || (Array.isArray(v.value) && v.value.every((x) => x == null))) && !v.text) return <span className="tq-muted">{none}</span>;
  const has = v.value !== null && v.value !== undefined && !(Array.isArray(v.value) && v.value.every((x) => x == null));
  return (<>{has && <strong className="tq-num">{show(v.value)}{v.unit ? ` ${v.unit}` : ''}</strong>}{v.text && <span className="tq-small tq-muted hw-celltext">{v.text}</span>}</>);
}

export function MotorConfig({ role }) {
  const m = usePoll(() => api.hwMotor(), 5000, [], SHAPE.motor);
  const d = m.data;
  if (!d) return m.error ? <ErrorBox error={m.error} /> : <Empty loading>Reading the motor configuration…</Empty>;
  const ff = d.advanced.feedforward;
  return (
    <div className="hw-page" data-testid="hw-motor">
      <Card title="Motor and drive" icon={Cog} id="hw-motor-card" sub="Read-only · START, STOP and speed are in Live Monitor" right={<Pill tone={d.live ? 'ok' : 'off'}>{d.live ? 'Device connected' : 'No device: effective values unknown'}</Pill>}>
        <ErrorBox error={m.error} />
        <div className="tq-table-wrap is-stack"><table className="tq-table hw-motortable" data-testid="hw-motor-table">
          <caption className="tq-sr">Motor configuration by source</caption>
          <thead><tr><th scope="col">Parameter</th><th scope="col">Rated<span className="hw-th-sub">manufacturer</span></th><th scope="col">Firmware-configured<span className="hw-th-sub">source code</span></th>
            <th scope="col">Effective<span className="hw-th-sub">reported by the device now</span></th><th scope="col">Validated<span className="hw-th-sub">physically shown</span></th></tr></thead>
          <tbody>{d.rows.map((r) => (
            <tr key={r.key} data-testid={`hw-motor-${r.key}`}>
              <th scope="row" data-label="Parameter">{r.label}</th>
              <td data-label="Rated"><Cell v={r.rated} none="not recorded" /></td>
              <td data-label="Firmware-configured"><Cell v={r.firmware} none="—" /></td>
              <td data-label="Effective"><Cell v={r.effective} none={d.live ? 'not reported' : 'no device'} /></td>
              <td data-label="Validated"><Cell v={r.validated} none="not validated" /></td>
            </tr>))}</tbody></table></div>
        <ul className="tq-list tq-small" aria-label="Not verified">{d.not_verified.map((t) => <li key={t}><strong>NOT VERIFIED:</strong> {t}</li>)}</ul>
      </Card>
      {d.needs_firmware?.length > 0 && <NeedsFirmware list={d.needs_firmware} testid="hw-motor-needs-firmware" />}
      <Disclosure summary="Controller parameters (advanced)" meta="compile-time, from firmware/src/main.cpp" testid="hw-motor-advanced">
        <dl className="tq-kv">
          <dt>Proportional gain Kp</dt><dd className="tq-num">{d.advanced.pi.kp}</dd><dt>Integral gain Ki</dt><dd className="tq-num">{d.advanced.pi.ki}</dd>
          <dt>Maximum PI trim</dt><dd className="tq-num">{d.advanced.pi.max_trim_pct} %</dd><dt>Dead-band</dt><dd className="tq-num">{d.advanced.pi.deadband_rpm} rpm / {d.advanced.pi.deadband_pct}</dd>
          <dt>Gain scaling with voltage</dt><dd>{d.advanced.pi.gain_scale_by_voltage ? 'on' : 'off'}</dd>
        </dl>
        <h4 className="tq-mon-subhead">Feed-forward duty by speed</h4>
        <p className="tq-small tq-muted">{ff.note}</p>
        <div className="hw-two"><div><h5>{ff.v_nom_v} V table</h5><ul className="tq-list tq-num">{ff.table_12v.map(([r, p]) => <li key={r}>{r} rpm → {p} %</li>)}</ul></div>
          <div><h5>{ff.v_nom_20v} V table (provisional)</h5><ul className="tq-list tq-num">{ff.table_20v.map(([r, p]) => <li key={r}>{r} rpm → {p} %</li>)}</ul></div></div>
        {d.advanced.live_controller && <p className="tq-small">Last controller step: feed-forward {pct(d.advanced.live_controller.ff_pct)}, P {pct(d.advanced.live_controller.p_pct)}, I {pct(d.advanced.live_controller.i_pct)} (from the device).</p>}
        <p className="tq-small tq-muted">These values are shown, not edited here. Changing a gain is a firmware change (Firmware Manager) and needs its own validation.</p>
      </Disclosure>
      <Disclosure summary="Protections and operating limits" meta="warnings in TORQVA only; the current firmware evaluates no protective trip" testid="hw-motor-protections">
        <p className="tq-callout warn tq-small" role="note" data-testid="hw-motor-no-trip">{d.protections.effective_text} STOP stops the motor.</p>
        <p className="tq-small">Values stored in the firmware source:</p>
        <ul className="tq-list">{d.protections.source.map((p) => <li key={p.name}><strong>{p.name}:</strong> {p.value}{p.unit ? ` ${p.unit}` : ''} <span className="tq-muted">({p.note})</span></li>)}</ul>
        <LimitsPanel role={role} />
      </Disclosure>
    </div>);
}
