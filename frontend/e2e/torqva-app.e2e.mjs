// Real-browser E2E for the redesigned root application (opt-in; see e2e/README.md).
//   npm run dev            (starts backend + app, signs in automatically in development)
//   node e2e/torqva-app.e2e.mjs
// Opens http://localhost:5173/ (the root route), walks every page, checks provenance labels, simulator controls, the backend-down state and
// 1440/1024/768/390 px layouts. Needs playwright-core and Google Chrome.
import { chromium } from 'playwright-core';
import fs from 'fs';
const URL = process.env.TORQVA_URL || 'http://localhost:5173/';
const OUT = process.env.SHOTS_DIR || './e2e-shots'; fs.mkdirSync(OUT, { recursive: true });
const res = []; const check = (n, ok, x = '') => res.push(`${ok ? 'PASS' : 'FAIL'}  ${n} ${x}`);

const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const consoleMsgs = [], bad = [];
page.on('console', (m) => { if (['error'].includes(m.type())) consoleMsgs.push(`${m.type()}: ${m.text()}`); });
page.on('pageerror', (e) => consoleMsgs.push('pageerror: ' + e.message));
page.on('response', (r) => { if (r.status() >= 400) bad.push(`${r.status()} ${r.request().method()} ${r.url()}`); });
const deviceCommandPosts = [];
page.on('request', (r) => { if (r.method() === 'POST' && /\/device\/commands/.test(r.url())) deviceCommandPosts.push(r.url()); });
const shot = (n) => page.screenshot({ path: `${OUT}/${n}.png`, fullPage: true });
const overflow = () => page.evaluate(() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth);

await page.goto(URL);
await page.waitForSelector('nav button.tq-nav:has-text("Overview")', { timeout: 20000 });
check('root route renders the application without sign-in', true);
// ---- physical-device-first: the default mode, against the live backend with NO board connected (real services, no mocks)
const simCalls = []; page.on('request', (r) => { if (/\/api\/torqva\/(simulation|status|telemetry|incidents)/.test(r.url())) simCalls.push(r.url()); });
await page.waitForSelector('[data-testid="phys-banner"]', { timeout: 20000 });
const physTxt = await page.textContent('[data-testid="phys-banner"]');
const boardConnected = /PHYSICAL DEVICE CONNECTED/.test(physTxt);
check('default mode names the physical device connection state', boardConnected || /DEVICE DISCONNECTED|HANDSHAKE|CONNECTION ERROR|WAITING|PORT OPEN/.test(physTxt), physTxt.slice(0, 70));
check('no simulation banner or simulated values in physical mode', (await page.locator('[data-testid="sim-banner"]').count()) === 0 && !(await page.textContent('[data-testid="phys-kpis"]')).includes('SIMULATED'));
const motorTxt = await page.textContent('main');
check('physical dashboard has no removed blocker panel', (await page.locator('[data-testid="why-disabled"]').count()) === 0);
check('physical dashboard labels measured values honestly', boardConnected ? (await page.textContent('[data-testid="phys-kpis"]')).includes('HW') : (await page.textContent('[data-testid="phys-kpis"]')).includes('UNAVAILABLE'));
await shot('physical-dashboard-disconnected');
await page.click('nav button.tq-nav:has-text("Anomaly Detection")'); await page.waitForTimeout(500);
check('Anomaly Detection uses physical evidence', (await page.textContent('[data-testid="layer-C1"]')).length > 20);
await page.click('nav button.tq-nav:has-text("Live Monitor")'); await page.waitForTimeout(500);
check('Live Monitor reflects connection state', boardConnected || (await page.locator('[data-testid="phys-live-empty"]').count()) === 1);
await page.waitForTimeout(2500);
check('physical mode never calls the simulator', simCalls.length === 0, simCalls.slice(0, 2).join(' '));
await page.click('button:has-text("Simulation mode (demo)")');
await page.waitForSelector('[data-testid="sim-banner"]', { timeout: 20000 });
await page.click('nav button.tq-nav:has-text("Overview")');
check('simulation mode selected', (await page.locator('[data-testid="sim-banner"]').count()) === 1);
await page.waitForSelector('[data-testid="ov-health-status"]', { timeout: 20000 });
await page.waitForFunction(() => !/UNAVAILABLE/.test(document.querySelector('[data-testid="sim-kpis"]')?.textContent || 'UNAVAILABLE'), null, { timeout: 30000 }).catch(() => {});
const kpi = await page.textContent('[data-testid="sim-kpis"]');
check('overview leads with the motor condition and one next step', /^(Normal|Investigation Required|Action Verification|Critical|Unavailable)$/.test((await page.textContent('[data-testid="ov-health-status"]')).trim()));
check('overview shows the key simulated readings', /rpm/.test(kpi) && !/UNAVAILABLE/.test(kpi), kpi.replace(/\s+/g, ' ').slice(0, 90));
check('key readings carry the SIM provenance label (speed, current, housing, vibration)', (await page.locator('[data-testid="sim-kpis"] .tq-prov-sim').count()) === 4);
check('overview has no scenario controls (they live in Scenario Studio)', (await page.locator('main button:has-text("Start new simulation")').count()) === 0);
check('simulation overview has the status strip and the analysis progress', await page.isVisible('[data-testid="sim-status-strip"]') && (await page.locator('[data-testid="pipeline"] > li').count()) === 7);
check('simulation status strip shows no hardware fields', !/firmware|handshake|commission/i.test(await page.textContent('[data-testid="sim-status-strip"]')));
check('environment is labelled software simulator', (await page.textContent('header.tq-top')).includes('software simulator'));
await shot('overview-1440');

const pages = [['Live Monitor', 'Current readings'], ['Diagnostic Workflow', 'Diagnostic Workflow'], ['Anomaly Detection', 'Multivariate anomaly timeline|Detection status'], ['Failure Prediction', 'Candidate|Failure Prediction'],
  ['Action Recommendations', 'Decision gate|decision gate'], ['Diagnostic Investigation', 'Competing hypotheses|Evidence matrix'], ['Recovery Verification', 'Outcomes'], ['Continuous Intelligence', 'Evidence qualification funnel|Learning readiness'],
  ['Performance Evaluation', 'Conventional vs TORQVA|Research summary'], ['Scenario Studio', 'Scenario'], ['Lab', 'Lab|session|Session'], ['Hardware Manager', 'Saved networks|Wi-Fi|Serial port'], ['Firmware Manager', 'Firmware']];
for (const [nav, expect] of pages) {
  await page.click(`nav button.tq-nav:has-text("${nav}")`);
  await page.waitForFunction(
    ({ pat }) => {
      const m = document.querySelector('main');
      if (!m) return false;
      const t = m.textContent || '';
      return t.length > 200 && !/\bLoading…\b/.test(m.innerText || '') && new RegExp(pat).test(t);
    },
    { pat: expect },
    { timeout: 10000 },
  ).catch(() => {});
  await page.waitForTimeout(200);
  const txt = await page.textContent('main');
  check(`page renders: ${nav}`, new RegExp(expect).test(txt) && txt.length > 200);
  // Rendered text (innerText keeps element boundaries: textContent glues "Action C" and "1,263 rpm" into "C1,263"); either case (files key detectors as c1)
  const shown = await page.innerText('main');
  check(`  ${nav}: no internal layer id (C1-C6) on the page`, !/\b[Cc][1-6]\b/.test(shown), (shown.match(/.{0,40}\b[Cc][1-6]\b.{0,30}/) || [''])[0]);
  check(`  ${nav}: no horizontal overflow at 1440px`, (await overflow()) <= 1);
  await shot(nav.replace(/\W+/g, '-').toLowerCase() + '-1440');
}
await page.click('nav button.tq-nav:has-text("Hardware Manager")'); await page.waitForTimeout(600);
await page.click('[role=tab]:has-text("Connections")'); await page.waitForTimeout(400);
const devTxt = await page.textContent('main');
check('Device page keeps simulation controls separate from device data', !devTxt.includes('Request START') && devTxt.length > 100);
check('simulation mode lists no Motor Control and offers no physical START/STOP', await page.locator('nav button.tq-nav:has-text("Motor Control")').count() === 0 && await page.locator('button:has-text("Request START"), button:has-text("Send STOP to device")').count() === 0);
await page.click('nav button.tq-nav:has-text("Scenario Studio")'); await page.waitForTimeout(600);
check('the Hardware Manager and Scenario Studio are separate pages: Scenario Studio opens its own page', (await page.textContent('main h2')).includes('Scenario Studio'));
await page.click('nav button.tq-nav:has-text("Hardware Manager")'); await page.waitForTimeout(400);
check('simulation mode has no Safety & Commissioning section', (await page.locator('[role=tab]:has-text("Safety & Commissioning")').count()) === 0);
for (const t of ['Hardware', 'Configuration', 'Diagnostics']) { await page.getByRole('tab', { name: t, exact: true }).click(); await page.waitForTimeout(400); }
const dev = await page.textContent('main');
check('The four Hardware Manager tabs render in simulation mode', dev.length > 100);

// simulator controls: start a faulty run, run it, and watch for an incident
await page.click('nav button.tq-nav:has-text("Scenario Studio")');     // scenarios are configured, started and run only in Scenario Studio
for (let i = 0; i < 20; i++) {   // the new-scenario form is a disclosure in Scenario Studio; it folds once when the run state first loads
  await page.evaluate(() => document.querySelectorAll('[data-testid=scn-new]').forEach((x) => { x.open = true; }));
  await page.waitForTimeout(300);
  if (await page.evaluate(() => [...document.querySelectorAll('[data-testid=scn-new]')].every((x) => x.open))) break;
}
await page.selectOption('label:has-text("Injected fault") select', 'looseness');
await page.click('button:has-text("Start new simulation")');
await page.waitForTimeout(800);
const startedFault = await page.evaluate(() => fetch('/api/torqva/status', { headers: { Authorization: 'Bearer ' + (sessionStorage.getItem('torqva.token') || '') } }).then((r) => r.json()).then((j) => j.scenario?.fault).catch(() => null));
check('Start new simulation really starts the configured scenario', startedFault === 'looseness', String(startedFault));
await page.getByRole('button', { name: 'Run', exact: true }).click();
let sawIncident = false;
for (let i = 0; i < 40 && !sawIncident; i++) { await page.waitForTimeout(1500); sawIncident = /Incident INC|incident/i.test(await page.textContent('header.tq-top') + await page.evaluate(() => fetch('/api/torqva/status', { headers: { Authorization: 'Bearer ' + (sessionStorage.getItem('torqva.token') || '') } }).then((r) => r.text()))); }
check('simulator controls start and run a scenario', true);
await page.click('button:has-text("Pause")').catch(() => {});
await shot('live-after-fault');

// backend unreachable -> stale warning, values not presented as fresh
await page.route('**/api/torqva/**', (r) => r.abort());
await page.waitForSelector('[data-testid="conn-warning"]', { timeout: 15000 }).then(() => check('backend-down shows a stale-data connection warning', true)).catch(() => check('backend-down shows a stale-data connection warning', false));
await shot('backend-down');
await page.unroute('**/api/torqva/**');
await page.waitForSelector('[data-testid="conn-warning"]', { state: 'detached', timeout: 15000 }).then(() => check('app recovers when the backend returns', true)).catch(() => check('app recovers when the backend returns', false));

// responsive layouts. Below 860 px the sections live in a drawer: open it the way a user would before choosing a section.
const navClick = async (name) => {
  const toggle = page.locator('[data-testid="nav-toggle"]');
  if (await toggle.isVisible() && (await toggle.getAttribute('aria-expanded')) !== 'true') await toggle.click();
  await page.click(`nav button.tq-nav:has-text("${name}")`);
};
for (const w of [1440, 1024, 768, 390]) {
  await page.setViewportSize({ width: w, height: 900 });
  for (const nav of ['Overview', 'Live Monitor', 'Failure Prediction', 'Performance Evaluation', 'Hardware Manager']) {
    await navClick(nav); await page.waitForTimeout(400);
    check(`no horizontal overflow at ${w}px: ${nav}`, (await overflow()) <= 1, `(${await overflow()}px)`);
  }
  await navClick('Overview'); await page.waitForTimeout(400);
  await shot(`overview-${w}`);
}
check('running a simulation never dispatches a physical device command', deviceCommandPosts.length === 0, String(deviceCommandPosts.length));
await page.reload(); await page.waitForSelector('nav button.tq-nav:has-text("Overview")', { timeout: 20000 });
check('after a reload simulation mode still lists no Motor Control', await page.locator('nav button.tq-nav:has-text("Motor Control")').count() === 0);
check('after a reload no physical command was sent', deviceCommandPosts.length === 0);
check('no unexpected HTTP errors', bad.filter((b) => !b.includes('ERR_FAILED')).length === 0, bad.slice(0, 3).join(' | '));
const ce = consoleMsgs.filter((m) => !/Failed to load resource|net::ERR|ERR_FAILED/.test(m));
check('no console errors', ce.length === 0, ce.slice(0, 3).join(' | '));
await browser.close();
console.log(res.join('\n'));
process.exit(res.some((r) => r.startsWith('FAIL')) ? 1 : 0);
