// Quick look at the 3D Pin Mapping view against the isolated review backend (see hardware-manager-v3-review.mjs for the environment).
//   BASE_URL=http://127.0.0.1:5181 node e2e/hardware-3d-probe.mjs [theme] [width] [height] [outfile]
import { chromium } from 'playwright-core';
import path from 'node:path';
import fs from 'node:fs';
import { evidenceFile } from './evidence.mjs';

const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const theme = process.argv[2] || 'light';
const width = Number(process.argv[3] || 1440), height = Number(process.argv[4] || 900);
const out = evidenceFile(process.argv[5] || path.resolve(process.env.TEMP || '.', `pin3d_${theme}_${width}x${height}.png`));
const browser = await chromium.launch({ executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true, args: ['--force_high_performance_gpu', '--ignore-gpu-blocklist'] });
const page = await browser.newPage({ viewport: { width, height } });
const logs = [];
page.on('console', (m) => { if (['error', 'warning'].includes(m.type())) logs.push(`${m.type()}: ${m.text().slice(0, 300)}`); });
page.on('pageerror', (e) => logs.push(`pageerror: ${e.message}`));
await page.addInitScript(([t]) => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, [theme]);
if (process.env.WIRING_FIXTURE) {          // the backend serves no documented wiring yet: give the page a fixture's wiring block (stated in the output)
  const w = JSON.parse(fs.readFileSync(process.env.WIRING_FIXTURE, 'utf8')).wiring;
  await page.route('**/hardware/pins*', async (route) => { const r = await route.fetch(); const j = await r.json(); if (!j.wiring && w) { j.wiring = w; console.log('documented wiring injected from WIRING_FIXTURE'); } await route.fulfill({ response: r, json: j }); });
}
await page.goto(`${base}/#/device/configuration/pins`);
try { await page.waitForSelector('[data-testid="pin3d"][data-status="ready"]', { timeout: 40000 }); } catch (e) {
  await page.screenshot({ path: `${out}.fail.png` }); console.log('NOT READY', logs.slice(0, 10).join(' | '));
  console.log(await page.evaluate(() => document.querySelector('[data-testid="pin3d-fallback"]')?.innerText.slice(0, 700))); await browser.close(); process.exit(1);
}
await page.waitForTimeout(1800);
const perf = await page.evaluate(() => { const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; return e && { ...e.perf(), documented: e.model.wiring?.status, boards: e.boards.size, powerJumpers: e.pjumpers.size, passives: e.passives.size, cables: e.cables.size }; });
console.log(JSON.stringify(perf));
await page.waitForTimeout(900);
await page.screenshot({ path: out });
fs.writeFileSync(`${out}.log`, logs.join('\n'));
console.log(out, logs.length ? `console: ${logs.length}\n${logs.slice(0, 8).join('\n')}` : 'console clean');
await browser.close();
