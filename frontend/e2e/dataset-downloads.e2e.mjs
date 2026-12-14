// Real-browser check of the Dataset & Recording Workspace exports: every CSV / JSON / ZIP / Report button is clicked and the downloaded file is inspected.
// READ-ONLY: it only downloads. Point it at a software-only dev stack (npm run dev:sim); it never starts a recording or sends a device command.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const UI = process.env.TORQVA_URL || 'http://127.0.0.1:5173';
const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const THEME = process.env.TORQVA_THEME || 'light';
const MODE = process.env.TORQVA_MODE || 'PHYSICAL';
const out = fs.mkdtempSync(path.join(os.tmpdir(), 'torqva-dl-'));
let fail = 0;
const check = (id, ok, ev = '') => { if (!ok) fail++; console.log(`${ok ? 'PASS' : 'FAIL'}  ${id}${ev ? '  | ' + ev : ''}`); };

const browser = await chromium.launch({ executablePath: CHROME, headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
const page = await ctx.newPage();
const consoleErrors = [];
page.on('pageerror', (e) => consoleErrors.push(e.message));
page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 200)); });
await page.addInitScript(({ mode, theme }) => { localStorage.setItem('torqva.mode', mode); localStorage.setItem('torqva.theme', theme); }, { mode: MODE, theme: THEME });
await page.goto(UI, { waitUntil: 'domcontentloaded' });
await page.getByTestId('recording-indicator').first().click();
await page.getByTestId('recording-modal').waitFor({ timeout: 20000 });
await page.waitForSelector('[data-testid^="export-zip-"]', { timeout: 30000 });

const rows = page.locator('[data-testid^="export-zip-"]');
check('sessions listed', (await rows.count()) > 0, `${await rows.count()} rows`);
const sid = (await rows.first().getAttribute('data-testid')).replace('export-zip-', '');
const row = page.locator('tr', { has: page.getByTestId(`export-zip-${sid}`) });

async function click(locator) {
  const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 30000 }), locator.click()]);
  const file = path.join(out, dl.suggestedFilename());
  await dl.saveAs(file);
  return { name: dl.suggestedFilename(), buf: fs.readFileSync(file) };
}

const csv = await click(row.getByRole('button', { name: 'CSV', exact: true }));
check('CSV filename', csv.name === `torqva_session_${sid}_readings.csv`, csv.name);
const csvText = csv.buf.toString('utf8');
check('CSV is data, not HTML/source', !/^\s*<(!doctype|html)/i.test(csvText) && /^time_s,/.test(csvText), csvText.split('\n')[0].slice(0, 80));
check('CSV has rows', csvText.trim().split('\n').length >= 2, `${csvText.trim().split('\n').length} lines`);

const json = await click(row.getByRole('button', { name: 'JSON', exact: true }));
check('JSON filename', json.name === `torqva_session_${sid}.json`, json.name);
let parsed = null; try { parsed = JSON.parse(json.buf.toString('utf8')); } catch { /* reported below */ }
check('JSON parses and is this session', parsed && parsed.session_id === sid && Array.isArray(parsed.telemetry?.rows), parsed ? Object.keys(parsed).join(',') : 'not JSON');
const csvRows = csvText.trim().split('\n').length - 1;
check('JSON and CSV carry the same number of readings', parsed?.telemetry?.rows?.length === csvRows, `json ${parsed?.telemetry?.rows?.length} vs csv ${csvRows}`);

const zip = await click(page.getByTestId(`export-zip-${sid}`));
check('ZIP filename', zip.name === `torqva_session_${sid}.zip`, zip.name);
check('ZIP signature', zip.buf.subarray(0, 2).toString() === 'PK', `${zip.buf.length} bytes`);

const [popup] = await Promise.all([ctx.waitForEvent('page', { timeout: 30000 }), page.getByTestId(`view-report-${sid}`).click()]);
await popup.waitForLoadState('domcontentloaded');
const reportHtml = await popup.content();
check('Report opens as a rendered HTML report', /<title>/i.test(reportHtml) && reportHtml.includes(sid), `${reportHtml.length} chars`);

const real = consoleErrors.filter((e) => !/favicon|WebSocket|ws:\/\//i.test(e));
check('no console errors', real.length === 0, real.slice(0, 3).join(' | '));
await browser.close();
console.log(`downloads kept in ${out}`);
process.exit(fail ? 1 : 0);
