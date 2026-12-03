// Layout review of the Diagnostic Workflow page (Learning and evaluation cards, findings, incident table + recorded sessions) and a few shared pages.
// Real screenshots at five viewports, light and dark, with INTERNAL clipping checks (card children that overflow their card), not only page overflow.
//   TORQVA_UI=http://127.0.0.1:5173 node e2e/workflow-layout-review.mjs [outDir]
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const out = path.resolve(process.argv[2] || 'visual-review/workflow');
fs.mkdirSync(out, { recursive: true });
const sizes = process.env.TORQVA_REVIEW_SIZES ? process.env.TORQVA_REVIEW_SIZES.split(',').map((x) => x.split('x').map(Number)) : [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]];
const UI = process.env.TORQVA_UI || 'http://127.0.0.1:5173';
const TOKEN = process.env.TORQVA_DEV_TOKEN || 'torqva-local-dev-token';
const MODE = process.env.TORQVA_REVIEW_MODE || 'PHYSICAL';
const ROUTES = (process.env.TORQVA_REVIEW_ROUTES || 'workflow').split(',');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const browser = await chromium.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const errors = [];
const report = [];
for (const theme of (process.env.TORQVA_REVIEW_THEMES || 'dark,light').split(',')) {
  for (const [w, h] of sizes) {
    for (const route of ROUTES) {
      const page = await browser.newPage({ viewport: { width: w, height: h } });
      page.on('pageerror', (e) => errors.push({ theme, w, route, msg: e.message }));
      page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource|WebSocket|favicon/i.test(m.text())) errors.push({ theme, w, route, console: m.text().slice(0, 200) }); });
      await page.addInitScript(({ t, token, md }) => {
        sessionStorage.setItem('torqva.token', token);
        localStorage.setItem('torqva.mode', md);
        localStorage.setItem('torqva.theme', t);
      }, { t: theme, token: TOKEN, md: MODE });
      await page.goto(`${UI}/#/${route}`);
      await sleep(4500);
      const m = await page.evaluate(() => {
        const vw = innerWidth;
        const cards = [...document.querySelectorAll('main .tq-card, main article, main section, main .tq-dg-tile')];
        const clipped = [];
        for (const c of cards) {
          const r = c.getBoundingClientRect();
          if (!r.width) continue;
          for (const el of c.querySelectorAll('button,a,span,strong,td,th,li,p,h3,h4')) {
            const e = el.getBoundingClientRect();
            if (!e.width || !e.height) continue;
            const cs = getComputedStyle(el);
            if (e.right > r.right + 2 && !(cs.overflowX === 'auto' || cs.overflowX === 'scroll')) {
              let p = el.parentElement, scroller = false;
              while (p && p !== c) { const ps = getComputedStyle(p); if (ps.overflowX === 'auto' || ps.overflowX === 'scroll') { scroller = true; break; } p = p.parentElement; }
              if (!scroller) clipped.push(`${el.tagName.toLowerCase()}:${(el.textContent || '').trim().slice(0, 30)}`);
            }
          }
        }
        const heights = [...document.querySelectorAll('[data-testid="dg-intel"] article')].map((a) => Math.round(a.getBoundingClientRect().height));
        const intel = document.querySelector('[data-testid="dg-intel"]')?.getBoundingClientRect();
        return { overflow: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - vw, clipped: [...new Set(clipped)].slice(0, 12), intelCardHeights: heights, intelW: intel ? Math.round(intel.width) : null, vw };
      });
      report.push({ theme, w, h, route, ...m });
      await page.screenshot({ path: path.join(out, `${route}-${theme}-${w}x${h}.png`), fullPage: true });
      await page.close();
    }
  }
}
await browser.close();
fs.writeFileSync(path.join(out, 'report.json'), JSON.stringify({ report, errors }, null, 2));
const bad = report.filter((r) => r.overflow > 2 || r.clipped.length);
console.log(`screens ${report.length}, with overflow/clipping ${bad.length}, console errors ${errors.length}`);
for (const r of bad.slice(0, 20)) console.log(r.theme, r.w, r.route, 'overflow', r.overflow, r.clipped.join(' | '));
for (const e of errors.slice(0, 8)) console.log('ERR', JSON.stringify(e));
