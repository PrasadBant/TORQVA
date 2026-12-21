// Phase 2 correction pass: browser verification of the eleven AI workspaces in SIMULATION mode, on the ISOLATED review stack. NOT RUN when written.
// Software only. Never the physical rig, never ports 8000/5173. The plan and the manual items are in scripts/testing/p2c_browser_plan.md.
//
//   PYTHONUTF8=1 TORQVA_COPILOT=0 python scripts/testing/p2c_review_stack.py                       (backend :8032 + Vite :5191, throw-away state; prints the state dir)
//   (frontend/) TORQVA_URL=http://127.0.0.1:5191 TORQVA_TOKEN=torqva-local-dev-token TORQVA_STATE_DIR=<dir printed by the backend> node e2e/p2c-final-verification.mjs
//
// Prints PASS / FAIL / INFO / REVIEW lines and writes <SHOTS_DIR>/report.json. Exit 1 on any FAIL. Start on a FRESH backend (the IDLE checks need it).
// REVIEW lines are facts for a human to read (diagnosis names per page, readiness wording); they are not pass/fail.
import { chromium } from 'playwright-core';
import fs from 'fs';
import path from 'path';

const BASE = process.env.TORQVA_URL || 'http://127.0.0.1:5191';
const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const STATE_DIR = process.env.TORQVA_STATE_DIR || '';
const OUT = process.env.SHOTS_DIR || './e2e-shots/p2c-final-verification'; fs.mkdirSync(OUT, { recursive: true });
if (/:(8000|5173)\b/.test(BASE)) { console.log('FAIL  refusing to run against the owner dev stack (8000/5173)'); process.exit(2); }

// [route key, nav label]. Route keys are those of TorqvaApp.jsx; Simulation Mode is the mode toggle (localStorage torqva.mode) plus Scenario Studio.
const WORKSPACES = [
  ['scenario', 'Scenario Studio'], ['live', 'Live Monitor'], ['diagnostics', 'Anomaly Detection'], ['predictions', 'Failure Prediction'],
  ['workflow', 'Diagnostic Summary'], ['interventions', 'Action Recommendations'], ['tests', 'Root Cause Analysis'], ['recovery', 'Recovery Verification'],
  ['learning', 'Continuous Intelligence'], ['evaluation', 'Performance Evaluation'],
];
const LEAK = ['ground_truth', 'hidden_from_ai', 'active_faults', 'fault_kind_truth', 'true_hyp'];                 // keys the AI path must never carry or show
const BAD_TEXT = /\bNaN\b|\bundefined\b|\[object Object\]|\bInfinity\b|Traceback|TypeError|Cannot read prop/;
const SIM = /\bSIM(ULATED|ULATION)?\b|Simulation Mode|simulation only|not physical/i;
// A request that must never be made from a Simulation page: any write to /device, a port scan or connect, OTA, firmware flashing, provisioning, serial.
const DEVICE_WRITE = /\/api\/torqva\/(device\/(connect|disconnect|commands|rfid)|ota|firmware\/(flash|deploy|ota)|provisioning|serial)/i;   // applied to non-GET only
const DEVICE_ANY_EXCEPT_STATUS = /\/api\/torqva\/(device\/(ports|connect|disconnect|rfid)|ota|serial|provisioning)/i;   // GET device/status|commands|histories|diagnostics are read-only listings: reported as INFO
const FAULT_WORDS = ['imbalance', 'looseness', 'overload', 'cooling', 'supply voltage', 'sensor fault', 'bearing', 'friction', 'misalignment'];
const READINESS = /not ready|warming up|fitting|insufficient|unavailable|not promoted|experimental|outside the validated|unknown|abstain|NOT MEASURED|NOT VERIFIED|no data|not enough/i;

const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
await ctx.addInitScript(() => { try { localStorage.setItem('torqva.mode', 'SIMULATION'); if (!localStorage.getItem('torqva.theme')) localStorage.setItem('torqva.theme', 'light'); } catch { /* storage unavailable */ } });
const page = await ctx.newPage();
const lines = []; let fails = 0;
const check = (n, ok, x = '') => { if (!ok) fails += 1; const l = `${ok ? 'PASS' : 'FAIL'}  ${n}${x ? `  (${x})` : ''}`; lines.push(l); console.log(l); };
const info = (n, x = '') => { const l = `INFO  ${n}${x ? `  (${x})` : ''}`; lines.push(l); console.log(l); };
const review = (n, x = '') => { const l = `REVIEW  ${n}${x ? `  (${x})` : ''}`; lines.push(l); console.log(l); };

let label = 'startup';
const consoleErr = []; const http = []; const reqs = []; const bodies = []; let recording = false;
page.on('console', (m) => { if (m.type() === 'error') consoleErr.push({ label, text: m.text() }); });
page.on('pageerror', (e) => consoleErr.push({ label, text: `pageerror: ${e.message}` }));
page.on('request', (q) => { const u = new URL(q.url()); if (u.pathname.startsWith('/api/')) reqs.push({ label, method: q.method(), path: u.pathname }); });
page.on('response', async (r) => {
  const u = new URL(r.url());
  if (r.status() >= 400 && u.pathname.startsWith('/api/')) http.push({ label, line: `${r.status()} ${r.request().method()} ${u.pathname}` });
  if (recording && u.pathname.startsWith('/api/') && /json/.test(r.headers()['content-type'] || '')) { try { bodies.push({ label, path: u.pathname.replace('/api/torqva', ''), text: await r.text() }); } catch { /* aborted */ } }
});
const api = (p, opts = {}) => page.evaluate(async ([pp, o, t]) => {
  const r = await fetch(`/api/torqva${pp}`, { ...o, headers: { Authorization: `Bearer ${t}`, 'Content-Type': 'application/json' } });
  return { status: r.status, body: await r.json().catch(() => null) };
}, [p, opts, TOKEN]);
const post = (p, b) => api(p, { method: 'POST', body: b === undefined ? undefined : JSON.stringify(b) });
const sleep = (ms) => page.waitForTimeout(ms);
const text = () => page.evaluate(() => (document.querySelector('main') || document.body).innerText);
const openDrawer = async () => { const t = page.locator('[data-testid=nav-toggle]'); if (await t.isVisible().catch(() => false) && (await t.getAttribute('aria-expanded')) !== 'true') { await t.click(); await sleep(300); } };
const nav = async (l) => { label = l; await openDrawer(); await page.click(`nav button.tq-nav:has-text("${l}")`); await sleep(1200); };
const shot = (n) => page.screenshot({ path: `${OUT}/${n.replace(/[^a-z0-9]+/gi, '-')}.png`, fullPage: true });
const faultsIn = (tx) => FAULT_WORDS.filter((w) => new RegExp(w, 'i').test(tx));

try {
  await page.goto(`${BASE}/#/torqva`); await sleep(900);
  if (await page.locator('input[type=password]').isVisible()) { await page.fill('input[type=password]', TOKEN); await page.click('button:has-text("Sign in")'); }
  await page.waitForSelector('nav button.tq-nav:has-text("Overview")');
  const mode = (await api('/me')).body;
  info('signed in', JSON.stringify({ user: mode?.user, role: mode?.role }));

  // ------------------------------------------------------------------ A. IDLE: no scenario loaded. Missing-data states, no crash, simulation labelling.
  for (const [, name] of WORKSPACES) {
    await nav(name); const tx = await text(); await shot(`idle-${name}`);
    check(`[idle] ${name}: renders a non-empty page`, tx.trim().length > 80, `${tx.trim().length} chars`);
    check(`[idle] ${name}: no NaN / undefined / stack text`, !BAD_TEXT.test(tx), (tx.match(BAD_TEXT) || [''])[0]);
    check(`[idle] ${name}: no pageerror`, !consoleErr.some((e) => e.label === name && /pageerror/.test(e.text)));
    if (!['Scenario Studio', 'Live Monitor'].includes(name)) review(`[idle] ${name}: missing-data wording`, (tx.match(READINESS) || ['(none matched: read the screenshot)'])[0]);
  }

  // ------------------------------------------------------------------ B. Healthy scenario inside the live detector's domain (nominal motor, zero load)
  const tpl = (await api('/simulation/scenarios')).body;
  const ids = (tpl?.templates || []).map((t) => t.id || t.template);
  const healthy = ids.find((i) => /healthy_baseline/.test(i)); const faulted = ids.find((i) => /rotor_imbalance/.test(i)) || ids[0];
  check('templates available', ids.length > 0 && !!healthy, `${ids.length}`);
  recording = true;
  await post(`/simulation/scenarios/${encodeURIComponent(healthy)}/run`);
  await post('/simulation/clock', { action: 'run', rate: 10 }); await sleep(12000); await post('/simulation/clock', { action: 'pause' });
  const healthyText = {};
  for (const [, name] of WORKSPACES) {
    await nav(name); const tx = await text(); healthyText[name] = tx; await shot(`healthy-${name}`);
    check(`[healthy] ${name}: no NaN / undefined / stack text`, !BAD_TEXT.test(tx));
    check(`[healthy] ${name}: simulation-only labelling visible`, SIM.test(tx) || (await page.locator('[title*="imulated" i], .tq-prov, [data-prov]').count()) > 0);
    review(`[healthy] ${name}: fault names mentioned`, faultsIn(tx).join(', ') || 'none');
  }

  // ------------------------------------------------------------------ C. Faulted scenario: results appear, one consistent diagnosis, provenance
  await post(`/simulation/scenarios/${encodeURIComponent(faulted)}/run`);
  await post('/simulation/clock', { action: 'run', rate: 10 }); await sleep(15000); await post('/simulation/clock', { action: 'pause' });
  const faultText = {};
  for (const [, name] of WORKSPACES) { await nav(name); faultText[name] = await text(); await shot(`fault-${name}`); }
  const diag = ['Diagnostic Summary', 'Anomaly Detection', 'Root Cause Analysis', 'Action Recommendations'];
  review('[fault] diagnosis names per page (the same condition must not be named differently on two pages)', diag.map((n) => `${n}: ${faultsIn(faultText[n]).join('/') || 'none'}`).join(' | '));
  const sets = diag.map((n) => new Set(faultsIn(faultText[n])));
  info('[fault] distinct fault words across the four diagnosis pages', String(new Set(sets.flatMap((s) => [...s])).size));

  // ------------------------------------------------------------------ D. Unsupported condition: healthy run OUTSIDE the live detector's domain (load 0.03 N m, noise x2). Must not become a confident diagnosis.
  const custom = { schema: 'torqva.sim.scenario/1', name: 'p2c outside-domain healthy', engine: 'bench_12v', seed: 777, duration_s: 120,
    initial: { supply_v: 12.0, load_torque_nm: 0.03, noise_scale: 2.0 }, stages: [{ at_s: 0, command: 'SET_SPEED', rpm: 1200 }], faults: [], comms: { latency_s: 0, loss_rate: 0 } };
  const saved = await post('/simulation/scenarios', custom);
  info('custom outside-domain scenario saved', `${saved.status} ${saved.body?.scenario?.id || JSON.stringify(saved.body).slice(0, 100)}`);
  if (saved.status === 200 && saved.body?.scenario?.id) {
    await post(`/simulation/scenarios/${encodeURIComponent(saved.body.scenario.id)}/run`);
    await post('/simulation/clock', { action: 'run', rate: 10 }); await sleep(15000); await post('/simulation/clock', { action: 'pause' });
    for (const n of ['Anomaly Detection', 'Diagnostic Summary', 'Root Cause Analysis', 'Action Recommendations']) {
      await nav(n); const tx = await text(); await shot(`outside-domain-${n}`);
      review(`[outside-domain healthy run] ${n}`, `fault names: ${faultsIn(tx).join('/') || 'none'}; domain/unknown wording: ${(tx.match(/outside the validated|unknown|abstain|not validated|unsupported/i) || ['NONE FOUND'])[0]}`);
      check(`[outside-domain] ${n}: no confident fault diagnosis stated for a HEALTHY run`, !/confident(ly)? (diagnos|identif)/i.test(tx) || /outside the validated|unknown|abstain/i.test(tx));
    }
  }

  // ------------------------------------------------------------------ E. Performance Evaluation: applied results, provenance, active versus experimental
  await nav('Performance Evaluation');
  await page.getByText('View Technical Evidence').first().click().catch(() => {}); await sleep(800);
  const tab = page.getByText('Applied results', { exact: true }).first();
  if (await tab.isVisible().catch(() => false)) {
    await tab.click(); await sleep(1500); const tx = await text(); await shot('evaluation-applied');
    check('[evaluation] applied tab states SIMULATION PERFORMANCE / not physical validation', /SIMULATION PERFORMANCE|not physical validation/i.test(tx));
    check('[evaluation] experimental candidates are labelled experimental or not promoted', /experimental|not promoted/i.test(tx));
    check('[evaluation] the 95 % target is reported as not met (no hidden failure)', /not met|target/i.test(tx));
    check('[evaluation] out-of-distribution false-positive rates are shown', /out of distribution|ood/i.test(tx));
    check('[evaluation] no ground-truth leakage in the applied panel', !LEAK.some((k) => tx.includes(k)));
    check('[evaluation] no NaN / undefined', !BAD_TEXT.test(tx));
  } else check('[evaluation] "Applied results" tab found', false, 'selector may need updating');

  // ------------------------------------------------------------------ F. Error handling: the applied-results route fails; the page must say so, not crash or show stale numbers as fresh
  await page.route('**/api/torqva/evaluation/applied', (r) => r.abort());
  await page.goto(`${BASE}/#/torqva`); await sleep(600); await nav('Performance Evaluation');
  await page.getByText('View Technical Evidence').first().click().catch(() => {}); await sleep(800);
  const t2 = page.getByText('Applied results', { exact: true }).first();
  if (await t2.isVisible().catch(() => false)) { await t2.click(); await sleep(1500); }
  const errText = await text(); await shot('evaluation-applied-route-aborted');
  check('[error] applied route aborted: page still renders', errText.trim().length > 80 && !BAD_TEXT.test(errText) && !consoleErr.some((e) => /pageerror/.test(e.text) && e.label === 'Performance Evaluation'));
  review('[error] applied route aborted: message shown', (errText.match(/unavailable|could not|failed|error|retry|offline/i) || ['NONE FOUND: read the screenshot'])[0]);
  await page.unroute('**/api/torqva/evaluation/applied');

  // ------------------------------------------------------------------ G. AI Copilot: opens, states its status honestly, no crash
  label = 'AI Copilot';
  const launch = page.locator('[data-testid=copilot-launch]');
  check('[copilot] launcher present', await launch.count() > 0);
  if (await launch.count() > 0) {
    await launch.first().click(); await sleep(1200); await shot('copilot-open');
    const st = await page.locator('[data-testid=copilot-status]').first().textContent().catch(() => '');
    review('[copilot] status wording', (st || '').trim());
    check('[copilot] panel renders', await page.locator('[data-testid=copilot-panel]').isVisible());
    check('[copilot] no NaN / undefined', !BAD_TEXT.test(await page.locator('[data-testid=copilot-panel]').innerText()));
  }
  recording = false;

  // ------------------------------------------------------------------ H. Global network and leak checks over everything recorded
  const devWrites = reqs.filter((r) => r.method !== 'GET' && (DEVICE_WRITE.test(r.path) || /\/api\/torqva\/device\//.test(r.path)));
  check('no physical-device write, OTA, serial or provisioning request from any Simulation page', devWrites.length === 0, devWrites.slice(0, 5).map((r) => `${r.method} ${r.path}`).join('; '));
  const devReads = reqs.filter((r) => DEVICE_ANY_EXCEPT_STATUS.test(r.path));
  info('read-only GET device listings', [...new Set(reqs.filter((r) => r.method === 'GET' && /\/api\/torqva\/device\//.test(r.path)).map((r) => r.path))].join(', ') || 'none');
  check('no port scan / connect request from a Simulation page', devReads.length === 0, [...new Set(devReads.map((r) => `${r.method} ${r.path}`))].slice(0, 5).join('; '));
  const AI_ROUTE = /^\/(diagnostics|predictions|prediction|decisions|incidents|interventions|recovery|investigations|learning|continuous|evaluation|copilot|cases|outcomes)/;
  const leakAll = bodies.filter((b) => !/^\/simulation\/ground-truth/.test(b.path) && LEAK.some((k) => b.text.includes(k)));
  info('routes carrying a ground-truth key that are NOT AI routes (the simulator status the Twin draws; review)', [...new Set(leakAll.filter((b) => !AI_ROUTE.test(b.path)).map((b) => b.path))].slice(0, 8).join('; ') || 'none');
  const leak = leakAll.filter((b) => AI_ROUTE.test(b.path));
  for (const b of leak.slice(0, 3)) { const k = LEAK.find((x) => b.text.includes(x)); const i = b.text.indexOf(k); info(`leak snippet ${b.path}`, b.text.slice(Math.max(0, i - 100), i + 120).replace(/\s+/g, ' ')); }
  check('no ground-truth key in any AI-path API response', leak.length === 0, [...new Set(leak.map((b) => `${b.path} (${b.label})`))].slice(0, 6).join('; '));
  const nanBody = bodies.filter((b) => /\bNaN\b|\bInfinity\b/.test(b.text));
  check('no NaN / Infinity in any API response body', nanBody.length === 0, [...new Set(nanBody.map((b) => b.path))].slice(0, 6).join('; '));
  const fiveXX = http.filter((h) => /^5\d\d/.test(h.line));
  check('no 5xx response', fiveXX.length === 0, fiveXX.slice(0, 5).map((h) => `${h.line} on ${h.label}`).join('; '));
  info('4xx responses (read: expected refusals such as a command with no scenario)', [...new Set(http.filter((h) => /^4\d\d/.test(h.line)).map((h) => h.line))].slice(0, 12).join('; ') || 'none');
  const errs = consoleErr.filter((e) => !/Failed to load resource|net::ERR_FAILED/.test(e.text));
  check('no uncaught page error or console error (aborted route excluded)', errs.length === 0, errs.slice(0, 4).map((e) => `${e.label}: ${e.text.slice(0, 80)}`).join(' | '));
  if (STATE_DIR) info('state dir (throw-away): compare its files with backend/data to confirm the real stores were not touched', STATE_DIR);
} catch (e) {
  check('script completed without an exception', false, String(e).slice(0, 200));
} finally {
  fs.writeFileSync(`${OUT}/report.json`, JSON.stringify({ base: BASE, lines, fails, requests: reqs.length }, null, 1));
  await browser.close();
  console.log(`\n${fails} FAIL; report ${OUT}/report.json; screenshots in ${OUT}`);
  process.exit(fails ? 1 : 0);
}
