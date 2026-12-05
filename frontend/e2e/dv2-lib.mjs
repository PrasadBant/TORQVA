// Shared helpers for the Diagnostic Intelligence V2 browser scenarios (dv2-scenarios.mjs). Review environment only: backend :8012, Vite :5181.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

export const UI = process.env.TORQVA_URL || 'http://127.0.0.1:5181';
export const API = process.env.TORQVA_API || 'http://127.0.0.1:8012/api/torqva';
export const TOKEN = process.env.TORQVA_DEV_TOKEN || 'torqva-local-dev-token';
export const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
export const OUT = path.resolve('..', 'docs', 'reports', 'diagnostic-intelligence-v2', 'e2e');
fs.mkdirSync(OUT, { recursive: true });

if (!/127\.0\.0\.1:80(1\d|[2-9]\d)|localhost:80(1\d|[2-9]\d)/.test(API) || /:8000\b/.test(API)) throw new Error(`refusing to run against ${API}: the scenarios run only on an isolated review backend (not :8000)`);

export async function call(method, p, body) {
  const r = await fetch(`${API}${p}`, { method, headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
  let j = null; try { j = await r.json(); } catch { /* no body */ }
  return { status: r.status, body: j };
}
export const simStart = (o = {}) => call('POST', '/simulation/start', { severity: 0.8, setpoint_rpm: 1480, seed: 7, inject_after_s: 5, ...o });
export const simStep = (s) => call('POST', '/simulation/step', { seconds: s });

export class Run {
  constructor(name) { this.name = name; this.results = []; this.errors = []; this.nonGet = []; this.consoleErrors = []; }
  check(id, ok, evidence = '') { this.results.push({ id, ok: !!ok, evidence: String(evidence).slice(0, 400) }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${id}${evidence ? '  | ' + String(evidence).slice(0, 160) : ''}`); return !!ok; }
  save() {
    const f = path.join(OUT, `${this.name}.json`);
    fs.writeFileSync(f, JSON.stringify({ name: this.name, at: new Date().toISOString(), ui: UI, api: API, passed: this.results.filter((r) => r.ok).length, failed: this.results.filter((r) => !r.ok).length, results: this.results, consoleErrors: this.consoleErrors, nonGetRequests: this.nonGet }, null, 1));
    return f;
  }
}

/** A page whose non-GET requests are recorded. `allow` decides which writes are passed through (the review backend is isolated and software-only). */
export async function openPage(browser, run, { mode = 'SIMULATION', theme = 'light', size = [1440, 900], allow = () => false, storage = {} } = {}) {
  const ctx = await browser.newContext({ viewport: { width: size[0], height: size[1] } });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => run.consoleErrors.push({ page: e.message }));
  page.on('console', (m) => { if (m.type() === 'error') run.consoleErrors.push({ console: m.text().slice(0, 240) }); });
  await page.route('**/api/**', async (route) => {
    const r = route.request();
    if (r.method() === 'GET' || r.method() === 'HEAD') return route.continue();
    run.nonGet.push({ method: r.method(), url: r.url().replace(/^https?:\/\/[^/]+/, ''), body: (r.postData() || '').slice(0, 200) });
    return (allow(r) || /\/prediction\/what-if/.test(r.url())) ? route.continue() : route.abort();    // what-if is a read-only preview (it computes and writes nothing)
  });
  await page.addInitScript(({ mode, theme, storage }) => {
    localStorage.setItem('torqva.mode', mode); localStorage.setItem('torqva.theme', theme); localStorage.setItem('torqva.navgroups', '[]');
    for (const [k, v] of Object.entries(storage)) sessionStorage.setItem(k, v);
  }, { mode, theme, storage });
  return { ctx, page };
}
export const launch = () => chromium.launch({ executablePath: CHROME, headless: true });
export const text = (page, sel) => page.locator(sel).first().innerText({ timeout: 8000 }).catch(() => null);
export const shot = (page, name, theme = '') => page.screenshot({ path: path.join(OUT, `${name}${theme ? '-' + theme : ''}.png`), fullPage: true });
export const overflowX = (page) => page.evaluate(() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth);
