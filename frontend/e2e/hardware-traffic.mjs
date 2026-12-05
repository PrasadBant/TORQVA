// Measures the network traffic of the Hardware Manager tabs in a real browser: for each tab, every /api/torqva response during a fixed window, grouped by path,
// with request count, total decoded bytes and the median gap between requests. Read-only (opens pages, sends no write).
//   TORQVA_URL=http://127.0.0.1:5181/ WINDOW_S=60 OUT=traffic.json node e2e/hardware-traffic.mjs
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { evidenceFile } from './evidence.mjs';

const URL = process.env.TORQVA_URL || 'http://127.0.0.1:5181/';
const WINDOW = Number(process.env.WINDOW_S || 60) * 1000;
const OUT = process.env.OUT ? evidenceFile(path.resolve(process.env.OUT)) : '';
const TABS = (process.env.TABS || 'connections,hardware,configuration/pins,diagnostics').split(',');
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
const result = {};
for (const tab of TABS) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  const rows = [];
  let t0 = 0;
  page.on('response', async (r) => {
    const u = r.url();
    if (!u.includes('/api/torqva/') || !t0) return;
    let bytes = 0;
    try { bytes = (await r.body()).length; } catch { /* aborted */ }
    rows.push({ path: new globalThis.URL(u).pathname.replace('/api/torqva', '').split('?')[0], t: Date.now() - t0, bytes, status: r.status() });
  });
  const cdp = await ctx.newCDPSession(page);
  await cdp.send('Performance.enable');
  const metric = async () => Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map((m) => [m.name, m.value]));
  await page.addInitScript(() => { window.__long = 0; try { new PerformanceObserver((l) => { window.__long += l.getEntries().length; }).observe({ entryTypes: ['longtask'] }); } catch { /* unsupported */ } });
  await page.goto(`${URL}#/device/${tab}`);
  await page.waitForSelector('[data-testid^="hw-"]', { timeout: 30000 });
  await page.waitForTimeout(2500);                     // let the first loads finish; the window then measures steady state only
  t0 = Date.now();
  rows.length = 0;
  const m0 = await metric();
  const long0 = await page.evaluate(() => window.__long || 0);
  await page.waitForTimeout(WINDOW);
  const m1 = await metric();
  const long1 = await page.evaluate(() => window.__long || 0);
  const cpu = { main_thread_busy_pct: +(((m1.TaskDuration - m0.TaskDuration) / (WINDOW / 1000)) * 100).toFixed(2), script_ms: Math.round((m1.ScriptDuration - m0.ScriptDuration) * 1000),
                layout_ms: Math.round((m1.LayoutDuration - m0.LayoutDuration) * 1000), long_tasks: long1 - long0, dom_nodes: m1.Nodes, js_heap_mb: +(m1.JSHeapUsedSize / 1048576).toFixed(1) };
  const by = {};
  for (const r of rows) (by[r.path] ||= []).push(r);
  const summary = {};
  for (const [p, list] of Object.entries(by)) {
    const gaps = list.slice(1).map((r, i) => r.t - list[i].t).sort((a, b) => a - b);
    summary[p] = { requests: list.length, bytes: list.reduce((a, r) => a + r.bytes, 0), per_response_bytes: Math.round(list.reduce((a, r) => a + r.bytes, 0) / list.length),
                   median_gap_ms: gaps.length ? gaps[Math.floor(gaps.length / 2)] : null, statuses: [...new Set(list.map((r) => r.status))] };
  }
  const total = rows.reduce((a, r) => a + r.bytes, 0);
  result[tab] = { cpu, window_s: WINDOW / 1000, requests: rows.length, bytes: total, bytes_per_s: Math.round(total / (WINDOW / 1000)), paths: summary };
  await ctx.close();
}
await browser.close();
if (OUT) fs.writeFileSync(OUT, JSON.stringify(result, null, 1));
for (const [tab, r] of Object.entries(result)) {
  console.log(`\n${tab}: ${r.requests} requests, ${r.bytes} B in ${r.window_s} s = ${r.bytes_per_s} B/s | main thread ${r.cpu.main_thread_busy_pct}% busy, script ${r.cpu.script_ms} ms, layout ${r.cpu.layout_ms} ms, long tasks ${r.cpu.long_tasks}, ${r.cpu.dom_nodes} DOM nodes`);
  for (const [p, s] of Object.entries(r.paths).sort((a, b) => b[1].bytes - a[1].bytes)) console.log(`  ${p.padEnd(34)} ${String(s.requests).padStart(3)} req  ${String(s.bytes).padStart(7)} B  ${String(s.per_response_bytes).padStart(6)} B/resp  gap ${s.median_gap_ms} ms  ${s.statuses}`);
}
