// Layout/interaction probe for the Dataset & Recording Workspace modal. Read-only against a review stack (default :5180).
// Usage: node e2e/recording-workspace-review.mjs  (env TORQVA_URL, SHOT_DIR)
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const UI = process.env.TORQVA_URL || 'http://127.0.0.1:5180';
const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const OUT = process.env.SHOT_DIR || path.join(process.env.TEMP || '.', 'rec-shots');
fs.mkdirSync(OUT, { recursive: true });
let fail = 0;
const check = (id, ok, ev = '') => { if (!ok) fail++; console.log(`${ok ? 'PASS' : 'FAIL'}  ${id}${ev ? '  | ' + ev : ''}`); };

const browser = await chromium.launch({ executablePath: CHROME, headless: true });
for (const [w, h] of [[1366, 768], [1920, 1080]]) {
  for (const theme of ['dark', 'light']) {
    const ctx = await browser.newContext({ viewport: { width: w, height: h } });
    const page = await ctx.newPage();
    const errs = [];
    const reqs = [];
    page.on('pageerror', (e) => errs.push(e.message));
    page.on('console', (m) => { if (m.type() === 'error' && !/WebSocket connection/.test(m.text())) errs.push(m.text().slice(0, 160)); });
    page.on('request', (r) => { if (r.url().includes('/recording/workspace')) reqs.push(r.url()); });
    await page.addInitScript((t) => { sessionStorage.setItem('torqva.token', 'torqva-local-dev-token'); localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', t); }, theme);
    await page.goto(UI, { waitUntil: 'domcontentloaded' });
    await page.getByTestId('recording-indicator').first().click();
    await page.getByTestId('recording-modal').waitFor({ timeout: 20000 });
    await page.waitForSelector('[data-testid^="export-zip-"]', { timeout: 30000 });
    await page.waitForTimeout(600);
    const tag = `${w}-${theme}`;
    await page.screenshot({ path: path.join(OUT, `${tag}.png`) });
    check(`${tag} one workspace request on open`, reqs.length === 1, `${reqs.length}`);
    const m = await page.evaluate(() => {
      const modal = document.querySelector('[data-testid="recording-modal"]');
      const list = document.querySelector('[data-testid="recording-sessions-list"]');
      const r = modal.getBoundingClientRect();
      return {
        modalBottom: r.bottom, vh: innerHeight, modalRight: r.right, vw: innerWidth,
        listHScroll: list.scrollWidth > list.clientWidth + 1,
        bodyHScroll: modal.querySelector('.tq-modal-body').scrollWidth > modal.querySelector('.tq-modal-body').clientWidth + 1,
      };
    });
    check(`${tag} modal inside viewport`, m.modalBottom <= m.vh + 1 && m.modalRight <= m.vw + 1, JSON.stringify(m));
    check(`${tag} no horizontal scroll`, !m.listHScroll && !m.bodyHScroll);
    check(`${tag} no console errors`, errs.length === 0, errs.join(' | '));
    await ctx.close();
  }
}
await browser.close();
console.log(fail ? `${fail} FAILED; shots in ${OUT}` : `ALL PASS; shots in ${OUT}`);
process.exit(fail ? 1 : 0);
