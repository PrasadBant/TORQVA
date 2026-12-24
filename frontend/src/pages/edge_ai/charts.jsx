// Small SVG charts for the Edge AI page. They follow the shared viz look (the tq-viz frame, grid and axis classes) and use only theme variables.
// Drawn at the real pixel width (ResizeObserver) so text stays crisp; no chart library is needed here.
import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { niceTicks } from '../../shared/viz/scale.js';
import { hzTick, num } from './vocab.js';

function useWidth(fallback = 640) {
  const ref = useRef(null);
  const [w, setW] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const read = () => { const r = el.getBoundingClientRect().width; if (r > 40) setW((old) => (Math.abs(old - r) > 1 ? Math.round(r) : old)); };
    read();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

const extent = (arrays, fallback) => {
  let lo = Infinity; let hi = -Infinity;
  arrays.forEach((a) => a.forEach((v) => { if (num(v)) { if (v < lo) lo = v; if (v > hi) hi = v; } }));
  if (!Number.isFinite(lo)) return fallback;
  if (lo === hi) { const d = Math.abs(lo) * 0.1 || 1; return [lo - d, hi + d]; }
  return [lo, hi];
};
const fmtTick = (v) => (Math.abs(v) >= 1000 ? `${+(v / 1000).toFixed(1)}k` : `${+v.toFixed(2)}`);
const nearest = (pts, x) => {
  let lo = 0; let hi = pts.length - 1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (pts[mid][0] < x) lo = mid; else hi = mid; }
  return pts.length && Math.abs(pts[lo][0] - x) <= Math.abs(pts[hi][0] - x) ? lo : hi;
};

/** Builds a path that breaks at missing (null) values, so an abstained window is a gap, never a point on the line. */
function pathOf(points, sx, sy, step) {
  let d = ''; let pen = false; let py = 0;
  points.forEach(([x, y]) => {
    if (!num(y) || !num(x)) { pen = false; return; }
    const px = sx(x); const qy = sy(y);
    if (!pen) d += `M${px.toFixed(1)} ${qy.toFixed(1)}`;
    else d += step ? `L${px.toFixed(1)} ${py.toFixed(1)}L${px.toFixed(1)} ${qy.toFixed(1)}` : `L${px.toFixed(1)} ${qy.toFixed(1)}`;
    pen = true; py = qy;
  });
  return d;
}

const LANE = 14;

/**
 * Line chart. series: [{id,label,color,points:[[x,y|null]],dashed,width,step,faint}]. bands: vertical shading [{x0,x1,color,opacity,hatch}].
 * hlines: [{y,label,color,dashed}]. lanes: thin strips under the plot [{label,color,ranges:[[x0,x1]]}] (used for hidden ground truth, shading only).
 * bandLegend: [{label,color,hatch}] legend entries for the shading.
 */
export const LineChart = React.memo(function LineChart({
  title, description, series = [], xDomain, yDomain, xLabel, yLabel, xFormat = fmtTick, yFormat = fmtTick, height = 290, bands = [], hlines = [], lanes = [], bandLegend = [],
  emptyText = 'No data to plot yet.', tipNotes, right, source, testid,
}) {
  const [ref, W] = useWidth();
  const uid = useId().replace(/[^a-zA-Z0-9]/g, '');
  const [hx, setHx] = useState(null);
  const chartHeight = Math.max(height || 0, 140);
  const M = { l: W < 420 ? 50 : 56, r: 16, t: 20 };
  const bottom = 38 + lanes.length * LANE;
  const clean = useMemo(() => series.filter((s) => Array.isArray(s.points) && s.points.length), [series]);
  const hasValues = useMemo(() => clean.some((s) => s.points.some((p) => num(p[1]))), [clean]);
  const xd = useMemo(() => xDomain || extent(clean.map((s) => s.points.map((p) => p[0])), [0, 1]), [xDomain, clean]);
  const yd = useMemo(() => {
    if (yDomain) return yDomain;
    const [lo, hi] = extent([...clean.map((s) => s.points.map((p) => p[1])), hlines.map((h) => h.y)], [0, 1]);
    const pad = (hi - lo) * 0.08;
    return [lo - pad, hi + pad];
  }, [yDomain, clean, hlines]);
  const pw = Math.max(40, W - M.l - M.r); const ph = Math.max(40, chartHeight - M.t - bottom);
  const sx = useCallback((v) => M.l + ((v - xd[0]) / (xd[1] - xd[0] || 1)) * pw, [xd, pw]);
  const sy = useCallback((v) => M.t + ph - ((v - yd[0]) / (yd[1] - yd[0] || 1)) * ph, [yd, ph]);
  const xt = useMemo(() => niceTicks(xd[0], xd[1], Math.max(3, Math.floor(pw / 95))), [xd, pw]);
  const yt = useMemo(() => niceTicks(yd[0], yd[1], Math.max(3, Math.floor(ph / 44))), [yd, ph]);
  const paths = useMemo(() => clean.map((s) => ({ s, d: pathOf(s.points, sx, sy, s.step) })), [clean, sx, sy]);
  const tip = useMemo(() => {
    if (hx === null) return null;
    const rows = clean.map((s) => { const i = nearest(s.points, hx); const p = s.points[i]; return num(p?.[1]) ? { s, x: p[0], y: p[1] } : null; }).filter(Boolean);
    if (!rows.length) return null;
    const x = rows.reduce((a, r) => (Math.abs(r.x - hx) < Math.abs(a - hx) ? r.x : a), rows[0].x);
    return { x, rows, notes: tipNotes ? tipNotes(x) : [] };
  }, [hx, clean, tipNotes]);
  const base = clean[0]?.points || [];
  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    setHx(xd[0] + ((px - M.l) / pw) * (xd[1] - xd[0]));
  };
  const onKey = (e) => {
    if (!base.length || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight')) return;
    e.preventDefault();
    const cur = hx === null ? base.length - 1 : nearest(base, hx);
    const nx = Math.max(0, Math.min(base.length - 1, cur + (e.key === 'ArrowRight' ? 1 : -1)));
    setHx(base[nx][0]);
  };
  const plotBottom = M.t + ph;
  // A value above a fixed top of scale is marked at the edge: a line that leaves the plot must not read as "no data".
  const offScale = useMemo(() => (yDomain ? clean.flatMap((s) => s.points.filter((p) => num(p[1]) && num(p[0]) && p[1] > yd[1]).map((p) => ({ x: p[0], color: s.color }))) : []), [clean, yd, yDomain]);
  const legendItems = [
    ...clean.map((s) => ({ key: s.id || s.label, label: s.label, color: s.color, dashed: s.dashed, dash: s.dash })),
    ...bandLegend.map((b) => ({ key: `b-${b.label}`, label: b.label, color: b.color, swatch: true, hatch: b.hatch })),
    ...lanes.map((l) => ({ key: `l-${l.label}`, label: l.label, color: l.color, swatch: true })),
    ...(offScale.length ? [{ key: 'off-scale', label: 'Above the top of the scale', color: clean[0]?.color, above: true }] : []),
  ];
  return (
    <figure className="tq-viz eai-chart" aria-label={title} data-testid={testid}>
      <figcaption><span><strong>{title}</strong>{description && <small>{description}</small>}</span>{right}</figcaption>
      {!hasValues && <p className="eai-plot-note" role="status">{emptyText}</p>}
      <div className="eai-plot" ref={ref} style={{ height: hasValues ? chartHeight : 0, overflow: hasValues ? undefined : 'hidden' }} hidden={!hasValues}>
        <svg width={W} height={chartHeight} role="img" tabIndex={0} aria-label={`${title}. ${xLabel ? `Horizontal axis ${xLabel}. ` : ''}${yLabel ? `Vertical axis ${yLabel}. ` : ''}Left and right arrow keys move the cursor.`}
          onPointerMove={onMove} onPointerLeave={() => setHx(null)} onKeyDown={onKey} onBlur={() => setHx(null)}>
          <defs>
            <pattern id={`hatch-${uid}`} width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line x1="0" y1="0" x2="0" y2="6" style={{ stroke: 'var(--tq-off)', strokeWidth: 1.4, opacity: 0.55 }} /></pattern>
            <clipPath id={`clip-${uid}`}><rect x={M.l} y={M.t} width={pw} height={ph} /></clipPath>
          </defs>
          <rect className="tq-viz-bg" x={M.l} y={M.t} width={pw} height={ph} />
          {bands.map((b, i) => {
            const x0 = Math.max(M.l, sx(b.x0)); const x1 = Math.min(M.l + pw, sx(b.x1));
            if (!(x1 > x0)) return null;
            return <rect key={i} x={x0} y={M.t} width={Math.max(1, x1 - x0)} height={ph} style={{ fill: b.hatch ? `url(#hatch-${uid})` : b.color, opacity: b.hatch ? 1 : (b.opacity ?? 0.14) }} />;
          })}
          {yt.map((v) => <g key={`y${v}`}><line className="tq-viz-grid" x1={M.l} x2={M.l + pw} y1={sy(v)} y2={sy(v)} /><text className="tq-viz-axis" x={M.l - 9} y={sy(v) + 4} textAnchor="end">{yFormat(v)}</text></g>)}
          {xt.map((v) => <g key={`x${v}`}><line className="tq-viz-grid" x1={sx(v)} x2={sx(v)} y1={M.t} y2={plotBottom} /><text className="tq-viz-axis" x={sx(v)} y={plotBottom + lanes.length * LANE + 16} textAnchor="middle">{xFormat(v)}</text></g>)}
          {yLabel && <text className="tq-viz-axis eai-axis-unit" x={M.l} y={13}>{yLabel}</text>}
          {xLabel && <text className="tq-viz-axis eai-axis-unit" x={M.l + pw} y={chartHeight - 4} textAnchor="end">{xLabel}</text>}
          <g clipPath={`url(#clip-${uid})`}>
            {hlines.map((h) => (num(h.y) && h.y >= yd[0] && h.y <= yd[1]) ? <line key={h.label} x1={M.l} x2={M.l + pw} y1={sy(h.y)} y2={sy(h.y)} style={{ stroke: h.color || 'var(--tq-warn)', strokeWidth: 1.5, strokeDasharray: h.dashed === false ? undefined : '6 4' }} /> : null)}
            {clean.map((s) => { const v = s.points.filter((p) => num(p[1])); return v.length === 1 ? <circle key={`pt-${s.id}`} cx={sx(v[0][0])} cy={sy(v[0][1])} r="4" style={{ fill: s.color }} /> : null; })}
            {paths.map(({ s, d }) => <path key={s.id || s.label} d={d} className="tq-viz-line" style={{ stroke: s.color, strokeWidth: s.width || 2, strokeDasharray: s.dash || (s.dashed ? '6 4' : undefined), opacity: s.faint ? 0.75 : 1 }} data-series={s.id || s.label} />)}
          </g>
          {offScale.map((o, i) => <path key={i} className="eai-offscale" d={`M${sx(o.x).toFixed(1)} ${M.t + 1}l4 7h-8z`} style={{ fill: o.color }} />)}
          {hlines.map((h) => (num(h.y) && h.y >= yd[0] && h.y <= yd[1]) ? <text key={`t${h.label}`} className="tq-viz-axis eai-hline-label" x={M.l + pw - 6} y={Math.max(M.t + 13, sy(h.y) - 6)} textAnchor="end" style={{ fill: h.color || 'var(--tq-warn)' }}>{h.label}</text> : null)}
          {lanes.map((l, i) => (
            <g key={l.label}><title>{l.label}</title>
              <rect x={M.l} y={plotBottom + 4 + i * LANE} width={pw} height={LANE - 5} style={{ fill: 'var(--tq-s2)', stroke: 'var(--tq-border-soft)' }} />
              {l.ranges.map(([a, b], j) => { const x0 = Math.max(M.l, sx(a)); const x1 = Math.min(M.l + pw, sx(b)); return x1 > x0 ? <rect key={j} x={x0} y={plotBottom + 4 + i * LANE} width={Math.max(1.5, x1 - x0)} height={LANE - 5} style={{ fill: l.color, opacity: 0.55 }} /> : null; })}
            </g>))}
          {tip && <g className="tq-viz-cross"><line x1={sx(tip.x)} x2={sx(tip.x)} y1={M.t} y2={plotBottom} />{tip.rows.map((r) => <circle key={r.s.id || r.s.label} cx={sx(r.x)} cy={sy(r.y)} r="3.5" style={{ fill: r.s.color }} />)}</g>}
        </svg>
        {tip && (
          <div className="tq-viz-tip eai-tip" style={{ left: `${Math.min(Math.max(sx(tip.x), 90), W - 90)}px` }} role="status">
            <strong>{xFormat(tip.x)}{xLabel ? ` ${xLabel}` : ''}</strong>
            {tip.rows.map((r) => <span key={r.s.id || r.s.label}><i style={{ background: r.s.color }} />{r.s.label}: {yFormat(r.y)}</span>)}
            {tip.notes.map((n) => <span key={n}>{n}</span>)}
          </div>)}
      </div>
      {hasValues && legendItems.length > 0 && (
        <div className="eai-legend" aria-label="Legend">
          {legendItems.map((it) => (
            <span key={it.key}>
              {it.above ? <b aria-hidden="true" style={{ color: it.color }}>▲</b> : it.dash
                ? <svg className="eai-dash" width="22" height="4" aria-hidden="true"><line x1="0" y1="2" x2="22" y2="2" style={{ stroke: it.color, strokeWidth: 2, strokeDasharray: it.dash }} /></svg>
                : it.swatch
                ? <i className="eai-swatch" style={it.hatch ? { background: 'repeating-linear-gradient(45deg, var(--tq-off) 0 1.5px, transparent 1.5px 5px)' } : { background: it.color, opacity: 0.6 }} />
                : <i className="eai-line" style={{ borderTopColor: it.color, borderTopStyle: it.dashed ? 'dashed' : 'solid' }} />}
              {it.label}
            </span>))}
        </div>)}
      {source && <p className="tq-viz-provenance">{source}</p>}
    </figure>
  );
});

/** The 14 band energies as bars (current window) with the healthy reference mean and one standard deviation as whiskers. */
export const BandChart = React.memo(function BandChart({ title, description, values = [], edges = [], healthy = null, height = 230, source, testid }) {
  const [ref, W] = useWidth();
  const chartHeight = Math.max(height || 0, 160);
  const M = { l: W < 420 ? 50 : 56, r: 16, t: 20, b: 38 };
  const pw = Math.max(80, W - M.l - M.r); const ph = chartHeight - M.t - M.b;
  const yd = useMemo(() => {
    const all = [...values, ...(healthy ? healthy.band_db_mean.map((m, i) => m - (healthy.band_db_std[i] || 0)) : []), ...(healthy ? healthy.band_db_mean.map((m, i) => m + (healthy.band_db_std[i] || 0)) : [])].filter(num);
    if (!all.length) return [-100, -30];
    return [Math.floor((Math.min(...all) - 3) / 10) * 10, Math.ceil((Math.max(...all) + 2) / 10) * 10];
  }, [values, healthy]);
  const sy = (v) => M.t + ph - ((v - yd[0]) / (yd[1] - yd[0])) * ph;
  const slot = pw / Math.max(1, values.length);
  const yt = niceTicks(yd[0], yd[1], 5);
  const summary = `${values.length} band levels in dB${healthy ? ', compared with the healthy reference mean and one standard deviation' : ''}.`;
  return (
    <figure className="tq-viz eai-chart" aria-label={title} data-testid={testid}>
      <figcaption><span><strong>{title}</strong>{description && <small>{description}</small>}</span></figcaption>
      <div className="eai-plot" ref={ref} style={{ height: chartHeight }}>
        <svg width={W} height={chartHeight} role="img" aria-label={`${title}. ${summary}`}>
          <rect className="tq-viz-bg" x={M.l} y={M.t} width={pw} height={ph} />
          {yt.map((v) => <g key={v}><line className="tq-viz-grid" x1={M.l} x2={M.l + pw} y1={sy(v)} y2={sy(v)} /><text className="tq-viz-axis" x={M.l - 9} y={sy(v) + 4} textAnchor="end">{v}</text></g>)}
          <text className="tq-viz-axis eai-axis-unit" x={M.l} y={13}>dB (relative to full scale)</text>
          <text className="tq-viz-axis eai-axis-unit" x={M.l + pw} y={chartHeight - 4} textAnchor="end">band lower edge, Hz</text>
          {values.map((v, i) => {
            const x = M.l + i * slot + slot * 0.16; const bw = slot * 0.68;
            const cx = x + bw / 2; const hm = healthy?.band_db_mean?.[i]; const hs = healthy?.band_db_std?.[i] || 0;
            const showTick = slot >= 26 || i % 2 === 0;
            return (
              <g key={i}>
                <title>{`Band ${i}, ${edges[i] !== undefined ? `${hzTick(edges[i])} to ${hzTick(edges[i + 1])} Hz` : ''}: ${num(v) ? v.toFixed(1) : '—'} dB${num(hm) ? `; healthy reference ${hm.toFixed(1)} dB, standard deviation ${hs.toFixed(1)}` : ''}`}</title>
                {num(v) && <rect x={x} y={sy(v)} width={bw} height={Math.max(1, M.t + ph - sy(v))} rx="2" style={{ fill: 'var(--tq-chart-1)', opacity: 0.85 }} />}
                {num(hm) && <g style={{ stroke: 'var(--tq-text)', strokeWidth: 1.5 }}><line x1={cx} x2={cx} y1={sy(hm - hs)} y2={sy(hm + hs)} /><line x1={cx - 5} x2={cx + 5} y1={sy(hm - hs)} y2={sy(hm - hs)} /><line x1={cx - 5} x2={cx + 5} y1={sy(hm + hs)} y2={sy(hm + hs)} /><line x1={cx - 7} x2={cx + 7} y1={sy(hm)} y2={sy(hm)} style={{ strokeWidth: 2.5 }} /></g>}
                {showTick && <text className="tq-viz-axis" x={cx} y={M.t + ph + 16} textAnchor="middle">{edges[i] !== undefined ? hzTick(edges[i]) : i}</text>}
              </g>);
          })}
        </svg>
      </div>
      <div className="eai-legend" aria-label="Legend">
        <span><i className="eai-swatch" style={{ background: 'var(--tq-chart-1)', opacity: 0.85 }} />Current window</span>
        {healthy && <span><i className="eai-whisker" />Healthy reference, mean ± 1 std ({healthy.rpm_range ? `${healthy.rpm_range[0]} to ${healthy.rpm_range[1]} RPM, ` : ''}{healthy.windows} windows)</span>}
      </div>
      {source && <p className="tq-viz-provenance">{source}</p>}
    </figure>
  );
});

/** Horizontal meter: value against a fixed domain with labelled markers. Used for the normalised score (1.0 is the healthy-reference threshold). */
export function ScoreMeter({ value, max = 4, marks = [], tone = 'info', label }) {
  const v = num(value) ? Math.max(0, Math.min(max, value)) : null;
  return (
    <div className="eai-meter" role="img" aria-label={label}>
      <div className="eai-meter-track">
        {v !== null && <i className={`eai-meter-fill is-${tone}`} style={{ width: `${(v / max) * 100}%` }} />}
        {marks.map((m) => <b key={m.at} className="eai-meter-mark" style={{ left: `${(m.at / max) * 100}%` }}><span>{m.label}</span></b>)}
      </div>
    </div>
  );
}

/** A labelled horizontal share bar (0 to 1). */
export function ShareBar({ label, value, note }) {
  const v = num(value) ? Math.max(0, Math.min(1, value)) : null;
  return (
    <li className="eai-share">
      <span>{label}</span>
      <span className="eai-share-track" role="img" aria-label={`${label}: ${v === null ? 'not reported' : `${(v * 100).toFixed(0)} percent of the signal energy`}`}>{v !== null && <i style={{ width: `${v * 100}%` }} />}</span>
      <strong className="tq-num">{v === null ? '—' : `${(v * 100).toFixed(0)} %`}</strong>
      {note && <small>{note}</small>}
    </li>
  );
}
