import React, { useCallback, useMemo, useRef, useState } from 'react';
import { Download, Expand, Eye, EyeOff, LocateFixed, Minus, Plus, Sparkles } from 'lucide-react';
import {
  SCALES, bandPath, colorAt, correlationMatrix, decimateMinMax, formatTime, formatValue, inlineVars, isNum, linePath, linear,
  matrixToCsv, nearestIndex, niceTicks, seriesColor, seriesToCsv, textOn, timeTicks, unit,
} from './scale.js';

const W = 900; const H = 330; const M = { l: 64, r: 20, t: 18, b: 42 };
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

function ChartShell({ title, description, provenance, children, onReset, onZoom, exportCsv, exportSvg, ask, selection, className = '' }) {
  const root = useRef(null);
  const fullscreen = () => root.current?.requestFullscreen?.();
  return <figure ref={root} className={`tq-viz ${className}`} aria-label={title}>
    <figcaption><span><strong>{title}</strong>{description && <small>{description}</small>}</span><span className="tq-viz-tools">
      {onZoom && <><button type="button" onClick={() => onZoom(0.7)} aria-label="Zoom in"><Plus size={14} /></button><button type="button" onClick={() => onZoom(1.4)} aria-label="Zoom out"><Minus size={14} /></button></>}
      {onReset && <button type="button" onClick={onReset} aria-label="Reset view"><LocateFixed size={14} /></button>}
      {exportCsv && <button type="button" onClick={exportCsv} aria-label="Export CSV"><Download size={14} /><span>CSV</span></button>}
      {exportSvg && <button type="button" onClick={exportSvg} aria-label="Export SVG"><Download size={14} /><span>SVG</span></button>}
      <button type="button" onClick={fullscreen} aria-label="Fullscreen chart"><Expand size={14} /></button>
      {ask && <button type="button" onClick={() => ask(selection)} disabled={!selection} aria-label="Ask Copilot about selected evidence"><Sparkles size={14} /><span>Ask Copilot</span></button>}
    </span></figcaption>
    {children}
    {provenance && <p className="tq-viz-provenance">Source: {provenance}</p>}
  </figure>;
}

/** Shared interactive time-series, multi-series, before/after and forecast chart. Series use [[Unix seconds,value], ...]; null values are gaps. */
export function TimeSeriesChart({ title, description, series = [], timeKind = 'unix', state = 'ready', stateMessage, height = 330, events = [], onSelect, askCopilot, filename = 'torqva-evidence' }) {
  const validSeries = useMemo(() => series.filter((s) => Array.isArray(s.data)), [series]);
  const fullX = useMemo(() => extent(validSeries.flatMap((s) => s.data.map((p) => p?.[0]).filter(isNum))), [validSeries]);
  const [view, setView] = useState(null); const domain = view || fullX;
  const [selectedEvidence, setSelectedEvidence] = useState(null);
  const [hidden, setHidden] = useState(() => new Set()); const [tip, setTip] = useState(null); const [drag, setDrag] = useState(null);
  const svgRef = useRef(null); const shown = validSeries.filter((s) => !hidden.has(s.id || s.label));
  const values = shown.flatMap((s) => s.data.filter((p) => p && p[0] >= domain[0] && p[0] <= domain[1]).map((p) => p[1]).filter(isNum));
  shown.forEach((s) => { (s.lower || []).forEach((p) => { if (p?.[0] >= domain[0] && p[0] <= domain[1] && isNum(p[1])) values.push(p[1]); }); (s.upper || []).forEach((p) => { if (p?.[0] >= domain[0] && p[0] <= domain[1] && isNum(p[1])) values.push(p[1]); }); });
  let yd = extent(values); const pad = (yd[1] - yd[0]) * 0.08; yd = [yd[0] - pad, yd[1] + pad];
  const x = linear(domain[0], domain[1], M.l, W - M.r); const y = linear(yd[0], yd[1], H - M.b, M.t);
  const selection = selectedEvidence || (tip ? { kind: 'point', time: tip.t, measurements: tip.rows.map((r) => ({ series: r.label, value: r.value, unit: r.unit, source: r.source })) } : null);
  const at = (e) => { const r = svgRef.current.getBoundingClientRect(); return clamp((e.clientX - r.left) * W / (r.width || W), M.l, W - M.r); };
  const hover = (e) => {
    const t = x.invert(at(e)); const rows = shown.map((s) => { const i = nearestIndex(s.data, t); const p = i >= 0 ? s.data[i] : null; return p && isNum(p[1]) ? { label: s.label || s.id, value: p[1], unit: s.unit || '', source: s.source || '', color: s.color || seriesColor(validSeries.indexOf(s)), t: p[0] } : null; }).filter(Boolean);
    if (!rows.length) { setTip(null); return; } const tt = rows.reduce((a, r) => Math.abs(r.t - t) < Math.abs(a - t) ? r.t : a, rows[0].t); setTip({ t: tt, rows });
  };
  const zoom = (factor) => { const c = (domain[0] + domain[1]) / 2; const half = (domain[1] - domain[0]) * factor / 2; setView([clamp(c - half, fullX[0], fullX[1]), clamp(c + half, fullX[0], fullX[1])]); };
  const endDrag = (e) => { if (drag == null) return; const b = at(e); if (Math.abs(b - drag) > 8) { const range = [x.invert(Math.min(drag, b)), x.invert(Math.max(drag, b))]; const s = { kind: 'range', from: range[0], to: range[1] }; setView(range); setSelectedEvidence(s); onSelect?.(s); } setDrag(null); };
  const exportSvg = () => { const text = new XMLSerializer().serializeToString(svgRef.current); download(`${filename}.svg`, inlineVars(text, svgRef.current), 'image/svg+xml'); };
  const provenance = [...new Set(validSeries.map((s) => s.source).filter(Boolean))].join(', ') || null;
  return <ChartShell title={title} description={description} provenance={provenance} selection={selection} ask={askCopilot} onReset={() => setView(null)} onZoom={zoom}
    exportCsv={() => download(`${filename}.csv`, seriesToCsv(validSeries, domain[0], domain[1]), 'text/csv')} exportSvg={exportSvg}>
    <ChartState state={state === 'ready' && !values.length ? 'empty' : state} message={stateMessage} />
    <div className="tq-viz-plot" style={{ '--viz-height': `${height}px` }}>
      <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${title}. Use arrow keys to pan and plus or minus to zoom.`} tabIndex="0"
        onPointerMove={hover} onPointerLeave={() => { if (drag == null) setTip(null); }} onPointerDown={(e) => setDrag(at(e))} onPointerUp={endDrag}
        onKeyDown={(e) => { const span = domain[1] - domain[0]; if (e.key === '+' || e.key === '=') zoom(0.7); else if (e.key === '-') zoom(1.4); else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { const d = span * 0.1 * (e.key === 'ArrowLeft' ? -1 : 1); setView([clamp(domain[0] + d, fullX[0], fullX[1] - span), clamp(domain[1] + d, fullX[0] + span, fullX[1])]); } else return; e.preventDefault(); }}>
        <rect className="tq-viz-bg" x={M.l} y={M.t} width={W - M.l - M.r} height={H - M.t - M.b} />
        {niceTicks(yd[0], yd[1], 5).map((v) => <g key={v}><line className="tq-viz-grid" x1={M.l} x2={W - M.r} y1={y(v)} y2={y(v)} /><text className="tq-viz-axis" x={M.l - 9} y={y(v) + 4} textAnchor="end">{formatValue(v)}</text></g>)}
        {timeTicks(domain[0], domain[1], 6).map((t) => <g key={t}><line className="tq-viz-grid" x1={x(t)} x2={x(t)} y1={M.t} y2={H - M.b} /><text className="tq-viz-axis" x={x(t)} y={H - 15} textAnchor="middle">{formatTime(t, timeKind, domain[1] - domain[0])}</text></g>)}
        {shown.map((s, i) => { const points = decimateMinMax(s.data.filter((p) => p?.[0] >= domain[0] && p[0] <= domain[1]), domain[0], domain[1], 600); const gap = s.gapSeconds ?? Infinity; return <g key={s.id || s.label}>
          {s.lower && s.upper && <path className="tq-viz-band" d={bandPath(s.lower, s.upper, x, y)} fill={s.color || seriesColor(validSeries.indexOf(s))} />}
          <path className="tq-viz-line" d={linePath(points, x, y, gap, s.step)} stroke={s.color || seriesColor(validSeries.indexOf(s))} strokeDasharray={s.dashed ? '6 4' : undefined} data-series={s.id || s.label} />
        </g>; })}
        {events.filter((ev) => ev.t >= domain[0] && ev.t <= domain[1]).map((ev, i) => <g key={ev.id || i} className="tq-viz-event" onClick={() => { const s = { ...ev, kind: 'event', event_kind: ev.kind }; setSelectedEvidence(s); onSelect?.(s); }}><line x1={x(ev.t)} x2={x(ev.t)} y1={M.t} y2={H - M.b} /><circle cx={x(ev.t)} cy={M.t + 7} r="4"><title>{ev.label}</title></circle></g>)}
        {tip && <g className="tq-viz-cross"><line x1={x(tip.t)} x2={x(tip.t)} y1={M.t} y2={H - M.b} />{tip.rows.map((r) => <circle key={r.label} cx={x(r.t)} cy={y(r.value)} r="4" fill={r.color} />)}</g>}
        {drag != null && <line className="tq-viz-select" x1={drag} x2={drag} y1={M.t} y2={H - M.b} />}
      </svg>
      {tip && <div className="tq-viz-tip" style={{ left: `${clamp(x(tip.t) / W * 100, 12, 82)}%` }} role="status"><strong>{formatTime(tip.t, timeKind, domain[1] - domain[0])}</strong>{tip.rows.map((r) => <span key={r.label}><i style={{ background: r.color }} />{r.label}: {formatValue(r.value, r.unit)} <small>{r.source}</small></span>)}</div>}
    </div>
    <div className="tq-viz-legend" aria-label="Series visibility">{validSeries.map((s, i) => { const id = s.id || s.label; const off = hidden.has(id); return <button type="button" key={id} aria-pressed={!off} onClick={() => setHidden((old) => { const n = new Set(old); off ? n.delete(id) : n.add(id); return n; })}><i style={{ background: s.color || seriesColor(i) }} />{off ? <EyeOff size={12} /> : <Eye size={12} />}{s.label || s.id}{s.unit && <small>{s.unit}</small>}</button>; })}</div>
  </ChartShell>;
}

export const MultiSeriesChart = TimeSeriesChart;
export function BeforeAfterChart({ before, after, ...props }) { return <TimeSeriesChart {...props} series={[{ ...before, label: before?.label || 'Before' }, { ...after, label: after?.label || 'After' }]} />; }
export function ForecastChart({ observed, forecast, lower, upper, ...props }) { return <TimeSeriesChart {...props} series={[observed, { ...forecast, lower, upper, label: forecast?.label || 'Forecast' }].filter(Boolean)} />; }
export function DiagnosticTimeline({ events = [], ...props }) { const data = events.map((e, i) => [e.t, e.lane ?? i % 2]); return <TimeSeriesChart {...props} timeKind="unix" events={events} series={[{ id: 'timeline', label: 'Diagnostic events', unit: 'lane', source: 'incident registry', data, step: true }]} />; }

export function Heatmap({ title, description, rows = [], columns = [], values = [], unit: valueUnit = '', digits, domain, center = null, scale = SCALES.viridis, state = 'ready', provenance, onSelect, askCopilot, filename = 'torqva-heatmap', counts }) {
  const nums = values.flat().filter(isNum); const dm = domain || extent(nums); const [selected, setSelected] = useState(null);
  const choose = (i, j) => { const value = values[i]?.[j]; const s = { kind: 'cell', row: rows[i], column: columns[j], value: isNum(value) ? value : null, unit: valueUnit, count: counts?.[i]?.[j] }; setSelected(s); onSelect?.(s); };
  return <ChartShell title={title} description={description} provenance={provenance} selection={selected} ask={askCopilot}
    exportCsv={() => download(`${filename}.csv`, matrixToCsv(rows, columns, values, valueUnit), 'text/csv')}>
    <ChartState state={state === 'ready' && !nums.length ? 'empty' : state} />
    <div className="tq-viz-matrix-scroll">
      <div className="tq-viz-matrix" role="grid" aria-label={title} style={{ gridTemplateColumns: `minmax(88px, auto) repeat(${columns.length}, minmax(44px, 1fr))` }}>
        <span />{columns.map((c) => <strong key={c} role="columnheader">{c}</strong>)}
        {rows.map((r, i) => <React.Fragment key={r}><strong role="rowheader">{r}</strong>{columns.map((c, j) => { const v = values[i]?.[j]; const bg = isNum(v) ? colorAt(scale, unit(v, dm, center)) : null; const active = selected?.row === r && selected?.column === c; return <button type="button" role="gridcell" key={c} className={active ? 'is-selected' : ''} style={bg ? { background: bg, color: textOn(bg) } : undefined} aria-label={`${r}, ${c}: ${isNum(v) ? formatValue(v, valueUnit) : 'unavailable'}`} onClick={() => choose(i, j)} onKeyDown={(e) => { if (['Enter', ' '].includes(e.key)) { e.preventDefault(); choose(i, j); } }}>{isNum(v) ? formatValue(v, '', digits) : '—'}{counts?.[i]?.[j] != null && <small>n={counts[i][j]}</small>}</button>; })}</React.Fragment>)}
      </div>
    </div>{nums.length > 0 && <p className="tq-viz-scale"><span style={{ background: `linear-gradient(90deg, ${scale.stops.join(',')})` }} />{formatValue(dm[0], valueUnit)} <em>{scale.doc}</em> {formatValue(dm[1], valueUnit)}</p>}
  </ChartShell>;
}

export function SensorCorrelationMatrix({ columns, minSamples = 5, ...props }) { const m = useMemo(() => correlationMatrix(columns || {}, minSamples), [columns, minSamples]); return <Heatmap {...props} rows={m.names} columns={m.names} values={m.r} counts={m.n} unit="r" domain={[-1, 1]} center={0} scale={SCALES.puor} />; }
export function ConfusionMatrix({ labels, values, ...props }) { return <Heatmap {...props} rows={labels} columns={labels} values={values} unit="count" domain={[0, Math.max(1, ...values.flat().filter(isNum))]} />; }

export function BenchmarkChart({ title, items = [], unit: valueUnit = '', digits, onSelect, askCopilot, ...rest }) {
  const mx = Math.max(1, ...items.map((x) => x.value).filter(isNum)); const [sel, setSel] = useState(null);
  return <ChartShell title={title} {...rest} selection={sel} ask={askCopilot}><div className="tq-viz-bars">{items.map((item) => <button key={item.label} type="button" onClick={() => { setSel(item); onSelect?.(item); }}><span>{item.label}</span><i><b style={{ width: `${isNum(item.value) ? item.value / mx * 100 : 0}%` }} /></i><strong>{formatValue(item.value, item.unit || valueUnit, digits)}</strong>{isNum(item.reference) && <small>reference {formatValue(item.reference, item.unit || valueUnit)}</small>}</button>)}</div></ChartShell>;
}
