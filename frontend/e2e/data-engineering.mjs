// Data Engineering in a real browser, on a production build and an isolated backend that also runs in the operating-system sandbox (DuckDB writes below the
// Python write guard). usage: node e2e/data-engineering.mjs <dist | backend> [out folder] ; `backend`: the page
// comes from the backend itself, which serves frontend/dist as in production; SEED=<folder with COPIES of recordings> adds real-sized data.
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

const PORT = 8052; process.env.ATTACH_PORT = String(PORT);
const { API, CHROME, TOKEN, UI, call, sleep, startUi } = await import('./reliability-lib.mjs');
const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const [dist = 'dist', out = fs.mkdtempSync(path.join(os.tmpdir(), 'torqva-data-e2e-'))] = process.argv.slice(2);
fs.mkdirSync(out, { recursive: true });
const PY = process.env.PYTHON || 'python', SCRATCH = path.join(out, `scratch-${Date.now()}`), state = path.join(SCRATCH, 'state');
const results = []; const errors = [];
const check = (name, ok, detail = '') => { results.push({ name, ok: !!ok, detail: String(detail).slice(0, 200) }); console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${detail !== '' ? `: ${String(detail).slice(0, 160)}` : ''}`); };
const get = async (p, raw) => { const r = await fetch(`${API}${p}`, { headers: { Authorization: `Bearer ${TOKEN}` } }); return raw ? r : r.json(); };
const post = async (p, b) => (await fetch(`${API}${p}`, { method: 'POST', headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' }, body: JSON.stringify(b) })).json();
const until = async (f, s = 60) => { for (let i = 0; i < s * 4; i++) { const v = await f(); if (v) return v; await sleep(250); } return null; };

const seed = 'import sys,shutil,pathlib\nd=pathlib.Path(sys.argv[1])\nd.mkdir(parents=True)\nif len(sys.argv)>2: shutil.copytree(sys.argv[2], d/"sessions")';
const box = (args) => spawn(PY, [path.join(REPO, 'scripts/testing/sandbox.py'), '--scratch', SCRATCH, '--', PY, ...args], { cwd: REPO, stdio: ['ignore', fs.openSync(path.join(out, 'backend.log'), 'a'), 'inherit'], env: { ...process.env, PYTHONUTF8: '1' } });
await new Promise((ok, no) => box(['-c', seed, state, ...(process.env.SEED ? [process.env.SEED] : [])]).once('exit', (c) => (c ? no(new Error(`seed failed (${c})`)) : ok())));
const be = box([path.join(REPO, 'scripts/testing/reliability/isolated_backend.py'), '--port', String(PORT), '--state', state]);
let ui; let browser;
try {
  if (!await until(async () => { if (be.exitCode !== null) throw new Error('backend ended, see backend.log'); try { return (await get('/me', true)).ok; } catch { return false; } }, 90)) throw new Error('backend did not start');
  const j = await post('/simulation/jobs', { kind: 'dataset', spec: { n_experiments: 6, duration_s: 60, base_seed: 11 } });
  await until(async () => (await get(`/simulation/jobs/${j.job_id}`)).job.status === 'DONE');
  if (dist !== 'backend') ui = await startUi(dist);
  const BASE = ui ? UI : `http://127.0.0.1:${PORT}`;
  if (!ui) check('the backend serves this build', await (await fetch(`${BASE}/`)).text() === fs.readFileSync(path.join(REPO, 'frontend/dist/index.html'), 'utf8'), BASE);
  browser = await chromium.launch({ executablePath: CHROME, headless: true });
  const open = async (theme, viewport) => {
    const ctx = await browser.newContext({ viewport, colorScheme: theme, acceptDownloads: true });
    await ctx.addInitScript(([t, th]) => { sessionStorage.setItem('torqva.token', t); localStorage.setItem('torqva.mode', 'PHYSICAL'); localStorage.setItem('torqva.theme', th); }, [TOKEN, theme]);
    const p = await ctx.newPage();
    p.on('pageerror', (e) => errors.push(`page: ${e.message}`));
    p.on('console', (m) => { if (m.type() === 'error' && !/status of 422/.test(m.text())) errors.push(`console: ${m.text()}`); });
    await p.goto(`${BASE}/#/data`); await p.waitForSelector('[data-testid="data-live-state"]'); return p;
  };
  const p = await open('light', { width: 1440, height: 950 });
  const T = (id) => p.locator(`[data-testid="${id}"]`); const tab = (n) => p.getByRole('tab', { name: n }).click();
  const shot = (page, n) => page.screenshot({ path: path.join(out, `${n}.png`), fullPage: true });
  check('before the first run the page says so', await T('data-empty').isVisible());
  check('nothing was created by looking', (await get('/warehouse/overview')).exists === false);
  await T('data-run').click();
  check('a job is shown with progress', await T('data-job').waitFor({ timeout: 8000 }).then(() => true, () => false));
  const ov = await until(async () => { const o = await get('/warehouse/overview'); return o.last_success && !o.backlog.new ? o : null; }, 100);
  check('the run finished', ov, ov && `${ov.totals.read} rows read in ${ov.last_success.duration_s?.toFixed(1)} s`);
  await until(async () => (await T('data-rejected').count()) && (await T('data-job').count()) === 0); await shot(p, 'overview-light');
  check('the page shows the count of the backend', (await p.getByText(ov.totals.read.toLocaleString('en-US'), { exact: true }).count()) > 0, ov.totals.read);
  await tab('Sources & Quality'); await T('data-sources').waitFor();
  await p.locator('.data-name').first().click(); await T('data-lineage').waitFor();
  check('lineage shows four steps', (await T('data-lineage').locator('li').count()) >= 4); await shot(p, 'source-light');
  await tab('SQL'); await T('data-example').selectOption({ label: 'Healthy and faulty experiments' }); await T('data-result').waitFor();
  check('a library query returns rows', (await T('data-result').locator('tbody tr').count()) > 0); await shot(p, 'sql-light');
  await T('data-sql').fill('SELECT count(*) AS n FROM telemetry'); await T('data-query-run').click();
  const n = (await post('/warehouse/query', { sql: 'SELECT count(*) AS n FROM telemetry' })).rows[0][0];
  check('the page shows the result of the API', await until(async () => (await T('data-result').locator('td').first().textContent().catch(() => '')) === String(n), 10), n);
  for (const s of ["SELECT * FROM read_text('C:/Windows/win.ini')", "COPY telemetry TO 'x.csv'", 'DROP VIEW telemetry']) { await T('data-sql').fill(s); await T('data-query-run').click(); await T('data-query-error').waitFor(); check(`refused: ${s}`, !(await T('data-result').count()), await T('data-query-error').textContent()); }
  await tab('Tables & Schema'); await T('data-formats').waitFor(); await shot(p, 'tables-light');
  await tab('Dataset Versions'); await p.getByLabel('Name').fill('browser_set');
  const from = p.getByLabel('From'); const label = await from.locator('option', { hasText: 'Synthetic' }).first().getAttribute('value'); await from.selectOption(label);
  await p.getByLabel('Content').selectOption('features'); await T('data-build').click();
  check('a feature dataset is built', await T('data-versions').getByText('browser_set v1').waitFor({ timeout: 60000 }).then(() => true, () => false), label);
  const m = (await get('/warehouse/datasets')).datasets[0];
  const [dl] = await Promise.all([p.waitForEvent('download'), T('data-versions').getByRole('button', { name: /^data/ }).first().click()]);
  const sha = createHash('sha256').update(fs.readFileSync(await dl.path())).digest('hex');
  check('the downloaded file has the checksum of the manifest', sha === m.files.data.sha256, sha.slice(0, 16)); await shot(p, 'datasets-light');
  await tab('Pipeline'); await T('data-live').click();
  await call('POST', '/simulation/start', { severity: 0.6, setpoint_rpm: 1480, seed: 7 }); await call('POST', '/simulation/clock', { action: 'run', rate: 10 });
  const live = await until(async () => { const l = (await get('/warehouse/overview')).live; return l.following?.rows > 20 ? l : null; }, 90);
  check('the live feed follows the simulation recording', live, live && `${live.following.source_id} ${live.following.rows} rows, ${live.following.lag_bytes} bytes behind`);
  check('the page shows it', await until(async () => /Following rec:/.test(await T('data-live-state').textContent()), 10)); await shot(p, 'live-light');
  if (live) check('live rows can be queried', await until(async () => (await post('/warehouse/query', { sql: `SELECT count(*) FROM telemetry WHERE source_id = '${live.following.source_id}'` })).rows?.[0][0] > 0, 45));
  await T('data-live').click();
  const dark = await open('dark', { width: 1440, height: 950 }); await until(async () => dark.locator('[data-testid="data-runs"]').count()); await shot(dark, 'overview-dark');
  await dark.getByRole('tab', { name: 'SQL' }).click(); await dark.locator('[data-testid="data-query-run"]').click(); await dark.locator('[data-testid="data-result"]').waitFor(); await shot(dark, 'sql-dark');
  const phone = await open('light', { width: 390, height: 844 }); await until(async () => phone.locator('[data-testid="data-runs"]').count());
  for (const t of ['Pipeline', 'Sources & Quality', 'SQL', 'Tables & Schema', 'Dataset Versions']) {
    await phone.getByRole('tab', { name: t }).click(); await sleep(700);
    const w = await phone.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth); check(`phone width, ${t}: no sideways scrolling of the page`, w <= 1, w); await shot(phone, `phone-${t.split(' ')[0].toLowerCase()}`);
  }
  check('no error in the browser console', errors.length === 0, errors.join(' | '));
  check('no write to real data was tried', !fs.existsSync(path.join(state, 'violations.log')));
} catch (e) { check('the script ran to its end', false, e.stack); } finally {
  await browser?.close(); ui?.close(); be.kill();
}
fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify(results, null, 1));
const bad = results.filter((r) => !r.ok).length;
console.log(`${results.length - bad} of ${results.length} checks passed; ${out}`);
process.exit(bad ? 1 : 0);
