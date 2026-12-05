// Hardware Manager interaction screenshots (opt-in; needs `npm install --no-save playwright-core` and Chrome). Isolated backend only, see hardware-manager-review.mjs.
//   BASE_URL=http://127.0.0.1:5181 node e2e/hardware-manager-interactions.mjs
// Opens the views that need a click (wiring diagram, assignment table, an expanded component, the check result, the calibration wizard) and saves a screenshot of each.
// Only GETs and the passive POST /hardware/check are let through; every other write is aborted and listed.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { evidenceDir, evidenceFile } from './evidence.mjs';

const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const out = evidenceDir(path.resolve('..', 'docs', 'reports', 'hardware-manager-v3', 'screenshots', 'after', 'interactions'));
const browser = await chromium.launch({ executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const log = [];
const errors = [];
const writes = [];
try {
  for (const theme of ['light', 'dark']) for (const [w, h] of [[1366, 768], [1440, 900]]) {
    const page = await browser.newPage({ viewport: { width: w, height: h } });
    page.on('pageerror', (e) => errors.push({ theme, w, message: e.message }));
    await page.route('**/api/**', async (route) => {
      const r = route.request();
      if (r.method() !== 'GET' && !/\/hardware\/check$/.test(r.url())) { writes.push({ method: r.method(), url: r.url() }); await route.abort(); } else await route.continue();
    });
    await page.addInitScript(([t]) => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, [theme]);
    const shot = async (name) => { await page.waitForTimeout(400); await page.screenshot({ path: evidenceFile(path.join(out, `${name}_${theme}_${w}x${h}.png`)) }); log.push(`${name} ${theme} ${w}x${h}`); };
    const overflow = async (name) => { const o = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth); if (o > 1) log.push(`OVERFLOW ${name} ${theme} ${w}: ${o}px`); };

    await page.goto(`${base}/#/device/configuration/pins`);
    await page.waitForSelector('[data-testid="hw-pins"]', { timeout: 30000 });
    await page.getByRole('tab', { name: 'Wiring Diagram' }).click();
    await page.waitForSelector('[data-testid="pin-diagram"] svg');
    await page.locator('[data-testid="pin-diagram"] .hw-wire').first().click();
    await overflow('diagram'); await shot('interaction-diagram');
    await page.getByRole('tab', { name: 'Pin Table' }).click();
    await page.waitForSelector('[data-testid="pin-table"]');
    await overflow('table'); await shot('interaction-table');

    await page.goto(`${base}/#/device/hardware`);
    await page.waitForSelector('[data-testid="hw-comp-ina219"]', { timeout: 30000 });
    await page.locator('[data-testid="hw-comp-ina219"] .hw-comp-head').click();
    await overflow('hardware-expanded'); await shot('interaction-hardware-expanded');

    await page.goto(`${base}/#/device/diagnostics`);
    await page.waitForSelector('[data-testid="hw-check-run"]', { timeout: 30000 });
    await page.getByTestId('hw-check-run').click();
    await page.waitForSelector('[data-testid="hw-check-result"]');
    await overflow('check'); await shot('interaction-check-result');

    await page.goto(`${base}/#/device/configuration/calibration`);
    await page.waitForSelector('[data-testid="hw-cal-start-ina219.voltage"]', { timeout: 30000 });
    await page.getByTestId('hw-cal-start-ina219.voltage').click();
    await page.waitForSelector('[data-testid="hw-cal-wizard"]');
    await overflow('wizard'); await shot('interaction-calibration-wizard');
    await page.close();
  }
} finally {
  await browser.close();
}
console.log(log.join('\n'));
console.log(`${errors.length} page errors, ${writes.length} blocked writes`);
if (errors.length) console.log(JSON.stringify(errors, null, 1));
if (writes.length) console.log(JSON.stringify(writes, null, 1));
