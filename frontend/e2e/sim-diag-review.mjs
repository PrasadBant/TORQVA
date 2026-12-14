// SIMULATION-mode review of the diagnostic pages, Scenario Studio and Lab on the isolated review stack (UI :5180).
// Usage: node e2e/sim-diag-review.mjs <step> ; steps: probe | pages | forced500 | downloads
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
export const UI = process.env.TORQVA_UI || 'http://127.0.0.1:5180';
export const TOKEN = 'torqva-local-dev-token';
export const out = path.resolve('e2e-shots/sim'); fs.mkdirSync(out, { recursive: true });
export async function launch(opts = {}) {
  const browser = await chromium.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
  const ctx = await browser.newContext({ viewport: opts.viewport || { width: 1366, height: 768 }, acceptDownloads: true });
  await ctx.addInitScript(({ t, token, mode }) => { sessionStorage.setItem('torqva.token', token); localStorage.setItem('torqva.mode', mode); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, { t: opts.theme || 'dark', token: TOKEN, mode: opts.mode || 'SIMULATION' });
  return { browser, ctx };
}
export const watch = (page, r) => {
  page.on('pageerror', (e) => r.errors.push('pageerror: ' + e.message.slice(0, 200)));
  page.on('console', (m) => { if (m.type() === 'error' && !/favicon|WebSocket|403/i.test(m.text())) r.errors.push('console: ' + m.text().slice(0, 200)); });
  page.on('response', (res) => { if (res.status() >= 400) r.failed.push(`${res.status()} ${res.request().method()} ${res.url().replace(/^https?:\/\/[^/]+/, '').slice(0, 90)}`); });
};
if (process.argv[2] === 'probe') {
  const { browser, ctx } = await launch();
  const page = await ctx.newPage(); const r = { errors: [], failed: [] }; watch(page, r);
  for (const route of ['scenario', 'lab']) {
    await page.goto(`${UI}/#/${route}`); await page.waitForTimeout(4000);
    await page.screenshot({ path: path.join(out, `probe-${route}.png`), fullPage: true });
    console.log(route, (await page.locator('.tq-view button:visible').allInnerTexts()).map((s) => s.trim()).filter(Boolean).join(' | '));
  }
  console.log(JSON.stringify(r)); await browser.close();
}
