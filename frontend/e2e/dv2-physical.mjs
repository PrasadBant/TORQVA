// Physical-mode corrective-action contracts (scenarios C, F, G, H, I) in a real browser, with a MOCKED device.
// Nothing here reaches a serial port, the motor or the owner's backend: every /device/* read and write, the command path, the recommendation state and the
// WebSocket are answered by this script at the network layer; the page is the real page on the isolated review stack (:5181 -> :8012).
// Usage: node e2e/dv2-physical.mjs   (from frontend/)
import { Run, launch, shot, call, UI, API } from './dv2-lib.mjs';

const run = new Run('scenarios-physical');
const T = (page, id) => page.locator(`[data-testid="${id}"]`).first().innerText({ timeout: 6000 }).catch(() => null);
const attr = (page, id, a) => page.locator(`[data-testid="${id}"]`).first().getAttribute(a, { timeout: 6000 }).catch(() => null);
const disabled = (page, id) => page.locator(`[data-testid="${id}"]`).first().isDisabled({ timeout: 6000 }).catch(() => null);
const v = (value) => ({ value, valid: true, stale: false });
const snap = (o = {}) => ({
  connection: 'CONNECTED', origin: 'physical_device', handshake: true, telemetry_fresh: true, drive: 'CLOSED_LOOP', safety_state: 'OK', device_id: 'MOCK-RIG',
  values: { rpm: v(1480), setpoint: v(1480), current: v(1.1), voltage: v(23.9), housing: v(30) }, command_status: { rpm_feedback_available: true, requested_rpm: 1480, control_mode: 'CLOSED_LOOP' }, ...o,
});

// The recommendation under test: a reduction to 1,000 rpm, shaped like the engine's own what-if recommendation.
const reduceRec = (status = 'available_for_review') => ({
  recommendation_id: 'REC-PHY-0001', key: 'hypothetical_reduce_demand', title: 'Reduce speed to 1,000 rpm', status, incident_id: 'INC-PHY-0003', mode: 'PHYSICAL',
  category: 'speed_or_load_adjustment', proposed_action_type: 'reduce_demand_whatif', explanation: 'Mocked recommendation for the browser contract.', rationale: 'Mock.',
  supporting_evidence: [], contradicting_evidence: [], missing_evidence: [], limitations: [], verification_criteria: [], execution_eligibility: 'OPERATOR_REVIEW',
  whatif_scenario: { hypothetical_operating_change: { scenario_type: 'reduce_demand', target_rpm: 1000 }, assumptions: { initial_rpm: 1480 } },
});

/** One mocked world per scenario: the device snapshot, its command log, and every write the page tries. */
async function openPhysical(browser, { snapshot = snap(), recStatus, postMode = 'ok' } = {}) {
  const world = { snap: snapshot, commands: [], cmdPosts: [], intPosts: [], otherWrites: [], simRequests: [], nextId: 41, postMode, release: null, rec: reduceRec(recStatus) };
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => run.consoleErrors.push({ page: e.message }));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource|net::ERR/.test(m.text())) run.consoleErrors.push({ console: m.text().slice(0, 240) }); });
  await page.routeWebSocket(/\/api\/torqva\/ws/, () => { /* no server: the page keeps its REST snapshot, which is the mocked one */ });
  let realState = null;
  const patchedState = async () => {
    realState = realState || (await call('GET', '/recommendations/state?mode=PHYSICAL')).body;
    return { ...realState, mode: 'PHYSICAL', online: true, active_incident_id: 'INC-PHY-0003', recommendations: [world.rec], selected_recommendation_id: world.rec.recommendation_id, selected_recommendation: world.rec, interventions: [] };
  };
  const json = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/**', async (route) => {
    const r = route.request(); const url = r.url(); const m = r.method(); const p = url.replace(/^https?:\/\/[^/]+/, '').split('?')[0];
    if (/^\/api\/torqva\/(status|telemetry|incidents|decisions|predictions|commands|outcomes|cases|log|prediction-checks)$|^\/api\/torqva\/simulation\/|^\/api\/torqva\/evaluation\/(latest|c2c4)/.test(p)) world.simRequests.push(p);          // the simulator's endpoints
    if (m === 'GET' && p.endsWith('/device/status')) return json(route, world.snap);
    if (m === 'GET' && p.endsWith('/device/commands')) return json(route, { commands: world.commands });
    if (m === 'GET' && p.endsWith('/recommendations/state') && /mode=PHYSICAL/.test(url)) return json(route, await patchedState());
    if (m === 'POST' && p.endsWith('/recommendations/refresh')) return json(route, await patchedState());
    if (m === 'POST' && p.endsWith('/device/commands')) {
      const body = JSON.parse(r.postData() || '{}'); world.cmdPosts.push(body);
      if (world.postMode === 'lost' && body.action !== 'STOP') return route.abort('connectionreset');          // the request left, no answer came back
      const rec = { id: world.nextId++, action: body.action, params: body.rpm != null ? { rpm: body.rpm } : {}, state: 'SENT', reasons: [], ack_reason: '' };
      if (world.postMode === 'hang' && body.action !== 'STOP') { world.commands = [rec, ...world.commands]; return new Promise((res) => { world.release = () => { res(json(route, rec)); }; }); }
      world.commands = [rec, ...world.commands];
      return json(route, rec);
    }
    if (m === 'POST' && p.endsWith('/recommendations/interventions')) { const body = JSON.parse(r.postData() || '{}'); world.intPosts.push(body); return json(route, { intervention: { intervention_id: 'INT-PHY-0001' } }); }
    if (m === 'GET' || m === 'HEAD') return route.continue();
    world.otherWrites.push({ method: m, url: p });
    return route.abort();
  });
  await page.addInitScript(() => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', 'light'); localStorage.setItem('torqva.navgroups', '[]'); });
  await page.goto(`${UI}/#/interventions`);
  await page.waitForSelector('[data-testid="rc5-preview"]', { timeout: 15000 }).catch(() => {});
  return { ctx, page, world };
}
const settle = (page, ms = 1500) => page.waitForTimeout(ms);
const finish = (world, id) => { run.check(`${id}: no write reached the real backend (only the mocked command and record paths were used)`, world.otherWrites.length === 0, JSON.stringify(world.otherWrites)); run.check(`${id}: no simulator endpoint was requested from the physical page`, world.simRequests.length === 0, world.simRequests.join(' ')); };

const browser = await launch();
try {
  // ---- C: the selected reduction, 1,480 -> 1,000 rpm
  {
    const { ctx, page, world } = await openPhysical(browser);
    run.check('C: the preview shows the exact command before anything is sent', /SET_SPEED/.test((await T(page, 'rc5-preview')) || '') && /1,000 rpm/.test((await T(page, 'rc5-preview')) || ''), (await T(page, 'rc5-preview')) || '');
    run.check('C: the button is enabled only because the motor is running and fresh', (await disabled(page, 'rc5-apply')) === false, await T(page, 'rc5-blockers'));
    run.check('C: nothing was sent just by opening the page', world.cmdPosts.length === 0 && world.intPosts.length === 0);
    await page.locator('[data-testid="rc5-apply"]').dblclick();
    await settle(page);
    run.check('C: a double click sends exactly one SET_SPEED 1000 command', world.cmdPosts.length === 1 && world.cmdPosts[0].action === 'SET_SPEED' && world.cmdPosts[0].rpm === 1000, JSON.stringify(world.cmdPosts));
    run.check('C: the action record is linked to that command by id, and the page claims no execution state of its own', world.intPosts.length === 1 && world.intPosts[0].command_id === 41 && world.intPosts[0].recommendation_id === 'REC-PHY-0001' && world.intPosts[0].execution_state === undefined, JSON.stringify(world.intPosts[0] || null));
    run.check('C: after sending, the apply button stays disabled (no second send)', (await disabled(page, 'rc5-apply')) === true);
    // the drive acknowledges and executes, and the speed settles at the target
    world.commands = world.commands.map((c) => ({ ...c, state: 'EXECUTED' }));
    world.snap = snap({ values: { rpm: v(1012), setpoint: v(1000), current: v(0.9), voltage: v(23.9), housing: v(30) }, command_status: { rpm_feedback_available: true, requested_rpm: 1000, control_mode: 'CLOSED_LOOP' } });
    // The mocked world has no WebSocket, so the page polls every 3 s; "target reached" needs three fresh samples inside the band, so it takes about 7 s, not one reading.
    await page.waitForTimeout(1500);
    const early = await attr(page, 'rc5-status', 'data-state');
    run.check('C: one or two readings inside the band are not yet "target reached"', early !== 'target_reached', String(early));
    await page.waitForFunction(() => document.querySelector('[data-testid="rc5-status"]')?.dataset.state === 'target_reached', null, { timeout: 15000 }).catch(() => {});
    const st = await attr(page, 'rc5-status', 'data-state');
    const dev = (await T(page, 'rc5-deviation')) || '';
    run.check('C: executed is reported from the command log, and target-reached only once the measured speed has stayed inside the band', st === 'target_reached', `${st} | ${(await T(page, 'rc5-status')) || ''}`.slice(0, 200));
    run.check('C: requested speed, measured speed and the deviation are shown', /Requested 1000 rpm, measured 1012 rpm, deviation \+12 rpm \(\+1\.2 %\).*±20 rpm/.test(dev), dev);
    await shot(page, 'C-physical-reduce');
    // The same page, the speed now sitting at 1,036 rpm against the 1,000 rpm setpoint: 36 rpm (3.6 %) outside the +-20 rpm band. It must never be called reached.
    world.snap = snap({ values: { rpm: v(1036), setpoint: v(1000), current: v(0.9), voltage: v(23.9), housing: v(30) }, command_status: { rpm_feedback_available: true, requested_rpm: 1000, control_mode: 'CLOSED_LOOP' } });
    await page.waitForTimeout(10000);                                                // more than three polls
    const st2 = await attr(page, 'rc5-status', 'data-state');
    const dev2 = (await T(page, 'rc5-deviation')) || '';
    run.check('C: 1,036 rpm against a 1,000 rpm request is not "target reached", however long it stays there', st2 === 'adjusting', `${st2} | ${dev2}`);
    run.check('C: and the page shows the real deviation (+36 rpm, +3.6 %)', /measured 1036 rpm, deviation \+36 rpm \(\+3\.6 %\)/.test(dev2), dev2);
    // refreshing the page must not replay the command
    const before = world.cmdPosts.length;
    await page.reload(); await settle(page, 3000);
    run.check('C: a reload does not replay the command', world.cmdPosts.length === before, `${before} -> ${world.cmdPosts.length}`);
    run.check('C: the reload keeps the apply button closed for a command already executed', (await disabled(page, 'rc5-apply')) === true || (await page.locator('[data-testid="rc5-apply"]').count()) === 0);
    finish(world, 'C'); await ctx.close();
  }

  // ---- F: the motor is already stopped
  {
    const { ctx, page, world } = await openPhysical(browser, { snapshot: snap({ drive: 'IDLE', values: { rpm: v(0), setpoint: v(0), current: v(0), voltage: v(23.9), housing: v(30) }, command_status: { rpm_feedback_available: true, requested_rpm: 0, control_mode: 'IDLE' } }) });
    run.check('F: with the motor stopped the apply button is disabled', (await disabled(page, 'rc5-apply')) === true);
    run.check('F: the page says why (it would start the motor)', /would START it/i.test((await T(page, 'rc5-blockers')) || ''), await T(page, 'rc5-blockers'));
    await page.locator('[data-testid="rc5-apply"]').click({ force: true, timeout: 2000 }).catch(() => {});
    await settle(page, 800);
    run.check('F: no command was sent, so the motor was not started', world.cmdPosts.length === 0, JSON.stringify(world.cmdPosts));
    finish(world, 'F'); await shot(page, 'F-physical-stopped'); await ctx.close();
  }

  // ---- G: the recommendation is stale (replaced) and, separately, the motor state changed after the page was drawn
  {
    const { ctx, page, world } = await openPhysical(browser, { recStatus: 'superseded' });
    run.check('G: a replaced recommendation cannot be sent', (await disabled(page, 'rc5-apply')) === true, await T(page, 'rc5-blockers'));
    run.check('G: the page says it was replaced and asks for a refresh', /replaced|refresh/i.test((await T(page, 'rc5-blockers')) || ''), await T(page, 'rc5-blockers'));
    run.check('G: nothing was sent for a stale recommendation', world.cmdPosts.length === 0);
    finish(world, 'G'); await ctx.close();
    const b = await openPhysical(browser);
    run.check('G2: a live recommendation is enabled first', (await disabled(b.page, 'rc5-apply')) === false);
    b.world.snap = snap({ drive: 'IDLE', values: { rpm: v(0), setpoint: v(0), current: v(0), voltage: v(23.9), housing: v(30) }, command_status: { rpm_feedback_available: true, requested_rpm: 0, control_mode: 'IDLE' } });
    await b.page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await b.page.waitForTimeout(4500);     // the stream polls the device; the motor was stopped by someone else
    await b.page.locator('[data-testid="rc5-apply"]').click({ force: true, timeout: 2000 }).catch(() => {});
    await settle(b.page, 800);
    run.check('G2: the motor stopped after the page was drawn; the button closes and nothing can be sent (click-time revalidation itself is proven by the jsdom test)', b.world.cmdPosts.length === 0, JSON.stringify(b.world.cmdPosts));
    finish(b.world, 'G2'); await b.ctx.close();
  }

  // ---- H: communication loss while sending
  {
    const { ctx, page, world } = await openPhysical(browser, { postMode: 'lost' });
    await page.locator('[data-testid="rc5-apply"]').click();
    await settle(page, 2500);
    const st = await attr(page, 'rc5-status', 'data-state');
    run.check('H: a request that left without an answer is "execution uncertain", not success or failure', st === 'uncertain', `${st} | ${(await T(page, 'rc5-status')) || ''}`.slice(0, 200));
    run.check('H: no second send is offered, because the first may have reached the motor', (await disabled(page, 'rc5-apply')) === true);
    await page.locator('[data-testid="rc5-apply"]').click({ force: true, timeout: 2000 }).catch(() => {});
    await settle(page, 800);
    run.check('H: exactly one request was made', world.cmdPosts.length === 1, JSON.stringify(world.cmdPosts));
    run.check('H: no action record claims execution', world.intPosts.every((b) => b.execution_state === undefined || !/EXECUTED/.test(b.execution_state)), JSON.stringify(world.intPosts));
    const n = world.cmdPosts.length; await page.reload(); await settle(page, 3000);
    run.check('H: a reload does not resend the unresolved command', world.cmdPosts.length === n, `${n} -> ${world.cmdPosts.length}`);
    finish(world, 'H'); await shot(page, 'H-physical-uncertain'); await ctx.close();
  }

  // ---- I: STOP while a reduction is still being requested
  {
    const { ctx, page, world } = await openPhysical(browser, { postMode: 'hang' });
    await page.locator('[data-testid="rc5-apply"]').click();
    await settle(page, 600);
    run.check('I: while the reduction is in flight the apply button is closed', (await disabled(page, 'rc5-apply')) === true);
    run.check('I: STOP is still available while the reduction is in flight', (await disabled(page, 'rc5-stop')) === false);
    const t0 = Date.now();
    await page.locator('[data-testid="rc5-stop"]').click();
    await page.waitForFunction(() => document.body.innerText.includes('STOP'), null, { timeout: 5000 }).catch(() => {});
    await settle(page, 800);
    const stops = world.cmdPosts.filter((b) => b.action === 'STOP');
    run.check('I: STOP was sent while the reduction was still pending, without waiting for it', stops.length === 1 && world.cmdPosts.length === 2 && world.cmdPosts[1].action === 'STOP', JSON.stringify(world.cmdPosts));
    run.check('I: the page reports STOP, in the browser-and-mock path only (software round trip, not a physical stop time)', !!(await T(page, 'rc5-stop-result')), `${(await T(page, 'rc5-stop-result')) || ''} (${Date.now() - t0} ms including a fixed 800 ms wait; NOT a STOP latency)`);
    world.release?.(); await settle(page, 500);
    run.check('I: no motion command followed the STOP', world.cmdPosts.length === 2, JSON.stringify(world.cmdPosts.map((b) => b.action)));
    finish(world, 'I'); await shot(page, 'I-physical-stop'); await ctx.close();
  }
} finally {
  await browser.close();
}
run.check('no page error or console error in the run', run.consoleErrors.length === 0, JSON.stringify(run.consoleErrors).slice(0, 300));
const f = run.save();
const failed = run.results.filter((r) => !r.ok).length;
console.log(`\n${run.results.length - failed} passed, ${failed} failed -> ${f}`);
process.exit(failed ? 1 : 0);
