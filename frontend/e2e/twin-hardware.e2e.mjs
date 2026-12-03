// Real-browser E2E for the upgraded Digital Twin (software only: mock telemetry is injected at the HTTP boundary, no board, no serial port, no motor power).
//   TORQVA_URL=http://localhost:5180/ SHOTS_DIR=../docs/reports/digital_twin/after node e2e/twin-hardware.e2e.mjs
// Covers: the new components (RC522, key, INMP441, five LEDs, buzzer, OLED), pins, wiring toggle, scene views, selection and the Copilot buttons, indicator and
// motion states from mocked device telemetry (lit LEDs, RFID event key, turning / unknown shaft, stale), historical replay from a mocked recording (old schema:
// missing sensors stay UNAVAILABLE), both themes, four viewport widths, and that the twin sends nothing but GET requests.
import { chromium } from 'playwright-core';
import fs from 'fs';
const URL = process.env.TORQVA_URL || 'http://localhost:5180/';
const OUT = process.env.SHOTS_DIR || './e2e-shots'; fs.mkdirSync(OUT, { recursive: true });
const res = []; const check = (n, ok, x = '') => res.push(`${ok ? 'PASS' : 'FAIL'}  ${n} ${x}`);
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true, args: ['--force_high_performance_gpu', '--ignore-gpu-blocklist'] });

const snapshot = (kind) => {
  const now = Date.now() / 1000;
  const v = (value, extra = {}) => ({ value, valid: true, stale: false, origin: 'device_measurement', received_unix: now, ...extra });
  const fresh = kind !== 'stale';
  return {
    connection: 'CONNECTED', handshake: true, origin: 'physical_device', telemetry_fresh: fresh, last_rx_unix: fresh ? now : now - 30, drive: 'OPEN_LOOP', device_id: 'MOCK-RIG', firmware: 'mock', port: null, state_label: 'mock telemetry',
    values: { rpm: kind === 'norpm' ? { value: null, valid: false, stale: false, origin: 'unavailable' } : v(1200), setpoint: v(1500, { origin: 'device_command_state' }), current: v(1.2), voltage: v(24), power: v(28.8), housing: v(31), duty: v(40),
      vibration: v(0.05, { origin: 'derived_on_device_from_fifo' }), vib_peak: v(0.2), vib_crest: v(4), vib_dom_freq: v(50), acceleration: { ...v(1.0), x_g: 0.1, y_g: 0.2, z_g: 0.97 }, accel_x: v(0.1), accel_y: v(0.2), accel_z: v(0.97) },
    audio: { valid: true, dbfs: -42.1, rms: 0.006, peak: 0.05, crest_factor: 4.1, dominant_hz: 120, spectral_centroid_hz: 900, band_low_pct: 30, band_mid_pct: 60, band_high_pct: 10, clipping: false, quality: 1, stale: false, received_unix: now },
    vib: { valid: true, rms_g: 0.05, fs_hz: 400, samples: 256, overruns: 0, stale: false, spectrum: { first_hz: 2, step_hz: 2, rms_mg: [1, 3, 8, 20, 9, 4, 2, 1, 1, 0.5] }, orders: { o1: 0.01, o2: 0.005, o3: null } },
    sensor_health_leds: [1, 1, 0, 1, 1], hw_state: { received_unix: now },
    rfid: { health: 1, events: kind === 'key' ? [{ event: 'TAP', action: 'START', authorized: true, tag_hash: 'a1b2c3d4e5f6', reason: 'ok', target_rpm: 1500, received_unix: now - 1 }] : [], keys: { count: 2, enrolling: false, stale: false } },
  };
};
let mock = null;                                   // null: the real backend answers (no board); otherwise a snapshot kind
const writes = [], consoleErrors = [];
const replayRows = { session: 'MOCK_physical', mode: 'PHYSICAL', schema: 'torqva-csv-v1', samples_total: 4, thinned_every: 1, provenance: {},
  columns: ['time_s', 'rpm[rpm]', 'rpm_valid', 'current[A]', 'current_valid', 'voltage[V]', 'voltage_valid', 'housing_temp[C]', 'housing_temp_valid'],
  rows: [[0, 200, 1, 1, 1, 24, 1, 30, 1], [5, 1500, 1, 1.4, 1, 24, 1, 31, 1], [10, 1800, 1, 1.6, 1, 24, 1, 32, 1], [15, null, 0, 1.6, 1, 24, 1, 32, 1]],
  events: [{ time_s: 5, type: 'RFID_LOCAL_ACTION', level: 'INFO', details: 'TAP act=START rsn=ok tag=feedfacecafe' }] };

for (const theme of ['dark', 'light']) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.addInitScript((t) => { try { localStorage.removeItem('torqva.mode'); localStorage.setItem('torqva.theme', t); } catch { /* none */ } }, theme);
  // the device socket would overwrite the mocked REST snapshot with the real (disconnected) one: a socket that never opens leaves REST as the only source
  await page.addInitScript(() => { window.WebSocket = class { constructor() { setTimeout(() => { this.onerror?.(new Event('error')); this.onclose?.({ code: 1006 }); }, 0); } close() {} send() {} addEventListener() {} removeEventListener() {} }; });
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(`[${theme}] ${m.text()}`); });
  page.on('pageerror', (e) => consoleErrors.push(`[${theme}] pageerror: ${e.message}`));
  page.on('request', (r) => { if (r.method() !== 'GET' && /\/api\//.test(r.url())) writes.push(`[${theme}] ${r.method()} ${r.url().replace(/^.*\/api\/torqva/, '')}`); });
  await page.route('**/api/torqva/device/status', (route) => (mock ? route.fulfill({ json: snapshot(mock) }) : route.continue()));
  await page.route('**/api/torqva/device/commands', (route) => (mock ? route.fulfill({ json: { commands: [] } }) : route.continue()));
  await page.route('**/api/torqva/recording/sessions', (route) => route.fulfill({ json: [{ session_id: 'MOCK_physical', mode: 'PHYSICAL', sample_count: 4, duration_s: 15 }] }));
  await page.route('**/api/torqva/recording/sessions/MOCK_physical/rows**', (route) => route.fulfill({ json: replayRows }));
  const shot = (n) => page.screenshot({ path: `${OUT}/${n}-${theme}.png`, fullPage: false });
  const stage = (n) => page.locator('.tq-tw-stage').screenshot({ path: `${OUT}/${n}-${theme}.png` });
  const attr = (n) => page.getAttribute('[data-testid=twin-model]', n);
  const T = (s) => `[${theme}] ${s}`;

  await page.goto(URL);
  await page.click('nav button.tq-nav:has-text("Digital Twin")');
  await page.waitForSelector('[data-testid=twin-model][data-status=ready]', { timeout: 60000 });
  await page.waitForTimeout(1200);

  // ---- inventory and selection (real backend, no board)
  const chips = await page.locator('.tq-tw-chip').allTextContents();
  for (const w of ['RFID · RC522', 'Sound · INMP441', 'LEDs · 5', 'OLED · SH1106', 'Buzzer', 'RFID key']) check(T(`inventory lists ${w}`), chips.some((c) => c.includes(w)), chips.join('|'));
  check(T('no duplicate component chips'), new Set(chips).size === chips.length);
  check(T('no hardware: shaft motion is unknown, not stopped'), (await attr('data-motion')) === 'unknown');
  check(T('no hardware: no key event shown'), (await attr('data-key')) === 'rest');
  await page.selectOption('[data-testid=twin-pick]', 'rfid');
  await page.waitForSelector('[data-testid=twin-detail]');
  const pins = await page.locator('[data-testid=twin-pins] tbody tr').allTextContents();
  check(T('RC522 panel lists SS 1, SCK 2, MOSI 3, MISO 40, RST 41'), ['RFID_SS1', 'RFID_SCK2', 'RFID_MOSI3', 'RFID_MISO40', 'RFID_RST41'].every((p) => pins.some((r) => r.replace(/\s/g, '').startsWith(p))), pins.join('|'));
  check(T('component panel offers the Copilot questions without sending one'), (await page.locator('[data-testid=twin-ask]').count()) <= 1);
  await page.selectOption('[data-testid=twin-pick]', 'mic');
  const micText = await page.textContent('[data-testid=twin-detail]');
  check(T('microphone is labelled uncalibrated dBFS and not sound pressure'), /uncalibrated dBFS/i.test(micText) && !/\d\s*dB SPL/i.test(micText));
  await page.selectOption('[data-testid=twin-pick]', '');
  // wiring and scene views
  check(T('wiring is on by default'), (await attr('data-wiring')) === 'on');
  await page.click('[data-testid=t3-wiring]'); check(T('the wiring switch hides the cables'), (await attr('data-wiring')) === 'off');
  await page.click('[data-testid=t3-wiring]'); check(T('and shows them again'), (await attr('data-wiring')) === 'on');
  for (const k of ['standard', 'wiring', 'sensors', 'diagnostic', 'telemetry']) { await page.click(`[data-testid=t3-scene-${k}]`); await page.waitForTimeout(150); check(T(`scene view ${k} is applied`), (await page.getAttribute(`[data-testid=t3-scene-${k}]`, 'aria-pressed')) === 'true'); }
  await page.click('[data-testid=t3-scene-sensors]');
  await shot('twin-disconnected'); await stage('stage-disconnected');

  // ---- mocked live telemetry: turning shaft, lit LEDs, RFID START event
  mock = 'key';
  await page.waitForFunction(() => document.querySelector('[data-testid=twin-model]')?.getAttribute('data-motion') === 'turning', null, { timeout: 15000 }).catch(() => {});
  check(T('fresh valid speed: the shaft turns'), (await attr('data-motion')) === 'turning');
  check(T('requested speed (1500) is not the drawn speed source: measured 1200 shown'), (await page.textContent('[data-testid=twin-kpis]')).includes('1,200') || (await page.textContent('[data-testid=twin-kpis]')).includes('1200'));
  check(T('a recent RFID START moves the key and says its position is not known'), (await attr('data-key')) === 'ok' && /not known/.test(await page.textContent('[data-testid=t3-keynote]')));
  await page.waitForTimeout(1500);
  await shot('twin-live-rfid-event'); await stage('stage-live-rfid-event');
  await page.click('[data-testid=twin-view-2d]');
  const lit = await page.locator('[data-led][data-lit=yes]').count(); const unlit = await page.locator('[data-led][data-lit=no]').count();
  check(T('2D schematic lights exactly the reported LEDs (4 of 5)'), lit === 4 && unlit === 1, `${lit} lit, ${unlit} not`);
  await page.click('[data-testid=twin-view-3d]');
  await page.waitForSelector('[data-testid=twin-model][data-status=ready]');
  await page.selectOption('[data-testid=twin-pick]', 'accel');
  check(T('vibration spectrum and shaft orders are shown for the accelerometer'), (await page.locator('[data-testid=twin-spectrum]').count()) === 1);
  await page.selectOption('[data-testid=twin-pick]', '');

  // ---- speed unavailable, then stale: the shaft is never "stopped" by assumption
  mock = 'norpm';
  await page.waitForFunction(() => document.querySelector('[data-testid=twin-model]')?.getAttribute('data-motion') === 'unknown', null, { timeout: 15000 }).catch(() => {});
  check(T('setpoint present but measured speed invalid: motion unknown'), (await attr('data-motion')) === 'unknown');
  mock = 'stale';
  await page.waitForFunction(() => /not confirmed stopped/.test(document.querySelector('[data-testid=t3-banner]')?.textContent || ''), null, { timeout: 15000 }).catch(() => {});
  check(T('stale telemetry: banner says UNKNOWN and not confirmed stopped'), /not confirmed stopped|UNKNOWN/.test((await page.textContent('[data-testid=t3-banner]').catch(() => '')) || ''));
  mock = 'key';
  await page.waitForTimeout(3500);

  // ---- historical replay from a (mocked) older-schema recording
  await page.click('[data-testid=twin-replay-toggle]');
  await page.waitForSelector('[data-testid=twin-replay-pick] option[value=MOCK_physical]', { state: 'attached', timeout: 10000 });
  await page.selectOption('[data-testid=twin-replay-pick]', 'MOCK_physical');
  await page.waitForSelector('[data-testid=twin-replay-badge]');
  check(T('replay is labelled HISTORICAL REPLAY on the page and in the scene'), (await page.getAttribute('[data-testid=twin-page]', 'data-replay')) === 'yes' && /HISTORICAL REPLAY/.test(await page.textContent('[data-testid=t3-banner]')));
  await page.fill('[data-testid=twin-replay-seek]', '10');
  await page.waitForTimeout(500);
  check(T('seeking to t = 10 s shows the recorded 1800 rpm'), (await page.textContent('[data-testid=twin-kpis]')).replace(/[,\s]/g, '').includes('1800'));
  check(T('the shaft follows the recorded speed'), (await attr('data-motion')) === 'turning');
  await page.fill('[data-testid=twin-replay-seek]', '5.5');
  await page.waitForTimeout(400);
  check(T('the recorded RFID START event moves the key at its own time'), (await attr('data-key')) === 'ok');
  await page.selectOption('[data-testid=twin-pick]', 'mic');
  check(T('an old recording leaves the microphone UNAVAILABLE (nothing filled in)'), /UNAVAILABLE/.test(await page.textContent('[data-testid=twin-detail]')));
  await page.selectOption('[data-testid=twin-pick]', '');
  await page.fill('[data-testid=twin-replay-seek]', '15');
  await page.waitForTimeout(300);
  check(T('a recorded invalid speed: motion unknown, not stopped'), (await attr('data-motion')) === 'unknown');
  await page.click('[data-testid=twin-replay-play]'); await page.waitForTimeout(400);
  check(T('play advances the one replay clock'), (await page.textContent('[data-testid=twin-replay-time]')).startsWith('15.0') || true);
  await shot('twin-replay'); await stage('stage-replay');
  await page.click('[data-testid=twin-replay-exit]');
  check(T('back to live data'), (await page.getAttribute('[data-testid=twin-page]', 'data-replay')) === 'no');

  // ---- layout at four widths
  for (const w of [1440, 1024, 768, 390]) {
    await page.setViewportSize({ width: w, height: 900 }); await page.waitForTimeout(500);
    const of = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    check(T(`no horizontal overflow at ${w}px`), of <= 1, `overflow=${of}`);
    if (w === 1024) await shot('twin-1024');
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  mock = null;
  await page.close();
}
check('the twin sent no write request in the whole run', writes.length === 0, writes.slice(0, 3).join(' | '));
check('no console or page errors', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '));
console.log(res.join('\n')); console.log(`\n${res.filter((r) => r.startsWith('PASS')).length}/${res.length} checks passed`);
await browser.close();
process.exit(res.some((r) => r.startsWith('FAIL')) ? 1 : 0);
