import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const out = path.resolve('visual-review/page6');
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
  // 1. Passive monitoring waiting state across 5 viewports x 2 themes
  await apiPost('/simulation/start', { fault: null, severity: 0.0, inject_after_s: 900, seed: 7, setpoint_rpm: 1800 });
  await apiPost('/simulation/step', { seconds: 25 });
  await apiPost('/anomaly/analyze?mode=SIMULATION');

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
    await page.goto(`${UI}/#/recovery`);
    await page.waitForSelector('[data-testid="recovery-page"]', { timeout: 30000 });
    await page.waitForSelector('[data-testid="rec6-tile-verdict"]', { timeout: 10000 });

    for (const [width, height] of sizes) {
      await page.setViewportSize({ width, height });
      await page.waitForTimeout(220);
      const layout = await page.evaluate(() => {
        const txt = document.querySelector('[data-testid="recovery-page"]')?.textContent || '';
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
      results.push({ theme, width, height, state: 'waiting', ...layout });
      await page.screenshot({ path: path.join(out, `${theme}-waiting-${width}x${height}.png`), fullPage: true });
    }
    await page.close();
  }

  // 2. Active fault -> Page 2/3/4/5 -> recorded intervention -> post window verification + interactive charts/heatmap/tabs/Copilot
  await apiPost('/simulation/start', { fault: 'overload', severity: 0.9, inject_after_s: 5, seed: 42, setpoint_rpm: 2400 });
  await apiPost('/simulation/step', { seconds: 35 });
  await apiPost('/anomaly/analyze?mode=SIMULATION');
  await apiPost('/prediction/generate?mode=SIMULATION&horizon_s=120');
  await apiPost('/investigation/run?mode=SIMULATION', { method: 'multisensor_dependency', objective: 'Diagnose overload prior to recovery intervention' });
  await apiPost('/recommendations/interventions?mode=SIMULATION', {
    category: 'simulation_corrective_action',
    action_description: 'Simulated shaft drag inspection and speed load relief intervention',
    intended_result: 'Stabilize motor current and verify recovery criteria across sustained window',
  });
  await apiPost('/simulation/step', { seconds: 50 });
  await apiPost('/anomaly/analyze?mode=SIMULATION');
  await apiPost('/recovery/verify?mode=SIMULATION', { custom_label: 'Visual review post-window verification' });

  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on('pageerror', (e) => errors.push({ theme, state: 'evaluated', msg: e.message }));
    await page.addInitScript(({ selectedTheme, token }) => {
      sessionStorage.setItem('torqva.token', token);
      localStorage.setItem('torqva.mode', 'SIMULATION');
      localStorage.setItem('torqva.theme', selectedTheme);
      localStorage.setItem('torqva.navgroups', '[]');
    }, { selectedTheme: theme, token: TOKEN });
    await page.goto(`${UI}/#/recovery`);
    await page.waitForSelector('[data-testid="recovery-page"]', { timeout: 30000 });
    await page.waitForSelector('[data-testid="rec6-criteria-list"]', { timeout: 12000 });
    await page.waitForTimeout(300);

    const overflow = await page.evaluate(() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth);
    results.push({ theme, width: 1440, height: 900, state: 'evaluated', overflow });
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, `${theme}-evaluated-1440x900.png`), fullPage: true });

    if (theme === 'light') {
      // Interactive signal switch, criterion inspect, heatmap cell click, Engineer table, Report & Handover tabs
      await page.click('[data-testid="rec6-sig-rpm"]');
      await page.waitForTimeout(150);

      let critSelected = false;
      const firstCrit = page.locator('[data-testid^="rec6-crit-CRIT-"]').first();
      if (await firstCrit.count()) {
        await firstCrit.click();
        await page.waitForTimeout(150);
        critSelected = (await page.locator('[data-testid="rec6-crit-detail"]').count()) > 0;
      }

      let matrixSelected = false;
      const cell = page.locator('[data-testid="rec6-heatmap"] [role="gridcell"]').first();
      if (await cell.count()) {
        await cell.click();
        await page.waitForTimeout(150);
        matrixSelected = (await page.locator('[data-testid="rec6-matrix-detail"]').count()) > 0;
      }

      await page.click('[data-testid="rec6-level-engineer"]');
      await page.waitForSelector('[data-testid="rec6-engineer-stats"]', { timeout: 5000 });

      let windowTested = false;
      if (await page.locator('[data-testid="rec6-win-start"]').count()) {
        await page.fill('[data-testid="rec6-win-start"]', '45');
        await page.fill('[data-testid="rec6-win-end"]', '80');
        await page.click('[data-testid="rec6-win-apply"]');
        await page.waitForSelector('[data-testid="rec6-win-reset"]', { timeout: 6000 });
        windowTested = true;
        await page.click('[data-testid="rec6-win-reset"]');
        await page.waitForTimeout(200);
      }

      const zoomInBtn = page.locator('button[aria-label*="Zoom in"], button[title*="Zoom in"]').first();
      const resetZoomBtn = page.locator('button[aria-label*="Reset zoom"], button[title*="Reset"]').first();
      let chartZoomTested = false;
      if (await zoomInBtn.count()) {
        await zoomInBtn.click();
        if (await resetZoomBtn.count()) await resetZoomBtn.click();
        chartZoomTested = true;
      }

      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, 'light-engineer-interactive-1440x900.png'), fullPage: true });

      await page.getByRole('tab', { name: /Auditable Recovery Report/ }).click();
      await page.waitForSelector('[data-testid="rec6-report-pre"]', { timeout: 5000 });
      await page.getByRole('tab', { name: /Page 7 Learning Evidence Handover/ }).click();
      await page.waitForSelector('[data-testid="rec6-p7-handover"]', { timeout: 5000 });
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.waitForTimeout(180);
      await page.screenshot({ path: path.join(out, 'light-p7-handover-1440x900.png'), fullPage: true });

      results.push({ theme: 'light', width: 1440, height: 900, state: 'interactions', critSelected, matrixSelected, windowTested, chartZoomTested });
    }

    // Open Contextual Copilot on criterion or overview
    const askCrit = page.locator('[data-testid="rec6-ask-crit"]').first();
    if (await askCrit.count()) {
      await askCrit.click();
    } else {
      await page.locator('[data-testid="recovery-page"]').locator('..').locator('button:has-text("Ask Copilot")').first().click().catch(() => {});
    }
    await page.waitForSelector('[data-testid="copilot-panel"]', { timeout: 10000 }).catch(() => {});
    await page.waitForFunction(() => {
      const msgs = document.querySelectorAll('[data-testid="copilot-answer"]');
      return msgs.length > 0 && msgs[msgs.length - 1].textContent.trim().length > 25;
    }, null, { timeout: 45000 }).catch(() => {});
    await page.waitForTimeout(250);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, `${theme}-copilot-1440x900.png`), fullPage: true });
    await page.close();
  }

  // 3. Disconnected physical state (honest waiting state + zero writes + layer-C5 marker)
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.on('pageerror', (e) => errors.push({ theme: 'light', state: 'physical-disconnected', msg: e.message }));
  await page.addInitScript(({ token }) => {
    sessionStorage.setItem('torqva.token', token);
    localStorage.setItem('torqva.mode', 'PHYSICAL');
    localStorage.setItem('torqva.theme', 'light');
  }, { token: TOKEN });
  await page.goto(`${UI}/#/recovery`);
  await page.waitForSelector('[data-testid="recovery-page"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="layer-C5"]', { timeout: 10000 });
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
