// Numbers and times of the Data Engineering page. A missing value is a dash, never zero.
const known = (v) => v !== null && v !== undefined && Number.isFinite(Number(v));
export const int = (v) => (known(v) ? Math.round(Number(v)).toLocaleString('en-US') : '—');
export const secs = (v) => (!known(v) ? '—' : v < 10 ? `${Number(v).toFixed(1)} s` : v < 120 ? `${Math.round(v)} s` : `${Math.round(v / 60)} min`);
export function bytes(v) {
  if (!known(v)) return '—';
  const u = ['B', 'KB', 'MB', 'GB']; let n = Number(v); let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i += 1; }
  return `${i === 0 || n >= 100 ? Math.round(n) : n.toFixed(1)} ${u[i]}`;
}
export function ago(unix, now = Date.now()) {
  if (!known(unix)) return '—';
  const s = Math.max(0, now / 1000 - unix);
  return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)} min ago` : s < 86400 ? `${Math.floor(s / 3600)} h ago` : new Date(unix * 1000).toLocaleString();
}
export const RUN_TONE = { SUCCEEDED: 'ok', RUNNING: 'info', PARTIAL: 'warn', INTERRUPTED: 'warn', CANCELLED: 'off', FAILED: 'stop' };
export const QUALITY_TONE = { PASS: 'ok', WARN: 'warn', FAIL: 'stop' };
export const cell = (v) => (v === null || v === undefined ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v));
const quote = (s) => (/[",\r\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s);
// A text that starts like a formula is written with an apostrophe, so a spreadsheet shows it and does not run it. Numbers stay numbers.
const safe = (v) => { const s = cell(v); return typeof v === 'string' && /^[=+\-@\t\r]/.test(s) ? `'${s}` : s; };
export const toCsv = (columns, rows) => [columns.map((c) => quote(c.name)), ...rows.map((r) => r.map((v) => quote(safe(v))))].map((r) => r.join(',')).join('\r\n');
