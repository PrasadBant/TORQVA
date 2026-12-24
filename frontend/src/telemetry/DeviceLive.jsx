import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Activity, Gauge, Move3d, Plug, ShieldCheck, SlidersHorizontal, Thermometer, Volume2, Waves, Zap } from 'lucide-react';
import { api, ApiError } from '../shared/api.js';
import { AlertPanel, Card, ChartPanel, DataTable, ErrorBox, MetricList, Pill, SourceTag, fmt, title } from '../components/components.jsx';
import { HistoryChart } from '../shared/lazyCharts.jsx';
import { TelemetryWindowControl } from '../shared/windows.jsx';
import { CopySummaryButton } from '../shared/recording.jsx';
import { useAlarmContext, RpmAlarmBanner } from '../safety/alarmContext.jsx';
import { ago, clock, originOf, readingOf, classifyOperatingSeverity, SEVERITY_TIER_TONE } from './devicePresentation.js';

function samePoints(a, b) {
  if (a === b) return true;
  if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i]?.[0] !== b[i]?.[0] || a[i]?.[1] !== b[i]?.[1]) return false;
  }
  return true;
}

function extractBatchHistories(res, signals) {
  if (!res || typeof res !== 'object' || Array.isArray(res)) return null;
  const container = res.series || res.signals || res.histories
    || (signals.some((s) => Array.isArray(res[s]) || Array.isArray(res[s]?.points)) ? res : null);
  if (!container || typeof container !== 'object' || Array.isArray(container)) return null;
  return signals.map((s) => {
    const entry = container[s];
    const pts = Array.isArray(entry) ? entry : Array.isArray(entry?.points) ? entry.points : [];
    return [s, pts];
  });
}

/* ------------------------------------------------------------------ Device history (Live Monitor, Overview mini charts) */
/** Polls /device/histories (falling back to /device/history when unavailable) while `enabled`. Each series is [[unix, value|null]]; null is an invalid reading (a gap), never zero.
 *  Nothing is fetched without a device handshake, and the series are cleared when it is lost. */
export function useDeviceHistories(signals, seconds, enabled, everyMs = 2500) {
  const [series, setSeries] = useState({});
  const [err, setErr] = useState(null);
  const key = signals.join(',');
  const batchUnsupportedRef = useRef(false);
  useEffect(() => {
    if (!enabled) { setSeries({}); return undefined; }
    let on = true;
    const sigList = key ? key.split(',') : [];
    const applyResults = (rs) => {
      if (!on) return;
      const bad = rs.find((r) => r[2]);
      setErr(bad ? bad[2] : null);
      setSeries((prev) => {
        let changed = false;
        const next = {};
        for (const [s, p] of rs) {
          const resolved = p || prev[s] || [];
          if (prev[s] && samePoints(prev[s], resolved)) {
            next[s] = prev[s];
          } else {
            next[s] = resolved;
            changed = true;
          }
        }
        if (!changed && Object.keys(prev).length === rs.length) return prev;
        return next;
      });
    };
    const loadIndividual = () => Promise.all(sigList.map((s) => api.deviceHistory(s, seconds).then((r) => [s, Array.isArray(r?.points) ? r.points : []], (e) => [s, null, e])))
      .then(applyResults);
    const load = async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      if (!sigList.length) { applyResults([]); return; }
      if (!batchUnsupportedRef.current && typeof api.deviceHistories === 'function') {
        try {
          const res = await api.deviceHistories(sigList, seconds);
          const batch = extractBatchHistories(res, sigList);
          if (batch) {
            applyResults(batch);
            return;
          }
          batchUnsupportedRef.current = true;
        } catch (e) {
          const status = e instanceof ApiError ? e.status : e?.status;
          if (status === 404 || status === 405 || status === 501) {
            batchUnsupportedRef.current = true;
          } else {
            if (on) setErr(e);
            return;
          }
        }
      }
      await loadIndividual();
    };
    load();
    const id = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      load();
    }, everyMs);
    const onVis = () => {
      if (typeof document !== 'undefined' && !document.hidden) load();
    };
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVis);
    return () => {
      on = false;
      clearInterval(id);
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVis);
    };
  }, [key, seconds, enabled, everyMs]);
  return { series, err };
}

// Signals the device history supports, with display metadata: [key, title, unit, digits, provenance when physical, sensor colour, note].
export const LIVE_SIGNALS = [
  ['rpm', 'Speed (Hall sensor)', 'rpm', 0, 'MEASURED', 'var(--tq-sig-rpm)', 'measured shaft speed'],
  ['current', 'Current', 'A', 2, 'MEASURED', 'var(--tq-sig-current)', 'motor current'],
  ['housing', 'Housing temperature', '°C', 1, 'MEASURED', 'var(--tq-sig-temp)', 'motor housing'],
  ['voltage', 'DC bus voltage', 'V', 1, 'MEASURED', 'var(--tq-sig-voltage)', 'supply'],
  ['power', 'Motor power', 'W', 1, 'DERIVED', 'var(--tq-sig-power)', 'computed by the firmware from V × I'],
  ['acceleration', 'Total acceleration', 'g', 3, 'MEASURED', 'var(--tq-sig-vib)', 'includes gravity; raw per-axis values; NOT vibration RMS'],
  ['accel_x', 'Acceleration X (raw)', 'g', 3, 'MEASURED', 'var(--tq-sig-vib)', 'raw ADXL345 axis, gravity included'],
  ['accel_y', 'Acceleration Y (raw)', 'g', 3, 'MEASURED', 'var(--tq-sig-vib)', 'raw ADXL345 axis, gravity included'],
  ['accel_z', 'Acceleration Z (raw)', 'g', 3, 'MEASURED', 'var(--tq-sig-vib)', 'raw ADXL345 axis, gravity included'],
  ['vibration', 'Vibration RMS', 'g', 4, 'DERIVED', 'var(--tq-sig-vib)', 'windowed RMS of the dynamic acceleration, computed on the device from 400 Hz ADXL345 FIFO samples (gravity removed)'],
  ['vib_peak', 'Vibration peak', 'g', 3, 'DERIVED', 'var(--tq-sig-vib)', 'peak of the dynamic acceleration vector in the same window'],
  ['vib_dom_freq', 'Vibration dominant frequency', 'Hz', 1, 'DERIVED', 'var(--tq-sig-vib)', 'strongest spectral line between 2 and 180 Hz'],
  ['dynamic_acceleration', 'Dynamic acceleration', 'g', 4, 'DERIVED', 'var(--tq-sig-vib)', 'gravity removed per axis, from 5 Hz ADXL345 samples; a coarse motion level, not a vibration-RMS measurement'],
  ['sound_dbfs', 'Acoustic level (INMP441)', 'dBFS', 1, 'MEASURED', 'var(--tq-accent)', 'uncalibrated relative dBFS (NOT SPL)'],
  ['sound_dom_freq', 'Acoustic peak frequency', 'Hz', 0, 'MEASURED', 'var(--tq-accent)', 'parabolic-interpolated I2S FFT peak'],
  ['sound_centroid', 'Acoustic spectral centroid', 'Hz', 0, 'MEASURED', 'var(--tq-accent)', 'FFT spectral center of gravity'],
  ['setpoint', 'Target RPM', 'rpm', 0, 'COMMAND', 'var(--tq-accent)', 'commanded closed-loop target speed'],
  ['rpm_error', 'RPM error (Target - Actual)', 'rpm', 0, 'DERIVED', 'var(--tq-warn)', 'closed-loop speed tracking error'],
  ['duty', 'Drive duty (command)', '%', 1, 'COMMAND', 'var(--tq-chart-ink)', 'commanded, not measured'],
];
const LIVE_SIGNAL_KEYS = LIVE_SIGNALS.map((s) => s[0]);
const SHARED_AXIS_KEYS = ['setpoint', 'rpm', 'rpm_error', 'duty', 'current', 'voltage', 'power', 'housing'];
const SHARED_AXIS_SIGNALS = SHARED_AXIS_KEYS.map((k) => LIVE_SIGNALS.find(([sk]) => sk === k)).filter(Boolean);
const HEALTH_PILL_KEYS = ['rpm', 'current', 'voltage', 'power', 'housing', 'sound_dbfs'];
const SIG_ICON = { rpm: Gauge, setpoint: SlidersHorizontal, rpm_error: Activity, current: Zap, housing: Thermometer, voltage: Plug, power: Zap, acceleration: Move3d, accel_x: Move3d, accel_y: Move3d, accel_z: Move3d, vibration: Waves, vib_peak: Waves, vib_dom_freq: Waves, dynamic_acceleration: Waves, sound_dbfs: Volume2, sound_dom_freq: Waves, sound_centroid: Activity, duty: SlidersHorizontal };
const rangeName = (s) => (s < 120 ? `${s} s` : `${s / 60} min`);
const SAMPLE_KEYS = ['rpm', 'setpoint', 'rpm_error', 'current', 'voltage', 'power', 'housing', 'duty'];        // one backend history record per frame: these share timestamps
const ROW_KEYS = ['rpm', 'current', 'voltage', 'power', 'housing', 'duty'];                                       // the columns of the sample table

/** Channels with something to draw (or a current reading) first; the rest stay listed, compactly. */
const splitSignals = (data, vals) => {
  const has = ([k]) => readingOf(vals[k]) !== null || (data[k] || []).some((p) => p.v !== null);
  return [[false, LIVE_SIGNALS.filter(has)], [true, LIVE_SIGNALS.filter((s) => !has(s))]];
};

const SignalChartCard = React.memo(function SignalChartCard({
  sigKey, name, unit, digits, prov, color, note, reading, isStale, isInvalid, data, stat, seconds, empty,
}) {
  const I = SIG_ICON[sigKey] || Activity;
  const minMaxTxt = stat ? ` · min ${fmt(stat.min, digits)} / max ${fmt(stat.max, digits)}` : '';
  return (
    <ChartPanel
      id={`dev-ch-${sigKey}`}
      testid={`dev-chart-${sigKey}`}
      title={<><I size={15} aria-hidden="true" style={{ color }} /> {name}</>}
      value={reading === null ? null : fmt(reading, digits)}
      unit={unit}
      prov={reading === null ? undefined : prov}
      right={reading !== null && isStale ? <SourceTag kind="STALE" /> : null}
      foot={`${note} · last ${rangeName(seconds)}${data.length ? ` · ${data.length} pts${minMaxTxt}` : ''}${reading === null && isInvalid ? ' · invalid sensor reading' : ''}`}
    >
      {empty ? <p className="tq-mon-nochart">No history in this window.</p> : data.length ? (
        <div role="img" aria-label={`${name} history, last ${rangeName(seconds)}`} className="tq-chart">
          <HistoryChart data={data} name={`${name} (${unit})`} height={150} color={color} digits={digits} unit={unit} />
        </div>
      ) : (
        <p className="tq-mon-nochart">No device history in this window. History exists only while a device is sending telemetry.</p>
      )}
    </ChartPanel>
  );
});

const SharedSignalRow = React.memo(function SharedSignalRow({ name, unit, digits, color, data }) {
  return (
    <div style={{ borderBottom: '1px solid var(--tq-border, rgba(255,255,255,0.06))', paddingBottom: '6px' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', marginBottom: '2px' }}>
        <span style={{ color, fontWeight: 600 }}>{name} ({unit})</span>
        <span className="tq-num">{data.length ? `${fmt(data[data.length - 1].v, digits)} ${unit}` : '—'}</span>
      </div>
      {data.length ? (
        <div role="img" aria-label={`${name} history`} className="tq-chart">
          <HistoryChart data={data} name={`${name} (${unit})`} height={75} color={color} digits={digits} unit={unit} />
        </div>
      ) : <p className="tq-mon-nochart" style={{ padding: '8px 0' }}>No points</p>}
    </div>
  );
});

/** A reading that may be shown as a number: present, valid and finite. Anything else is UNAVAILABLE, never zero. */

const VQ = { 1: 'OK', 2: 'no data', 3: 'samples lost (FIFO overrun)', 4: 'sensor saturated', 5: 'sensor fault', 6: 'tilted or knocked', 7: 'sampling rate off nominal' };
/** ADXL345 vibration features computed on the device from 400 Hz FIFO samples, with the real sampling rate and a compact spectrum. Nothing is shown that the device did not report. */
export function VibrationCard({ vib, vals }) {
  const live = !!(vib && vib.valid && !vib.stale);
  const sp = vib?.spectrum;
  const bars = Array.isArray(sp?.rms_mg) ? sp.rms_mg : [];
  const top = Math.max(1, ...bars);
  const order = (k) => readingOf(vals?.[k]);
  return (
    <Card title="ADXL345 vibration (400 Hz FIFO)" id="c-devvib" icon={Waves} testid="dev-vibration"
      sub="Computed on the device from raw X/Y/Z samples · gravity removed · 2-180 Hz band"
      right={<Pill tone={live ? 'ok' : 'off'}>{live ? 'VIBRATION LIVE' : vib ? String(VQ[vib.quality] || 'no valid window').toUpperCase() : 'NOT REPORTED'}</Pill>}>
      <MetricList label="Vibration features" items={[
        { key: 'rms', label: 'RMS (dynamic)', value: live ? fmt(vib.rms_g, 4) : null, unit: 'g', missingText: 'UNAVAILABLE' },
        { key: 'pk', label: 'Peak / crest factor', value: live ? `${fmt(vib.peak_g, 3)} g / ${fmt(vib.crest, 2)}` : null, missingText: 'UNAVAILABLE' },
        { key: 'f0', label: 'Dominant frequency', value: live ? `${fmt(vib.dominant_hz, 1)} Hz (${fmt(vib.dominant_g, 4)} g)` : null, missingText: 'UNAVAILABLE' },
        { key: 'bands', label: 'Band share 2-25 / 25-80 / 80-180 Hz', value: live ? `${fmt(vib.band_low_pct, 0)}% / ${fmt(vib.band_mid_pct, 0)}% / ${fmt(vib.band_high_pct, 0)}%` : null, missingText: 'UNAVAILABLE' },
        { key: 'orders', label: vib?.shaft_hz ? `Shaft orders 1x / 2x / 3x (${fmt(vib.shaft_hz, 1)} Hz)` : 'Shaft orders 1x / 2x / 3x',
          value: live && vib.shaft_hz ? ['vib_o1', 'vib_o2', 'vib_o3'].map((k) => (order(k) === null ? '—' : fmt(order(k), 4))).join(' / ') : null, unit: 'g', missingText: 'needs a valid, steady shaft speed' },
        { key: 'fs', label: 'Sampling (measured) / window', value: vib?.fs_hz ? `${fmt(vib.fs_hz, 1)} Hz / ${vib.samples} samples` : null, missingText: 'UNAVAILABLE' },
        { key: 'q', label: 'Quality · lost-sample events', value: vib ? `${VQ[vib.quality] || 'unknown'} · ${vib.overruns ?? 0}` : null, missingText: 'UNAVAILABLE' },
      ]} />
      {bars.length > 0 && (
        <svg className="tq-mt" viewBox={`0 0 ${bars.length * 6} 44`} role="img" aria-label="Vibration spectrum, RMS per frequency group" style={{ width: '100%', height: 64 }} data-testid="dev-vib-spectrum">
          {bars.map((v, i) => <rect key={i} x={i * 6 + 0.5} y={42 - (v / top) * 40} width="5" height={(v / top) * 40} fill="var(--tq-sig-vib)" opacity={vib?.stale ? 0.35 : 0.9} />)}
        </svg>)}
      {bars.length > 0 && <p className="tq-small tq-muted">{fmt(sp.first_hz, 0)} to {fmt(sp.first_hz + sp.step_hz * bars.length, 0)} Hz in {fmt(sp.step_hz, 1)} Hz groups; tallest bar {fmt(top, 0)} mg RMS.</p>}
    </Card>
  );
}

/* ------------------------------------------------------------------ Live device charts (Live Monitor in both modes) */
export function DeviceLive({ stream }) {
  const { snap } = stream;
  const [seconds, setSeconds] = useState(60);
  const [viewMode, setViewMode] = useState('grid');
  const o = originOf(snap);
  const { series, err } = useDeviceHistories(LIVE_SIGNAL_KEYS, seconds, !!snap?.handshake);
  const stale = snap && !snap.telemetry_fresh;
  const vals = snap?.values || {};
  const provOf = (p) => (o.physical ? p : 'SIMULATED');
  const rpmReading = readingOf(vals.rpm);
  const isRunning = snap?.state === 2 || snap?.state === 'RUNNING' || (snap?.state_label && snap.state_label.includes('RUNNING')) || (rpmReading !== null && rpmReading > 50);
  const opClass = classifyOperatingSeverity(snap);
  const { evaluate } = useAlarmContext();
  useEffect(() => {
    evaluate({ rpm: rpmReading, isRunning, valid: vals.rpm?.valid !== false && rpmReading !== null });
  }, [rpmReading, isRunning, vals.rpm, evaluate]);

  const seriesCacheRef = useRef({});
  const { stats, chartDataBySignal } = useMemo(() => {
    const nextStats = {};
    const nextData = {};
    const nextCache = {};
    for (const [k] of LIVE_SIGNALS) {
      const raw = series[k] || [];
      const prev = seriesCacheRef.current[k];
      if (prev && prev.raw === raw) {
        nextStats[k] = prev.stat;
        nextData[k] = prev.data;
        nextCache[k] = prev;
        continue;
      }
      let min = Infinity;
      let max = -Infinity;
      let hasNum = false;
      const mapped = new Array(raw.length);
      for (let i = 0; i < raw.length; i += 1) {
        const pt = raw[i];
        const y = pt[1];
        if (y !== null && Number.isFinite(y)) {
          if (y < min) min = y;
          if (y > max) max = y;
          hasNum = true;
        }
        mapped[i] = { t: pt[0], v: y };
      }
      const stat = hasNum ? { min, max } : null;
      nextStats[k] = stat;
      nextData[k] = mapped;
      nextCache[k] = { raw, stat, data: mapped };
    }
    seriesCacheRef.current = nextCache;
    return { stats: nextStats, chartDataBySignal: nextData };
  }, [series]);

  const rows = useMemo(() => {
    const m = new Map();
    for (const k of ROW_KEYS) for (const [t, v] of series[k] || []) { const r = m.get(t) || { t }; r[k] = v; m.set(t, r); }
    // A long window is thinned for each signal on its own, so a time can lack a signal that did have a reading. Such a row would show it as missing: only complete rows are shown.
    const all = [...m.values()]; const whole = all.filter((r) => ROW_KEYS.every((k) => k in r));
    return (whole.length ? whole : all).sort((a, b) => b.t - a.t).slice(0, 10);
  }, [series]);
  const n = (v, d) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? '—' : fmt(v, d));

  const recentCommands = useMemo(() => {
    return (stream.commands || []).slice(0, 6);
  }, [stream.commands]);

  return (
    <div className="tq-stack tq-mon-live">
      <RpmAlarmBanner rpm={rpmReading} />

      {/* Sensor Health, Frame Rate, and Dropped Frames */}
      <div className="tq-card" style={{ padding: '10px 14px', background: 'var(--tq-s2)', borderRadius: '6px' }} data-testid="sensor-health-bar">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '0.85rem' }}>
            <strong>Telemetry Health:</strong>
            <span className="tq-chip" data-testid="sensor-rate" title="Measured browser telemetry rate">{stream.frameRate == null ? "Rate unavailable" : `${stream.frameRate} Hz to browser`}</span>
            <span className={`tq-chip ${stream.droppedCount > 0 ? 'tq-chip-warn' : 'tq-chip-ok'}`} data-testid="dropped-frames-counter" title="Dropped, missing, or malformed frames">
              {stream.droppedCount || 0} dropped frames
            </span>
            {snap?.last_rx_unix && <span className="tq-small tq-muted">Last seen: {ago(snap.last_rx_unix)}</span>}
          </div>
          {/* Copy Summary lives in the health strip: in the chart toolbar it wrapped alone onto a second line on laptop widths. */}
          <CopySummaryButton mode="PHYSICAL" />
          <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', fontSize: '0.75rem' }}>
            {opClass && (
              <span
                className={`tq-pill tq-${SEVERITY_TIER_TONE[opClass.tier] || 'off'}`}
                data-testid="operating-severity-pill"
                title={opClass.reasons?.[0] || opClass.zoneLabel}
              >
                {opClass.tier}{opClass.zoneLabel ? ` · ${opClass.zoneLabel}` : ''}
              </span>
            )}
            {HEALTH_PILL_KEYS.map((k) => {
              const item = vals[k];
              const isOk = item?.valid && !item?.stale;
              const isStale = item?.stale;
              const isInvalid = !isOk && !isStale && item && item.origin !== 'unavailable' && item.valid === false;
              const stateText = isOk ? 'VALID' : isStale ? 'STALE' : isInvalid ? 'INVALID' : 'UNAVAILABLE';
              const label = k === 'rpm' ? 'RPM' : k === 'housing' ? 'TEMP' : k === 'sound_dbfs' ? 'MIC' : k.toUpperCase();
              return (
                <span key={k} className={`tq-pill tq-${isOk ? 'ok' : (isStale || isInvalid) ? 'warn' : 'off'}`} data-testid={`sensor-status-${k}`} title={`${label}: ${stateText}`}>
                  {label}: {stateText}
                </span>
              );
            })}
          </div>
        </div>
      </div>

      <div className="tq-toolbar">
        <div className="tq-seg" role="group" aria-label="Chart view mode">
          <button type="button" className="tq-btn tq-small" aria-pressed={viewMode === 'grid'} onClick={() => setViewMode('grid')}>Individual Channels</button>
          <button type="button" className="tq-btn tq-small" aria-pressed={viewMode === 'shared'} onClick={() => setViewMode('shared')} data-testid="btn-shared-axis">Shared Time Axis (Overlay)</button>
        </div>
        <TelemetryWindowControl seconds={seconds} onChange={setSeconds} />
      </div>

      {/* The data-source tag shares the note's row: on its own it wrapped onto an otherwise empty line under the toolbar. */}
      <p className={`tq-callout tq-callout-source ${o.physical ? '' : 'warn'}`} role="note">
        <span>
          {o.physical ? 'Values below are measurements reported by the connected ESP32-S3.' : snap?.handshake ? 'The connected firmware reports SIMULATION mode: these are not physical measurements.' : 'No device is connected. There is no physical-device telemetry; nothing here is simulated or invented.'}
          {' '}Gaps mean invalid readings or a disconnect; they are never drawn as zero.
        </span>
        <SourceTag kind={stale && snap?.handshake ? 'STALE' : o.physical ? 'PHYSICAL' : snap?.handshake ? 'SIMULATED' : 'UNKNOWN'} />
      </p>
      {stale && snap?.handshake && (
        <AlertPanel tone="warn" title={`Telemetry is STALE: last frame ${fmt(snap.telemetry_age_s, 1)} s ago. Showing the last readings, not live data.`} testid="dev-stale" />)}
      <ErrorBox error={err} />

      {viewMode === 'shared' ? (
        <Card title="Shared Time Axis: Multi-Signal Monitor" id="dev-shared-axis-card" icon={Activity}
          sub={`setpoint, rpm, rpm_error, duty, current, voltage, power, and temperature plotted on a shared time axis (${rangeName(seconds)} window)`}
          data-testid="shared-axis-monitor"
          right={<span className="tq-small tq-muted">Synchronized {seconds}s time base</span>}
          foot={
            <div style={{ display: 'flex', gap: '12px', flexWrap: 'wrap', alignItems: 'center' }}>
              <span className="tq-muted tq-small">Min/Max in window:</span>
              {SHARED_AXIS_KEYS.map((k) => {
                const st = stats[k];
                if (!st) return null;
                const d = k === 'current' ? 2 : (k === 'rpm' || k === 'setpoint' || k === 'rpm_error') ? 0 : 1;
                const u = (k === 'rpm' || k === 'setpoint' || k === 'rpm_error') ? 'rpm' : k === 'duty' ? '%' : k === 'current' ? 'A' : k === 'voltage' ? 'V' : k === 'power' ? 'W' : '°C';
                return (
                  <span key={k} className="tq-chip" style={{ fontSize: '0.75rem' }}>
                    <strong>{k.toUpperCase()}</strong>: {fmt(st.min, d)}–{fmt(st.max, d)} {u}
                  </span>
                );
              })}
            </div>
          }>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {SHARED_AXIS_SIGNALS.map(([k, name, unit, d, , color]) => (
              <SharedSignalRow key={k} name={name} unit={unit} digits={d} color={color} data={chartDataBySignal[k] || []} />
            ))}
          </div>

          {recentCommands.length > 0 && (
            <div style={{ marginTop: '12px', paddingTop: '8px', borderTop: '1px solid var(--tq-border, #334155)' }}>
              <span className="tq-muted tq-small">Recent Event Markers:</span>
              <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginTop: '4px' }}>
                {recentCommands.map((c) => (
                  <span key={c.id} className="tq-chip" style={{ fontSize: '0.72rem' }}>
                    #{c.id} {c.action} ({c.state}) · {clock(c.created_unix)}
                  </span>
                ))}
              </div>
            </div>
          )}
        </Card>
      ) : (
        <div className="tq-mon-livegrid">
          <div className="tq-stack">
          {splitSignals(chartDataBySignal, vals).map(([empty, list]) => list.length > 0 && (
          <div key={String(empty)} className={empty ? 'tq-mon-nodata' : undefined}>
          {empty && <p className="tq-small tq-muted">No reading in this window. History exists only while the device sends valid readings for a channel.</p>}
          <div className="tq-mon-charts">
            {list.map(([k, name, unit, d, prov, color, note]) => {
              const v = vals[k];
              const x = readingOf(v);
              return (
                <SignalChartCard
                  empty={empty}
                  key={k}
                  sigKey={k}
                  name={name}
                  unit={unit}
                  digits={d}
                  prov={provOf(prov)}
                  color={color}
                  note={note}
                  reading={x}
                  isStale={!!v?.stale}
                  isInvalid={!!(v && !v.valid && v.origin !== 'unavailable')}
                  data={chartDataBySignal[k] || []}
                  stat={stats[k]}
                  seconds={seconds}
                />
              );
            })}
          </div>
          </div>))}
          </div>
          <div className="tq-stack">
            <Card title="Telemetry details" id="c-devdetails" sub={snap?.last_rx_unix ? `last frame ${clock(snap.last_rx_unix)}` : 'no frame received'}>
              <MetricList label="Telemetry details" testid="dev-metrics" items={[
                ...LIVE_SIGNALS.map(([k, name, unit, d, prov, color]) => { const x = readingOf(vals[k]); return { key: k, label: name, icon: SIG_ICON[k], color, value: x === null ? null : fmt(x, d), unit, prov: x === null ? undefined : provOf(prov), missingText: 'UNAVAILABLE' }; }),
                { key: 'drive', label: 'Drive mode', value: snap?.handshake ? (snap.drive || null) : null },
                ...(snap?.ctl?.fresh ? [
                  { key: 'rpm_raw_filt', label: 'Hall RPM (raw / filtered)', value: `${fmt(snap.ctl.raw_rpm, 0)} / ${fmt(snap.ctl.filtered_rpm, 0)} rpm` },
                  { key: 'ctl_loop', label: 'FF / PI / Limit', value: `FF ${fmt(snap.ctl.ff_pct, 1)}% · PI ${fmt((snap.ctl.kp_pct ?? 0) + (snap.ctl.ki_pct ?? 0), 1)}%${snap?.command_status?.pwm_saturated ? ' · SATURATED' : ''}` },
                ] : []),
                { key: 'src', label: 'Data source', value: o.label },
                { key: 'upd', label: 'Last updated', value: snap?.last_rx_unix ? ago(snap.last_rx_unix) : null, missingText: 'never' },
              ]} />
            </Card>
            <VibrationCard vib={snap?.vib} vals={vals} />
            <Card title="INMP441 Acoustic Spectrum & RC522 RFID" id="c-devacoustic" icon={Volume2} testid="dev-acoustic-rfid"
              sub="Uncalibrated dBFS · I2S 16 kHz FFT · Local RFID start/stop requests"
              right={<Pill tone={snap?.audio?.valid ? (snap?.audio?.clipping ? 'warn' : 'ok') : 'off'}>{snap?.audio?.valid ? (snap?.audio?.clipping ? 'CLIPPING' : 'MIC ONLINE') : 'MIC INACTIVE'}</Pill>}>
              <MetricList label="Acoustic & RFID" items={[
                { key: 'dbfs', label: 'Relative level (not SPL)', value: readingOf(vals.sound_dbfs) === null ? null : fmt(readingOf(vals.sound_dbfs), 1), unit: 'dBFS', missingText: 'UNAVAILABLE' },
                { key: 'crest', label: 'Crest factor', value: snap?.audio?.crest_factor != null ? fmt(snap.audio.crest_factor, 2) : null, missingText: 'UNAVAILABLE' },
                { key: 'bands', label: 'Band energy (L / M / H)', value: snap?.audio?.valid ? `${fmt(snap.audio.band_low_pct ?? 0, 1)}% / ${fmt(snap.audio.band_mid_pct ?? 0, 1)}% / ${fmt(snap.audio.band_high_pct ?? 0, 1)}%` : null, missingText: 'awaiting audio frame' },
                { key: 'rfid', label: 'RC522 reader', value: snap?.rfid?.health === 1 ? 'ONLINE' : snap?.rfid?.health === 2 ? 'MISSING' : 'UNCONFIGURED' },
              ]} />
              {Array.isArray(snap?.rfid?.events) && snap.rfid.events.length > 0 && (
                <ul className="tq-feed tq-small tq-mt" aria-label="Recent RFID events">
                  {snap.rfid.events.slice(-4).reverse().map((re, i) => (
                    <li key={i}><ShieldCheck size={13} aria-hidden="true" /> <span className="tq-num">{re.tag_hash || 'tag'}</span> · {re.event || 'tap'} · {re.reason || re.action || 'checked'}</li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
        </div>
      )}
      <Card title="Latest telemetry samples" id="c-devsamples" sub="Newest first; — means invalid or missing, never zero">
        <DataTable testid="dev-samples" caption="Latest device telemetry samples" rowKey={(r) => r.t} rows={rows} empty="No samples in this window."
          columns={[{ key: 't', label: 'Time', render: (r) => clock(r.t) }, { key: 'rpm', label: 'Speed (rpm)', align: 'num', render: (r) => n(r.rpm, 0) },
          { key: 'current', label: 'Current (A)', align: 'num', render: (r) => n(r.current, 2) }, { key: 'voltage', label: 'Voltage (V)', align: 'num', render: (r) => n(r.voltage, 1) },
          { key: 'power', label: 'Power (W)', align: 'num', render: (r) => n(r.power, 1) }, { key: 'housing', label: 'Temp (°C)', align: 'num', render: (r) => n(r.housing, 1) },
          { key: 'duty', label: 'Duty (%)', align: 'num', render: (r) => n(r.duty, 1) }]} />
      </Card>
    </div>
  );
}
