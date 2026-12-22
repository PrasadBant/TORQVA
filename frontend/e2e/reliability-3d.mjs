// 3D reliability on a production build with an isolated backend: GPU objects and WebGL contexts left behind by repeated mount/unmount of the Digital Twin and the
// Pin Mapping Studio, context loss and restore on both, Pin Studio full/cached rebuild times, and frame times and draw calls while orbiting.
//   node e2e/reliability-3d.mjs <dist dir> <out.json> [cycles=12]        PROFILE=1 also writes a CPU profile summary of full rebuilds (use an unminified build)
// GPU objects are counted at the WebGL API (create* minus delete*), so no test hook in the app is needed. Which GPU headless Chrome picks varies by machine: the
// result records it ("gpu"). GPU=high asks for the discrete one. FPS of a view whose drawCallsPerFrame is 0 measured an idle page and means nothing.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { CHROME, TOKEN, UI, sleep, startBackend, startUi, stopBackend, violations } from './reliability-lib.mjs';

const [distArg, outArg, cyclesArg] = process.argv.slice(2);
if (!distArg || !outArg) { console.error('usage: node e2e/reliability-3d.mjs <dist dir> <out.json> [cycles]'); process.exit(2); }
const OUT = path.resolve(outArg), CYCLES = Number(cyclesArg || 12);
const R = { at: new Date().toISOString(), dist: path.resolve(distArg), cycles: CYCLES, checks: [], errors: [], mounts: [] };
const check = (name, ok, detail = '') => { R.checks.push({ name, ok: !!ok, detail: String(detail) }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` | ${detail}` : ''}`); };
const q = (xs, p) => { const s = [...xs].sort((a, b) => a - b); return s.length ? +s[Math.min(s.length - 1, Math.floor(p * s.length))].toFixed(2) : null; };
const until = async (fn, ms) => { const end = Date.now() + ms; for (;;) { if (await fn().catch(() => false)) return true; if (Date.now() > end) return false; await sleep(250); } };

const counter = () => {
  const G = window.__gl = { contexts: [], draws: 0 };
  const P = window.WebGL2RenderingContext?.prototype; if (!P) return;
  for (const k of ['Buffer', 'Texture', 'Program', 'Shader', 'Framebuffer', 'Renderbuffer', 'VertexArray']) {
    const make = P[`create${k}`], drop = P[`delete${k}`]; const owner = new WeakMap();
    P[`create${k}`] = function (...a) { const o = make.apply(this, a); if (o) { const n = (this.__n ||= {}); owner.set(o, n); n[k] = (n[k] || 0) + 1; } return o; };
    P[`delete${k}`] = function (o) { if (o && owner.has(o)) { owner.get(o)[k] -= 1; owner.delete(o); } return drop.call(this, o); };
  }
  for (const k of ['drawElements', 'drawArrays', 'drawElementsInstanced', 'drawArraysInstanced']) { const f = P[k]; P[k] = function (...a) { G.draws += 1; return f.apply(this, a); }; }
  const get = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (type, ...a) { const c = get.call(this, type, ...a); if (c && type === 'webgl2' && !G.contexts.some((w) => w.deref() === c)) { G.contexts.push(new WeakRef(c)); this.addEventListener('webglcontextlost', () => { c.__n = {}; }); } return c; };   // a lost context's objects are gone
  // objects of a context that was lost or force-released are freed with it: only live contexts count
  G.read = () => { const out = { contexts: 0, objects: {} }; for (const w of G.contexts) { const c = w.deref(); if (!c || c.isContextLost()) continue; out.contexts += 1; for (const [k, n] of Object.entries(c.__n || {})) out.objects[k] = (out.objects[k] || 0) + n; } return out; };
};

const TWIN = '[data-testid="twin-model"][data-renderer="webgl"]', PINS = '[data-testid="pin3d"][data-status="ready"]';
let browser, ui;
try {
  ui = await startUi(path.resolve(distArg));
  await startBackend();
  browser = await chromium.launch({ executablePath: CHROME, headless: true, args: process.env.GPU === 'high' ? ['--force_high_performance_gpu'] : [] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript((tok) => { sessionStorage.setItem('torqva.token', tok); localStorage.setItem('torqva.mode', 'PHYSICAL'); }, TOKEN);
  await ctx.addInitScript(counter);
  const page = await ctx.newPage();
  page.on('pageerror', (e) => R.errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' || (m.type() === 'warning' && /webgl|context|GL_INVALID/i.test(m.text()) && !/X4122|ReadPixels/.test(m.text()))) R.errors.push(`${m.type()}: ${m.text().slice(0, 240)}`); });
  const go = (h) => page.evaluate((x) => { window.location.hash = x; }, h);
  const gc = await ctx.newCDPSession(page);                                  // contexts and objects that are only awaiting collection are not leaks
  const read = async () => { await sleep(600); await gc.send('HeapProfiler.collectGarbage'); await sleep(200); await gc.send('HeapProfiler.collectGarbage'); return page.evaluate(() => window.__gl.read()); };
  const openTwin = async () => { await go('#/twin'); await page.waitForSelector(`${TWIN}[data-status="ready"]`, { timeout: 60000 }); await sleep(900); };
  const openPins = async () => { await go('#/device/configuration/pins'); await page.waitForSelector(PINS, { timeout: 60000 }); await sleep(900); };

  await page.goto(`${UI}/#/overview`); await page.waitForSelector('[data-testid="mode-switch"]');
  R.gpu = await page.evaluate(() => { const g = document.createElement('canvas').getContext('webgl2'); const x = g.getExtension('WEBGL_debug_renderer_info'); const r = x ? g.getParameter(x.UNMASKED_RENDERER_WEBGL) : 'n/a'; g.getExtension('WEBGL_lose_context').loseContext(); return r; });

  // ---- mount / unmount cycles (leaving the page releases the view)
  for (let i = 0; i < CYCLES; i++) {
    await openTwin(); const twin = await read();
    await openPins(); const pins = await read();
    await go('#/overview'); const away = await read();
    R.mounts.push({ i, twin, pins, away });
  }
  const at = (k, i) => JSON.stringify(R.mounts.at(i)[k]);
  // Shader handles are left out of the pass criterion and reported: three.js deletes a shader only when its program is first used, so precompiled programs that are never drawn keep theirs.
  const kept = (k, i) => { const m = R.mounts.at(i)[k]; const { Shader, ...objects } = m.objects; return JSON.stringify({ contexts: m.contexts, objects }); };
  for (const k of ['twin', 'pins', 'away']) check(`GPU objects and contexts do not grow over ${CYCLES} mounts (${k}, shaders apart)`, kept(k, 1) === kept(k, -1), `cycle 2 ${at(k, 1)} last ${at(k, -1)}`);

  // ---- orbit: frame intervals and draw calls
  const orbit = async (sel) => {
    await page.locator(sel).first().scrollIntoViewIfNeeded(); await sleep(400);
    const box = await page.locator(sel).first().boundingBox();
    const x = box.x + box.width / 2, y = box.y + box.height / 2;
    await page.mouse.move(x, y); await page.mouse.down();
    await page.evaluate(() => { const f = window.__frames = { t: [], on: true, d0: window.__gl.draws }; let last = 0; const step = (t) => { if (last) f.t.push(t - last); last = t; if (f.on) requestAnimationFrame(step); }; requestAnimationFrame(step); });
    const end = Date.now() + 4000; let i = 0;
    while (Date.now() < end) { i += 1; await page.mouse.move(x + 160 * Math.sin(i / 12), y + 20 * Math.sin(i / 7)); await sleep(16); }
    const f = await page.evaluate(() => { window.__frames.on = false; return { t: window.__frames.t, draws: window.__gl.draws - window.__frames.d0 }; });
    await page.mouse.up();
    return { frames: f.t.length, fps: +(1000 / (f.t.reduce((a, b) => a + b, 0) / f.t.length)).toFixed(1), p50ms: q(f.t, 0.5), p95ms: q(f.t, 0.95), p99ms: q(f.t, 0.99), drawCallsPerFrame: +(f.draws / f.t.length).toFixed(1) };
  };
  await openTwin(); R.twinOrbit = await orbit(`${TWIN} canvas`);
  await openPins(); R.pinsOrbit = await orbit('[data-testid="pin3d-canvas"]');

  // ---- Pin Studio rebuilds
  const pinEval = (fn) => page.evaluate(`(${fn})(document.querySelector('[data-testid="pin3d-canvas"]').__pin3d)`);
  await sleep(1500);
  R.rebuild = await pinEval(`async (e) => { const full = [], cached = []; const pause = () => new Promise((r) => setTimeout(r, 120));
    for (let i = 0; i < 15; i++) { e.evictParts(null); e.setModel(e.model, {}); full.push(e.stats.buildMs); await pause(); }
    for (let i = 0; i < 15; i++) { e.setModel(e.model, {}); cached.push(e.stats.buildMs); await pause(); }
    return { full, cached, memory: { ...e.renderer.info.memory } }; }`);
  R.rebuild.fullMedian = q(R.rebuild.full, 0.5); R.rebuild.cachedMedian = q(R.rebuild.cached, 0.5);
  console.log(`rebuild full median ${R.rebuild.fullMedian} ms (p90 ${q(R.rebuild.full, 0.9)}), cached ${R.rebuild.cachedMedian} ms`);
  if (process.env.PROFILE) {
    const cdp = await ctx.newCDPSession(page);
    await cdp.send('Profiler.enable'); await cdp.send('Profiler.setSamplingInterval', { interval: 200 }); await cdp.send('Profiler.start');
    await pinEval('(e) => { for (let i = 0; i < 30; i++) { e.evictParts(null); e.setModel(e.model, {}); } }');
    const { profile } = await cdp.send('Profiler.stop');
    const self = new Map(); const byId = new Map(profile.nodes.map((n) => [n.id, n]));
    profile.samples.forEach((id, i) => { const n = byId.get(id); const k = `${n.callFrame.functionName || '(anon)'}:${n.callFrame.lineNumber}`; self.set(k, (self.get(k) || 0) + (profile.timeDeltas[i] || 0)); });
    R.profile = [...self].sort((a, b) => b[1] - a[1]).slice(0, 30).map(([k, us]) => `${(us / 1000 / 30).toFixed(2)} ms/build ${k}`);
    console.log(R.profile.join('\n'));
  }

  // ---- context loss and restore
  const lose = (sel) => page.evaluate((s) => { const c = document.querySelector(s); window.__lost = c.getContext('webgl2').getExtension('WEBGL_lose_context'); window.__lost.loseContext(); }, sel);
  const restore = () => page.evaluate(() => { try { window.__lost.restoreContext(); } catch { /* the context was released */ } });
  const lossCheck = async (name, open, canvasSel, readySel) => {
    for (let i = 0; i < 3; i++) {
      await open(); await lose(canvasSel); await sleep(800); await restore();
      let how = 'by itself';
      let back = await until(async () => (await page.locator(readySel).count()) === 1, 15000);
      if (!back) { const retry = page.getByRole('button', { name: /retry|try again/i }); if (await retry.count()) { await retry.first().click(); how = 'with its Retry button'; back = await until(async () => (await page.locator(readySel).count()) === 1, 30000); } }
      const g = await read();
      check(`${name}: back after context loss ${i + 1}`, back, `${how}; ${JSON.stringify(g)}`);
      await go('#/overview'); await sleep(400);
    }
    await open(); await lose(canvasSel); await sleep(300); await go('#/overview'); await sleep(400); await restore();   // left while lost
    await open(); check(`${name}: opens again after being left while lost`, (await page.locator(readySel).count()) === 1, JSON.stringify(await read()));
    await go('#/overview');
  };
  await lossCheck('Digital Twin', openTwin, `${TWIN} canvas`, `${TWIN}[data-status="ready"]`);
  await lossCheck('Pin Studio', openPins, '[data-testid="pin3d-canvas"]', PINS);
  R.afterAll = await read();
  check('no context is left behind after the context losses', R.afterAll.contexts <= R.mounts.at(-1).away.contexts, JSON.stringify(R.afterAll));
  check('no uncaught exception', !R.errors.some((e) => e.startsWith('pageerror')), R.errors.slice(0, 4).join(' || '));
} catch (e) {
  R.failed = e.stack || e.message; console.error(R.failed);
} finally {
  await browser?.close().catch(() => {});
  await stopBackend(); ui?.close();
  R.violations = violations();
  check('no write to real data and no serial port was attempted', R.violations.length === 0, R.violations.join(' ').slice(0, 200));
  fs.mkdirSync(path.dirname(OUT), { recursive: true });
  fs.writeFileSync(OUT, JSON.stringify(R, null, 1));
  console.log(`-> ${OUT}`);
  process.exit(R.failed ? 1 : 0);
}
