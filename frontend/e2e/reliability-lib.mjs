// Shared by the reliability browser scripts: the production build on :5251 (static files + a proxy that keeps the Host header, so the WebSocket origin check
// passes) and an isolated, software-only backend on :8052 (scripts/testing/reliability/isolated_backend.py: throw-away storage, writes to real data refused).
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
export const ATTACHED = Number(process.env.ATTACH_PORT || 0);               // use the isolated backend of a running endurance.py instead of starting one
export const UI_PORT = 5251, API_PORT = ATTACHED || 8052, TOKEN = 'reliability-run-token';
export const UI = `http://127.0.0.1:${UI_PORT}`, API = `http://127.0.0.1:${API_PORT}/api/torqva`;
export const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
export const sockets = new Set();
export const stateDirs = [];
export const violations = () => stateDirs.map((d) => path.join(d, 'violations.log')).filter((f) => fs.existsSync(f)).map((f) => fs.readFileSync(f, 'utf8'));

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png', '.ttf': 'font/ttf', '.woff2': 'font/woff2', '.wasm': 'application/wasm' };
export async function startUi(dir) {
const DIST = path.resolve(dir);                                            // forward slashes would defeat the containment check below
const ui = http.createServer((req, res) => {
  if (req.url.startsWith('/api')) {
    const up = http.request({ host: '127.0.0.1', port: API_PORT, path: req.url, method: req.method, headers: req.headers }, (r) => { res.writeHead(r.statusCode, r.headers); r.pipe(res); });
    up.on('error', () => res.destroy());                                  // backend down: the browser sees a network failure, as with a dead same-origin server
    req.pipe(up); return;
  }
  const rel = decodeURIComponent(req.url.split('?')[0]);
  let file = path.join(DIST, rel === '/' ? 'index.html' : rel);
  if (!file.startsWith(DIST) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) file = path.join(DIST, 'index.html');
  res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
  fs.createReadStream(file).pipe(res);
});
ui.on('upgrade', (req, sock, head) => {
  const up = net.connect(API_PORT, '127.0.0.1', () => {
    up.write(`${req.method} ${req.url} HTTP/1.1\r\n${Object.entries(req.headers).map(([k, v]) => `${k}: ${v}`).join('\r\n')}\r\n\r\n`);
    if (head.length) up.write(head);
    up.pipe(sock); sock.pipe(up);
  });
  sockets.add(sock); sockets.add(up);
  for (const s of [sock, up]) { s.on('error', () => {}); s.on('close', () => { sock.destroy(); up.destroy(); sockets.delete(s); }); }
});
  await new Promise((r, j) => { ui.once('error', j); ui.listen(UI_PORT, '127.0.0.1', r); });
  return { close: () => { for (const s of sockets) s.destroy(); ui.close(); } };
}

let backend = null;
export async function startBackend() {
  if (ATTACHED) {
    if ([8000, 8012].includes(ATTACHED)) throw new Error('refusing to attach to the owner\'s backend');
    const r = await fetch(`${API}/me`, { headers: { Authorization: `Bearer ${TOKEN}` } });
    if (!r.ok) throw new Error(`no isolated backend on ${ATTACHED} (HTTP ${r.status})`);           // only isolated_backend.py knows this token
    return;
  }
  const state = fs.mkdtempSync(path.join(os.tmpdir(), 'torqva-rel-ui-'));
  stateDirs.push(state);
  const log = fs.openSync(path.join(state, 'backend.log'), 'a');
  backend = spawn(process.env.PYTHON || 'python', [path.join(REPO, 'scripts', 'testing', 'reliability', 'isolated_backend.py'), '--port', String(API_PORT), '--state', state], { env: { ...process.env, PYTHONUTF8: '1' }, stdio: ['ignore', log, log] });
  for (let i = 0; i < 240; i++) {
    if (backend.exitCode !== null) throw new Error(`backend exited ${backend.exitCode}; see ${state}/backend.log`);
    try { const r = await fetch(`${API}/me`, { headers: { Authorization: `Bearer ${TOKEN}` } }); if (r.ok) return; } catch { /* not up yet */ }
    await sleep(500);
  }
  throw new Error('backend did not start');
}
export async function stopBackend() {
  if (!backend || backend.exitCode !== null) return;
  const gone = new Promise((r) => backend.once('exit', r));
  backend.kill();                                                           // only the process this script started
  await gone;
}
export const call = async (method, p, b) => { const r = await fetch(`${API}${p}`, { method, headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' }, body: b && JSON.stringify(b) }); return r.status; };
