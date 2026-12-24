// Real-browser check of the twin's explore mode: picking on the model, numbers, search, hide / isolate / restore, the exploded slider, both tours, the flow
// overlay, full screen with the panel, keyboard use, small and large windows, and what is said when readings are stale or missing. Read-only: any request that
// is not a GET fails it. Run it against an isolated review stack only.
//   TORQVA_URL=<app with a simulation that has data> [TORQVA_RIG_URL=<app on the simulated board>] [RIG_STATE=live|stale|none] node e2e/twin-explore.e2e.mjs
import { chromium } from 'playwright-core';
import { tool } from './twin-tools.mjs';
const URL = process.env.TORQVA_URL, RIG = process.env.TORQVA_RIG_URL, STATE = process.env.RIG_STATE || 'live';
for (const u of [URL, RIG].filter(Boolean)) if (/:(5173|8000)\b/.test(u)) throw new Error('use an isolated review server');
if (!URL && !RIG) throw new Error('set TORQVA_URL or TORQVA_RIG_URL to an isolated review server');
const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
const res = [], errors = [], writes = []; const check = (n, ok, x = '') => res.push(`${ok ? 'PASS' : 'FAIL'}  ${n} ${x}`);
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true, args: process.env.GPU === 'high' ? ['--force_high_performance_gpu'] : [] });
async function open(url, { w = 1920, h = 1080, theme = 'light', reduced = false, mode = 'SIMULATION' } = {}) {
  const c = await browser.newContext({ viewport: { width: w, height: h }, reducedMotion: reduced ? 'reduce' : 'no-preference' }), p = await c.newPage();
  p.on('pageerror', (e) => errors.push(e.message)); p.on('console', (m) => { if (['error', 'warning'].includes(m.type()) && !/WebSocket/.test(m.text())) errors.push(m.text().slice(0, 200)); });
  p.on('request', (r) => { if (r.method() !== 'GET' && /\/api\//.test(r.url())) writes.push(`${r.method()} ${r.url()}`); });
  await p.addInitScript(([k, t, m]) => { sessionStorage.setItem('torqva.token', k); localStorage.setItem('torqva.mode', m); localStorage.setItem('torqva.theme', t); }, [TOKEN, theme, mode]);
  await p.goto(`${url.replace(/\/$/, '')}/#/twin`); await p.waitForSelector('[data-testid=twin-model][data-status=ready]', { timeout: 60000 });
  return p;
}
const T = (p, id) => p.getByTestId(id), data = (p) => T(p, 'twin-model').evaluate((e) => ({ ...e.dataset }));
const idle = async (p) => { let a = -1; for (let i = 0; i < 40; i++) { const f = (await data(p)).frames; if (f === a) return true; a = f; await p.waitForTimeout(250); } return false; };
const cam = async (p) => (await data(p)).camera.split(',').map(Number), far = (a, b) => a.some((v, i) => Math.abs(v - b[i]) > 1);
const boxes = (p, sel) => p.locator(sel).evaluateAll((l) => l.filter((e) => getComputedStyle(e).visibility !== 'hidden').map((e) => { const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height, id: e.dataset.testid }; }));
const overlaps = (l) => { let n = 0; for (let i = 0; i < l.length; i++) for (let j = i + 1; j < l.length; j++) { const a = l[i], b = l[j]; if (a.x < b.x + b.w - 1 && b.x < a.x + a.w - 1 && a.y < b.y + b.h - 1 && b.y < a.y + a.h - 1) n += 1; } return n; };

if (URL) {
  const p = await open(URL); await idle(p);
  const home = await cam(p);
  await T(p, 'twin-explore').click(); await idle(p);
  check('explore opens the tree and numbers the components', await T(p, 'twin-tree').isVisible() && (await boxes(p, '[data-testid^=t3-num-]')).length >= 14);
  // real clicks on the model: walk over a grid and collect what can be picked
  const b = await p.locator('.tq-t3-canvas').boundingBox(), picked = new Set();
  for (let y = 0.2; y < 0.85; y += 0.06) for (let x = 0.1; x < 0.93; x += 0.05) { await p.mouse.move(b.x + b.width * x, b.y + b.height * y); await p.waitForTimeout(25); const h = p.locator('.tq-t3-hover strong'); if (await h.count()) picked.add(await h.first().textContent()); }
  check('hovering the model names single components and pieces', picked.size >= 12, [...picked].join(', '));
  await T(p, 't3-num-oled').click(); await idle(p);
  check('a number selects its component and moves the camera', (await data(p)).selected === 'oled' && far(await cam(p), home));
  await T(p, 'twin-search').fill('commutator'); await T(p, 'twin-tree-m-commutator').click(); await idle(p);
  let d = await data(p); check('search finds an inside part and opens the motor for it', d.selected === 'm-commutator' && d.cutaway === 'on' && d.subject === 'motor');
  check('its explanation is complete', /How it works[\s\S]*Why it matters[\s\S]*Signs of trouble/.test(await T(p, 'twin-guide').innerText()) && /hint, not proof/.test(await T(p, 'twin-guide').innerText()));
  await T(p, 'twin-search-clear').click(); await T(p, 't3-isolate').click(); await idle(p);
  const alone = +(await data(p)).calls; await T(p, 't3-isolate').click(); await idle(p); check('isolate leaves one part', alone < +(await data(p)).calls * 0.6, `${alone} draw calls`);
  await T(p, 't3-restore').click(); await idle(p); d = await data(p);
  check('whole model: one click back to the assembled rig and the first view', d.cutaway === 'off' && d.subject === 'rig' && d.selected === '' && !far(await cam(p), home));
  const calls = +d.calls; await T(p, 'twin-eye-psu').click(); await T(p, 'twin-eye-driver').click(); await idle(p); d = await data(p);
  check('hidden components are gone from the drawing and marked in the tree', d.hidden === 'psu driver' && +d.calls < calls && (await p.locator('.tq-tw-row.is-gone').count()) === 2);
  await T(p, 't3-show-all').click(); await idle(p); check('show all restores them', (await data(p)).hidden === '' && +(await data(p)).calls === calls);
  for (const [id, key] of [['t3-xray', 'xray'], ['t3-cutaway', 'cutaway'], ['t3-explode', 'explode']]) { await T(p, id).click(); await idle(p); check(`${key} on`, (await data(p))[key] === 'on'); await T(p, 't3-assembled').click(); await idle(p); }
  await T(p, 't3-explode').click(); await idle(p); const s = T(p, 't3-explode-amount'); await s.focus(); await p.keyboard.press('Home'); await idle(p); const near = await cam(p); await p.keyboard.press('End'); await idle(p);
  check('the exploded slider runs from together to apart by keyboard', (await s.inputValue()) === '100' && near.length > 0);
  check('part labels do not overlap', overlaps(await boxes(p, '[data-testid^=t3-part-]')) === 0);
  await T(p, 'twin-explore').hover(); await p.waitForTimeout(400); const ratio = await T(p, 'twin-explore').evaluate((el) => {
    const lum = (c) => { const v = c.match(/[\d.]+/g).slice(0, 3).map((x) => { const s = x / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; }); return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]; };
    const s = getComputedStyle(el), a = lum(s.color), b = lum(s.backgroundColor); return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05); });
  check('the text of Close explore can be read under the pointer', ratio >= 4.5, ratio.toFixed(1));
  await T(p, 'twin-tree-ina').click(); await idle(p); await T(p, 't3-explode').click(); await T(p, 't3-explode').click(); await idle(p); const card = (await boxes(p, '.tq-t3-card'))[0];
  const on = card ? (await boxes(p, '[data-testid^=t3-part-] span')).filter((l) => overlaps([card, l])).length : -1; check('the reading card covers no part label in the exploded view', on === 0, `${on}`); await T(p, 't3-restore').click(); await idle(p);

  await T(p, 'twin-tour-inspect').click(); const seen = [];
  for (let i = 0; i < 15; i++) { seen.push(await T(p, 't3-tour').getAttribute('data-step')); await T(p, 't3-tour-next').click(); }
  check('guided inspection visits 15 components and ends', new Set(seen).size === 15 && !(await T(p, 't3-tour').count()), seen.join(' ')); await idle(p);
  await T(p, 'twin-tour-how').click(); let moved = 0, marked = 0;
  for (let i = 0; i < 8; i++) { await p.waitForTimeout(700); const a = +(await data(p)).frames; await p.waitForTimeout(300); if (+(await data(p)).frames > a) moved += 1; if (/Illustration, not live data/.test(await T(p, 't3-tour').innerText())) marked += 1; if (i < 7) await T(p, 't3-tour-next').click(); }
  check('How it works moves in all 8 steps and is marked as an illustration in each', moved === 8 && marked === 8, `${moved} ${marked}`);
  await p.keyboard.press('Escape'); check('Escape ends the tour and the drawing stops', !(await T(p, 't3-tour').count()) && await idle(p));
  await tool(p, 't3-study-flow'); await p.waitForTimeout(400); const st = await T(p, 't3-study').innerText();
  check('electrical flow: value, unit, origin and what is not measured', /Supply current [\d.]+ A \(simulated\)/.test(st) && /Motor leads: current not measured/.test(st));
  await T(p, 't3-study-close').click(); check('the overlay can be switched off', await idle(p) && !(await T(p, 't3-study').count()));
  await T(p, 't3-fullscreen').click(); await p.waitForTimeout(500);
  check('full screen keeps the panel next to the model', await p.evaluate(() => { const f = document.fullscreenElement, t = f?.querySelector('[data-testid=twin-tree]'); return !!t && t.getBoundingClientRect().height > 150; }));
  await p.evaluate(() => document.exitFullscreen()); await p.context().close();

  // keyboard only
  const k = await open(URL, { w: 1366, h: 768, theme: 'dark' }); await idle(k);
  const head = await k.locator('.tq-tw-stage-head').boundingBox(); check('1366x768: the entry buttons take one row', head.height < 48, `${Math.round(head.height)} px`);
  await T(k, 'twin-explore').focus(); await k.keyboard.press('Enter'); await T(k, 'twin-search').focus(); await k.keyboard.press('ArrowDown'); await k.keyboard.press('ArrowDown'); await k.keyboard.press('Enter'); await idle(k);
  check('the tree works by keyboard', (await data(k)).selected !== ''); await k.keyboard.press('Escape'); check('Escape steps back', (await data(k)).selected === '');
  await T(k, 'twin-tour-how').click(); await k.waitForTimeout(600); const nx = await T(k, 't3-tour-next').boundingBox(); check('1366x768: the tour card and its buttons are on the first screen', nx.y + nx.height <= 768, `${Math.round(nx.y + nx.height)}`);
  check('no sideways scrolling', await k.evaluate(() => document.documentElement.scrollWidth <= innerWidth)); await k.context().close();
  const m = await open(URL, { w: 390, h: 844 }); await T(m, 'twin-explore').click(); await idle(m); await T(m, 'twin-tour-how').click(); await m.waitForTimeout(500);
  check('390 px: no sideways scrolling, tour usable', await m.evaluate(() => document.documentElement.scrollWidth <= innerWidth) && await T(m, 't3-tour-next').isVisible()); await m.context().close();
  const r = await open(URL, { w: 1366, h: 768, reduced: true }); await T(r, 'twin-tour-how').click(); check('reduced motion: the tour stands still', await idle(r) && /asks for reduced motion/.test(await T(r, 't3-tour').innerText())); await r.context().close();
}
if (RIG) {
  const p = await open(RIG, { mode: 'PHYSICAL' }); await T(p, 'twin-explore').click(); await T(p, 'twin-tree-hall').click(); await p.waitForTimeout(1200);
  const g = await T(p, 'twin-guide-reads').innerText(), src = (await T(p, 'twin-page').getAttribute('data-source')) || '';
  check(`${STATE}: stays in Physical Mode`, !/simul/i.test(src), src);
  if (STATE === 'live') check('live: the speed is shown as measured', /\d+ rpm/.test(g) && !/stale|UNAVAILABLE/i.test(g), g.replace(/\n/g, ' '));
  if (STATE === 'stale') check('stale: the last speed is marked stale and the shaft stands still', /stale/i.test(g) && await idle(p), g.replace(/\n/g, ' '));
  if (STATE === 'none') check('no device: unavailable, no number, nothing turns', /UNAVAILABLE/.test(g) && !/\d/.test(g) && await idle(p), g.replace(/\n/g, ' '));
  await p.context().close();
}
check('no console or page errors', errors.length === 0, errors.slice(0, 3).join(' | ')); check('nothing was sent but GET requests', writes.length === 0, writes.slice(0, 3).join(' '));
await browser.close(); console.log(res.join('\n')); console.log(`${res.filter((x) => x.startsWith('PASS')).length}/${res.length} passed`); process.exit(res.some((x) => x.startsWith('FAIL')) ? 1 : 0);
