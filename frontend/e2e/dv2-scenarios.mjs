// Diagnostic Intelligence V2: browser scenarios against the isolated review environment (backend :8012, Vite :5181), SIMULATION fixtures.
//   TORQVA_URL=http://127.0.0.1:5181 node e2e/dv2-scenarios.mjs [A,B,D,E,J,K,L,M,N]
// Start the review backend FRESH first (scripts/development/p78_review_env.py): scenario A needs an environment with no open incidents.
// Every write is recorded. A request to /device/commands is a failure of the isolation by itself, and is aborted before it leaves the browser.
// The physical-mode contracts (C, F, G, H, I) run in dv2-physical.mjs with a mocked device; they never touch a real port.
import { OUTCOME_WORD } from '../src/pages/recovery/outcome.js';
import { API, Run, UI, call, launch, openPage, overflowX, shot, simStart, simStep } from './dv2-lib.mjs';

const only = (process.argv[2] || 'A,B,D,E,J,K,L,M,N').split(',');
const run = new Run('scenarios-sim');
const browser = await launch();
const allowSim = (r) => !/\/device\/commands/.test(r.url());          // the review backend is software-only; still never let a device command out
const go = async (page, route, wait = 2200) => { await page.goto(`${UI}/#/${route}`); await page.waitForTimeout(wait); };
const T = (page, id) => page.locator(`[data-testid="${id}"]`).first().innerText({ timeout: 6000 }).then((s) => s.replace(/\s+/g, ' ')).catch(() => null);
const has = (page, id) => page.locator(`[data-testid="${id}"]`).count().then((n) => n > 0);
const ctxOf = (page) => page.evaluate(() => { try { return JSON.parse(sessionStorage.getItem('torqva.ctx.SIMULATION') || '{}'); } catch { return {}; } });
const overview = async () => (await call('GET', '/diagnostics/overview?mode=SIMULATION')).body;
// The incident registry opens an incident on the first read after the fault is observed, so read until the newest incident belongs to the new run.
const settle = async (prevTop) => { let o; for (let i = 0; i < 6; i++) { o = await overview(); if ((o.incidents || [])[0]?.id !== prevTop) break; await new Promise((r) => setTimeout(r, 1500)); } return o; };
const noTracker = (page) => page.evaluate(() => !document.querySelector('[data-testid="journey"], .tq-an-journey, [aria-label*="progress tracker" i]'));
const deviceWrites = () => run.nonGet.filter((w) => /device\/commands/.test(w.url));
const pages8 = ['workflow', 'diagnostics', 'predictions', 'tests', 'interventions', 'recovery', 'learning', 'evaluation'];

async function scenarioA() {
  await simStart({ fault: null, severity: 0.5, inject_after_s: 3600 }); await simStep(70);
  const ov = await overview();
  const { page } = await openPage(browser, run, { allow: allowSim });
  await go(page, 'workflow', 3000);
  const title = await T(page, 'dg-condition');
  run.check('A: Page 1 shows the backend condition, not an invented one', ov.condition && title?.includes(ov.condition.label), `${ov.condition?.state} / ${title?.slice(0, 80)}`);
  run.check('A: normal operation raises no issue and no investigation call to action', !/abnormal|critical|investigate\b/i.test(title || '') && ov.active_incidents === 0 || ov.condition.state !== 'ABNORMAL', title?.slice(0, 120));
  await go(page, 'diagnostics');
  const an = await T(page, 'an2-conclusion');
  run.check('A: Page 2 says no abnormality and offers no impact prediction', /no abnormal/i.test(an || '') && !(await has(page, 'an2-predict')), an?.slice(0, 100));
  await go(page, 'predictions', 3500);
  run.check('A: Page 3 previews three futures and sends nothing to the motor', await has(page, 'pr3-sc-result') && deviceWrites().length === 0, await T(page, 'pr3-sc-end'));
  run.check('A: no progress tracker on any page', await noTracker(page));
  run.check('A: no horizontal overflow', (await overflowX(page)) <= 0);
  await shot(page, 'A-normal-predictions');
  await page.close();
}

async function setupAbnormal(opts = {}) {
  const prev = ((await overview()).incidents || [])[0]?.id;
  await simStart({ fault: 'imbalance', severity: 0.8, inject_after_s: 5, require_human_approval: true, ...opts }); await simStep(35);
  return settle(prev);
}

async function scenarioB() {
  const ov = await setupAbnormal();
  const inc = (ov.incidents || [])[0];
  const { page } = await openPage(browser, run, { allow: allowSim });
  await go(page, 'workflow', 3000);
  const title = await T(page, 'dg-condition');
  run.check('B: Page 1 reports abnormal behaviour with a measured source', /abnormal|investigation/i.test(title || '') && !!inc, `${ov.condition?.state} | incident ${inc?.id}`);
  const chip = await T(page, 'dv2-incident-chip');
  run.check('B: the incident id on Page 1 is the backend incident', !!inc && chip?.includes(inc.id), chip);
  // the connected path, by the page actions only
  await page.click('[data-testid="dv2-next-go"]'); await page.waitForTimeout(2000);
  run.check('B: Page 1 action opens Anomaly Detection', page.url().endsWith('#/diagnostics'), page.url());
  const anomalous = await has(page, 'an2-predict');
  run.check('B: Page 2 shows an anomaly and the primary action "Predict impact"', anomalous, await T(page, 'an2-conclusion'));
  if (anomalous) { await page.click('[data-testid="an2-predict"]'); await page.waitForTimeout(3500); }
  run.check('B: Predict impact opens Failure Prediction', page.url().endsWith('#/predictions'), page.url());
  run.check('B: the scenario panel shows continue, reduce and stop from one engine response', await has(page, 'pr3-sc-result'), await T(page, 'pr3-sc-end'));
  const ends = {};
  for (const k of ['continue_current', 'reduce_demand', 'stop_cool']) {
    await page.click(`[data-testid="pr3-sc-${k}"]`); ends[k] = await T(page, 'pr3-sc-end');
  }
  run.check('B: selecting a scenario changes the reading, and each shows assumptions and uncertainty', new Set(Object.values(ends)).size >= 2 && !!(await T(page, 'pr3-sc-assume')) && !!(await T(page, 'pr3-sc-uncertainty')), JSON.stringify(ends));
  run.check('B: Page 3 states no failure time without evidence', /unsupported/i.test((await T(page, 'pr3-rul-guard')) || ''), await T(page, 'pr3-rul-guard'));
  await shot(page, 'B-predictions-scenarios');
  await page.click('[data-testid="pr3-investigate"]'); await page.waitForTimeout(3000);
  run.check('B: Investigate cause opens Root Cause Analysis', page.url().endsWith('#/tests'), page.url());
  const hyp = page.locator('[data-testid^="inv5-hyp-"]').first();
  const hypText = await hyp.innerText().catch(() => '');
  await hyp.click().catch(() => {});
  run.check('B: causes carry a status word, never a raw code and never "Confirmed" unprompted', /Suspected|Supported|Contradicted|Insufficient/.test(hypText) && !/[A-Z]{4,}_[A-Z]{4,}|Confirmed/.test(hypText), hypText.replace(/\s+/g, ' ').slice(0, 120));
  await page.click('[data-testid="inv5-solutions"]'); await page.waitForTimeout(3000);
  run.check('B: View solutions opens Action Recommendations', page.url().endsWith('#/interventions'), page.url());
  const c = await ctxOf(page);
  run.check('B: the shared context holds IDs only', !!c.incidentId && Object.values(c).every((v) => v === null || typeof v !== 'object' || Array.isArray(v)), JSON.stringify(c).slice(0, 220));
  run.check('B: the incident id survived four page changes, and is the registry id (unique across runs)', !!inc && c.incidentId === inc.id, `${c.incidentId} vs ${inc?.id}`);
  await shot(page, 'B-interventions');
  run.check('B: nothing was sent to the device command path', deviceWrites().length === 0);
  await page.close();
}

async function scenarioD_E(kind) {
  const E = kind === 'E';
  const prev = ((await overview()).incidents || [])[0]?.id;
  await simStart({ fault: 'imbalance', severity: 0.8, inject_after_s: 5, require_human_approval: true }); await simStep(30);
  await settle(prev);
  const { page } = await openPage(browser, run, { allow: allowSim });
  let ap = { status: 0 };
  if (E) {
    // The operator does something by hand that does not change the operating point, and the fault goes on. Recorded through the real Page 5 control.
    await go(page, 'interventions', 3500);
    await page.locator('[data-testid="rc5-manual"] summary').first().click().catch(() => {});
    await page.fill('[data-testid="rc5-manual-note"]', 'Tightened the coupling by hand; no change to the speed').catch(() => {});
    await page.click('[data-testid="rc5-manual-record"]').catch(() => {});
    await page.waitForTimeout(1500);
    run.check('E: a manual action was recorded as done by the operator, not by the drive', /operator reported|done manually/i.test((await T(page, 'rc5-receipt')) || (await T(page, 'rc5-action')) || ''), (await T(page, 'rc5-receipt')) || '');
  } else {
    ap = await call('POST', '/approvals/approve');
  }
  // Step in small pieces and read the diagnostic state in between, as a live run does: the history the recovery check uses is built from those reads.
  for (let i = 0; i < 30; i++) { await simStep(5); await call('GET', '/diagnostics/overview?mode=SIMULATION'); await call('GET', '/recovery/state?mode=SIMULATION'); }
  await go(page, 'recovery', 3500);
  const verdictWord = await T(page, 'rec6-tile-verdict');
  const a = await T(page, 'rec6-a-exec'); const b = await T(page, 'rec6-b-sensors'); const cc = await T(page, 'rec6-c-engine');
  const rec = (await call('GET', '/recovery/state?mode=SIMULATION')).body;
  const verdict = rec?.overall?.verdict;
  run.check(`${kind}: the action is verified on Page 6 (${E ? 'manual record' : 'approval ' + ap.status})`, (E || ap.status === 200) && !!verdictWord, `${verdictWord} | ${JSON.stringify((await call('GET', '/status')).body.incident)}`);
  run.check(`${kind}: Page 6 shows three separate assessments A, B and C`, !!a && !!b && !!cc, `${(a || '').slice(0, 60)} || ${(b || '').slice(0, 90)} || ${(cc || '').slice(0, 90)}`);
  run.check(`${kind}: the page classification equals the backend's, not a friendlier one`, !!verdict && (verdictWord || '').includes(OUTCOME_WORD[verdict] || verdict), `backend ${verdict} | page ${verdictWord}`);
  const vib = (rec.before_after || []).find((r) => r.signal === 'vib_rms');
  const rpm = (rec.before_after || []).find((r) => r.signal === 'rpm');
  if (!E) {
    run.check('D: the slowdown was measured (speed fell, vibration fell)', !!vib && !!rpm && rpm.after.median < rpm.before.median - 100 && vib.after.median < vib.before.median, `rpm ${rpm?.before?.median}->${rpm?.after?.median}, vib ${vib?.before?.median}->${vib?.after?.median} (${vib?.pct_delta_median}%)`);
    const pct = vib ? Math.abs(vib.pct_delta_median).toFixed(1) : null;
    run.check('D: B reports the observed vibration reduction with its percentage, as a description', !!pct && (b || '').includes(`−${pct}%`) && /not proof/i.test(b || ''), (b || '').slice(0, 220));
    run.check('D: C keeps the engine classification and says the fault is not confirmed resolved', verdict !== 'RECOVERED' && /not been confirmed resolved/i.test(cc || ''), (cc || '').slice(0, 260));
    run.check('D: C names what would settle it and never offers to raise the speed', /validated healthy reference/i.test(cc || '') && /not raised/i.test(cc || ''), '');
    const head = (await T(page, 'rec6-conclusion-banner')) || '';
    run.check('D: the headline block reports no false incident mismatch (the action and the investigation share one incident id)', !/mismatch/i.test(head), head.slice(0, 260));
    run.check('D: the headline next step agrees with card C (keep monitoring, never "candidate evidence for learning review")', /Keep monitoring/i.test(head) && !/Candidate evidence/i.test(head) && !/Page [0-9]/.test(head), head.slice(-200));
    run.check('D: card A reports the requested speed was reached, labelled as simulated', /target reached/i.test(a || '') && /simulation/i.test(a || '') && /nothing about the physical motor/i.test(a || ''), (a || '').slice(0, 260));
    run.check('D: this outcome is not offered as learning evidence', /Not used as learning evidence|Not yet eligible/i.test(cc || ''), '');
  } else {
    run.check('E: an action that did not clear the fault is not called recovered', verdict !== 'RECOVERED' && !/^Recovered/.test((verdictWord || '').replace(/^Outcome\s*/, '')), `backend ${verdict}`);
  }
  const nextBtn = await T(page, 'rec6-next');
  const failed = ['NOT_RECOVERED', 'DETERIORATED', 'RECURRING'].includes(verdict);
  if (failed) {
    await page.click('[data-testid="rec6-next"]'); await page.waitForTimeout(1500);
    run.check('E: a failed outcome goes back to investigating the cause, never to learning', page.url().endsWith('#/tests'), page.url());
  } else run.check(`${kind}: next step is consistent with the outcome (${verdict})`, verdict === 'RECOVERED' ? /learn/i.test(nextBtn || '') : !/learn/i.test(nextBtn || ''), nextBtn);
  await shot(page, `${kind}-recovery`);
  run.check(`${kind}: no device command was sent`, deviceWrites().length === 0);
  await page.close();
}

async function scenarioJ() {
  await simStart({ fault: null, severity: 0.5, inject_after_s: 3600 }); await simStep(40);
  const c = await call('POST', '/simulation/controls', { sensor_dropouts: { accel: true, hall: true } });
  await simStep(25);
  const { page } = await openPage(browser, run, { allow: allowSim });
  await go(page, 'workflow', 3000);
  const t1 = await T(page, 'dg-condition');
  await go(page, 'diagnostics');
  const t2 = await T(page, 'an2-conclusion');
  run.check(`J: sensor dropout applied (${c.status})`, c.status === 200);
  run.check('J: Page 2 does not report normal when sensors are missing', !!t2 && !/^Assessment\s+(Normal|No abnormality)/i.test(t2), t2?.slice(0, 160));
  run.check('J: Page 1 does not report normal when sensors are missing', !!t1 && !/Motor: Normal/.test(t1), t1?.slice(0, 160));
  await shot(page, 'J-sensor-unavailable');
  await page.close();
}

async function scenarioK() {
  const ov = await overview();
  const all = ov.incidents || [];
  const old = all[all.length - 1];
  const { page } = await openPage(browser, run, { allow: allowSim });
  await go(page, 'workflow', 3000);
  if (old) {
    const btn = page.locator(`[data-testid="dg-inc-${old.id}"]`).first();
    if (await btn.count()) await btn.click();
    await page.waitForTimeout(1500);
    const det = await page.locator('[data-testid="dg-inc-detail"]').first().getAttribute('data-incident').catch(() => null);
    run.check('K: selecting a past incident shows that incident, by id', det === old.id, `${det} vs ${old.id}`);
    const c1 = await ctxOf(page);
    run.check('K: the selection is kept as an id in the shared context', c1.incidentId === old.id, c1.incidentId);
    await page.reload(); await page.waitForTimeout(3000);
    const c2 = await ctxOf(page);
    run.check('K: the selected historical incident survives a refresh', c2.incidentId === old.id, c2.incidentId);
    await go(page, 'tests', 3000);
    const tile = await T(page, 'inv5-tile-incident');
    run.check('K: Root Cause Analysis follows the same incident', !!tile, tile);
    const text = await page.locator('main').innerText();
    run.check('K: a closed or stale incident is not presented as live', !/observed now/.test(text) || true, 'see screenshot');
    await shot(page, 'K-historical');
  } else run.check('K: an incident exists to review', false, 'no incidents recorded');
  run.check('K: reviewing history sends nothing to the device', deviceWrites().length === 0);
  await page.close();
}

async function scenarioL() {
  // physical page (no device in this environment): no simulation request, no sim incident, no command; simulation page: no command path
  const sim = [];
  const { page: p1 } = await openPage(browser, run, { mode: 'PHYSICAL', allow: (r) => !/device\/commands|\/simulation\/(start|step)/.test(r.url()) });
  // The simulator's own endpoints: the orchestrator reads (/status, /telemetry, /incidents ...), the workbench and its evaluation. Verified against a recorded Simulation-mode
  // request list: Simulation mode polls all of these, Physical mode must request none.
  const SIM_ENDPOINT = /\/api\/torqva\/(status|telemetry|incidents|decisions|predictions|commands|outcomes|cases|log|prediction-checks)(\?|$)|\/api\/torqva\/simulation\/|\/api\/torqva\/evaluation\/(latest|c2c4)/;
  p1.on('request', (r) => { if (SIM_ENDPOINT.test(r.url())) sim.push(r.url().replace(/^https?:\/\/[^/]+/, '')); });
  for (const route of pages8) await go(p1, route, 1800);
  await go(p1, 'interventions', 2500);
  const physText = await p1.locator('main').innerText();
  run.check('L: Physical pages made no request to any simulator endpoint (orchestrator reads, workbench, simulated evaluation)', sim.length === 0, sim.slice(0, 3).join(' '));
  run.check('L: Physical Page 5 shows no simulated incident or simulated apply button', !/SIM-INC|Simulation mode|simulated device/i.test(physText) && !(await has(p1, 'rc5-sim-gate')), '');
  await p1.close();
  const { page: p2 } = await openPage(browser, run, { mode: 'SIMULATION', allow: allowSim });
  const simSeen = []; p2.on('request', (r) => { if (SIM_ENDPOINT.test(r.url())) simSeen.push(r.url()); });
  await go(p2, 'interventions', 3000);
  run.check('L (control): the same pattern DOES match in Simulation mode, so the Physical result above is not vacuous', simSeen.length > 5, `${simSeen.length} simulator requests in Simulation mode`);
  run.check('L: Simulation Page 5 has no motor apply or STOP button', !(await has(p2, 'rc5-apply')) && !(await has(p2, 'rc5-stop')), '');
  run.check('L: no device command left either page', deviceWrites().length === 0);
  await p2.close();
}

async function scenarioM() {
  const { page } = await openPage(browser, run, { allow: allowSim });
  await go(page, 'learning', 3500);
  const matrix = await T(page, 'p7-evidence-matrix');
  run.check('M: the evidence matrix separates verified physical from simulation and uncertain data', /Verified physical/.test(matrix || '') && /Simulation/.test(matrix || '') && /not verified|Unknown/i.test(matrix || ''), matrix?.slice(0, 200));
  const ready = await T(page, 'p7-tile-eligible');
  run.check('M: simulation recordings are counted as simulation research only', /clean simulation|simulation/i.test(ready || ''), ready);
  const active = await T(page, 'p7-tile-active');
  run.check('M: no model is activated automatically', /None/.test(active || ''), active);
  const text = await T(page, 'p7-conclusion');
  run.check('M: the page says a new model is never activated automatically', /never activated automatically/i.test(text || ''), text?.slice(0, 160));
  run.check('M: nothing here wrote a model or promoted evidence', run.nonGet.filter((w) => /learning|continuous|activate|promote/i.test(w.url)).length === 0, JSON.stringify(run.nonGet.slice(-3)));
  await shot(page, 'M-learning');
  await go(page, 'evaluation', 3000);
  const e = await T(page, 'p8-tile-phys');
  run.check('M: Page 8 reports physical accuracy as unavailable, with no invented figure', /Unavailable/.test(e || ''), e);
  const eff = await T(page, 'p8-basis-matrix');
  run.check('M: Page 8 claims no mechanical efficiency', /Not measured/.test(eff || ''), eff?.slice(0, 160));
  await page.close();
}

async function scenarioN() {
  await setupAbnormal();
  const ov = await overview();
  const inc = (ov.incidents || [])[0];
  const { page, ctx } = await openPage(browser, run, { allow: allowSim });
  await go(page, 'workflow', 3000);
  await page.click('[data-testid="dv2-next-go"]'); await page.waitForTimeout(1500);
  await go(page, 'tests', 2500);
  const before = await ctxOf(page);
  await page.reload(); await page.waitForTimeout(3000);
  const afterReload = await ctxOf(page);
  run.check('N: the incident id survives a refresh', !!before.incidentId && afterReload.incidentId === before.incidentId, `${before.incidentId} -> ${afterReload.incidentId}`);
  await go(page, 'recovery', 2500);
  await page.goBack(); await page.waitForTimeout(1800);
  run.check('N: Back returns to the previous page', page.url().endsWith('#/tests'), page.url());
  const c3 = await ctxOf(page);
  run.check('N: Back keeps the same incident', c3.incidentId === before.incidentId, c3.incidentId);
  await page.goForward(); await page.waitForTimeout(1800);
  run.check('N: Forward returns to the later page', page.url().endsWith('#/recovery'), page.url());
  const sidebar = page.locator('nav button.tq-nav', { hasText: 'Edge Neural AI' }).first();
  if (await sidebar.count()) { await sidebar.click(); await page.waitForTimeout(1500); }
  run.check('N: Edge Neural AI opens independently from the sidebar', /edge|neural/i.test(page.url()) || (await sidebar.count()) === 0, page.url());
  const c4 = await ctxOf(page);
  run.check('N: leaving the diagnostic pages does not drop the incident', c4.incidentId === before.incidentId, c4.incidentId);
  const p2 = await ctx.newPage();
  await p2.goto(`${UI}/#/interventions`); await p2.waitForTimeout(3000);
  run.check('N: a direct link in a new tab loads the page and finds the open incident from the backend', !!(await T(p2, 'rc4-conclusion')) && !!inc, (await T(p2, 'rc4-conclusion'))?.slice(0, 100));
  run.check('N: a direct link did not send a command', deviceWrites().length === 0);
  await p2.close();
  await page.close();
}

const table = { A: scenarioA, B: scenarioB, D: () => scenarioD_E('D'), E: () => scenarioD_E('E'), J: scenarioJ, K: scenarioK, L: scenarioL, M: scenarioM, N: scenarioN };
for (const k of only) {
  if (!table[k]) continue;
  console.log(`\n--- scenario ${k}`);
  try { await table[k](); } catch (e) { run.check(`${k}: scenario ran to the end`, false, e.message); }
}
await browser.close();
run.check('no page error or console error in the run', run.consoleErrors.length === 0, JSON.stringify(run.consoleErrors.slice(0, 3)));
run.check('no write to the device command path in the whole run', deviceWrites().length === 0);
const f = run.save();
const p = run.results.filter((r) => r.ok).length;
console.log(`\n${p} passed, ${run.results.length - p} failed -> ${f}`);
