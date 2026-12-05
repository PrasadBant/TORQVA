// Screenshots of the 3D Pin Mapping workspace in a set of camera / selection states, against the isolated review backend.
//   BASE_URL=http://127.0.0.1:5181 node e2e/hardware-3d-shots.mjs <outdir> [theme] [width] [height]
// States are driven through the same handlers the mouse uses (the engine's onSelect, its camera methods) so every shot is a state a person can reach.
import { chromium } from 'playwright-core';
import path from 'node:path';
import fs from 'node:fs';
import { evidenceDir, evidenceFile } from './evidence.mjs';

const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const outDir = path.resolve(process.argv[2] || path.join(process.env.TEMP || '.', 'pin3d_shots'));
const theme = process.argv[3] || 'light';
const width = Number(process.argv[4] || 1440), height = Number(process.argv[5] || 900);
evidenceDir(outDir);
const browser = await chromium.launch({ executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true, args: ['--force_high_performance_gpu', '--ignore-gpu-blocklist'] });
const page = await browser.newPage({ viewport: { width, height } });
const logs = [];
page.on('console', (m) => { if (m.type() === 'error' || (m.type() === 'warning' && !/X4122|THREE.WebGLProgram/.test(m.text()))) logs.push(`${m.type()}: ${m.text().slice(0, 240)}`); });
page.on('pageerror', (e) => logs.push(`pageerror: ${e.message}`));
await page.addInitScript(([t]) => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, [theme]);
await page.goto(`${base}/#/device/configuration/pins`);
await page.waitForSelector('[data-testid="pin3d"][data-status="ready"]', { timeout: 40000 });
await page.waitForTimeout(1500);
const eng = (fn) => page.evaluate(fn);
const shot = async (name, el = '[data-testid="pin3d"]') => { await page.waitForTimeout(1100); await page.locator(el).screenshot({ path: evidenceFile(path.join(outDir, `${name}_${theme}_${width}x${height}.png`)) }); };

const E = (code) => page.evaluate(`(() => { const e = document.querySelector('[data-testid="pin3d-canvas"]').__pin3d; ${code} })()`);
const mode = (m) => page.locator(`[data-testid="pin3d-mode-${m}"]`).click();
await shot('01-default-overview');
// choosing a part frames it with its wires (the workspace does this itself, as it does for a click)
await E("e.h.onSelect({ component: 'ina219' });"); await page.waitForTimeout(900); await shot('02-inspect-sensor-ina219');
const g = await E("return e.model.wires.find((x) => x.cls === 'i2c').gpio;");
await E(`e.h.onSelect({ gpio: ${g} });`); await page.waitForTimeout(900); await shot('03-inspect-gpio');
await E("e.h.onSelect(null);"); await mode('full'); await shot('04-full-wiring');
await E("e.view('top');"); await shot('05-top-full');
await mode('overview'); await E("e.view('top');"); await shot('06-top-overview');
await E("e.view('iso');"); await shot('07-isometric');
await page.locator('[data-testid="pin3d-full"]').click(); await page.waitForTimeout(1500);
const isFull = await page.evaluate(() => !!document.fullscreenElement);
await page.screenshot({ path: evidenceFile(path.join(outDir, `08-fullscreen_${theme}_${width}x${height}.png`)) });
console.log('document.fullscreenElement set in this headless Chrome:', isFull);
await page.locator('[data-testid="pin3d-full"]').click(); await page.waitForTimeout(500);
fs.writeFileSync(evidenceFile(path.join(outDir, `console_${theme}_${width}x${height}.log`)), logs.join('\n'));
console.log(logs.length ? `console issues: ${logs.length}\n${logs.slice(0, 6).join('\n')}` : 'console clean', outDir);
await browser.close();
