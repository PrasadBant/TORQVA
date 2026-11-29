// Page 7 (Continuous Intelligence) browser review. Run against the ISOLATED backend from scripts/development/p78_review_env.py (synthetic fixture
// recordings, throw-away state) and a Vite server on 5180:
//   python scripts/development/p78_review_env.py
//   TORQVA_VITE_PROXY_TARGET=http://127.0.0.1:8012 npx vite --port 5180 --host 127.0.0.1      (in frontend/)
//   node e2e/page7-visual-review.mjs
// Screenshots go to frontend/visual-review/page7/. Exit code 1 if any browser error, horizontal overflow or clipped control is found.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const out = path.resolve('visual-review/page7');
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
  await page.goto(`${UI}/#/learning`);
  await page.waitForSelector('[data-testid="learning-page"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="p7-tile-ready"]', { timeout: 15000 });
  return page;
}
async function layout(page, label, extra = {}) {
  const l = await page.evaluate(() => ({
    overflow: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth,
    outside: [...document.querySelectorAll('main button,main input,main select')].filter((el) => { const r = el.getBoundingClientRect(); return r.width && (r.left < -2 || r.right > innerWidth + 2); })
      .map((el) => el.getAttribute('aria-label') || el.textContent.trim().slice(0, 40)),
    layerId: /(?<!°)\bC[1-6]\b/.test(document.querySelector('[data-testid="learning-page"]')?.textContent || ''),
  }));
  results.push({ label, ...l, ...extra });
  return l;
}
const tab = async (page, name) => { await page.getByRole('tab', { name }).click(); await page.waitForTimeout(250); };

try {
  // 1. PHYSICAL: honest "insufficient evidence" state, every viewport, both themes.
  for (const theme of ['light', 'dark']) {
    const page = await open(theme, 'PHYSICAL');
    checks[`physical_${theme}_ready`] = (await page.textContent('[data-testid="p7-tile-ready"]')).toLowerCase().includes('insufficient');
    for (const [w, h] of sizes) {
      await page.setViewportSize({ width: w, height: h });
      await page.waitForTimeout(220);
      await layout(page, `physical-${theme}-${w}x${h}`, { state: 'insufficient-evidence' });
      await page.screenshot({ path: path.join(out, `${theme}-physical-insufficient-${w}x${h}.png`), fullPage: true });
    }
    if (theme === 'light') {
      await tab(page, /Evidence/);
      await page.locator('[role="gridcell"]').first().click();
      await page.waitForSelector('[data-testid="p7-why"]', { timeout: 5000 });
      checks.physical_why_panel = (await page.textContent('[data-testid="p7-why"]')).includes('VERIFIED_PHYSICAL');
      await page.screenshot({ path: path.join(out, 'light-physical-evidence-why-1440x900.png'), fullPage: true });
      await tab(page, /Datasets & training/);
      await page.click('[data-testid="p7-build-dataset"]');
      await page.waitForSelector('[data-testid="p7-notice"]', { timeout: 8000 });
      checks.physical_dataset_refused = (await page.textContent('[data-testid="p7-notice"]')).includes('at least 4');
      await page.screenshot({ path: path.join(out, 'light-physical-dataset-refused-1440x900.png'), fullPage: true });
      await tab(page, /Drift/);
      checks.physical_drift_unavailable = (await page.textContent('[data-testid="p7-drift-card"]')).includes('Unavailable') || (await page.textContent('[data-testid="p7-drift-card"]')).includes('UNAVAILABLE');
      await page.screenshot({ path: path.join(out, 'light-physical-drift-1440x900.png'), fullPage: true });
    }
    await page.close();
  }

  // 2. SIMULATION research with isolated synthetic fixtures: dataset -> training -> compare -> shadow -> activate.
  const ds = await api('POST', '/continuous/datasets?mode=SIMULATION', { task: 'healthy_reference' });
  checks.dataset_ready = ds.status === 'READY';
  const job = await api('POST', '/continuous/training?mode=SIMULATION', { dataset_id: ds.id });
  let j = job;
  for (let i = 0; i < 80 && ['QUEUED', 'RUNNING'].includes(j.status); i += 1) { await sleep(250); j = await api('GET', `/continuous/jobs/${job.id}?mode=SIMULATION`); }
  checks.training_completed = j.status === 'COMPLETED';
  const mid = j.model_id;

  for (const theme of ['light', 'dark']) {
    const t0 = Date.now();
    const page = await open(theme, 'SIMULATION');
    if (theme === 'light') perf.p7_open_to_tiles_ms = Date.now() - t0;
    const t1 = Date.now();
    await tab(page, /^Overview/);
    if (theme === 'light') perf.p7_tab_switch_overview_ms = Date.now() - t1;
    await page.screenshot({ path: path.join(out, `${theme}-sim-overview-1440x900.png`), fullPage: true });
    await tab(page, /Datasets & training/);
    await page.waitForSelector('[data-testid^="p7-job-"]', { timeout: 8000 });
    await page.screenshot({ path: path.join(out, `${theme}-sim-training-completed-1440x900.png`), fullPage: true });
    await tab(page, /^Models/);
    await page.click(`[data-testid="p7-model-${mid}"]`);
    await page.waitForSelector('[data-testid="p7-model-detail"]');
    await page.screenshot({ path: path.join(out, `${theme}-sim-model-candidate-1440x900.png`), fullPage: true });
    if (theme === 'light') {
      checks.activate_disabled_before_compare = await page.locator('[data-testid="p7-activate-btn"]').isDisabled();
      await page.click('[data-testid="p7-compare-btn"]');
      await page.waitForSelector('[data-testid="p7-compare"]', { timeout: 10000 });
      const verdict = await page.textContent('[data-testid="p7-compare"]');
      checks.compare_shown = /no champion|Eligible|Challenger Better|Champion Retained|champion is retained/i.test(verdict);
      const retained = /champion is retained|Champion Retained|Not Eligible|Insufficient/i.test(verdict);
      await page.screenshot({ path: path.join(out, `light-sim-model-compared-${retained ? 'champion-retained' : 'eligible'}-1440x900.png`), fullPage: true });
      await page.click('[data-testid="p7-shadow-btn"]');
      await page.waitForSelector('[data-testid="p7-notice"]', { timeout: 8000 });
      if (retained) {
        checks.retained_blocks_activation = await page.locator('[data-testid="p7-activate-btn"]').isDisabled();      // governance: no promotion without a genuine improvement
      } else {
        checks.activate_enabled_after_compare = !(await page.locator('[data-testid="p7-activate-btn"]').isDisabled());
        await page.click('[data-testid="p7-activate-btn"]');
        await page.waitForFunction(() => document.querySelector('[data-testid="p7-tile-active"]')?.textContent.includes('MDL-'), null, { timeout: 8000 });
        checks.activated = true;
        await page.screenshot({ path: path.join(out, 'light-sim-model-active-1440x900.png'), fullPage: true });
      }
      await tab(page, /Drift/);
      await page.screenshot({ path: path.join(out, 'light-sim-drift-1440x900.png'), fullPage: true });
      await tab(page, /Knowledge & history/);
      await page.screenshot({ path: path.join(out, 'light-sim-history-1440x900.png'), fullPage: true });
      // Engineer detail + Copilot panel (the language model is disabled in this backend: the deterministic answer is what is shown).
      await page.click('[data-testid="p7-level-engineer"]');
      await tab(page, /^Models/);
      await page.click(`[data-testid="p7-model-${mid}"]`);
      await page.waitForSelector('[data-testid="p7-artifact"]', { timeout: 5000 });
      checks.engineer_detail = true;
      await page.screenshot({ path: path.join(out, 'light-sim-engineer-1440x900.png'), fullPage: true });
      await page.click('[data-testid="p7-ask-page"]');
      await page.waitForSelector('#tq-copilot', { timeout: 8000 });
      await page.waitForTimeout(2500);
      checks.copilot_open = true;
      await page.screenshot({ path: path.join(out, 'light-sim-copilot-open-1440x900.png'), fullPage: true });
    }
    for (const [w, h] of [[1280, 720], [1920, 1080]]) {
      await page.setViewportSize({ width: w, height: h });
      await page.waitForTimeout(200);
      await layout(page, `sim-${theme}-${w}x${h}`, { state: 'models' });
    }
    await page.close();
  }
} catch (e) {
  errors.push({ fatal: e.message });
} finally {
  await browser.close();
}
const bad = results.filter((r) => r.overflow > 0 || (r.outside && r.outside.length));
const failedChecks = Object.entries(checks).filter(([, v]) => v !== true).map(([k]) => k);
console.log(JSON.stringify({ screenshots: fs.readdirSync(out).length, layouts: results.length, overflowOrClipped: bad, layerIdLeaks: results.filter((r) => r.layerId).length, checks, failedChecks, errors, perf }, null, 1));
process.exit(errors.length || bad.length || failedChecks.length ? 1 : 0);
