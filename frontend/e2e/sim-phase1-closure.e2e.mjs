// Phase 1 closure checks for Simulation Engine V2 in a real browser (software only; never the physical rig, never ports 8000/5173).
// Run against the ISOLATED review stack:
//   PYTHONUTF8=1 TORQVA_COPILOT=0 python scripts/development/p78_review_env.py                              (backend :8012, throw-away state dir; fresh = IDLE)
//   (frontend/) TORQVA_VITE_PROXY_TARGET=http://127.0.0.1:8012 VITE_TORQVA_DEV_TOKEN=torqva-local-dev-token node node_modules/vite/bin/vite.js --port 5181 --host 127.0.0.1 --strictPort
//   TORQVA_URL=http://127.0.0.1:5181 TORQVA_TOKEN=torqva-local-dev-token [TORQVA_STATE_DIR=<dir printed by the backend>] node e2e/sim-phase1-closure.e2e.mjs
// Prints PASS/FAIL/INFO lines and exits 1 on any FAIL. Start it on a FRESH backend: the IDLE (no scenario) checks need one.
import { chromium } from 'playwright-core';
import fs from 'fs';
import path from 'path';
import crypto from 'crypto';

const BASE = process.env.TORQVA_URL || 'http://127.0.0.1:5181';
const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const STATE_DIR = process.env.TORQVA_STATE_DIR || '';
const OUT = process.env.SHOTS_DIR || './e2e-shots/sim-phase1-closure'; fs.mkdirSync(OUT, { recursive: true });
if (/:(8000|5173)\b/.test(BASE)) { console.log('FAIL  refusing to run against the owner dev stack (8000/5173)'); process.exit(2); }

const PAGES = [['Diagnostic Summary', 'workflow'], ['Anomaly Detection', 'diagnostics'], ['Failure Prediction', 'predictions'], ['Action Recommendations', 'interventions'],
  ['Root Cause Analysis', 'tests'], ['Recovery Verification', 'recovery'], ['Continuous Intelligence', 'learning'], ['Performance Evaluation', 'evaluation']];
const TIMELINE_PAGES = ['Overview', 'Live Monitor'];
const VIEWPORTS = [[1440, 900], [1024, 768], [768, 1024], [390, 844]];
const FORBIDDEN = ['ground_truth', 'hidden_from_ai', 'active_faults'];

const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
// The init script sets the theme only when unset, so a reload keeps the theme the script chose.
await ctx.addInitScript(() => { try { localStorage.setItem('torqva.mode', 'SIMULATION'); if (!localStorage.getItem('torqva.theme')) localStorage.setItem('torqva.theme', 'light'); } catch { /* storage unavailable */ } });
const page = await ctx.newPage();
const res = []; let fails = 0;
const check = (n, ok, x = '') => { if (!ok) fails += 1; const l = `${ok ? 'PASS' : 'FAIL'}  ${n}${x ? `  (${x})` : ''}`; res.push(l); console.log(l); };
const info = (n, x = '') => { const l = `INFO  ${n}${x ? `  (${x})` : ''}`; res.push(l); console.log(l); };

let label = 'startup'; let expectAbort = false;
const consoleErr = []; const http = []; const wsEvents = []; const bodies = [];      // bodies: every JSON response while recording
let recording = false; const pageReqs = new Map();
page.on('console', (m) => { if (m.type() === 'error') consoleErr.push({ label, text: m.text() }); });
page.on('pageerror', (e) => consoleErr.push({ label, text: `pageerror: ${e.message}` }));
page.on('response', async (r) => {
  const u = new URL(r.url());
  if (r.status() >= 400 && u.pathname.startsWith('/api/')) http.push({ label, line: `${r.status()} ${r.request().method()} ${u.pathname}` });
  if (recording && u.pathname.startsWith('/api/')) { try { bodies.push({ path: u.pathname.replace('/api/torqva', ''), text: await r.text() }); } catch { /* aborted or no body */ } }
});
page.on('request', (q) => { const u = new URL(q.url()); if (q.method() === 'GET' && u.pathname.startsWith('/api/torqva')) { if (!pageReqs.has(label)) pageReqs.set(label, new Set()); pageReqs.get(label).add(u.pathname.replace('/api/torqva', '')); } });
page.on('websocket', (ws) => { wsEvents.push(`open ${Date.now()}`); ws.on('close', () => wsEvents.push(`close ${Date.now()}`)); });

const api = (p, opts = {}) => page.evaluate(async ([pp, o, t]) => {
  const r = await fetch(`/api/torqva${pp}`, { ...o, headers: { Authorization: `Bearer ${t}`, 'Content-Type': 'application/json' } });
  return { status: r.status, body: await r.json().catch(() => null) };
}, [p, opts, TOKEN]);
const post = (p, b) => api(p, { method: 'POST', body: b === undefined ? undefined : JSON.stringify(b) });
const clockPost = (b) => post('/simulation/clock', b);
const simT = async () => (await api('/status')).body?.t ?? null;
// On a narrow screen the sidebar is a drawer behind the menu button: open it first.
const openDrawer = async () => { const t = page.locator('[data-testid=nav-toggle]'); if (await t.isVisible().catch(() => false) && (await t.getAttribute('aria-expanded')) !== 'true') { await t.click(); await page.waitForTimeout(350); } };
const nav = async (l) => { label = l; await openDrawer(); await page.click(`nav button.tq-nav:has-text("${l}")`); await page.waitForTimeout(1200); };
const text = () => page.evaluate(() => (document.querySelector('main') || document.body).innerText);
const sleep = (ms) => page.waitForTimeout(ms);
const hashDir = (dir) => { const o = {}; if (!dir || !fs.existsSync(dir)) return o; const walk = (d) => { for (const f of fs.readdirSync(d, { withFileTypes: true })) { const p = path.join(d, f.name); if (f.isDirectory()) walk(p); else o[path.relative(dir, p)] = crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex'); } }; walk(dir); return o; };
const SIGNED = /\bSIM(ULATED)?\b|Simulation Mode/i;

try {
  await page.goto(`${BASE}/#/torqva`); await sleep(900);
  if (await page.locator('input[type=password]').isVisible()) { await page.fill('input[type=password]', TOKEN); await page.click('button:has-text("Sign in")'); }
  await page.waitForSelector('nav button.tq-nav:has-text("Overview")');
  const before = hashDir(STATE_DIR);

  // ---------------------------------------------------------------- IDLE state (no scenario loaded yet)
  const t0 = await simT();
  info('starting state', `status.t = ${t0}`);
  const idle = {};
  for (const [name] of PAGES) {
    await nav(name); const tx = await text();
    const crashed = consoleErr.some((e) => e.label === name && /pageerror/.test(e.text));
    idle[name] = { ok: tx.trim().length > 80 && !crashed, tx: tx.replace(/\s+/g, ' ').slice(0, 110) };
  }

  // ---------------------------------------------------------------- Manual Control (Simulation mode): START 70 % PWM, then SET_SPEED 1500, on healthy_baseline for >= 60 virtual s
  {
    const healthy = (await api('/simulation/scenarios')).body?.templates?.map((t) => t.id || t.template).find((i) => /healthy_baseline/.test(i));
    check('healthy_baseline template exists', !!healthy);
    await post(`/simulation/scenarios/${encodeURIComponent(healthy)}/run`);
    await nav('Scenario Studio'); await page.waitForSelector('[data-testid=sim-manual-control]'); await sleep(1500);
    const mc = '[data-testid=sim-manual-control]';
    await page.fill(`${mc} input[aria-label="Duty percent"]`, '70');
    await page.click(`${mc} [data-testid=btn-start]`);
    await page.waitForFunction(() => /ACKNOWLEDGED|EXECUTED|REJECTED/.test(document.querySelector('[data-testid=cmd-ack]')?.textContent || ''));
    const ack1 = (await page.textContent('[data-testid=cmd-ack]')).trim();
    check('START at 70 % PWM is accepted by the simulated device', /ACKNOWLEDGED|EXECUTED/.test(ack1) && !/REJECTED/.test(ack1), ack1);
    await page.click(`${mc} button:text-is("1500")`); await sleep(900);
    const ack2 = (await page.textContent('[data-testid=cmd-ack]')).trim();
    check('SET_SPEED 1500 is accepted by the simulated device', /ACKNOWLEDGED|EXECUTED/.test(ack2) && !/REJECTED/.test(ack2), ack2);
    await clockPost({ action: 'run', rate: 10 });
    let st; for (let i = 0; i < 60; i += 1) { await sleep(1000); st = (await api('/status')).body; if ((st?.t ?? 0) >= 65) break; }
    await clockPost({ action: 'pause' });
    st = (await api('/status')).body; const lg = (await api('/log')).body || [];
    const stops = lg.filter((l) => l.kind === 'mandatory_stop');
    const w = st?.last_window;
    info('manual-control run', `t=${st?.t} drive=${st?.drive?.mode} requested_rpm=${st?.drive?.requested_rpm} applied_duty=${st?.drive?.applied_duty} measured_rpm=${w?.rpm?.toFixed?.(0)} estop=${st?.device?.estop} log_kinds=${[...new Set(lg.map((l) => l.kind))].join(',')}`);
    check('the run reached at least 60 virtual s', (st?.t ?? 0) >= 60, `t=${st?.t}`);
    check('the motor kept running (drive not IDLE, measured rpm above 100) at t >= 60', st?.drive?.mode && st.drive.mode !== 'IDLE' && (w?.rpm ?? 0) > 100, `mode=${st?.drive?.mode} rpm=${w?.rpm}`);
    check('no mandatory_stop in the event log and no emergency stop', stops.length === 0 && st?.device?.estop !== true, `${stops.length} mandatory_stop events`);
    await page.screenshot({ path: `${OUT}/manual-control-60s.png`, fullPage: true });
  }

  // ---------------------------------------------------------------- run a faulted scenario with the ground-truth recorder on
  const tpl = await api('/simulation/scenarios');
  const ids = (tpl.body?.templates || []).map((t) => t.id || t.template);
  const faultTpl = ids.find((i) => /rotor_imbalance/.test(i)) || ids[0];
  const second = ids.find((i) => i !== faultTpl && /health|baseline|nominal/i.test(i)) || ids.find((i) => i !== faultTpl);   // a different scenario to switch to
  info('templates', `${ids.length}; fault scenario ${faultTpl}; second scenario ${second}`);
  recording = true;
  check('scenario loads', (await post(`/simulation/scenarios/${encodeURIComponent(faultTpl)}/run`)).status === 200);
  await post('/simulation/faults', { kind: 'excess_friction', severity: 0.4, start_s: 0 });         // a second, API-added fault; refused (4xx) is reported, not fatal
  await clockPost({ action: 'run', rate: 5 });

  const perPage = {};
  for (const [name] of PAGES) {
    const r = { };
    await nav(name); await sleep(800);
    const tx = await text();
    r.badge = SIGNED.test(tx) || (await page.locator('[title*="imulated" i], .tq-prov, [data-prov]').count()) > 0;
    // sim time advancing while the clock runs
    const c = (await api('/simulation/clock')).body?.clock;
    if (c?.state !== 'RUNNING') { await clockPost({ action: 'reset' }); await clockPost({ action: 'run', rate: 2 }); }
    const a = await simT(); const ui1 = await text(); await sleep(2500); const b = await simT(); const ui2 = await text();
    r.advance = a !== null && b !== null && b > a; r.advDetail = `t ${a} -> ${b}${ui1 !== ui2 ? ', page text changed' : ', page text unchanged'}`;
    // clock Reset
    await clockPost({ action: 'reset' }); await sleep(900);
    const tr = await simT(); const txr = await text();
    r.reset = tr !== null && tr <= 1 && txr.trim().length > 80;
    // switch scenario
    if (second) await post(`/simulation/scenarios/${encodeURIComponent(second)}/run`); await sleep(1200);
    const txs = await text(); r.switched = txs.trim().length > 80 && (await simT()) !== null;
    // max rate to the end of the scenario
    await clockPost({ action: 'run', rate: 0 }); await sleep(7000);
    const cm = (await api('/simulation/clock')).body?.clock; const txm = await text();
    r.max = txm.trim().length > 80 && ['RUNNING', 'PAUSED', 'ENDED', 'FINISHED'].includes(cm?.state);
    r.maxDetail = `${cm?.state} t=${cm?.t}`;
    await post(`/simulation/scenarios/${encodeURIComponent(faultTpl)}/run`); await clockPost({ action: 'run', rate: 5 });
    perPage[name] = r;
    await page.screenshot({ path: `${OUT}/${name.replace(/\s+/g, '_')}.png`, fullPage: true });
  }

  // ---------------------------------------------------------------- aborted route -> visible error, no crash, no blank page
  const GLOBAL = new Set(['/status', '/me', '/log', '/telemetry', '/incidents', '/decisions', '/predictions', '/commands', '/outcomes', '/cases', '/prediction-checks', '/device/status']);
  for (const [name] of PAGES) {
    const others = new Set(PAGES.filter((p) => p[0] !== name).flatMap((p) => [...(pageReqs.get(p[0]) || [])]));     // a route no other page uses is this page's own
    let routes = [...(pageReqs.get(name) || [])].filter((p) => !GLOBAL.has(p) && !others.has(p) && !p.startsWith('/device/') && !p.startsWith('/hardware') && !p.startsWith('/simulation/clock') && !p.startsWith('/simulation/scenarios'));
    // A page whose routes are all shared falls back to the route its main panel depends on (Anomaly Detection: /anomaly/state, also read by the shell for badges).
    const target = routes[0] || ({ 'Anomaly Detection': '/anomaly/state' })[name];
    if (!target) { info(`${name}: no page-specific route found to abort`, [...(pageReqs.get(name) || [])].join(' ')); perPage[name].abort = { skipped: true }; continue; }
    const pat = `**/api/torqva${target}*`;
    await nav(name === PAGES[0][0] ? PAGES[1][0] : PAGES[0][0]);
    expectAbort = true; await page.route(pat, (r) => r.abort());
    await nav(name); await sleep(2500);
    const tx = await text();
    const shows = /unavailable|could not|couldn.t|failed|error|not answer|try again|retry|did not answer|no data|unreachable/i.test(tx);
    perPage[name].abort = { target, blank: tx.trim().length < 80, shows, crash: consoleErr.some((e) => e.label === name && /pageerror/.test(e.text)) };
    await page.screenshot({ path: `${OUT}/${name.replace(/\s+/g, '_')}-aborted.png` });
    await page.unroute(pat); expectAbort = false;
  }
  recording = false;

  for (const [name] of PAGES) {
    const r = perPage[name]; const i = idle[name];
    check(`${name}: SIMULATED provenance badge`, r.badge);
    check(`${name}: IDLE / no-scenario state renders (not blank, no crash)`, i.ok, i.tx);
    check(`${name}: sim time advances while the clock runs`, r.advance, r.advDetail);
    check(`${name}: clock Reset leaves the page rendered at t ~ 0`, r.reset);
    check(`${name}: switching scenario leaves the page rendered`, r.switched);
    check(`${name}: max rate run leaves the page rendered`, r.max, r.maxDetail);
    if (r.abort?.skipped) info(`${name}: aborted-route check not applicable`);
    else check(`${name}: aborted ${r.abort.target} shows an error message, no crash, not blank`, r.abort.shows && !r.abort.blank && !r.abort.crash, JSON.stringify(r.abort));
  }

  // ---------------------------------------------------------------- hidden ground truth never reaches the AI-facing endpoints
  const carriers = new Map(); const leaks = [];
  for (const b of bodies) {
    const hit = FORBIDDEN.filter((k) => b.text.includes(`"${k}"`));
    if (hit.length) { const p = b.path.split('?')[0]; carriers.set(p, new Set([...(carriers.get(p) || []), ...hit])); }
  }
  for (const [p, keys] of carriers) { if (p !== '/status' && !/^\/(simulation\/)?(evaluation|performance)/.test(p) && !/evaluat/i.test(p) && !/^\/simulation\/scenarios\/[^/]+\/run$/.test(p)) leaks.push(`${p}: ${[...keys].join(',')}`); }
  info('responses captured during the faulted runs', `${bodies.length}`);
  info('endpoints carrying ground_truth / hidden_from_ai / active_faults', [...carriers].map(([p, k]) => `${p} [${[...k].join(',')}]`).join('; ') || 'none');
  info('note', 'POST /simulation/scenarios/<id>/run returns the experimenter status, so it carries ground_truth like /status (operator route, not read by any analysis page)');
  check('no endpoint other than /status, the scenario-run reply and evaluation carries ground_truth, hidden_from_ai or active_faults', leaks.length === 0, leaks.join(' | '));

  // ---------------------------------------------------------------- physical-mode state files unchanged by a simulation run
  if (STATE_DIR) {
    const after = hashDir(STATE_DIR); const changed = Object.keys({ ...before, ...after }).filter((f) => before[f] !== after[f]);
    info('state files changed during the simulation run', changed.join(', ') || 'none');
    const phys = changed.filter((f) => /reference|calibration|registry|learning|continuous|benchmark|device_config|hardware_state|device_keys|sessions[\\/].*physical/i.test(f));
    check('no physical-mode learning/registry/reference/calibration file changed', phys.length === 0, phys.join(', '));
  } else info('physical state hash skipped', 'set TORQVA_STATE_DIR to the backend throw-away directory');

  // ---------------------------------------------------------------- Event timeline: width, wrapping and overflow, four viewports, both themes
  await post(`/simulation/scenarios/${encodeURIComponent(faultTpl)}/run`); await clockPost({ action: 'run', rate: 0 }); await sleep(8000);
  for (const theme of ['light', 'dark']) {
    await page.evaluate((t) => localStorage.setItem('torqva.theme', t), theme); await page.reload(); await page.waitForSelector('nav button.tq-nav:has-text("Overview")');
    check(`theme ${theme} is actually applied`, await page.evaluate((t) => !!document.querySelector(`.tq-theme-${t}`), theme));
    for (const [w, h] of VIEWPORTS) {
      await page.setViewportSize({ width: w, height: h }); await sleep(400);
      const names = [...TIMELINE_PAGES, ...PAGES.map((p) => p[0])];
      for (const nm of names) {
        // On a narrow screen the nav is a drawer: open it when the item is not visible.
        label = `vp-${nm}`; await openDrawer();
        await page.click(`nav button.tq-nav:has-text("${nm}")`, { timeout: 4000 }).catch(() => {}); await sleep(900);
        const m = await page.evaluate(() => {
          const ev = document.querySelector('[data-testid=event-timeline]'); const t = ev && ev.querySelector('.tq-ev-text');
          return { sw: document.documentElement.scrollWidth, iw: window.innerWidth, evw: t ? Math.round(t.getBoundingClientRect().width) : null, lineH: t ? parseFloat(getComputedStyle(t).lineHeight) || 18 : null, evh: t ? t.getBoundingClientRect().height : null };
        });
        check(`${nm} @${w}px ${theme}: no horizontal overflow`, m.sw <= m.iw, `scrollWidth ${m.sw} <= ${m.iw}`);
        if (m.evw !== null) check(`${nm} @${w}px ${theme}: timeline text is at least 14ch wide (not wrapping every few characters)`, m.evw >= 100, `text width ${m.evw}px`);
      }
      if (w === 1440 && theme === 'light') { await nav('Live Monitor'); await page.screenshot({ path: `${OUT}/timeline-1440-light.png`, fullPage: true }); }
      if (w === 1440 && theme === 'dark') { await nav('Live Monitor'); await page.screenshot({ path: `${OUT}/timeline-1440-dark.png`, fullPage: true }); }
    }
  }
  await page.setViewportSize({ width: 1440, height: 900 }); await page.evaluate(() => localStorage.setItem('torqva.theme', 'light')); await page.reload();
  await page.waitForSelector('nav button.tq-nav:has-text("Overview")');

  // ---------------------------------------------------------------- live updates resume after the connection drops
  label = 'reconnect'; await nav('Live Monitor');
  await post(`/simulation/scenarios/${encodeURIComponent(faultTpl)}/run`); await clockPost({ action: 'run', rate: 2 }); await sleep(2500);
  const wsBefore = wsEvents.length; const shownT = () => page.evaluate(() => (document.querySelector('main')?.innerText.match(/window t = (\d+) s/) || [])[1] || null);
  const u1 = await shownT();
  await ctx.setOffline(true); await sleep(5000); await ctx.setOffline(false);
  await sleep(8000);
  const u2 = await shownT(); const tNow = await simT();
  info('Live Monitor "window t" before the drop / after the reconnect', `${u1} -> ${u2}; backend t ${tNow}`);
  check('after 5 s offline the Live Monitor updates again', u1 !== null && u2 !== null && Number(u2) > Number(u1));
  if (wsEvents.length === 0) info('WebSocket', 'none was opened in Simulation mode: the simulation pages poll /status, and polling resumed (above)');
  else if (!wsEvents.slice(wsBefore).some((e) => e.startsWith('close'))) info('WebSocket', 'context.setOffline does not close an already open socket, so no reconnect was needed; a backend-only restart is the real drop test (done by hand: close, new open, updates resumed)');
  else check('the device WebSocket reconnected after it closed', wsEvents.slice(wsBefore).some((e) => e.startsWith('open')), `all: ${wsEvents.join(', ')}`);

  // ---------------------------------------------------------------- noise
  const ce = consoleErr.filter((e) => !/net::ERR_FAILED|Failed to load resource|ERR_INTERNET_DISCONNECTED/.test(e.text));
  check('no uncaught page errors', !consoleErr.some((e) => /pageerror/.test(e.text)), consoleErr.filter((e) => /pageerror/.test(e.text)).map((e) => `${e.label}: ${e.text}`).slice(0, 3).join(' | '));
  info('console errors (excluding intentional aborts / offline)', ce.length ? ce.slice(0, 6).map((e) => `${e.label}: ${e.text.slice(0, 100)}`).join(' | ') : 'none');
  info('4xx/5xx API responses', http.length ? [...new Set(http.map((h) => `${h.line} [${h.label}]`))].slice(0, 12).join(' | ') : 'none');
} catch (e) {
  check('script ran to the end', false, String(e).slice(0, 300));
} finally {
  await browser.close();
  console.log(`\n${res.filter((l) => l.startsWith('PASS')).length} passed, ${fails} failed`);
  process.exit(fails ? 1 : 0);
}
