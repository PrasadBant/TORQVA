// UI audit crawler (Phase 8A): opens every route, every tab in it and every expandable section, measures layout and accessibility defects in the rendered
// page and takes a screenshot of each state. Review environment only; writes to TORQVA_AUDIT_OUT, which must be outside the repository.
//   TORQVA_URL=http://127.0.0.1:8032 TORQVA_AUDIT_OUT=<dir> node e2e/ui-audit.mjs [--mode=SIMULATION,PHYSICAL] [--theme=light,dark] [--size=1920x1080] [--only=live,data] [--noshots] [--tag=name]
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const UI = process.env.TORQVA_URL || 'http://127.0.0.1:8032';
const OUT = process.env.TORQVA_AUDIT_OUT;
const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
if (/:(5173|8000)\b/.test(UI)) throw new Error('refusing to run against the running application: use the isolated review stack');
if (!OUT) throw new Error('set TORQVA_AUDIT_OUT to a folder outside the repository');
fs.mkdirSync(OUT, { recursive: true });
const arg = (k, d) => (process.argv.find((a) => a.startsWith(`--${k}=`))?.split('=')[1] || d).split(',');
const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const flag = (k) => process.argv.includes(`--${k}`);
const ROUTES = ['overview', 'live', 'twin', 'workflow', 'diagnostics', 'predictions', 'tests', 'interventions', 'recovery', 'learning', 'evaluation', 'edgeai', 'scenario', 'lab', 'data',
  'device/connections', 'device/hardware', 'device/configuration/pins', 'device/configuration/calibration', 'device/configuration/motor', 'device/configuration/peripherals', 'device/diagnostics', 'firmware'];
const only = arg('only', '').filter(Boolean);
const routes = only.length ? ROUTES.filter((r) => only.some((o) => r === o || r.startsWith(`${o}/`))) : ROUTES;

/** Runs in the page. Returns a list of {kind, where, detail}. */
function inspect() {
  const out = []; const W = document.documentElement.clientWidth;
  const name = (e) => { const t = e.dataset?.testid ? `[${e.dataset.testid}]` : ''; const c = String(e.className?.baseVal ?? e.className ?? '').trim().split(/\s+/).slice(0, 2).join('.'); return `${e.tagName.toLowerCase()}${c ? '.' + c : ''}${t}`; };
  const say = (e) => (e.innerText || e.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 70);
  const vis = (e) => { const s = getComputedStyle(e); if (s.visibility === 'hidden' || s.display === 'none' || +s.opacity === 0) return false; const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1 && (e.checkVisibility ? e.checkVisibility({ contentVisibilityAuto: true, opacityProperty: true }) : true); };
  const add = (kind, e, detail) => out.push({ kind, where: e ? name(e) : '', detail: String(detail).slice(0, 200) });
  const over = Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - W;
  if (over > 1) add('page-overflow-x', null, `${over}px`);
  const cv = document.createElement('canvas'); cv.width = cv.height = 1; const cx = cv.getContext('2d', { willReadFrequently: true });
  const memo = new Map();
  const rgba = (c) => { if (memo.has(c)) return memo.get(c); cx.clearRect(0, 0, 1, 1); cx.fillStyle = '#000'; cx.fillStyle = c; cx.fillRect(0, 0, 1, 1); const d = cx.getImageData(0, 0, 1, 1).data; const v = [d[0], d[1], d[2], d[3] / 255]; memo.set(c, v); return v; };
  const mix = (a, b) => [0, 1, 2].map((i) => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
  const lum = (c) => { const f = c.slice(0, 3).map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * f[0] + 0.7152 * f[1] + 0.0722 * f[2]; };
  const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const bgOf = (e) => { const st = []; for (let n = e; n; n = n.parentElement) { const s = getComputedStyle(n); if (s.backgroundImage !== 'none' && /gradient|url/.test(s.backgroundImage)) return null; const c = rgba(s.backgroundColor); if (c[3] > 0) { st.push(c); if (c[3] > 0.99) break; } } let b = [255, 255, 255, 1]; for (const c of st.reverse()) b = mix(c, b); return b; };
  const seen = new Set(); const once = (k) => (seen.has(k) ? false : (seen.add(k), true));
  for (const e of document.querySelectorAll('body *')) {
    if (e.closest('.monaco-editor, script, style, canvas') || !vis(e)) continue;
    const s = getComputedStyle(e); const own = [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    const r = e.getBoundingClientRect(); const svg = !!e.closest('svg');
    if (own) {
      const t = say(e);
      if (/\bNaN\b|\bundefined\b|\[object |\bInfinity\b|Invalid Date|^null$/.test(t) && !e.closest('pre, code')) add('junk-text', e, t);
      const px = parseFloat(s.fontSize); if (px < 11 && !svg && !e.closest('.tq-sr') && once(`s${name(e)}`)) add('tiny-text', e, `${px}px "${t}"`);
      if (!e.closest('.tq-sr, [disabled], [aria-disabled="true"], [inert]')) {
        const bg = bgOf(e); const fg = rgba(svg ? s.fill : s.color);
        if (bg && fg[3] > 0) { let op = 1; for (let n = e; n; n = n.parentElement) op *= +getComputedStyle(n).opacity; const f = mix([fg[0], fg[1], fg[2], fg[3] * op], bg); const q = ratio(f, bg); const big = px >= 24 || (px >= 18.66 && +s.fontWeight >= 700); if (q < (big ? 3 : 4.5) - 0.02 && once(`c${name(e)}${q.toFixed(1)}`)) add('contrast', e, `${q.toFixed(2)}:1 ${px}px "${t}"`); }
      }
      if (!svg && (s.overflowX === 'hidden' || s.overflowX === 'clip') && e.scrollWidth > e.clientWidth + 1 && !e.closest('.tq-sr')) { const full = e.title || e.closest('[title]')?.title || e.getAttribute('aria-label'); add(full ? 'ellipsis-with-title' : 'clipped-text', e, `${e.scrollWidth}>${e.clientWidth} "${t}"`); }
      if (!svg && (s.overflowY === 'hidden') && e.scrollHeight > e.clientHeight + 3 && !e.closest('.tq-sr') && s.webkitLineClamp === 'none') add('clipped-height', e, `${e.scrollHeight}>${e.clientHeight} "${t}"`);
    }
    if (r.right > W + 1 && r.left < W && !e.closest('[style*="overflow"], .tq-sr') && s.position !== 'fixed') { let p = e.parentElement, sc = false; for (; p; p = p.parentElement) { const o = getComputedStyle(p).overflowX; if (o !== 'visible') { sc = true; break; } } if (!sc && once(`o${name(e)}`)) add('beyond-right-edge', e, `${Math.round(r.right - W)}px "${say(e)}"`); }
    if (!svg && e.parentElement && own) { const p = e.parentElement.getBoundingClientRect(); const po = getComputedStyle(e.parentElement); if (po.overflowX === 'visible' && r.width > p.width + 2 && p.width > 20 && s.position === 'static' && s.display !== 'inline' && once(`w${name(e)}`)) add('wider-than-parent', e, `${Math.round(r.width)}>${Math.round(p.width)} "${say(e)}"`); }
  }
  const ctl = [...document.querySelectorAll('button, a[href], input, select, textarea, [role="button"], [role="tab"], [role="slider"], [role="switch"]')].filter((e) => vis(e) && !e.closest('.monaco-editor, [inert]') && e.type !== 'hidden');
  const label = (e) => (e.getAttribute('aria-label') || (e.getAttribute('aria-labelledby') || '').split(' ').map((i) => document.getElementById(i)?.textContent || '').join('') || [...(e.labels || [])].map((l) => l.textContent).join('') || (/^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName) ? '' : e.textContent) || e.title || '').trim();
  for (const e of ctl) {
    if (e.getAttribute('aria-hidden') === 'true') continue;
    if (!label(e)) add('unnamed-control', e, e.outerHTML.slice(0, 120));
    const r = e.getBoundingClientRect(); if ((r.width < 24 || r.height < 24) && !/^(checkbox|radio|range|file)$/.test(e.type) && e.tagName !== 'A' && getComputedStyle(e).display !== 'inline' && once(`t${name(e)}`)) add('small-target', e, `${Math.round(r.width)}x${Math.round(r.height)} "${label(e).slice(0, 40)}"`);
  }
  const rs = ctl.filter((e) => !e.closest('svg')).map((e) => [e, e.getBoundingClientRect()]);
  for (let i = 0; i < rs.length; i++) for (let j = i + 1; j < rs.length && j < i + 25; j++) { const [a, p] = rs[i], [b, q] = rs[j]; if (a.contains(b) || b.contains(a)) continue; const w = Math.min(p.right, q.right) - Math.max(p.left, q.left), h = Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top); if (w > 3 && h > 3 && a.closest('.tq-main') && b.closest('.tq-main')) add('overlap', a, `${Math.round(w)}x${Math.round(h)} "${label(a).slice(0, 30)}" with ${name(b)} "${label(b).slice(0, 30)}"`); }
  const ids = {}; for (const e of document.querySelectorAll('[id]')) ids[e.id] = (ids[e.id] || 0) + 1; for (const [k, n] of Object.entries(ids)) if (n > 1) add('duplicate-id', null, `${k} x${n}`);
  for (const i of document.images) if (i.complete && !i.naturalWidth) add('broken-image', i, i.src);
  for (const e of document.querySelectorAll('.tq-main [aria-busy="true"], .tq-main .tq-spin')) if (vis(e)) add('still-loading', e, say(e.parentElement));
  for (const e of document.querySelectorAll('.tq-main table')) if (vis(e) && !e.querySelector('th')) add('table-without-header', e, say(e));
  return out;
}

const browser = await chromium.launch({ executablePath: CHROME, headless: true });
const all = []; const jobs = [];
for (const mode of arg('mode', 'SIMULATION,PHYSICAL')) for (const theme of arg('theme', 'light')) for (const size of arg('size', '1920x1080')) jobs.push({ mode, theme, size });
async function run({ mode, theme, size }, list) {
  const [width, height] = size.split('x').map(Number);
  const ctx = await browser.newContext({ viewport: { width, height }, reducedMotion: 'reduce' });
  const page = await ctx.newPage(); let bag = [];
  page.on('pageerror', (e) => bag.push({ kind: 'page-error', where: '', detail: e.message.slice(0, 300) }));
  page.on('console', (m) => { if (['error', 'warning'].includes(m.type()) && !/Download the React DevTools|GPU stall|GL Driver/.test(m.text())) bag.push({ kind: `console-${m.type()}`, where: '', detail: m.text().slice(0, 260) }); });
  page.on('response', (r) => { if (r.status() >= 400) bag.push({ kind: `http-${r.status()}`, where: '', detail: r.url().replace(/^https?:\/\/[^/]+/, '').slice(0, 140) }); });
  await page.addInitScript(({ mode, theme, token }) => { localStorage.setItem('torqva.mode', mode); localStorage.setItem('torqva.theme', theme); localStorage.setItem('torqva.navgroups', '[]'); sessionStorage.setItem('torqva.token', token); }, { mode, theme, token: TOKEN });

  const tag = `${arg('tag', mode.slice(0, 4).toLowerCase())[0]}-${theme}-${width}`;
  const settle = async () => { await page.waitForTimeout(700); for (let i = 0; i < 16; i++) { if (!(await page.evaluate(() => [...document.querySelectorAll('.tq-main .tq-spin')].some((e) => e.getClientRects().length)))) break; await page.waitForTimeout(400); } await page.waitForTimeout(250); };
  const record = async (state) => {
    const found = await page.evaluate(inspect); const rows = [...bag, ...found]; bag = [];
    const file = `${tag}-${state.replace(/[^\w]+/g, '_')}.png`;
    if (!flag('noshots')) await page.screenshot({ path: path.join(OUT, file), fullPage: true });
    all.push({ mode, theme, size, state, file, height: await page.evaluate(() => document.documentElement.scrollHeight), rows });
  };
  await page.goto(`${UI}/`); await page.waitForSelector('.tq-main', { timeout: 30000 });
  for (const r of list) {
    try {
      await page.evaluate((h) => { location.hash = h; }, `#/${r}`); await settle(); await record(r);
      const tabs = r.startsWith('device/') ? [] : await page.locator('.tq-main [role="tablist"]:visible').first().locator('[role="tab"]').allInnerTexts().catch(() => []);
      for (const t of tabs.slice(1)) { await page.locator('.tq-main [role="tablist"]:visible').first().locator('[role="tab"]').filter({ hasText: t.trim() }).first().click({ timeout: 4000 }); await settle(); await record(`${r}~${t.trim()}`); }
      const n = await page.evaluate(() => { let k = 0; for (let p = 0; p < 3; p++) for (const d of document.querySelectorAll('.tq-main details:not([open])')) { d.open = true; k++; } return k; });
      if (n) { await settle(); await record(`${r}+open`); }
    } catch (e) { all.push({ mode, theme, size, state: r, rows: [{ kind: 'audit-failed', where: '', detail: e.message.slice(0, 200) }] }); }
  }
  await ctx.close();
}
const heavy = (r) => r === 'twin' || r.includes('pins');            // the two WebGL pages stay on one lane, so two contexts never compete for the GPU
for (const j of jobs) { const rest = routes.filter((r) => !heavy(r)); const mid = Math.ceil(rest.length / 2); await Promise.all([run(j, rest.slice(0, mid)), run(j, [...rest.slice(mid), ...routes.filter(heavy)])]); }
await browser.close();
fs.writeFileSync(path.join(OUT, `audit-${process.env.TORQVA_AUDIT_NAME || 'run'}.json`), JSON.stringify(all, null, 1));
const by = {}; for (const a of all) for (const r of a.rows) { const k = `${r.kind}|${r.where}|${r.detail.replace(/[\d.,]+/g, '#').slice(0, 60)}`; (by[k] ||= { r, at: new Set() }).at.add(a.state); }
const kinds = {}; for (const v of Object.values(by)) (kinds[v.r.kind] ||= []).push(v);
console.log(`${all.length} states`); for (const [k, v] of Object.entries(kinds).sort()) { console.log(`\n## ${k}: ${v.length}`); for (const x of v.sort((a, b) => b.at.size - a.at.size).slice(0, 40)) console.log(`  ${x.r.where} ${x.r.detail} @ ${[...x.at].slice(0, 4).join(', ')}${x.at.size > 4 ? ` +${x.at.size - 4}` : ''}`); }
