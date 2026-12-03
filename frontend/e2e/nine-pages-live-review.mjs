// Read-only live review of the nine analysis pages (PHYSICAL mode) against the real backend via Vite :5173.
// Never clicks motor/state-changing controls; aborts any non-GET to /device/commands. Usage: node e2e/nine-pages-live-review.mjs [outDir]
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const out = path.resolve(process.argv[2] || 'e2e-shots/nine-pages');
fs.mkdirSync(out, { recursive: true });
const UI = process.env.TORQVA_UI || 'http://localhost:5173';
const TOKEN = process.env.TORQVA_DEV_TOKEN || 'torqva-local-dev-token';
const PAGES = [['workflow', 'Diagnostic Workflow'], ['diagnostics', 'Anomaly Detection'], ['predictions', 'Failure Prediction'], ['interventions', 'Action Recommendations'],
  ['tests', 'Diagnostic Investigation'], ['recovery', 'Recovery Verification'], ['learning', 'Continuous Intelligence'], ['evaluation', 'Performance Evaluation'], ['edgeai', 'Edge Neural AI']];
const ONLY = process.env.ONLY ? process.env.ONLY.split(',') : null;
const DANGER = /\b(start|stop|reset|set|mode|apply|delete|remove|save|commit|promote|train|record|arm|enable|disable|clear|reboot|flash|upload|send|duty|rpm|pwm|calibrat|sign out|log ?out|revoke|approve|accept|reject|dismiss|acknowledge|ack|retire|activate|run|launch|execute|create|new|add)\b/i;
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const report = [];
const short = (u) => u.replace(/^https?:\/\/[^/]+/, '').slice(0, 100);
for (const theme of (process.env.THEMES || 'light,dark').split(',')) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(({ t, token }) => { sessionStorage.setItem('torqva.token', token); localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, { t: theme, token: TOKEN });
  for (const [route, name] of PAGES) {
    if (ONLY && !ONLY.includes(route)) continue;
    const page = await ctx.newPage(); page.setDefaultTimeout(4000); const deadline = Date.now() + 100000;
    const r = { theme, page: name, errors: [], failed: [], posts: [], clicked: [], skipped: [] };
    page.on('pageerror', (e) => r.errors.push('pageerror: ' + e.message.slice(0, 200)));
    page.on('console', (m) => { if (m.type() === 'error' && !/favicon/i.test(m.text())) r.errors.push('console: ' + m.text().slice(0, 200)); });
    page.on('response', (res) => { if (res.status() >= 400) r.failed.push(`${res.status()} ${res.request().method()} ${short(res.url())}`); });
    page.on('requestfailed', (q) => { if (!/aborted/i.test(q.failure()?.errorText || '')) r.failed.push(`FAIL ${q.method()} ${short(q.url())} ${q.failure()?.errorText}`); });
    await page.route(/\/device\/commands/, (rt) => { if (rt.request().method() !== 'GET') { r.posts.push('BLOCKED ' + rt.request().url()); return rt.abort(); } return rt.continue(); });
    page.on('request', (q) => { if (q.method() !== 'GET' && !/commands/.test(q.url())) r.posts.push(q.method() + ' ' + short(q.url())); });
    const t0 = Date.now();
    await page.goto(`${UI}/#/${route}`, { waitUntil: 'domcontentloaded' });
    try { await page.waitForSelector('.tq-view [data-testid], .tq-view h1, .tq-view h2', { timeout: 30000 }); } catch { r.errors.push('page content never rendered'); }
    const spin = '[aria-busy="true"], .tq-spinner, .tq-skeleton, [class*="spinner"], [class*="skeleton"]';
    let loaded = true;
    try { await page.waitForFunction((s) => !document.querySelector(s) && !/\bLoading\b/.test(document.querySelector('.tq-view')?.innerText || ''), spin, { timeout: 20000 }); } catch { loaded = false; }
    r.loadMs = Date.now() - t0; r.endlessSpinner = !loaded;
    await page.waitForTimeout(800);
    await page.screenshot({ path: path.join(out, `${route}-${theme}.png`), fullPage: true });
    const lay = () => page.evaluate(() => {
      const vw = innerWidth; const main = document.querySelector('.tq-view') || document.body;
      const over = Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - vw;
      const clip = [...main.querySelectorAll('*')].filter((el) => { const c = getComputedStyle(el); const rc = el.getBoundingClientRect(); return rc.width > 0 && rc.right > vw + 2 && c.position !== 'fixed'; }).slice(0, 5).map((el) => (el.className?.toString?.() || el.tagName).slice(0, 60));
      const huge = [...main.querySelectorAll('[class*="card"],[class*="panel"],section')].filter((el) => el.getBoundingClientRect().height > 1400).slice(0, 4).map((el) => (el.className?.toString?.() || el.tagName).slice(0, 60) + ':' + Math.round(el.getBoundingClientRect().height));
      const text = main.innerText || '';
      return { over, clip, huge, nan: /\b(NaN|undefined|\[object Object\])\b/.test(text), na: (text.match(/NOT AVAILABLE|Not available/g) || []).length, h: document.documentElement.scrollHeight };
    });
    r.layout = await lay();
    const tabs = await page.locator('.tq-view [role="tab"]').all();
    for (let i = 0; i < Math.min(tabs.length, 8); i++) {
      const tb = page.locator('.tq-view [role="tab"]').nth(i); const label = ((await tb.innerText().catch(() => '')) || '').trim().slice(0, 30);
      try { await tb.click({ timeout: 3000 }); await page.waitForTimeout(600); r.clicked.push('tab:' + label); await page.screenshot({ path: path.join(out, `${route}-${theme}-tab${i}.png`), fullPage: true }); const l2 = await lay(); if (l2.over > 2 || l2.nan) r.errors.push(`tab ${label}: overflow=${l2.over} nan=${l2.nan} clip=${l2.clip.join('|')}`); } catch { r.skipped.push('tab:' + label); }
    }
    const sels = await page.locator('.tq-view select').all();
    for (let i = 0; i < sels.length; i++) {
      const s = page.locator('.tq-view select').nth(i); const opts = await s.locator('option').evaluateAll((o) => o.map((x) => x.value)).catch(() => []);
      for (const v of opts.slice(0, 6)) { try { await s.selectOption(v, { timeout: 2000 }); await page.waitForTimeout(300); } catch { /* disabled */ } }
      r.clicked.push(`select#${i}(${opts.length})`);
    }
    const btns = await page.locator('.tq-view button:visible').all();
    const seen = new Set();
    for (const b of btns.slice(0, 60)) {
      if (Date.now() > deadline) { r.skipped.push('(time budget hit)'); break; }
      const label = ((await b.getAttribute('aria-label').catch(() => '')) || (await b.innerText().catch(() => '')) || '').trim().replace(/\s+/g, ' ').slice(0, 50);
      const role = await b.getAttribute('role').catch(() => null);
      if (!label || seen.has(label) || role === 'tab') continue; seen.add(label);
      if (DANGER.test(label) || (await b.isDisabled().catch(() => true))) { r.skipped.push(label); continue; }
      try { await b.click({ timeout: 2500 }); await page.waitForTimeout(400); r.clicked.push(label); } catch { r.skipped.push('noclick:' + label); }
      if (!page.url().includes(`#/${route}`)) { r.clicked.push('(navigated to ' + page.url().split('#')[1] + ')'); await page.goto(`${UI}/#/${route}`, { waitUntil: 'domcontentloaded' }); await page.waitForTimeout(1500); }
      await page.keyboard.press('Escape').catch(() => {});
    }
    const hov = await page.locator('.tq-view svg circle, .tq-view svg rect, .tq-view [class*="cell"]').all();
    let tips = 0; for (const h of hov.slice(0, 6)) { try { await h.hover({ timeout: 800 }); tips++; } catch { /* */ } }
    r.hovered = tips; r.svgCount = await page.locator('.tq-view svg').count(); r.canvasCount = await page.locator('.tq-view canvas').count();
    await page.screenshot({ path: path.join(out, `${route}-${theme}-after.png`), fullPage: true });
    r.layoutAfter = await lay();
    report.push(r); fs.writeFileSync(path.join(out, 'report-' + (process.env.THEMES || 'all') + '.json'), JSON.stringify(report, null, 1)); await page.close();
    console.log(theme, name, `load=${r.loadMs}ms spin=${r.endlessSpinner} over=${r.layout.over} err=${r.errors.length} failed=${r.failed.length} clicks=${r.clicked.length} posts=${r.posts.length}`);
  }
  await ctx.close();
}
fs.writeFileSync(path.join(out, ONLY ? 'report-partial.json' : 'report.json'), JSON.stringify(report, null, 1));
await browser.close();
