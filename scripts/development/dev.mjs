// `npm run dev`: starts the TORQVA backend and the Vite dev server together.
// `npm run dev:sim` (this script with --sim): the software-only path. The backend never scans for, opens or unlocks a USB device, so nothing in this
// session can reach physical hardware; use it for development and automated checks.
// Access model of this launcher:
//  * Both servers listen on 127.0.0.1 by default, in every mode. The ESP32 never talks to them directly: it reaches the backend through the authenticated TLS
//    gateway (scripts/development/ota_https_gateway.py, --lan), which forwards only the device routes to the loopback backend.
//  * On loopback the app signs in automatically with a development token (TORQVA_DEV_TOKEN, or the well-known constant below when it is not set). The backend only
//    accepts that well-known constant when this launcher says so (TORQVA_ALLOW_PUBLIC_DEV_TOKEN), and the frontend ignores the token unless import.meta.env.DEV.
//  * To reach the app or API from another machine set TORQVA_BACKEND_BIND / TORQVA_FRONTEND_BIND to an address AND set TORQVA_DEV_TOKEN to a token of your own
//    (python -m torqva.access.auth prints a new one). The launcher refuses the well-known constant on a non-loopback bind, and it never hands a token to a
//    non-loopback frontend (the page would carry it to every client): the operator signs in with the token instead. Rotate by choosing a new token and restarting.
// Use `npm run dev:ui` to run only the frontend against your own backend.
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const repoDir = path.resolve(here, '..', '..');
const backendDir = path.join(repoDir, 'backend');
const frontendDir = path.join(repoDir, 'frontend');
const PUBLIC_DEV_TOKEN = 'torqva-local-dev-token';          // published in this repository: valid only when nothing but this machine can reach the servers
const isLoopback = (h) => h === '127.0.0.1' || h === 'localhost' || h === '::1';
const backendBind = process.env.TORQVA_BACKEND_BIND || '127.0.0.1';
const frontendBind = process.env.TORQVA_FRONTEND_BIND || '127.0.0.1';
const reachableFromNetwork = !isLoopback(backendBind) || !isLoopback(frontendBind);
const TOKEN = process.env.TORQVA_DEV_TOKEN || (reachableFromNetwork ? '' : PUBLIC_DEV_TOKEN);
if (!TOKEN || (reachableFromNetwork && TOKEN === PUBLIC_DEV_TOKEN)) {
  console.error(`TORQVA: the servers would listen on ${backendBind} (API) and ${frontendBind} (app), which other machines can reach, so they need a token of your own. ` +
    'Set TORQVA_DEV_TOKEN to a secret value (python -m torqva.access.auth prints one) or leave both binds on 127.0.0.1.');
  process.exit(2);
}
const usingPublicToken = TOKEN === PUBLIC_DEV_TOKEN;
const tokens = JSON.stringify([{ sha256: createHash('sha256').update(TOKEN).digest('hex'), user: 'local-dev', role: 'admin' }]);
const python = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const simOnly = process.argv.includes('--sim');
const lanMode = process.argv.includes('--lan');
const children = [];

// LAN mode: the address the board dials comes from the SAME resolver the backend uses for its default URL (backend/torqva/device/lan_address.py), so the gateway and the
// backend cannot name different addresses. Order: TORQVA_LAN_HOST, then the CURRENT address of the selected Wi-Fi adapter (TORQVA_LAN_ADAPTER or the saved choice:
// `python -m torqva.device.lan_address set "Wi-Fi 3"`), then the default route. A selected adapter that is absent is reported, never skipped silently.
// --ensure-cert adds the address to the gateway certificate (same CA and key) only when the certificate does not name it yet.
let lanHost = '';
let lanSource = '';
if (lanMode) {
  const r = spawnSync(python, ['-m', 'torqva.device.lan_address', 'resolve', '--json', '--ensure-cert'], { cwd: backendDir, env: process.env, encoding: 'utf8', timeout: 90000 });
  if (r.stderr) process.stderr.write(r.stderr);
  let res = {};
  try { res = JSON.parse((r.stdout || '').trim().split('\n').pop()); } catch { /* reported below */ }
  lanHost = res.ip || '';
  if (net.isIP(lanHost) !== 4 || lanHost.startsWith('127.')) {
    console.error('LAN mode could not determine this PC\'s address for the board. Select its Wi-Fi adapter once with: python -m torqva.device.lan_address set "<adapter name>"' +
      ' (run it from backend/), or set TORQVA_LAN_HOST to the address.' + (res.note ? ` ${res.note}` : ''));
    process.exit(2);
  }
  lanSource = res.source === 'adapter' ? `Wi-Fi adapter '${res.adapter}'` : res.source === 'TORQVA_LAN_HOST' ? 'TORQVA_LAN_HOST' : 'default route';
  if (res.note) console.warn(`TORQVA LAN: ${res.note}`);
}

let stopping = false;
// Every child (backend, frontend, gateway) runs through scripts/development/process_guard.py. The guard watches this process; when it
// ends however it ends, even killed outright with no signal handler, the guard ends its child's whole process
// tree. Without it a killed launcher left uvicorn's server (a child of its --reload parent) and the gateway running and holding ports 8000 and 8443.
// On Windows Node puts a non-detached child in a job object that is killed the instant this process dies, which would kill the guard before it could clean up (and
// descendants silently break away from that job, so they would survive). Detached keeps the guard outside that job; it then outlives a killed launcher and ends its child.
const guard = path.join(here, 'process_guard.py');
const run = (cmd, args, opts, label) => {
  const c = spawn(python, [guard, '--', cmd, ...args], { ...opts, stdio: ['ignore', 'inherit', 'inherit'], detached: process.platform === 'win32' });
  c.on('error', (e) => { console.error(`[${label}] failed to start: ${e.message}`); if (label === 'frontend') shutdown(1); });
  c.on('exit', (code, signal) => {
    if (stopping) return;
    const how = signal ? `signal ${signal}` : `code ${code}`;
    if (label === 'frontend') {
      // Say why everything stops, and never report a killed dev server as success: its own exit code is passed on, a signal becomes 1.
      console.error(`[frontend] the Vite dev server exited (${how}); stopping the backend as well.`);
      shutdown(signal ? 1 : code);
    } else console.error(`[${label}] exited (${how}). The app will show a "Backend unreachable" warning until it is restarted.`);
  });
  children.push(c);
};
// On Windows the frontend runs as cmd.exe -> npx -> vite: killing only the cmd.exe wrapper would leave the dev server running and holding
// port 5173, so the whole process tree is ended there.
const stopChild = (c) => {
  if (c.exitCode !== null || c.signalCode !== null || !c.pid) return;
  try {
    if (process.platform === 'win32') spawnSync('taskkill', ['/pid', String(c.pid), '/T', '/F'], { stdio: 'ignore' });
    else c.kill();
  } catch { /* already gone */ }
};
const shutdown = (code = 0) => { if (stopping) return; stopping = true; children.forEach(stopChild); process.exit(code); };
process.on('SIGINT', () => shutdown(0)); process.on('SIGTERM', () => shutdown(0));

let backendEnv;
if (simOnly) {
  // Remove anything inherited from the shell that could open a port or relax an interlock.
  const { TORQVA_DEVICE_PORT, TORQVA_FORCE_UNLOCK, TORQVA_DEVICE_LINK, ...rest } = process.env;   // no USB port and no Wi-Fi device link
  backendEnv = { ...rest, TORQVA_TOKENS: tokens, TORQVA_AUTOCONNECT: '0' };
  console.log('TORQVA (software only): backend on http://127.0.0.1:8000 with no device access, app on http://localhost:5173');
} else if (lanMode) {
  const secretsRoot = process.env.TORQVA_SECRETS_DIR || path.join(process.env.LOCALAPPDATA || os.homedir(), 'Torqva', 'secrets');
  const tlsDir = path.join(secretsRoot, 'tls');
  const cert = process.env.TORQVA_TLS_CERT || path.join(tlsDir, 'gateway_cert.pem');
  const key = process.env.TORQVA_TLS_KEY || path.join(tlsDir, 'gateway_key.pem');
  const releasePub = process.env.TORQVA_OTA_PUBLIC_KEY || path.join(secretsRoot, 'signing', 'release_public_key.pem');
  for (const [label, file] of [['gateway certificate', cert], ['gateway private key', key], ['release public key', releasePub]]) {
    if (!fs.existsSync(file)) {
      console.error(`LAN mode cannot start: ${label} is missing at ${file}. Run: python scripts/setup/provision_wireless.py --ip ${lanHost}`);
      process.exit(2);
    }
  }
  const lanOrigin = `http://${lanHost}:5173`;
  const cors = process.env.TORQVA_CORS_ORIGINS || (isLoopback(frontendBind) ? 'http://localhost:5173,http://127.0.0.1:5173' : `http://localhost:5173,http://127.0.0.1:5173,${lanOrigin}`);
  backendEnv = {
    ...process.env,
    TORQVA_TOKENS: tokens,
    TORQVA_DEVICE_LINK: '1',
    TORQVA_AUTOCONNECT: process.env.TORQVA_AUTOCONNECT || '0',
    TORQVA_CORS_ORIGINS: cors,
    TORQVA_FRONTEND_PUBLIC_URL: isLoopback(frontendBind) ? 'http://localhost:5173/' : lanOrigin,
    // TORQVA_OTA_PUBLIC_BASE_URL is deliberately NOT set here. The backend takes the device-facing address from the same resolver as the gateway on every request, so it follows
    // an adapter or address change; a value in the environment is an intentional override (an external deployment) and is reported when it is stale or unreachable.
    TORQVA_OTA_PUBLIC_KEY: releasePub,
  };
  console.log(`TORQVA LAN: app ${lanOrigin}, API http://${lanHost}:8000, authenticated ESP32 gateway https://${lanHost}:8443 (address from ${lanSource})`);
  run(python, [path.join(repoDir, 'scripts', 'development', 'ota_https_gateway.py'), 'serve', '--ip', lanHost, '--port', '8443', '--cert', cert, '--key', key, '--backend', 'http://127.0.0.1:8000', '--follow-cert'], { cwd: repoDir, env: process.env }, 'gateway');
} else {
  // Physical mode accepts the authenticated device Wi-Fi link as well as USB recovery.
  backendEnv = { ...process.env, TORQVA_TOKENS: tokens, TORQVA_DEVICE_LINK: '1' };
  console.log('TORQVA: starting backend on http://127.0.0.1:8000 and the app on http://localhost:5173 (connects to a TORQVA board if exactly one is plugged in)');
}
const viteBin = path.join(frontendDir, 'node_modules', 'vite', 'bin', 'vite.js');
if (reachableFromNetwork) {
  console.warn(`TORQVA: listening on ${backendBind} (API :8000) and ${frontendBind} (app :5173): other machines can reach them. Sign in with your TORQVA_DEV_TOKEN; it is not handed to the page.`);
}
// The backend answers only loopback Host names unless told which others reach it. The proxy and the TLS gateway use 127.0.0.1; these are for direct access by address.
const reachedAs = [process.env.TORQVA_ALLOWED_HOSTS, lanHost, isLoopback(backendBind) ? '' : backendBind];
if (backendBind === '0.0.0.0' || backendBind === '::') {
  // Listening on every address does not name the one others use: the host name is added, an address has to be given.
  reachedAs.push(os.hostname());
  console.warn('TORQVA: to reach the API directly by an address, list it in TORQVA_ALLOWED_HOSTS (the app on :5173 proxies and needs nothing).');
}
backendEnv.TORQVA_ALLOWED_HOSTS = reachedAs.filter((h) => h && h !== '0.0.0.0' && h !== '::').join(',');
// API docs (/docs) are off in the backend by default; a developer on a loopback-only backend keeps them.
if (isLoopback(backendBind) && backendEnv.TORQVA_API_DOCS === undefined) backendEnv.TORQVA_API_DOCS = '1';
backendEnv = { ...backendEnv, ...(usingPublicToken ? { TORQVA_ALLOW_PUBLIC_DEV_TOKEN: '1' } : {}) };
// --ws-max-size: a sign-in message and a device line are both below 2 KB; uvicorn's default would buffer 16 MB from a socket that has not signed in.
// --no-proxy-headers: the backend must see the real socket peer. The TLS gateway relays the board with an X-Forwarded-For header it builds itself; uvicorn's default would
// trust the loopback peer and rewrite the client address to the board's, so the device-link route (device_routes.py, link_peer_allowed) would refuse the board as "not the
// local gateway". The route reads that header itself, and only from a loopback peer.
run(python, ['-m', 'uvicorn', 'main:app', '--host', backendBind, '--port', '8000', '--reload', '--no-proxy-headers', '--ws-max-size', '65536'], { cwd: backendDir, env: backendEnv }, 'backend');
// The page receives the development token only when the dev server itself is loopback-only.
const frontendEnv = { ...process.env };
delete frontendEnv.VITE_TORQVA_DEV_TOKEN;
if (isLoopback(frontendBind)) frontendEnv.VITE_TORQVA_DEV_TOKEN = TOKEN;
run(process.execPath, [viteBin, '--host', frontendBind], { cwd: frontendDir, env: frontendEnv }, 'frontend');
