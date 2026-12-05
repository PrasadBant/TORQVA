// Hardware Manager screenshot and layout review (opt-in; needs `npm install --no-save playwright-core` and Chrome).
//
//   node e2e/hardware-manager-review.mjs before            # the two-tab Hardware Manager as it was
//   node e2e/hardware-manager-review.mjs after             # the four-tab Hardware Manager and the Configuration sections
//
// It runs against an ISOLATED software-only backend and a Vite server that proxies to it (never the owner's :8000):
//   python scripts/development/p78_review_env.py                                   (backend :8012, throw-away state)
//   TORQVA_VITE_PROXY_TARGET=http://127.0.0.1:8012 VITE_TORQVA_DEV_TOKEN=torqva-local-dev-token node node_modules/vite/bin/vite.js --port 5181 --host 127.0.0.1
//   BASE_URL=http://127.0.0.1:5181 node e2e/hardware-manager-review.mjs after
//
// For every view, theme and size it saves a viewport screenshot, and records horizontal overflow, clipped cards, controls outside the viewport, page errors and
// every non-GET request (the review aborts them: opening a view must never write). Screenshots go to docs/reports/hardware-manager/screenshots/<phase>/.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { evidenceDir, evidenceFile } from './evidence.mjs';

const phase = process.argv[2] || 'after';
const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const out = evidenceDir(path.resolve('..', 'docs', 'reports', 'hardware-manager-v3', 'screenshots', phase));

const BEFORE = [['device/system', 'device-tab'], ['device/connection', 'connection-tab']];
const AFTER = [
  ['device/connections', 'connections'], ['device/hardware', 'hardware'],
  ['device/configuration/pins', 'config-pin-mapping'], ['device/configuration/calibration', 'config-calibration'],
  ['device/configuration/motor', 'config-motor'], ['device/configuration/peripherals', 'config-peripherals'],
  ['device/diagnostics', 'diagnostics'],
];
const VIEWS = AFTER;
const SIZES = [[1366, 768], [1440, 900], [1920, 1080]];
const THEMES = ['light', 'dark'];
const MODES = (process.env.MODES || 'PHYSICAL').split(',');

const browser = await chromium.launch({ executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const results = [];
const errors = [];
const writes = [];
try {
  for (const mode of MODES) for (const theme of THEMES) {
    const page = await browser.newPage();
    page.on('pageerror', (e) => errors.push({ mode, theme, message: e.message }));
    await page.route('**/api/**', async (route) => {
      if (route.request().method() !== 'GET') { writes.push({ method: route.request().method(), url: route.request().url() }); await route.abort(); } else await route.continue();
    });
    await page.addInitScript(([m, t]) => { localStorage.setItem('torqva.mode', m); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, [mode, theme]);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(base);
    await page.waitForSelector('main .tq-view', { timeout: 30000 });
    for (const [route, name] of VIEWS) {
      await page.goto(`${base}/#/${route}`);
      await page.waitForSelector('main h2:visible', { timeout: 30000 });
      await page.waitForTimeout(700);
      if (route.includes('configuration/pins')) { await page.waitForFunction(() => document.querySelector('[data-testid="pin3d-canvas"]')?.__pin3d?.perf().frames > 0, null, { timeout: 30000 }).catch(() => {}); await page.waitForTimeout(900); }   // the 3D scene's first frame, so the capture shows the model
      for (const [width, height] of SIZES) {
        await page.setViewportSize({ width, height });
        await page.waitForTimeout(200);
        const layout = await page.evaluate(() => {
          const main = document.querySelector('main');
          const overflowX = document.documentElement.scrollWidth - document.documentElement.clientWidth;
          const clipped = [...main.querySelectorAll('.tq-card')].filter((n) => n.scrollWidth - n.clientWidth > 2).map((n) => n.getAttribute('aria-labelledby') || n.className);
          const outside = [...main.querySelectorAll('button,input,select,textarea,a')].filter((n) => {
            const r = n.getBoundingClientRect();
            return r.width > 0 && getComputedStyle(n).visibility !== 'hidden' && (r.right > innerWidth + 2 || r.left < -2);
          }).map((n) => (n.textContent || n.getAttribute('aria-label') || n.tagName).trim().slice(0, 40));
          return { overflowX, clipped, outside, height: document.documentElement.scrollHeight };
        });
        const file = `${name}_${mode.toLowerCase()}_${theme}_${width}x${height}.png`;
        await page.screenshot({ path: evidenceFile(path.join(out, file)) });
        results.push({ view: name, mode, theme, width, height, file, ...layout });
      }
    }
    await page.close();
  }
} finally { await browser.close(); }
fs.writeFileSync(evidenceFile(path.join(out, `results_${MODES.join('_').toLowerCase()}.json`)), JSON.stringify({ phase, base, results, errors, writes }, null, 2));
const bad = results.filter((r) => r.overflowX > 1 || r.clipped.length || r.outside.length);
console.log(`${results.length} captures, ${bad.length} with layout problems, ${errors.length} page errors, ${writes.length} blocked writes`);
for (const r of bad) console.log(' !', r.view, r.mode, r.theme, `${r.width}x${r.height}`, JSON.stringify({ overflowX: r.overflowX, clipped: r.clipped, outside: r.outside }));
