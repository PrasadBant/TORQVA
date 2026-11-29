import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const out = path.resolve('visual-review/page3');
fs.mkdirSync(out, { recursive: true });
const sizes = [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]];
const BASE = process.env.TORQVA_API || 'http://127.0.0.1:8011/api/torqva';
const UI = process.env.TORQVA_UI || 'http://127.0.0.1:5179';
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
  // 1. Seed a normal simulation run for baseline views across 5 viewports x 2 themes
  await apiPost('/simulation/start', { fault: null, severity: 0.0, inject_after_s: 900, seed: 7, setpoint_rpm: 1800 });
  await apiPost('/simulation/step', { seconds: 30 });
  await apiPost('/anomaly/analyze?mode=SIMULATION');
  await apiPost('/prediction/generate?mode=SIMULATION&horizon_s=60');

  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage();
    page.on('pageerror', (e) => errors.push({ theme, msg: e.message }));
    await page.addInitScript(({ selectedTheme, token }) => {
      sessionStorage.setItem('torqva.token', token);
      localStorage.setItem('torqva.mode', 'SIMULATION');
      localStorage.setItem('torqva.theme', selectedTheme);
      localStorage.setItem('torqva.navgroups', '[]');
    }, { selectedTheme: theme, token: TOKEN });
    await page.goto(`${UI}/#/predictions`);
    await page.waitForSelector('[data-testid="prediction-page"]', { timeout: 30000 });
    await page.waitForSelector('[data-testid="pr3-tile-state"]', { timeout: 10000 });
    for (const [width, height] of sizes) {
      await page.setViewportSize({ width, height });
      await page.waitForTimeout(250);
      const layout = await page.evaluate(() => {
        const txt = document.querySelector('[data-testid="prediction-page"]')?.textContent || '';
        const matches = (txt.match(/(?<!°)\bC[1-6]\b/g) || []);
        return {
          overflow: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth,
          outside: [...document.querySelectorAll('main button,main input,main select')].filter((el) => {
            const r = el.getBoundingClientRect();
            return r.width && (r.left < -2 || r.right > innerWidth + 2);
          }).map((el) => el.getAttribute('aria-label') || el.textContent.trim().slice(0, 40)),
          hasLayerId: matches.length > 0,
          layerMatches: matches,
        };
      });
      results.push({ theme, width, height, state: 'normal', ...layout });
      await page.screenshot({ path: path.join(out, `${theme}-normal-${width}x${height}.png`), fullPage: true });
    }
    await page.close();
  }

  // 2. Active fault & prediction warning + What-If + Heatmap selection + Engineer detail + Verification + Copilot + Charts
  await apiPost('/simulation/start', { fault: 'imbalance', severity: 0.9, inject_after_s: 12, seed: 42, setpoint_rpm: 2400 });
  await apiPost('/simulation/step', { seconds: 35 });
  await apiPost('/anomaly/analyze?mode=SIMULATION');
  await apiPost('/prediction/generate?mode=SIMULATION&horizon_s=120');
  // Advance slightly so earliest stored forecasts get chronological verification
  await apiPost('/simulation/step', { seconds: 10 });
  await apiPost('/prediction/generate?mode=SIMULATION&horizon_s=120');

  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on('pageerror', (e) => errors.push({ theme, state: 'fault', msg: e.message }));
    await page.addInitScript(({ selectedTheme, token }) => {
      sessionStorage.setItem('torqva.token', token);
      localStorage.setItem('torqva.mode', 'SIMULATION');
      localStorage.setItem('torqva.theme', selectedTheme);
      localStorage.setItem('torqva.navgroups', '[]');
    }, { selectedTheme: theme, token: TOKEN });
    await page.goto(`${UI}/#/predictions`);
    await page.waitForSelector('[data-testid="prediction-page"]', { timeout: 30000 });
    await page.waitForSelector('[data-testid="pr3-wf-run"]', { timeout: 10000 });
    await page.waitForTimeout(350);

    const overflow = await page.evaluate(() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth);
    results.push({ theme, width: 1440, height: 900, state: 'active-forecast', overflow });
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, `${theme}-active-forecast-1440x900.png`), fullPage: true });

    if (theme === 'light') {
      // Run What-If comparison
      await page.click('[data-testid="pr3-wf-run"]');
      await page.waitForSelector('[data-testid="pr3-wf-table"]', { timeout: 10000 });
      await page.waitForTimeout(250);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, 'light-whatif-comparison-1440x900.png'), fullPage: true });

      // Click risk heatmap cell
      const cell = page.locator('[data-testid="pr3-heatmap-wrap"] [role="gridcell"]').first();
      let heatSelected = false;
      if (await cell.count()) {
        await cell.click();
        await page.waitForTimeout(150);
        heatSelected = (await page.locator('[data-testid="pr3-heat-detail"]').count()) > 0;
      }

      // Switch to Engineer disclosure
      await page.click('[data-testid="pr3-level-engineer"]');
      await page.waitForTimeout(200);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, 'light-engineer-detail-1440x900.png'), fullPage: true });

      // Test interactive TimeSeriesChart zoom/pan/tooltip + CSV/SVG export buttons
      const chartSvg = page.locator('.tq-viz-plot svg').first();
      await chartSvg.scrollIntoViewIfNeeded();
      await page.waitForTimeout(100);
      const box = await chartSvg.boundingBox();
      if (box) {
        await page.mouse.move(box.x + box.width * 0.7, box.y + box.height * 0.5);
        await page.waitForTimeout(200);
      }
      const tipVisible = (await page.locator('.tq-viz-tip').count()) > 0;
      await page.getByRole('button', { name: 'Zoom in' }).first().click();
      await page.getByRole('button', { name: 'Reset view' }).first().click();
      const hasCsv = (await page.getByRole('button', { name: /Export CSV/i }).count()) > 0;
      const hasSvg = (await page.getByRole('button', { name: /Export SVG/i }).count()) > 0;

      // Historical session backtest
      const selBt = page.locator('[data-testid="pr3-bt-select"]');
      const opts = await selBt.locator('option').count();
      let backtestRan = false;
      if (opts > 1) {
        const val = await selBt.locator('option').nth(1).getAttribute('value');
        if (val) {
          await selBt.selectOption(val);
          await page.click('[data-testid="pr3-bt-run"]');
          await page.waitForSelector('[data-testid="pr3-bt-result"]', { timeout: 10000 }).catch(() => {});
          backtestRan = (await page.locator('[data-testid="pr3-bt-result"]').count()) > 0;
        }
      }

      results.push({ theme: 'light', width: 1440, height: 900, state: 'interactions', tipVisible, heatSelected, hasCsv, hasSvg, backtestRan });
    }

    // Click a point on the trajectory chart so Ask Copilot is enabled with forecast context in both themes
    const plotSvg = page.locator('.tq-viz-plot svg').first();
    await plotSvg.scrollIntoViewIfNeeded();
    const pBox = await plotSvg.boundingBox();
    if (pBox) {
      await page.mouse.click(pBox.x + pBox.width * 0.65, pBox.y + pBox.height * 0.5);
      await page.waitForTimeout(150);
    }
    const askBtn = page.locator('[data-testid="prediction-page"] button:has-text("Ask Copilot"):enabled').first();
    if (await askBtn.count()) await askBtn.click();
    else await page.getByRole('button', { name: 'Open TORQVA Copilot' }).click();
    await page.waitForSelector('[data-testid="copilot-panel"]');
    await page.waitForFunction(() => {
      const msgs = document.querySelectorAll('[data-testid="copilot-answer"]');
      return msgs.length > 0 && msgs[msgs.length - 1].textContent.trim().length > 35;
    }, null, { timeout: 22000 }).catch(() => {});
    await page.waitForTimeout(300);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, `${theme}-copilot-1440x900.png`), fullPage: true });
    await page.close();
  }

  // 3. Physical disconnected state (waiting honestly + layer-C2 + historical backtest)
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.on('pageerror', (e) => errors.push({ theme: 'light', state: 'physical-disconnected', msg: e.message }));
  await page.addInitScript(({ token }) => {
    sessionStorage.setItem('torqva.token', token);
    localStorage.setItem('torqva.mode', 'PHYSICAL');
    localStorage.setItem('torqva.theme', 'light');
  }, { token: TOKEN });
  await page.goto(`${UI}/#/predictions`);
  await page.waitForSelector('[data-testid="prediction-page"]', { timeout: 30000 });
  await page.waitForTimeout(400);
  const physText = await page.locator('[data-testid="layer-C2"]').count();
  results.push({ theme: 'light', width: 1440, height: 900, state: 'physical-disconnected', waitingVisible: physText > 0 });
  await page.screenshot({ path: path.join(out, 'light-physical-disconnected-1440x900.png'), fullPage: true });
  await page.close();
} finally {
  await browser.close();
}

fs.writeFileSync(path.join(out, 'results.json'), JSON.stringify({ results, errors }, null, 2));
console.log(JSON.stringify({ screenshots: fs.readdirSync(out).filter((f) => f.endsWith('.png')).length, results, errors }, null, 2));
