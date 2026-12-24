// Real-browser check of the 3D twin's views: motor on its own, exploded, cutaway, X-ray, part inspection, studies, quality presets, presentation, full
// screen, keyboard, themes, sizes and repeated mounts. Read-only: any request that is not a GET fails it. Run it against an isolated review stack only.
//   TORQVA_URL=<app with a simulation that has data> node e2e/twin-views.e2e.mjs
import { chromium } from 'playwright-core';
import { tool } from './twin-tools.mjs';
const URL = process.env.TORQVA_URL;
if (!URL || /:(5173|8000)\b/.test(URL)) throw new Error('set TORQVA_URL to an isolated review server');
const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const res = []; const check = (n, ok, x = '') => res.push(`${ok ? 'PASS' : 'FAIL'}  ${n} ${x}`);
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true, args: process.env.GPU === 'high' ? ['--force_high_performance_gpu'] : [] });
const errors = [], writes = [];
async function open({ w = 1366, h = 768, theme = 'light', reduced = false } = {}) {
  const c = await browser.newContext({ viewport: { width: w, height: h }, reducedMotion: reduced ? 'reduce' : 'no-preference' }), p = await c.newPage();
  p.on('pageerror', (e) => errors.push(e.message)); p.on('console', (m) => { if (['error', 'warning'].includes(m.type()) && !/WebSocket/.test(m.text())) errors.push(m.text().slice(0, 200)); });
  p.on('request', (r) => { if (r.method() !== 'GET' && /\/api\//.test(r.url())) writes.push(`${r.method()} ${r.url()}`); });
  await p.addInitScript(([k, t]) => { sessionStorage.setItem('torqva.token', k); localStorage.setItem('torqva.mode', 'SIMULATION'); localStorage.setItem('torqva.theme', t); }, [TOKEN, theme]);
  await p.goto(`${URL.replace(/\/$/, '')}/#/twin`); await p.waitForSelector('[data-testid=twin-model][data-status=ready]', { timeout: 60000 });
  return p;
}
const data = (p) => p.getByTestId('twin-model').evaluate((e) => ({ ...e.dataset }));
const idle = async (p) => { let a = -1; for (let i = 0; i < 40; i++) { const f = (await data(p)).frames; if (f === a) return true; a = f; await p.waitForTimeout(300); } return false; };
const cam = async (p) => (await data(p)).camera.split(',').map(Number);
const near = (a, b) => a.every((v, i) => Math.abs(v - b[i]) < 0.6);

const page = await open();
check('the finished picture stops drawing', await idle(page));
const home = await cam(page), start = await data(page);
const box = await page.locator('.tq-t3-host').boundingBox(), bar = await page.locator('.tq-t3-toolbar').boundingBox(), quick = await page.getByTestId('t3-quick').boundingBox();
check('1366x768: the tools and the quick actions take one row each and the model starts in the upper half of the screen', bar.height < 48 && quick.height < 48 && box.y <= 384, `${Math.round(bar.height)} + ${Math.round(quick.height)} px, top ${Math.round(box.y)} px`);
for (const [id, key] of [['t3-explode', 'explode'], ['t3-cutaway', 'cutaway'], ['t3-xray', 'xray']]) {
  await tool(page, id); await idle(page);
  check(`${key} can be switched on and its picture finishes`, (await data(page))[key] === 'on');
  await tool(page, 't3-assembled'); await idle(page);
  check(`${key} is off again in the assembled view`, (await data(page))[key] === 'off');
}
await tool(page, 't3-view-iso'); await idle(page);
check('the camera is back where it started, and at most the parts first shown just now were added', near(await cam(page), home) && +(await data(page)).geometries - +start.geometries <= 4, (await data(page)).camera);

// the motor on its own, and one part of it
await tool(page, 't3-subject-motor'); await tool(page, 't3-cutaway'); await idle(page);
check('motor view: parts are labelled', (await page.locator('[data-testid^=t3-part-]').count()) >= 10);
await page.getByTestId('t3-part-m-commutator').click(); await idle(page);
const card = await page.getByTestId('twin-detail').textContent();
check('a part opens its card: function, basis, and no value of its own', /Commutator/.test(card) && /[Rr]epresentative/.test(card), card.slice(0, 60));
await tool(page, 't3-isolate'); await idle(page); check('the part can be isolated', (await data(page)).isolate === 'on' && +(await data(page)).calls < 40, `${(await data(page)).calls} calls`);
await tool(page, 't3-focus'); await idle(page); check('and focused closely', (await cam(page))[2] < 90, (await data(page)).camera);
await page.getByTestId('t3-restore').click(); await idle(page);
check('Restore brings the complete rig back', (await data(page)).subject === 'rig' && (await data(page)).cutaway === 'off' && (await data(page)).isolate === 'off');

// studies restate one reading
await tool(page, 't3-study-thermal'); const thermal = await page.getByTestId('t3-study').textContent();
check('thermal study: one sensor, not a field', /not a temperature field/.test(thermal) && /(\d+\.\d °C)|(No housing temperature)/.test(thermal), thermal.slice(0, 70));
await tool(page, 't3-study-vibration'); check('vibration study says it is exaggerated', /exaggerated and illustrative/.test(await page.getByTestId('t3-study').textContent()));
await tool(page, 't3-study-none'); check('studies can be switched off', (await page.getByTestId('t3-study').count()) === 0);

// presets: sampling only, remembered; and no GPU resources pile up when they are changed
await idle(page); const base = await data(page);
for (const q of ['eco', 'high', 'ultra', 'cinematic', 'balanced']) {
  const t0 = Date.now(); await tool(page, `t3-quality-${q}`); await page.waitForTimeout(400);
  const d = await data(page); check(`preset ${q}: applied and remembered, same geometry`, d.quality === q && (await page.evaluate(() => localStorage.getItem('torqva.twin.quality'))) === q && d.geometries === base.geometries, `ratio ${d.pixelRatio}, ${Date.now() - t0} ms`);
}
await idle(page); check('back in Balanced: the same number of textures and programs, or fewer than three more', +(await data(page)).textures - +base.textures <= 2 && +(await data(page)).programs - +base.programs < 3, `${base.textures}/${base.programs} -> ${(await data(page)).textures}/${(await data(page)).programs}`);

// presentation and full screen
await page.getByTestId('t3-present').click(); await page.waitForTimeout(500);
check('presentation opens as a dialog in Cinematic, says it is a render', (await data(page)).present === 'yes' && (await data(page)).quality === 'cinematic' && /not a photograph/.test(await page.getByTestId('t3-caption').textContent()));
await page.keyboard.press('Escape'); await page.waitForTimeout(400);
check('Escape leaves it and the chosen preset is back', (await data(page)).present === 'no' && (await data(page)).quality === 'balanced' && (await page.evaluate(() => localStorage.getItem('torqva.twin.quality'))) === 'balanced');
await page.getByTestId('t3-fullscreen').click(); await page.waitForTimeout(500);
check('full screen covers the window', (await page.locator('.tq-t3').boundingBox()).width >= 1366);
await page.getByTestId('t3-fullscreen').click(); await page.waitForTimeout(500);

// the name tag follows the pointer and goes when it leaves the model (a point beside the marker dots, which are buttons of their own)
await page.mouse.move(box.x + box.width * 0.45, box.y + box.height * 0.5); await page.waitForTimeout(300); const tag = await page.locator('.tq-t3-hover').count();
await page.mouse.move(5, 5); await page.waitForTimeout(300); check('a part is named under the pointer and the name goes when the pointer leaves', tag === 1 && (await page.locator('.tq-t3-hover').count()) === 0);

// keyboard
await page.locator('.tq-t3-host').focus(); const k0 = await cam(page); await page.keyboard.press('ArrowLeft'); await idle(page);
check('arrow keys orbit', Math.abs((await cam(page))[0] - k0[0]) > 2);
await page.getByTestId('t3-menu-view').focus(); await page.keyboard.press('ArrowDown'); await page.keyboard.press('ArrowDown');
check('a menu opens and moves by keyboard', (await page.evaluate(() => document.activeElement.getAttribute('role') || '')).startsWith('menuitem'));
await page.keyboard.press('Escape'); check('Escape closes it and returns to its button', (await page.evaluate(() => document.activeElement.dataset.testid)) === 't3-menu-view');

// leaving and returning
await idle(page); const before = await data(page); const heap = async () => { const s = await page.context().newCDPSession(page); await s.send('HeapProfiler.collectGarbage'); const u = (await s.send('Runtime.getHeapUsage')).usedSize; await s.detach(); return u / 1048576; };
const go = (h) => page.evaluate((x) => { location.hash = x; }, h);
const visit = async () => { await go('#/live'); await page.waitForSelector('[data-testid=twin-model]', { state: 'detached' }); await go('#/twin'); await page.waitForSelector('[data-testid=twin-model][data-status=ready]'); await page.waitForTimeout(250); };
for (let i = 0; i < 2; i++) await visit(); await idle(page); const h1 = await heap();
for (let i = 0; i < 6; i++) await visit(); await idle(page); const h2 = await heap(), end = await data(page);
check('eight visits: one canvas, no more geometries or textures, less than 4 MB of page memory', (await page.locator('.tq-t3-canvas').count()) === 1 && +end.geometries <= +before.geometries && +end.textures <= +before.textures + 1 && h2 - h1 < 4, `${before.geometries} -> ${end.geometries} geometries, ${before.textures} -> ${end.textures} textures, heap ${h1.toFixed(1)} -> ${h2.toFixed(1)} MB`);
await page.context().close();

const calm = await open({ w: 1920, h: 1080, theme: 'dark', reduced: true }); await tool(calm, 't3-study-vibration'); await calm.waitForTimeout(400);
check('reduced motion: nothing keeps moving', await idle(calm));
check('no sideways scrolling at 1920 (dark)', await calm.evaluate(() => document.documentElement.scrollWidth <= innerWidth)); await calm.context().close();
const small = await open({ w: 800, h: 700 }); check('no sideways scrolling at 800', await small.evaluate(() => document.documentElement.scrollWidth <= innerWidth)); await small.context().close();

check('nothing but reads was sent', writes.length === 0, writes.slice(0, 3).join(' '));
check('no console errors or warnings', errors.length === 0, [...new Set(errors)].slice(0, 4).join(' | '));
await browser.close();
const bad = res.filter((r) => r.startsWith('FAIL')).length; console.log(res.join('\n')); console.log(`\n${res.length - bad}/${res.length} checks passed`); process.exit(bad ? 1 : 0);
