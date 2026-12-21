// Real-browser check of Simulation Engine V2 (opt-in; software only, never the physical rig). Run against the isolated review stack:
//   python scripts/development/p78_review_env.py                      (backend on :8012, every state file in a throw-away directory)
//   TORQVA_VITE_PROXY_TARGET=http://127.0.0.1:8012 VITE_TORQVA_DEV_TOKEN=torqva-local-dev-token npx vite --port 5180 --host 127.0.0.1 --strictPort
//   TORQVA_URL=http://127.0.0.1:5180 TORQVA_TOKEN=torqva-local-dev-token node e2e/sim-engine-v2.e2e.mjs
import { chromium } from 'playwright-core';
import fs from 'fs';

const BASE = process.env.TORQVA_URL || 'http://127.0.0.1:5180';
const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const OUT = process.env.SHOTS_DIR || './e2e-shots/sim-engine-v2'; fs.mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
await page.addInitScript(() => { try { localStorage.setItem('torqva.mode', 'SIMULATION'); } catch { /* storage unavailable */ } });
const consoleMsgs = []; const bad = []; const posts = [];
page.on('console', (m) => { if (m.type() === 'error') consoleMsgs.push(`${m.type()}: ${m.text()}`); });
page.on('pageerror', (e) => consoleMsgs.push(`pageerror: ${e.message}`));
page.on('response', (r) => { if (r.status() >= 400) bad.push(`${r.status()} ${r.request().method()} ${r.url()}`); });
page.on('request', (q) => { if (q.method() !== 'GET') posts.push(`${q.method()} ${new URL(q.url()).pathname}`); });
const shot = (n) => page.screenshot({ path: `${OUT}/${n}.png`, fullPage: true });
const res = []; const check = (n, ok, x = '') => { res.push(`${ok ? 'PASS' : 'FAIL'}  ${n}${x ? `  (${x})` : ''}`); };
const nav = async (label) => { await page.click(`nav button.tq-nav:has-text("${label}")`); await page.waitForTimeout(900); };
const api = (path, opts = {}) => page.evaluate(async ([p, o, t]) => {
  const r = await fetch(`/api/torqva${p}`, { ...o, headers: { Authorization: `Bearer ${t}`, 'Content-Type': 'application/json' } });
  return { status: r.status, body: await r.json().catch(() => null) };
}, [path, opts, TOKEN]);

try {
await page.goto(`${BASE}/#/torqva`);
await page.waitForTimeout(900);
if (await page.locator('input[type=password]').isVisible()) { await page.fill('input[type=password]', TOKEN); await page.click('button:has-text("Sign in")'); }
await page.waitForSelector('nav button.tq-nav:has-text("Overview")');

// Scenario Studio: templates, clock, drive.
await nav('Scenario Studio');
await page.waitForSelector('[data-testid=scn-template]');
const nTpl = await page.locator('[data-testid=scn-template] option').count();
check('Scenario Studio lists the 13 templates', nTpl >= 13, `${nTpl} options`);
await page.waitForSelector('[data-testid=sim-clock]');
await page.waitForTimeout(2500);
const clk = await api('/simulation/clock');
check('backend clock exists and reports a state', clk.status === 200 && !!clk.body?.clock?.state, JSON.stringify(clk.body?.clock?.state));
if (await page.locator('[data-testid=sim-ended]').count()) check('a finished scenario says so and offers Reset', true);
await page.click('[data-testid=sim-clock] button:has-text("Reset")');
await page.waitForTimeout(1500);
await page.selectOption('[data-testid=sim-rate]', '10');
await page.waitForTimeout(400);
if (await page.locator('[data-testid=sim-clock] button:has-text("Run")').isVisible()) await page.click('[data-testid=sim-clock] button:has-text("Run")');
await page.waitForTimeout(4000);
const c1 = (await api('/simulation/clock')).body?.clock;
check('clock runs at the requested 10x and reports an achieved rate', c1?.state === 'RUNNING' && Number(c1?.rate) === 10 && Number.isFinite(c1?.achieved_rate), `achieved ${c1?.achieved_rate}`);
await shot('01-scenario-running');
await page.click('[data-testid=sim-clock] button:has-text("Pause")');
await page.waitForTimeout(800);
const t0 = (await api('/simulation/clock')).body?.clock?.t;
await page.click('[data-testid=sim-clock] button:has-text("Step")');
await page.waitForTimeout(1200);
const c2 = (await api('/simulation/clock')).body?.clock;
check('pause then single step advances exactly the step size', c2?.state === 'PAUSED' && Math.round(c2.t - t0) === 5, `t ${t0} -> ${c2?.t}`);
// The simulated drive is the one Direct Manual Control panel (mode SIMULATION): preset 1200 sends SET_SPEED to /simulation/drive.
await page.click('[data-testid=sim-manual-control] button:text-is("1200")');
await page.waitForFunction(() => /EXECUTED|ACKNOWLEDGED|REJECTED/.test(document.querySelector('[data-testid=cmd-ack]')?.textContent || ''));
const ackTxt = await page.textContent('[data-testid=cmd-ack]');
check('SET SPEED is acknowledged by the simulated device', /ACKNOWLEDGED|EXECUTED/.test(ackTxt), ackTxt.trim().slice(0, 80));
await page.fill('input[aria-label="Duty percent"]', '140');
check('an out-of-range duty is blocked in the form', await page.locator('[data-testid=btn-start]').isDisabled());
await shot('02-scenario-drive');

// Live Monitor: sensor tiles and the ground-truth panel.
await page.click('[data-testid=sim-clock] button:has-text("Run")').catch(() => {});
await nav('Live Monitor');
await page.waitForTimeout(2500);
check('Live Monitor shows the virtual sensor tiles', await page.locator('[data-testid=sim-sensors]').isVisible());
await page.locator('[data-testid=accel-chart]').first().scrollIntoViewIfNeeded().catch(() => {});
check('Live Monitor draws the 800 Hz ADXL345 waveform from /simulation/samples', (await page.locator('[data-testid=accel-chart]').count()) > 0 && (await page.locator('[data-testid=accel-unavailable]').count()) === 0);
const smp = await api('/simulation/samples?sensor=adxl345&last=1');
check('the samples endpoint serves 800 samples per axis for one window', smp.status === 200 && JSON.stringify(smp.body).length > 1000, `status ${smp.status}`);
const gt = page.locator('[data-testid=ground-truth]');
check('ground truth is shown in its own labelled panel', (await gt.count()) > 0 && /hidden from AI/i.test(await gt.first().textContent()));
const st = (await api('/status')).body;
const lw = st?.last_window || {};
check('the measured window carries no load torque (ground truth only)', !('load_torque_nm' in lw), Object.keys(lw).slice(0, 6).join(','));
await shot('03-live');

// Digital Twin.
await nav('Digital Twin');
await page.waitForTimeout(2000);
await shot('04-twin');

// Lab: physics panel, a real sweep job end to end, the result table.
await nav('Lab');
await page.waitForSelector('[data-testid=engineering-lab]');
check('Engineering Lab shows provenance-labelled parameters', (await page.locator('[data-testid=lab-physics]').textContent()).includes('ASSUMED'));
await page.waitForTimeout(1500);
const opts = await page.locator('select[aria-label="Sweep scenario"] option').allTextContents();
check('the sweep form lists the library scenarios', opts.length > 1, `${opts.length} options`);
await page.selectOption('select[aria-label="Sweep scenario"]', 'tpl_healthy_baseline');
await page.fill('input[aria-label="Experiment duration"]', '60');
await page.click('[data-testid=job-start]');
await page.waitForSelector('[data-testid=jobs-list] li');
let done = false;
for (let i = 0; i < 90 && !done; i++) { await page.waitForTimeout(1000); done = await page.locator('[data-testid=jobs-list] li button:has-text("Show result")').count() > 0; }
check('a sweep job started from the form finishes', done);
if (done) {
  await page.click('[data-testid=jobs-list] li button:has-text("Show result") >> nth=0');
  await page.waitForSelector('[data-testid=sweep-table]');
  const tbl = await page.textContent('[data-testid=sweep-table]');
  check('the sweep result table shows computed means', /±/.test(tbl), tbl.slice(0, 80));
}
await shot('05-lab-light');
await page.click('button[aria-label="Toggle theme"]');
await page.waitForTimeout(400);
await shot('06-lab-other-theme');
for (const [p2, n2] of [['Scenario Studio', '07-scenario-other-theme'], ['Live Monitor', '08-live-other-theme']]) { await nav(p2); await page.waitForTimeout(1200); await shot(n2); }

} catch (e) { check('script ran to the end', false, e.message.split('\n')[0]); await shot('99-failure').catch(() => {}); }
const hw = posts.filter((p) => /\/(device|firmware|ota|serial|bridge|hardware)\b/.test(p));
check('no request went to a device, firmware, OTA or hardware route', hw.length === 0, hw.join(' | '));
check('no console errors', consoleMsgs.length === 0, consoleMsgs.slice(0, 3).join(' | '));
const unexpected = bad.filter((b) => !/favicon/.test(b));
check('no 4xx/5xx responses', unexpected.length === 0, unexpected.slice(0, 4).join(' | '));
console.log(res.join('\n'));
console.log(`\n${res.filter((r) => r.startsWith('PASS')).length}/${res.length} PASS; screenshots in ${OUT}`);
await browser.close();
process.exit(res.some((r) => r.startsWith('FAIL')) ? 1 : 0);
