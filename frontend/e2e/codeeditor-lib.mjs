// Shared helpers for the Code Editor browser specs (codeeditor-stage-hash.e2e.mjs, codeeditor-features.e2e.mjs).
// Starts an ISOLATED stack (backend on 8013, Vite on 5182, every state file in a temp dir, throw-away signing key) as child processes whose PIDs it records, signs in,
// hashes text the way the contract defines (SHA-256 of the LF-normalised UTF-8), and prints a PASS / FAIL / PENDING report (non-zero exit on any FAIL).
//   CE_REUSE=1 BASE_URL=http://127.0.0.1:5182 API_URL=http://127.0.0.1:8013/api/torqva CE_FW_DIR=<TORQVA_FIRMWARE_DIR>   use a stack that is already running
// It never touches the owner's stack (8000 / 5173 / 8443): the ports are refused.
import { chromium } from 'playwright-core';
import { spawn, spawnSync } from 'child_process';
import crypto from 'crypto';
import fs from 'fs';
import http from 'http';
import os from 'os';
import path from 'path';
import { fileURLToPath } from 'url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const FRONTEND = path.resolve(HERE, '..');
export const REPO = path.resolve(FRONTEND, '..');
export const SCRATCH = process.env.CE_SCRATCH || 'C:/Users/vishu/AppData/Local/Temp/claude/s/554572944757/scratchpad';
export const SHOTS = path.join(SCRATCH, 'codeeditor-shots');
export const TOKEN = process.env.TORQVA_TOKEN || 'torqva-local-dev-token';
export const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
export const API_PORT = Number(process.env.CE_API_PORT || 8013);
export const UI_PORT = Number(process.env.CE_UI_PORT || 5182);
const FORBIDDEN = new Set([8000, 5173, 8443]);
if (FORBIDDEN.has(API_PORT) || FORBIDDEN.has(UI_PORT)) { console.error('refusing to use the owner\'s ports'); process.exit(2); }
export const BASE_URL = process.env.BASE_URL || `http://127.0.0.1:${UI_PORT}`;
export const API_URL = process.env.API_URL || `http://127.0.0.1:${API_PORT}/api/torqva`;
export const PID_FILE = path.join(SCRATCH, `codeeditor-pids-${API_PORT}.json`);

// ------------------------------------------------------------------------------------------------ hashing (the contract's definition)
export const lf = (t) => String(t).replace(/\r\n/g, '\n');
export const sha256 = (t) => crypto.createHash('sha256').update(Buffer.from(lf(t), 'utf8')).digest('hex');
export const bytesOf = (t) => Buffer.byteLength(lf(t), 'utf8');
export const linesOf = (t) => lf(t).split('\n').length;   // the backend's and Monaco's count: the empty last line counts (1,175 for src/main.cpp, which `wc -l` reports as the owner's 1,174)
export const statsOf = (t) => ({ bytes: bytesOf(t), lines: linesOf(t), sha: sha256(t).slice(0, 12), full: sha256(t) });
export const fmt = (s) => (s ? `${s.bytes}B/${s.lines}L/${s.sha}` : 'n/a');

// ------------------------------------------------------------------------------------------------ the isolated stack
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
export { sleep };
const httpGet = (url, headers = {}) => new Promise((res) => {
  const q = http.get(url, { headers, timeout: 3000 }, (r) => { r.resume(); res(r.statusCode); });
  q.on('error', () => res(0)); q.on('timeout', () => { q.destroy(); res(0); });
});
const taskkill = (pid) => { try { spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore' }); } catch { /* already gone */ } };

export const stack = { procs: [], tempDir: null, fwDir: null, started: false, logs: [] };

function spawnVite() {
  const venv = { ...process.env, TORQVA_VITE_PROXY_TARGET: `http://127.0.0.1:${API_PORT}` }; delete venv.VITE_TORQVA_DEV_TOKEN;
  const vite = spawn(process.execPath, [path.join(FRONTEND, 'node_modules/vite/bin/vite.js'), '--port', String(UI_PORT), '--host', '127.0.0.1', '--strictPort'], { cwd: FRONTEND, env: venv, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
  stack.procs = stack.procs.filter((p) => p.name !== 'vite'); stack.procs.push({ name: 'vite', pid: vite.pid, proc: vite });
  vite.stdout.on('data', (d) => stack.logs.push(d.toString())); vite.stderr.on('data', (d) => stack.logs.push(d.toString()));
  fs.writeFileSync(PID_FILE, JSON.stringify(stack.procs.map((p) => ({ name: p.name, pid: p.pid }))));
}
/** The Vite dev server has exited silently mid-run on this machine before (e2e/README.md): restart our own one if it is gone. Never touches a reused stack. */
export async function ensureUi() {
  if (process.env.CE_REUSE === '1' || !stack.started) return;
  if (await httpGet(BASE_URL + '/') === 200) return;
  console.log('         (the Vite dev server was gone: restarting our own on ' + UI_PORT + ')');
  spawnVite();
  for (let i = 0; i < 60; i++) { if (await httpGet(BASE_URL + '/') === 200) return; await sleep(1000); }
}
export async function startStack({ simulated = false, extraBackendArgs = [] } = {}) {
  if (process.env.CE_REUSE === '1') { stack.fwDir = process.env.CE_FW_DIR || null; return stack; }
  if (await httpGet(`http://127.0.0.1:${API_PORT}/api/health`) === 200) throw new Error(`port ${API_PORT} already has a backend: stop it (or set CE_REUSE=1)`);
  const env = { ...process.env, PYTHONUTF8: '1' };
  const args = [path.join(REPO, 'scripts/development/code_editor_review_env.py'), '--port', String(API_PORT), '--ui-port', String(UI_PORT), ...(simulated ? ['--simulated-board'] : []), ...extraBackendArgs];
  const be = spawn('python', args, { cwd: REPO, env, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
  stack.procs.push({ name: 'backend', pid: be.pid, proc: be });
  const onOut = (d) => { const s = d.toString(); stack.logs.push(s); const m = s.match(/isolated state: (.+)/); if (m) stack.tempDir = m[1].trim(); const f = s.match(/TORQVA_FIRMWARE_DIR=(.+)/); if (f) stack.fwDir = f[1].trim(); };
  be.stdout.on('data', onOut); be.stderr.on('data', onOut);
  fs.mkdirSync(SCRATCH, { recursive: true });
  spawnVite();
  stack.started = true;
  for (let i = 0; i < 180; i++) {
    if (await httpGet(`http://127.0.0.1:${API_PORT}/api/health`) === 200 && await httpGet(BASE_URL + '/') === 200) return stack;
    if (be.exitCode !== null) throw new Error('backend exited: ' + stack.logs.join('').slice(-1500));
    await sleep(1000);
  }
  throw new Error('stack did not become ready: ' + stack.logs.join('').slice(-1500));
}

/** Kill OUR backend and start it again on the same state directory (the saved revisions, key and release library must survive). */
export async function restartBackend({ simulated = true } = {}) {
  const be = stack.procs.find((p) => p.name === 'backend'); if (!be || !stack.tempDir) throw new Error('no own backend to restart');
  taskkill(be.pid); for (let i = 0; i < 30 && await httpGet(`http://127.0.0.1:${API_PORT}/api/health`) === 200; i++) await sleep(500);
  const args = [path.join(REPO, 'scripts/development/code_editor_review_env.py'), '--port', String(API_PORT), '--ui-port', String(UI_PORT), '--state-dir', stack.tempDir, ...(simulated ? ['--simulated-board'] : [])];
  const proc = spawn('python', args, { cwd: REPO, env: { ...process.env, PYTHONUTF8: '1' }, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
  proc.stdout.on('data', (d) => stack.logs.push(d.toString())); proc.stderr.on('data', (d) => stack.logs.push(d.toString()));
  stack.procs = stack.procs.filter((p) => p.name !== 'backend'); stack.procs.push({ name: 'backend', pid: proc.pid, proc });
  fs.writeFileSync(PID_FILE, JSON.stringify(stack.procs.map((p) => ({ name: p.name, pid: p.pid }))));
  for (let i = 0; i < 90; i++) { if (await httpGet(`http://127.0.0.1:${API_PORT}/api/health`) === 200) return; await sleep(1000); }
  throw new Error('backend did not come back');
}
export async function stopStack() {
  for (const p of stack.procs) taskkill(p.pid);
  await sleep(800);
  if (stack.started && stack.tempDir) { try { fs.rmSync(stack.tempDir, { recursive: true, force: true }); } catch { /* a file still locked: the OS temp cleaner takes it */ } }
  try { fs.rmSync(PID_FILE, { force: true }); } catch { /* */ }
  stack.procs = [];
}
const bye = () => { for (const p of stack.procs) taskkill(p.pid); };
process.on('exit', bye);
for (const sig of ['SIGINT', 'SIGTERM', 'SIGBREAK']) process.on(sig, () => { bye(); process.exit(130); });

// ------------------------------------------------------------------------------------------------ API (Node fetch: independent of the browser and Monaco)
export async function api(method, p, body, token = TOKEN) {
  const r = await fetch(API_URL + p, { method, headers: { Authorization: `Bearer ${token}`, ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) }, body: body !== undefined ? JSON.stringify(body) : undefined });
  const text = await r.text(); let json = null; try { json = JSON.parse(text); } catch { /* not JSON */ }
  return { status: r.status, json, text };
}
export const studioFile = (p, proj = 'torqva') => api('GET', `/firmware/studio/${proj}/file?path=${encodeURIComponent(p)}`);
export const studioTree = (proj = 'torqva') => api('GET', `/firmware/studio/${proj}/tree`);
export async function resetFile(p, proj = 'torqva') { return api('POST', `/firmware/studio/${proj}/reset`, { path: p }); }
export async function waitJob(id, until = (j) => ['DONE', 'FAILED', 'CANCELLED', 'ROLLED_BACK', 'INTERRUPTED'].includes(j.state), ms = 600000) {
  const t0 = Date.now(); let j = null;
  while (Date.now() - t0 < ms) { const r = await api('GET', `/firmware/jobs/${id}`); j = r.json; if (j && until(j)) return j; await sleep(1500); }
  return j;
}
export async function cancelActiveJobs() {
  const r = await api('GET', '/firmware/jobs'); const list = r.json?.jobs || r.json || [];
  for (const j of Array.isArray(list) ? list : []) if (j && !['DONE', 'FAILED', 'CANCELLED', 'ROLLED_BACK', 'INTERRUPTED'].includes(j.state)) await api('POST', `/firmware/jobs/${j.id}/cancel`, {});
  for (let i = 0; i < 30; i++) { const s = await api('GET', '/firmware/status'); if (!(s.json?.active || []).length) return; await sleep(1000); }
}

// ------------------------------------------------------------------------------------------------ the repository source
export const repoMain = () => fs.readFileSync(path.join(REPO, 'firmware/src/main.cpp'), 'utf8');
/** The repository file with exactly ONE line changed (a trailing comment on a statement line), so the expected text is known. */
export function oneLineChanged(text, tag) {
  const L = lf(text).split('\n');
  const i = L.findIndex((l, k) => k > 400 && /;\s*$/.test(l) && !/\/\/|\\$|"/.test(l) && l.length < 100);
  if (i < 0) throw new Error('no suitable line');
  L[i] = `${L[i]} // e2e:${tag}`;
  return { text: L.join('\n'), line: i + 1 };
}

// ------------------------------------------------------------------------------------------------ report
export class Report {
  constructor(title) { this.title = title; this.rows = []; }
  pass(n, x = '') { this.rows.push(['PASS', n, x]); console.log(`PASS     ${n} ${x}`); }
  fail(n, x = '') { this.rows.push(['FAIL', n, x]); console.log(`FAIL     ${n} ${x}`); }
  pending(n, x = '') { this.rows.push(['PENDING', n, x]); console.log(`PENDING  ${n}  (${x})`); }
  check(n, ok, x = '') { ok ? this.pass(n, x) : this.fail(n, x); return !!ok; }
  /** Run one independent test: a thrown error is a FAIL of this test only. */
  async test(name, fn) {
    const t0 = Date.now();
    try { await fn(this); } catch (e) { if (e && e.pending) this.pending(name, e.message); else this.fail(name, `threw: ${String(e && e.message || e).split('\n')[0].slice(0, 300)}`); }
    console.log(`         (${name}: ${((Date.now() - t0) / 1000).toFixed(1)} s)`);
  }
  finish(file) {
    const c = (k) => this.rows.filter((r) => r[0] === k).length;
    console.log(`\n${this.title}: ${c('PASS')} PASS, ${c('FAIL')} FAIL, ${c('PENDING')} PENDING of ${this.rows.length}`);
    if (file) { try { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, JSON.stringify(this.rows, null, 1)); } catch { /* */ } }
    return c('FAIL') ? 1 : 0;
  }
}
export const pending = (why) => { const e = new Error(why); e.pending = true; throw e; };

// ------------------------------------------------------------------------------------------------ browser
export async function launch({ width = 1440, height = 900, theme = 'light', mode = 'PHYSICAL', probe = true, clipboard = true } = {}) {
  const browser = await chromium.launch({ executablePath: CHROME, headless: true });
  return { browser, ...(await newContext(browser, { width, height, theme, mode, probe, clipboard })) };
}
export async function newContext(browser, { width = 1440, height = 900, theme = 'light', mode = 'PHYSICAL', probe = true, clipboard = true, token = TOKEN } = {}) {
  const ctx = await browser.newContext({ viewport: { width, height }, ...(clipboard ? { permissions: ['clipboard-read', 'clipboard-write'] } : {}) });
  if (clipboard) await ctx.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: new URL(BASE_URL).origin });
  await ctx.addInitScript(([m, t, pr]) => {
    try {
      if (!sessionStorage.getItem('ce-e2e')) {
        sessionStorage.setItem('ce-e2e', '1');
        localStorage.setItem('torqva.mode', m); localStorage.setItem('torqva.theme', t);
        for (const k of Object.keys(localStorage)) if (k.startsWith('torqva.firmware.drafts')) localStorage.removeItem(k);
      }
      if (pr) localStorage.setItem('torqva.fwprobe', '1');
    } catch { /* */ }
  }, [mode, theme, probe]);
  const page = await ctx.newPage();
  const errors = []; page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => { if (m.type() === 'error') errors.push('console: ' + m.text().slice(0, 200)); });
  return { ctx, page, errors, token };
}
export async function signIn(page, token = TOKEN) {
  await ensureUi();
  await page.goto(BASE_URL + '/#/firmware');
  const seen = await Promise.race([page.waitForSelector('[data-testid=fw-strip]', { timeout: 30000 }).then(() => 'in'), page.waitForSelector('input[type=password]', { timeout: 30000 }).then(() => 'form')]).catch(() => 'none');
  if (seen === 'form') { try { await page.fill('input[type=password]', token, { timeout: 3000 }); await page.click('button:has-text("Sign in")', { timeout: 3000 }); } catch { /* the dev token signed in */ } }
  await page.waitForSelector('[data-testid=fw-strip]', { timeout: 30000 });
}
export const tab = (page, name) => page.getByRole('tab', { name: new RegExp(`^${name}`) });
export async function openEditor(page, { file = 'src/main.cpp' } = {}) {
  await tab(page, 'Code Editor').click();
  await page.waitForSelector('.monaco-editor', { timeout: 45000 });
  await page.waitForFunction(() => document.querySelector('.monaco-editor .view-lines')?.textContent?.length > 20, null, { timeout: 30000 });
  if (file !== 'src/main.cpp') await openFile(page, file);
}
export async function openFile(page, p) {
  await page.click(`[data-testid="fw-open-${p}"]`);
  await page.waitForFunction((x) => document.querySelector('.fw-pathbar code')?.textContent === x, p, { timeout: 15000 });
  await sleep(300);
}
// Focus Monaco's input area directly: a click on .view-lines can be intercepted by the sticky-scroll overlay or the tab bar once the editor is scrolled.
export const focusEditor = async (page) => { await page.evaluate(() => { const ta = document.querySelector('.monaco-editor textarea.inputarea'); if (ta) ta.focus(); }); await sleep(50); };
export const hasProbe = (page) => page.evaluate(() => !!window.__torqvaFwProbe);
const toText = (v) => { if (v == null) return null; if (typeof v === 'string') return v; if (typeof v.getValue === 'function') return v.getValue(); if (typeof v.text === 'string') return v.text; if (typeof v.value === 'string') return v.value; return null; };
const idOf = (o) => (o && typeof o.bytes === 'number' ? { bytes: o.bytes, lines: o.lines, sha: String(o.sha256 || '').slice(0, 12), full: o.sha256 } : null);
/** window.__torqvaFwProbe.model(path): the identity (bytes, lines, sha256) of the live Monaco model, or null when the probe is absent / the file has no model. */
export async function probeIdent(page, which, p) { return idOf(await page.evaluate(([w, x]) => { const pr = window.__torqvaFwProbe; return pr && typeof pr[w] === 'function' ? pr[w](x) : null; }, [which, p])); }
export const probeModel = (page, p) => probeIdent(page, 'model', p);
export const probeState = (page, p) => probeIdent(page, 'state', p);
export const probePayloads = (page) => page.evaluate(() => (window.__torqvaFwProbe?.payloads || []).map((x) => ({ ...x })));
export const probeReconciled = (page) => page.evaluate(() => window.__torqvaFwProbe?.reconciled ?? null);
/** The status bar (fw-stat-*, fw-saved-*) as numbers: the identity the user sees. */
export async function statusBar(page) {
  const t = async (id) => (await page.locator(`[data-testid=${id}]`).first().textContent({ timeout: 3000 }).catch(() => null));
  const bytes = await t('fw-stat-bytes'); if (bytes == null) return null;
  return { bytes: Number(bytes), lines: Number((await t('fw-stat-lines'))), sha: (await t('fw-stat-sha')) || '', savedBytes: await t('fw-saved-bytes'), savedSha: await t('fw-saved-sha'), state: await page.locator('[data-testid=fw-status]').first().getAttribute('data-state') };
}
/** The active file's model text WITHOUT the probe: select all and copy out through the clipboard (Monaco copies the model's own text). Changes the selection, nothing else. */
export async function copyOutModel(page) {
  await focusEditor(page); await page.keyboard.press('Control+A'); await page.keyboard.press('Control+C'); await sleep(150);
  return page.evaluate(() => navigator.clipboard.readText());
}
export async function modelText(page) { return { text: await copyOutModel(page), via: 'copy-out' }; }

/** Put `text` on the clipboard; Ctrl+A then Ctrl+V into the focused editor. */
export async function pasteViaClipboard(page, text) {
  await page.evaluate((t) => navigator.clipboard.writeText(t), text);
  const back = await page.evaluate(() => navigator.clipboard.readText());
  await focusEditor(page); await page.keyboard.press('Control+A'); await page.keyboard.press('Control+V');
  return back;
}
/** Dispatch a real `paste` ClipboardEvent with a DataTransfer on Monaco's input area (select all first). */
export async function pasteViaEvent(page, text) {
  await focusEditor(page); await page.keyboard.press('Control+A');
  await page.evaluate((t) => {
    const ta = document.querySelector('.monaco-editor textarea.inputarea') || document.activeElement;
    ta.focus();
    const dt = new DataTransfer(); dt.setData('text/plain', t);
    ta.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
  }, text);
}
export async function pasteViaInsertText(page, text) { await focusEditor(page); await page.keyboard.press('Control+A'); await page.keyboard.insertText(text); }

export const overflowPx = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
export async function shot(page, name) { fs.mkdirSync(SHOTS, { recursive: true }); const f = path.join(SHOTS, name.endsWith('.png') ? name : name + '.png'); await page.screenshot({ path: f }); return f; }
/** Record every PUT .../files the page sends (the API payload stage). */
export function recordPuts(page) {
  const puts = [];
  page.on('request', (r) => { if (r.method() === 'PUT' && /\/firmware\/studio\/[^/]+\/files$/.test(new URL(r.url()).pathname)) { let b = null; try { b = JSON.parse(r.postData() || 'null'); } catch { /* */ } puts.push({ at: Date.now(), body: b, raw: r.postData() }); } });
  return puts;
}
