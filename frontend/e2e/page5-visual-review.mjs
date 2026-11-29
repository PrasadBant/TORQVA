import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const out = path.resolve('visual-review/page5');
fs.mkdirSync(out, { recursive: true });
const sizes = [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]];
const BASE = process.env.TORQVA_API || 'http://127.0.0.1:8012/api/torqva';
const UI = process.env.TORQVA_UI || 'http://127.0.0.1:5180';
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
  // 1. Supported normal simulation run across 5 viewports x 2 themes
  await apiPost('/simulation/start', { fault: null, severity: 0.0, inject_after_s: 900, seed: 7, setpoint_rpm: 1800 });
  await apiPost('/simulation/step', { seconds: 25 });
  await apiPost('/anomaly/analyze?mode=SIMULATION');
  await apiPost('/prediction/generate?mode=SIMULATION&horizon_s=60');
  await apiPost('/investigation/run?mode=SIMULATION', { objective: 'Initial normal review' });

  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage();
    page.on('pageerror', (e) => { console.error('PAGEERROR', e.message); errors.push({ theme, msg: e.message }); });
    page.on('console', (m) => { if (m.type() === 'error') console.error('CONSOLE_ERR', m.text()); });
    await page.addInitScript(({ selectedTheme, token }) => {
      sessionStorage.setItem('torqva.token', token);
      localStorage.setItem('torqva.mode', 'SIMULATION');
      localStorage.setItem('torqva.theme', selectedTheme);
      localStorage.setItem('torqva.navgroups', '[]');
    }, { selectedTheme: theme, token: TOKEN });
    await page.goto(`${UI}/#/tests`);
    await page.waitForSelector('[data-testid="investigation-page"]', { timeout: 30000 });
    await page.waitForSelector('[data-testid="inv5-hypothesis-list"]', { timeout: 10000 }).catch(async (err) => {
      console.error('DEBUG_TEXT:', (await page.locator('[data-testid="investigation-page"]').textContent()).slice(0, 600));
      throw err;
    });
    for (const [width, height] of sizes) {
      await page.setViewportSize({ width, height });
      await page.waitForTimeout(220);
      const layout = await page.evaluate(() => {
        const txt = document.querySelector('[data-testid="investigation-page"]')?.textContent || '';
        const matches = (txt.match(/(?<!°)\bC[1-6]\b/g) || []);
        return {
          overflow: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth,
          outside: [...document.querySelectorAll('main button,main input,main select')].filter((el) => {
            const r = el.getBoundingClientRect();
            return r.width && (r.left < -2 || r.right > innerWidth + 2);
          }).map((el) => el.getAttribute('aria-label') || el.textContent.trim().slice(0, 40)),
          hasLayerId: matches.length > 0,
        };
      });
      results.push({ theme, width, height, state: 'normal', ...layout });
      await page.screenshot({ path: path.join(out, `${theme}-normal-${width}x${height}.png`), fullPage: true });
    }
    await page.close();
  }

  // 2. Active fault (overload) -> competing hypotheses, fault knowledge graph selection, matrix cell, sim experiment T1, observation, Engineer details, Copilot
  await apiPost('/simulation/start', { fault: 'overload', severity: 1.0, inject_after_s: 5, seed: 42, setpoint_rpm: 2400 });
  await apiPost('/simulation/step', { seconds: 55 });
  await apiPost('/anomaly/analyze?mode=SIMULATION');
  await apiPost('/prediction/generate?mode=SIMULATION&horizon_s=120');
  await apiPost('/investigation/run?mode=SIMULATION', { method: 'multisensor_dependency', objective: 'Investigate simulated overload' });

  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on('pageerror', (e) => errors.push({ theme, state: 'fault', msg: e.message }));
    await page.addInitScript(({ selectedTheme, token }) => {
      sessionStorage.setItem('torqva.token', token);
      localStorage.setItem('torqva.mode', 'SIMULATION');
      localStorage.setItem('torqva.theme', selectedTheme);
      localStorage.setItem('torqva.navgroups', '[]');
    }, { selectedTheme: theme, token: TOKEN });
    await page.goto(`${UI}/#/tests`);
    await page.waitForSelector('[data-testid="investigation-page"]', { timeout: 30000 });
    await page.waitForSelector('[data-testid="inv5-hypothesis-list"]', { timeout: 10000 }).catch(async (err) => {
      console.error('DEBUG_TEXT:', (await page.locator('[data-testid="investigation-page"]').textContent()).slice(0, 600));
      throw err;
    });
    await page.waitForTimeout(300);

    const overflow = await page.evaluate(() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth);
    results.push({ theme, width: 1440, height: 900, state: 'active-fault', overflow });
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, `${theme}-active-fault-1440x900.png`), fullPage: true });

    if (theme === 'light') {
      // Knowledge graph node click + Matrix click + Engineer view + Observation + Sim Experiment T1
      let graphNodeSelected = false;
      const gnode = page.locator('[data-testid^="inv5-node-"]').first();
      if (await gnode.count()) {
        await gnode.click();
        await page.waitForTimeout(150);
        graphNodeSelected = (await page.locator('[data-testid="inv5-graph-selection"]').count()) > 0;
      }

      let matrixSelected = false;
      const cell = page.locator('[data-testid="inv5-evidence-matrix"] [role="gridcell"]').first();
      if (await cell.count()) {
        await cell.click();
        await page.waitForTimeout(150);
        matrixSelected = (await page.locator('[data-testid="inv5-matrix-cell-detail"]').count()) > 0;
      }

      await page.click('[data-testid="inv5-level-engineer"]');
      await page.waitForSelector('[data-testid="inv5-engineer-detail"]', { timeout: 5000 });

      await page.getByRole('tab', { name: /Operator Observations/ }).click();
      await page.fill('[data-testid="inv5-obs-input"]', 'Inspecting shaft drag and housing heat buildup');
      await page.click('[data-testid="inv5-obs-submit"]');
      await page.waitForSelector('[data-testid="inv5-obs-list"]', { timeout: 8000 });

      await page.getByRole('tab', { name: /Simulation Diagnostic Experiments/ }).click();
      await page.click('[data-testid="inv5-exp-run"]');
      await page.waitForSelector('[data-testid="inv5-exp-result"]', { timeout: 15000 });

      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, 'light-engineer-interactive-1440x900.png'), fullPage: true });
      results.push({ theme: 'light', width: 1440, height: 900, state: 'interactions', graphNodeSelected, matrixSelected });
    }

    // Open Contextual Copilot on selected hypothesis
    const askBtn = page.locator('[data-testid="inv5-ask-hyp"]').first();
    if (await askBtn.count()) await askBtn.click();
    await page.waitForSelector('[data-testid="copilot-panel"]');
    await page.waitForFunction(() => {
      const msgs = document.querySelectorAll('[data-testid="copilot-answer"]');
      return msgs.length > 0 && msgs[msgs.length - 1].textContent.trim().length > 35;
    }, null, { timeout: 22000 }).catch(() => {});
    await page.waitForTimeout(250);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, `${theme}-copilot-1440x900.png`), fullPage: true });
    await page.close();
  }

  // 3. Disconnected physical state
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.on('pageerror', (e) => errors.push({ theme: 'light', state: 'physical-disconnected', msg: e.message }));
  await page.addInitScript(({ token }) => {
    sessionStorage.setItem('torqva.token', token);
    localStorage.setItem('torqva.mode', 'PHYSICAL');
    localStorage.setItem('torqva.theme', 'light');
  }, { token: TOKEN });
  await page.goto(`${UI}/#/tests`);
  await page.waitForSelector('[data-testid="investigation-page"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="layer-C4"]', { timeout: 10000 });
  await page.waitForTimeout(250);
  const physOverflow = await page.evaluate(() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth);
  results.push({ theme: 'light', width: 1440, height: 900, state: 'physical-disconnected', overflow: physOverflow });
  await page.screenshot({ path: path.join(out, 'light-physical-disconnected-1440x900.png'), fullPage: true });
  await page.close();
} finally {
  await browser.close();
}

fs.writeFileSync(path.join(out, 'results.json'), JSON.stringify({ results, errors }, null, 2));
console.log(JSON.stringify({ screenshots: fs.readdirSync(out).filter((f) => f.endsWith('.png')).length, results, errors }, null, 2));
