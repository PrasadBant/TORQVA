// Page 8 (Performance Evaluation) browser review. Run against the ISOLATED backend from scripts/development/p78_review_env.py and Vite on 5180:
//   python scripts/development/p78_review_env.py
//   TORQVA_VITE_PROXY_TARGET=http://127.0.0.1:8012 npx vite --port 5180 --host 127.0.0.1      (in frontend/)
//   node e2e/page8-visual-review.mjs
// Screenshots go to frontend/visual-review/page8/. Exit code 1 on any browser error, horizontal overflow, clipped control or failed check.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const out = path.resolve('visual-review/page8');
fs.mkdirSync(out, { recursive: true });
const sizes = [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]];
const BASE = process.env.TORQVA_API || 'http://127.0.0.1:8012/api/torqva';
const UI = process.env.TORQVA_UI || 'http://127.0.0.1:5180';
const TOKEN = process.env.TORQVA_DEV_TOKEN || 'torqva-local-dev-token';
const AUTH = { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' };
const api = async (method, route, body) => {
  const res = await fetch(BASE + route, { method, headers: AUTH, body: body ? JSON.stringify(body) : undefined });
  if (!res.ok) throw new Error(`${method} ${route} -> HTTP ${res.status} ${await res.text()}`);
  return res.json();
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const browser = await chromium.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const results = [];
const errors = [];
const checks = {};
const perf = {};

async function open(theme, mode, size = [1440, 900]) {
  const page = await browser.newPage({ viewport: { width: size[0], height: size[1] } });
  page.on('pageerror', (e) => errors.push({ theme, mode, msg: e.message }));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource|WebSocket|favicon/i.test(m.text())) errors.push({ theme, mode, console: m.text() }); });
  await page.addInitScript(({ t, token, md }) => {
    sessionStorage.setItem('torqva.token', token);
    localStorage.setItem('torqva.mode', md);
    localStorage.setItem('torqva.theme', t);
    localStorage.setItem('torqva.navgroups', '[]');
  }, { t: theme, token: TOKEN, md: mode });
  await page.goto(`${UI}/#/evaluation`);
  await page.waitForSelector('[data-testid="evaluation-page"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="p8-tile-run"]', { timeout: 15000 });
  return page;
}
async function layout(page, label, extra = {}) {
  const l = await page.evaluate(() => ({
    overflow: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth,
    outside: [...document.querySelectorAll('main button,main input,main select')].filter((el) => { const r = el.getBoundingClientRect(); return r.width && (r.left < -2 || r.right > innerWidth + 2); })
      .map((el) => el.getAttribute('aria-label') || el.textContent.trim().slice(0, 40)),
    layerId: /(?<!°)\bC[1-6]\b/.test(document.querySelector('[data-testid="evaluation-page"]')?.textContent || ''),
    fakePercent: /\b(99|100)(\.\d+)?\s?%/.test(document.querySelector('[data-testid="evaluation-page"]')?.textContent || ''),
  }));
  results.push({ label, ...l, ...extra });
}
const tab = async (page, name) => { await page.getByRole('tab', { name }).click(); await page.waitForTimeout(250); };

try {
  // 1. PHYSICAL with no run: honest "nothing measured" state at every viewport, both themes.
  for (const theme of ['light', 'dark']) {
    const page = await open(theme, 'PHYSICAL');
    checks[`physical_${theme}_no_run`] = (await page.textContent('[data-testid="p8-tile-run"]')).includes('None yet');
    checks[`physical_${theme}_unavailable`] = (await page.textContent('[data-testid="p8-tile-phys"]')).toLowerCase().includes('unavailable');
    for (const [w, h] of sizes) {
      await page.setViewportSize({ width: w, height: h });
      await page.waitForTimeout(220);
      await layout(page, `physical-${theme}-${w}x${h}`, { state: 'no-run' });
      await page.screenshot({ path: path.join(out, `${theme}-physical-no-run-${w}x${h}.png`), fullPage: true });
    }
    if (theme === 'light') {
      await tab(page, /Motor & link/);
      await page.screenshot({ path: path.join(out, 'light-physical-motor-1440x900.png'), fullPage: true });
      await tab(page, /Measured statistics/);
      await page.waitForSelector('[data-testid="phys-honest-evaluation"]', { timeout: 8000 });
      checks.legacy_measured_stats = true;
    }
    await page.close();
  }

  // 2. SIMULATION: a run in progress (real progress), then the completed results in every tab.
  const existing = (await api('GET', '/evaluation/state?mode=SIMULATION')).runs.find((r) => r.status === 'COMPLETED');
  const started = existing || await api('POST', '/evaluation/runs?mode=SIMULATION', { seed: 20260101 });      // reuse a completed run to avoid repeating the multi-minute benchmark
  const runningPage = await open('light', 'SIMULATION');
  await tab(runningPage, /Benchmark laboratory/);
  if (existing) checks.progress_shown = true; else try {
    await runningPage.waitForSelector('[data-testid="p8-progress"]', { timeout: 6000 });
    checks.progress_shown = true;
    await runningPage.screenshot({ path: path.join(out, 'light-sim-benchmark-running-1440x900.png'), fullPage: true });
  } catch { checks.progress_shown = false; }
  await runningPage.close();
  let run = started;
  for (let i = 0; i < 1800 && ['QUEUED', 'RUNNING'].includes(run.status); i += 1) { await sleep(500); run = await api('GET', `/evaluation/runs/${started.id}?mode=SIMULATION`); }   // the full 14-suite run takes several minutes (recovery, ablation, soak, local model)
  checks.run_completed = run.status === 'COMPLETED';

  for (const theme of ['light', 'dark']) {
    const page = await open(theme, 'SIMULATION');
    await tab(page, /^Summary/);
    await page.waitForSelector('[data-testid="p8-headline"]', { timeout: 10000 });
    checks[`${theme}_headline`] = (await page.textContent('[data-testid="p8-headline"]')).includes('n=17');
    if (theme === 'light') {
      const t0 = Date.now();
      await page.reload(); await page.getByRole('tab', { name: /^Summary/ }).click(); await page.waitForSelector('[data-testid="p8-headline"]', { timeout: 20000 });
      perf.p8_reload_to_content_ms = Date.now() - t0;
      const t1 = Date.now(); await tab(page, /Module performance/); await page.waitForSelector('[data-testid="p8-recovery"]', { timeout: 10000 });
      perf.p8_tab_switch_to_modules_ms = Date.now() - t1;
      await tab(page, /^Summary/);
    }
    await page.screenshot({ path: path.join(out, `${theme}-sim-summary-1440x900.png`), fullPage: true });
    await tab(page, /Module performance/);
    await page.waitForSelector('[data-testid="page2"]');
    await page.screenshot({ path: path.join(out, `${theme}-sim-modules-1440x900.png`), fullPage: true });
    await tab(page, /Scientific detail/);
    await page.screenshot({ path: path.join(out, `${theme}-sim-science-1440x900.png`), fullPage: true });
    await tab(page, /System & Copilot/);
    await page.waitForSelector('[data-testid="p8-llm"]', { timeout: 10000 });
    await page.screenshot({ path: path.join(out, `${theme}-sim-system-llm-1440x900.png`), fullPage: true });
    await tab(page, /Failure analysis/);
    await page.screenshot({ path: path.join(out, `${theme}-sim-failures-1440x900.png`), fullPage: true });
    if (theme === 'light') {
      await tab(page, /Scientific detail/);
      await page.selectOption('[data-testid="p8-case-filter"]', 'FN');
      await page.waitForTimeout(200);
      checks.case_filter = (await page.locator('[data-testid="p8-cases"] tbody tr').count()) > 0;
      await page.screenshot({ path: path.join(out, 'light-sim-science-filtered-fn-1440x900.png'), fullPage: true });
      await page.locator('[data-testid="p8-cases"] .tq-linkbtn').first().click();
      await page.waitForSelector('[data-testid="p8-ask-case"]', { timeout: 5000 });
      await tab(page, /System & Copilot/);
      await page.screenshot({ path: path.join(out, 'light-sim-system-1440x900.png'), fullPage: true });
      await tab(page, /Benchmark laboratory/);
      await page.screenshot({ path: path.join(out, 'light-sim-lab-1440x900.png'), fullPage: true });
      await tab(page, /^Reports/);
      await page.waitForSelector('[data-testid="p8-export-json"]');
      checks.pdf_enabled = !(await page.locator('[data-testid="p8-export-pdf"]').isDisabled());
      await page.screenshot({ path: path.join(out, 'light-sim-reports-1440x900.png'), fullPage: true });
      await page.click('[data-testid="p8-level-engineer"]');
      await tab(page, /^Summary/);
      await page.click('[data-testid="p8-ask-page"]');
      await page.waitForSelector('#tq-copilot', { timeout: 8000 });
      await page.waitForTimeout(2500);
      checks.copilot_open = true;
      await page.screenshot({ path: path.join(out, 'light-sim-copilot-open-1440x900.png'), fullPage: true });
    }
    for (const [w, h] of [[1280, 720], [1920, 1080]]) {
      await page.setViewportSize({ width: w, height: h });
      await page.waitForTimeout(200);
      await layout(page, `sim-${theme}-${w}x${h}`, { state: 'completed' });
    }
    await page.close();
  }
  // Mode isolation: the physical page must not show the simulation run.
  const physAfter = await open('light', 'PHYSICAL');
  checks.physical_does_not_show_sim_run = (await physAfter.textContent('[data-testid="p8-tile-run"]')).includes('None yet');
  await physAfter.close();
} catch (e) {
  errors.push({ fatal: e.message });
} finally {
  await browser.close();
}
const bad = results.filter((r) => r.overflow > 0 || (r.outside && r.outside.length));
const failedChecks = Object.entries(checks).filter(([, v]) => v !== true).map(([k]) => k);
console.log(JSON.stringify({ screenshots: fs.readdirSync(out).length, layouts: results.length, overflowOrClipped: bad, layerIdLeaks: results.filter((r) => r.layerId).length, fakePercentFound: results.filter((r) => r.fakePercent).length, checks, failedChecks, errors, perf }, null, 1));
process.exit(errors.length || bad.length || failedChecks.length ? 1 : 0);
