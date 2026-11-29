import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const out = path.resolve('visual-review/page1');
fs.mkdirSync(out, { recursive: true });
const sizes = [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]];
const browser = await chromium.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const results = []; const errors = []; const writes = [];
try {
  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage();
    page.on('pageerror', (error) => errors.push({ theme, message: error.message }));
    await page.route('**/api/**', async (route) => {
      if (route.request().method() !== 'GET') { writes.push({ method: route.request().method(), url: route.request().url() }); if (/\/simulation\/(start|step)/.test(route.request().url())) await route.continue(); else await route.abort(); }
      else await route.continue();
    });
    await page.addInitScript(({ selectedTheme }) => {
      localStorage.setItem('torqva.mode', 'SIMULATION'); localStorage.setItem('torqva.theme', selectedTheme); localStorage.setItem('torqva.navgroups', '[]');
    }, { selectedTheme: theme });
    await page.goto('http://localhost:5173/#/workflow');
    await page.waitForSelector('[data-testid="dg-page"]', { timeout: 30000 });
    for (const [width, height] of sizes) {
      await page.setViewportSize({ width, height }); await page.waitForTimeout(250);
      const layout = await page.evaluate(() => ({
        overflow: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth,
        outside: [...document.querySelectorAll('main button,main input,main select,main textarea')].filter((el) => { const r = el.getBoundingClientRect(); return r.width && (r.left < -2 || r.right > innerWidth + 2); }).map((el) => el.getAttribute('aria-label') || el.textContent.trim().slice(0, 50)),
        condition: document.querySelector('[data-testid="dg-condition"]')?.getAttribute('data-state'),
      }));
      results.push({ theme, width, height, state: 'overview', ...layout });
      await page.screenshot({ path: path.join(out, `${theme}-overview-${width}x${height}.png`), fullPage: true });
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    const details = page.locator('[data-testid="dg-tech"]'); if (await details.count()) await details.evaluate((el) => { el.open = true; });
    const timeline = page.locator('.tq-dg-tl-chart'); if (await timeline.count()) await timeline.evaluate((el) => { el.open = true; });
    await page.waitForTimeout(200);
    await page.screenshot({ path: path.join(out, `${theme}-expanded-evidence-1440x900.png`), fullPage: true });
    await page.getByRole('button', { name: 'Open TORQVA Copilot' }).click(); await page.waitForSelector('[data-testid="copilot-panel"]');
    await page.screenshot({ path: path.join(out, `${theme}-copilot-1440x900.png`), fullPage: true });
    await page.close();
  }
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.addInitScript(() => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', 'light'); });
  await page.goto('http://localhost:5173/#/workflow'); await page.waitForSelector('[data-testid="dg-page"]', { timeout: 30000 }); await page.waitForTimeout(300);
  const condition = await page.locator('[data-testid="dg-condition"]').count() ? await page.locator('[data-testid="dg-condition"]').getAttribute('data-state') : 'overview-unavailable';
  results.push({ theme: 'light', width: 1440, height: 900, state: 'physical-disconnected', condition });
  await page.screenshot({ path: path.join(out, 'light-physical-disconnected-1440x900.png'), fullPage: true }); await page.close();
} finally { await browser.close(); }
fs.writeFileSync(path.join(out, 'results.json'), JSON.stringify({ results, errors, writes }, null, 2));
console.log(JSON.stringify({ screenshots: results.length + 4, results, errors, writes }, null, 2));
