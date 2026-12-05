// Layout check of the Wi-Fi provisioning history on the Connections tab: row height (spec: 44-64 px), no horizontal overflow, the long-error case, and the expanded row.
//   BASE_URL=http://127.0.0.1:5181 node e2e/hardware-history-rows.mjs <outdir>
// The isolated review backend has no provisioning history, so this script answers GET /provisioning/history with SYNTHETIC rows (the fields the page reads, one with a very
// long error). They exist only to measure layout; nothing about them is a record of a real event. Every other request is passed through; no write is ever sent.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { evidenceDir, evidenceFile } from './evidence.mjs';

const base = process.env.BASE_URL || 'http://127.0.0.1:5181';
const out = path.resolve(process.argv[2] || path.join(process.env.TEMP || '.', 'history_rows'));
evidenceDir(out);
const now = Math.floor(Date.now() / 1000);
const LONG = 'The ESP32-S3 joined the new network but the host computer could not reach it at 192.168.43.57 within 20 seconds; the connection was rolled back to the previous working network and the saved credentials were left unchanged. Check that the laptop and the board are on the same 2.4 GHz network, that client isolation is off on the access point, and that no VPN is capturing the local subnet, then try again.';
const jobs = [
  { id: 'a1', kind: 'network_switch', state: 'COMMITTED', ssid: 'Workshop', detail: 'Switched to Workshop. The board answered on the new network and the old one was released.', created_at: now - 300 },
  { id: 'a2', kind: 'network_switch', state: 'ROLLED_BACK', ssid: 'Hotspot-Long-Network-Name-For-Layout', detail: LONG, created_at: now - 3600 },
  { id: 'a3', kind: 'usb_provisioning', state: 'PAIRED_WIRELESS', ssid: 'Workshop', detail: 'Credentials stored over USB and the wireless link paired.', created_at: now - 7200 },
  { id: 'a4', kind: 'network_switch', state: 'FAILED', ssid: 'Guest', detail: 'Authentication failed.', created_at: now - 86400 },
  { id: 'a5', kind: 'usb_provisioning', state: 'INTERRUPTED', ssid: 'Workshop', detail: 'The USB cable was unplugged during provisioning.', created_at: now - 90000 },
  { id: 'a6', kind: 'network_switch', state: 'COMMITTED', ssid: 'Workshop', detail: 'Switched to Workshop.', created_at: now - 172800 },
  { id: 'a7', kind: 'network_switch', state: 'FAILED', ssid: 'Cafe', detail: 'No access point named Cafe was found.', created_at: now - 259200 },
];
const browser = await chromium.launch({ executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const res = [];
for (const [w, h] of [[1366, 768], [1440, 900], [1920, 1080]]) {
  const page = await browser.newPage({ viewport: { width: w, height: h } });
  const writes = [];
  page.on('request', (r) => { if (r.method() !== 'GET') writes.push(`${r.method()} ${r.url()}`); });
  await page.route('**/provisioning/history*', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ jobs }) }));
  await page.addInitScript(() => { localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', 'light'); });
  await page.goto(`${base}/#/device/connections`);
  await page.waitForSelector('[data-testid="wifi-history-row"]', { timeout: 30000 });
  await page.waitForTimeout(600);
  const m = await page.evaluate(() => {
    const rows = [...document.querySelectorAll('[data-testid="wifi-history-row"]')].map((r) => Math.round(r.getBoundingClientRect().height * 10) / 10);
    const box = document.querySelector('[data-testid="wifi-history"]');
    return { rows, tableOverflowX: box.scrollWidth - box.clientWidth, pageOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth, viewAll: !!document.querySelector('[data-testid="wifi-history-all"]') };
  });
  await page.locator('[data-testid="wifi-history"]').screenshot({ path: evidenceFile(path.join(out, `history_collapsed_${w}x${h}.png`)) });
  await page.locator('[data-testid="wifi-history-details"]').nth(1).click();
  await page.waitForTimeout(300);
  const full = await page.evaluate(() => { const f = document.querySelector('[data-testid="wifi-history-full"]'); const b = document.querySelector('[data-testid="wifi-history"]'); return { fullTextShown: f ? f.textContent.length : 0, overflowX: b.scrollWidth - b.clientWidth }; });
  await page.locator('[data-testid="wifi-history"]').screenshot({ path: evidenceFile(path.join(out, `history_expanded_${w}x${h}.png`)) });
  await page.locator('[data-testid="wifi-history-all"]').click(); await page.waitForTimeout(300);
  const allRows = await page.locator('[data-testid="wifi-history-row"]').count();
  res.push({ viewport: `${w}x${h}`, ...m, shown: m.rows.length, minRowPx: Math.min(...m.rows), maxRowPx: Math.max(...m.rows), expanded: full, rowsAfterViewAll: allRows, nonGetRequests: writes });
  console.log(JSON.stringify(res[res.length - 1]));
  await page.close();
}
const ok = res.every((r) => r.shown === 5 && r.minRowPx >= 44 && r.maxRowPx <= 64 && r.pageOverflowX <= 0 && r.expanded.fullTextShown > 300 && r.rowsAfterViewAll === jobs.length && r.nonGetRequests.length === 0);
fs.writeFileSync(evidenceFile(path.join(out, 'history-rows.json')), JSON.stringify({ note: 'synthetic rows, layout measurement only', results: res }, null, 2));
console.log(ok ? 'PASS: 5 rows by default, every row 44-64 px, no overflow, full text on expand, all rows after View history, no writes' : 'FAIL (see rows above)');
await browser.close();
process.exit(ok ? 0 : 1);
