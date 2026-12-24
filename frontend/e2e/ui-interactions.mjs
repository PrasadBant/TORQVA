// Interaction verification of the web app in a real browser: routes, persistence, keyboard, buttons, Manual Control, failure states, duplicate requests
// and WebGL lifecycle. Run it against an isolated review stack only; it refuses the ports of the running application.
//   TORQVA_URL=<app with a simulation backend> RIG_URL=<app with a software-simulated board> TORQVA_AUDIT_OUT=<dir> node e2e/ui-interactions.mjs [--all] [--only=nav,keys]
// Sections: nav, persist, keys, manual, failures, webgl (the default run, about two minutes) and the slow sweeps buttons and dup (--all or --only, several minutes). The button and failure sections never let a write request reach the backend.
// The manual section commands the SIMULATED board of RIG_URL and always leaves it stopped. Exit code 1 when a check fails.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const UI = process.env.TORQVA_URL;
const RIG = process.env.RIG_URL;
const OUT = process.env.TORQVA_AUDIT_OUT;
const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
if (!UI) throw new Error('set TORQVA_URL to an isolated review server');
for (const u of [UI, RIG]) if (u && /:(5173|8000)\b/.test(u)) throw new Error('refusing to run against the running application: use an isolated review stack');
if (!OUT) throw new Error('set TORQVA_AUDIT_OUT to a folder outside the repository');
fs.mkdirSync(OUT, { recursive: true });
const only = (process.argv.find((a) => a.startsWith('--only='))?.slice(7) || '').split(',').filter(Boolean);

const ROUTES = ['overview', 'live', 'twin', 'workflow', 'diagnostics', 'predictions', 'tests', 'interventions', 'recovery', 'learning', 'evaluation', 'edgeai', 'scenario', 'lab', 'data',
  'device/connections', 'device/hardware', 'device/configuration/pins', 'device/configuration/calibration', 'device/configuration/motor', 'device/configuration/peripherals', 'device/diagnostics', 'firmware'];

const results = [];
const notes = [];
const check = (section, name, ok, detail = '') => results.push({ section, name, ok: !!ok, detail: String(detail).slice(0, 300) });
const note = (section, text) => notes.push(`${section}: ${text}`);

const browser = await chromium.launch({ executablePath: CHROME, headless: true });

/** A page with its own storage. Mode and theme are seeded once per tab, so a reload shows what the app itself stored. */
async function open({ mode = 'SIMULATION', theme = 'light', url = UI, width = 1600, height = 900 } = {}) {
  const context = await browser.newContext({ viewport: { width, height }, reducedMotion: 'reduce', acceptDownloads: true });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message.slice(0, 200)));
  page.on('console', (m) => { if (m.type() === 'error' || /WebGL contexts|context lost/i.test(m.text())) errors.push(m.text().slice(0, 200)); });
  await page.addInitScript(({ mode, theme, token }) => {
    if (sessionStorage.getItem('e2e.seeded')) return;
    sessionStorage.setItem('e2e.seeded', '1'); sessionStorage.setItem('torqva.token', token);
    localStorage.setItem('torqva.mode', mode); localStorage.setItem('torqva.theme', theme); localStorage.setItem('torqva.navgroups', '[]');
  }, { mode, theme, token: TOKEN });
  return { context, page, errors, url };
}
const boot = async (s, route = 'overview') => { await s.page.goto(`${s.url}/#/${route}`); await s.page.waitForSelector('.tq-main', { timeout: 20000 }); };
const settle = async (page, ms = 250) => {
  await page.waitForTimeout(ms);
  await page.waitForFunction(() => ![...document.querySelectorAll('.tq-main .tq-spin')].some((e) => e.getClientRects().length), null, { timeout: 8000 }).catch(() => {});
};
const go = async (page, route) => { await page.evaluate((h) => { location.hash = h; }, `#/${route}`); await settle(page); };
const hash = (page) => page.evaluate(() => location.hash);
const mainText = (page) => page.evaluate(() => document.querySelector('.tq-main')?.innerText || '');

// ---------------------------------------------------------------- routes
async function nav() {
  for (const mode of ['SIMULATION', 'PHYSICAL']) {
    const s = await open({ mode }); const { page } = s; await boot(s);
    for (const r of ROUTES) {
      const before = s.errors.length;
      await go(page, r);
      const text = await mainText(page);
      check('nav', `${mode} #/${r} opens`, (await hash(page)) === `#/${r}` && text.trim().length > 40 && s.errors.length === before, s.errors.slice(before).join(' | ') || `${await hash(page)} ${text.slice(0, 60)}`);
    }
    const items = page.locator('.tq-nav');
    const n = await items.count();
    const bad = [];
    for (let i = 0; i < n; i++) {
      const it = items.nth(i); await it.click(); await settle(page, 80);
      if ((await it.getAttribute('aria-current')) !== 'page' || !(await hash(page)).startsWith('#/')) bad.push(await it.innerText());
    }
    check('nav', `${mode} every sidebar entry (${n}) opens its page`, n > 10 && !bad.length, bad.join(', '));
    await go(page, 'no-such-page');
    check('nav', `${mode} unknown route opens Overview`, (await hash(page)) === '#/overview', await hash(page));
    for (const [alias, want] of [['control', '#/device/connections'], ['devices', '#/device/hardware'], ['connection', '#/device/connections']]) {
      await go(page, alias);
      check('nav', `${mode} old link #/${alias}`, (await hash(page)).startsWith(want), await hash(page));
    }
    await go(page, 'live'); await go(page, 'data'); await page.goBack(); await settle(page);
    const back = await hash(page); await page.goForward(); await settle(page);
    check('nav', `${mode} Back and Forward`, back === '#/live' && (await hash(page)) === '#/data', `${back} ${await hash(page)}`);
    await s.context.close();
  }
}

// ---------------------------------------------------------------- persistence
async function persist() {
  const s = await open(); const { page } = s; await boot(s);
  const group = page.locator('.tq-navgroup-btn').filter({ hasText: /engineering/i }).first();     // not the group of the open page, which never folds
  await group.click();
  await page.locator('.tq-collapse, button:has-text("Collapse")').first().click();
  await page.locator('[aria-label="Toggle theme"]').click();
  await page.reload(); await page.waitForSelector('.tq-main');
  check('persist', 'folded navigation group after reload', (await page.locator('.tq-navgroup-btn').filter({ hasText: /engineering/i }).first().getAttribute('aria-expanded')) === 'false');
  check('persist', 'collapsed sidebar after reload', await page.locator('.tq-shell.tq-nav-collapsed').count() === 1);
  check('persist', 'theme after reload', await page.locator('.tq-shell.tq-theme-dark').count() === 1);
  await page.locator('button:has-text("Physical mode")').first().click(); await page.reload(); await page.waitForSelector('.tq-main');
  check('persist', 'mode after reload', (await page.evaluate(() => localStorage.getItem('torqva.mode'))) === 'PHYSICAL');
  await go(page, 'data');
  const tabs = page.locator('.tq-main [role="tablist"]').first().locator('[role="tab"]');
  if (await tabs.count() > 1) {
    await tabs.nth(1).click(); const name = await tabs.nth(1).innerText();
    await go(page, 'live'); await go(page, 'data');
    const sel = await page.locator('.tq-main [role="tablist"] [role="tab"][aria-selected="true"]').first().innerText().catch(() => '');
    note('persist', `Data Engineering tab after leaving and returning: "${sel}" (was "${name}")`);
  }
  await s.context.close();
}

// ---------------------------------------------------------------- keyboard
const focusRing = (page) => page.evaluate(() => {
  const e = document.activeElement; if (!e || e === document.body) return null;
  const seen = (n) => { const c = getComputedStyle(n); return (c.outlineStyle !== 'none' && parseFloat(c.outlineWidth) > 0) || c.boxShadow !== 'none'; };
  const ring = seen(e) || (e.parentElement && seen(e.parentElement)) || [...e.querySelectorAll('*')].some(seen);
  return { name: `${e.tagName.toLowerCase()} "${(e.getAttribute('aria-label') || e.textContent || e.getAttribute('placeholder') || '').trim().slice(0, 30)}"`, ring };
});
const focusIn = (page, sel) => page.evaluate((q) => !!document.activeElement?.closest(q), sel);
const focused = (page, sel) => page.evaluate((q) => !!document.activeElement?.matches(q), sel);

async function popup(s, name, openSel, popSel) {
  const { page } = s;
  const btn = page.locator(openSel).first();
  if (!(await btn.count())) return check('keys', `${name} opener present`, false, openSel);
  await btn.focus(); await page.keyboard.press('Enter'); await page.waitForTimeout(500);
  const opened = await page.locator(popSel).first().isVisible().catch(() => false);
  check('keys', `${name} opens from the keyboard`, opened);
  if (!opened) return;
  // a popup with nothing to act on (an alert list with no alert) keeps the focus on its button
  if (await page.locator(popSel).first().locator('button, a[href], input, select, textarea').count()) check('keys', `${name}: focus moves into it`, await focusIn(page, popSel), JSON.stringify(await focusRing(page)));
  await page.keyboard.press('Escape'); await page.waitForTimeout(350);
  // the drawer stays in the page, off screen: its button says whether it is open
  const closed = popSel === '#tq-nav' ? (await btn.getAttribute('aria-expanded')) === 'false' : !(await page.locator(popSel).first().isVisible().catch(() => false));
  check('keys', `${name}: Escape closes`, closed);
  if (closed) check('keys', `${name}: focus returns to its button`, await focused(page, openSel), JSON.stringify(await focusRing(page)));
  else { await btn.click().catch(() => {}); }
}

async function keys() {
  const s = await open(); const { page } = s; await boot(s); await settle(page);
  const missing = new Set(); let moved = 0;
  for (let i = 0; i < 30; i++) { await page.keyboard.press('Tab'); const f = await focusRing(page); if (f) { moved++; if (!f.ring) missing.add(f.name); } }
  check('keys', 'Tab moves through the shell', moved > 20, `${moved}/30`);
  check('keys', 'focus is visible on every tab stop', !missing.size, [...missing].join(', '));
  await popup(s, 'alerts menu', '[data-testid="alerts-btn"]', '[data-testid="alerts-pop"]');
  await popup(s, 'Copilot panel', '[data-testid="copilot-launch"]', '[data-testid="copilot-panel"]');
  await popup(s, 'recording dialog', '[data-testid="recording-indicator"]', '[data-testid="recording-modal"]');
  for (const r of ['data', 'edgeai', 'predictions', 'device/connections', 'firmware', 'scenario', 'diagnostics', 'evaluation']) {
    if (r === 'firmware') await page.evaluate(() => localStorage.setItem('torqva.mode', 'SIMULATION'));
    await go(page, r);
    const list = page.locator('.tq-main [role="tablist"]:visible').first();
    if (!(await list.count()) || (await list.locator('[role="tab"]').count()) < 2) continue;
    const first = list.locator('[role="tab"][aria-selected="true"]').first();
    if (!(await first.count())) continue;
    const a = await first.innerText(); await first.focus(); await page.keyboard.press('ArrowRight'); await page.waitForTimeout(250);
    const b = await page.evaluate(() => (document.activeElement?.getAttribute('role') === 'tab' ? document.activeElement.innerText : null));
    check('keys', `${r}: arrow keys move in the tab list`, b && b !== a, `from "${a}" to "${b}"`);
  }
  await s.context.close();
  const n = await open({ width: 800, height: 900 }); await boot(n); await settle(n.page);
  await popup(n, 'navigation drawer at 800 px', '[data-testid="nav-toggle"]', '#tq-nav');
  await n.context.close();
}

// ---------------------------------------------------------------- buttons have an effect
/** Lets reads through, answers every write with a refusal, so clicking anything cannot change the backend. Returns the list of attempted writes. */
async function guardWrites(page) {
  const writes = [];
  await page.route('**/api/**', (route) => {
    const q = route.request();
    if (q.method() === 'GET' || q.method() === 'HEAD') return route.continue();
    writes.push(`${q.method()} ${new URL(q.url()).pathname}`);
    return route.fulfill({ status: 409, contentType: 'application/json', body: '{"detail":"blocked by the interface verification"}' });
  });
  return writes;
}
const shape = (page) => page.evaluate(() => {
  const root = document.body;
  const states = [...root.querySelectorAll('[aria-pressed],[aria-selected],[aria-expanded],[aria-checked],[aria-sort],details,dialog,[role="dialog"]')]
    .map((e) => `${e.getAttribute('aria-pressed')}${e.getAttribute('aria-selected')}${e.getAttribute('aria-expanded')}${e.getAttribute('aria-checked')}${e.getAttribute('aria-sort')}${e.open}`).join(',');
  const classes = [...root.querySelectorAll('.tq-main *')].reduce((n, e) => n + String(e.getAttribute('class') || '').length, 0);
  return [location.hash, states, classes, root.querySelectorAll('*').length, (root.innerText || '').replace(/[\d.,:]+/g, '#')].join('|');
});

async function buttons() {
  const suspects = []; const unexplained = []; const skipped = []; let clicked = 0;
  for (const mode of ['SIMULATION', 'PHYSICAL']) {
    const routes = mode === 'SIMULATION' ? ROUTES.filter((r) => !r.startsWith('device/') && r !== 'firmware') : ROUTES.filter((r) => r.startsWith('device/') || ['overview', 'live', 'diagnostics', 'recovery', 'firmware', 'data'].includes(r));
    const run = async (list) => {
      const s = await open({ mode }); const { page } = s;
      const writes = await guardWrites(page);
      let effects = 0;
      page.on('download', () => effects++);
      page.on('filechooser', () => effects++);
      page.on('popup', (p) => { effects++; p.close(); });
      const polled = new Set(); let watching = false;                 // a read counts as an effect only if this page did not already make it while idle
      page.on('request', (q) => { const k = q.method() + new URL(q.url()).pathname; if (!watching) polled.add(k); else if (!polled.has(k)) effects++; });
      await page.addInitScript(() => { window.__clip = 0; const c = navigator.clipboard; if (c) c.writeText = async () => { window.__clip++; }; });
      await boot(s);
      for (const r of list) {
        watching = false; polled.clear(); await go(page, r); await page.waitForTimeout(2500); watching = true;
        const found = await page.evaluate(() => {
          const out = []; const seen = new Set();
          document.querySelectorAll('.tq-main button, .tq-main summary').forEach((b, i) => {
            if (!b.checkVisibility?.({ visibilityProperty: true })) return;
            const label = (b.getAttribute('aria-label') || b.innerText || b.title || '').trim().replace(/\s+/g, ' ').slice(0, 40);
            if (b.closest('.tq-t3, .pin3d, .monaco-editor')) return;                       // the 3D toolbars change the canvas, checked separately
            if (b.disabled) { const why = b.title || b.getAttribute('aria-describedby') || b.closest('[title]') || /(select|choose|enter|first|no |unavailable|offline|not |requires|only|load|connect)/i.test(b.closest('section, .tq-card, form, div')?.innerText || ''); if (!why) out.push({ i, label, disabled: true }); return; }
            if (b.getAttribute('aria-pressed') === 'true' || b.getAttribute('aria-selected') === 'true' || b.getAttribute('aria-checked') === 'true') return;
            if (/^(stop|start|full ?screen)\b/i.test(label)) return;
            const key = `${String(b.className).split(' ')[0]}|${label.replace(/\d+/g, '#')}`;
            // at most 10 per page, but charts, exports and copy buttons are always exercised
            const must = /csv|svg|json|png|markdown|export|download|copy|zoom/i.test(label);
            if (seen.has(key) || (!must && seen.size >= 10)) return; seen.add(key);
            out.push({ i, label });
          });
          return out;
        });
        for (const b of found) {
          if (b.disabled) { unexplained.push(`${mode} ${r}: "${b.label}"`); continue; }
          const el = page.locator('.tq-main button, .tq-main summary').nth(b.i);
          const now = (await el.getAttribute('aria-label').catch(() => null)) || (await el.innerText({ timeout: 500 }).catch(() => '')) || '';
          if (now.trim().replace(/\s+/g, ' ').slice(0, 40) !== b.label && b.label) { skipped.push(`${mode} ${r}: "${b.label}"`); continue; }     // the page changed under the index
          const before = await shape(page); const was = effects; const w = writes.length; const clip = await page.evaluate(() => window.__clip);
          try { await el.click({ timeout: 700 }); } catch { skipped.push(`${mode} ${r}: "${b.label}"`); continue; }
          clicked++;
          await page.waitForTimeout(250);
          const same = before === await shape(page) && effects === was && writes.length === w && clip === await page.evaluate(() => window.__clip);
          if (same) suspects.push(`${mode} ${r}: "${b.label}"`);
          await page.keyboard.press('Escape');
          if ((await hash(page)) !== `#/${r}`) await go(page, r);
        }
      }
      check('buttons', `${mode} no page error while clicking (${list[0]}...)`, !s.errors.filter((e) => !/409|Failed to load resource/.test(e)).length, s.errors.filter((e) => !/409|Failed to load/.test(e)).slice(0, 3).join(' | '));
      await s.context.close();
    };
    await Promise.all([0, 1, 2].map((k) => run(routes.filter((_, i) => i % 3 === k))));
  }
  note('buttons', `${clicked} buttons clicked with writes blocked`);
  note('buttons', `no observable effect (check by hand): ${suspects.join('; ') || 'none'}`);
  note('buttons', `not clicked (moved or covered): ${skipped.join('; ') || 'none'}`);
  note('buttons', `disabled with no reason nearby: ${unexplained.join('; ') || 'none'}`);
}

// ---------------------------------------------------------------- Manual Control (software-simulated board)
async function manual() {
  if (!RIG) return note('manual', 'RIG_URL not set: not run');
  const s = await open({ mode: 'PHYSICAL', url: RIG }); const { page } = s; await boot(s);
  const posts = [];
  let holdSpeed = 0;
  await page.route('**/api/torqva/device/commands', async (route) => {
    const q = route.request();
    if (q.method() !== 'POST') return route.continue();
    const body = q.postDataJSON(); posts.push({ ...body, at: Date.now() });
    if (!holdSpeed || body.action !== 'SET_SPEED') return route.continue();
    // a slow ANSWER: the command reaches the backend in order, only its reply is late
    const response = await route.fetch();
    await new Promise((r) => setTimeout(r, holdSpeed));
    return route.fulfill({ response });
  });
  let dialogs = 0; page.on('dialog', (d) => { dialogs++; d.dismiss(); });
  let found = null;
  for (const r of ['live', 'overview']) { await go(page, r); if (await page.getByTestId('btn-stop').count()) { found = r; break; } }
  if (!found) { check('manual', 'Manual Control panel found', false); return s.context.close(); }
  const stop = page.getByTestId('btn-stop');
  const state = () => page.getByTestId('motor-state').innerText().catch(() => '');
  const lastCmd = () => page.getByTestId('last-command').innerText().catch(() => '');
  const one = async (name, act, action) => {
    const n = posts.length; await act(); await page.waitForTimeout(1500);
    const sent = posts.slice(n);
    check('manual', `${name} sends exactly one POST ${action}`, sent.length === 1 && sent[0].action === action, JSON.stringify(sent.map((p) => p.action)));
    const t = await lastCmd();
    check('manual', `${name} shows the device's answer`, new RegExp(`${action}[\\s\\S]*(SENT|ACKNOWLEDGED|EXECUTED)`).test(t), t.replace(/\n/g, ' ').slice(0, 160));
  };
  try {
    await page.waitForFunction(() => !document.querySelector('[data-testid="btn-stop"]')?.disabled, null, { timeout: 15000 });
    check('manual', 'STOP is enabled with the board connected', await stop.isEnabled());
    await one('START', async () => { await page.getByLabel('Duty percent').fill('20'); await page.getByTestId('btn-start').click(); }, 'START');
    await one('SET SPEED', async () => { await page.getByLabel('Speed setpoint rpm').fill('600'); await page.getByTestId('btn-speed').click(); }, 'SET_SPEED');
    await one('STOP', async () => { await stop.click(); }, 'STOP');
    check('manual', 'STOP opens no dialog', !dialogs && !(await page.locator('[role="dialog"]:visible, [role="alertdialog"]:visible').count()));
    holdSpeed = 2500;
    await page.getByTestId('btn-speed').click(); await page.waitForTimeout(300);
    check('manual', 'STOP stays enabled while another command is pending', await stop.isEnabled());
    const n = posts.length; const t0 = Date.now(); await stop.click({ timeout: 1000 }); await page.waitForTimeout(300);
    check('manual', 'STOP is sent at once while another command is pending', posts.slice(n).some((p) => p.action === 'STOP' && p.at - t0 < 500), JSON.stringify(posts.slice(n).map((p) => p.action)));
    await page.waitForTimeout(3000); holdSpeed = 0;
    const after = (await state()).replace(/\n/g, ' ');
    check('manual', 'after a late SET_SPEED answer the motor state still follows STOP', /STOPPED/.test(after), after.slice(0, 200));
    note('manual', `command card after a late SET_SPEED answer and STOP: ${(await lastCmd()).replace(/\n/g, ' ').slice(0, 100)}`);
  } catch (e) {
    check('manual', 'Manual Control sequence completed', false, e.message.split('\n')[0]);
  } finally {
    holdSpeed = 0;
    await stop.click({ timeout: 3000 }).catch(() => {});
    await page.waitForTimeout(2500);
    const pill = await page.locator('#p-motion, .tq-mon-motion').first().innerText().catch(() => '');
    check('manual', 'the simulated board is left stopped', /STOPPED/.test(pill), pill.slice(0, 80));
    await s.context.close();
  }
  // a board that is not connected: the command is refused and the reason is shown
  const o = await open({ mode: 'PHYSICAL' }); await boot(o, found); await settle(o.page);
  const start = o.page.getByTestId('btn-start');
  if (await start.count()) {
    if (await start.isDisabled()) { await o.page.getByLabel('Duty percent').fill('20'); }
    await start.click({ timeout: 3000 }).catch(() => {}); await o.page.waitForTimeout(1500);
    const t = await o.page.locator('.tq-mon-motion').innerText().catch(() => '');
    check('manual', 'offline board: the refusal and its reason are shown', /(REJECTED|FAILED|not connected|unavailable|offline)/i.test(t) && /Command #\d+|not connected/i.test(t), t.slice(-220).replace(/\n/g, ' '));
  }
  await o.context.close();
}

// ---------------------------------------------------------------- failure states
const FAIL_ROUTES = ['overview', 'live', 'twin', 'workflow', 'diagnostics', 'predictions', 'recovery', 'learning', 'evaluation', 'edgeai', 'scenario', 'lab', 'data', 'device/hardware', 'device/configuration/pins', 'firmware'];
const FAIL_WORDS = /unavailable|could not|cannot|failed|unreachable|not allowed|forbidden|denied|\berror\b|not permitted|does not permit|offline|disconnected|not connected|no answer/gi;
const failText = (page) => page.evaluate(() => `${document.querySelector('[data-testid="conn-warning"]')?.innerText || ''}\n${document.querySelector('.tq-main')?.innerText || ''}`);
const wordsIn = (t) => (t.match(FAIL_WORDS) || []).reduce((m, w) => m.set(w.toLowerCase(), (m.get(w.toLowerCase()) || 0) + 1), new Map());
/** What each page already says when everything answers, so those words prove nothing about a failure. */
async function healthy(routes, mode) {
  const s = await open({ mode }); const out = {}; await boot(s, routes[0]);
  for (const r of routes) { await go(s.page, r); await s.page.waitForTimeout(900); out[r] = wordsIn(await failText(s.page)); }
  await s.context.close(); return out;
}
async function failureRun(kind, routes, mode) {
  const base = kind === 'slow' ? null : await healthy(routes, mode);
  const s = await open({ mode }); const { page } = s;
  await page.route('**/api/**', async (route) => {
    const p = new URL(route.request().url()).pathname;
    if (/\/(me|health|auth)(\/|$)/.test(p)) return route.continue();
    if (kind === 'slow') { await new Promise((r) => setTimeout(r, 3000)); return route.continue().catch(() => {}); }
    if (kind === 'down') return route.abort('connectionrefused');
    return route.fulfill({ status: kind === '403' ? 403 : 500, contentType: 'application/json', body: JSON.stringify({ detail: kind === '403' ? 'your role does not permit this' : 'internal error' }) });
  });
  if (kind !== 'slow') await page.routeWebSocket(/\/api\/|\/ws/, (ws) => ws.close());
  await page.goto(`${s.url}/#/${routes[0]}`); await page.waitForSelector('.tq-main', { timeout: 30000 });
  for (const r of routes) {
    await page.evaluate((h) => { location.hash = h; }, `#/${r}`);
    if (kind === 'slow') {
      await page.waitForTimeout(700);
      const early = await mainText(page);
      note('failures', `slow ${r}: ${/loading|starting|preparing|reading|checking|…/i.test(early) ? 'says loading' : 'no loading word: ' + early.slice(0, 120).replace(/\n/g, ' ')}`);
      continue;
    }
    await page.waitForTimeout(1600);
    const text = await mainText(page);
    const spinning = await page.evaluate(() => [...document.querySelectorAll('.tq-main .tq-spin')].some((e) => e.getClientRects().length));
    const said = [...wordsIn(await failText(page))].filter(([w, n]) => n > (base[r].get(w) || 0)).map(([w]) => w);
    check('failures', `${kind} ${r}: says so`, said.length, text.slice(0, 160).replace(/\n/g, ' '));
    await page.screenshot({ path: path.join(OUT, `fail-${kind}-${r.replace(/\W+/g, '_')}.png`) });
    check('failures', `${kind} ${r}: no endless spinner`, !spinning);
    check('failures', `${kind} ${r}: no stack trace or raw object`, !/Traceback|\bat \S+ \(\S+:\d+:\d+\)|\[object Object\]|TypeError|\bundefined\b|\bNaN\b/.test(text), text.match(/Traceback|TypeError|\[object Object\]|\bundefined\b|\bNaN\b/)?.[0]);
    const live = text.match(/telemetry live|backend connected|backend live stream/i);
    check('failures', `${kind} ${r}: nothing claims to be live`, kind === '403' || !live, live?.[0]);
  }
  check('failures', `${kind} ${mode}: no uncaught exception`, !s.errors.filter((e) => !/Failed to load resource|WebSocket|ERR_/.test(e)).length, s.errors.filter((e) => !/Failed to load|WebSocket|ERR_/.test(e)).slice(0, 2).join(' | '));
  await s.context.close();
}
async function failures() {
  await Promise.all([failureRun('500', FAIL_ROUTES, 'SIMULATION'), failureRun('403', FAIL_ROUTES, 'SIMULATION'), failureRun('down', FAIL_ROUTES, 'PHYSICAL'), failureRun('slow', ['overview', 'data', 'edgeai', 'evaluation', 'device/hardware'], 'SIMULATION')]);
  // the backend goes away after the page was live: the shell says so
  const s = await open(); const { page } = s;
  let cut = false; const sockets = [];
  await page.route('**/api/**', (route) => (cut ? route.abort('connectionrefused') : route.continue()));
  await page.routeWebSocket(/\/api\/|\/ws/, (ws) => { sockets.push(ws); if (cut) ws.close(); else ws.connectToServer(); });
  await boot(s, 'live'); await settle(page, 1200);
  cut = true; for (const w of sockets) await w.close().catch(() => {});
  const said = await page.waitForFunction(() => /unreachable|not answering|connection lost/i.test(document.body.innerText), null, { timeout: 12000 }).then(() => true).catch(() => false);
  check('failures', 'network lost while open: the page says so', said);
  await s.context.close();
}

// ---------------------------------------------------------------- duplicate requests
async function dup() {
  const report = [];
  for (const mode of ['SIMULATION', 'PHYSICAL']) {
    const queue = mode === 'SIMULATION' ? [...ROUTES] : ROUTES.filter((r) => r.startsWith('device/') || ['overview', 'live', 'twin', 'firmware'].includes(r));
    await Promise.all(Array.from({ length: 6 }, async () => {
      for (let r = queue.shift(); r; r = queue.shift()) {
        const s = await open({ mode }); const { page } = s; const seen = new Map(); const t0 = Date.now();
        page.on('request', (q) => { const u = new URL(q.url()); if (q.method() === 'GET' && u.pathname.startsWith('/api/')) { const k = u.pathname + u.search; seen.set(k, [...(seen.get(k) || []), Date.now() - t0]); } });
        await boot(s, r); await page.waitForTimeout(10000);
        for (const [k, at] of seen) {
          const early = at.filter((t) => t < at[0] + 700).length;
          if (early > 1) report.push(`${mode} ${r}: ${k} x${early} within 0.7 s of load`);
          if (at.length >= 8) report.push(`${mode} ${r}: ${k} ${at.length} times in 10 s`);
        }
        await s.context.close();
      }
    }));
  }
  const fast = report.filter((l) => / times in 10 s$/.test(l));
  check('dup', 'no endpoint is read 8 or more times in 10 s of idle', !fast.length, fast.slice(0, 4).join('; '));
  const by = {};
  for (const line of report) { const [where, what] = line.split(': /'); (by[`/${what}`] ||= []).push(where); }
  note('dup', Object.entries(by).map(([k, v]) => `${k} [${v.slice(0, 3).join(', ')}${v.length > 3 ? ` +${v.length - 3}` : ''}]`).join('; ') || 'no identical request repeated on load and no fast poller');
}

// ---------------------------------------------------------------- WebGL lifecycle
async function webgl() {
  const s = await open(); const { page } = s; await boot(s);
  for (const [route, ready] of [['twin', '[data-testid="twin-model"][data-status="ready"]'], ['device/configuration/pins', '[data-testid="pin3d"]:not([data-status="loading"])']]) {
    let max = 0; let left = 0; let ok = 0;
    for (let i = 0; i < 5; i++) {
      await go(page, route);
      if (await page.waitForSelector(ready, { timeout: 25000 }).then(() => true).catch(() => false)) ok++;
      max = Math.max(max, await page.locator('canvas').count());
      await go(page, 'overview');
      left = Math.max(left, await page.locator('.tq-main canvas.tq-t3-canvas, .tq-main canvas.pin3d-canvas').count());
    }
    check('webgl', `${route}: opens 5 times`, ok === 5, `${ok}/5`);
    check('webgl', `${route}: at most one canvas, none after leaving`, max <= 1 && left === 0, `open ${max}, after leaving ${left}`);
  }
  check('webgl', 'no console error over the visits', !s.errors.length, s.errors.slice(0, 3).join(' | '));
  // controls of the two 3D views
  await go(page, 'twin'); await page.waitForSelector('[data-testid="twin-model"][data-status="ready"]', { timeout: 25000 });
  const model = page.getByTestId('twin-model');
  const cam = () => model.getAttribute('data-camera');
  const a = await cam(); await page.getByTestId('t3-view-top').click(); await page.waitForTimeout(900);
  check('webgl', 'twin: a view preset moves the camera', a !== await cam(), `${a} -> ${await cam()}`);
  await page.getByTestId('t3-reset').click(); await page.getByTestId('t3-explode').click(); await page.waitForTimeout(500);
  check('webgl', 'twin: explode opens its panel', (await model.getAttribute('data-explode')) === 'on' && await page.getByTestId('t3-panel').isVisible());
  await page.getByTestId('t3-restore').click(); await page.waitForTimeout(500);
  await page.getByTestId('twin-pick').selectOption('driver'); await page.waitForTimeout(300);
  await page.keyboard.press('Escape'); await page.waitForTimeout(300);
  check('webgl', 'twin: Escape clears the selection', (await model.getAttribute('data-selected')) === '');
  await page.getByTestId('t3-fullscreen').click(); await page.waitForTimeout(600);
  const full = await page.evaluate(() => !!document.fullscreenElement);
  if (full) await page.evaluate(() => document.exitFullscreen());
  check('webgl', 'twin: full screen', full);
  await page.getByTestId('twin-view-2d').click(); await page.waitForTimeout(500);
  check('webgl', 'twin: 2D schematic replaces the canvas', await page.locator('.tq-tw-svg').count() === 1 && await page.locator('.tq-main canvas').count() === 0);
  await go(page, 'device/configuration/pins'); await page.waitForSelector('[data-testid="pin3d"]:not([data-status="loading"])', { timeout: 25000 });
  const panel = page.getByTestId('pin3d-panel');
  await page.locator('.pin3d-explorer-item').nth(3).click({ timeout: 5000 }); await page.waitForTimeout(400);
  check('webgl', 'pin studio: choosing a part opens its details', await panel.isVisible());
  await page.getByTestId('pin3d-clear').click(); await page.waitForTimeout(300);
  check('webgl', 'pin studio: Clear closes the details', !(await panel.isVisible().catch(() => false)));
  await page.locator('.pin3d-explorer-item').nth(3).click({ timeout: 5000 }); await page.waitForTimeout(300);
  const wasOpen = await panel.isVisible();
  await page.keyboard.press('Escape'); await page.waitForTimeout(300);
  check('webgl', 'pin studio: Escape closes the details', wasOpen && !(await panel.isVisible().catch(() => false)));
  await page.getByTestId('pin3d-side-close').click(); await page.waitForTimeout(200);
  const opened = await page.getByTestId('pin3d-side-open').isVisible();
  await page.getByTestId('pin3d-side-open').click();
  check('webgl', 'pin studio: the explorer collapses and opens again', opened && await page.getByTestId('pin3d-side').isVisible());
  await page.getByTestId('pin3d-full').click(); await page.waitForTimeout(600);
  const pf = await page.evaluate(() => !!document.fullscreenElement);
  if (pf) await page.evaluate(() => document.exitFullscreen());
  check('webgl', 'pin studio: full screen', pf);
  await s.context.close();
  await Promise.all(['light', 'dark'].map(async (theme) => {                                 // a narrow window: sheets, legend and toolbar must leave the bench visible
    const n = await open({ width: 800, height: 1100, theme }); await boot(n, 'device/configuration/pins'); const t = (id) => n.page.getByTestId(id);
    await n.page.waitForSelector('[data-testid="pin3d"][data-status="ready"]', { timeout: 25000 });
    for (const [state, act] of [['explorer', () => {}], ['details', () => n.page.locator('.pin3d-explorer-item').nth(3).click({ timeout: 5000 })], ['table', async () => { await t('pin3d-clear').click(); await t('pin3d-mode-engineering').click(); }]]) {
      await act(); await n.page.waitForTimeout(700);
      const m = await n.page.evaluate(() => {
        const box = (q) => { const b = document.querySelector(q)?.getBoundingClientRect(); return b && b.height ? b : null; }; const stage = box('.pin3d-stage'); const canvas = box('.pin3d-canvas');
        const below = ['.pin3d-dock', '.pin3d-side', '.pin3d-sheet', '.pin3d-panel'].map(box).filter(Boolean).map((b) => b.top);
        return { free: Math.round(Math.min(stage.bottom, ...below) - box('.pin3d-bar').bottom), fits: Math.abs(canvas.width - stage.width) < 3 && Math.abs(canvas.height - stage.height) < 3, wide: document.documentElement.scrollWidth - window.innerWidth };
      });
      check('webgl', `pin studio at 800 px, ${theme}, ${state}: the bench stays visible and nothing runs off the side`, m.free >= 300 && m.fits && m.wide <= 0, JSON.stringify(m));
    }
    check('webgl', `pin studio at 800 px, ${theme}: no console error`, n.errors.length === 0, n.errors.join(' | ')); await n.context.close();
  }));
}

const SECTIONS = { nav, persist, keys, buttons, manual, failures, dup, webgl };
const slow = ['buttons', 'dup'];
const wanted = Object.keys(SECTIONS).filter((k) => (only.length ? only.includes(k) : process.argv.includes('--all') || !slow.includes(k)));
const timed = async (k) => {
  const t = Date.now();
  try { await SECTIONS[k](); } catch (e) { check(k, 'section completed', false, e.message.split('\n').slice(0, 2).join(' ')); }
  note(k, `took ${((Date.now() - t) / 1000).toFixed(0)} s`);
};
const t0 = Date.now();
// two lanes: the WebGL checks share one, so two 3D contexts never compete for the GPU
const lanes = [['nav', 'persist', 'manual', 'webgl', 'keys'], ['failures', 'buttons', 'dup']];
await Promise.all(lanes.map(async (lane) => { for (const k of lane) if (wanted.includes(k)) await timed(k); }));
await browser.close();

fs.writeFileSync(path.join(OUT, 'interactions.json'), JSON.stringify({ results, notes }, null, 1));
const failed = results.filter((r) => !r.ok);
for (const n of notes) console.log(`NOTE ${n}`);
for (const r of failed) console.log(`FAIL [${r.section}] ${r.name} :: ${r.detail}`);
console.log(`${failed.length ? 'FAIL' : 'PASS'}: ${results.length - failed.length}/${results.length} checks passed in ${((Date.now() - t0) / 1000).toFixed(0)} s (${wanted.join(', ')})`);
process.exit(failed.length ? 1 : 0);
