// Screenshots of the 3D Pin Mapping workspace in a set of camera / selection states, against the isolated review backend.
//   BASE_URL=http://127.0.0.1:5181 node e2e/hardware-3d-shots.mjs <outdir> [theme] [width] [height]
// Updated for the five-mode studio: the old 'Full wiring' view is now Overview; Beginner, Realistic, Engineering, the Guide tab and the legend have shots of their own.
// States are driven through the same handlers the mouse uses (the engine's onSelect, its camera methods) so every shot is a state a person can reach.
//   WIRING_FIXTURE=<pins json with a "wiring" key>: when the backend serves no documented wiring yet, the page is given that file's wiring block (logged).
import { chromium } from 'playwright-core';
import path from 'node:path';
import fs from 'node:fs';
import { evidenceDir, evidenceFile } from './evidence.mjs';

const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const outDir = path.resolve(process.argv[2] || path.join(process.env.TEMP || '.', 'pin3d_shots'));
const theme = process.argv[3] || 'light';
const width = Number(process.argv[4] || 1440), height = Number(process.argv[5] || 900);
evidenceDir(outDir);
const browser = await chromium.launch({ executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true, args: [...(process.env.IGPU ? [] : ['--force_high_performance_gpu']), '--ignore-gpu-blocklist'] });
const page = await browser.newPage({ viewport: { width, height } });
const logs = [];
page.on('console', (m) => { if (m.type() === 'error' || (m.type() === 'warning' && !/X4122|THREE.WebGLProgram/.test(m.text()))) logs.push(`${m.type()}: ${m.text().slice(0, 240)}`); });
page.on('pageerror', (e) => logs.push(`pageerror: ${e.message}`));
await page.addInitScript(([t]) => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, [theme]);
let injected = false;
if (process.env.WIRING_FIXTURE) {
  const w = JSON.parse(fs.readFileSync(process.env.WIRING_FIXTURE, 'utf8')).wiring;
  await page.route('**/hardware/pins*', async (route) => { const r = await route.fetch(); const j = await r.json(); if (!j.wiring && w) { j.wiring = w; injected = true; } await route.fulfill({ response: r, json: j }); });
}
await page.goto(`${base}/#/device/configuration/pins`);
await page.waitForSelector('[data-testid="pin3d"][data-status="ready"]', { timeout: 40000 });
await page.waitForTimeout(1500);
const eng = (fn) => page.evaluate(fn);
const shot = async (name, el = '[data-testid="pin3d"]') => { await page.waitForTimeout(1100); await page.locator(el).screenshot({ path: evidenceFile(path.join(outDir, `${name}_${theme}_${width}x${height}.png`)) }); };

const E = (code) => page.evaluate(`(() => { const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; ${code} })()`);
const mode = (m) => page.locator(`[data-testid="pin3d-mode-${m}"]`).click();
const filter = (f) => page.selectOption('[data-testid="pin3d-filter"]', f);
const clear = async () => { await page.evaluate(() => document.querySelector('[data-testid="pin3d-clear"]')?.click()); await page.waitForTimeout(300); };
await shot('01-overview');
// choosing a part frames it with its wires, its header strips and its documented power (the workspace does this itself, as it does for a click)
await E("e.h.onSelect({ component: 'ina219' });"); await page.waitForTimeout(900); await shot('02-inspect-ina219');
await clear();
// a hole on the sensor breadboard: the strip of the INA219's VCC pin (its net is lit, the hole tinted)
const hole = await E("const pl = e.model.placements.ina219; const p = pl.pins.find((x) => x.kind === 'power') || pl.pins[0]; return p.holeId.replace(/[a-j]$/, pl.row === 'f' ? 'h' : 'c');");
await E(`e.h.onSelect({ hole: ${JSON.stringify(hole)} });`); await page.waitForTimeout(900); await shot('03-inspect-hole-sensor-board');
await clear();
const hasDoc = await E("return e.model.wiring?.status === 'documented_not_verified';");
if (hasDoc) { await E("e.h.onSelect({ net: 'v3v3' });"); await page.waitForTimeout(900); await shot('04-net-3v3'); await clear(); }
await mode('overview'); await shot('05-overview-all-wiring');
if (hasDoc) {
  await filter('power'); await page.waitForTimeout(300);
  // the camera move a person makes by orbiting and zooming onto the motor-power zone
  await E("const z = e.layout.zones.find((x) => x.key === 'motor_power'); const t = e.camera.position.clone().set(z.cx - 20, 12, z.cz); e.goTo(e.pose(t, Math.max(z.w, z.d) * 2.3, 24, 56), false);");
  await shot('06-motor-power-zone');
  await filter('all');
}
await E("e.view('top');"); await shot('07-top-view');
await E("e.view('iso');"); await shot('08-isometric');
// the studio's other modes and its explorer (the five-mode design: Overview, Beginner, Realistic 3D, Inspect, Engineering)
await mode('beginner'); await page.waitForTimeout(900); await shot('10-beginner-plan');
await mode('realistic'); await E("e.view('iso');"); await shot('11-realistic');
await mode('engineering'); await shot('12-engineering-table');
await E("e.h.onSelect({ component: 'ina219' });"); await page.waitForTimeout(900); await shot('13-engineering-selection'); await clear();
await mode('overview'); await page.locator('[data-testid="pin3d-side-guide"]').click(); await shot('14-guide-tab');
await page.locator('[data-testid="pin3d-side-parts"]').click();
await page.locator('[data-testid="pin3d-legend-toggle"]').click(); await shot('15-legend-open');
await page.locator('[data-testid="pin3d-full"]').click(); await page.waitForTimeout(1500);
const isFull = await page.evaluate(() => !!document.fullscreenElement);
await page.screenshot({ path: evidenceFile(path.join(outDir, `09-fullscreen_${theme}_${width}x${height}.png`)) });
console.log('document.fullscreenElement set in this headless Chrome:', isFull);
await page.locator('[data-testid="pin3d-full"]').click(); await page.waitForTimeout(500);
fs.writeFileSync(evidenceFile(path.join(outDir, `console_${theme}_${width}x${height}.log`)), logs.join('\n'));
console.log(`documented wiring: ${injected ? 'injected from WIRING_FIXTURE' : 'as served by the backend'}`);
console.log(logs.length ? `console issues: ${logs.length}\n${logs.slice(0, 6).join('\n')}` : 'console clean', outDir);
await browser.close();
