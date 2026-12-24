// Sensor Calibration: select a sensor → provide a reference → preview the fit → validate → save. The correction is applied by TORQVA's host as a DERIVED value
// next to the raw MEASURED one; the firmware, the safety limits and the recordings keep seeing the raw reading. A constant compiled into the firmware
// (pulses per revolution, the shunt) is only ever PROPOSED here.
import React, { useState } from 'react';
import { Gauge, Camera, Trash2, History as HistoryIcon, Save } from 'lucide-react';
import { api } from '../shared/api.js';
import { Card, Empty, ErrorBox, Pill, StepTracker, DataTable, Disclosure } from '../components/components.jsx';
import { PROV_TONE, SHAPE, usePoll, when } from './hwUtil.js';

const UNITS = { V: ['V', 'mV'], A: ['A', 'mA'], '°C': ['°C', 'K', '°F'], g: ['g', 'm/s²'], rpm: ['rpm', 'rps', 'Hz'], dBFS: ['dBFS'] };
const STATUS = { not_calibrated: ['off', '–', 'Not calibrated'], calibrated: ['ok', '✓', 'Calibrated'], review: ['warn', '!', 'Review after firmware change'], recalibrate: ['crit', '✕', 'Does not apply to this device: recalibrate'] };
const num = (v, d = 4) => (Number.isFinite(Number(v)) ? Number(Number(v).toPrecision(d)) : '—');

function FitList({ fit }) {
  if (!fit) return null;
  return <dl className="tq-kv tq-small">{Object.entries(fit).map(([k, v]) => <React.Fragment key={k}><dt>{k.replaceAll('_', ' ')}</dt><dd className="tq-num">{typeof v === 'number' ? num(v) : String(v)}</dd></React.Fragment>)}</dl>;
}

function Wizard({ ch, source, admin, operator, onClose, onSaved }) {
  const [points, setPoints] = useState([]);
  const [ref, setRef] = useState({ value: '', unit: ch.unit });
  const [cap, setCap] = useState(null);
  const [shunt, setShunt] = useState('');
  const [pv, setPv] = useState(null);
  const [stage, setStage] = useState('collect');            // collect → compare → validate → save
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const baseline = ch.kind === 'baseline';
  const ctx = ch.needs_shunt ? { shunt_ohm_confirmed: Number(shunt) || null } : {};
  const body = { points: points.map((p) => ({ reference: p.reference, unit: p.unit, measured: p.measured, std: p.std, n: p.n, stable: p.stable })), context: ctx };
  const run = async (fn) => { setBusy(true); setErr(null); try { await fn(); } catch (e) { setErr(e); } finally { setBusy(false); } };
  const capture = () => run(async () => { setCap(null); setCap(await api.hwCalCapture(ch.channel, 8)); });
  const add = () => {
    if (!cap) return;
    setPoints((p) => [...p, { reference: baseline ? 0 : Number(ref.value), unit: baseline ? ch.unit : ref.unit, measured: cap.mean, std: cap.std, n: cap.n, stable: cap.stable }]);
    setCap(null); setRef({ value: '', unit: ref.unit }); setPv(null); setStage('collect');
  };
  const preview = () => run(async () => { setStage('compare'); const r = await api.hwCalPreview(ch.channel, body); setPv(r); setStage('validate'); });
  const save = () => run(async () => { setStage('save'); await api.hwCalSave(ch.channel, body); onSaved(); });
  const order = ['collect', 'compare', 'validate', 'save'];
  const at = order.indexOf(stage);
  const steps = [['collect', 'Collecting'], ['compare', 'Comparing'], ['validate', 'Validating'], ['save', 'Saving']].map(([k, label], i) => ({ key: k, label, state: err && i === at ? 'failed' : i < at ? 'done' : i === at ? 'active' : 'pending' }));
  const refOk = baseline || (ref.value !== '' && Number.isFinite(Number(ref.value)));
  return (
    <Card title={`Calibrate: ${ch.label}`} icon={Gauge} id="hw-cal-wizard" testid="hw-cal-wizard" sub={`Reference: ${ch.reference}`} right={<button type="button" className="tq-btn tq-small" onClick={onClose}>Close</button>}>
      <StepTracker steps={steps} label="Calibration progress" testid="hw-cal-steps" />
      <ol className="hw-wiz">
        <li>
          <h4>1 · Reference and measurement</h4>
          <p className="tq-small tq-muted">{ch.sensor === 'a3144' ? 'Run the shaft at a steady speed from Live Monitor first: this page never starts the motor. ' : ''}Hold the condition steady, enter what the reference instrument reads, then capture the device's reading (8 s average).</p>
          {ch.needs_shunt && (
            <label>Shunt resistance fitted on the INA219 board (Ω; firmware assumes {source.shunt_ohm} Ω)
              <input type="number" step="0.001" value={shunt} onChange={(e) => setShunt(e.target.value)} data-testid="hw-cal-shunt" />
            </label>)}
          <div className="hw-inline">
            {!baseline && (<>
              <label>Reference reading<input type="number" step="any" value={ref.value} onChange={(e) => setRef({ ...ref, value: e.target.value })} data-testid="hw-cal-ref" /></label>
              <label>Unit<select value={ref.unit} onChange={(e) => setRef({ ...ref, unit: e.target.value })}>{(UNITS[ch.unit] || [ch.unit]).map((u) => <option key={u}>{u}</option>)}</select></label></>)}
            <button type="button" className="tq-btn" disabled={busy || !operator || !refOk} onClick={capture} data-testid="hw-cal-capture"><Camera size={14} aria-hidden="true" /> {busy && stage === 'collect' ? 'Capturing…' : 'Capture measurement'}</button>
          </div>
          {cap && (
            <p className={`tq-callout tq-small ${cap.stable ? 'ok' : 'warn'}`} role="status" data-testid="hw-cal-captured">
              Device reads <strong className="tq-num">{num(cap.mean)} {cap.unit}</strong> ± {num(cap.std, 2)} over {cap.n} samples <Pill tone="ok">MEASURED</Pill>{!cap.stable && <> · <strong>{cap.note}</strong></>}
              {' '}<button type="button" className="tq-btn tq-small" onClick={add} data-testid="hw-cal-add" disabled={!cap.stable}>Add this point</button>
            </p>)}
          {points.length > 0 && (
            <ul className="hw-points" aria-label="Calibration points" data-testid="hw-cal-points">
              {points.map((p, i) => <li key={i}>{baseline ? 'Quiet-room baseline' : `Reference ${num(p.reference)} ${p.unit}`} → device {num(p.measured)} {ch.unit}
                <button type="button" className="tq-btn tq-small" aria-label={`Remove point ${i + 1}`} onClick={() => { setPoints(points.filter((_, j) => j !== i)); setPv(null); }}><Trash2 size={12} aria-hidden="true" /></button></li>)}
            </ul>)}
          <p className="tq-small tq-muted">{ch.min_points} point{ch.min_points > 1 ? 's' : ''} needed{ch.kind === 'linear' && ch.min_points > 1 ? ', spread widely across the range' : ''}.</p>
        </li>
        <li>
          <h4>2 · Preview and validate</h4>
          <button type="button" className="tq-btn" disabled={busy || !points.length || !operator} onClick={preview} data-testid="hw-cal-preview">Preview the correction</button>
          {pv && (
            <div data-testid="hw-cal-result">
              <p className={`tq-callout tq-small ${pv.passed ? 'ok' : 'crit'}`} role="status"><strong>{pv.passed ? 'Validation passed' : 'Not valid: nothing can be saved'}</strong></p>
              {pv.reasons?.length > 0 && <ul className="tq-list" aria-label="Reasons">{pv.reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
              <FitList fit={pv.fit} />
              {pv.before && pv.after && <p className="tq-small">Error against the reference (RMSE): before <strong className="tq-num">{num(pv.before.rmse)}</strong> → after <strong className="tq-num">{num(pv.after.rmse)}</strong> {ch.unit}.</p>}
              {pv.firmware_proposal && (
                <p className="tq-callout info tq-small" role="note" data-testid="hw-cal-proposal"><strong>Proposal for Firmware Manager.</strong> Change <code>{pv.firmware_proposal.constant}</code> in <code>{pv.firmware_proposal.file}</code> from {pv.firmware_proposal.current} to {pv.firmware_proposal.proposed}. {pv.firmware_proposal.how} This page does not change firmware.</p>)}
              <p className="tq-small tq-muted">The corrected value is shown as <Pill tone="info">DERIVED</Pill>; the raw reading stays MEASURED and is what the operating-limit warnings, telemetry and recordings use. {pv.plausibility}.</p>
            </div>)}
        </li>
        <li>
          <h4>3 · Save</h4>
          <button type="button" className="tq-btn tq-primary" disabled={busy || !admin || !pv?.passed} onClick={save} data-testid="hw-cal-save"><Save size={14} aria-hidden="true" /> Save calibration</button>
          {!admin && <p className="tq-small tq-muted">Saving needs the admin role. The previous calibration stays active until a valid one is saved, and every record is kept in the history.</p>}
        </li>
      </ol>
      <ErrorBox error={err} />
    </Card>);
}

function ChannelHistory({ ch, admin, onChange }) {
  const [err, setErr] = useState(null);
  const restore = async (id) => { setErr(null); try { await api.hwCalRestore(ch.channel, id); onChange(); } catch (e) { setErr(e); } };
  if (!ch.history?.length) return null;
  return (
    <Disclosure summary="History" meta={`${ch.history.length} record${ch.history.length > 1 ? 's' : ''}`} testid={`hw-cal-hist-${ch.channel}`}>
      <ErrorBox error={err} />
      <DataTable caption={`${ch.label} calibration history`} rows={ch.history} rowKey={(r) => r.id} stack
        columns={[{ key: 'at', label: 'When', render: (r) => when(r.at) }, { key: 'by', label: 'By', render: (r) => r.by }, { key: 'a', label: 'Action', render: (r) => (r.action || 'saved').replaceAll('_', ' ') },
          { key: 'f', label: 'Fit', render: (r) => (r.fit ? Object.entries(r.fit).filter(([, v]) => typeof v === 'number').slice(0, 2).map(([k, v]) => `${k.replaceAll('_', ' ')} ${num(v)}`).join(' · ') : '—') },
          { key: 's', label: 'State', render: (r) => (r.id === ch.active?.id ? <Pill tone="ok">Active</Pill> : r.superseded_at ? 'Superseded' : '—') },
          { key: 'x', label: '', render: (r) => (admin && r.id !== ch.active?.id ? <button type="button" className="tq-btn tq-small" onClick={() => restore(r.id)}>Restore</button> : null) }]} />
    </Disclosure>);
}

export function Calibration({ role }) {
  const cal = usePoll(() => api.hwCalibration(), 3000, [], SHAPE.calibration);
  const [open, setOpen] = useState(null);
  const admin = role === 'admin';
  const operator = admin || role === 'operator';
  const d = cal.data;
  if (!d) return cal.error ? <ErrorBox error={cal.error} /> : <Empty loading>Reading calibration records…</Empty>;
  const ch = open && d.channels.find((c) => c.channel === open);
  return (
    <div className="hw-page" data-testid="hw-calibration">
      <p className="tq-callout tq-small" role="note">Calibration here corrects how TORQVA <em>reads</em> a sensor on this computer. It never rewrites the device's own measurement, an operating limit or a recording. Compile-time constants (pulses per revolution, shunt value) can only be proposed to Firmware Manager.</p>
      {d.load_problem && <p className="tq-callout warn tq-small" role="alert" data-testid="hw-cal-load-problem">{d.load_problem}</p>}
      <ErrorBox error={cal.error} />
      {ch && <Wizard key={ch.channel} ch={ch} source={d.source} admin={admin} operator={operator} onClose={() => setOpen(null)} onSaved={() => { setOpen(null); cal.reload(); }} />}
      <div className="hw-calgrid">
        {d.channels.map((c) => {
          const [tone, glyph, word] = STATUS[c.status] || STATUS.not_calibrated;
          return (
            <Card key={c.channel} title={c.label} id={`hw-cal-${c.channel}`} testid={`hw-cal-${c.channel}`} sub={`${c.sensor.toUpperCase()} · ${c.sensor_state_label || 'no state'}`}
              right={<span className={`hw-chip hw-${tone}`}><i aria-hidden="true">{glyph}</i>{word}</span>}>
              <dl className="tq-kv tq-small">
                <dt>Raw reading</dt><dd>{c.live.raw ? <><span className="tq-num">{num(c.live.raw.value)} {c.unit}</span> <Pill tone={PROV_TONE.MEASURED}>MEASURED</Pill></> : 'not available'}</dd>
                <dt>Corrected</dt><dd>{c.corrected ? <><span className="tq-num">{num(c.corrected.value)} {c.unit}</span> <Pill tone="info">DERIVED</Pill></> : c.active ? 'not applied (see applicability)' : 'no calibration'}</dd>
                {c.active && <><dt>Active record</dt><dd>{when(c.active.at)} by {c.active.by}</dd></>}
                {c.applicability?.reasons?.length > 0 && <><dt>Applicability</dt><dd>{c.applicability.reasons.join('; ')}</dd></>}
              </dl>
              <button type="button" className="tq-btn tq-small" onClick={() => setOpen(c.channel)} disabled={!operator} data-testid={`hw-cal-start-${c.channel}`}><HistoryIcon size={13} aria-hidden="true" /> {c.active ? 'Recalibrate' : 'Calibrate'}</button>
              <ChannelHistory ch={c} admin={admin} onChange={cal.reload} />
            </Card>);
        })}
      </div>
      {d.functional.map((f) => <p key={f.sensor} className="tq-small tq-muted">{f.text}</p>)}
    </div>);
}
