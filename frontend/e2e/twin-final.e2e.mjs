// Digital Twin final verification in a normal GPU-accelerated Chrome (RTX 3050 via D3D11), against the isolated stack and the project's REAL recordings:
// replay of a v2 recording with RFID and acoustic data and of a v1 recording, timeline sync, mode switching, evidence association (engine state mocked at the HTTP
// boundary), camera interaction, wiring/visibility, responsive layout, scene cleanup and memory stability across repeated navigation. Read-only: any write fails the run.
//   TORQVA_URL=http://localhost:5180/ SHOTS_DIR=../docs/reports/digital_twin/final node e2e/twin-final.e2e.mjs
import { chromium } from 'playwright-core';
import fs from 'fs';
const URL = process.env.TORQVA_URL || 'http://localhost:5180/';
const OUT = process.env.SHOTS_DIR || './e2e-shots'; fs.mkdirSync(OUT, { recursive: true });
const V2 = '20261130_000223_physical', V1 = '20261123_181203_physical';
const res = []; const check = (n, ok, x = '') => res.push(`${ok ? 'PASS' : 'FAIL'}  ${n} ${x}`);
const browser = await chromium.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true, args: ['--force_high_performance_gpu', '--ignore-gpu-blocklist', '--enable-precise-memory-info', '--js-flags=--expose-gc'] });
const writes = [], errors = [];
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
await page.addInitScript(() => { try { localStorage.removeItem('torqva.mode'); localStorage.setItem('torqva.theme', 'dark'); } catch { /* none */ } });
page.on('request', (r) => { if (r.method() !== 'GET' && /\/api\//.test(r.url())) writes.push(`${r.method()} ${r.url().replace(/^.*\/api\/torqva/, '')}`); });
page.on('console', (m) => { if (m.type() === 'error' || (m.type() === 'warning' && /THREE|WebGL/i.test(m.text()))) errors.push(m.text().slice(0, 160)); });
page.on('pageerror', (e) => errors.push('pageerror ' + e.message));
let evidence = false;
const j = (route, json) => route.fulfill({ json });
await page.route('**/api/torqva/anomaly/state**', (r) => (evidence ? j(r, { anomalies: [{ title: 'Vibration above reference', severity: 'warn', affected_signals: ['vib_rms'], summary: 'Vibration RMS is 3.1 sigma above the speed-bin reference.' }, { title: 'Multisensor shift', severity: 'warn', affected_signals: [], summary: 'no signal named' }] }) : r.continue()));
await page.route('**/api/torqva/prediction/state**', (r) => (evidence ? j(r, { warnings: [{ signal: 'housing', label: 'Housing temperature', state: 'active', summary: 'May cross its limit in about 600 s.' }] }) : r.continue()));
await page.route('**/api/torqva/investigation/state**', (r) => (evidence ? j(r, { hypotheses: [{ title: 'Rotor imbalance', status: 'SUSPECTED', qualitative_support: 'weak', supporting_evidence: [{ signal: 'vib_o1' }], contradicting_evidence: [] }, { title: 'Overload', status: 'CONTRADICTED', contradicting_evidence: [{ signal: 'current' }] }] }) : r.continue()));
const attr = (n) => page.getAttribute('[data-testid=twin-model]', n);
const nav = async (l) => { await page.click(`nav button.tq-nav:has-text("${l}")`); await page.waitForTimeout(350); };
const ready = () => page.waitForSelector('[data-testid=twin-model][data-status=ready]', { timeout: 60000 });
const heap = () => page.evaluate(() => { window.gc?.(); return +(performance.memory.usedJSHeapSize / 1048576).toFixed(1); });
const kpis = async () => (await page.textContent('[data-testid=twin-kpis]')).replace(/[,\s]/g, '');

await page.goto(URL);
await page.waitForSelector('nav button.tq-nav:has-text("Digital Twin")', { timeout: 20000 });
const gl = await page.evaluate(() => { const c = document.createElement('canvas').getContext('webgl2'); const e = c?.getExtension('WEBGL_debug_renderer_info'); return e ? c.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'none'; });
check('Chrome renders with the discrete GPU', /RTX 3050/.test(gl), gl);
await nav('Digital Twin'); await ready(); await page.waitForTimeout(1200);

// ---- component visibility, camera, wiring
const d0 = await page.evaluate(() => ({ ...document.querySelector('[data-testid=twin-model]').dataset }));
check('a still frame (with shadows and ambient occlusion passes) stays under 450 draw calls', +d0.calls > 100 && +d0.calls < 450, `${d0.calls} calls, ${d0.triangles} triangles in the still frame`);
await page.locator('.tq-t3-host').scrollIntoViewIfNeeded(); await page.waitForTimeout(300);
const box = await page.locator('.tq-t3-host').boundingBox();
const cam0 = await attr('data-camera');
await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2); await page.mouse.down(); await page.mouse.move(box.x + box.width / 2 + 120, box.y + box.height / 2 + 40, { steps: 8 }); await page.mouse.up(); await page.waitForTimeout(500);
check('dragging orbits the camera', Math.abs(+(await attr('data-camera')).split(',')[0] - +cam0.split(',')[0]) > 10, `${cam0} -> ${await attr('data-camera')}`);
await page.keyboard.down('Control'); await page.mouse.wheel(0, -300); await page.keyboard.up('Control'); await page.waitForTimeout(400);
check('Ctrl + wheel zooms', (await attr('data-camera')).split(',')[3] !== cam0.split(',')[3] || (await attr('data-camera')).split(',')[2] !== cam0.split(',')[2], await attr('data-camera'));
await page.click('[data-testid=t3-view-iso]'); await page.waitForTimeout(700);
for (const id of ['rfid', 'rfidKey', 'mic', 'leds', 'buzzer', 'oled']) {
  await page.selectOption('[data-testid=twin-pick]', id); await page.click('[data-testid=t3-focus]'); await page.waitForTimeout(500);
  check(`${id}: selected and framed (data-selected)`, (await attr('data-selected')) === id);
}
await page.selectOption('[data-testid=twin-pick]', ''); await page.click('[data-testid=t3-view-iso]'); await page.waitForTimeout(600);
await page.click('[data-testid=t3-wiring]'); await page.waitForTimeout(250); const callsNoWire = +(await attr('data-calls')); await page.click('[data-testid=t3-wiring]'); await page.waitForTimeout(250);
check('hiding the wiring removes its draw calls', callsNoWire < +d0.calls, `${d0.calls} -> ${callsNoWire}`);
await page.screenshot({ path: `${OUT}/final-scene.png` });

// ---- evidence association (engine state mocked; nothing else)
evidence = true;
await page.waitForSelector('[data-testid=t3-evidence]', { timeout: 30000 });
const evLabel = await page.textContent('[data-testid=t3-evidence]');
check('evidence marks 3 parts (accelerometer, temperature sensor, INA219); the unattributable finding marks none', /3 part/.test(await page.getAttribute('[data-testid=t3-evidence]', 'aria-label') || '') || /3 part/.test(await page.getAttribute('[data-testid=t3-evidence]', 'title') || '') || /Evidence 3/.test(evLabel), evLabel);
await page.selectOption('[data-testid=twin-pick]', 'accel');
let t = await page.textContent('[data-testid=twin-evidence]');
check('accelerometer: measured abnormality and suspected cause are separate, with the not-a-sensor-fault caveat', /Measured abnormality/.test(t) && /Suspected cause/.test(t) && /does not mean the ADXL345 itself is faulty/.test(t));
await page.selectOption('[data-testid=twin-pick]', 'temp'); t = await page.textContent('[data-testid=twin-evidence]');
check('temperature: predicted risk is labelled a forecast, not a failure', /Predicted risk/.test(t) && /not a confirmed failure/.test(t));
await page.selectOption('[data-testid=twin-pick]', 'ina'); t = await page.textContent('[data-testid=twin-evidence]');
check('INA219: contradicted hypothesis is shown as contradicted', /Contradicted hypothesis/.test(t));
await page.selectOption('[data-testid=twin-pick]', 'hall'); t = await page.textContent('[data-testid=twin-detail]');
check('a part no evidence names says so without claiming it is healthy', /No evidence names this component/.test(t));
await page.screenshot({ path: `${OUT}/final-evidence.png` });
evidence = false; await page.selectOption('[data-testid=twin-pick]', '');

// ---- replay of the real v2 recording (RFID + acoustic)
await page.click('[data-testid=twin-replay-toggle]');
await page.waitForSelector(`[data-testid=twin-replay-pick] option[value="${V2}"]`, { state: 'attached', timeout: 20000 });
const opts = await page.locator('[data-testid=twin-replay-pick] option').evaluateAll((o) => o.map((x) => x.value).filter(Boolean));
check('the Physical page lists only physical recordings', opts.length > 5 && opts.every((v) => /_physical$/.test(v)), `${opts.length} listed`);
await page.selectOption('[data-testid=twin-replay-pick]', V2);
await page.waitForSelector('[data-testid=twin-replay-badge]');
const dur = parseFloat((await page.textContent('[data-testid=twin-replay-time]')).split('/')[1]);
check('timeline spans the recording', dur > 1000, `${dur} s`);
await page.fill('[data-testid=twin-replay-seek]', '18.6'); await page.waitForTimeout(600);
check('a recorded RFID STOP at t = 18 s shows the key at the reader', (await attr('data-key')) !== 'rest', await attr('data-key'));
await page.fill('[data-testid=twin-replay-seek]', '22.9'); await page.waitForTimeout(600);
check('a recorded DENIED tap shows the key with the denied tone', (await attr('data-key')) === 'crit', await attr('data-key'));
await page.fill('[data-testid=twin-replay-seek]', '30'); await page.waitForTimeout(600);
check('between events the key is back at rest', (await attr('data-key')) === 'rest');
await page.fill('[data-testid=twin-replay-seek]', '100'); await page.waitForTimeout(500);
await page.selectOption('[data-testid=twin-pick]', 'mic');
const micTxt = await page.textContent('[data-testid=twin-detail]');
check('the recorded acoustic level is shown as RECORDED uncalibrated dBFS', /RECORDED/.test(micTxt) && /dBFS/.test(micTxt) && /recorded at t = \d/.test(micTxt));
await page.selectOption('[data-testid=twin-pick]', 'accel');
check('recorded vibration columns are mapped', /Peak vibration/.test(await page.textContent('[data-testid=twin-detail]')));
await page.selectOption('[data-testid=twin-pick]', '');
const k1 = await kpis(); await page.fill('[data-testid=twin-replay-seek]', String(Math.floor(dur * 0.6))); await page.waitForTimeout(500);
check('seeking changes every KPI together (one timeline)', (await kpis()) !== k1);
await page.selectOption('[data-testid=twin-replay-speed]', '10'); await page.fill('[data-testid=twin-replay-seek]', '200'); await page.waitForTimeout(300);
await page.click('[data-testid=twin-replay-play]'); await page.waitForTimeout(1800);
const tPlay = parseFloat(await page.textContent('[data-testid=twin-replay-time]'));
check('play at 10x advances the clock about 10 s per second', tPlay > 205 && tPlay < 260, `t=${tPlay}`);
await page.click('[data-testid=twin-replay-play]');
check('replay is labelled HISTORICAL in the page and scene', (await page.getAttribute('[data-testid=twin-page]', 'data-replay')) === 'yes' && /HISTORICAL REPLAY/.test(await page.textContent('[data-testid=t3-banner]')));
await page.screenshot({ path: `${OUT}/final-replay-v2.png` });

// ---- older v1 recording: missing sensors stay unavailable
await page.selectOption('[data-testid=twin-replay-pick]', V1); await page.waitForTimeout(800);
await page.fill('[data-testid=twin-replay-seek]', '600'); await page.waitForTimeout(500);
await page.selectOption('[data-testid=twin-pick]', 'mic');
check('v1 recording (no microphone columns): microphone UNAVAILABLE, nothing filled in', /UNAVAILABLE/.test(await page.textContent('[data-testid=twin-detail]')) && !/RECORDED/.test(await page.textContent('[data-testid=twin-detail]')));
await page.selectOption('[data-testid=twin-pick]', 'rfid'); const rf = await page.textContent('[data-testid=twin-detail]');
check('v1 recording: no RFID events are invented', /No RFID event has been reported/.test(rf));
await page.selectOption('[data-testid=twin-pick]', '');

// ---- mode switching clears replay and lists only the other mode's recordings
await page.click('button:has-text("Simulation mode (demo)")'); await page.waitForTimeout(500);
await nav('Digital Twin'); await ready();
check('switching mode leaves replay (no state carried over)', (await page.getAttribute('[data-testid=twin-page]', 'data-source')) === 'SIMULATION' && (await page.getAttribute('[data-testid=twin-page]', 'data-replay')) === 'no');
await page.click('[data-testid=twin-replay-toggle]');
await page.waitForFunction(() => document.querySelectorAll('[data-testid=twin-replay-pick] option').length > 1, null, { timeout: 20000 });
const simOpts = await page.locator('[data-testid=twin-replay-pick] option').evaluateAll((o) => o.map((x) => x.value).filter(Boolean));
check('the Simulation page lists only simulation recordings', simOpts.length > 0 && simOpts.every((v) => /_simulation$/.test(v)), `${simOpts.length} listed`);
await page.selectOption('[data-testid=twin-replay-pick]', simOpts[0]); await page.waitForSelector('[data-testid=twin-replay-badge]');
await page.selectOption('[data-testid=twin-pick]', 'mic');
check('simulation recording: microphone has no value (the simulator has none)', /UNAVAILABLE/.test(await page.textContent('[data-testid=twin-detail]')));
await page.click('[data-testid=twin-replay-exit]');
await page.click('button:has-text("Physical mode")'); await page.waitForTimeout(500); await nav('Digital Twin'); await ready();
check('back in Physical mode: live view, no replay', (await page.getAttribute('[data-testid=twin-page]', 'data-replay')) === 'no' && (await page.getAttribute('[data-testid=twin-page]', 'data-source')) === 'PHYSICAL');
const own = (w) => /\/simulation\/(start|step)/.test(w);               // the app's own simulation driver, started by choosing Simulation mode (not by the twin)
check('no device or motor write request so far (replay cannot command the motor)', writes.filter((w) => !own(w)).length === 0, writes.join(' | '));

// ---- scene cleanup and memory across repeated navigation
await page.waitForTimeout(500);
const base = await page.evaluate(() => ({ ...document.querySelector('[data-testid=twin-model]').dataset }));
const settled = async () => { const v = []; for (let k = 0; k < 4; k++) { await page.waitForTimeout(400); v.push(await heap()); } return Math.min(...v); };   // lowest of four collected readings: garbage-collector timing is noisy
for (let i = 0; i < 2; i++) { await nav('Overview'); await nav('Digital Twin'); await ready(); }            // warm-up remounts (first-use allocations)
const h0 = await settled(); const samples = [];
for (let i = 0; i < 12; i++) {
  await nav('Overview'); const canvases = await page.locator('canvas').count();
  if (i === 0) check('leaving the twin removes its canvas', canvases === 0, `${canvases}`);
  await nav('Digital Twin'); await ready(); await page.waitForTimeout(300);
  if (i % 4 === 3) samples.push(await settled());
}
const end = await page.evaluate(() => ({ ...document.querySelector('[data-testid=twin-model]').dataset }));
check('geometries, textures and programs are identical after 14 remounts (no GPU object leak)', end.geometries === base.geometries && end.textures === base.textures && end.programs === base.programs, `${base.geometries}/${base.textures}/${base.programs} -> ${end.geometries}/${end.textures}/${end.programs}`);
const h1 = await settled();
check('JS heap after 12 more remounts is within 20% of the start (collected readings)', h1 < h0 * 1.2 + 3, `${h0} MB -> ${samples.join(', ')} -> ${h1} MB`);
check('exactly one canvas on the twin page', (await page.locator('canvas').count()) === 1);

// ---- responsive layout (dark + light)
for (const theme of ['dark', 'light']) {
  await page.evaluate((th) => { localStorage.setItem('torqva.theme', th); }, theme); await page.reload(); await nav('Digital Twin'); await ready();
  for (const w of [1920, 1440, 1024, 768, 390]) {
    await page.setViewportSize({ width: w, height: w > 800 ? 1000 : 900 }); await page.waitForTimeout(500);
    const of = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    check(`[${theme}] no horizontal overflow at ${w}px`, of <= 1, `overflow=${of}`);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}
check('no write request in the whole run except the simulation driver of the app shell', writes.filter((w) => !own(w)).length === 0, writes.join(' | '));
check('no console errors or WebGL/Three warnings', errors.length === 0, errors.slice(0, 3).join(' | '));
console.log(res.join('\n')); console.log(`\n${res.filter((r) => r.startsWith('PASS')).length}/${res.length} checks passed`);
await browser.close();
process.exit(res.some((r) => r.startsWith('FAIL')) ? 1 : 0);
