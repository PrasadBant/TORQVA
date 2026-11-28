// Every Recharts chart in the app. This is the only module that imports recharts (about half of the JavaScript), so it is loaded on demand
// through lazyCharts.jsx instead of delaying the sign-in page and the physical dashboard, which draw no chart.
// Shared rules: axis ticks and tooltips use the chart's own precision (`digits`), the unit sits at the top of the value axis, a missing value
// stays a gap (no line is drawn through it), and a prediction is always dashed with its interval shaded, never drawn like a measurement.
import React, { useId, useState, useMemo } from 'react';
import { LineChart, Line, ComposedChart, AreaChart, Area, XAxis, YAxis, Tooltip, Legend, ReferenceLine, ResponsiveContainer, CartesianGrid } from 'recharts';
import { AXIS, GRID, TOOLTIP, LEGEND } from '../components/components.jsx';

/**
 * Min/Max bucket decimation for time series.
 * Preserves true peaks, true valleys, and null gaps (never hiding outages or real data).
 * Order is strictly preserved.
 */
export function decimateMinMax(points, maxPoints = 300) {
  if (!Array.isArray(points) || points.length <= maxPoints || maxPoints < 4) {
    return points;
  }
  const bucketSize = Math.floor(points.length / (maxPoints / 2));
  if (bucketSize <= 1) return points;

  const result = [];
  result.push(points[0]);

  for (let i = 0; i < points.length; i += bucketSize) {
    const bucket = points.slice(i, i + bucketSize);
    if (!bucket.length) continue;

    let minPt = null, maxPt = null;
    let hasNull = false;
    let nullPt = null;

    for (const pt of bucket) {
      const val = pt.value ?? pt.v ?? pt.rpm ?? pt.current ?? pt.voltage ?? pt.power ?? pt.housing;
      if (val === null || val === undefined || (typeof val === 'number' && !Number.isFinite(val))) {
        hasNull = true;
        nullPt = pt;
      } else {
        const num = Number(val);
        const minVal = minPt != null ? (minPt.value ?? minPt.v ?? minPt.rpm ?? minPt.current ?? minPt.voltage ?? minPt.power ?? minPt.housing) : null;
        const maxVal = maxPt != null ? (maxPt.value ?? maxPt.v ?? maxPt.rpm ?? maxPt.current ?? maxPt.voltage ?? maxPt.power ?? maxPt.housing) : null;
        if (minPt === null || num < Number(minVal)) minPt = pt;
        if (maxPt === null || num > Number(maxVal)) maxPt = pt;
      }
    }

    if (hasNull && nullPt) {
      result.push(nullPt);
    }
    if (minPt && maxPt) {
      if (minPt === maxPt) {
        result.push(minPt);
      } else {
        const minIdx = bucket.indexOf(minPt);
        const maxIdx = bucket.indexOf(maxPt);
        if (minIdx < maxIdx) {
          result.push(minPt, maxPt);
        } else {
          result.push(maxPt, minPt);
        }
      }
    }
  }

  if (result[result.length - 1] !== points[points.length - 1]) {
    result.push(points[points.length - 1]);
  }
  return result;
}

const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
/** A value at a fixed precision, or as given when it is not a number. Large values never carry decimals on an axis. */
// A value that rounds to zero is shown as 0, never "-0.00" (a sensor's noise around zero must not print a sign).
export const fixed = (v, digits, axis = false) => {
  if (!isNum(v)) return v;
  const s = Number(v).toFixed(axis && Math.abs(v) >= 100 ? 0 : digits);
  return /^-0(\.0+)?$/.test(s) ? s.slice(1) : s;
};
// Y axis for an auto-scaled trace: ticks on a 1/2/5 step that is never finer than the display precision, so two ticks can never print the same number
// (a nearly flat trace would otherwise show "0.00 0.00 0.00 …"). Returns {} when there is nothing finite to scale, leaving the chart's own default.
export const axisScale = (rows, keys, digits) => {
  let lo = Infinity, hi = -Infinity;
  for (const r of rows || []) for (const k of keys) { const v = r?.[k]; if (isNum(v)) { if (v < lo) lo = v; if (v > hi) hi = v; } }
  if (!(lo <= hi)) return {};
  const unit = 10 ** -digits;
  const raw = Math.max((hi - lo) / 4, unit);
  const p = 10 ** Math.floor(Math.log10(raw));
  const step = Math.max([1, 2, 5, 10].map((m) => m * p).find((s) => s >= raw), unit);
  const a = Math.floor(lo / step + 1e-9) * step, b = Math.max(Math.ceil(hi / step - 1e-9) * step, a + step);
  const ticks = [];
  for (let t = a; t <= b + step / 2; t += step) ticks.push(Number(t.toFixed(digits + 2)));
  return { domain: [ticks[0], ticks[ticks.length - 1]], ticks };
};
/** Tooltip text for one series value: the number at the chart's precision with its unit; a [low, high] pair as an interval. */
export const tipValue = (v, digits, unit = '') => {
  const u = unit ? ` ${unit}` : '';
  if (Array.isArray(v) && v.length === 2 && v.every(isNum)) return `${fixed(v[0], digits)}–${fixed(v[1], digits)}${u}`;
  if (typeof v === 'number') return isNum(v) ? `${fixed(v, digits)}${u}` : '—';      // NaN / Infinity is not a reading
  return v ?? '—';
};
const unitLabel = (unit) => (unit ? { value: unit, position: 'insideTopLeft', offset: 0, dy: -18, fill: 'var(--tq-text-2)', fontSize: 11 } : undefined);

/** KPI sparkline (decorative; the tile shows the value). Memoized. */
export const Sparkline = React.memo(function Sparkline({ data, dataKey, color, height }) {
  const gid = `tqk${useId().replace(/[^a-zA-Z0-9]/g, '')}`;
  return (
    <ResponsiveContainer width="100%" height={height}>
      <AreaChart data={data} margin={{ top: 4, right: 0, bottom: 0, left: 0 }}>
        <defs><linearGradient id={gid} x1="0" y1="0" x2="0" y2="1"><stop offset="0" style={{ stopColor: color, stopOpacity: 0.22 }} /><stop offset="1" style={{ stopColor: color, stopOpacity: 0 }} /></linearGradient></defs>
        <YAxis hide domain={['dataMin', 'dataMax']} />
        <Area dataKey={dataKey} stroke={color} strokeWidth={1.75} fill={`url(#${gid})`} dot={false} isAnimationActive={false} />
      </AreaChart>
    </ResponsiveContainer>
  );
});

/** Inspector Popover for Click-to-Inspect (Feature 6) */
export function ChartInspectPopover({ point, onClose }) {
  if (!point) return null;
  const isWall = typeof point.t === 'number' && point.t > 1000000000;
  const timeStr = isWall ? new Date(point.t * 1000).toLocaleTimeString() : `t = ${Number(point.t).toFixed(1)} s`;

  return (
    <div
      className="tq-chart-inspect-popover"
      data-testid="chart-inspect-popover"
      style={{
        position: 'absolute',
        top: '8px',
        right: '12px',
        background: 'var(--tq-surface-3, #1e293b)',
        border: '1px solid var(--tq-border, #475569)',
        borderRadius: '6px',
        padding: '8px 12px',
        fontSize: '0.8rem',
        boxShadow: '0 4px 12px rgba(0,0,0,0.3)',
        zIndex: 10,
        minWidth: '170px',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px', gap: '8px' }}>
        <span className="tq-num" style={{ fontWeight: 600, color: 'var(--tq-text-muted, #94a3b8)' }}>{timeStr}</span>
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
          <span
            className="tq-pill"
            data-testid="inspect-quality-badge"
            style={{
              padding: '1px 5px',
              fontSize: '0.7rem',
              borderRadius: '4px',
              background: point.quality === 'VALID' ? 'rgba(16,185,129,0.2)' : point.quality === 'STALE' ? 'rgba(245,158,11,0.2)' : 'rgba(239,68,68,0.2)',
              color: point.quality === 'VALID' ? '#10b981' : point.quality === 'STALE' ? '#f59e0b' : '#ef4444',
            }}
          >
            {point.quality}
          </span>
          <button
            type="button"
            className="tq-iconbtn"
            onClick={onClose}
            aria-label="Close inspector"
            style={{ width: '18px', height: '18px', padding: 0, border: 'none', background: 'transparent', cursor: 'pointer', color: 'inherit' }}
          >
            ×
          </button>
        </div>
      </div>
      <div>
        <strong>{point.name}: </strong>
        <span className="tq-num" data-testid="inspect-value-text">{point.formatted}{point.formatted !== 'UNAVAILABLE' && point.unit ? ` ${point.unit}` : ''}</span>
      </div>
    </div>
  );
}

/** Telemetry over simulation time (seconds). Memoized with min/max decimation for high sample counts. */
// `marks`: optional event lines [{ t, at, n, label }]: numbered, drawn at `at` (an existing sample time, as the x axis is categorical); the caller lists what each number is.
export const TrendLines = React.memo(function TrendLines({ data, lines, height, yDomain, digits = 2, unit = '', marks = [] }) {
  const [inspected, setInspected] = useState(null);

  const displayData = useMemo(() => {
    return Array.isArray(data) && data.length > 300 ? decimateMinMax(data, 300) : data;
  }, [data]);
  const scale = useMemo(() => (yDomain ? {} : axisScale(displayData, (lines || []).map((l) => l.key), digits)), [displayData, lines, yDomain, digits]);

  const handleClick = (e) => {
    if (!e || !e.activePayload || !e.activePayload.length) return;
    const item = e.activePayload[0];
    const rawVal = item.value;
    const tVal = e.activeLabel ?? item.payload?.t;
    const isMissing = rawVal === null || rawVal === undefined || Number.isNaN(rawVal);
    const isStale = !!item.payload?.stale;
    const quality = isMissing ? 'UNAVAILABLE' : isStale ? 'STALE' : 'VALID';
    setInspected({
      t: tVal,
      val: rawVal,
      formatted: isMissing ? 'UNAVAILABLE' : fixed(rawVal, digits),
      unit,
      name: item.name || 'Value',
      quality,
    });
  };

  return (
    <div style={{ position: 'relative', width: '100%', height }}>
      {inspected && <ChartInspectPopover point={inspected} onClose={() => setInspected(null)} />}
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={displayData} onClick={handleClick} margin={{ top: unit ? 22 : 6, right: 10, bottom: 0, left: 0 }}>
          <CartesianGrid {...GRID} />
          <XAxis dataKey="t" minTickGap={28} tickFormatter={(x) => `${Math.round(x)}s`} {...AXIS} />
          <YAxis {...(yDomain ? {} : scale)} domain={yDomain || scale.domain || ['auto', 'auto']} width={54} tickFormatter={(v) => fixed(v, digits, true)} label={unitLabel(unit)} {...AXIS} axisLine={false} />
          <Tooltip {...TOOLTIP} formatter={(v) => tipValue(v, digits, unit)} labelFormatter={(x) => `t = ${Math.round(x)} s`} />
          <Legend {...LEGEND} />
          {lines.map((l) => (
            <Line key={l.key} dataKey={l.key} name={l.name} stroke={l.color} strokeDasharray={l.dash} strokeWidth={l.dash ? 1.5 : 2} dot={false} activeDot={{ r: 4.5, strokeWidth: 0, cursor: 'pointer' }} isAnimationActive={false} connectNulls={false} />
          ))}
          {marks.map((m, i) => (
            <ReferenceLine key={`${m.t}-${m.label}`} x={m.at ?? m.t} stroke="var(--tq-muted)" strokeDasharray="3 3" label={{ value: String(m.n ?? i + 1), position: i % 2 ? 'insideBottomRight' : 'insideTopRight', fill: 'var(--tq-text-2)', fontSize: 11, fontWeight: 600 }} />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
});

/** Anomaly severity: the anomaly score divided by the learned threshold, log scale (1 = threshold). Memoized. */
export const ScoreChart = React.memo(function ScoreChart({ data, height }) {
  const displayData = useMemo(() => {
    return Array.isArray(data) && data.length > 300 ? decimateMinMax(data, 300) : data;
  }, [data]);

  return (
    <ResponsiveContainer width="100%" height={height}>
      <LineChart data={displayData} margin={{ top: 22, right: 10, bottom: 0, left: 0 }}><CartesianGrid {...GRID} /><XAxis dataKey="t" minTickGap={28} tickFormatter={(x) => `${Math.round(x)}s`} {...AXIS} />
        <YAxis scale="log" domain={[0.05, 'auto']} allowDataOverflow width={46} tickFormatter={(x) => (x >= 1 ? x.toFixed(0) : x.toFixed(2))} label={unitLabel('× threshold')} {...AXIS} axisLine={false} />
        <Tooltip {...TOOLTIP} formatter={(v) => tipValue(v, 2, '× threshold')} labelFormatter={(x) => `t = ${Math.round(x)} s`} /><Legend {...LEGEND} />
        <ReferenceLine y={1} stroke="var(--tq-crit)" strokeDasharray="4 3" label={{ value: 'threshold = 1', position: 'insideTopRight', fill: 'var(--tq-crit)', fontSize: 11 }} />
        <Line dataKey="score" stroke="var(--tq-chart-1)" strokeWidth={2} dot={false} activeDot={{ r: 3.5, strokeWidth: 0 }} isAnimationActive={false} connectNulls={false} name="Anomaly severity" /></LineChart></ResponsiveContainer>
  );
});

/** Predicted response with its 90 % interval over the prediction horizon. Point 0 is the current simulated value (marked "now"); the rest is
 *  the model's estimate, always dashed with the interval shaded, so it never reads as measured behaviour. Memoized. */
export const ResponseChart = React.memo(function ResponseChart({ data, height, yDomain, digits = 1, unit = '' }) {
  return (
    <ResponsiveContainer width="100%" height={height}>
      <ComposedChart data={data} margin={{ top: unit ? 22 : 6, right: 10, bottom: 0, left: 0 }}><CartesianGrid {...GRID} /><XAxis dataKey="h" type="number" domain={[0, 120]} ticks={[0, 30, 60, 120]} tickFormatter={(x) => (x === 0 ? 'now' : `+${x}s`)} {...AXIS} /><YAxis width={50} domain={yDomain || ['auto', 'auto']} allowDataOverflow={!!yDomain} tickFormatter={(v) => fixed(v, digits, true)} label={unitLabel(unit)} {...AXIS} axisLine={false} />
        <Tooltip {...TOOLTIP} formatter={(v) => tipValue(v, digits, unit)} labelFormatter={(x) => (x === 0 ? 'now (current simulated value)' : `+${x} s (predicted)`)} /><Legend {...LEGEND} />
        <Area dataKey="band" name="90 % interval" stroke="none" fill="var(--tq-chart-1)" fillOpacity={0.16} isAnimationActive={false} />
        <Line dataKey="mean" name="Predicted (model estimate)" stroke="var(--tq-chart-1)" strokeWidth={2} strokeDasharray="5 3" dot={{ r: 3, strokeWidth: 0, fill: 'var(--tq-chart-1)' }} isAnimationActive={false} connectNulls={false} /></ComposedChart></ResponsiveContainer>
  );
});

/** Device history over wall-clock time. Gaps (null) stay gaps. Supports Click-to-Inspect. Memoized. */
export const HistoryChart = React.memo(function HistoryChart({ data, name, height, color = 'var(--tq-chart-1)', digits = 2, unit = '' }) {
  const [inspected, setInspected] = useState(null);

  const displayData = useMemo(() => {
    return Array.isArray(data) && data.length > 400 ? decimateMinMax(data, 400) : data;
  }, [data]);
  const scale = useMemo(() => axisScale(displayData, ['v'], digits), [displayData, digits]);

  const handleClick = (e) => {
    if (!e || !e.activePayload || !e.activePayload.length) return;
    const item = e.activePayload[0];
    const rawVal = item.value;
    const tVal = e.activeLabel ?? item.payload?.t;
    const isMissing = rawVal === null || rawVal === undefined || Number.isNaN(rawVal);
    const isStale = !!item.payload?.stale;
    const quality = isMissing ? 'UNAVAILABLE' : isStale ? 'STALE' : 'VALID';
    setInspected({
      t: tVal,
      val: rawVal,
      formatted: isMissing ? 'UNAVAILABLE' : fixed(rawVal, digits),
      unit,
      name: item.name || name || 'Value',
      quality,
    });
  };

  return (
    <div style={{ position: 'relative', width: '100%', height }}>
      {inspected && <ChartInspectPopover point={inspected} onClose={() => setInspected(null)} />}
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={displayData} onClick={handleClick} margin={{ top: unit ? 22 : 6, right: 10, bottom: 0, left: 0 }}>
          <CartesianGrid {...GRID} />
          <XAxis dataKey="t" type="number" domain={['dataMin', 'dataMax']} tickFormatter={(x) => new Date(x * 1000).toLocaleTimeString()} minTickGap={40} {...AXIS} />
          <YAxis width={54} {...scale} domain={scale.domain || ['auto', 'auto']} tickFormatter={(v) => fixed(v, digits, true)} label={unitLabel(unit)} {...AXIS} axisLine={false} />
          <Tooltip labelFormatter={(x) => new Date(x * 1000).toLocaleTimeString()} formatter={(v) => tipValue(v, digits, unit)} {...TOOLTIP} />
          <Line dataKey="v" name={name} stroke={color} strokeWidth={2} dot={false} activeDot={{ r: 4.5, strokeWidth: 0, cursor: 'pointer' }} isAnimationActive={false} connectNulls={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
});
