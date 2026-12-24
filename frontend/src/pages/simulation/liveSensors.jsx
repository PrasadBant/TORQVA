// Live Monitor (simulation): every virtual sensor's measurement and validity, the high-rate ADXL345 waveform, and, in a separate panel, the simulator's
// ground truth. Measurements come from the last window (what a real sensor chain would deliver); ground truth is the simulator's own hidden state and is
// never mixed into the measurement tiles. Fields the backend does not send are not drawn (no zeros, no placeholders).
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Radio, EyeOff } from 'lucide-react';
import { Card, Empty, Pill, ProvBadge, fmt, MetricList, title } from '../../components/components.jsx';
import { api } from '../../shared/api.js';
import { SENSOR_LABEL, readAccelSamples } from './engineModel.js';
import { canCall, finite } from './simUi.jsx';
import { simErrorText } from './simErrors.js';

// [window key, label, unit, digits, always shown]
const SENSORS = [
  { id: 'hall', valid: ['hall_valid'], items: [['rpm', 'Speed', 'rpm', 0, true], ['hall_pulses', 'Pulses in window', '', 0], ['duty', 'Drive duty (applied)', '%', 1], ['duty_target', 'Drive duty (target)', '%', 1]] },
  { id: 'ina219', valid: ['ina219_valid', 'ina_valid'], items: [['voltage', 'Bus voltage', 'V', 2, true], ['current', 'Current', 'A', 3, true], ['power', 'Power', 'W', 1]] },
  { id: 'adxl345', valid: ['adxl345_valid', 'adxl_valid', 'accel_valid'], items: [['vib_rms', 'Vibration RMS', 'g', 3, true], ['vib_peak', 'Peak', 'g', 3], ['vib_crest', 'Crest factor', '', 2], ['vib_dom_freq', 'Dominant frequency', 'Hz', 1],
    ['v1x', '1× order', 'g', 4], ['v2x', '2× order', 'g', 4], ['v3x', '3× order', 'g', 4], ['vhf', 'Broadband (VHF)', 'g', 4], ['accel_x', 'X axis', 'g', 3], ['accel_y', 'Y axis', 'g', 3], ['accel_z', 'Z axis', 'g', 3]] },
  { id: 'ds18b20', valid: ['ds18b20_valid', 'temp_valid'], items: [['housing', 'Housing temperature', '°C', 1, true]] },
  { id: 'inmp441', valid: ['sound_valid', 'inmp441_valid'], items: [['sound_dbfs', 'Level (uncalibrated dBFS, not dB SPL)', 'dBFS', 1, true], ['sound_rms', 'RMS', '', 4], ['sound_peak', 'Peak', '', 4], ['sound_crest', 'Crest factor', '', 2],
    ['sound_dom_freq', 'Dominant frequency', 'Hz', 0], ['sound_centroid', 'Spectral centroid', 'Hz', 0]] },
];

const validOf = (w, keys) => { for (const k of keys) if (typeof w?.[k] === 'boolean') return w[k]; return null; };

/** One tile per virtual sensor: its measurements and whether the sensor reports them valid. An invalid sensor's numbers read UNAVAILABLE. */
export function SensorTiles({ d, stale }) {
  const s = d.status || {};
  const w = s.last_window;
  const hw = s.sim_hardware || {};
  const events = hw.rfid?.events || [];
  const lastRfid = events[events.length - 1];
  if (!w) return <Empty>No window yet. The sensors report once the simulation has run.</Empty>;
  const windowBad = w.valid === false;
  return (
    <div className="tq-sx-sensors" data-testid="sim-sensors">
      {SENSORS.map((sn) => {
        const ok = validOf(w, sn.valid);
        const bad = windowBad || ok === false || stale;
        const items = sn.items.filter(([k, , , , always]) => always || finite(w[k])).map(([k, label, unit, digits]) => (
          { key: k, label, unit, value: bad || !finite(w[k]) ? null : fmt(w[k], digits), missingText: stale ? 'STALE' : 'UNAVAILABLE', prov: 'SIMULATED' }));
        return (
          <section key={sn.id} className="tq-sx-sensor" data-testid={`sensor-${sn.id}`} aria-label={SENSOR_LABEL[sn.id]}>
            <header><h4>{SENSOR_LABEL[sn.id]}</h4>
              <Pill tone={bad ? 'crit' : ok === null ? 'off' : 'ok'}>{windowBad ? 'window invalid' : ok === false ? 'invalid' : ok === null ? 'validity not reported' : 'valid'}</Pill></header>
            <MetricList label={`${SENSOR_LABEL[sn.id]} measurements`} items={items} />
            {sn.id === 'inmp441' && w.sound_clipping === true && <p className="tq-small tq-callout warn" role="status">The microphone input is clipping.</p>}
            {sn.id === 'hall' && w.pwm_saturated === true && <p className="tq-small tq-callout warn" role="status">The drive is saturated: it cannot reach the requested speed.</p>}
          </section>);
      })}
      <section className="tq-sx-sensor" data-testid="sensor-rc522" aria-label={SENSOR_LABEL.rc522}>
        <header><h4>{SENSOR_LABEL.rc522} (RFID)</h4><Pill tone={events.length ? 'info' : 'off'}>{events.length ? `${events.length} event(s)` : 'no events'}</Pill></header>
        <p className="tq-small">{lastRfid ? `Last: ${lastRfid.action} (${lastRfid.authorized ? 'registered' : 'denied'}${lastRfid.reason ? `, ${lastRfid.reason}` : ''})` : 'No card has been presented in this run.'}</p>
      </section>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------------------- high-rate accelerometer

/** Min/max buckets so a spike survives; at most `cols` x 2 points are drawn. */
export function bucketMinMax(rows, key, cols = 300) {
  const n = rows.length;
  if (n <= cols * 2) return rows;
  const size = n / cols; const out = [];
  for (let c = 0; c < cols; c += 1) {
    const slice = rows.slice(Math.floor(c * size), Math.floor((c + 1) * size));
    let lo = null; let hi = null;
    for (const r of slice) if (finite(r[key])) { if (lo === null || r[key] < lo[key]) lo = r; if (hi === null || r[key] > hi[key]) hi = r; }
    if (lo && hi) out.push(...(lo.t <= hi.t ? [lo, hi] : [hi, lo]));
  }
  return out;
}

const AXES = [['x', 'X', 'var(--tq-sig-rpm)'], ['y', 'Y', 'var(--tq-sig-temp)'], ['z', 'Z', 'var(--tq-sig-vib)']];

/** The last second of 800 Hz accelerometer samples as three decimated traces. Plain SVG: no per-frame work, one redraw per backend window. */
export function AccelWaveform({ rows }) {
  const W = 640; const H = 180; const P = { l: 44, r: 8, t: 8, b: 22 };
  const view = useMemo(() => {
    const shown = AXES.map(([k, name, color]) => ({ k, name, color, pts: bucketMinMax(rows, k) }));
    const all = shown.flatMap((a) => a.pts.map((r) => r[a.k])).filter(finite);
    const ts = rows.map((r) => r.t);
    if (!all.length) return null;
    let lo = Math.min(...all); let hi = Math.max(...all);
    if (hi - lo < 1e-6) { lo -= 0.5; hi += 0.5; }
    const t0 = Math.min(...ts); const t1 = Math.max(...ts);
    const X = (t) => P.l + ((t - t0) / Math.max(t1 - t0, 1e-9)) * (W - P.l - P.r);
    const Y = (v) => P.t + (1 - (v - lo) / (hi - lo)) * (H - P.t - P.b);
    return { shown, lo, hi, t0, t1, X, Y };
  }, [rows]);
  if (!view) return <Empty>The accelerometer returned no valid samples for this window.</Empty>;
  const { shown, lo, hi, t0, t1, X, Y } = view;
  return (
    <div role="img" aria-label={`ADXL345 acceleration, ${rows.length} samples over ${fmt((t1 - t0) * 1000, 0)} ms, three axes`} data-testid="accel-chart" className="tq-chart">
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" height={H} preserveAspectRatio="none">
        <line x1={P.l} y1={H - P.b} x2={W - P.r} y2={H - P.b} stroke="var(--tq-border)" />
        <line x1={P.l} y1={P.t} x2={P.l} y2={H - P.b} stroke="var(--tq-border)" />
        <text x={P.l - 6} y={P.t + 9} textAnchor="end" fontSize="11" fill="var(--tq-text-2)">{fmt(hi, 2)}</text>
        <text x={P.l - 6} y={H - P.b} textAnchor="end" fontSize="11" fill="var(--tq-text-2)">{fmt(lo, 2)}</text>
        <text x={P.l} y={H - 6} fontSize="11" fill="var(--tq-text-2)">t = {fmt(t0, 2)} s</text>
        <text x={W - P.r} y={H - 6} textAnchor="end" fontSize="11" fill="var(--tq-text-2)">{fmt(t1, 2)} s</text>
        {shown.map((a) => <polyline key={a.k} fill="none" stroke={a.color} strokeWidth="1.2" vectorEffect="non-scaling-stroke"
          points={a.pts.filter((r) => finite(r[a.k])).map((r) => `${X(r.t).toFixed(1)},${Y(r[a.k]).toFixed(1)}`).join(' ')} />)}
      </svg>
      <p className="tq-small tq-muted">{shown.map((a) => <span key={a.k} style={{ marginRight: 12 }}><span aria-hidden="true" style={{ display: 'inline-block', width: 12, height: 3, marginRight: 4, verticalAlign: 'middle', background: a.color }} />{a.name}</span>)}g · decimated to the extremes of each bucket</p>
    </div>
  );
}

/** Fetches the newest accelerometer window when the simulation time moves. Its own errors stay inside the card; they never reach the page's polling state. */
export function AccelCard({ active, tick }) {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState(null);
  const busy = useRef(false);
  useEffect(() => {
    if (!active || !canCall() || busy.current) return undefined;
    let live = true; busy.current = true;
    api.simSamples('adxl345', 1).then((r) => { if (live) { setRows(readAccelSamples(r)); setErr(null); } })
      .catch((e) => { if (live) setErr(e); }).finally(() => { busy.current = false; });
    return () => { live = false; busy.current = false; };
  }, [active, tick]);
  return (
    <Card title="ADXL345 high-rate samples" id="sim-accel-h" icon={Radio} right={<ProvBadge kind="SIMULATED" />} sub="Newest simulated window, 800 Hz, as the sensor chain delivers it" testid="sim-accel">
      {err ? <p className="tq-muted tq-small" role="status" data-testid="accel-unavailable">High-rate samples are not available: {simErrorText(err)}</p>
        : rows.length ? <AccelWaveform rows={rows} /> : <Empty>No high-rate samples yet.</Empty>}
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------------------- ground truth

const scalar = (v) => (typeof v === 'number' ? (Number.isFinite(v) ? fmt(v, Math.abs(v) >= 100 ? 0 : Math.abs(v) >= 1 ? 2 : 4) : '—') : typeof v === 'boolean' ? (v ? 'yes' : 'no') : String(v));

/** The simulator's hidden state. The title is fixed: this is what the AI does not see, shown to the experimenter only. */
export function GroundTruthPanel({ d }) {
  const s = d.status || {};
  const gt = s.ground_truth;
  const faults = Array.isArray(s.faults) ? s.faults : null;
  const active = Array.isArray(gt?.active_faults) ? gt.active_faults : [];
  // The backend serves the engine's energy accumulators as `energy_j` and the true speed as `rpm_true` (MotorSim.ground_truth()).
  const energyObj = gt?.energy_j && typeof gt.energy_j === 'object' ? gt.energy_j : gt?.energies && typeof gt.energies === 'object' ? gt.energies : null;
  const energies = energyObj ? Object.entries(energyObj).filter(([, v]) => finite(v)) : [];
  const rest = gt ? Object.entries(gt).filter(([k, v]) => !['active_faults', 'energies', 'energy_j', 'rpm', 'true_rpm', 'rpm_true', 'label', 'hidden_from_ai', 'provenance'].includes(k) && (typeof v === 'number' || typeof v === 'boolean' || typeof v === 'string')) : [];
  const trueRpm = finite(gt?.rpm_true) ? gt.rpm_true : finite(gt?.true_rpm) ? gt.true_rpm : finite(gt?.rpm) ? gt.rpm : null;
  return (
    <aside className="tq-sx-truth" aria-labelledby="sim-gt-h" data-testid="ground-truth">
      <h3 id="sim-gt-h"><EyeOff size={15} aria-hidden="true" /> Ground truth (hidden from AI)</h3>
      <p className="tq-small tq-muted">The simulator&apos;s own true state. No detector, classifier, predictor or Copilot receives it; it is shown here so you can judge their answers.</p>
      {!gt ? <p className="tq-small" role="status">No ground truth for this run (none has been produced yet, or the engine does not report it).</p> : (
        <>
          <dl className="tq-sx-kv">
            <div><dt>True shaft speed</dt><dd className="tq-num"><strong>{trueRpm === null ? '—' : `${fmt(trueRpm, 1)} rpm`}</strong></dd></div>
            <div><dt>Faults active now</dt><dd><strong>{active.length}</strong></dd></div>
          </dl>
          {active.length > 0 && (
            <ul className="tq-small" data-testid="gt-active-faults" aria-label="Active faults">
              {active.map((f, i) => <li key={f.id || i}><strong>{title(f.kind)}</strong> level {finite(f.level) ? fmt(f.level, 2) : '—'}{f.hypothesis ? ` · maps to ${title(f.hypothesis)}` : ''}{f.id ? <span className="tq-muted"> ({f.id})</span> : null}</li>)}
            </ul>)}
          {energies.length > 0 && (
            <dl className="tq-sx-kv tq-mt" aria-label="Energy accumulators" data-testid="gt-energies">
              {energies.map(([k, v]) => <div key={k}><dt>{title(k)}</dt><dd className="tq-num">{fmt(v, 3)} J</dd></div>)}
            </dl>)}
          {rest.length > 0 && (
            <dl className="tq-sx-kv tq-mt" aria-label="Other true values">
              {rest.map(([k, v]) => <div key={k}><dt>{title(k)}</dt><dd className="tq-num">{scalar(v)}</dd></div>)}
            </dl>)}
        </>)}
      {faults && (
        <div className="tq-mt" data-testid="gt-schedule">
          <h4 className="tq-small">Fault schedule (your own injection)</h4>
          {!faults.length ? <p className="tq-small tq-muted">No faults are scheduled.</p> : (
            <ul className="tq-small">{faults.map((f, i) => <li key={f.id || i}>{title(f.kind)} · severity {fmt(f.severity, 2)} · from t = {fmt(f.start_s, 0)} s{finite(f.duration_s) ? ` for ${fmt(f.duration_s, 0)} s` : ''}{finite(f.level) ? ` · level now ${fmt(f.level, 2)}` : ''}{f.sensor ? ` · ${SENSOR_LABEL[f.sensor] || f.sensor}` : ''}</li>)}</ul>)}
        </div>)}
    </aside>
  );
}
