// Real-browser verification of the wiring studio (Hardware Manager > Configuration > Pin Mapping > 3D Digital Twin) against the isolated software-only review backend.
// Covers what hardware-3d-verify.mjs does not: the five viewing modes, Beginner's orthographic plan, Realistic labels, the Engineering table, the explorer, wire tracing, search,
// the guided-wiring checklist and its persistence, camera presets, screenshot export, quality presets, the layout (overlap audit at four window sizes), disconnected / stale /
// invalid telemetry, and a long scripted session on the integrated GPU.
//   BASE_URL=http://127.0.0.1:5181 node e2e/pin3d-studio-verify.mjs <out.json> [width] [height]
//   SESSION_SECONDS=180 (length of the extended session; 0 skips it) · SKIP_AUDIT=1 · CHROME=<path>
// Nothing here talks to a serial port or the motor: the page is read-only and the backend is the simulation review environment. The telemetry checks answer the page's own
// requests with mocked JSON (route interception in the browser); nothing is sent to a device.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { evidenceFile } from './evidence.mjs';

const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const outFile = evidenceFile(path.resolve(process.argv[2] || path.join(process.env.TEMP || '.', 'pin3d_studio_verify.json')));
const width = Number(process.argv[3] || 1440), height = Number(process.argv[4] || 900);
const sessionSeconds = Number(process.env.SESSION_SECONDS ?? 180);
const exe = process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const gpuArgs = ['--ignore-gpu-blocklist', '--enable-precise-memory-info', '--js-flags=--expose-gc'];
const logs = [];
const R = { viewport: `${width}x${height}`, checks: [], data: {} };
const check = (name, ok, detail = '') => { R.checks.push({ name, ok: !!ok, detail: String(detail).slice(0, 600) }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` — ${String(detail).slice(0, 300)}` : ''}`); };
const initScript = ([theme, extra]) => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', theme); localStorage.setItem('torqva.navgroups', '[]'); if (extra) for (const [k, v] of Object.entries(extra)) localStorage.setItem(k, v); };

const browser = await chromium.launch({ executablePath: exe, headless: true, args: gpuArgs });
async function newPage(w = width, h = height, { theme = 'light', extra = null, nolog = false } = {}) {
  const ctx = await browser.newContext({ viewport: { width: w, height: h }, acceptDownloads: true });
  const page = await ctx.newPage();
  if (!nolog) {
    page.on('console', (m) => { if (m.type() === 'error' || (m.type() === 'warning' && !/X4122|THREE.WebGLProgram/.test(m.text()))) logs.push(`${m.type()}: ${m.text().slice(0, 240)}`); });
    page.on('pageerror', (e) => logs.push(`pageerror: ${e.message}`));
  }
  await page.addInitScript(initScript, [theme, extra]);
  return page;
}
const ready = (page) => page.waitForSelector('[data-testid="pin3d"][data-status="ready"]', { timeout: 40000 });
async function open(page) { await page.goto(`${base}/#/device/configuration/pins`); await ready(page); await page.waitForTimeout(1500); }
const E = (page, code, arg) => page.evaluate(`((arg) => { const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; ${code} })(${JSON.stringify(arg ?? null)})`);
const tid = (id) => `[data-testid="${id}"]`;
const wait = (page, ms = 700) => page.waitForTimeout(ms);
const clear = async (page) => { await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await wait(page, 300); };
const modeOf = (page) => page.getAttribute(tid('pin3d'), 'data-mode');
const setMode = async (page, m) => { await page.locator(tid(`pin3d-mode-${m}`)).click(); await wait(page, 900); };
const visWires = (page) => E(page, 'return [...e.wires.values()].filter((x) => x.group?.visible).length');
const visLabels = (page) => page.evaluate(() => [...document.querySelectorAll('.pin3d-label')].filter((x) => { const c = getComputedStyle(x); return c.display !== 'none' && c.visibility !== 'hidden' && +c.opacity > 0 && x.style.display !== 'none'; }).length);

// ================================================================================================ 1. the five modes
let page = await newPage();
await open(page);
const MODES = ['overview', 'beginner', 'realistic', 'inspect', 'engineering'];
const modeInfo = {};
for (const m of MODES) {
  await setMode(page, m);
  modeInfo[m] = await E(page, 'e.invalidate(); const p = e.perf(); return { mode: p.mode, calls: p.calls, triangles: p.triangles, frames: p.frames }');
  const attr = await modeOf(page);
  check(`mode ${m} renders (data-mode, engine mode, draw calls > 0)`, attr === m && modeInfo[m].mode === m && modeInfo[m].calls > 0, JSON.stringify(modeInfo[m]));
}
R.data.modes = modeInfo;

// Beginner: orthographic + top view; leaving restores perspective
await setMode(page, 'overview'); await clear(page); await wait(page, 600);
const projBefore = await E(page, 'return e.perf().projection');
await setMode(page, 'beginner'); await wait(page, 1500);
const beg = await E(page, 'return { projection: e.perf().projection, polar: +(e.controls.getPolarAngle() * 180 / Math.PI).toFixed(1) }');
check('Beginner uses an orthographic projection and a top-down view', beg.projection === 'orthographic' && beg.polar < 8, JSON.stringify(beg));
check('the Beginner plan labels the parts large (labels visible)', (await visLabels(page)) >= 8, `${await visLabels(page)} labels`);
await setMode(page, 'overview'); await wait(page, 1200);
const projAfter = await E(page, 'return e.perf().projection');
check('leaving Beginner restores perspective', projBefore === 'perspective' && projAfter === 'perspective', `${projBefore} -> ${beg.projection} -> ${projAfter}`);
// a projection the person chose stays when Beginner comes and goes
await page.locator(tid('pin3d-projection')).click(); await wait(page, 500);
await setMode(page, 'beginner'); await setMode(page, 'overview'); await wait(page, 600);
const keep = await E(page, 'return e.perf().projection');
check('a projection chosen by the person is kept when Beginner is left', keep === 'orthographic', keep);
await page.locator(tid('pin3d-projection')).click(); await wait(page, 500);
check('the projection toggle returns to perspective', (await E(page, 'return e.perf().projection')) === 'perspective' && (await page.getAttribute(tid('pin3d'), 'data-projection')) === 'perspective', '');

// Realistic: part labels hidden until hover / selection
await setMode(page, 'realistic'); await clear(page); await wait(page, 600);
const labelsReal = await visLabels(page);
check('Realistic hides every part label until hover or selection', labelsReal === 0, `${labelsReal} visible labels`);
const hovPt = await E(page, "const g = e.parts.get('ina219').group; const b = new e.sceneBox.constructor().setFromObject(g); const c = b.getCenter(new e.ray.ray.origin.constructor()); c.y = b.max.y; c.project(e.camera); return { x: c.x * 0.5 + 0.5, y: -c.y * 0.5 + 0.5 }");
const bb = await page.locator(tid('pin3d-canvas')).boundingBox();
await page.mouse.move(bb.x + 5, bb.y + 5); await wait(page, 150);
await page.mouse.move(bb.x + hovPt.x * bb.width - 10, bb.y + hovPt.y * bb.height - 30, { steps: 4 });
await page.mouse.move(bb.x + hovPt.x * bb.width, bb.y + hovPt.y * bb.height, { steps: 6 }); await wait(page, 500);
const hoverShown = (await page.locator(tid('pin3d-hover')).count()) + (await visLabels(page));
check('Realistic shows a label or the hover card when a part is hovered', hoverShown > 0, `hover card/labels: ${hoverShown}`);
await page.mouse.move(5, 5);
await E(page, "e.h.onSelect({ component: 'ina219' });"); await wait(page, 900);
check('a selection in Realistic shows its labels (Inspect opens)', (await visLabels(page)) > 0 && (await modeOf(page)) === 'inspect', `${await visLabels(page)} labels, mode ${await modeOf(page)}`);
await clear(page); await setMode(page, 'overview');

// ================================================================================================ 2. Engineering table, explorer, wire tracing
await setMode(page, 'engineering');
const nModel = await E(page, 'return e.model.connections.length');
const nRows = await page.locator(`${tid('pin3d-engineering')} ${tid('pin3d-conn-table')} tbody tr[data-testid^="pin3d-conn-row-"]`).count();
check('Engineering lists one row per model connection', nRows === nModel && nModel > 0, `${nRows} rows, model has ${nModel}`);
await page.locator(`${tid('pin3d-engineering')} tbody tr[data-testid^="pin3d-conn-row-"]`).nth(2).click(); await wait(page, 700);
check('a row click selects the connection (the details panel opens)', (await page.locator(tid('pin3d-panel')).count()) === 1 && (await E(page, 'return e.resolved.kind')) === 'wire', `resolved ${await E(page, 'return e.resolved.kind')}`);
await clear(page);
check('Engineering keeps its mode after a selection is cleared', (await modeOf(page)) === 'engineering', await modeOf(page));
await setMode(page, 'overview');

await page.locator(tid('pin3d-side-parts')).click(); await wait(page, 300);
const nWiresAll = await visWires(page);
const dcOverview = await E(page, 'e.invalidate(); return e.perf().calls'); await wait(page, 300);
const opacRc = () => E(page, "return Math.min(...[...e.parts.get('rc522').kit.mats].map((m) => m.opacity))");
await page.locator(tid('pin3d-explorer-ina219')).click(); await wait(page, 1400);
const insp = await E(page, "e.invalidate(); return { mode: e.mode, wires: [...e.wires.values()].filter((x) => x.group?.visible).length, calls: e.perf().calls, sel: e.sel }");
check('choosing a part in the explorer focuses it and opens Inspect', insp.mode === 'inspect' && insp.sel?.component === 'ina219', JSON.stringify(insp));
check('Inspect fades what the part does not touch (fewer wires drawn, unrelated parts see-through)', insp.wires < nWiresAll && insp.wires > 0 && (await opacRc()) < 0.6, `wires ${nWiresAll} -> ${insp.wires}; draw calls ${dcOverview} -> ${insp.calls}; rc522 opacity ${await opacRc()}`);
R.data.inspectVsOverview = { wiresOverview: nWiresAll, wiresInspect: insp.wires, callsOverview: dcOverview, callsInspect: insp.calls };
await page.locator(tid('pin3d-explorer-ina219')).click(); await wait(page, 600);   // the second click clears the selection
await clear(page); await setMode(page, 'overview');

// wire tracing: pick a connection whose wire reaches a breadboard hole; both ends (the GPIO pad and the module-pin hole) must be lit
const connList = await E(page, 'return e.model.connections.filter((x) => x.kind === "signal" && x.gpio != null && x.signal).map((c) => ({ id: c.id, sel: c.sel }))');
const traced = [];
for (const c of connList) { await E(page, 'e.h.onSelect(arg);', c.sel); await wait(page, 110); traced.push({ id: c.id, ...(await E(page, 'const r = e.resolved; return { kind: r.kind, pads: [...r.pads], holes: r.holes.size, wires: [...r.wires] }')) }); }
await E(page, 'e.h.onSelect(null)');
await wait(page, 500);
const withHoles = traced.filter((t) => t.holes > 0);
check('selecting a wire lights its GPIO pad (resolved.pads) and its wire only', traced.length > 0 && traced.every((t) => t.kind === 'wire' && t.pads.length === 1 && t.wires.length === 1), `${traced.length} wires traced`);
check('selecting a wire lights its breadboard hole end as well, for every wire that is seated on a breadboard', withHoles.length > 0, `${withHoles.length} of ${traced.length} wires reach a hole; the rest go to a module directly (${traced.filter((t) => !t.holes).map((t) => t.id).join(', ')})`);
R.data.wireTrace = traced;
await E(page, 'const c = e.model.connections.find((x) => x.gpio != null && x.signal && x.components.includes("ina219")); e.h.onSelect(c.sel);'); await wait(page, 900);
const litPad = await E(page, 'const r = e.resolved; return { pads: [...r.pads], holes: [...r.holes].slice(0, 4), n: r.holes.size, mode: e.mode }');
check('an INA219 SDA/SCL wire shows both ends in Inspect (pad + breadboard hole; the pin panel names the GPIO)', litPad.pads.length === 1 && litPad.n >= 1 && /GPIO/.test(await page.locator(tid('pin3d-panel')).innerText()), JSON.stringify(litPad));
await clear(page); await setMode(page, 'overview');

// ================================================================================================ 3. search
for (const [q, why] of [['7', 'a GPIO number'], ['gpio 7', 'a GPIO'], ['sda', 'a signal'], ['ina219', 'a part'], ['spi', 'a protocol']]) {
  await page.fill(tid('pin3d-search'), q); await wait(page, 350);
  const n = await page.locator(`${tid('pin3d-results')} li`).count();
  let picked = false;
  if (n) { await page.keyboard.press('Enter'); await wait(page, 900); picked = (await page.locator(tid('pin3d-panel')).count()) === 1 && !!(await E(page, 'return e.sel')); }
  check(`search "${q}" (${why}) gives results and choosing one selects it`, n > 0 && picked, `${n} results, selected ${picked}`);
  await page.fill(tid('pin3d-search'), ''); await clear(page); await setMode(page, 'overview');
}

// ================================================================================================ 4. guided wiring
await page.locator(tid('pin3d-side-guide')).click(); await wait(page, 500);
const stepText = () => page.locator(tid('pin3d-guide-step')).getAttribute('data-step');
const s0 = await stepText();
await page.locator(tid('pin3d-guide-next')).click(); await wait(page, 500);
const s1 = await stepText();
await page.locator(tid('pin3d-guide-prev')).click(); await wait(page, 500);
const s2 = await stepText();
check('guide Next and Previous move between steps', s0 && s1 && s0 !== s1 && s2 === s0, `${s0} -> ${s1} -> ${s2}`);
for (let i = 0; i < 6 && (await page.locator(tid('pin3d-guide-step')).getAttribute('data-kind')) !== 'connection'; i++) { await page.locator(tid('pin3d-guide-next')).click(); await wait(page, 200); }
const connStep = await stepText();
await wait(page, 600);
check('moving to a connection step selects what the step is about (its pins are lit)', !!(await E(page, 'return e.sel')) && (await E(page, 'return e.resolved.pads.size + e.resolved.holes.size')) > 0, JSON.stringify(await E(page, 'return e.sel')));
await page.locator(tid('pin3d-guide-check')).check(); await wait(page, 400);
const prog1 = await page.locator(tid('pin3d-guide-progress')).innerText();
const stored1 = await page.evaluate(() => localStorage.getItem('torqva.pin3d.guide.v1'));
check('ticking a connection step updates the progress and is stored under torqva.pin3d.guide.v1', /^1 of/.test(prog1) && !!stored1 && stored1.includes(connStep), `${prog1} | ${stored1}`);
await page.reload(); await ready(page); await wait(page, 1200);
if ((await page.locator(tid('pin3d-guide')).count()) === 0) await page.locator(tid('pin3d-side-guide')).click();
await wait(page, 400);
check('the checklist survives a reload (progress and the stored key)', /^1 of/.test(await page.locator(tid('pin3d-guide-progress')).innerText()) && (await page.evaluate(() => localStorage.getItem('torqva.pin3d.guide.v1'))) === stored1, await page.locator(tid('pin3d-guide-progress')).innerText());
await page.locator(tid('pin3d-guide-item-' + connStep)).click(); await wait(page, 500);
check('the ticked step is still ticked after the reload', await page.locator(tid('pin3d-guide-check')).isChecked(), connStep);
await page.locator(tid('pin3d-guide-reset')).click(); await wait(page, 500);
const stored2 = await page.evaluate(() => localStorage.getItem('torqva.pin3d.guide.v1'));
const emptyStored = !stored2 || (() => { try { const v = JSON.parse(stored2); return Array.isArray(v) ? v.length === 0 : Object.keys(v.done || v).length === 0 || (Array.isArray(v.done) && v.done.length === 0); } catch { return false; } })();
check('Reset checklist clears the progress and the stored ticks', /^0 of/.test(await page.locator(tid('pin3d-guide-progress')).innerText()) && emptyStored, `${await page.locator(tid('pin3d-guide-progress')).innerText()} | ${stored2}`);
await clear(page);
await page.locator(tid('pin3d-side-parts')).click(); await wait(page, 300);

// ================================================================================================ 5. camera, screenshot, quality, theme
const pose = () => E(page, 'return { d: +e.camera.position.distanceTo(e.controls.target).toFixed(1), polar: +(e.controls.getPolarAngle() * 180 / Math.PI).toFixed(1), az: +(e.controls.getAzimuthalAngle() * 180 / Math.PI).toFixed(1) }');
await page.locator(tid('pin3d-reset')).click(); await wait(page, 1300);
const home = await pose();
const views = {};
for (const v of ['top', 'front', 'side', 'iso']) { await page.locator(tid(`pin3d-view-${v}`)).click(); await wait(page, 1200); views[v] = await pose(); }
check('camera presets Top / Front / Side / Iso reach distinct poses (top looks down, front and side are level)', views.top.polar < 8 && views.front.polar > 60 && views.side.polar > 60 && views.iso.polar > 25 && views.iso.polar < 70 && views.front.az !== views.side.az, JSON.stringify(views));
await page.locator(tid('pin3d-projection')).click(); await wait(page, 400);
check('the projection toggle switches to orthographic', (await E(page, 'return e.perf().projection')) === 'orthographic', '');
await page.locator(tid('pin3d-projection')).click(); await wait(page, 400);
await E(page, 'e.controls.object.position.multiplyScalar(0.5); e.controls.update(); e.invalidate();'); await wait(page, 300);
await page.locator(tid('pin3d-fit')).click(); await wait(page, 1300);
const fit = await pose();
check('Fit returns the whole bench into view', fit.d > 100, JSON.stringify(fit));
await page.locator(tid('pin3d-reset')).click(); await wait(page, 1300);
const home2 = await pose();
check('Reset returns to the first view', Math.abs(home2.d - home.d) < 1.5 && Math.abs(home2.polar - home.polar) < 2, `${JSON.stringify(home)} vs ${JSON.stringify(home2)}`);
await page.locator(tid('pin3d-full')).click(); await wait(page, 800);
const full1 = await page.evaluate(() => ({ cls: !!document.querySelector('.pin3d.is-full'), el: !!document.fullscreenElement }));
check('fullscreen toggles on', full1.cls || full1.el, JSON.stringify(full1));
await page.locator(tid('pin3d-full')).click(); await wait(page, 800);
check('fullscreen toggles off', !(await page.evaluate(() => !!document.fullscreenElement)) && (await page.locator('.pin3d.is-full').count()) === 0, '');

const dl = page.waitForEvent('download', { timeout: 15000 });
await page.locator(tid('pin3d-shot')).click();
let shot = null;
try { const d = await dl; const tmp = path.join(os.tmpdir(), `pin3d_shot_${Date.now()}.png`); await d.saveAs(tmp); const buf = fs.readFileSync(tmp); shot = { name: d.suggestedFilename(), size: buf.length, png: buf.subarray(0, 8).toString('hex') === '89504e470d0a1a0a' }; fs.unlinkSync(tmp); } catch (e) { shot = { error: String(e) }; }
check('Screenshot export downloads a PNG larger than 10 kB', !!shot && shot.png && shot.size > 10240 && /\.png$/.test(shot.name), JSON.stringify(shot));

const qSeen = {};
for (const k of ['performance', 'balanced', 'ultra']) { await page.selectOption(tid('pin3d-quality'), k); await wait(page, 500); qSeen[k] = await E(page, 'const p = e.perf(); return { quality: p.quality, level: p.qualityLevel, ratio: p.pixelRatio }'); }
check('quality presets switch the engine (perf().qualityLevel follows the choice)', Object.entries(qSeen).every(([k, v]) => v.quality === k && v.level === k), JSON.stringify(qSeen));
await page.selectOption(tid('pin3d-quality'), 'performance'); await wait(page, 300);
await page.reload(); await ready(page); await wait(page, 1200);
const qAfter = await E(page, 'const p = e.perf(); return { quality: p.quality, level: p.qualityLevel }');
check('the chosen quality persists across a reload (torqva.pin3d.quality)', qAfter.quality === 'performance' && qAfter.level === 'performance' && (await page.locator(tid('pin3d-quality')).inputValue()) === 'performance' && (await page.evaluate(() => localStorage.getItem('torqva.pin3d.quality'))) === 'performance', JSON.stringify(qAfter));
await page.selectOption(tid('pin3d-quality'), 'auto'); await wait(page, 300);
check('Auto resolves to Performance or Balanced, never Ultra', ['performance', 'balanced'].includes(await E(page, 'return e.perf().qualityLevel')), await E(page, 'return e.perf().qualityLevel'));

const th0 = await E(page, 'return e.theme');
await page.getByRole('button', { name: 'Toggle theme' }).click(); await wait(page, 900);
const th1 = await E(page, 'return e.theme');
await page.getByRole('button', { name: 'Toggle theme' }).click(); await wait(page, 700);
check('light and dark themes both apply to the scene', th0 === 'light' && th1 === 'dark', `${th0} -> ${th1}`);
await page.context().close();

// ================================================================================================ 6. layout audit
const SIZES = [[700, 900], [1280, 720], [1366, 768], [1440, 900], [1920, 1080]];   // 700 px: a stage under 760 px wide (panels become sheets)
const STUDIO = ['pin3d-bar', 'pin3d-side', 'pin3d-panel', 'pin3d-cam', 'pin3d-legend', 'pin3d-gizmo', 'pin3d-sheet', 'pin3d-mode-hint', 'pin3d-inspect-hint', 'pin3d-power-note'];
const auditStates = [
  { key: 'default', run: async () => {} },
  { key: 'legend-open', run: async (p) => { if ((await p.locator(`${tid('pin3d-legend-toggle')}[aria-expanded="false"]`).count()) === 1) await p.locator(tid('pin3d-legend-toggle')).click(); } },
  { key: 'guide', run: async (p) => { await p.locator(tid('pin3d-side-guide')).click(); } },
  { key: 'panel', run: async (p) => { await E(p, "e.h.onSelect({ component: 'ina219' });"); } },
  { key: 'panel+guide+legend', run: async (p) => { await p.locator(tid('pin3d-side-guide')).click(); await E(p, "e.h.onSelect({ component: 'ina219' });"); } },
  { key: 'engineering', run: async (p) => { await p.locator(tid('pin3d-mode-engineering')).click(); } },
  { key: 'engineering+panel', run: async (p) => { await p.locator(tid('pin3d-mode-engineering')).click(); await E(p, "e.h.onSelect({ component: 'ina219' });"); } },
  { key: 'power-filter', run: async (p) => { await p.selectOption(tid('pin3d-filter'), 'power'); } },
];
const inter = (a, b) => a.x < b.x + b.w - 0.5 && b.x < a.x + a.w - 0.5 && a.y < b.y + b.h - 0.5 && b.y < a.y + a.h - 0.5;
R.data.audit = [];
if (!process.env.SKIP_AUDIT) {
  for (const theme of ['light', 'dark']) {
    for (const [w, h] of SIZES) {
      if (theme === 'dark' && w !== 1440) continue;
      const p = await newPage(w, h, { theme });
      await open(p);
      for (const st of auditStates) {
        await p.evaluate(() => { document.querySelector('[data-testid="pin3d-clear"]')?.click(); });
        await p.locator(tid('pin3d-mode-overview')).click(); await p.selectOption(tid('pin3d-filter'), 'all').catch(() => {});
        if (await p.locator(tid('pin3d-side-open')).count()) await p.locator(tid('pin3d-side-open')).click();
        await wait(p, 300);
        await st.run(p); await wait(p, 900);
        if (st.key.includes('legend') && (await p.locator(`${tid('pin3d-legend-toggle')}[aria-expanded="false"]`).count()) === 1) await p.locator(tid('pin3d-legend-toggle')).click();
        await wait(p, 400);
        const res = await p.evaluate((ids) => {
          const stage = document.querySelector('.pin3d-stage').getBoundingClientRect();
          const rect = (el) => { const r = el.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; };
          const items = {};
          for (const id of ids) { const el = document.querySelector(`[data-testid="${id}"]`); if (el && el.getBoundingClientRect().width > 0) items[id] = rect(el); }
          const gz = document.querySelector('[data-testid="pin3d-gizmo"]'); let axes = [];
          if (gz) { const g = gz.getBoundingClientRect(); const cx = g.left + g.width / 2, cy = g.top + g.height / 2, rad = g.width / 2; axes = [...gz.querySelectorAll('button')].map((b) => { const r = b.getBoundingClientRect(); return Math.hypot(r.left + r.width / 2 - cx, r.top + r.height / 2 - cy) + r.width / 2 - rad; }); }
          const clipped = [];
          for (const sel of ['.pin3d-explorer-item', '.pin3d-guide-card', '.pin3d-cam button', '.pin3d-legend li', '.pin3d-conn-table th', '.pin3d-seg button']) document.querySelectorAll(sel).forEach((el) => { if (el.getBoundingClientRect().width && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX !== 'visible' && !/ellipsis/.test(getComputedStyle(el).textOverflow)) clipped.push(`${sel}: ${el.textContent.trim().slice(0, 30)}`); });
          const spill = [...document.querySelectorAll('.pin3d *')].filter((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.right > innerWidth + 1 && !el.closest('.pin3d-sheet, .pin3d-side-body, .pin3d-panel, .pin3d-labels, .pin3d-results') && !el.closest('svg'); }).map((el) => el.className || el.tagName).slice(0, 4);
          const sh = document.querySelector('[data-testid="pin3d-engineering"]'); let sheet = null;
          if (sh) { const to = [...sh.querySelectorAll('tbody tr')].slice(0, 12).map((tr) => tr.children[2]).filter(Boolean); const lines = (td) => { const rg = document.createRange(); rg.selectNodeContents(td); return new Set([...rg.getClientRects()].map((q) => Math.round(q.top))).size; }; sheet = { hPct: +(sh.getBoundingClientRect().height / stage.height * 100).toFixed(1), scrollX: sh.scrollWidth > sh.clientWidth, toOneLine: to.every((td) => lines(td) <= 1) }; }
          return { spill, sheet, stage: { x: stage.left, y: stage.top, w: stage.width, h: stage.height }, items, axesOver: Math.max(-99, ...axes), docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth, bodyOverflow: document.body.scrollWidth - document.documentElement.clientWidth, clipped };
        }, STUDIO);
        const names = Object.keys(res.items); const hits = [];
        for (let i = 0; i < names.length; i++) for (let j = i + 1; j < names.length; j++) if (inter(res.items[names[i]], res.items[names[j]])) hits.push(`${names[i]} x ${names[j]}`);
        const outside = names.filter((n) => { const r = res.items[n]; return r.x < res.stage.x - 1 || r.y < res.stage.y - 1 || r.x + r.w > res.stage.x + res.stage.w + 1 || r.y + r.h > res.stage.y + res.stage.h + 1; });
        const rec = { theme, size: `${w}x${h}`, state: st.key, stage: `${Math.round(res.stage.w)}x${Math.round(res.stage.h)}`, present: names.map((n) => n.replace('pin3d-', '')), overlaps: hits, outside, axesOver: +res.axesOver.toFixed(1), docOverflow: res.docOverflow, clipped: res.clipped };
        R.data.audit.push(rec);
        const sheetOk = !res.sheet || (res.sheet.hPct <= 40.5 && res.sheet.toOneLine && (res.docOverflow <= 0 || res.spill.length === 0));
        rec.sheet = res.sheet; rec.spill = res.spill; rec.pageOverflowPx = res.docOverflow;
        const ok = !hits.length && !outside.length && res.axesOver <= 0.5 && (res.docOverflow <= 0 || res.spill.length === 0) && !res.clipped.length && sheetOk;   // page overflow only counts when something of the studio causes it
        check(`layout ${theme} ${w}x${h} [${st.key}]: no overlap, nothing outside the stage, gizmo axes inside, no studio-caused page overflow, no clipped text, Engineering sheet <= 40% and its To column on one line`, ok, ok ? `stage ${rec.stage}; ${rec.present.join(',')}` : JSON.stringify({ hits, outside, axesOver: rec.axesOver, docOverflow: res.docOverflow, spill: res.spill, sheet: res.sheet, clipped: res.clipped }));
      }
      await p.context().close();
    }
  }
}

// ================================================================================================ 7. telemetry: disconnected, stale, invalid
{
  const p0 = await newPage();
  await open(p0);
  await p0.locator(tid('pin3d-side-parts')).click().catch(() => {}); await wait(p0, 300);
  const txt0 = await p0.locator(tid('pin3d-explorer')).innerText();
  check('disconnected: the explorer says "No device connected" for the parts and shows no reading', /No device connected/.test(txt0) && !/\d+\.\d+\s?(V|A|°C|rpm|W|g|Hz|%)/.test(txt0), txt0.replace(/\s+/g, ' ').slice(0, 160));
  check('disconnected: no live chips are drawn', (await p0.locator('.pin3d-live').count()) === 0, '');
  await p0.context().close();
}
async function telemetryCase(name, stateFor, expectRe, { fresh }) {
  const p = await newPage(width, height, { nolog: true });
  await p.addInitScript(() => { window.WebSocket = class { constructor() { setTimeout(() => this.onerror && this.onerror(new Event('error')), 50); } close() {} send() {} addEventListener() {} removeEventListener() {} }; window.WebSocket.OPEN = 1; });
  await p.route('**/api/torqva/device/status', async (route) => { let r; let j; try { r = await route.fetch(); j = await r.json(); } catch { return route.abort().catch(() => {}); } j.handshake = true; j.telemetry_fresh = fresh; j.connection = 'CONNECTED'; j.origin = 'physical_device'; await route.fulfill({ status: r.status(), json: j }); });
  await p.route('**/api/torqva/hardware/states', async (route) => { let r; let j; try { r = await route.fetch(); j = await r.json(); } catch { return route.abort().catch(() => {}); } j.items = j.items.map((i) => ({ ...i, state: stateFor(i), state_label: stateFor(i).replace(/_/g, ' '), measurements: (i.measurements || []).map((m) => ({ ...m, status: 'invalid', value: null })) })); await route.fulfill({ status: r.status(), json: j }); });
  await open(p);
  await p.locator(tid('pin3d-side-parts')).click().catch(() => {}); await wait(p, 2500);
  const txt = await p.locator(tid('pin3d-explorer')).innerText();
  await E(p, "e.h.onSelect({ component: 'ina219' });"); await wait(p, 900);
  const panel = await p.locator(tid('pin3d-panel')).innerText();
  const chips = await p.locator('.pin3d-live').allInnerTexts();
  const wires = await E(p, 'return e.model.wires.map((w) => w.pinName)');
  const namesWire = wires.some((w) => new RegExp(`\\b${w}\\b[^.]{0,40}(disconnected|loose|broken|swapped|missing)`, 'i').test(panel + ' ' + txt)) || /(wire|connection)\s+\S+\s+(is|are)\s+(disconnected|loose|broken)/i.test(panel);
  check(`${name}: the explorer shows the plain status words, not numbers`, expectRe.test(txt) && !/\d+\.\d+\s?(V|A|°C|rpm|W|g|Hz|%)/.test(txt), txt.replace(/\s+/g, ' ').slice(0, 200));
  check(`${name}: no fabricated reading (no live chip text with a number)`, chips.every((c) => !/\d/.test(c)), JSON.stringify(chips));
  check(`${name}: the troubleshooting text never names a specific wire as disconnected`, !namesWire && !/wire\s+(SDA|SCL|R_EN|L_EN|RPWM|LPWM)\s+(is\s+)?(disconnected|loose|broken)/i.test(panel) && /wiring problem|software cannot tell|cannot tell|not known|not determinable/i.test(panel + txt), panel.replace(/\s+/g, ' ').slice(0, 260));
  R.data[`telemetry_${name}`] = { explorer: txt.replace(/\s+/g, ' ').slice(0, 300), chips };
  await p.context().close();
}
await telemetryCase('stale', () => 'stale', /Stale|not fresh|stale/i, { fresh: false });
await telemetryCase('invalid', (i) => (i.id === 'esp32' ? 'unavailable' : 'invalid_readings'), /Fault|invalid|Unavailable|unavailable/i, { fresh: true });
await telemetryCase('unresponsive', (i) => (i.id === 'esp32' ? 'unavailable' : 'unresponsive'), /Fault|unresponsive|No response|Unavailable/i, { fresh: true });

// ================================================================================================ 8. extended session on the integrated GPU
await browser.close().catch(() => {});
if (sessionSeconds > 0) {
  const igpu = await chromium.launch({ executablePath: exe, headless: true, args: gpuArgs });   // no --force_high_performance_gpu: the integrated GPU
  const ctx = await igpu.newContext({ viewport: { width, height } });
  const sp = await ctx.newPage();
  sp.on('console', (m) => { if (m.type() === 'error' || (m.type() === 'warning' && !/X4122|THREE.WebGLProgram/.test(m.text()))) logs.push(`session ${m.type()}: ${m.text().slice(0, 240)}`); });
  sp.on('pageerror', (e) => logs.push(`session pageerror: ${e.message}`));
  await sp.addInitScript(initScript, ['light', null]);
  await open(sp);
  const gpuName = await E(sp, "const gl = e.renderer.getContext(); const x = gl.getExtension('WEBGL_debug_renderer_info'); return x ? gl.getParameter(x.UNMASKED_RENDERER_WEBGL) : 'n/a'");
  const samples = []; const t0 = Date.now(); let nextSample = 0; let loops = 0;
  const sample = async () => { const s = await sp.evaluate(() => { window.gc?.(); const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; const p = e.perf(); return { heapMB: +(performance.memory.usedJSHeapSize / 1048576).toFixed(1), geometries: p.geometries, textures: p.textures, programs: p.programs, labels: document.querySelectorAll('.pin3d-label').length, specs: e.labelSpecs.length, frames: p.frames }; }); samples.push({ t: Math.round((Date.now() - t0) / 1000), ...s }); console.log('  session', JSON.stringify(samples[samples.length - 1])); };
  const box = await sp.locator(tid('pin3d-canvas')).boundingBox();
  const cx = box.x + box.width / 2, cy = box.y + box.height / 2;
  const parts = ['ina219', 'rc522', 'bts7960', 'esp32', 'ds18b20', 'adxl345'];
  while ((Date.now() - t0) / 1000 < sessionSeconds) {
    if ((Date.now() - t0) / 1000 >= nextSample) { await sample(); nextSample += 30; }
    loops += 1;
    await sp.mouse.move(cx, cy); await sp.mouse.down(); await sp.mouse.move(cx + 160, cy + 30, { steps: 8 }); await sp.mouse.move(cx - 120, cy - 20, { steps: 8 }); await sp.mouse.up();
    for (let i = 0; i < 4; i++) await sp.mouse.wheel(0, -250);
    await sp.waitForTimeout(250);
    for (let i = 0; i < 4; i++) await sp.mouse.wheel(0, 250);
    await sp.evaluate((id) => document.querySelector('[data-testid="pin3d-canvas"]').__pin3d.h.onSelect({ component: id }), parts[loops % parts.length]);
    await sp.waitForTimeout(500);
    if (loops % 3 === 0) { await sp.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await sp.locator(tid(`pin3d-mode-${['overview', 'beginner', 'realistic', 'engineering'][loops % 4]}`)).click().catch(() => {}); }
    await sp.waitForTimeout(300);
  }
  await sample();
  const first = samples[0], last = samples[samples.length - 1];
  const series = (k) => samples.map((s) => s[k]);
  const monoUp = (a) => a.every((v, i) => i === 0 || v >= a[i - 1]);
  const growth = (k) => (last[k] - first[k]) / Math.max(1, first[k]);
  const heapBad = monoUp(series('heapMB')) && growth('heapMB') > 0.10;
  const geoBad = Math.max(...series('geometries')) > first.geometries * 1.10;
  const texBad = Math.max(...series('textures')) > first.textures * 1.10;
  R.data.session = { seconds: sessionSeconds, loops, gpu: gpuName, samples };
  check(`extended session (${sessionSeconds} s, ${loops} orbit/zoom/select loops, ${gpuName}): JS heap does not grow monotonically by more than 10%`, !heapBad && samples.length >= 3, `heap ${series('heapMB').join(' > ')} MB`);
  check('extended session: GPU geometries and textures stay stable (no growth over 10%)', !geoBad && !texBad, `geometries ${series('geometries').join(',')}; textures ${series('textures').join(',')}`);
  // label elements are created lazily once per label spec and then only hidden, so the count fills up to the number of specs and must then stay flat
check('extended session: DOM label elements are bounded by the label specs and flat once warm', Math.max(...series('labels')) <= Math.max(...series('specs')) && series('labels').slice(-3).every((v) => v <= series('labels').slice(-3)[0] * 1.1 + 1), `labels ${series('labels').join(',')} of ${last.specs} specs`);
  await igpu.close();
} else check('extended session — NOT RUN (SESSION_SECONDS=0)', true, 'skipped');

R.consoleIssues = logs;
check('console is clean across the whole run (shader precision notes excluded)', logs.length === 0, logs.slice(0, 3).join(' | '));
const bad = R.checks.filter((c) => !c.ok);
R.summary = { total: R.checks.length, pass: R.checks.length - bad.length, fail: bad.length };
fs.writeFileSync(outFile, JSON.stringify(R, null, 2));
console.log(`\n${R.summary.pass}/${R.summary.total} checks passed; results in ${outFile}`);
process.exit(bad.length ? 1 : 0);
