// Diagnostic Intelligence V2: rendered screenshots of the eight diagnostic pages in both themes, plus layout metrics.
//   TORQVA_URL=http://127.0.0.1:5181 node e2e/dv2-shots.mjs <label> [widthxheight,...] [route,...]
// Writes docs/reports/diagnostic-intelligence-v2/screenshots/<label>/<route>-<theme>-<WxH>.png and metrics-<label>.json.
// It runs against the isolated review environment only (see scripts/development/p78_review_env.py). Every non-GET request is aborted,
// except the simulation start/step the dev login performs and the read-only what-if prediction (POST /prediction/what-if computes a preview and writes nothing),
// so a review can never send a motor command.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const base = process.env.TORQVA_URL || 'http://127.0.0.1:5181';
const label = process.argv[2] || 'before';
const MODE = (process.env.TORQVA_MODE || 'SIMULATION').toUpperCase();   // SIMULATION | PHYSICAL (the review rig has no device: Physical shows the offline states)
const sizes = (process.argv[3] || '1440x900').split(',').map((s) => s.split('x').map(Number));
const routes = (process.argv[4] || 'workflow,diagnostics,predictions,tests,interventions,recovery,learning,evaluation').split(',');
const out = path.resolve('..', 'docs', 'reports', 'diagnostic-intelligence-v2', 'screenshots', label);
fs.mkdirSync(out, { recursive: true });
const browser = await chromium.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const metrics = []; const errors = []; const writes = [];
try {
  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage();
    page.on('pageerror', (e) => errors.push({ theme, message: e.message }));
    page.on('console', (m) => { if (m.type() === 'error') errors.push({ theme, console: m.text().slice(0, 200) }); });
    await page.route('**/api/**', async (route) => {
      const r = route.request();
      if (r.method() !== 'GET') { writes.push({ method: r.method(), url: r.url() }); if (/\/simulation\/(start|step)/.test(r.url()) || /\/prediction\/what-if/.test(r.url())) await route.continue(); else await route.abort(); }
      else await route.continue();
    });
    await page.addInitScript(({ t, MODE }) => { localStorage.setItem('torqva.mode', MODE); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, { t: theme, MODE: MODE });
    for (const route of routes) {
      await page.goto(`${base}/#/${route}`);
      await page.waitForTimeout(2500);
      for (const [w, h] of sizes) {
        await page.setViewportSize({ width: w, height: h }); await page.waitForTimeout(350);
        const m = await page.evaluate(() => ({
          overflowX: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth,
          height: document.documentElement.scrollHeight,
          h1: document.querySelector('main h1, .tq-page-head h1, h1')?.textContent?.trim() || null,
          tracker: !!document.querySelector('[data-testid="journey"], .tq-an-journey'),
        }));
        metrics.push({ label, route, theme, w, h, ...m });
        await page.screenshot({ path: path.join(out, `${route}-${theme}-${w}x${h}.png`), fullPage: true });
      }
    }
    await page.close();
  }
} finally { await browser.close(); }
fs.writeFileSync(path.join(out, `metrics-${label}.json`), JSON.stringify({ metrics, errors, nonGetRequests: writes }, null, 1));
console.log(JSON.stringify({ shots: metrics.length, errors: errors.length, nonGet: writes.map((w) => `${w.method} ${w.url.replace(/^https?:\/\/[^/]+/, '')}`) }));
