// Phase 2 approval: targeted browser check of the single anomaly verdict and the Copilot report selection, on the ISOLATED review stack (p2c_review_stack.py). Software only; never 8000/5173.
//   (frontend/) TORQVA_URL=http://127.0.0.1:5191 node e2e/p2d-approval.mjs
import { chromium } from 'playwright-core';
import fs from 'fs';

const BASE = process.env.TORQVA_URL || 'http://127.0.0.1:5191';
const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const OUT = process.env.SHOTS_DIR || './e2e-shots/p2d-approval'; fs.mkdirSync(OUT, { recursive: true });
if (/:(8000|5173)\b/.test(BASE)) { console.log('FAIL  refusing to run against the owner dev stack'); process.exit(2); }
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
await ctx.addInitScript(() => { localStorage.setItem('torqva.mode', 'SIMULATION'); });
const page = await ctx.newPage();
let fails = 0; const errors = []; const writes = [];
const check = (n, ok, x = '') => { if (!ok) fails += 1; console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${x ? `  (${x})` : ''}`); };
page.on('pageerror', (e) => errors.push(e.message));
page.on('request', (q) => { if (q.method() !== 'GET' && /\/(device|serial|ota|firmware|provisioning)\b/.test(new URL(q.url()).pathname)) writes.push(`${q.method()} ${q.url()}`); });
const sleep = (ms) => page.waitForTimeout(ms);
const api = (p, body, method = body === undefined ? 'GET' : 'POST') => page.evaluate(async ([pp, b, m, t]) => {
  const r = await fetch(`/api/torqva${pp}`, { method: m, headers: { Authorization: `Bearer ${t}`, 'Content-Type': 'application/json' }, body: b ? JSON.stringify(b) : undefined });
  return { status: r.status, body: await r.json().catch(() => null) };
}, [p, body, method, TOKEN]);
const nav = async (l) => { const t = page.locator('[data-testid=nav-toggle]'); if (await t.isVisible().catch(() => false) && (await t.getAttribute('aria-expanded')) !== 'true') await t.click(); await page.click(`nav button.tq-nav:has-text("${l}")`); await sleep(1500); };
const run = async (name, initial, faults) => {
  const s = await api('/simulation/scenarios', { schema: 'torqva.sim.scenario/1', name, engine: 'bench_12v', seed: 777, duration_s: 200, initial, stages: [{ at_s: 0, command: 'SET_SPEED', rpm: 1200 }], faults, comms: { latency_s: 0, loss_rate: 0 } });
  if (s.status !== 200) throw new Error(`scenario: ${JSON.stringify(s.body).slice(0, 300)}`);
  const r = await api(`/simulation/scenarios/${encodeURIComponent(s.body.scenario.id)}/run`, {}); if (r.status !== 200) throw new Error(`run ${r.status} ${JSON.stringify(r.body).slice(0, 200)}`);
  await api('/simulation/clock', { action: 'run', rate: 10 }); await sleep(9000); await api('/simulation/clock', { action: 'pause' }); await sleep(800);
};
const anomaly = async (shot) => { await nav('Live Monitor'); await nav('Anomaly Detection'); await sleep(2500); await page.screenshot({ path: `${OUT}/${shot}.png`, fullPage: true });
  return { st: (await api('/anomaly/state?mode=SIMULATION')).body, tx: await page.locator('[data-testid=anomaly-page]').innerText() }; };
try {
  await page.goto(`${BASE}/#/torqva`); await sleep(900);
  if (await page.locator('input[type=password]').isVisible()) { await page.fill('input[type=password]', TOKEN); await page.click('button:has-text("Sign in")'); }
  await page.waitForSelector('nav button.tq-nav:has-text("Overview")');
  const init = (await api('/simulation/models/status')).body; console.log('INFO  model status at first load:', init?.state);
  await nav('Scenario Studio'); const seen = new Set();
  for (let i = 0; i < 120; i += 1) { const s = (await api('/simulation/models/status')).body?.state; seen.add(s); if (s === 'ready' || s === 'failed') break; await sleep(500); }
  check('initialisation status is reported and ends ready', seen.has('ready'), [...seen].join(' > '));

  await run('p2d nominal', { supply_v: 12.0 }, []);
  let a = await anomaly('01-nominal');
  check('nominal run: one verdict, no contradiction', !(a.st.multivariate.anomalous === false && a.st.anomalies.some((x) => !/Layer A/.test(x.layer))), `${a.st.overall.state}, C-score anomalous=${a.st.multivariate.anomalous}, anomalies=${a.st.anomalies.map((x) => x.signature)}`);
  check('nominal run: active detector named', a.st.authority.detector === 'simulation_c1' && /active simulation detector/i.test(await page.locator('[data-testid=an2-authority]').innerText()));

  await run('p2d outside domain', { supply_v: 12.0, load_torque_nm: 0.01, noise_scale: 2.0 }, []);
  a = await anomaly('02-outside-domain');
  check('outside the domain: no verdict from the detector', a.st.authority.verdict === 'insufficient_evidence' && !a.st.anomalies.some((x) => !/Layer A/.test(x.layer)), `${a.st.overall.state}, anomalies=${a.st.anomalies.map((x) => x.signature)}`);
  check('outside the domain: page says so and does not say "no anomaly detected"', !/No anomaly detected|No rule, statistical, or drift alerts active/.test(a.tx) && (a.st.overall.state !== 'INSUFFICIENT_EVIDENCE' || /Insufficient evidence/i.test(a.tx)));
  const sp = (await api('/simulation/state')).body; const set = sp?.setpoint ?? sp?.telemetry?.setpoint; console.log('INFO  virtual setpoint after the unsupported run:', JSON.stringify(set));
  await nav('Overview'); const ov = await page.locator('main').innerText(); await page.screenshot({ path: `${OUT}/02b-overview.png` });
  check('outside the domain: the overall condition says the evidence is insufficient', /insufficient/i.test(ov));

  await page.locator('[data-testid=copilot-launch]').first().click(); await sleep(1200);
  console.log('INFO  copilot status:', ((await page.locator('[data-testid=copilot-status]').first().textContent().catch(() => '')) || '').trim());
  const ask = async (q, n) => { const before = await page.locator('[data-testid=copilot-answer]').count(); await page.fill('[data-testid=copilot-input]', q); await page.click('[data-testid=copilot-send]');
    for (let i = 0; i < 60; i += 1) { await sleep(700); if (await page.locator('[data-testid=copilot-answer]').count() > before && !(await page.locator('[data-testid=copilot-answer][aria-busy=true]').count())) break; }
    await sleep(500); await page.screenshot({ path: `${OUT}/${n}.png` }); return (await page.locator('[data-testid=copilot-answer]').last().innerText()).replace(/\s+/g, ' '); };
  const e = await ask('What false-positive rate does the experimental Phase 2 detector have on the test set?', '03-copilot-experimental');
  check('Copilot: experimental Phase 2 detector is answered from the Phase 2 report', /0\.0016/.test(e) && !/0\.313|0\.208/.test(e), e.slice(0, 260));
  const b = await ask('What false-positive rate did Baseline 1 have with the engine-fitted detector?', '04-copilot-baseline');
  check('Copilot: Baseline 1 is answered from the baseline report', /0\.313/.test(b) && !/0\.0016/.test(b), b.slice(0, 260));
  const u = await ask('What false-positive rate did the Phase 9 detector reach?', '05-copilot-unknown');
  check('Copilot: an unknown phase is declined', /can.?t answer/i.test(u) && !/0\.313|0\.0016/.test(u), u.slice(0, 160));
  check('no page error', errors.length === 0, errors.join(' | '));
  check('no device, serial, OTA or firmware write request', writes.length === 0, writes.join(' | '));
} catch (err) { fails += 1; console.log('FAIL  script error', err.message); }
await browser.close(); console.log(fails ? `${fails} FAILED` : 'ALL PASSED'); process.exit(fails ? 1 : 0);
