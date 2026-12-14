// Real-browser verification of the 3D Pin Mapping view against the isolated review backend: real mouse picking, search, filters, camera limits, theme switch,
// the viewing modes (Overview / Inspect; the studio's other three have their own script), the no-scroll stage, tab switch (renderer released), remount leaks, WebGL context loss -> fallback, hidden-page behaviour, and performance (load time, frame time, FPS, heap, GPU).
//   BASE_URL=http://127.0.0.1:5181 node e2e/hardware-3d-verify.mjs <out.json> [width] [height]
//   WIRING_FIXTURE=<pins json with a "wiring" key>: when the backend serves no documented wiring yet, the page is given that file's wiring block (the result records it).
// CHANGED for the five-mode wiring studio (Overview, Beginner, Realistic 3D, Inspect, Engineering; see e2e/pin3d-studio-verify.mjs for the modes themselves). Under the
// No-Legacy policy the checks that pinned the retired three-mode design were rewritten, not loosened: the old 'Full wiring' mode IS the new Overview (it draws every wire),
// so "Overview draws no wiring" is gone by design and every use of pin3d-mode-full now uses pin3d-mode-overview; "Show all wiring" returns to Overview. The draw-call
// budget (< 250) is still measured twice: in Overview and in Realistic 3D (the full assembly). Every other threshold is unchanged.
// Nothing here talks to a serial port or the motor: the page is read-only and the backend is the simulation review environment.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { evidenceFile } from './evidence.mjs';

const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const outFile = evidenceFile(path.resolve(process.argv[2] || path.join(process.env.TEMP || '.', 'pin3d_verify.json')));
const width = Number(process.argv[3] || 1440), height = Number(process.argv[4] || 900);
const browser = await chromium.launch({ executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true, args: [...(process.env.IGPU ? [] : ['--force_high_performance_gpu']), '--ignore-gpu-blocklist', '--enable-precise-memory-info'] });
const dpr = Number(process.env.DPR || 1);
const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: dpr });
const logs = [];
page.on('console', (m) => { if (m.type() === 'error' || (m.type() === 'warning' && !/X4122|THREE.WebGLProgram/.test(m.text()))) logs.push(`${m.type()}: ${m.text().slice(0, 240)}`); });
page.on('pageerror', (e) => logs.push(`pageerror: ${e.message}`));
await page.addInitScript((tok) => { if (tok) sessionStorage.setItem('torqva.token', tok); localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', 'light'); localStorage.setItem('torqva.navgroups', '[]'); }, process.env.TOKEN || '');

// The documented wiring (power, passives, motor-power cables) comes from the backend's pins response; a fixture fills it in when the backend has none.
let wiringInjected = false;
if (process.env.WIRING_FIXTURE) {
  const w = JSON.parse(fs.readFileSync(process.env.WIRING_FIXTURE, 'utf8')).wiring;
  await page.route('**/hardware/pins*', async (route) => { const r = await route.fetch(); const j = await r.json(); if (!j.wiring && w) { j.wiring = w; wiringInjected = true; } await route.fulfill({ response: r, json: j }); });
}
if (process.env.CPU_THROTTLE) { const cdp = await page.context().newCDPSession(page); await cdp.send('Emulation.setCPUThrottlingRate', { rate: Number(process.env.CPU_THROTTLE) }); }
const R = { cpuThrottle: Number(process.env.CPU_THROTTLE || 1), viewport: `${width}x${height}`, deviceScaleFactor: dpr, checks: [], perf: {} };
const check = (name, ok, detail = '') => { R.checks.push({ name, ok: !!ok, detail: String(detail) }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` — ${detail}` : ''}`); };
const eng = (fn, arg) => page.evaluate(`(${fn.toString()})(${JSON.stringify(arg ?? null)}, document.querySelector('[data-testid="pin3d-canvas"]')?.__pin3d)`);
const settle = (ms = 700) => page.waitForTimeout(ms);
const ready = () => page.waitForSelector('[data-testid="pin3d"][data-status="ready"]', { timeout: 40000 });

// ------------------------------------------------------------------------------------------------ load time
const t0 = Date.now();
await page.goto(`${base}/#/device/configuration/pins`);
await ready();
const loadMs = Date.now() - t0;
await settle(1200);
R.perf.timeToReadyMs = loadMs;
R.perf.engineBuild = await eng((_, e) => e.perf());
R.perf.stats = await eng((_, e) => ({ buildMs: e.stats.buildMs, warmMs: e.stats.warmMs, drawCalls: e.stats.drawCalls, triangles: e.stats.triangles, init: e.stats.init }));
const doc = await eng((_, e) => ({ status: e.model.wiring?.status, pjumpers: e.pjumpers.size, passives: e.passives.size, cables: e.cables.size, boards: e.boards.size }));
R.documentedWiring = { ...doc, injectedFromFixture: wiringInjected };
const hasDoc = doc.status === 'documented_not_verified';
check('3D view reaches ready', true, `${loadMs} ms from navigation (includes the lazy chunk, /hardware/pins, registry and first frame)`);
check('the default mode is Overview', (await page.getAttribute('[data-testid="pin3d"]', 'data-mode')) === 'overview', '');
const visWires = () => eng((_, e) => [...e.wires.values()].filter((x) => x.group?.visible ?? x.line?.visible ?? x.visible).length);
const noScroll = await page.evaluate(() => { window.scrollTo(0, 0); const r = document.querySelector('.pin3d').getBoundingClientRect(); return { top: Math.round(r.top), bottom: Math.round(r.bottom), inner: window.innerHeight }; });
R.perf.stage = noScroll;
check('the whole 3D stage is on screen without scrolling', noScroll.bottom <= noScroll.inner + 1 && noScroll.top < noScroll.inner * 0.5, JSON.stringify(noScroll));
check('Overview draws every configured wire (it replaces the old Full wiring view)', (await visWires()) === 26, `${await visWires()} wires visible`);
const dDefault = await eng((_, e) => +e.camera.position.distanceTo(e.controls.target).toFixed(1));
const gpu = await eng((_, e) => { const gl = e.renderer.getContext(); const x = gl.getExtension('WEBGL_debug_renderer_info'); return { renderer: x ? gl.getParameter(x.UNMASKED_RENDERER_WEBGL) : 'n/a', webgl: gl.getParameter(gl.VERSION) }; });
R.perf.gpu = gpu;

// ------------------------------------------------------------------------------------------------ real picking
const screenOf = (fn) => eng(fn);
const clickAt = async (pt) => { await page.mouse.move(pt.x, pt.y); await page.mouse.down(); await page.mouse.up(); await settle(500); };
const toPage = async (pt) => { const bb = await page.locator('[data-testid="pin3d-canvas"]').boundingBox(); return { x: bb.x + pt.x * bb.width, y: bb.y + pt.y * bb.height }; };

const compPt = await screenOf((id, e) => { const p = e.parts.get('ina219').group; const v = p.getWorldPosition(p.position.clone()); v.y += 3; v.project(e.camera); return { x: v.x * 0.5 + 0.5, y: -v.y * 0.5 + 0.5 }; });
let tClick = Date.now();
await clickAt(await toPage(compPt));
check('clicking a component in 3D selects it and the panel names it', await page.locator('[data-testid="pin3d-component"]').count() === 1 && /INA219/.test(await page.locator('[data-testid="pin3d-component"]').innerText()), '');
const opac = (id) => eng((i, e) => Math.min(...[...e.parts.get(i).kit.mats].map((m) => m.opacity)), id);
check('the selected component is outlined and the other parts are dimmed (selected full, unrelated 0.5)', await eng((_, e) => !!e.outline && e.outline.visible) && (await opac('ina219')) === 1 && (await opac('rc522')) < 0.6, `ina219 ${await opac('ina219')}, rc522 ${await opac('rc522')}`);

// Interaction latency, measured inside the page: synthetic pointer events on the canvas (the events the mouse produces), then a MutationObserver on the panel until the
// selected part's name is its heading. Alternates two parts so every sample is a real change. Includes picking, the React state update and the DOM commit; excludes paint.
await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await settle(300);
const latency = await page.evaluate(async () => {
  const c = document.querySelector('[data-testid="pin3d-canvas"]'); const e = c.__pin3d;
  const pt = (id) => { const g = e.parts.get(id).group; const v = g.getWorldPosition(g.position.clone()); v.y += 3; v.project(e.camera); const b = c.getBoundingClientRect(); return { x: b.left + (v.x * 0.5 + 0.5) * b.width, y: b.top + (-v.y * 0.5 + 0.5) * b.height }; };
  const fire = (type, p) => c.dispatchEvent(new PointerEvent(type, { clientX: p.x, clientY: p.y, pointerId: 1, button: 0, buttons: type === 'pointerup' ? 0 : 1, bubbles: true, pointerType: 'mouse', isPrimary: true }));
  const out = [];
  for (const [id, name] of [['ina219', 'INA219'], ['rc522', 'RC522'], ['ina219', 'INA219'], ['rc522', 'RC522'], ['ina219', 'INA219'], ['rc522', 'RC522']]) {
    const p = pt(id);
    const done = new Promise((resolve) => { const panel = document.querySelector('.pin3d'); const t0 = performance.now(); const mo = new MutationObserver(() => { if (panel.querySelector('.pin3d-panel h3')?.textContent.includes(name)) { mo.disconnect(); resolve(performance.now() - t0); } }); mo.observe(panel, { childList: true, subtree: true, characterData: true }); setTimeout(() => { mo.disconnect(); resolve(null); }, 3000); });
    fire('pointermove', p); fire('pointerdown', p); fire('pointerup', p);
    out.push(await done);
    await new Promise((r) => setTimeout(r, 120));
  }
  return out;
});
R.perf.selectLatencyMs = latency.map((x) => (x == null ? null : +x.toFixed(1)));
const lat = latency.filter((x) => x != null).sort((a, b) => a - b);
check('selecting a part updates the panel within 100 ms (in-page timing, 6 samples)', lat.length === 6 && lat[lat.length - 1] < 100, `samples ms: ${R.perf.selectLatencyMs.join(', ')}`);
await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await settle(300);

await page.locator('[data-testid="pin3d-mode-overview"]').click(); await settle(500);
// Overview draws shared buses on top of each other, so a wire's midpoint can lie under a neighbour: pick the wire whose midpoint is farthest from every other wire's.
const wirePt = await screenOf((_, e) => { const all = [...e.wires.values()].map((x) => { const v = x.mid.clone().project(e.camera); return { id: x.w.id, x: v.x * 0.5 + 0.5, y: -v.y * 0.5 + 0.5 }; }); const gap = (a) => Math.min(...all.filter((o) => o !== a).map((o) => Math.hypot((o.x - a.x) * e.vw, (o.y - a.y) * e.vh))); return all.map((a) => ({ ...a, gap: gap(a) })).sort((p, q) => q.gap - p.gap)[0]; });
await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await settle(300);
await clickAt(await toPage(wirePt));
const wireTxt = await page.locator('[data-testid="pin3d-wire"]').count() ? await page.locator('[data-testid="pin3d-wire"]').innerText() : '';
check('clicking a wire selects it and the panel states its GPIO, class and verification', /GPIO/i.test(wireTxt) && /verification|not verified|required/i.test(wireTxt), wireTxt.replace(/\s+/g, ' ').slice(0, 140));

await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await settle(300);
// zoom the camera onto the board so the pad is large enough to hit, then click it
await eng((_, e) => { e.focus({ component: 'esp32' }); }); await settle(1300);
const padPt3 = await screenOf((_, e) => { const i = e.model.pads.findIndex((p) => p.users.length); const m = new e.camera.position.constructor(); const mat = new (e.camera.matrixWorld.constructor)(); e.esp.board.pinMesh.getMatrixAt(i, mat); m.setFromMatrixPosition(mat); e.esp.board.group.localToWorld(m); m.y += 5; m.project(e.camera); return { gpio: e.model.pads[i].gpio, x: m.x * 0.5 + 0.5, y: -m.y * 0.5 + 0.5 }; });
await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await settle(300);
await clickAt(await toPage(padPt3));
const pinTxt = await page.locator('[data-testid="pin3d-pin"]').count() ? await page.locator('[data-testid="pin3d-pin"]').innerText() : `NO PIN PANEL; target gpio ${padPt3.gpio} at ${JSON.stringify(padPt3)}; panels: ${await page.evaluate(() => [...document.querySelectorAll('.pin3d-panel [data-testid]')].map((x) => x.dataset.testid).join(','))}; hover ${await eng((_, e) => JSON.stringify(e.hover && { k: e.hover.key }))}`;
check('clicking a pin on the board selects that GPIO and lists what is wired to it', new RegExp(`GPIO ${padPt3.gpio}\\b`).test(pinTxt), pinTxt.replace(/\s+/g, ' ').slice(0, 140));

// the same selection is what the other two views show
await page.getByRole('tab', { name: 'Pin Table' }).click(); await settle(500);
const hiRows = await page.locator('[data-testid="pin-table"] tr.is-sel, [data-testid="pin-table"] [role=row].is-sel').count();
check('the selection made in 3D is highlighted in the Pin Table', hiRows > 0, `${hiRows} highlighted rows`);
const live = await page.evaluate(() => !!document.querySelector('[data-testid="pin3d-canvas"]'));
check('leaving the 3D tab releases the renderer (no canvas, no animation loop left behind)', !live, '');
await page.getByRole('tab', { name: '3D Digital Twin' }).click(); await ready(); await settle(900);
check('the selection survives a trip through the other views', await page.locator('[data-testid="pin3d-pin"], [data-testid="pin3d-component"], [data-testid="pin3d-wire"]').count() === 1, '');
await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await settle(300);

// ------------------------------------------------------------------------------------------------ search, filter
await page.fill('[data-testid="pin3d-search"]', 'rc5'); await settle(300);
check('search "rc5" offers the RC522', /RC522/.test(await page.locator('[data-testid="pin3d-results"]').innerText()), '');
await page.keyboard.press('Enter'); await settle(1300);
check('choosing a result selects and focuses it', /RC522/.test(await page.locator('[data-testid="pin3d-component"]').innerText()), '');
await page.fill('[data-testid="pin3d-search"]', 'GPIO 18'); await settle(300); await page.keyboard.press('Enter'); await settle(1300);
check('search "GPIO 18" selects that GPIO', /GPIO 18\b/.test(await page.locator('[data-testid="pin3d-panel-any"], [data-testid="pin3d-pin"], [data-testid="pin3d-wire"]').first().innerText()), '');
await page.fill('[data-testid="pin3d-search"]', 'zzzz'); await settle(300);
check('search with no match offers nothing and changes nothing', await page.locator('[data-testid="pin3d-results"]').count() === 0, '');
await page.fill('[data-testid="pin3d-search"]', '');
await page.locator('[data-testid="pin3d-mode-overview"]').click(); await settle(300);
const counts = {};
for (const f of ['all', 'power', 'sensors', 'buses', 'motor', 'peripherals', 'selected']) { await page.selectOption('[data-testid="pin3d-filter"]', f); await settle(250); counts[f] = (await page.locator('[data-testid="pin3d-count"]').innerText()).trim(); }
R.perf.filterCounts = counts;
// D2: the firmware records no power connection, so the power filter shows NO firmware wire; with documented wiring it shows the documented power jumpers and cables.
check('filters change the wire count (power: no firmware wire; documented power jumpers only when documented)', /^0 of 26 wires/.test(counts.power) && (hasDoc ? /power jumpers/.test(counts.power) : !/power jumpers/.test(counts.power)) && counts.all !== counts.buses && /^26 of 26/.test(counts.all), JSON.stringify(counts));
await page.selectOption('[data-testid="pin3d-filter"]', 'power'); await settle(300);
const powerVis = await eng((_, e) => ({ wires: [...e.wires.values()].filter((x) => x.group.visible).length, pj: [...e.pjumpers.values()].filter((x) => x.group.visible).length, cables: [...e.cables.values()].filter((x) => x.group.visible).length }));
check('the power filter draws the documented power jumpers and cables and no signal wire', powerVis.wires === 0 && (hasDoc ? powerVis.pj === doc.pjumpers && powerVis.cables === doc.cables : powerVis.pj === 0), JSON.stringify(powerVis));
await page.selectOption('[data-testid="pin3d-filter"]', 'all');
check('Overview shows all 26 configured connections', (await visWires()) === 26, `${await visWires()} visible`);
await page.locator('[data-testid="pin3d-mode-overview"]').click(); await settle(300);
check('Overview still draws every wire after the filters are cycled', (await visWires()) === 26, '');
await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click());
await eng((_, e) => e.h.onSelect({ component: 'ina219' })); await settle(500);
check('Inspect on a sensor shows only its wires (SDA and SCL) and dims the unrelated parts', (await visWires()) === 2 && (await page.getAttribute('[data-testid="pin3d"]', 'data-mode')) === 'inspect' && (await opac('ina219')) === 1 && (await opac('rc522')) < 0.6, `${await visWires()} visible; rc522 opacity ${await opac('rc522')}`);
await page.locator('[data-testid="pin3d-mode-overview"]').click(); await settle(1300);
const dAfter = await eng((_, e) => +e.camera.position.distanceTo(e.controls.target).toFixed(1));
check('Overview after an Inspect returns the camera to the whole bench (the automatic framing is undone)', Math.abs(dAfter - dDefault) < 1 && (await visWires()) === 26 && (await opac('rc522')) === 1, `distance ${dAfter}, first view ${dDefault}`);
await eng((_, e) => e.h.onSelect({ component: 'ina219' })); await settle(1200);
await page.locator('[data-testid="pin3d-clear"]').click(); await settle(1300);
const dClear = await eng((_, e) => +e.camera.position.distanceTo(e.controls.target).toFixed(1));
check('Clear after an Inspect also returns to the bench view', Math.abs(dClear - dDefault) < 1, `distance ${dClear}`);
await eng((_, e) => e.h.onSelect({ component: 'ina219' })); await settle(900);
await eng((_, e) => e.h.onSelect({ component: 'esp32' })); await settle(500);
check('Inspect on the controller draws no wires (it relates to all of them) and offers Show all wiring', (await visWires()) === 0 && await page.locator('[data-testid="pin3d-show-all-wiring"]').count() === 1, '');
await page.locator('[data-testid="pin3d-show-all-wiring"]').click(); await settle(400);
check('Show all wiring returns to Overview (every wire drawn)', (await page.getAttribute('[data-testid="pin3d"]', 'data-mode')) === 'overview' && (await visWires()) === 26, '');
// with a selection in Overview the unrelated wiring is faded: its materials must really blend (transparent), or the low opacity is ignored and it draws solid
await eng((_, e) => e.h.onSelect({ component: 'ina219' })); await page.locator('[data-testid="pin3d-mode-overview"]').click(); await settle(500);
const fade = await eng((_, e) => { const out = []; const look = (map, kind, key) => map.forEach((x, id) => { if (x.group.visible && !e.resolved[key].has(id)) out.push({ kind, id, transparent: x.mat.transparent, opacity: x.mat.opacity }); }); look(e.wires, 'wire', 'wires'); look(e.pjumpers, 'jumper', 'jumpers'); look(e.cables, 'cable', 'cables'); return out; });
check('faded (unrelated) wires, jumpers and cables are drawn see-through (transparent, low opacity)', fade.length > 0 && fade.every((f) => f.transparent && f.opacity < 0.5), `${fade.length} faded items; ${JSON.stringify(fade.find((f) => !f.transparent || f.opacity >= 0.5) || fade[0])}`);
await page.locator('[data-testid="pin3d-clear"]').click(); await page.locator('[data-testid="pin3d-mode-overview"]').click(); await settle(300);

// ------------------------------------------------------------------------------------------------ breadboard: holes, nets, passives, cables, hover, live chips
const clear = async () => { await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await settle(300); };
const projectExpr = (expr) => page.evaluate(`(() => { const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; const v = (${expr}); if (!v) return null; v.project(e.camera); return { x: v.x * 0.5 + 0.5, y: -v.y * 0.5 + 0.5 }; })()`);
// a free hole in the strip of the INA219's VCC pin (on the sensor board): frame it, then click it with the mouse
const holeInfo = await eng((_, e) => { const pl = e.model.placements.ina219; const pin = pl.pins.find((p) => p.kind === 'power') || pl.pins[0]; const m = /^(.*):(\d+)([a-j])$/.exec(pin.holeId); const rows = pl.row === 'f' ? 'ghij' : 'dcba'; const used = new Set(Object.keys(e.model.holeUse)); const id = [...rows].map((r) => `${m[1]}:${m[2]}${r}`).find((h) => !used.has(h)) || pin.holeId; return { id, pin: pin.holeId, terminal: pin.terminal }; });
// Overview now draws every wire, and a wire can lie over a hole: pick holes in Inspect with nothing selected (it draws no wiring), as the old Overview did.
await page.locator('[data-testid="pin3d-mode-inspect"]').click(); await settle(400);
await eng((id, e) => e.focus({ hole: id }), holeInfo.id); await settle(1300);
const holePt = await projectExpr(`e.holeWorld(${JSON.stringify(holeInfo.id)})`);
await clickAt(await toPage(holePt));
const holeTxt = await page.locator('[data-testid="pin3d-hole"]').count() ? await page.locator('[data-testid="pin3d-hole"]').innerText() : '';
check('clicking a breadboard hole selects that hole; the panel shows its strip and net, labelled illustrative', holeTxt.length > 0 && /illustrative/i.test(holeTxt), `${holeInfo.id}: ${holeTxt.replace(/\s+/g, ' ').slice(0, 160)}`);
const holeLit = await eng((id, e) => { const sel = e.sel; const bs = e.boards.get(id.split(':')[0]); const i = bs.built.layout.index.get(id); const c = new e._c.constructor(); bs.built.holeMesh.getColorAt(i, c); return { sel, socket: bs.built.socketColor.getHexString(), hole: c.getHexString(), mode: e.mode }; }, holeInfo.id);
check('the selected hole is tinted (instance colour), not the socket colour', holeLit.hole !== holeLit.socket, JSON.stringify(holeLit));
await clear(); await page.locator('[data-testid="pin3d-mode-overview"]').click(); await settle(300);
// a net: the 3.3 V rail (documented only)
if (hasDoc) {
  await eng((_, e) => e.h.onSelect({ net: 'v3v3' })); await settle(900);
  const netVis = await eng((_, e) => ({ mode: e.mode, pj: [...e.pjumpers.values()].filter((x) => x.group.visible).map((x) => x.j.id), wires: [...e.wires.values()].filter((x) => x.group.visible).length, holes: e.resolved.holes.size }));
  const netTxt = await page.locator('[data-testid="pin3d-net"]').count() ? await page.locator('[data-testid="pin3d-net"]').innerText() : '';
  check('selecting the 3.3 V net inspects its documented power jumpers only, and the panel says it is documented, not recorded by the firmware', netVis.mode === 'inspect' && netVis.pj.length > 0 && netVis.pj.every((id) => /v3v3|rail/.test(id)) && netVis.wires === 0 && /not|documented/i.test(netTxt), `${JSON.stringify(netVis)} | ${netTxt.replace(/\s+/g, ' ').slice(0, 120)}`);
  await clear();
  // a passive and a cable, picked with the mouse in Overview / documented
  await page.locator('[data-testid="pin3d-mode-overview"]').click(); await page.selectOption('[data-testid="pin3d-filter"]', 'documented'); await settle(400);
  await eng((_, e) => e.focus({ passive: 'c-ina219-decoupling' })); await settle(1300);
  // a point of the capacitor that is not hidden behind the jumper housings standing next to it: sample its vertices, keep one whose first hit is the capacitor
  const pasPt = await eng((_, e) => {
    const ps = e.passives.get('c-ina219-decoupling'); const pts = []; const v = new e._v.constructor();
    ps.group.traverse((o) => { if (o.isMesh) { const pos = o.geometry.attributes.position; for (let i = 0; i < pos.count; i += 3) { v.fromBufferAttribute(pos, i); o.localToWorld(v); pts.push(v.clone()); } } });
    for (const q of pts) { const n = q.clone().project(e.camera); e.ndc.set(n.x, n.y); e.ray.setFromCamera(e.ndc, e.camera); const h = e.ray.intersectObjects(e.pickTargets(), true).find((x) => x.object.material !== e.hitMat || x.object.userData.proxy); if (h?.object.userData.passive === 'c-ina219-decoupling') return { x: n.x * 0.5 + 0.5, y: -n.y * 0.5 + 0.5, sampled: pts.length }; }
    const n = ps.mid.clone().project(e.camera); return { x: n.x * 0.5 + 0.5, y: -n.y * 0.5 + 0.5, sampled: pts.length, fallback: true };
  });
  await clickAt(await toPage(pasPt));
  const pasTxt = await page.locator('[data-testid="pin3d-passive"]').count() ? await page.locator('[data-testid="pin3d-passive"]').innerText() : '';
  check('clicking a seated passive (INA219 decoupling capacitor) selects it; the panel names its value and source', /nF|µF|uF|Ω/.test(pasTxt), `${pasPt.fallback ? 'no unoccluded point found; ' : ''}${pasTxt.replace(/\s+/g, ' ').slice(0, 140)}`);
  await clear(); await page.selectOption('[data-testid="pin3d-filter"]', 'power'); await settle(300);
  await eng((_, e) => e.fit(true, 'iso')); await settle(600);
  const cabPt = await eng((_, e) => { const vw = e.vw, vh = e.vh; let best = null; e.cables.forEach((c, id) => { const v = c.mid.clone().project(e.camera); const p = { id, x: v.x * 0.5 + 0.5, y: -v.y * 0.5 + 0.5 }; const others = [...e.cables.values()].filter((o) => o !== c).map((o) => { const u = o.mid.clone().project(e.camera); return Math.hypot((u.x * 0.5 + 0.5 - p.x) * vw, (-u.y * 0.5 + 0.5 - p.y) * vh); }); p.gap = Math.min(...others); if (!best || p.gap > best.gap) best = p; }); return best; });
  await clickAt(await toPage(cabPt));
  const cabTxt = await page.locator('[data-testid="pin3d-cable"]').count() ? await page.locator('[data-testid="pin3d-cable"]').innerText() : '';
  check('clicking a heavy motor-power cable selects it; the panel says it never passes through a breadboard', /breadboard/i.test(cabTxt), `${cabPt?.id}: ${cabTxt.replace(/\s+/g, ' ').slice(0, 140)}`);
  await clear(); await page.selectOption('[data-testid="pin3d-filter"]', 'all'); await page.locator('[data-testid="pin3d-mode-overview"]').click(); await settle(400);
} else check('documented wiring checks (net, passive, cable) — NOT RUN: the backend served no documented wiring and no WIRING_FIXTURE was given', true, 'skipped');
await page.locator('[data-testid="pin3d-reset"]').click(); await settle(1200);
// hover: the engine reports { kind, sel, label, x, y } in stage pixels, once per animation frame at most
await eng((_, e) => { const o = e.h.onHover; window.__hov = []; e.h.onHover = (p) => { window.__hov.push(p && { kind: p.kind, sel: p.sel, label: p.label, x: p.x, y: p.y }); o?.(p); }; });
const inaPt = await toPage(await projectExpr(`(() => { const b = new e.ray.ray.origin.constructor(); const g = e.parts.get('ina219').group; const box = new (e.sceneBox.constructor)().setFromObject(g); box.getCenter(b); b.y = box.max.y; return b; })()`));
await page.mouse.move(inaPt.x - 40, inaPt.y - 160); await settle(150);
for (let i = 0; i <= 10; i++) await page.mouse.move(inaPt.x - 40 + i * 4, inaPt.y - 160 + i * 16);
await settle(400);
const hov = await page.evaluate(() => window.__hov);
const lastHov = hov.filter(Boolean).pop();
check('hovering a part reports { kind, sel, label, x, y } with stage coordinates', !!lastHov && lastHov.kind === 'component' && lastHov.sel?.component === 'ina219' && Number.isFinite(lastHov.x) && Number.isFinite(lastHov.y) && /INA219/.test(lastHov.label), JSON.stringify(lastHov));
// (hover reports only on a change of target or a move of more than 8 px; picking itself runs at most once per animation frame — that part is not measured here)
check('hover reports only on a change (not on every pointer move)', hov.length < 11, `${hov.length} reports for 11 moves`);
await page.mouse.move(5, 5); await settle(200);
// live chips: set on the engine directly (what the page's Live values toggle drives); no rebuild, one frame, textContent only
const chip = await page.evaluate(async () => {
  const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; const b0 = e.stats.builds; const f0 = e.stats.frames;
  e.setLiveChips({ ina219: { text: '<b>0.42 A</b>', tone: 'ok', stale: false, title: 'INA219 current' }, ds18b20: { text: '24.1 °C', tone: 'warn', stale: true } });
  await new Promise((r) => setTimeout(r, 400));
  const els = [...document.querySelectorAll('.pin3d-live')].map((x) => ({ id: x.dataset.id, text: x.textContent, cls: x.className, tone: x.dataset.tone, stale: x.dataset.stale, title: x.title, html: x.innerHTML, shown: x.style.display !== 'none' }));
  const r = { builds: e.stats.builds - b0, frames: e.stats.frames - f0, els };
  e.setLiveChips(null); await new Promise((r2) => setTimeout(r2, 200));
  r.after = document.querySelectorAll('.pin3d-live').length;
  return r;
});
const inaChip = chip.els.find((x) => x.id === 'ina219'); const dsChip = chip.els.find((x) => x.id === 'ds18b20');
check('live chips show above their parts with tone / stale classes and data-tone / data-stale / title, text set as text (no HTML)', !!inaChip && inaChip.text === '<b>0.42 A</b>' && !/<b>/.test(inaChip.html.replace(/&lt;b&gt;/g, '')) && /is-ok/.test(inaChip.cls) && inaChip.tone === 'ok' && inaChip.stale === 'false' && inaChip.title === 'INA219 current' && !!dsChip && dsChip.tone === 'warn' && dsChip.stale === 'true' && /is-warn/.test(dsChip.cls) && /is-stale/.test(dsChip.cls) && inaChip.shown, JSON.stringify(chip.els));
check('updating live chips does not rebuild the scene and draws at most a couple of frames; clearing removes them', chip.builds === 0 && chip.frames <= 2 && chip.after === 0, `builds ${chip.builds}, frames ${chip.frames}, left ${chip.after}`);
// draw calls in Overview and in Realistic 3D, both with every wire drawn (idle frames)
const dc = async () => { await settle(400); await eng((_, e) => e.invalidate()); await settle(300); return eng((_, e) => ({ drawCalls: e.stats.drawCalls, triangles: e.stats.triangles })); };
R.perf.drawOverview = await dc();
await page.locator('[data-testid="pin3d-mode-realistic"]').click(); R.perf.drawFull = await dc();
await page.locator('[data-testid="pin3d-mode-overview"]').click(); await settle(300);
check('draw calls stay under 250 in Overview and in Realistic 3D (full assembly)', R.perf.drawOverview.drawCalls < 250 && R.perf.drawFull.drawCalls < 250, `overview ${JSON.stringify(R.perf.drawOverview)}, full ${JSON.stringify(R.perf.drawFull)}`);
// V2: the engine caches built parts between rebuilds. The full-rebuild check empties that cache first (evictParts) so it still times what it always timed: every part
// built from scratch. The cached rebuild (pin data changed, parts unchanged) is measured and checked separately.
const rebuild = await eng((_, e) => { const t = []; for (let i = 0; i < 5; i++) { e.evictParts(null); e.setModel(e.model, {}); t.push(e.stats.buildMs); } return t; }); await settle(900);
R.perf.rebuildMs = rebuild;
check('setModel (a full rebuild) takes under 150 ms (median of 5 warm rebuilds)', [...rebuild].sort((a, b) => a - b)[2] < 150, `ms: ${rebuild.join(', ')}`);
const reuse = await eng((_, e) => { const t = []; for (let i = 0; i < 5; i++) { e.setModel(e.model, {}); t.push(e.stats.buildMs); } return t; }); await settle(900);
R.perf.cachedRebuildMs = reuse;
check('setModel with every part cached takes under 100 ms (median of 5)', [...reuse].sort((a, b) => a - b)[2] < 100, `ms: ${reuse.join(', ')}`);

// ------------------------------------------------------------------------------------------------ camera
const cam = (fn) => eng(fn);
for (const v of ['top', 'front', 'iso']) { await page.locator(`[data-testid="pin3d-view-${v}"]`).click(); await settle(1100); }
const polarIso = await cam((_, e) => +(e.controls.getPolarAngle() * 180 / Math.PI).toFixed(1));
check('Top, Front and Iso presets move the camera', polarIso > 30 && polarIso < 70, `iso polar ${polarIso}°`);
const canvasBox = await page.locator('[data-testid="pin3d-canvas"]').boundingBox();
const cx = canvasBox.x + canvasBox.width / 2, cy = canvasBox.y + canvasBox.height / 2;
await page.mouse.move(cx, cy);
for (let i = 0; i < 40; i++) await page.mouse.wheel(0, 400);
await settle(900);
const far = await cam((_, e) => +e.camera.position.distanceTo(e.controls.target).toFixed(1));
for (let i = 0; i < 80; i++) await page.mouse.wheel(0, -400);
await settle(900);
const near = await cam((_, e) => +e.camera.position.distanceTo(e.controls.target).toFixed(1));
check('zoom is limited at both ends (40 – 1500)', far <= 1500.5 && far > dDefault && near >= 39.5, `far ${far}, near ${near}`);
await page.mouse.move(cx, cy); await page.mouse.down(); await page.mouse.move(cx, cy + 600, { steps: 12 }); await page.mouse.up(); await settle(400);
const polarLow = await cam((_, e) => +(e.controls.getPolarAngle() * 180 / Math.PI).toFixed(1));
await page.mouse.move(cx, cy); await page.mouse.down(); await page.mouse.move(cx, cy - 900, { steps: 12 }); await page.mouse.up(); await settle(400);
const polarHigh = await cam((_, e) => +(e.controls.getPolarAngle() * 180 / Math.PI).toFixed(1));
check('orbit cannot go under the bench or flip over the top', polarLow >= 1.9 && polarHigh <= 86.1, `polar range reached ${polarLow}° – ${polarHigh}°`);
await page.mouse.move(cx, cy); await page.mouse.down({ button: 'right' }); await page.mouse.move(cx + 3000, cy, { steps: 10 }); await page.mouse.up({ button: 'right' }); await settle(500);
const tgt = await cam((_, e) => ({ x: +e.controls.target.x.toFixed(0), z: +e.controls.target.z.toFixed(0) }));
check('panning cannot lose the model (target is clamped)', Math.abs(tgt.x) < 400 && Math.abs(tgt.z) < 400, JSON.stringify(tgt));
await page.locator('[data-testid="pin3d-reset"]').click(); await settle(1200);
const dReset = await cam((_, e) => +e.camera.position.distanceTo(e.controls.target).toFixed(1));
check('Reset View returns to the framed overview (the same distance as the first view)', Math.abs(dReset - dDefault) < 1, `distance ${dReset}, first view ${dDefault}`);
// D3: the BENCH plates were replaced by the breadboard workspace (layoutWorkspace): a controller zone, a motor-power zone and one breadboard per board in the model.
const ws = await eng((_, e) => ({ zones: e.layout.zones.map((z) => z.key), boards: Object.keys(e.layout.boards).length, modelBoards: e.model.boards.length, seated: [...e.parts.values()].filter((p) => p.seated).length, placements: Object.keys(e.model.placements).length, seatErr: Math.max(0, ...[...e.parts.values()].filter((p) => p.seated).map((p) => p.seatErr)) }));
check('the workspace has the controller zone, the motor-power zone and one breadboard per model board', ws.zones[0] === 'controller' && ws.zones.includes('motor_power') && ws.boards === ws.modelBoards && ws.boards >= 1, JSON.stringify(ws));
check('every breadboard module is seated with its header pins in its placement holes', ws.seated === ws.placements && ws.seatErr < 1e-3, `${ws.seated}/${ws.placements} seated, max error ${ws.seatErr} mm`);
const cableClear = await eng((_, e) => { let worst = Infinity; const pts = []; e.cables.forEach((c) => { const pos = c.mesh.geometry.attributes.position; for (let i = 0; i < pos.count; i += 7) { const x = pos.getX(i), z = pos.getZ(i); if (Math.hypot(x - c.a.x, z - c.a.z) > 20 && Math.hypot(x - c.b.x, z - c.b.z) > 20) pts.push([x, pos.getY(i), z]); } }); let inside = 0; pts.forEach(([x, y, z]) => Object.values(e.layout.boards).forEach((r) => { if (Math.abs(x - r.cx) < r.w / 2 && Math.abs(z - r.cz) < r.d / 2) { inside += 1; worst = Math.min(worst, y); } })); return { cables: e.cables.size, samplesOverBoards: inside, lowestOverBoard: worst === Infinity ? null : +worst.toFixed(1) }; });
check('motor-power cables never touch a breadboard (away from its terminal — the INA219 screw terminal sits on a board — a cable over a board is at least 15 mm above it)', cableClear.lowestOverBoard == null || cableClear.lowestOverBoard > -1.6 + 8.5 + 15, JSON.stringify(cableClear));
await page.locator('[data-testid="pin3d-labels"]').check(); await settle(600);
const nLabels = await page.locator('.pin3d-label:visible').count();
check('"Pin labels" shows labels without piling them up', nLabels >= 8, `${nLabels} visible labels`);
await page.locator('[data-testid="pin3d-labels"]').uncheck();
await page.locator('[data-testid="pin3d-full"]').click(); await settle(500);
check('full screen toggles the workspace', await page.locator('.pin3d.is-full, .pin3d:fullscreen').count() > 0 || (await page.evaluate(() => !!document.fullscreenElement)), '');
await page.locator('[data-testid="pin3d-full"]').click(); await settle(500);

// ------------------------------------------------------------------------------------------------ theme
await page.getByRole('button', { name: 'Toggle theme' }).click(); await settle(900);
check('switching to the dark theme re-lights the scene', (await cam((_, e) => e.theme)) === 'dark', '');
await page.getByRole('button', { name: 'Toggle theme' }).click(); await settle(600);

// ------------------------------------------------------------------------------------------------ performance: continuous orbit
await page.locator('[data-testid="pin3d-reset"]').click(); await settle(1300);
const perfRun = await page.evaluate(async ([x, y]) => {
  const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d;
  const dts = []; let last = performance.now(); let n = 0; const t0 = last; let minRatio = e.renderer.getPixelRatio();
  await new Promise((resolve) => {
    const c = document.querySelector('[data-testid="pin3d-canvas"]');
    const ev = (type, dx) => c.dispatchEvent(new PointerEvent(type, { clientX: x + dx, clientY: y, pointerId: 1, button: 0, buttons: type === 'pointerup' ? 0 : 1, bubbles: true, pointerType: 'mouse', isPrimary: true }));
    ev('pointerdown', 0);
    const step = (now) => { dts.push(now - last); last = now; n++; minRatio = Math.min(minRatio, e.renderer.getPixelRatio()); ev('pointermove', Math.sin(n / 40) * 220); if (now - t0 < 4000) requestAnimationFrame(step); else { ev('pointerup', 0); resolve(); } };
    requestAnimationFrame(step);
  });
  dts.shift(); dts.sort((a, b) => a - b);
  const q = (p) => dts[Math.min(dts.length - 1, Math.floor(p * dts.length))];
  return { frames: dts.length, fpsMean: +(1000 / (dts.reduce((a, b) => a + b, 0) / dts.length)).toFixed(1), frameMsP50: +q(0.5).toFixed(2), frameMsP95: +q(0.95).toFixed(2), frameMsMax: +dts[dts.length - 1].toFixed(2), renderMsEma: e.perf().emaMs, pixelRatioAfterRelease: e.perf().pixelRatio, lowestPixelRatioDuringOrbit: minRatio, calls: e.perf().calls, triangles: e.perf().triangles, geometries: e.perf().geometries, textures: e.perf().textures };
}, [cx, cy]);
R.perf.orbit = perfRun; console.log('orbit', JSON.stringify(perfRun));
R.perf.devicePixelRatio = await page.evaluate(() => window.devicePixelRatio);
R.perf.heapMB = await page.evaluate(() => +(performance.memory.usedJSHeapSize / 1048576).toFixed(1));
// Orbit damping is per frame, so it takes longer at a low frame rate: wait (up to 10 s) for a half-second with no frames, then measure a 2 s window.
for (let i = 0; i < 20; i++) { const f0 = await eng((_, e) => e.perf().frames); await settle(500); if ((await eng((_, e) => e.perf().frames)) === f0) break; }
const idleRun = await page.evaluate(async () => {
  const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; const a = e.perf().frames;
  const why = []; const orig = e.invalidate; e.invalidate = function inv() { if (why.length < 3) why.push(new Error().stack.split('\n').slice(2, 5).map((s) => s.trim()).join(' < ')); return orig.call(this); };
  await new Promise((r) => setTimeout(r, 2000)); e.invalidate = orig;
  return { frames: e.perf().frames - a, moving: !!e.moving, tween: !!e.tween, why };
});
const idle = idleRun.frames;
R.perf.idleFramesIn2s = idle; R.perf.idleCause = idleRun;
check('an idle scene renders (almost) nothing: frames are drawn on demand', idle <= 3, `${idle} frames in 2 s while idle${idle > 3 ? ` ${JSON.stringify(idleRun)}` : ''}`);
const hidden = await page.evaluate(async () => { const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; Object.defineProperty(document, 'hidden', { configurable: true, get: () => true }); document.dispatchEvent(new Event('visibilitychange')); const a = e.perf().frames; e.invalidate(); await new Promise((r) => setTimeout(r, 500)); const d = e.perf().frames - a; Object.defineProperty(document, 'hidden', { configurable: true, get: () => false }); document.dispatchEvent(new Event('visibilitychange')); return d; });
check('nothing is drawn while the page is hidden', hidden === 0, `${hidden} frames while hidden`);

// ------------------------------------------------------------------------------------------------ remount leaks
const leak = [];
for (let i = 0; i < 6; i++) {
  await page.getByRole('tab', { name: 'Pin Table' }).click(); await settle(250);
  await page.getByRole('tab', { name: '3D Digital Twin' }).click(); await ready(); await settle(600);
  leak.push(await page.evaluate(() => { const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; const i = e.renderer.info; return { canvases: document.querySelectorAll('canvas').length, geometries: i.memory.geometries, textures: i.memory.textures, programs: i.programs?.length ?? 0, labels: document.querySelectorAll('.pin3d-label').length }; }));
}
R.perf.remount = leak;
const first = leak[0], lastL = leak[leak.length - 1];
check('six remounts leave one canvas and the same GPU object counts', leak.every((l) => l.canvases === 1) && lastL.geometries === first.geometries && lastL.textures === first.textures, JSON.stringify(lastL));
check('no "too many WebGL contexts" warning after the remounts', !logs.some((l) => /too many (active )?webgl/i.test(l)), '');

// ------------------------------------------------------------------------------------------------ context loss -> fallback
await eng((_, e) => { e.renderer.forceContextLoss(); }); await settle(1500);
const fbTxt = await page.locator('[data-testid="pin3d-fallback"]').count() ? await page.locator('[data-testid="pin3d-fallback"]').innerText() : '';
check('a lost WebGL context swaps in the wiring diagram and pin table with an explanation', /3D view unavailable/.test(fbTxt) && await page.locator('[data-testid="pin3d-fallback"] [data-testid="pin-diagram"]').count() === 1, fbTxt.replace(/\s+/g, ' ').slice(0, 110));

await page.locator('[data-testid="pin3d-retry"]').click(); await ready(); await settle(900);
const afterRetry = await page.evaluate(() => ({ canvases: document.querySelectorAll('canvas').length, frames: document.querySelector('[data-testid="pin3d-canvas"]')?.__pin3d?.perf().frames ?? 0 }));
check('"Retry 3D view" brings the renderer back after a lost context (one canvas, frames drawn)', afterRetry.canvases === 1 && afterRetry.frames > 0, JSON.stringify(afterRetry));

R.consoleIssues = logs;
check('no console errors or warnings during the whole run (shader precision notes excluded)', logs.length === 0, logs.slice(0, 3).join(' | '));
fs.writeFileSync(outFile, JSON.stringify(R, null, 2));
const bad = R.checks.filter((c) => !c.ok);
console.log(`\n${R.checks.length - bad.length}/${R.checks.length} checks passed; results in ${outFile}`);
await browser.close();
process.exit(bad.length ? 1 : 0);
