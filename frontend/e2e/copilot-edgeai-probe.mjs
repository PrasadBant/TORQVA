// Copilot + Edge Neural AI probe against the isolated review stack (:8012 / :5180). Writes are aborted except Copilot chat/report (read-only helpers).
import { launch, openPage, Run, shot } from './dv2-lib.mjs';

const run = new Run('copilot-edgeai-probe');
const b = await launch();
const go = async (page, r, w = 2000) => { await page.goto(`${process.env.TORQVA_URL || 'http://127.0.0.1:5180'}/#/${r}`); await page.waitForTimeout(w); };
for (const [mode, theme, size] of [['PHYSICAL', 'dark', [1366, 768]], ['SIMULATION', 'light', [1920, 1080]]]) {
  const { ctx, page } = await openPage(b, run, { mode, theme, size, storage: { 'torqva.token': 'torqva-local-dev-token' }, allow: (r) => /\/copilot\/(chat|report|feedback)/.test(r.url()) });
  const tag = `${mode}-${theme}`;
  await go(page, 'edgeai');
  const tabs = await page.locator('[role=tab]').allInnerTexts();
  run.check(`${tag} edge tabs`, tabs.length > 0, tabs.join('|'));
  for (let i = 0; i < tabs.length; i += 1) { await page.locator('[role=tab]').nth(i).click().catch(() => {}); await page.waitForTimeout(900); await shot(page, `cp-edge-${tag}-${i}`); }
  run.check(`${tag} edge no hz overflow`, (await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)) <= 2);
  await page.click('[data-testid=copilot-launch]');
  await page.waitForTimeout(800);
  run.check(`${tag} status`, true, await page.locator('[data-testid=copilot-status]').innerText());
  await page.fill('[data-testid=copilot-input]', 'Is inference running on the ESP32 or the laptop?');
  await page.click('[data-testid=copilot-send]');
  await page.waitForTimeout(6000);
  run.check(`${tag} answer`, await page.locator('[data-testid=copilot-answer]').count() > 0, (await page.locator('[data-testid=copilot-answer]').last().innerText()).slice(0, 300));
  await shot(page, `cp-chat-${tag}`);
  for (const t of ['copilot-models-toggle', 'copilot-reports-toggle']) { await page.click(`[data-testid=${t}]`); await page.waitForTimeout(1200); await shot(page, `cp-${t}-${tag}`); await page.click(`[data-testid=${t}]`); }
  // forced failure
  await page.route('**/copilot/chat', (r) => r.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'down' }) }));
  await page.fill('[data-testid=copilot-input]', 'hello'); await page.click('[data-testid=copilot-send]'); await page.waitForTimeout(1200);
  run.check(`${tag} 503 error shown`, /failed|down/i.test(await page.locator('[data-testid=copilot-answer]').last().innerText()), await page.locator('[data-testid=copilot-answer]').last().innerText());
  // stream that ends with no final event
  await page.unroute('**/copilot/chat');
  await page.route('**/copilot/chat', (r) => r.fulfill({ status: 200, contentType: 'application/x-ndjson', body: '{"type":"meta","model":"x"}\n' }));
  await page.fill('[data-testid=copilot-input]', 'nofinal'); await page.click('[data-testid=copilot-send]'); await page.waitForTimeout(1200);
  run.check(`${tag} no-final stream not blank`, (await page.locator('[data-testid=copilot-answer]').last().innerText()).trim().length > 40, JSON.stringify(await page.locator('[data-testid=copilot-answer]').last().innerText()));
  await ctx.close();
}
await b.close();
console.log(JSON.stringify(run.consoleErrors.slice(0, 10)), run.save());
