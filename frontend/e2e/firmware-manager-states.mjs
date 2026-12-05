// Firmware Manager: the populated states (a connected board, a running transfer, a verified install, compiler diagnostics, history rows) captured at three sizes and both themes.
// A job the status lists is adopted by the page (as after a reload), which is how a finished job is shown here.
// The isolated review backend has no board, so the firmware READ routes are answered with fixtures here; every fixture is labelled FIXTURE in the report and none is
// evidence about a real board. The source tree and the files are the real ones from the backend. Non-GET requests are aborted and listed (opening a view never writes).
//
//   node e2e/firmware-manager-states.mjs          (same environment as firmware-manager-review.mjs)
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { evidenceDir, evidenceFile } from './evidence.mjs';

const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const out = evidenceDir(path.resolve('..', 'docs', 'reports', 'firmware-manager-v2', 'screenshots', 'states'));
const SIZES = [[1366, 768], [1440, 900], [1920, 1080]];
const CHECKS = Object.fromEntries(['image', 'chip', 'partition', 'integrity', 'signature'].map((k) => [k, { status: 'VERIFIED', detail: 'FIXTURE' }]));
const DEVICE = { connected: true, connection: 'CONNECTED', handshake: true, device_id: 'RIG-1', firmware: '3.0.1', chip: 'ESP32-S3', transport: { kind: 'wifi', remote: '192.168.1.50' }, session_active: true, drive: 'IDLE',
  ota: { cap: 1, run: 'ota_0', psz: 3342336, pend: 0, last: '', lver: '', blk: '' }, profile: '', profile_label: 'production', build: { src: 'abcdef0123456789', build: 'b', elf: 'e', ts_unix: 1 }, telemetry_fresh: true, readings: {} };
const METHODS = { ota: { available: true, why: [] }, usb: { available: false, why: ['no serial port'] }, recommended: 'ota' };
const STAGES = (...s) => s.map((x, i) => ({ state: x, at: 1762190000 + i * 4, detail: 'FIXTURE' }));
const RUNNING = { id: 'job1', kind: 'build_flash', state: 'TRANSFERRING', version: '3.1.0', method: 'ota', device_id: 'RIG-1', env: 'esp32s3_uart_wireless', progress: 57.4, detail: 'the board is downloading the image: 548864 of 956016 bytes', created_at: 1762190000, requested_by: 'reviewer',
  stages: STAGES('SAVING', 'COMPILING', 'SIGNING', 'VERIFYING', 'TRANSFERRING') };
const DONE = { ...RUNNING, state: 'DONE', progress: null, detail: '', finished_at: 1762190090, duration_s: 90, stages: STAGES('SAVING', 'COMPILING', 'SIGNING', 'VERIFYING', 'TRANSFERRING', 'RESTARTING', 'VALIDATING', 'DONE'),
  result: { outcome: 'INSTALLED_VERIFIED', version: '3.1.0', previous: '3.0.1', identity: { source_matches: true, authenticated: true }, essential: { telemetry_fresh: true, drive_idle: true } } };
const FAILED = { id: 'job2', kind: 'build', state: 'FAILED', version: '3.1.1', env: 'esp32s3_uart_wireless', created_at: 1762190000, finished_at: 1762190050, duration_s: 50, error: 'COMPILE_FAILED: 1 error', detail: '', requested_by: 'reviewer',
  stages: STAGES('SAVING', 'COMPILING', 'FAILED'), logs: ['Processing esp32s3_uart_wireless', 'Compiling .pio/build/esp32s3_uart_wireless/src/main.cpp.o', "src/main.cpp:12:5: error: 'motor_cfg' was not declared in this scope", 'src/main.cpp:30:9: warning: unused variable "x"'],
  diagnostics: [{ file: 'src/main.cpp', line: 12, col: 5, severity: 'error', message: "'motor_cfg' was not declared in this scope" }, { file: 'src/main.cpp', line: 30, col: 9, severity: 'warning', message: 'unused variable "x"' }] };
const row = (o) => ({ name: o.version, recovered: false, installed: false, source: 'built', built_at: 1762100000, uploaded_at: null, at: 1762100000, size: 956016, sha256: 'a'.repeat(64), profile: '', profile_label: 'production', deployable: true, signature: 'VERIFIED', checks: CHECKS,
  source_hash: 'c'.repeat(64), build_env: 'esp32s3_uart_wireless', workspace_revision: 3, changed_files: ['src/main.cpp'], built_by: 'reviewer', build_seconds: 61, attempts: [], last_result: null, restore: { available: false, kind: null, why: [], label: '' }, ...o });
const HISTORY = { installed: { version: '3.0.1', source_hash: null, release_id: 'r1', listed: true, connected: true, device_id: 'RIG-1' }, rows: [
  row({ id: 'r3', version: '3.1.0', status: 'BUILT', at: 1762190000, restore: { available: true, kind: 'reinstall', why: [], label: 'Reinstall the stored image (verified, then transferred again)' } }),
  row({ id: 'r1', version: '3.0.1', status: 'INSTALLED', installed: true, at: 1762100000, attempts: [{ id: 'j', kind: 'flash', method: 'ota', result: 'INSTALLED_VERIFIED', state: 'DONE', at: 1762100100, device: 'RIG-1', from_version: '3.0.0', reason: '', identity: { source_matches: true } }], last_result: 'INSTALLED_VERIFIED' }),
  row({ id: 'r0', version: '3.0.0', status: 'PREVIOUS', at: 1762000000, recovered: true, attempts: [{ id: 'k', kind: 'restore', method: 'ota', result: 'INSTALLED_VERIFIED', state: 'DONE', at: 1762000100, device: 'RIG-1', from_version: '2.9.0', reason: '', identity: null }],
    restore: { available: true, kind: 'slot', why: [], label: 'Switch to the previous slot (rollback supported by the bootloader)' } }),
  row({ id: 'r9', version: '2.9.0', status: 'UPLOADED', source: 'uploaded', build_env: null, source_hash: null, workspace_revision: null, changed_files: [], at: 1761900000, restore: { available: true, kind: 'reinstall', why: [], label: 'Reinstall the stored image (verified, then transferred again)' } }),
  row({ id: 'r8', version: '3.0.5', status: 'FAILED', at: 1761950000, attempts: [{ id: 'm', kind: 'flash', method: 'usb', result: 'FAILED', state: 'FAILED', at: 1761950100, device: 'RIG-1', from_version: '3.0.1', reason: 'USB_WRITE_FAILED: the write was not completed', identity: null }], last_result: 'FAILED' }),
] };

const scenes = [
  ['update-running', 'Update Firmware', { status: { active: [RUNNING] }, job: RUNNING }],
  ['update-verified', 'Update Firmware', { status: { active: [DONE] }, job: DONE }],
  ['editor-problems', 'Code Editor', { status: { active: [FAILED] }, job: FAILED, open: true }],
  ['history', 'History', { status: { active: [] }, job: DONE }],
];

const browser = await chromium.launch({ executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const writes = []; const errors = []; const results = [];
try {
  for (const theme of ['light', 'dark']) {
    for (const [name, tab, sc] of scenes) {
      const page = await browser.newPage();
      page.on('pageerror', (e) => errors.push({ name, theme, message: e.message }));
      await page.route('**/api/**', async (route) => {
       try {
        const req = route.request(); const url = new URL(req.url()); const p = url.pathname.replace('/api/torqva', '');
        if (req.method() !== 'GET') { writes.push({ method: req.method(), url: req.url() }); await route.abort(); return; }
        const json = (b) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(b) });
        if (p === '/firmware/status') {
          const real = await (await route.fetch()).json();
          return json({ ...real, device: DEVICE, methods: METHODS, signing: { state: 'READY', ready: true, detail: 'FIXTURE' }, infrastructure: { ...real.infrastructure, torqva: { available: true, version: '6.1.16' } },
            installed_release: { id: 'r1', version: '3.0.1', build_env: 'esp32s3_uart_wireless' }, ...sc.status });
        }
        if (p === '/firmware/history') return json(HISTORY);
        if (p.startsWith('/firmware/jobs/')) return json(sc.job);
        if (p === '/firmware/releases') return json({ releases: [], config: {} });
        return route.continue();
       } catch { /* the page was closed while a poll was in flight */ }
      });
      await page.addInitScript(([t]) => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', t); localStorage.setItem('torqva.navgroups', '[]'); }, [theme]);
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.goto(base);
      await page.waitForSelector('main .tq-view', { timeout: 30000 });
      await page.goto(`${base}/#/firmware`);
      await page.waitForSelector('main h2:visible', { timeout: 30000 });
      await page.getByRole('tab', { name: new RegExp(`^${tab}`) }).click();
      await page.waitForTimeout(tab === 'Code Editor' ? 4000 : 1200);
      if (sc.open) { await page.getByTestId('fw-bottom-toggle').click(); await page.waitForTimeout(800); }
      for (const [w, h] of SIZES) {
        await page.setViewportSize({ width: w, height: h });
        await page.waitForTimeout(300);
        const layout = await page.evaluate(() => {
          const main = document.querySelector('main');
          const clipped = [...main.querySelectorAll('.tq-card, .fw-hrow, .fw-toolbar')].filter((n) => n.scrollWidth - n.clientWidth > 2).map((n) => n.className);
          return { overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth, clipped };
        });
        const file = `${name}_${theme}_${w}x${h}.png`;
        await page.screenshot({ path: evidenceFile(path.join(out, file)), fullPage: false });
        results.push({ file, ...layout });
      }
      await page.unrouteAll({ behavior: 'ignoreErrors' });
      await page.close();
    }
  }
} finally { await browser.close(); }
fs.writeFileSync(evidenceFile(path.join(out, 'results.json')), JSON.stringify({ results, errors, writes }, null, 1));
const bad = results.filter((r) => r.overflowX > 0 || r.clipped.length);
console.log(`${results.length} captures, ${bad.length} with layout problems, ${errors.length} page errors, ${writes.length} blocked writes`);
bad.forEach((r) => console.log(' ', r.file, r.overflowX, r.clipped.join(',')));
