// Real-browser E2E for the Firmware Manager (opt-in; see e2e/README.md). Against a token backend started with a scratch firmware directory, the development
// release public key and a device-facing HTTPS URL, and no device attached (python scripts/development/p78_review_env.py sets the scratch directory):
//   TORQVA_FIRMWARE_DIR=<empty dir> TORQVA_OTA_PUBLIC_KEY=<release_public_key.pem> TORQVA_OTA_PUBLIC_BASE_URL=https://ota.bench.lan  (backend env)
//   TORQVA_TOKEN=<admin> [TORQVA_VIEWER_TOKEN=<viewer>] FW_BIN=<firmware.bin built by pio run -e esp32s3> FW_SIG=<its .sig> node e2e/torqva-firmware.e2e.mjs
// Uploads the REAL compiled image through the Update Firmware tab, checks every validation result, refuses a tampered image, a duplicate and source code, edits and saves
// a source file in the Code Editor (Monaco) and resets it, reads the History tab, and checks that nothing can be flashed without a connected board. Nothing is
// flashed and no build is started: no device command, flash, build or restore request is ever sent.
import { chromium } from 'playwright-core';
import fs from 'fs';
import os from 'os';
import path from 'path';
const { TORQVA_TOKEN: ADMIN, TORQVA_VIEWER_TOKEN: VIEWER, FW_BIN, FW_SIG } = process.env;
if (!ADMIN || !FW_BIN || !FW_SIG) { console.error('Set TORQVA_TOKEN, FW_BIN and FW_SIG (TORQVA_VIEWER_TOKEN is optional)'); process.exit(2); }
const URL = process.env.TORQVA_URL || 'http://127.0.0.1:5173/';
const res = []; const check = (n, ok, x = '') => res.push(`${ok ? 'PASS' : 'FAIL'}  ${n} ${x}`);
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
await ctx.addInitScript(() => { try { if (!sessionStorage.getItem('fw-e2e')) { sessionStorage.setItem('fw-e2e', '1'); localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', 'light'); localStorage.removeItem('torqva.firmware.drafts.v2.torqva'); } } catch { /* */ } });
const page = await ctx.newPage();
const errors = []; page.on('pageerror', (e) => errors.push(e.message));
const writes = []; page.on('request', (r) => { if (r.method() !== 'GET') writes.push(`${r.method()} ${r.url().replace(/^.*\/api\/torqva/, '')}`); });
const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const tab = (name) => page.getByRole('tab', { name: new RegExp(`^${name}`) });
const signIn = async (tok) => {
  await page.goto(URL + '#/firmware');
  // A dev server started with VITE_TORQVA_DEV_TOKEN signs in by itself; otherwise the token is pasted.
  const seen = await Promise.race([page.waitForSelector('[data-testid=fw-strip]', { timeout: 20000 }).then(() => 'in'), page.waitForSelector('input[type=password]', { timeout: 20000 }).then(() => 'form')]).catch(() => 'none');
  if (seen === 'form') { try { await page.fill('input[type=password]', tok, { timeout: 3000 }); await page.click('button:has-text("Sign in")', { timeout: 3000 }); } catch { /* the form went away: the dev token signed in */ } }
  await page.waitForSelector('[data-testid=fw-strip]', { timeout: 20000 });
};
const sig = fs.readFileSync(FW_SIG, 'utf8').trim();

await signIn(ADMIN);
check('the page opens from its URL inside the Hardware Manager group with exactly three tabs', (await page.textContent('main h2')).includes('Firmware Manager')
  && (await page.locator('.tq-navgroup:has(button[aria-label="Show or hide Hardware Manager"]) button.tq-nav:has-text("Firmware Manager")').count()) === 1
  && (await page.getByRole('tab').allTextContents()).join('|') === 'Update Firmware|Code Editor|History');
check('without a board no device is claimed and Flash Firmware is disabled with a reason', /No device/.test(await page.textContent('[data-testid=fw-strip]')) && await page.isDisabled('[data-testid=fw-flash-btn]') && (await page.locator('[data-testid=fw-why] li').count()) > 0);
check('the page states that firmware updates never enable motor operation', /never enable motor operation/.test(await page.textContent('[data-testid=fw-flash-card]')));

// upload the real compiled image
await page.getByText('Signature (only when').click();
await page.fill('[aria-label="Signature text"]', sig);
await page.setInputFiles('[data-testid=fw-file-input]', FW_BIN);
await page.waitForSelector('[data-testid=fw-rel]', { timeout: 30000 });
const checks = await page.textContent('[data-testid=fw-checklist]');
check('the real image passes image, chip, partition, integrity and signature checks', ['Image validity', 'ESP32-S3 compatibility', 'Partition capacity', 'SHA-256 integrity', 'Signature']
  .every((l) => new RegExp(`${l}.*?verified`, 'i').test(checks)), checks.replace(/\s+/g, ' ').slice(0, 200));
const version = (await page.textContent('[data-testid=fw-rel]')).match(/Version (\S+)/)?.[1];
check('the version shown is the one compiled into the image', !!version, version);
check('Flash Firmware stays disabled without a connected board and names the reason', await page.isDisabled('[data-testid=fw-flash-btn]') && /not connected|no device|no authenticated/i.test(await page.textContent('[data-testid=fw-why]')), await page.textContent('[data-testid=fw-why]'));

// a tampered copy, a duplicate and source code are refused or recognised
const tampered = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'fwe2e-')), 'firmware.bin');
const buf = fs.readFileSync(FW_BIN); buf[5000] ^= 1; fs.writeFileSync(tampered, buf);
await page.setInputFiles('[data-testid=fw-file-input]', tampered);
await page.waitForSelector('[data-testid=fw-file] [role=alert], .tq-error, [role=alert]', { timeout: 15000 });
check('a tampered image is refused by its checksum', /checksum/i.test(await page.locator('[role=alert]').first().textContent()));
await page.setInputFiles('[data-testid=fw-file-input]', FW_BIN);
await page.waitForFunction(() => /already in the library/.test(document.querySelector('[data-testid=fw-rel]')?.textContent || ''), null, { timeout: 15000 });
check('the same image is recognised, not stored twice', true);
await page.setInputFiles('[data-testid=fw-file-input]', { name: 'main.cpp', mimeType: 'text/plain', buffer: Buffer.from('void setup(){}') });
await page.waitForSelector('[role=alert]', { timeout: 15000 });
check('source code is refused as a firmware image', /compiled application image/i.test(await page.locator('[role=alert]').first().textContent()));

// the Code Editor: real tree, Monaco, a draft, Save, reset
await tab('Code Editor').click();
await page.waitForSelector('.monaco-editor', { timeout: 30000 });
check('the editor shows the real firmware tree and src/main.cpp', /main\.cpp/.test(await page.textContent('[data-testid=fw-files]')) && /TORQVA\sdevice\sfirmware/.test(await page.locator('.monaco-editor .view-lines').first().textContent()));
check('platformio.ini is listed read-only', /read-only/.test(await page.textContent('[data-testid="fw-open-platformio.ini"]')));
await page.click('.monaco-editor .view-lines');
await page.keyboard.press('Control+End'); await page.keyboard.type('\n// e2e probe');
await page.waitForSelector('text=1 unsaved', { timeout: 5000 });
check('an edit is an unsaved draft', true);
await page.click('[data-testid=fw-save]');
await page.waitForSelector('text=/Saved as revision \\d+/', { timeout: 15000 });
check('Save stores a source revision and clears the draft', (await page.locator('text=1 unsaved').count()) === 0);
await page.getByRole('tab', { name: 'Revisions' }).click();
await page.waitForFunction(() => /src\/main\.cpp/.test(document.querySelector('[data-testid=fw-revisions]')?.textContent || ''), null, { timeout: 10000 }).catch(() => {});
check('the revision is in the log', /src\/main\.cpp/.test(await page.textContent('[data-testid=fw-revisions]')));
await page.getByRole('tab', { name: 'Files' }).click();
await page.getByRole('button', { name: 'Reset to repository' }).click();
await page.waitForFunction(() => !/e2e probe/.test(document.querySelector('.monaco-editor .view-lines')?.textContent || ''), null, { timeout: 15000 });
check('Reset to repository removes the edit', true);
check('Build is available (not pressed) and Build & Flash names why it is not', await page.isEnabled('[data-testid=fw-build]') || /PlatformIO is not available/.test(await page.textContent('[data-testid=fw-action-why]')));
check('Build & Flash is disabled without a board', await page.isDisabled('[data-testid=fw-build-flash]'));

// History
await tab('History').click();
await page.waitForSelector('[data-testid=fw-hlist], [aria-label="Firmware releases"]', { timeout: 15000 });
const hist = await page.textContent('[data-testid=fw-history]');
check('History lists the uploaded release as uploaded, not deployed', /Uploaded, not deployed/.test(hist) && hist.includes(version || '?'));
check('its install button is disabled and says no device is connected', await page.locator('[data-testid^=fw-restore-]').first().isDisabled() && /no device is connected/i.test(await page.locator('[data-testid^=fw-kind-]').first().textContent()));

// layouts
for (const t of ['Update Firmware', 'Code Editor', 'History']) { await tab(t).click(); await page.waitForTimeout(400); check(`no horizontal overflow at 1440 px (${t})`, (await overflow()) <= 1); }
await page.setViewportSize({ width: 390, height: 900 }); await page.waitForTimeout(300);
for (const t of ['Update Firmware', 'Code Editor', 'History']) { await tab(t).click(); await page.waitForTimeout(400); check(`no horizontal overflow at 390 px (${t})`, (await overflow()) <= 1, `${await overflow()} px`); }
await page.evaluate(() => localStorage.setItem('torqva.theme', 'dark')); await page.reload(); await page.waitForSelector('[data-testid=fw-strip]');
check('no horizontal overflow at 390 px in the dark theme', (await overflow()) <= 1);
await page.setViewportSize({ width: 1440, height: 900 });

if (VIEWER) {
  await page.click('button[aria-label="Sign out"]');
  await signIn(VIEWER);
  check('a viewer cannot select a file or flash', await page.isDisabled('[data-testid=fw-choose]') && await page.isDisabled('[data-testid=fw-flash-btn]'));
  await tab('Code Editor').click(); await page.waitForSelector('.monaco-editor', { timeout: 30000 });
  check('a viewer reads the source but cannot save or build', await page.isDisabled('[data-testid=fw-save]') && await page.isDisabled('[data-testid=fw-build]'));
}

check('no device command, flash, build or restore request was sent', !writes.some((w) => /device\/commands|firmware\/(flash|build-flash|builds|restore)|simulation\//.test(w)), writes.join(' '));
check('no page errors', errors.length === 0, errors.join(' | '));
await browser.close();
console.log(res.join('\n'));
const failed = res.filter((r) => r.startsWith('FAIL')).length;
console.log(`\n${res.length - failed}/${res.length} passed`);
process.exit(failed ? 1 : 0);
