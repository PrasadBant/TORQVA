// Performance profile of the eight diagnostic pages: current numbers only (there is no reliable earlier baseline, so no before/after and no percentages).
//   node e2e/dv2-perf.mjs     (frontend/, review backend :8012 and Vite :5181 running; Vite serves the DEVELOPMENT build of React, so absolute render times are
//   higher than a production build and are useful for comparing pages with each other, not as a production figure)
// Measured: React commits and their render time (via the DevTools commit hook, which also turns on React's own timing), time from a sidebar click until the new
// page heading is on screen, API requests per page (and identical GETs repeated within 1 s), WebSocket opens and closes, long tasks (>50 ms), and the JS heap
// after repeated page cycles with a forced collection (a leak shows as a heap that keeps growing).
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { API, CHROME, OUT, UI } from './dv2-lib.mjs';

const ROUTES = [['workflow', 'Diagnostic Summary'], ['diagnostics', 'Anomaly Detection'], ['predictions', 'Failure Prediction'], ['tests', 'Root Cause Analysis'], ['interventions', 'Action Recommendations'], ['recovery', 'Recovery Verification'], ['learning', 'Continuous Intelligence'], ['evaluation', 'Performance Evaluation']];
const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--enable-precise-memory-info', '--js-flags=--expose-gc'] });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await ctx.newPage();
const reqs = []; const wsEvents = []; const errors = []; let t0 = Date.now();
page.on('pageerror', (e) => errors.push(e.message));
page.on('request', (r) => { if (r.url().includes('/api/')) reqs.push({ t: Date.now() - t0, m: r.method(), u: r.url().replace(/^https?:\/\/[^/]+/, '').replace(/[?&]t=\d+/, '') }); });
// The query string of a socket URL (the dev server's own token) is never recorded.
page.on('websocket', (ws) => { wsEvents.push({ t: Date.now() - t0, e: 'open', u: ws.url().replace(/^wss?:\/\/[^/]+/, '').split('?')[0] }); ws.on('close', () => wsEvents.push({ t: Date.now() - t0, e: 'close' })); });
await page.route('**/api/**', (route) => { const r = route.request(); if (r.method() === 'GET' || r.method() === 'HEAD' || /\/prediction\/what-if/.test(r.url())) return route.continue(); return route.abort(); });   // read-only
await page.addInitScript(() => {
  localStorage.setItem('torqva.mode', 'SIMULATION'); localStorage.setItem('torqva.theme', 'light'); localStorage.setItem('torqva.navgroups', '[]');
  const stats = { commits: 0, ms: 0, long: 0, longMs: 0 };
  window.__perf = stats;
  window.__REACT_DEVTOOLS_GLOBAL_HOOK__ = {
    supportsFiber: true, renderers: new Map(), isDisabled: false,
    inject(r) { const id = this.renderers.size + 1; this.renderers.set(id, r); return id; },
    onCommitFiberRoot(id, root) { stats.commits++; const d = root?.current?.actualDuration; if (typeof d === 'number') stats.ms += d; },
    onCommitFiberUnmount() {}, onPostCommitFiberRoot() {}, checkDCE() {}, onScheduleFiberRoot() {},
  };
  try { new PerformanceObserver((l) => { for (const e of l.getEntries()) { stats.long++; stats.longMs += e.duration; } }).observe({ entryTypes: ['longtask'] }); } catch { /* not supported */ }
});
const snap = () => page.evaluate(() => ({ ...window.__perf }));
const reset = () => page.evaluate(() => { Object.assign(window.__perf, { commits: 0, ms: 0, long: 0, longMs: 0 }); });
const dupes = (list) => { const m = new Map(); let d = 0; for (const r of list.filter((x) => x.m === 'GET')) { const k = r.u; const prev = m.get(k); if (prev !== undefined && r.t - prev < 1000) d++; m.set(k, r.t); } return d; };
const group = (list) => { const g = {}; for (const r of list) { const k = `${r.m} ${r.u.split('?')[0].replace('/api/torqva', '')}`; g[k] = (g[k] || 0) + 1; } return Object.fromEntries(Object.entries(g).sort((a, b) => b[1] - a[1]).slice(0, 6)); };

const results = []; const IDLE_MS = 10000; const NAV_WINDOW_MS = 3000;
await page.goto(`${UI}/#/workflow`); await page.waitForTimeout(4000);
// 1. Sidebar navigation: click each page and time until the page heading shows; then 10 s of idle.
for (const [route, label] of ROUTES) {
  const link = page.locator('nav button.tq-nav', { hasText: label }).first();
  await reset(); const i0 = reqs.length; const w0 = wsEvents.length; t0 = Date.now(); const clickAt = Date.now();
  await link.click();
  await page.waitForFunction((r) => location.hash === `#/${r}`, route, { timeout: 8000 });
  await page.waitForSelector('h1', { timeout: 8000 });
  const toHeading = Date.now() - clickAt;
  // 'networkidle' returns at once on a hash navigation, so the page is judged populated when its main area holds real content (more than 400 characters of text).
  await page.waitForFunction(() => (document.querySelector('main')?.innerText || '').length > 400, null, { timeout: 15000 }).catch(() => {});
  const settleMs = Date.now() - clickAt;
  await page.waitForTimeout(Math.max(0, NAV_WINDOW_MS - (Date.now() - clickAt)));              // a fixed window after the click, so request counts are comparable between pages
  const afterNav = await snap();
  await reset(); const idleStart = reqs.length;
  await page.waitForTimeout(IDLE_MS);
  const idle = await snap(); const idleReqs = reqs.slice(idleStart);
  const navReqs = reqs.slice(i0, idleStart);
  const row = {
    route, clickToHeadingMs: toHeading, clickToPopulatedContentMs: settleMs, navWindowMs: NAV_WINDOW_MS,
    navCommits: afterNav.commits, navRenderMs: Math.round(afterNav.ms), navLongTasks: afterNav.long, navLongTaskMs: Math.round(afterNav.longMs),
    navRequests: navReqs.length, navDuplicateGets: dupes(navReqs), topRequests: group(navReqs),
    idleCommitsPer10s: idle.commits, idleRenderMsPer10s: Math.round(idle.ms), idleRequestsPer10s: idleReqs.length, idleLongTasks: idle.long, idleTopRequests: group(idleReqs),
    wsEventsDuringPage: wsEvents.slice(w0).length,
  };
  results.push(row);
  console.log(`${route.padEnd(13)} click->h1 ${String(toHeading).padStart(4)} ms | populated ${String(settleMs).padStart(5)} ms | nav commits ${String(row.navCommits).padStart(3)} (${row.navRenderMs} ms) long ${row.navLongTasks} | nav req ${String(row.navRequests).padStart(3)} dup ${row.navDuplicateGets} | idle/10s: commits ${row.idleCommitsPer10s} (${row.idleRenderMsPer10s} ms) req ${row.idleRequestsPer10s} long ${row.idleLongTasks}`);
}
// 2. Heap after repeated cycles (forced GC each time). The first cycle warms caches, so growth is judged from cycle 2 on.
const heap = [];
const gcHeap = async () => { await page.evaluate(() => window.gc && window.gc()); await page.waitForTimeout(300); return page.evaluate(() => Math.round(performance.memory.usedJSHeapSize / 1048576 * 10) / 10); };
for (let cycle = 1; cycle <= 4; cycle++) {
  for (const [route] of ROUTES) { await page.goto(`${UI}/#/${route}`); await page.waitForTimeout(1200); }
  heap.push({ cycle, heapMB: await gcHeap() });
  console.log(`heap after cycle ${cycle}: ${heap[heap.length - 1].heapMB} MB`);
}
const wsOpen = wsEvents.filter((e) => e.e === 'open').length; const wsClose = wsEvents.filter((e) => e.e === 'close').length;
await browser.close();
const out = { at: new Date().toISOString(), build: 'Vite DEVELOPMENT build of React (absolute render times are inflated versus production)', baseline: 'none: no reliable earlier measurement exists, so no before/after and no percentages', idleWindowMs: IDLE_MS, routes: results, heapAfterForcedGc: heap, webSocket: { opened: wsOpen, closed: wsClose, openAtEnd: wsOpen - wsClose, sockets: wsEvents.filter((e) => e.e === 'open').map((e) => e.u) }, pageErrors: errors };
fs.writeFileSync(path.join(OUT, 'perf-profile.json'), JSON.stringify(out, null, 1));
console.log(`\nwebsocket opened ${wsOpen} (${wsEvents.filter((e) => e.e === 'open').map((e) => e.u).join(', ')}), closed ${wsClose}; page errors ${errors.length} -> perf-profile.json`);
