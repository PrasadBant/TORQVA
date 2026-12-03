// Digital Twin performance probe (software-only; run it against the ISOLATED stack, never the user's :5173 session).
//   TORQVA_URL=http://localhost:5180/ PROBE_LABEL=before node e2e/twin-perf-probe.mjs
// Starts a simulation run (so the shaft animates), opens the twin and records, for the dark and light themes: scene start-up marks, draw calls, triangles,
// geometries, textures, requestAnimationFrame frame times (mean FPS, p50/p95/p99) over PROBE_SECONDS, JS heap and CPU time (CDP Performance metrics), the
// GL renderer string (so the GPU used is stated, not assumed) and a screenshot. Output: docs/reports/digital_twin/<label>/perf.json + PNGs.
import { chromium } from 'playwright-core';
import fs from 'fs';
const URL = process.env.TORQVA_URL || 'http://localhost:5180/';
const LABEL = process.env.PROBE_LABEL || 'run';
const SECONDS = Number(process.env.PROBE_SECONDS || 10);
const OUT = `../docs/reports/digital_twin/${LABEL}`; fs.mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true,
  args: ['--force_high_performance_gpu', '--enable-precise-memory-info', '--ignore-gpu-blocklist'] });
const result = { label: LABEL, at: new Date().toISOString(), seconds: SECONDS, themes: {} };
for (const theme of ['dark', 'light']) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.addInitScript((t) => { try { localStorage.removeItem('torqva.mode'); localStorage.setItem('torqva.theme', t); } catch { /* none */ } }, theme);
  const errors = []; page.on('pageerror', (e) => errors.push(e.message)); page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  const cdp = await page.context().newCDPSession(page); await cdp.send('Performance.enable');
  const nav = async (label) => { await page.click(`nav button.tq-nav:has-text("${label}")`); await page.waitForTimeout(300); };
  await page.goto(URL);
  await page.waitForSelector('nav button.tq-nav:has-text("Digital Twin")', { timeout: 20000 });
  await page.click('button:has-text("Simulation mode (demo)")');
  await nav('Scenario Studio');
  for (let i = 0; i < 20; i++) {
    await page.evaluate(() => document.querySelectorAll('[data-testid=scn-new]').forEach((x) => { x.open = true; }));
    await page.waitForTimeout(300);
    if (await page.evaluate(() => [...document.querySelectorAll('[data-testid=scn-new]')].every((x) => x.open))) break;
  }
  await page.click('button:has-text("Start new simulation")'); await page.waitForTimeout(800);
  await page.getByRole('button', { name: 'Run', exact: true }).click();
  const t0 = Date.now();
  await nav('Digital Twin');
  await page.waitForSelector('[data-testid=twin-model][data-status=ready]', { timeout: 60000 });
  const loadMs = Date.now() - t0;
  await page.waitForTimeout(2500);
  const m0 = (await cdp.send('Performance.getMetrics')).metrics.reduce((a, x) => ({ ...a, [x.name]: x.value }), {});
  const frames = await page.evaluate((s) => new Promise((res) => { const ts = []; const end = performance.now() + s * 1000; const f = (t) => { ts.push(t); if (t < end) requestAnimationFrame(f); else res(ts); }; requestAnimationFrame(f); }), SECONDS);
  const m1 = (await cdp.send('Performance.getMetrics')).metrics.reduce((a, x) => ({ ...a, [x.name]: x.value }), {});
  const dt = frames.slice(1).map((t, i) => t - frames[i]).sort((a, b) => a - b);
  const q = (p) => +dt[Math.min(dt.length - 1, Math.floor(dt.length * p))].toFixed(2);
  const ds = await page.evaluate(() => ({ ...(document.querySelector('[data-testid=twin-model]')?.dataset || {}) }));
  const gl = await page.evaluate(() => { const c = document.createElement('canvas').getContext('webgl2'); const e = c?.getExtension('WEBGL_debug_renderer_info'); return e ? c.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'unknown'; });
  const cpuPct = +(((m1.TaskDuration - m0.TaskDuration) / SECONDS) * 100).toFixed(1);
  result.themes[theme] = { loadMs, frames: dt.length, meanFps: +(1000 / (dt.reduce((a, b) => a + b, 0) / dt.length)).toFixed(1), frameMs: { p50: q(0.5), p95: q(0.95), p99: q(0.99), max: +dt[dt.length - 1].toFixed(1) },
    jsHeapMB: +(m1.JSHeapUsedSize / 1048576).toFixed(1), mainThreadBusyPct: cpuPct, glRenderer: gl, dataset: ds, pageErrors: errors };
  await page.screenshot({ path: `${OUT}/twin-simulation-${theme}.png` });
  await page.close();
}
fs.writeFileSync(`${OUT}/perf.json`, JSON.stringify(result, null, 1));
console.log(JSON.stringify(result, null, 1));
await browser.close();
