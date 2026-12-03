// Pure helpers for the shared visualization components (no React, no DOM): scales, ticks, min/max decimation, nearest-point search, correlation,
// documented colour maps, CSV export and CSS-variable inlining for image export. Everything here is unit tested (src/tests/torqva_viz.test.jsx).
//
// Data contract used by every chart: a series is `[[t, v], ...]` with t in Unix seconds (or any number for relative axes) ascending, and v a finite
// number or null. null is a MISSING reading: it breaks lines and is exported as an empty cell, never as 0.

export const isNum = (x) => typeof x === 'number' && Number.isFinite(x);

/** Series colours: Okabe-Ito based (colour-vision-deficiency safe). The actual colours come from CSS variables so both themes get readable values. */
export const SERIES_VARS = ['--tq-viz-1', '--tq-viz-2', '--tq-viz-3', '--tq-viz-4', '--tq-viz-5', '--tq-viz-6', '--tq-viz-7'];
export const seriesColor = (i) => `var(${SERIES_VARS[i % SERIES_VARS.length]})`;

/** "Nice" tick values covering [lo, hi] with about `count` ticks (1, 2, 5 x 10^k steps). */
export function niceTicks(lo, hi, count = 5) {
  if (!isNum(lo) || !isNum(hi)) return [];
  if (lo === hi) { const d = Math.abs(lo) > 0 ? Math.abs(lo) * 0.1 : 1; lo -= d; hi += d; }
  const span = hi - lo;
  const raw = span / Math.max(1, count);
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = (norm >= 5 ? 10 : norm >= 2 ? 5 : norm >= 1 ? 2 : 1) * mag;
  const start = Math.ceil(lo / step - 1e-9) * step;
  const out = [];
  for (let v = start; v <= hi + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : Number(v.toPrecision(12)));
  return out;
}

/** Time ticks: whole multiples of a human step (1, 2, 5, 10, 15, 30 s; 1, 2, 5, 10, 15, 30 min; 1, 3, 6, 12 h; 1 d). */
const T_STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600, 43200, 86400];
export function timeTicks(t0, t1, count = 6) {
  if (!isNum(t0) || !isNum(t1) || t1 <= t0) return [];
  const raw = (t1 - t0) / Math.max(1, count);
  const step = T_STEPS.find((s) => s >= raw) || T_STEPS[T_STEPS.length - 1];
  const out = [];
  for (let t = Math.ceil(t0 / step) * step; t <= t1 + 1e-9; t += step) out.push(Number(t.toFixed(6)));
  return out;
}

export function formatTime(t, kind, span) {
  if (!isNum(t)) return '';
  if (kind === 'relative') { const a = Math.abs(t); return `${t < 0 ? '−' : t > 0 ? '+' : ''}${a >= 120 ? `${(a / 60).toFixed(a % 60 ? 1 : 0)} min` : `${a % 1 ? a.toFixed(1) : a.toFixed(0)} s`}`; }
  if (kind === 'number') return String(Number(t.toPrecision(6)));
  const d = new Date(t * 1000);
  const hms = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
  return span != null && span >= 86400 * 1.5 ? `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${hms.slice(0, 5)}` : span != null && span < 30 ? `${hms}.${String(d.getMilliseconds()).padStart(3, '0').slice(0, 1)}` : hms;
}

export function formatValue(v, unit = '', digits) {
  if (!isNum(v)) return '—';
  const a = Math.abs(v);
  const d = digits ?? (a >= 1000 ? 0 : a >= 100 ? 1 : a >= 10 ? 2 : a >= 1 ? 2 : a === 0 ? 0 : 3);
  return `${v.toFixed(d)}${unit ? ` ${unit}` : ''}`;
}

/** Linear scale d0..d1 -> r0..r1. */
export function linear(d0, d1, r0, r1) {
  const k = d1 === d0 ? 0 : (r1 - r0) / (d1 - d0);
  const f = (x) => r0 + (x - d0) * k;
  f.invert = (y) => (k === 0 ? d0 : d0 + (y - r0) / k);
  return f;
}

/** Index of the point whose t is nearest to `t` (binary search over ascending t). -1 for an empty series. */
export function nearestIndex(data, t) {
  const n = data.length;
  if (!n) return -1;
  let lo = 0; let hi = n - 1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (data[mid][0] <= t) lo = mid; else hi = mid; }
  return Math.abs(data[lo][0] - t) <= Math.abs(data[hi][0] - t) ? lo : hi;
}

/** Points with t0 <= t <= t1, widened by one point on each side so lines reach the edge of the view. */
export function sliceRange(data, t0, t1) {
  const n = data.length;
  if (!n) return [];
  let lo = 0; let hi = n;
  while (lo < hi) { const m = (lo + hi) >> 1; if (data[m][0] < t0) lo = m + 1; else hi = m; }
  const a = Math.max(0, lo - 1);
  lo = a; hi = n;
  while (lo < hi) { const m = (lo + hi) >> 1; if (data[m][0] <= t1) lo = m + 1; else hi = m; }
  return data.slice(a, Math.min(n, lo + 1));
}

/**
 * Min/max decimation for line charts: at most about 2 x `buckets` points, keeping every bucket's lowest and highest value (so peaks and valleys
 * survive) and every missing reading (null), which is emitted as a `null` entry that breaks the line. Order within a bucket is preserved.
 */
export function decimateMinMax(data, t0, t1, buckets) {
  const n = data.length;
  if (n <= buckets * 2 || t1 <= t0) return data;
  const out = [];
  const w = (t1 - t0) / buckets;
  let cur = -1; let mn = null; let mx = null;
  const flush = () => {
    if (mn === null) return;
    if (mn === mx) out.push(mn); else if (mn[0] <= mx[0]) { out.push(mn, mx); } else { out.push(mx, mn); }
    mn = mx = null;
  };
  let lastNull = false;
  for (let i = 0; i < n; i += 1) {
    const p = data[i];
    if (!isNum(p[1])) { flush(); if (!lastNull) out.push(null); lastNull = true; cur = -1; continue; }
    lastNull = false;
    const b = Math.max(0, Math.min(buckets - 1, Math.floor((p[0] - t0) / w)));
    if (b !== cur) { flush(); cur = b; }
    if (mn === null) { mn = p; mx = p; } else { if (p[1] < mn[1]) mn = p; if (p[1] > mx[1]) mx = p; }
  }
  flush();
  return out;
}

/** Median time step of a series (seconds), used to decide when a long silence is a gap. */
export function medianStep(data) {
  const n = data.length;
  if (n < 3) return null;
  const step = Math.max(1, Math.floor(n / 200));
  const ds = [];
  for (let i = step; i < n; i += step) ds.push(data[i][0] - data[i - step][0]);
  ds.sort((a, b) => a - b);
  return ds[ds.length >> 1] / step;
}

/** Spans [t_from, t_to] with no valid reading: null runs and silences longer than `factor` x the median step. */
export function gapSpans(data, factor = 5) {
  const out = [];
  const ms = medianStep(data);
  const limit = ms && ms > 0 ? ms * factor : Infinity;
  let runStart = null;
  for (let i = 0; i < data.length; i += 1) {
    const p = data[i];
    if (!isNum(p[1])) { if (runStart === null) runStart = i > 0 ? data[i - 1][0] : p[0]; continue; }
    if (runStart !== null) { out.push([runStart, p[0]]); runStart = null; }
    if (i > 0 && isNum(data[i - 1][1]) && p[0] - data[i - 1][0] > limit) out.push([data[i - 1][0], p[0]]);
  }
  if (runStart !== null && data.length) out.push([runStart, data[data.length - 1][0]]);
  return out;
}

/** SVG path for decimated points; null entries and silences longer than `gapS` start a new sub-path. */
export function linePath(points, x, y, gapS = Infinity, step = false) {
  let d = ''; let pen = false; let prev = null;
  for (let i = 0; i < points.length; i += 1) {
    const p = points[i];
    if (p === null || !isNum(p[1])) { pen = false; prev = null; continue; }
    if (prev && p[0] - prev[0] > gapS) pen = false;
    const px = x(p[0]).toFixed(1); const py = y(p[1]).toFixed(1);
    if (!pen) d += `M${px} ${py}`;
    else d += step ? `H${px}V${py}` : `L${px} ${py}`;
    pen = true; prev = p;
  }
  return d;
}

/** Closed band path between lo and hi series (same timestamps assumed per index). Missing points split the band. */
export function bandPath(lo, hi, x, y) {
  const n = Math.min(lo.length, hi.length);
  let d = ''; let seg = [];
  const close = () => {
    if (seg.length > 1) {
      d += `M${seg.map((s) => `${x(s[0]).toFixed(1)} ${y(s[2]).toFixed(1)}`).join('L')}L${seg.slice().reverse().map((s) => `${x(s[0]).toFixed(1)} ${y(s[1]).toFixed(1)}`).join('L')}Z`;
    }
    seg = [];
  };
  for (let i = 0; i < n; i += 1) {
    const a = lo[i]; const b = hi[i];
    if (!a || !b || !isNum(a[1]) || !isNum(b[1])) { close(); continue; }
    seg.push([a[0], a[1], b[1]]);
  }
  close();
  return d;
}

/** Pearson correlation over index-aligned pairs where both values are valid. null when fewer than `minN` pairs or either side is constant. */
export function pearson(a, b, minN = 5) {
  let n = 0; let sa = 0; let sb = 0;
  const len = Math.min(a.length, b.length);
  for (let i = 0; i < len; i += 1) if (isNum(a[i]) && isNum(b[i])) { n += 1; sa += a[i]; sb += b[i]; }
  if (n < minN) return { r: null, n };
  const ma = sa / n; const mb = sb / n;
  let saa = 0; let sbb = 0; let sab = 0;
  for (let i = 0; i < len; i += 1) if (isNum(a[i]) && isNum(b[i])) { const da = a[i] - ma; const db = b[i] - mb; saa += da * da; sbb += db * db; sab += da * db; }
  if (saa === 0 || sbb === 0) return { r: null, n };
  return { r: Math.max(-1, Math.min(1, sab / Math.sqrt(saa * sbb))), n };
}

/** Correlation matrix of named, index-aligned columns. Returns { names, r: number|null [][], n: number [][] }. */
export function correlationMatrix(columns, minN = 5) {
  const names = Object.keys(columns);
  const r = names.map(() => names.map(() => null));
  const n = names.map(() => names.map(() => 0));
  names.forEach((a, i) => names.forEach((b, j) => {
    if (j < i) { r[i][j] = r[j][i]; n[i][j] = n[j][i]; return; }
    const res = i === j ? { r: columns[a].some(isNum) ? 1 : null, n: columns[a].filter(isNum).length } : pearson(columns[a], columns[b], minN);
    r[i][j] = res.r; n[i][j] = res.n;
  }));
  return { names, r, n };
}

/* ------------------------------------------------------------------------------------------------ colour maps (documented, CVD safe) */
// Sequential: viridis (perceptually uniform; readable by people with red-green colour blindness). Diverging: purple-orange (ColorBrewer PuOr, colour-blind safe).
export const SCALES = {
  viridis: { name: 'viridis', kind: 'sequential', stops: ['#440154', '#472d7b', '#3b528b', '#2c728e', '#21918c', '#28ae80', '#5ec962', '#addc30', '#fde725'], doc: 'viridis, perceptually uniform, colour-blind safe' },
  puor: { name: 'purple-orange', kind: 'diverging', stops: ['#b35806', '#e08214', '#fdb863', '#fee0b6', '#f7f7f7', '#d8daeb', '#b2abd2', '#8073ac', '#542788'], doc: 'ColorBrewer PuOr, colour-blind safe; centre is neutral' },
};
const hex = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
export function colorAt(scale, u) {
  const stops = scale.stops;
  const x = Math.max(0, Math.min(1, isNum(u) ? u : 0)) * (stops.length - 1);
  const i = Math.min(stops.length - 2, Math.floor(x));
  const f = x - i;
  const a = hex(stops[i]); const b = hex(stops[i + 1]);
  return `#${a.map((v, k) => Math.round(v + (b[k] - v) * f).toString(16).padStart(2, '0')).join('')}`;
}
/** Position 0..1 of `v` in the domain; for a diverging scale the centre value maps to 0.5. */
export function unit(v, domain, center = null) {
  const [lo, hi] = domain;
  if (!isNum(v) || hi === lo) return null;
  if (center == null) return (v - lo) / (hi - lo);
  return v >= center ? 0.5 + 0.5 * ((v - center) / (hi - center || 1)) : 0.5 - 0.5 * ((center - v) / (center - lo || 1));
}
/** Relative luminance based text colour for a filled cell (WCAG AA crossover ~0.18). */
export function textOn(bg) {
  const [r, g, b] = hex(bg).map((c) => { const s = c / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.18 ? '#101828' : '#ffffff';
}

/* ------------------------------------------------------------------------------------------------ export */
const q = (v) => { const s = String(v ?? ''); return /[",\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s; };
/** Long-format CSV of series within [t0, t1]: missing readings are empty cells (never 0). Includes unit and source for provenance. */
export function seriesToCsv(series, t0 = -Infinity, t1 = Infinity) {
  const rows = [['series', 'unit', 'source', 't', 'iso_time', 'value']];
  for (const s of series) {
    for (const [t, v] of s.data) {
      if (t < t0 || t > t1) continue;
      rows.push([s.label || s.id, s.unit || '', s.source || '', t, s.relative ? '' : new Date(t * 1000).toISOString(), isNum(v) ? v : '']);
    }
  }
  return rows.map((r) => r.map(q).join(',')).join('\n');
}
export function matrixToCsv(rows, cols, values, unit = '') {
  const head = ['', ...cols].map(q).join(',');
  return [head, ...rows.map((r, i) => [r, ...cols.map((c, j) => (isNum(values[i]?.[j]) ? values[i][j] : ''))].map(q).join(','))].join('\n') + (unit ? `\n# unit: ${unit}` : '');
}
/** Replaces var(--x) in serialised SVG with the computed value from `el`, so an exported image looks the same outside the page. */
export function inlineVars(svgText, el, getStyle = (e) => getComputedStyle(e)) {
  const cs = getStyle(el);
  return svgText.replace(/var\((--[\w-]+)\)/g, (_, name) => cs.getPropertyValue(name).trim() || '#888888');
}
