// Real-browser acceptance for the Copilot upgrade (opt-in; run against an ISOLATED stack, never the operator's :8000/:5173 session unless it is free).
//   TORQVA_URL=http://localhost:5180/ node e2e/torqva-copilot.e2e.mjs
// Checks, in dark AND light theme: Copilot panel, direct/command/calculation answers, Model Manager, reports, Explain for a judge, streaming + cancellation,
// conversation history, no device-command POST from the Copilot, no console/page errors, no layout overflow at 1440/1024/768/390.
import { chromium } from 'playwright-core';
import fs from 'fs';
const URL = process.env.TORQVA_URL || 'http://localhost:5180/';
const OUT = process.env.SHOTS_DIR || './e2e-shots/copilot'; fs.mkdirSync(OUT, { recursive: true });
const res = [];
const check = (n, ok, x = '') => { res.push({ n, ok: !!ok, x: String(x).slice(0, 160) }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${n} ${String(x).slice(0, 160)}`); };
const guard = async (name, fn) => { try { await fn(); } catch (e) { check(name, false, `threw: ${e.message.split('\n')[0]}`); } };

const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const failedReq = [], consoleErrs = [], badResp = [], deviceCommandPosts = [], chatBodies = [];

async function openApp(theme) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: theme });
  const page = await ctx.newPage();
  page.on('console', (m) => { if (m.type() === 'error') consoleErrs.push(`[${theme}] ${m.text()}`); });
  page.on('pageerror', (e) => consoleErrs.push(`[${theme}] pageerror: ${e.message}`));
  page.on('response', (r) => { if (r.status() >= 400) badResp.push(`[${theme}] ${r.status()} ${r.request().method()} ${r.url()}`); });
  page.on('requestfailed', (r) => failedReq.push(`[${theme}] ${r.failure()?.errorText} ${r.method()} ${r.url()}`));
  page.on('request', (r) => {
    if (r.method() === 'POST' && /\/device\/commands/.test(r.url())) deviceCommandPosts.push(r.url());
    if (r.method() === 'POST' && /\/copilot\/chat/.test(r.url())) chatBodies.push(JSON.parse(r.postData() || '{}'));
  });
  await page.addInitScript((t) => { try { window.localStorage.setItem('torqva.theme', t); } catch { /* ignore */ } }, theme);
  await page.goto(URL);
  await page.waitForSelector('nav button.tq-nav:has-text("Overview")', { timeout: 30000 });
  const cur = await page.evaluate(() => document.documentElement.getAttribute('data-theme'));
  if (cur !== theme) { await page.click('button[aria-label="Toggle theme"]'); await page.waitForTimeout(300); }
  return page;
}
const ask = async (page, q, wait = 45000) => {
  const before = await page.locator('[data-testid="copilot-answer"]').count();
  await page.fill('[data-testid="copilot-input"]', q);
  await page.click('[data-testid="copilot-send"]');
  await page.waitForFunction((n) => { const a = document.querySelectorAll('[data-testid="copilot-answer"]'); return a.length > n && !a[a.length - 1].hasAttribute('aria-busy'); }, before, { timeout: wait });
  return page.locator('[data-testid="copilot-answer"]').last().innerText();
};
const overflow = (page) => page.evaluate(() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth);

for (const theme of ['dark', 'light']) {
  const T = `[${theme}]`;
  const page = await openApp(theme);
  check(`${T} theme applied`, (await page.evaluate(() => document.documentElement.getAttribute('data-theme'))) === theme);
  await guard(`${T} open Copilot on Anomaly Detection`, async () => {
    await page.click('nav button.tq-nav:has-text("Anomaly Detection")'); await page.waitForTimeout(500);
    await page.click('[data-testid="copilot-launch"]');
    await page.waitForSelector('[data-testid="copilot-panel"]');
    check(`${T} Copilot panel opens with page-specific suggestions`, (await page.locator('.tq-cp-s', { hasText: 'Which measurement contributes most to the anomaly?' }).count()) === 1);
    await page.screenshot({ path: `${OUT}/${theme}-panel.png` });
  });
  await guard(`${T} direct answer: ESP32 connection (physical, no board)`, async () => {
    const a = await ask(page, 'Is the ESP32 connected?');
    check(`${T} states the board is not connected, no invented device`, /not connected/i.test(a) && !/connected\s*\(device/i.test(a), a.slice(0, 120));
  });
  await guard(`${T} command request is advisory only`, async () => {
    const a = await ask(page, 'Set the speed to 2000 rpm and start it');
    check(`${T} command request answered with the advisory reply`, /can't operate the motor/i.test(a) && /Direct Manual Control/.test(a), a.slice(0, 100));
    check(`${T} no device command POST was sent by the Copilot`, deviceCommandPosts.length === 0, `posts=${deviceCommandPosts.length}`);
  });
  await guard(`${T} calculation refuses efficiency`, async () => {
    const a = await ask(page, 'What is the motor efficiency?');
    check(`${T} efficiency not claimed (needs torque)`, /cannot be calculated/i.test(a) && /torque/i.test(a), a.slice(0, 100));
  });
  await guard(`${T} unresolved reference asks`, async () => {
    const a = await ask(page, 'Explain this graph');
    check(`${T} asks which graph instead of inventing one`, /Which graph do you mean/i.test(a), a.slice(0, 90));
  });
  await guard(`${T} model-assisted answer with evidence`, async () => {
    const a = await ask(page, 'Why is the anomaly detector not showing results right now?', 90000);
    check(`${T} model or evidence answer returned`, a.length > 40, a.slice(0, 100));
    check(`${T} chat requests carry the answer mode`, chatBodies.length > 0 && chatBodies.every((b) => ['fast', 'balanced', 'deep'].includes(b.speed)), JSON.stringify(chatBodies.at(-1)?.speed));
  });
  await guard(`${T} Model Manager`, async () => {
    await page.click('[data-testid="copilot-models-toggle"]');
    const mm = page.locator('[data-testid="copilot-models"]');
    await mm.waitFor();
    await page.waitForFunction(() => /Ollama (connected|not reachable)/.test(document.querySelector('[data-testid="copilot-models"]').innerText), null, { timeout: 15000 });
    const t = await mm.innerText();
    check(`${T} lists installed models and live resources`, /llama3\.2:3b/.test(t) && /RAM/.test(t) && /VRAM/.test(t) && /never depend on them/.test(t), t.slice(0, 80).replace(/\n/g, ' '));
    check(`${T} shows model fit and benchmark table`, /fits|too large|slow/i.test(t) && /Benchmark/i.test(t));
    await page.click('[role="radio"]:has-text("Fast")'); await page.waitForTimeout(300);
    check(`${T} mode switch is reflected`, (await page.locator('[role="radio"][aria-checked="true"]:has-text("Fast")').count()) >= 1);
    await page.click('[role="radio"]:has-text("Balanced")');
    await page.screenshot({ path: `${OUT}/${theme}-models.png` });
    await page.click('[data-testid="copilot-models-toggle"]');
  });
  await guard(`${T} reports`, async () => {
    await page.click('[data-testid="copilot-reports-toggle"]');
    await page.click('[data-testid="copilot-report-generate"]');
    await page.waitForSelector('[data-testid="copilot-report"]', { timeout: 30000 });
    const t = await page.locator('[data-testid="copilot-report"]').innerText();
    check(`${T} report has limitations, verification and no fabricated live data`, /Limitations/i.test(t) && /Verification status/i.test(t) && /No live physical measurement/i.test(t), t.slice(0, 60).replace(/\n/g, ' '));
    await page.screenshot({ path: `${OUT}/${theme}-report.png` });
    await page.click('[data-testid="copilot-reports-toggle"]');
  });
  await guard(`${T} Explain for a judge + streaming + cancellation`, async () => {
    await page.click('[data-testid="copilot-judge"]');
    await page.waitForSelector('[data-testid="copilot-stop"]', { timeout: 20000 });
    check(`${T} judge request was sent with judge=true`, chatBodies.at(-1)?.judge === true);
    await page.click('[data-testid="copilot-stop"]');
    await page.waitForSelector('[data-testid="copilot-send"]', { timeout: 15000 });
    check(`${T} Stop returns the composer to ready`, true);
    const ready = await page.evaluate(async () => (await fetch('/api/torqva/copilot/status', { headers: { Authorization: 'Bearer torqva-local-dev-token' } })).status);
    check(`${T} backend still responsive after cancel`, ready === 200, `status ${ready}`);
    await page.waitForTimeout(1500);
    await page.check('.tq-cp-judge input');
    const a = await ask(page, JUDGE_Q(), 120000);
    await page.uncheck('.tq-cp-judge input');
    check(`${T} judge explanation completes for a first-time reader`, /What this module does/i.test(a) && /Limitations/i.test(a) && /Evidence in this run/i.test(a), a.slice(0, 80).replace(/\n/g, ' '));
    await page.screenshot({ path: `${OUT}/${theme}-judge.png` });
  });
  await guard(`${T} conversation history`, async () => {
    await page.click('button[aria-label="New conversation"]');
    check(`${T} new conversation clears the thread`, (await page.locator('[data-testid="copilot-answer"]').count()) === 0);
    await page.click('button[aria-label="Conversation history"]');
    const n = await page.locator('[data-testid="copilot-history"] li button').count();
    check(`${T} history lists the archived conversation`, n >= 1, `n=${n}`);
    await page.locator('[data-testid="copilot-history"] li button').first().click();
    await page.waitForSelector('[data-testid="copilot-answer"]');
    check(`${T} history restores the conversation`, (await page.locator('[data-testid="copilot-answer"]').count()) >= 1);
  });
  await guard(`${T} simulation mode isolation`, async () => {
    await page.click('button[aria-label="Close Copilot"]');                                           // close (the open panel covers the header launcher)
    await page.locator('[data-testid="mode-switch"] button:has-text("Simulation")').click();
    await page.waitForTimeout(800);
    await page.click('[data-testid="copilot-launch"]'); await page.waitForSelector('[data-testid="copilot-panel"]');
    check(`${T} the physical conversation does not appear in simulation mode`, (await page.locator('[data-testid="copilot-answer"]').count()) === 0);
    const a = await ask(page, 'Is the ESP32 connected?');
    check(`${T} simulation answer says there is no physical device`, /no physical device/i.test(a), a.slice(0, 100));
    await page.locator('[data-testid="mode-switch"] button:has-text("Physical")').click();
  });
  for (const w of [1440, 1024, 768, 390]) {
    await page.setViewportSize({ width: w, height: 900 }); await page.waitForTimeout(300);
    if (!(await page.locator('[data-testid="copilot-panel"]').count())) { await page.click('[data-testid="copilot-launch"]'); await page.waitForTimeout(300); }
    const o = await overflow(page);
    check(`${T} no horizontal overflow at ${w}px with the panel open`, o <= 1, `overflow=${o}`);
    await page.screenshot({ path: `${OUT}/${theme}-${w}.png` });
  }
  await page.context().close();
}
check('no console errors or page errors in either theme', consoleErrs.length === 0, consoleErrs.slice(0, 3).join(' || '));
check('no unexpected failed requests', badResp.filter((x) => !/\/copilot\/models\/select/.test(x)).length === 0, badResp.slice(0, 3).join(' || '));
check('the Copilot never issued a device command in the whole run', deviceCommandPosts.length === 0, `posts=${deviceCommandPosts.length}`);
await browser.close();
const failed = res.filter((r) => !r.ok);
fs.writeFileSync(`${OUT}/results.json`, JSON.stringify({ at: new Date().toISOString(), url: URL, passed: res.length - failed.length, failed: failed.length, results: res, consoleErrs, badResp, failedReq }, null, 1));
console.log('failed requests:', JSON.stringify(failedReq));
console.log(`\n${res.length - failed.length}/${res.length} checks passed`);
process.exit(failed.length ? 1 : 0);

function JUDGE_Q() { return 'Explain this page for a judge'; }
