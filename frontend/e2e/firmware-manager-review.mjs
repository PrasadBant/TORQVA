// Firmware Manager screenshot and layout review (opt-in; needs playwright-core and Chrome).
//
//   node e2e/firmware-manager-review.mjs before     # the earlier multi-tab Firmware Manager, one capture per tab
//   node e2e/firmware-manager-review.mjs after      # the three-tab Firmware Manager (Update Firmware | Code Editor | History)
//
// It runs against an ISOLATED software-only backend and a Vite server that proxies to it (never the owner's :8000); see hardware-manager-review.mjs for the
// two commands. Opening a view must never write: every non-GET request is aborted and listed in results.json. Screenshots go to
// docs/reports/firmware-manager-v2/screenshots/<phase>/.
//
// The tabs are found by their visible names, so the same script captures both designs; TABS overrides the list (comma separated).
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { evidenceDir, evidenceFile } from './evidence.mjs';

const phase = process.argv[2] || 'after';
const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const out = evidenceDir(path.resolve('..', 'docs', 'reports', 'firmware-manager-v2', 'screenshots', phase));

const TABS = (process.env.TABS || (phase === 'before'
  ? 'Overview,Development & Build,Deployment,Firmware Library,Console & Diagnostics,Security & Audit'
  : 'Update Firmware,Code Editor,History')).split(',');
const SIZES = [[1366, 768], [1440, 900], [1920, 1080]];
const THEMES = ['light', 'dark'];

const browser = await chromium.launch({ executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const results = [];
const errors = [];
const writes = [];
try {
  for (const theme of THEMES) {
    const page = await browser.newPage();
    page.on('pageerror', (e) => errors.push({ theme, message: e.message }));
    await page.route('**/api/**', async (route) => {
      if (route.request().method() !== 'GET') { writes.push({ method: route.request().method(), url: route.request().url() }); await route.abort(); } else await route.continue();
    });
    await page.addInitScript(([t]) => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, [theme]);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(base);
    await page.waitForSelector('main .tq-view', { timeout: 30000 });
    await page.goto(`${base}/#/firmware`);
    await page.waitForSelector('main h2:visible', { timeout: 30000 });
    for (const tab of TABS) {
      await page.getByRole('tab', { name: new RegExp(`^${tab.replace(/[&]/g, '\\&')}`) }).click();
      await page.waitForTimeout(tab.startsWith('Code') || tab.startsWith('Development') ? 2200 : 700);       // the editor loads lazily
      for (const [width, height] of SIZES) {
        await page.setViewportSize({ width, height });
        await page.waitForTimeout(250);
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
        const slug = tab.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
        const file = `${slug}_${theme}_${width}x${height}.png`;
        await page.screenshot({ path: evidenceFile(path.join(out, file)) });
        results.push({ view: tab, theme, width, height, file, ...layout });
      }
    }
    await page.close();
  }
} finally { await browser.close(); }
fs.writeFileSync(evidenceFile(path.join(out, 'results.json')), JSON.stringify({ phase, base, results, errors, writes }, null, 2));
const bad = results.filter((r) => r.overflowX > 1 || r.clipped.length || r.outside.length);
console.log(`${results.length} captures, ${bad.length} with layout problems, ${errors.length} page errors, ${writes.length} blocked writes`);
for (const r of bad) console.log(' !', r.view, r.theme, `${r.width}x${r.height}`, JSON.stringify({ overflowX: r.overflowX, clipped: r.clipped, outside: r.outside }));
