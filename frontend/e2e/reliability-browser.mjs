// Browser endurance and fault run against a PRODUCTION build served with its own isolated, software-only backend. Starts and stops both itself.
//   node e2e/reliability-browser.mjs <dist dir> <out.json> [duration_s=180]
//   ATTACH_PORT=8042 uses the backend (and the running workload) of scripts/testing/reliability/endurance.py; the restart phase is then left out.
// UI on :5251 (static files + a proxy that keeps the Host header, so the WebSocket origin check passes), backend on :8052 (scripts/testing/reliability/
// isolated_backend.py, throw-away storage under the system temp directory, writes to real data refused). Nothing here touches a serial port or a motor.
// Phases: warm-up (every page, both modes), endurance rounds (in-app navigation only, so the heap is comparable), reload + second tab, backend killed and
// restarted, slow / 500 / invalid-JSON / refused reads. The page under test must send no POST by itself; errors during injected faults are listed apart.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { ATTACHED, CHROME, TOKEN, UI, call, sleep, sockets, startBackend, startUi, stateDirs, stopBackend, violations } from './reliability-lib.mjs';

const [distArg, outArg, durationArg] = process.argv.slice(2);
if (!distArg || !outArg) { console.error('usage: node e2e/reliability-browser.mjs <dist dir> <out.json> [duration_s]'); process.exit(2); }
const DIST = path.resolve(distArg), OUT = path.resolve(outArg), DURATION = Number(durationArg || 180);
const PAGES = ['overview', 'live', 'twin', 'diagnostics', 'predictions', 'tests', 'interventions', 'workflow', 'recovery', 'learning', 'evaluation', 'edgeai', 'scenario', 'lab', 'device/connections', 'device/hardware', 'device/configuration/pins', 'device/diagnostics', 'firmware'];

const liveSimulation = async () => ({ start: await call('POST', '/simulation/start', { severity: 0.6, setpoint_rpm: 1480, seed: 7 }), run: await call('POST', '/simulation/clock', { action: 'run', rate: 1 }) });

// ------------------------------------------------------------------ the browser
const R = { at: new Date().toISOString(), dist: DIST, duration_s: DURATION, chrome: null, rounds: [], phases: {}, errors: [], expectedErrors: [], pagePosts: [], duplicateGets: {}, checks: [] };
const check = (name, ok, detail = '') => { R.checks.push({ name, ok: !!ok, detail: String(detail) }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` | ${detail}` : ''}`); };
let faulting = null;                                                        // name of the injected fault now running, else null
const report = (kind, text) => (faulting ? R.expectedErrors : R.errors).push({ kind, text: String(text).slice(0, 300), during: faulting || phase });
let phase = 'start';

function watch(page) {
  const open = new Map();
  page.on('pageerror', (e) => report('pageerror', e.stack || e.message));
  page.on('console', (m) => { if (m.type() === 'error') report('console', `${m.text()} ${m.location()?.url || ''}`); });
  page.on('request', (q) => {
    if (!q.url().includes('/api/')) return;
    const u = q.url().replace(UI, '');
    if (q.method() !== 'GET') { R.pagePosts.push({ method: q.method(), url: u, phase }); return; }
    const n = (open.get(u) || 0) + 1; open.set(u, n);
    if (n > 1 && !faulting) R.duplicateGets[u] = (R.duplicateGets[u] || 0) + 1;
  });
  const done = (q) => { const u = q.url().replace(UI, ''); if (open.has(u)) open.set(u, open.get(u) - 1); };
  page.on('requestfinished', done);
  page.on('requestfailed', (q) => { done(q); const why = q.failure()?.errorText || ''; if (!/ERR_ABORTED/.test(why)) report('requestfailed', `${why} ${q.url().replace(UI, '')}`); });
  page.on('response', (r) => { if (r.url().includes('/api/') && r.status() >= 400) report('http', `${r.status()} ${r.url().replace(UI, '')}`); });
}
async function newTab(ctx) {
  const page = await ctx.newPage(); watch(page);
  await page.goto(`${UI}/#/overview`);
  await page.waitForSelector('[data-testid="mode-switch"]', { timeout: 30000 });
  return page;
}
const setMode = (page, mode) => page.locator('[data-testid="mode-switch"] button').nth(mode === 'PHYSICAL' ? 0 : 1).click();
const goTo = async (page, p) => { await page.evaluate((h) => { window.location.hash = h; }, `#/${p}`); await sleep(350); };
async function round(page) {
  for (const mode of ['SIMULATION', 'PHYSICAL']) {
    await goTo(page, 'overview'); await setMode(page, mode);
    for (const p of PAGES) await goTo(page, p);
  }
  await setMode(page, 'SIMULATION'); await goTo(page, 'overview');
}
async function sample(page, cdp) {
  await sleep(1500);
  await cdp.send('HeapProfiler.collectGarbage'); await cdp.send('HeapProfiler.collectGarbage');
  const m = Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map((x) => [x.name, x.value]));
  return { at_s: +((Date.now() - t0) / 1000).toFixed(1), heapMB: +(m.JSHeapUsedSize / 1048576).toFixed(2), nodes: m.Nodes, listeners: m.JSEventListeners, documents: m.Documents, canvases: await page.evaluate(() => document.querySelectorAll('canvas').length) };
}
// Least-squares growth per round: a cache that fills once flattens out, a leak keeps the same slope in both halves.
const slope = (ys) => { const n = ys.length; if (n < 2) return null; const mx = (n - 1) / 2, my = ys.reduce((a, b) => a + b, 0) / n; let a = 0, b = 0; ys.forEach((y, i) => { a += (i - mx) * (y - my); b += (i - mx) ** 2; }); return +(a / b).toFixed(3); };
const uiText = (page) => page.evaluate(() => document.body.innerText);
const until = async (fn, ms) => { const end = Date.now() + ms; for (;;) { if (await fn().catch(() => false)) return true; if (Date.now() > end) return false; await sleep(500); } };

let browser, ui, t0 = Date.now(), failed = null;
try {
  ui = await startUi(DIST);
  await startBackend();
  R.attachedTo = ATTACHED || null;
  if (!ATTACHED) R.phases.simulation = await liveSimulation();
  browser = await chromium.launch({ executablePath: CHROME, headless: true });
  R.chrome = browser.version();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript((tok) => {
    sessionStorage.setItem('torqva.token', tok);
    window.addEventListener('unhandledrejection', (e) => console.error(`unhandledrejection: ${e.reason?.stack || e.reason}`));
  }, TOKEN);
  const page = await newTab(ctx);
  const cdp = await ctx.newCDPSession(page); await cdp.send('Performance.enable');
  t0 = Date.now();

  phase = 'warm-up';
  await round(page); await round(page);
  R.phases.afterWarmUp = await sample(page, cdp);

  phase = 'endurance';
  const sizes = [[1440, 900], [1100, 800], [800, 900], [1920, 1080]];
  for (let i = 0; i < 4 || (Date.now() - t0) / 1000 < DURATION * 0.7; i++) {
    const [width, height] = sizes[i % sizes.length];
    await page.setViewportSize({ width, height });
    await page.locator('button[aria-label="Toggle theme"]').click();
    await round(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    const s = await sample(page, cdp); R.rounds.push(s);
    console.log(`round ${i + 1}: heap ${s.heapMB} MB, nodes ${s.nodes}, listeners ${s.listeners}`);
  }
  const half = Math.floor(R.rounds.length / 2);
  R.growthPerRound = Object.fromEntries(['heapMB', 'nodes', 'listeners', 'documents'].map((k) => [k, { all: slope(R.rounds.map((r) => r[k])), secondHalf: slope(R.rounds.slice(half).map((r) => r[k])), first: R.rounds[0]?.[k], last: R.rounds.at(-1)?.[k] }]));

  phase = 'reload-and-second-tab';
  await page.reload(); await page.waitForSelector('[data-testid="mode-switch"]');
  const second = await newTab(ctx);
  for (const p of ['live', 'twin', 'device/configuration/pins', 'overview']) { await goTo(second, p); await goTo(page, p); }
  check('a reload and a second tab both work', (await second.locator('[data-testid="mode-switch"]').count()) === 1);
  await second.close();

  if (!ATTACHED) {
  phase = 'backend-restart';
  await setMode(page, 'PHYSICAL'); await goTo(page, 'overview'); await sleep(3000);
  const postsBefore = R.pagePosts.length;
  faulting = 'backend-down';
  check('the page does not report a lost backend while it is up', !/backend unreachable/i.test(await uiText(page)));
  const t1 = Date.now();
  await stopBackend(); for (const s of sockets) s.destroy();
  check('a killed backend is reported on the page (time from the kill)', await until(async () => /backend unreachable/i.test(await uiText(page)), 20000), `${Date.now() - t1} ms`);
  await sleep(8000);
  const t2 = Date.now();
  await startBackend(); await liveSimulation();
  check('the page recovers on its own after the restart (time from the start of the new process)', await until(async () => !/backend unreachable/i.test(await uiText(page)), 45000), `${Date.now() - t2} ms`);
  await sleep(5000);
  faulting = null;
  check('nothing was sent by the page during or after the restart', R.pagePosts.length === postsBefore, JSON.stringify(R.pagePosts.slice(postsBefore)));
  }

  phase = 'faults';
  await setMode(page, 'SIMULATION'); await goTo(page, 'overview');
  const faults = {
    http500: (route) => route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"injected"}' }),
    invalidJson: (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '{"truncated":' }),
    slow3s: async (route) => { await sleep(3000); await route.continue().catch(() => {}); },
    refused: (route) => route.abort('connectionrefused'),
  };
  for (const [name, handler] of Object.entries(faults)) {
    faulting = name;
    const match = (url) => url.pathname.startsWith('/api/torqva/') && !url.pathname.endsWith('/me');
    await ctx.route(match, (route) => (route.request().method() === 'GET' ? handler(route) : route.continue()));
    for (const p of ['overview', 'live', 'diagnostics', 'device/connections', 'device/configuration/pins']) { await goTo(page, p); await sleep(1500); }
    await ctx.unrouteAll({ behavior: 'ignoreErrors' });
    await sleep(4000); faulting = null;
    await goTo(page, 'overview');
    const ok = await until(async () => { const t = await uiText(page); return (await page.locator('[data-testid="mode-switch"]').count()) === 1 && !/backend unreachable|did not answer/i.test(t); }, 20000);
    check(`the app is usable again after ${name} reads`, ok);
  }
  phase = 'end';
  check('no uncaught exception or unhandled rejection', !R.errors.concat(R.expectedErrors).some((e) => e.kind === 'pageerror' || /unhandledrejection/.test(e.text)), R.errors.concat(R.expectedErrors).filter((e) => e.kind === 'pageerror' || /unhandledrejection/.test(e.text)).slice(0, 3).map((e) => `${e.during}: ${e.text}`).join(' || '));
  check('the page sent no command or other write by itself', R.pagePosts.filter((p) => !/\/(analy[sz]e|refresh|what-if|models\/warm)/.test(p.url)).length === 0, `${R.pagePosts.length} non-GET: ${[...new Set(R.pagePosts.map((p) => p.url))].join(', ')}`);
} catch (e) {
  failed = e.stack || e.message; console.error(failed);
} finally {
  R.ran_s = +((Date.now() - t0) / 1000).toFixed(1); R.failed = failed;
  await browser?.close().catch(() => {});
  await stopBackend();
  ui?.close();
  R.violations = violations();
  check('no write to real data and no serial port was attempted', R.violations.length === 0, R.violations.join(' ').slice(0, 200));
  R.stateDirs = stateDirs;
  fs.mkdirSync(path.dirname(OUT), { recursive: true });
  fs.writeFileSync(OUT, JSON.stringify(R, null, 1));
  console.log(`rounds ${R.rounds.length}, ran ${R.ran_s} s, unexpected errors ${R.errors.length}, checks failed ${R.checks.filter((c) => !c.ok).length} -> ${OUT}`);
  process.exit(failed ? 1 : 0);
}
