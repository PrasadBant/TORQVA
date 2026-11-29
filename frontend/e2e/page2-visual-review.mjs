import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const out = path.resolve('visual-review/page2');
fs.mkdirSync(out, { recursive: true });
const sizes = [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]];
const BASE = process.env.TORQVA_API || 'http://127.0.0.1:8000/api/torqva';
const UI = process.env.TORQVA_UI || 'http://localhost:5173';
const TOKEN = process.env.TORQVA_DEV_TOKEN || 'torqva-local-dev-token';
const AUTH = { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' };

async function apiPost(route, body) {
  const res = await fetch(BASE + route, { method: 'POST', headers: AUTH, body: body ? JSON.stringify(body) : undefined });
  if (!res.ok) throw new Error(`${route} -> HTTP ${res.status}`);
  return res.json();
}

const browser = await chromium.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const results = [];
const errors = [];

try {
  // 1. Seed a normal simulation run for clean baseline views across 5 viewports x 2 themes
  await apiPost('/simulation/start', { fault: null, severity: 0.0, inject_after_s: 900, seed: 7, setpoint_rpm: 1800 });
  await apiPost('/simulation/step', { seconds: 25 });
  await apiPost('/anomaly/analyze?mode=SIMULATION');

  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage();
    page.on('pageerror', (e) => errors.push({ theme, msg: e.message }));
    await page.addInitScript(({ selectedTheme, token }) => {
      sessionStorage.setItem('torqva.token', token);
      localStorage.setItem('torqva.mode', 'SIMULATION');
      localStorage.setItem('torqva.theme', selectedTheme);
      localStorage.setItem('torqva.navgroups', '[]');
    }, { selectedTheme: theme, token: TOKEN });
    await page.goto(`${UI}/#/diagnostics`);
    await page.waitForSelector('[data-testid="anomaly-page"]', { timeout: 30000 });
    await page.waitForSelector('[data-testid="an2-tile-score"]', { timeout: 10000 });
    for (const [width, height] of sizes) {
      await page.setViewportSize({ width, height });
      await page.waitForTimeout(250);
      const layout = await page.evaluate(() => ({
        overflow: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth,
        outside: [...document.querySelectorAll('main button,main input,main select')].filter((el) => {
          const r = el.getBoundingClientRect();
          return r.width && (r.left < -2 || r.right > innerWidth + 2);
        }).map((el) => el.getAttribute('aria-label') || el.textContent.trim().slice(0, 40)),
        hasLayerId: /\bC[1-6]\b/.test(document.querySelector('[data-testid="anomaly-page"]')?.textContent || ''),
      }));
      results.push({ theme, width, height, state: 'normal', ...layout });
      await page.screenshot({ path: path.join(out, `${theme}-normal-${width}x${height}.png`), fullPage: true });
    }
    await page.close();
  }

  // 2. Active fault & anomaly + heatmap selection + engineer detail + Copilot + historical states
  await apiPost('/simulation/start', { fault: 'imbalance', severity: 0.8, inject_after_s: 15, seed: 42, setpoint_rpm: 1800 });
  await apiPost('/simulation/step', { seconds: 22 });
  await apiPost('/anomaly/analyze?mode=SIMULATION');

  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on('pageerror', (e) => errors.push({ theme, state: 'fault', msg: e.message }));
    await page.addInitScript(({ selectedTheme, token }) => {
      sessionStorage.setItem('torqva.token', token);
      localStorage.setItem('torqva.mode', 'SIMULATION');
      localStorage.setItem('torqva.theme', selectedTheme);
      localStorage.setItem('torqva.navgroups', '[]');
    }, { selectedTheme: theme, token: TOKEN });
    await page.goto(`${UI}/#/diagnostics`);
    await page.waitForSelector('[data-testid="an2-detail"]', { timeout: 30000 });
    await page.waitForTimeout(350);

    const overflow = await page.evaluate(() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth);
    results.push({ theme, width: 1440, height: 900, state: 'active-anomaly', overflow });
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, `${theme}-active-anomaly-1440x900.png`), fullPage: true });

    if (theme === 'light') {
      await page.click('[data-testid="an2-level-engineer"]');
      await page.waitForTimeout(200);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, 'light-engineer-detail-1440x900.png'), fullPage: true });

      // Test interactive TimeSeriesChart zoom/pan/tooltip + Heatmap + Correlation + Ask Copilot
      const chartSvg = page.locator('.tq-viz-plot svg').first();
      const box = await chartSvg.boundingBox();
      if (box) {
        await page.mouse.move(box.x + box.width * 0.65, box.y + box.height * 0.5);
        await page.waitForTimeout(150);
      }
      const tipVisible = (await page.locator('.tq-viz-tip').count()) > 0;
      await page.getByRole('button', { name: 'Zoom in' }).first().click();
      await page.getByRole('button', { name: 'Reset view' }).first().click();

      const cell = page.locator('[data-testid="an2-heatmap-wrap"] [role="gridcell"]').first();
      let heatSelected = false;
      if (await cell.count()) {
        await cell.click();
        await page.waitForTimeout(150);
        heatSelected = (await page.locator('[data-testid="an2-heat-detail"]').count()) > 0;
        await page.evaluate(() => window.scrollTo(0, 0));
        await page.screenshot({ path: path.join(out, 'light-heatmap-selected-1440x900.png'), fullPage: true });
      }

      const corrCell = page.locator('[data-testid="an2-corr-wrap"] [role="gridcell"]').nth(1);
      let corrSelected = false;
      if (await corrCell.count()) {
        await corrCell.click();
        await page.waitForTimeout(150);
        corrSelected = (await page.locator('[data-testid="an2-corr-detail"]').count()) > 0;
      }

      results.push({ theme: 'light', width: 1440, height: 900, state: 'interactions', tipVisible, heatSelected, corrSelected });

      const histBtn = page.locator('[data-testid="an2-hist-run"]');
      if (await histBtn.isEnabled()) {
        await histBtn.click();
        await page.waitForSelector('[data-testid="an2-hist-result"]', { timeout: 10000 }).catch(() => {});
        await page.waitForTimeout(250);
        await page.evaluate(() => window.scrollTo(0, 0));
        await page.screenshot({ path: path.join(out, 'light-historical-1440x900.png'), fullPage: true });
      }
    }

    // Open Copilot via Ask Copilot button on an anomaly or selection so selected evidence context propagates
    const askAnom = page.locator('[data-testid="an2-detail"] button:has-text("Ask Copilot")');
    if (await askAnom.count()) await askAnom.click();
    else await page.getByRole('button', { name: 'Open TORQVA Copilot' }).click();
    await page.waitForSelector('[data-testid="copilot-panel"]');
    await page.waitForSelector('[data-testid="copilot-answer"]', { timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(250);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, `${theme}-copilot-1440x900.png`), fullPage: true });
    await page.close();
  }

  // 3. Physical disconnected state (waiting honestly + historical option)
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.on('pageerror', (e) => errors.push({ theme: 'light', state: 'physical-disconnected', msg: e.message }));
  await page.addInitScript(({ token }) => {
    sessionStorage.setItem('torqva.token', token);
    localStorage.setItem('torqva.mode', 'PHYSICAL');
    localStorage.setItem('torqva.theme', 'light');
  }, { token: TOKEN });
  await page.goto(`${UI}/#/diagnostics`);
  await page.waitForSelector('[data-testid="anomaly-page"]', { timeout: 30000 });
  await page.waitForTimeout(400);
  const physText = await page.locator('[data-testid="layer-C1"]').count();
  results.push({ theme: 'light', width: 1440, height: 900, state: 'physical-disconnected', waitingVisible: physText > 0 });
  await page.screenshot({ path: path.join(out, 'light-physical-disconnected-1440x900.png'), fullPage: true });
  await page.close();
} finally {
  await browser.close();
}

fs.writeFileSync(path.join(out, 'results.json'), JSON.stringify({ results, errors }, null, 2));
console.log(JSON.stringify({ screenshots: fs.readdirSync(out).filter((f) => f.endsWith('.png')).length, results, errors }, null, 2));
