import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Download, Expand, Eye, EyeOff, LocateFixed, Minus, Plus, Sparkles } from 'lucide-react';
import {
  SCALES, bandPath, colorAt, correlationMatrix, decimateMinMax, formatTime, formatValue, inlineVars, isNum, linePath, linear,
  matrixToCsv, nearestIndex, niceTicks, seriesColor, seriesToCsv, textOn, timeTicks, unit,
} from './scale.js';

const W = 900; const H = 360; const M = { l: 74, r: 24, t: 24, b: 48 };
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const extent = (xs, fallback = [0, 1]) => {
  if (!xs.length) return fallback;
  let lo = Infinity; let hi = -Infinity;
  xs.forEach((v) => { if (isNum(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); } });
  if (!isNum(lo)) return fallback;
  if (lo === hi) { const d = Math.abs(lo) * 0.05 || 1; return [lo - d, hi + d]; }
  return [lo, hi];
};
const download = (name, body, type) => {
  const url = URL.createObjectURL(new Blob([body], { type }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
};

export function ChartState({ state = 'ready', message }) {
  if (state === 'ready') return null;
  const label = message || ({ loading: 'Loading measurements…', stale: 'Measurements are stale.', unavailable: 'Measurements are unavailable.' }[state] || 'No measurements in this range.');
  return <div className={`tq-viz-state is-${state}`} role="status">{label}</div>;
}

const ChartShell = React.memo(function ChartShell({ title, description, provenance, children, onReset, onZoom, exportCsv, exportSvg, ask, selection, className = '' }) {
  const root = useRef(null);
  const fullscreen = () => root.current?.requestFullscreen?.();
  return <figure ref={root} className={`tq-viz ${className}`} aria-label={title}>
    <figcaption><span><strong>{title}</strong>{description && <small>{description}</small>}</span><span className="tq-viz-tools">
      {onZoom && <><button type="button" onClick={() => onZoom(0.7)} aria-label="Zoom in"><Plus size={15} /></button><button type="button" onClick={() => onZoom(1.4)} aria-label="Zoom out"><Minus size={15} /></button></>}
      {onReset && <button type="button" onClick={onReset} aria-label="Reset view"><LocateFixed size={15} /></button>}
      {exportCsv && <button type="button" onClick={exportCsv} aria-label="Export CSV"><Download size={15} /><span>CSV</span></button>}
      {exportSvg && <button type="button" onClick={exportSvg} aria-label="Export SVG"><Download size={15} /><span>SVG</span></button>}
      <button type="button" onClick={fullscreen} aria-label="Fullscreen chart"><Expand size={15} /></button>
      {ask && <button type="button" onClick={() => ask(selection)} disabled={!selection} aria-label="Ask Copilot about selected evidence"><Sparkles size={15} /><span>Ask Copilot</span></button>}
    </span></figcaption>
    {children}
    {provenance && <p className="tq-viz-provenance">Source: {provenance}</p>}
  </figure>;
});

const EMPTY_SERIES = [];
const EMPTY_EVENTS = [];

const StaticChartLayers = React.memo(function StaticChartLayers({
  yTicks,
  xTicks,
  x,
  y,
  span,
  timeKind,
  renderedSeries,
  visibleEvents,
  onSelectEvent,
}) {
  return (
    <>
      <rect className="tq-viz-bg" x={M.l} y={M.t} width={W - M.l - M.r} height={H - M.t - M.b} />
      {yTicks.map((v) => (
        <g key={v}>
          <line className="tq-viz-grid" x1={M.l} x2={W - M.r} y1={y(v)} y2={y(v)} />
          <text className="tq-viz-axis" x={M.l - 10} y={y(v) + 4} textAnchor="end">{formatValue(v)}</text>
        </g>
      ))}
      {xTicks.map((t) => (
        <g key={t}>
          <line className="tq-viz-grid" x1={x(t)} x2={x(t)} y1={M.t} y2={H - M.b} />
          <text className="tq-viz-axis" x={x(t)} y={H - 16} textAnchor="middle">{formatTime(t, timeKind, span)}</text>
        </g>
      ))}
      {renderedSeries.map((rs) => (
        <g key={rs.key}>
          {rs.band && <path className="tq-viz-band" d={rs.band} fill={rs.color} />}
          <path className="tq-viz-line" d={rs.line} stroke={rs.color} strokeDasharray={rs.dashed ? '6 4' : undefined} data-series={rs.key} />
        </g>
      ))}
      {visibleEvents.map((ev, i) => (
        <g key={ev.id || i} className="tq-viz-event" onClick={() => onSelectEvent(ev)}>
          <line x1={x(ev.t)} x2={x(ev.t)} y1={M.t} y2={H - M.b} />
          <circle cx={x(ev.t)} cy={M.t + 7} r="4"><title>{ev.label}</title></circle>
        </g>
      ))}
    </>
  );
});

/** Shared interactive time-series, multi-series, before/after and forecast chart. Series use [[Unix seconds,value], ...]; null values are gaps. */
export const TimeSeriesChart = React.memo(function TimeSeriesChart({ title, description, series = EMPTY_SERIES, timeKind = 'unix', state = 'ready', stateMessage, height = 360, events = EMPTY_EVENTS, onSelect, askCopilot, filename = 'torqva-evidence' }) {
  const validSeries = useMemo(() => series.filter((s) => Array.isArray(s.data)), [series]);
  const fullX = useMemo(() => extent(validSeries.flatMap((s) => s.data.map((p) => p?.[0]).filter(isNum))), [validSeries]);
  const [view, setView] = useState(null);
  const domain = useMemo(() => (view && view[1] >= fullX[0] && view[0] <= fullX[1] ? view : fullX), [view, fullX]);
  const [selectedEvidence, setSelectedEvidence] = useState(null);
  const [hidden, setHidden] = useState(() => new Set()); const [tip, setTip] = useState(null); const [drag, setDrag] = useState(null);
  const svgRef = useRef(null);
  const rafRef = useRef(null);
  const pendingXRef = useRef(null);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const shown = useMemo(() => validSeries.filter((s) => !hidden.has(s.id || s.label)), [validSeries, hidden]);
  const { hasValues, x, y, yTicks, xTicks, renderedSeries, visibleSeriesData } = useMemo(() => {
    const vals = [];
    const visData = [];
    shown.forEach((s) => {
      const vis = s.data.filter((p) => p && p[0] >= domain[0] && p[0] <= domain[1]);
      for (let i = 0; i < vis.length; i += 1) {
        if (isNum(vis[i][1])) vals.push(vis[i][1]);
      }
      (s.lower || []).forEach((p) => { if (p?.[0] >= domain[0] && p[0] <= domain[1] && isNum(p[1])) vals.push(p[1]); });
      (s.upper || []).forEach((p) => { if (p?.[0] >= domain[0] && p[0] <= domain[1] && isNum(p[1])) vals.push(p[1]); });
      visData.push({ s, vis, color: s.color || seriesColor(validSeries.indexOf(s)) });
    });
    let ydCalc = extent(vals);
    const pad = (ydCalc[1] - ydCalc[0]) * 0.08;
    ydCalc = [ydCalc[0] - pad, ydCalc[1] + pad];
    const xScale = linear(domain[0], domain[1], M.l, W - M.r);
    const yScale = linear(ydCalc[0], ydCalc[1], H - M.b, M.t);
    const rendered = visData.map(({ s, vis, color }) => {
      const points = decimateMinMax(vis, domain[0], domain[1], 120); // cap rendered points at <=240 while preserving extrema and gaps
      const gap = s.gapSeconds ?? Infinity;
      return {
        key: s.id || s.label,
        color,
        dashed: s.dashed,
        band: s.lower && s.upper ? bandPath(s.lower, s.upper, xScale, yScale) : null,
        line: linePath(points, xScale, yScale, gap, s.step),
      };
    });
    return {
      hasValues: vals.length > 0,
      x: xScale,
      y: yScale,
      yTicks: niceTicks(ydCalc[0], ydCalc[1], 5),
      xTicks: timeTicks(domain[0], domain[1], 6),
      renderedSeries: rendered,
      visibleSeriesData: visData,
    };
  }, [shown, validSeries, domain]);
  const visibleEvents = useMemo(() => events.filter((ev) => ev.t >= domain[0] && ev.t <= domain[1]), [events, domain]);
  const rowsToMeasurements = (rows) => rows.map((r) => ({ series: r.label, value: r.value, unit: r.unit, source: r.source }));
  const selection = selectedEvidence || (tip ? { kind: 'point', time: tip.t, measurements: rowsToMeasurements(tip.rows) } : null);
  const atClientX = useCallback((clientX) => {
    const el = svgRef.current;
    if (!el) return M.l;
    const r = el.getBoundingClientRect();
    return clamp((clientX - r.left) * W / (r.width || W), M.l, W - M.r);
  }, []);
  const at = (e) => atClientX(e.clientX);
  const sampleAt = useCallback((t) => {
    const rows = visibleSeriesData.map(({ s, vis, color }) => {
      const i = nearestIndex(vis, t);
      const p = i >= 0 ? vis[i] : null;
      return p && isNum(p[1]) ? { label: s.label || s.id, value: p[1], unit: s.unit || '', digits: s.digits, source: s.source || '', color, t: p[0] } : null;
    }).filter(Boolean);
    if (!rows.length) return null;
    const tt = rows.reduce((a, r) => (Math.abs(r.t - t) < Math.abs(a - t) ? r.t : a), rows[0].t);
    return { t: tt, rows };
  }, [visibleSeriesData]);
  const hoverSampleRef = useRef(null);
  hoverSampleRef.current = (clientX) => setTip(sampleAt(x.invert(atClientX(clientX))));
  const cancelHoverFrame = useCallback(() => {
    if (rafRef.current != null) {
      if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafRef.current);
      else clearTimeout(rafRef.current);
      rafRef.current = null;
    }
    pendingXRef.current = null;
  }, []);
  useEffect(() => cancelHoverFrame, [cancelHoverFrame]);
  const hover = useCallback((e) => {
    pendingXRef.current = e.clientX;
    if (rafRef.current != null) return;
    const schedule = typeof requestAnimationFrame === 'function' ? requestAnimationFrame : (cb) => setTimeout(cb, 0);
    rafRef.current = schedule(() => {
      rafRef.current = null;
      if (!svgRef.current || pendingXRef.current == null) return;
      const cx = pendingXRef.current;
      pendingXRef.current = null;
      hoverSampleRef.current?.(cx);
    });
  }, []);
  const onSelectEvent = useCallback((ev) => {
    const s = { ...ev, kind: 'event', event_kind: ev.kind };
    setSelectedEvidence(s);
    onSelectRef.current?.(s);
  }, []);
  const zoom = (factor) => { const c = (domain[0] + domain[1]) / 2; const half = (domain[1] - domain[0]) * factor / 2; setView([clamp(c - half, fullX[0], fullX[1]), clamp(c + half, fullX[0], fullX[1])]); };
  const endDrag = (e) => {
    if (drag == null) return;
    const b = at(e);
    if (Math.abs(b - drag) > 8) {
      const range = [x.invert(Math.min(drag, b)), x.invert(Math.max(drag, b))];
      const s = { kind: 'range', from: range[0], to: range[1] };
      setView(range); setSelectedEvidence(s); onSelect?.(s);
    } else {
      const hit = sampleAt(x.invert(b));
      if (hit) {
        const s = { kind: 'point', time: hit.t, measurements: rowsToMeasurements(hit.rows) };
        setSelectedEvidence(s); onSelect?.(s);
      }
    }
    setDrag(null);
  };
  const exportSvg = () => { const text = new XMLSerializer().serializeToString(svgRef.current); download(`${filename}.svg`, inlineVars(text, svgRef.current), 'image/svg+xml'); };
  const provenance = useMemo(() => [...new Set(validSeries.map((s) => s.source).filter(Boolean))].join(', ') || null, [validSeries]);
  const fmtTipVal = (r) => formatValue(r.value, r.unit, r.digits ?? (r.unit === 'dBFS' ? 1 : undefined));
  const span = domain[1] - domain[0];
  return <ChartShell title={title} description={description} provenance={provenance} selection={selection} ask={askCopilot} onReset={() => setView(null)} onZoom={zoom}
    exportCsv={() => download(`${filename}.csv`, seriesToCsv(validSeries, domain[0], domain[1]), 'text/csv')} exportSvg={exportSvg}>
    <ChartState state={state === 'ready' && !hasValues ? 'empty' : state} message={stateMessage} />
    <div className="tq-viz-plot" style={{ '--viz-height': `${height}px` }}>
      <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${title}. Use arrow keys to pan and plus or minus to zoom.`} tabIndex="0"
        onPointerMove={hover} onPointerLeave={() => { cancelHoverFrame(); if (drag == null) setTip(null); else setDrag(null); }} onPointerCancel={() => { cancelHoverFrame(); setDrag(null); }} onPointerDown={(e) => setDrag(at(e))} onPointerUp={endDrag}
        onKeyDown={(e) => { if (e.key === '+' || e.key === '=') zoom(0.7); else if (e.key === '-') zoom(1.4); else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { const d = span * 0.1 * (e.key === 'ArrowLeft' ? -1 : 1); setView([clamp(domain[0] + d, fullX[0], Math.max(fullX[0], fullX[1] - span)), clamp(domain[1] + d, Math.min(fullX[1], fullX[0] + span), fullX[1])]); } else return; e.preventDefault(); }}>
        <StaticChartLayers yTicks={yTicks} xTicks={xTicks} x={x} y={y} span={span} timeKind={timeKind} renderedSeries={renderedSeries} visibleEvents={visibleEvents} onSelectEvent={onSelectEvent} />
        {tip && <g className="tq-viz-cross"><line x1={x(tip.t)} x2={x(tip.t)} y1={M.t} y2={H - M.b} />{tip.rows.map((r) => <circle key={r.label} cx={x(r.t)} cy={y(r.value)} r="4" fill={r.color} />)}</g>}
        {drag != null && <line className="tq-viz-select" x1={drag} x2={drag} y1={M.t} y2={H - M.b} />}
      </svg>
      {tip && <div className="tq-viz-tip" style={{ left: `${clamp(x(tip.t) / W * 100, 12, 82)}%` }} role="status"><strong>{formatTime(tip.t, timeKind, span)}</strong>{tip.rows.map((r) => <span key={r.label}><i style={{ background: r.color }} />{r.label}: {fmtTipVal(r)} <small>{r.source}</small></span>)}</div>}
    </div>
    <div className="tq-viz-legend" aria-label="Series visibility">{validSeries.map((s, i) => { const id = s.id || s.label; const off = hidden.has(id); return <button type="button" key={id} aria-pressed={!off} onClick={() => setHidden((old) => { const n = new Set(old); off ? n.delete(id) : n.add(id); return n; })}><i style={{ background: s.color || seriesColor(i) }} />{off ? <EyeOff size={14} /> : <Eye size={14} />}{s.label || s.id}{s.unit && <small>{s.unit}</small>}</button>; })}</div>
  </ChartShell>;
});

export const MultiSeriesChart = TimeSeriesChart;
export const BeforeAfterChart = React.memo(function BeforeAfterChart({ before, after, ...props }) { return <TimeSeriesChart {...props} series={[{ ...before, label: before?.label || 'Before' }, { ...after, label: after?.label || 'After' }]} />; });
export const ForecastChart = React.memo(function ForecastChart({ observed, forecast, lower, upper, ...props }) { return <TimeSeriesChart {...props} series={[observed, { ...forecast, lower, upper, label: forecast?.label || 'Forecast' }].filter(Boolean)} />; });
export const DiagnosticTimeline = React.memo(function DiagnosticTimeline({ title, description, events = [], provenance, state = 'ready', stateMessage, onSelect, askCopilot, filename = 'torqva-timeline' }) {
  const [sel, setSel] = useState(null);
  const sorted = useMemo(() => [...events].sort((a, b) => (a.t || 0) - (b.t || 0)), [events]);
  const span = sorted.length > 1 ? Math.max(1, (sorted[sorted.length - 1].t || 0) - (sorted[0].t || 0)) : 1;
  const csv = () => {
    const rows = ['timestamp,kind,label,detail', ...sorted.map((e) => `${e.t ?? ''},"${String(e.kind || 'event').replace(/"/g, '""')}","${String(e.label || '').replace(/"/g, '""')}","${String(e.detail || '').replace(/"/g, '""')}"`)];
    return rows.join('\n');
  };
  return <ChartShell title={title} description={description} provenance={provenance || 'incident registry'} selection={sel} ask={askCopilot}
    exportCsv={() => download(`${filename}.csv`, csv(), 'text/csv')}>
    <ChartState state={state === 'ready' && !sorted.length ? 'empty' : state} message={stateMessage || 'No diagnostic timeline events recorded yet.'} />
    {sorted.length > 0 && (
      <ol className="tq-viz-timeline" aria-label={title || 'Diagnostic timeline'}>
        {sorted.map((ev, i) => {
          const active = sel && sel.id === ev.id && sel.t === ev.t;
          const evObj = { ...ev, kind: 'event', event_kind: ev.kind };
          return (
            <li key={ev.id || `${ev.t}-${i}`} className={`tq-viz-tl-item is-${ev.tone || ev.kind || 'info'}${active ? ' is-selected' : ''}`}>
              <button type="button" onClick={() => { setSel(evObj); onSelect?.(evObj); }} aria-pressed={active}>
                <time className="tq-num">{formatTime(ev.t, 'unix', span)}</time>
                <strong>{ev.label || 'Event'}</strong>
                {(ev.kind || ev.detail) && <small>{[ev.kind, ev.detail].filter(Boolean).join(' · ')}</small>}
              </button>
            </li>
          );
        })}
      </ol>
    )}
  </ChartShell>;
});

export const Heatmap = React.memo(function Heatmap({ title, description, rows = [], columns = [], values = [], unit: valueUnit = '', digits, domain, center = null, scale = SCALES.viridis, state = 'ready', stateMessage, provenance, onSelect, askCopilot, filename = 'torqva-heatmap', counts, highlightDiagonal = false }) {
  const nums = useMemo(() => values.flat().filter(isNum), [values]);
  const dm = useMemo(() => domain || extent(nums), [domain, nums]);
  const [selected, setSelected] = useState(null);
  const choose = (i, j) => { const value = values[i]?.[j]; const s = { kind: 'cell', row: rows[i], column: columns[j], value: isNum(value) ? value : null, unit: valueUnit, count: counts?.[i]?.[j] }; setSelected(s); onSelect?.(s); };
  return <ChartShell title={title} description={description} provenance={provenance} selection={selected} ask={askCopilot}
    exportCsv={() => download(`${filename}.csv`, matrixToCsv(rows, columns, values, valueUnit), 'text/csv')}>
    <ChartState state={state === 'ready' && !nums.length ? 'empty' : state} message={stateMessage} />
    <div className="tq-viz-matrix-scroll">
      <div className="tq-viz-matrix" role="grid" aria-label={title} style={{ gridTemplateColumns: `minmax(104px, auto) repeat(${Math.max(1, columns.length)}, minmax(54px, 1fr))` }}>
        <span />{columns.map((c, j) => <strong key={`${c}-${j}`} role="columnheader">{c}</strong>)}
        {rows.map((r, i) => <React.Fragment key={`${r}-${i}`}><strong role="rowheader">{r}</strong>{columns.map((c, j) => { const v = values[i]?.[j]; const bg = isNum(v) ? colorAt(scale, unit(v, dm, center)) : null; const active = selected?.row === r && selected?.column === c; const diag = highlightDiagonal && i === j; return <button type="button" role="gridcell" key={`${c}-${j}`} className={`${active ? 'is-selected' : ''}${diag ? ' is-diag' : ''}`.trim()} style={bg ? { background: bg, color: textOn(bg) } : undefined} aria-label={`${r}, ${c}: ${isNum(v) ? formatValue(v, valueUnit) : 'unavailable'}`} onClick={() => choose(i, j)} onKeyDown={(e) => { if (['Enter', ' '].includes(e.key)) { e.preventDefault(); choose(i, j); } }}>{isNum(v) ? formatValue(v, '', digits) : '—'}{counts?.[i]?.[j] != null && <small>n={counts[i][j]}</small>}</button>; })}</React.Fragment>)}
      </div>
    </div>{nums.length > 0 && <p className="tq-viz-scale"><span style={{ background: `linear-gradient(90deg, ${scale.stops.join(',')})` }} />{formatValue(dm[0], valueUnit)} <em>{scale.doc}</em> {formatValue(dm[1], valueUnit)}</p>}
  </ChartShell>;
});

export const SensorCorrelationMatrix = React.memo(function SensorCorrelationMatrix({ columns, minSamples = 5, ...props }) { const m = useMemo(() => correlationMatrix(columns || {}, minSamples), [columns, minSamples]); return <Heatmap {...props} rows={m.names} columns={m.names} values={m.r} counts={m.n} unit="r" domain={[-1, 1]} center={0} scale={SCALES.puor} />; });
export const ConfusionMatrix = React.memo(function ConfusionMatrix({ labels, values, ...props }) { const dom = useMemo(() => [0, Math.max(1, ...values.flat().filter(isNum))], [values]); return <Heatmap {...props} rows={labels} columns={labels} values={values} unit="count" domain={dom} highlightDiagonal />; });

export const BenchmarkChart = React.memo(function BenchmarkChart({ title, items = [], unit: valueUnit = '', digits, state = 'ready', stateMessage, onSelect, askCopilot, ...rest }) {
  const mx = useMemo(() => {
    const vals = items.map((x) => x.value).filter(isNum);
    const top = vals.length ? Math.max(...vals) : 0;
    if (top > 0 && top <= 0.25) return top * 1.25;
    return Math.max(1, top);
  }, [items]); const [sel, setSel] = useState(null);
  return <ChartShell title={title} {...rest} selection={sel} ask={askCopilot}>
    <ChartState state={state === 'ready' && !items.length ? 'empty' : state} message={stateMessage} />
    <div className="tq-viz-bars">{items.map((item) => <button key={item.label} type="button" onClick={() => { setSel(item); onSelect?.(item); }}><span>{item.label}</span><i><b style={{ width: `${isNum(item.value) ? Math.min(100, Math.max(0, item.value / mx * 100)) : 0}%` }} /></i><strong>{formatValue(item.value, item.unit || valueUnit, digits)}</strong>{isNum(item.reference) && <small>reference {formatValue(item.reference, item.unit || valueUnit)}</small>}</button>)}</div>
  </ChartShell>;
});
