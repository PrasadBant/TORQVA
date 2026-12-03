// Screenshots of the 3D twin for visual review: node e2e/twin-shots.mjs <outdir> [parts...]   (isolated stack; physical mode, no board)
import { chromium } from 'playwright-core';
import fs from 'fs';
const URL = process.env.TORQVA_URL || 'http://localhost:5180/';
const OUT = process.argv[2] || '../.tmp/shots'; fs.mkdirSync(OUT, { recursive: true });
const parts = process.argv.slice(3);
const browser = await chromium.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true, args: ['--force_high_performance_gpu', '--ignore-gpu-blocklist'] });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
await page.addInitScript(() => { try { localStorage.removeItem('torqva.mode'); localStorage.setItem('torqva.theme', 'dark'); } catch { /* none */ } });
const errs = []; page.on('pageerror', (e) => errs.push(e.message)); page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });
await page.goto(URL);
await page.click('nav button.tq-nav:has-text("Digital Twin")');
await page.waitForSelector('[data-testid=twin-model][data-status=ready]', { timeout: 60000 });
await page.waitForTimeout(1500);
const el = page.locator('.tq-tw-stage');
await el.screenshot({ path: `${OUT}/iso.png` });
for (const id of parts) {
  await page.selectOption('[data-testid=twin-pick]', id);
  await page.waitForTimeout(300);
  await page.click('[data-testid=t3-isolate]').catch(() => {});
  await page.waitForTimeout(1500);
  await el.screenshot({ path: `${OUT}/${id}.png` });
  await page.click('[data-testid=t3-isolate]').catch(() => {});
}
console.log(JSON.stringify({ errs }));
await browser.close();
