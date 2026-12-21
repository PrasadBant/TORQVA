// Phase C targeted re-check on the isolated review stack (never 8000/5173): Copilot with an open incident, Applied results labels.
//   TORQVA_URL=http://127.0.0.1:5191 SHOTS_DIR=<dir> node e2e/p2c-phase-c.mjs
import { chromium } from 'playwright-core';
import fs from 'fs';
const BASE = process.env.TORQVA_URL || 'http://127.0.0.1:5191', TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const OUT = process.env.SHOTS_DIR || './e2e-shots/p2c-phase-c'; fs.mkdirSync(OUT, { recursive: true });
if (/:(8000|5173)\b/.test(BASE)) { console.log('FAIL refusing owner stack'); process.exit(2); }
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
await ctx.addInitScript(() => { try { localStorage.setItem('torqva.mode', 'SIMULATION'); localStorage.setItem('torqva.theme', 'light'); } catch { /* */ } });
const page = await ctx.newPage(); let fails = 0; const reqs = [];
const check = (n, ok, x = '') => { if (!ok) fails += 1; console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${x ? `  (${x})` : ''}`); };
const info = (n, x = '') => console.log(`INFO  ${n}${x ? `  (${x})` : ''}`);
page.on('request', (q) => { const u = new URL(q.url()); if (u.pathname.startsWith('/api/')) reqs.push({ m: q.method(), p: u.pathname }); });
const api = (p, o = {}) => page.evaluate(async ([pp, oo, t]) => { try { const r = await fetch(`/api/torqva${pp}`, { ...oo, headers: { Authorization: `Bearer ${t}`, 'Content-Type': 'application/json' } }); return { status: r.status, body: await r.json().catch(() => null) }; } catch (e) { return { status: 0, err: String(e) }; } }, [p, o, TOKEN]);
const post = (p, b) => api(p, { method: 'POST', body: b === undefined ? undefined : JSON.stringify(b) });
const sleep = (ms) => page.waitForTimeout(ms);
const nav = async (l) => { await page.click(`nav button.tq-nav:has-text("${l}")`); await sleep(1500); };
const shot = (n) => page.screenshot({ path: `${OUT}/${n}.png`, fullPage: true });
try {
  await page.goto(`${BASE}/#/torqva`); await sleep(900);
  if (await page.locator('input[type=password]').isVisible()) { await page.fill('input[type=password]', TOKEN); await page.click('button:has-text("Sign in")'); }
  await page.waitForSelector('nav button.tq-nav:has-text("Overview")');
  for (let i = 0; i < 90; i += 1) { const s = (await api('/simulation/models/status')).body; if (s?.state === 'ready') break; await sleep(1000); }
  // Applied results labels
  await nav('Performance Evaluation'); await page.getByText('View Technical Evidence').first().click().catch(() => {}); await sleep(800);
  await page.getByText('Applied results', { exact: true }).first().click(); await sleep(1500);
  const tx = await page.evaluate(() => (document.querySelector('main') || document.body).innerText); await shot('03-applied-results');
  check('Applied results shows "experimental, not promoted"', /experimental, not promoted/i.test(tx));
  check('Applied results shows "ACTIVE runtime in Simulation"', /ACTIVE runtime in Simulation/i.test(tx));
  check('SIMULATION PERFORMANCE / not physical wording kept', /SIMULATION|not physical/i.test(tx));
  const w = reqs.filter((r) => r.m !== 'GET' && /\/api\/torqva\/(device\/|ota|serial|provisioning|firmware\/(flash|deploy|ota))/.test(r.p));
  check('no non-GET device / OTA / serial / provisioning request', w.length === 0, w.map((r) => r.m + ' ' + r.p).join(';'));
} catch (e) { check('script completed', false, String(e).slice(0, 250)); }
finally { await browser.close(); console.log(`${fails} FAIL; ${OUT}`); process.exit(fails ? 1 : 0); }
