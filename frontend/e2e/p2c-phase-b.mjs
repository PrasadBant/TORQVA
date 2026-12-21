// Phase 2 correction pass, Phase B additions: the model-status lifecycle, SimDomainNotice, the out-of-domain run (no automatic speed reduction), the
// RecoveryAuthority card, the Anomaly "which detector" line and two Copilot questions. Software only; never ports 8000/5173. Run on the isolated review
// stack (scripts/testing/p2c_review_stack.py), FRESH backend, after or beside p2c-final-verification.mjs:
//   TORQVA_URL=http://127.0.0.1:5191 TORQVA_TOKEN=torqva-local-dev-token SHOTS_DIR=<dir> node e2e/p2c-phase-b.mjs
import { chromium } from 'playwright-core';
import fs from 'fs';

const BASE = process.env.TORQVA_URL || 'http://127.0.0.1:5191';
const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const OUT = process.env.SHOTS_DIR || './e2e-shots/p2c-phase-b'; fs.mkdirSync(OUT, { recursive: true });
if (/:(8000|5173)\b/.test(BASE)) { console.log('FAIL  refusing to run against the owner dev stack (8000/5173)'); process.exit(2); }
const DEVICE = /\/api\/torqva\/(device\/(ports|connect|disconnect|rfid)|ota|serial|provisioning|firmware\/(flash|deploy|ota))/i;     // GET device/status|commands|histories|diagnostics are read-only listings and are reported, not failed

const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
await ctx.addInitScript(() => { try { localStorage.setItem('torqva.mode', 'SIMULATION'); localStorage.setItem('torqva.theme', 'light'); } catch { /* */ } });
const page = await ctx.newPage();
let fails = 0; const lines = [];
const check = (n, ok, x = '') => { if (!ok) fails += 1; const l = `${ok ? 'PASS' : 'FAIL'}  ${n}${x ? `  (${x})` : ''}`; lines.push(l); console.log(l); };
const info = (n, x = '') => { const l = `INFO  ${n}${x ? `  (${x})` : ''}`; lines.push(l); console.log(l); };
const reqs = []; const errs = []; let label = 'start';
page.on('request', (q) => { const u = new URL(q.url()); if (u.pathname.startsWith('/api/')) reqs.push({ method: q.method(), path: u.pathname, label }); });
page.on('pageerror', (e) => errs.push(`${label}: ${e.message}`));
const api = (p, o = {}) => page.evaluate(async ([pp, oo, t]) => {
  const r = await fetch(`/api/torqva${pp}`, { ...oo, headers: { Authorization: `Bearer ${t}`, 'Content-Type': 'application/json' } });
  return { status: r.status, body: await r.json().catch(() => null) };
}, [p, o, TOKEN]);
const post = (p, b) => api(p, { method: 'POST', body: b === undefined ? undefined : JSON.stringify(b) });
const sleep = (ms) => page.waitForTimeout(ms);
const text = () => page.evaluate(() => (document.querySelector('main') || document.body).innerText);
const nav = async (l) => { label = l; const t = page.locator('[data-testid=nav-toggle]'); if (await t.isVisible().catch(() => false) && (await t.getAttribute('aria-expanded')) !== 'true') { await t.click(); await sleep(300); } await page.click(`nav button.tq-nav:has-text("${l}")`); await sleep(1500); };
const shot = (n) => page.screenshot({ path: `${OUT}/${n}.png`, fullPage: true });
const modelState = async () => (await api('/simulation/models/status')).body;

const seen = []; const tStart = Date.now();
const note = (st) => { if (st && seen[seen.length - 1]?.state !== st) seen.push({ state: st, at_s: +((Date.now() - tStart) / 1000).toFixed(1) }); };
const direct = async () => { try { const r = await fetch(`${BASE}/api/torqva/simulation/models/status`, { headers: { Authorization: `Bearer ${TOKEN}` } }); return await r.json(); } catch { return null; } };
try {
  // 0. BEFORE any page is opened: the backend has fitted nothing at boot
  const s00 = await direct(); note(s00?.state);
  info('models/status before any browser page is opened (fresh backend)', JSON.stringify({ state: s00?.state, mode: s00?.mode, provenance: s00?.provenance }));
  check('fresh backend, no client yet: models not initialised (nothing fitted at boot)', s00?.state === 'not_initialised', s00?.state);
  await page.goto(`${BASE}/#/torqva`); await sleep(900);
  if (await page.locator('input[type=password]').isVisible()) { await page.fill('input[type=password]', TOKEN); await page.click('button:has-text("Sign in")'); }
  await page.waitForSelector('nav button.tq-nav:has-text("Overview")');
  for (let i = 0; i < 6; i += 1) { note((await direct())?.state); await sleep(500); }
  info('state a few seconds after the Simulation-mode UI loaded (no scenario started by the script)', JSON.stringify(seen));
  await nav('Anomaly Detection'); await shot('01-anomaly-first-load');
  check('SimDomainNotice present on Anomaly Detection (Simulation mode)', await page.locator('[data-testid=sim-domain-notice]').count() > 0);
  const t0 = (await page.locator('[data-testid=sim-model-state]').first().textContent().catch(() => '')) || '';
  check('model-state tile shows a state (not initialised / fitting / ready)', /not initialised|fitting|ready/i.test(t0), t0.trim());
  for (const v of ['Diagnostic Summary', 'Failure Prediction', 'Root Cause Analysis', 'Action Recommendations', 'Recovery Verification', 'Continuous Intelligence', 'Performance Evaluation']) {
    await nav(v); check(`notice present on ${v}`, await page.locator('[data-testid=sim-domain-notice]').count() > 0);
  }
  for (const v of ['Overview', 'Live Monitor']) { await nav(v); check(`notice absent on ${v} (not an intelligence view)`, await page.locator('[data-testid=sim-domain-notice]').count() === 0); }

  // 2. wait for the fit (started by the first Simulation need), then start a run
  for (let i = 0; i < 240; i += 1) { const s = await direct(); note(s?.state); if (s?.state === 'ready' || s?.state === 'failed') break; await sleep(1000); }
  info('models/status transitions (seconds since the script began)', JSON.stringify(seen));
  check('models/status never failed', !seen.some((x) => x.state === 'failed'));
  check('models/status reached ready', seen[seen.length - 1]?.state === 'ready', seen[seen.length - 1]?.state);
  const tpl = (await api('/simulation/scenarios')).body; const ids = (tpl?.templates || []).map((t) => t.id || t.template);
  const healthy = ids.find((i) => /healthy_baseline/.test(i));
  const t1 = Date.now(); const run = await post(`/simulation/scenarios/${encodeURIComponent(healthy)}/run`);
  info('healthy_baseline run call with models ready', `${run.status} in ${((Date.now() - t1) / 1000).toFixed(1)} s`);
  check('first run start succeeded', run.status === 200, String(run.status));
  await post('/simulation/clock', { action: 'run', rate: 10 }); await sleep(12000); await post('/simulation/clock', { action: 'pause' });
  await nav('Anomaly Detection'); await shot('02-anomaly-healthy-ready');
  const tr = (await page.locator('[data-testid=sim-model-state]').first().textContent().catch(() => '')) || '';
  check('model-state tile shows ready', /ready/i.test(tr), tr.trim());
  check('healthy nominal run: not flagged outside the validated domain', await page.locator('[data-testid=sim-domain-outside]').count() === 0);
  check('Anomaly Detection shows the "Which detector this is" line', /Which detector this is/i.test(await text()));

  // 3. out-of-domain run (load 0.03 N m, noise x2): the notice flags it and nothing slows the motor on its own
  const custom = { schema: 'torqva.sim.scenario/1', name: 'p2c out-of-domain healthy', engine: 'bench_12v', seed: 778, duration_s: 150,
    initial: { supply_v: 12.0, load_torque_nm: 0.03, noise_scale: 2.0 }, stages: [{ at_s: 0, command: 'SET_SPEED', rpm: 1200 }], faults: [], comms: { latency_s: 0, loss_rate: 0 } };
  const sv = await post('/simulation/scenarios', custom); const sid = sv.body?.scenario?.id;
  check('out-of-domain scenario saved', sv.status === 200 && !!sid, `${sv.status} ${sid}`);
  await post(`/simulation/scenarios/${encodeURIComponent(sid)}/run`);
  await post('/simulation/clock', { action: 'run', rate: 10 });
  const rpms = []; for (let i = 0; i < 12; i += 1) { await sleep(1500); const st = (await api('/status')).body; rpms.push([st?.t, st?.drive?.requested_rpm, st?.drive?.mode]); }
  await post('/simulation/clock', { action: 'pause' });
  const reqSet = new Set(rpms.map((r) => r[1]).filter((v) => v != null));
  info('requested_rpm samples (t, requested, mode)', JSON.stringify(rpms.slice(-6)));
  check('no automatic speed reduction: requested rpm stays at the scenario setpoint (1200)', reqSet.size === 1 && reqSet.has(1200), [...reqSet].join(','));
  const log = (await api('/log')).body || [];
  const autoActs = log.filter((l) => /incident_action|auto_?approv|corrective|mandatory_stop/i.test(l.kind || ''));
  check('no incident corrective action or mandatory stop logged for the out-of-domain healthy run', autoActs.length === 0, [...new Set(autoActs.map((l) => l.kind))].join(','));
  await nav('Anomaly Detection'); await sleep(2500); await shot('03-anomaly-out-of-domain');
  check('SimDomainNotice flags the run as outside the validated domain', await page.locator('[data-testid=sim-domain-outside]').count() > 0);
  const nt = (await page.locator('[data-testid=sim-domain-notice]').first().innerText().catch(() => '')) || '';
  info('notice text', nt.replace(/\s+/g, ' ').slice(0, 300));
  for (const v of ['Diagnostic Summary', 'Action Recommendations']) { await nav(v); await shot(`04-${v.replace(/ /g, '-')}-out-of-domain`); check(`notice flags outside domain on ${v}`, await page.locator('[data-testid=sim-domain-outside]').count() > 0); }

  // 4. Recovery page: authority card
  await nav('Recovery Verification'); await shot('05-recovery');
  check('Recovery page renders the RecoveryAuthority card (rec6-authority)', await page.locator('[data-testid=rec6-authority]').count() > 0);
  const rt = (await page.locator('[data-testid=rec6-authority]').first().innerText().catch(() => '')) || '';
  info('recovery authority text', rt.replace(/\s+/g, ' ').slice(0, 300));

  // 5. Copilot
  label = 'copilot';
  await nav('Performance Evaluation');
  await page.locator('[data-testid=copilot-launch]').first().click(); await sleep(1200);
  info('copilot status', ((await page.locator('[data-testid=copilot-status]').first().textContent().catch(() => '')) || '').trim());
  const ask = async (q, n) => {
    const before = await page.locator('[data-testid=copilot-answer]').count();
    await page.fill('[data-testid=copilot-input]', q); await page.click('[data-testid=copilot-send]');
    for (let i = 0; i < 60; i += 1) { await sleep(1000); const c = await page.locator('[data-testid=copilot-answer]').count(); const busy = await page.locator('[data-testid=copilot-answer][aria-busy=true]').count(); if (c > before && !busy) break; }
    await sleep(500); await shot(n);
    return ((await page.locator('[data-testid=copilot-answer]').last().innerText().catch(() => '')) || '').replace(/\s+/g, ' ');
  };
  const money = await ask('What is the price in dollars of one replacement motor for this rig?', '06-copilot-money');
  info('money answer', money.slice(0, 400));
  check('Copilot declines the out-of-scope money question (no quoted figure or table row)', /can.?t|cannot|not (state|cover|contain|available)|outside|no (information|record)|does not|do not|unable/i.test(money) && !/\$\s?\d|\b\d+\s?(usd|dollars)\b/i.test(money));
  const research = await ask('How many of the 458 test events did the selected detector detect?', '07-copilot-research');
  info('research answer', research.slice(0, 500));
  check('Copilot answers the research question with the research-report label', /research report/i.test(research), research.slice(0, 120));
  check('the research answer keeps the simulation-only wording', /simulat/i.test(research));
  check('the research answer quotes the 458-event result', /458/.test(research));

  // 6. network: nothing physical in Simulation mode
  const dev = reqs.filter((r) => DEVICE.test(r.path) || (r.method !== 'GET' && /\/api\/torqva\/device\//.test(r.path)));
  check('no device / serial / OTA / provisioning request in Simulation mode', dev.length === 0, [...new Set(dev.map((r) => `${r.method} ${r.path}`))].slice(0, 6).join('; '));
  info('read-only device listings seen (GET)', [...new Set(reqs.filter((r) => r.method === 'GET' && /\/api\/torqva\/device\//.test(r.path)).map((r) => r.path))].join(', ') || 'none');
  info('API requests seen', String(reqs.length));
  check('no uncaught page error', errs.length === 0, errs.slice(0, 3).join(' | '));
} catch (e) { check('script completed without an exception', false, String(e).slice(0, 300)); }
finally {
  fs.writeFileSync(`${OUT}/report.json`, JSON.stringify({ base: BASE, lines, fails }, null, 1));
  await browser.close(); console.log(`\n${fails} FAIL; ${OUT}`); process.exit(fails ? 1 : 0);
}
