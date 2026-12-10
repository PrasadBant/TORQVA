// Code Editor phase-2 feature spec (final UI): import, status bar, revisions end to end (incl. the hidden-model restore), reset of a non-active file, resizers,
// overflow at four sizes in both themes, Build & Flash with the SIMULATED board end to end (+ BUSY), refresh during a build, cancel then rebuild, and a backend
// restart during an idle editor session. Real browser, ISOLATED stack (8013 / 5182), SIMULATED board (test only; nothing real is flashed).
//
//   node e2e/codeeditor-features2.e2e.mjs          (from frontend/; starts and stops its own stack)
//   CE_ONLY=a,b ...  subset;   CE_BUILD=0 skips the tests that compile (Build & Flash, refresh during build, cancel + rebuild)
import fs from 'fs';
import path from 'path';
import {
  Report, SCRATCH, api, cancelActiveJobs, copyOutModel, fmt, focusEditor, launch, lf, newContext, openEditor, openFile, overflowPx, pasteViaClipboard, pending, probeModel, probeState,
  repoMain, resetFile, restartBackend, shot, signIn, sleep, startStack, statsOf, statusBar, stopStack, studioFile, oneLineChanged,
} from './codeeditor-lib.mjs';

const R = new Report('codeeditor-features2');
const ONLY = (process.env.CE_ONLY || '').split(',').filter(Boolean);
const want = (n) => !ONLY.length || ONLY.includes(n);
const NOBUILD = process.env.CE_BUILD === '0';
const MAIN = 'src/main.cpp';
const repo = repoMain(); const repoStats = statsOf(repo);
let n = 0; const tag = (s) => `${s}${Date.now().toString(36)}${++n}`;
const SAVED = 'text=/Saved as revision \\d+/';
const TERMINAL = ['DONE', 'FAILED', 'CANCELLED', 'ROLLED_BACK', 'INTERRUPTED'];

const same = (a, b) => !!a && !!b && a.bytes === b.bytes && a.sha === b.sha && a.lines === b.lines;
const typeEnd = async (page, text) => { await focusEditor(page); await page.keyboard.press('Control+End'); await page.keyboard.insertText(text); };
const save = async (page) => { await page.click('[data-testid=fw-save]'); await page.waitForSelector(SAVED, { timeout: 25000 }); };
const stored = async (p) => (await studioFile(p)).json?.text;
const treeRev = async () => (await api('GET', '/firmware/studio/torqva/tree')).json.revision;
const revisions = async () => (await api('GET', '/firmware/studio/torqva/revisions')).json.revisions;
const errText = (page) => page.locator('[role=alert]').allTextContents().then((a) => a.join(' | ').replace(/\s+/g, ' ').slice(0, 200));
const sourceFiles = async () => (await api('GET', '/firmware/studio/torqva/tree')).json.files.filter((f) => f.editable && /\.(c|cpp|h|hpp)$/.test(f.path) && f.path !== MAIN).sort((a, b) => (a.size || 1e9) - (b.size || 1e9));
async function fresh(browser, { theme = 'light', width = 1440, height = 900 } = {}) {
  await cancelActiveJobs(); await resetFile(MAIN);
  const c = await newContext(browser, { theme, width, height, probe: true });
  c.page.on('dialog', (d) => d.accept().catch(() => {}));
  await signIn(c.page); await openEditor(c.page);
  return c;
}
async function test(name, browser, fn, opts) {
  if (!want(name)) return;
  await R.test(name, async () => { const c = await fresh(browser, opts); try { await fn(c); } catch (e) { await shot(c.page, `FAILED2-${name}`).catch(() => {}); throw e; } finally { await c.ctx.close().catch(() => {}); } });
}
async function newestJob(sinceSec) { const l = (await api('GET', '/firmware/jobs')).json; const list = (Array.isArray(l) ? l : (l?.jobs || [])).filter((j) => j.created_at >= sinceSec - 3).sort((a, b) => b.created_at - a.created_at); return list[0] || null; }
async function jobUntil(id, pred, ms = 300000) { const t0 = Date.now(); let j = null; while (Date.now() - t0 < ms) { j = (await api('GET', `/firmware/jobs/${id}`)).json; if (j && pred(j)) return j; await sleep(1000); } return j; }
async function startBuildUi(page) { const t0 = Math.floor(Date.now() / 1000); await page.click('[data-testid=fw-build]'); let j = null; for (let i = 0; i < 40 && !j; i++) { j = await newestJob(t0); if (!j) await sleep(500); } return j; }

let exit = 1;
try {
  await startStack({ simulated: true });
  const { browser } = await launch();
  const t0 = Date.now();

  // ---------------------------------------------------------------------------------------------- import
  await test('import-replace-same-name', browser, async ({ page }) => {
    const exp = oneLineChanged(repo, tag('imp')); const e = statsOf(exp.text);
    const dir = path.join(SCRATCH, 'codeeditor-import'); fs.mkdirSync(dir, { recursive: true }); const f = path.join(dir, 'main.cpp'); fs.writeFileSync(f, exp.text);
    await page.setInputFiles('[data-testid=fw-import-input]', f); await sleep(800);
    R.check('import-replace-same-name: the import replaces the open file (model equals the imported text)', same(await probeModel(page, MAIN), e), fmt(await probeModel(page, MAIN)));
    R.check('import-replace-same-name: React state and status bar agree', same(await probeState(page, MAIN), e) && (await statusBar(page))?.sha === e.sha);
    R.check('import-replace-same-name: it is an unsaved draft (nothing stored yet)', (await stored(MAIN)) !== undefined && statsOf(await stored(MAIN)).sha === repoStats.sha && (await page.locator('text=/\\d+ unsaved/').count()) > 0);
    await save(page);
    R.check('import-replace-same-name: Save stores exactly the imported text', statsOf(await stored(MAIN)).sha === e.sha);
  });
  await test('import-new-file', browser, async ({ page }) => {
    const dir = path.join(SCRATCH, 'codeeditor-import'); fs.mkdirSync(dir, { recursive: true });
    const cpp = `zz_e2e_${Date.now().toString(36)}.cpp`; const hdr = `zz_e2e_${Date.now().toString(36)}.h`;
    fs.writeFileSync(path.join(dir, cpp), '// imported cpp\nint zz_cpp = 1;\n'); fs.writeFileSync(path.join(dir, hdr), '#pragma once\nextern int zz_h;\n');
    await page.setInputFiles('[data-testid=fw-import-input]', path.join(dir, cpp)); await sleep(700);
    R.check('import-new-file: an unknown .cpp becomes src/<name>', (await page.locator('.fw-pathbar code:visible').first().textContent()) === `src/${cpp}`);
    await page.setInputFiles('[data-testid=fw-import-input]', path.join(dir, hdr)); await sleep(700);
    R.check('import-new-file: an unknown header becomes include/<name>', (await page.locator('.fw-pathbar code:visible').first().textContent()) === `include/${hdr}`);
    await save(page);
    R.check('import-new-file: both files are stored with their text', (await stored(`src/${cpp}`)) === '// imported cpp\nint zz_cpp = 1;\n' && (await stored(`include/${hdr}`)) === '#pragma once\nextern int zz_h;\n');
    await resetFile(`src/${cpp}`); await resetFile(`include/${hdr}`);
  });
  await test('import-refuses-bad-files', browser, async ({ page }) => {
    const dir = path.join(SCRATCH, 'codeeditor-import'); fs.mkdirSync(dir, { recursive: true });
    const bin = path.join(dir, 'zz_binary.cpp'); fs.writeFileSync(bin, Buffer.from([0x7f, 0x45, 0x4c, 0x46, 0, 0, 1, 0, 0xff, 0xfe, 0, 0]));
    const ini = path.join(dir, 'platformio.ini'); fs.writeFileSync(ini, '[env:x]\n');
    const lib = path.join(dir, 'library.json'); fs.writeFileSync(lib, '{}');
    const before = (await page.locator('.fw-tab').count());
    for (const [label, f] of [['a binary file named .cpp', bin], ['platformio.ini (read-only)', ini], ['library.json (not a source file)', lib]]) {
      await page.setInputFiles('[data-testid=fw-import-input]', f); await sleep(700);
      const alert = await errText(page);
      const drafts = await page.locator('text=/\\d+ unsaved/').count();
      R.check(`import-refuses-bad-files: ${label} is refused with a message and creates no draft`, !!alert && drafts === 0 && (await page.locator('.fw-tab').count()) === before, alert || 'no message');
    }
  });

  // ---------------------------------------------------------------------------------------------- status bar
  await test('status-bar-equals-harness-hashes', browser, async ({ page }) => {
    let sb = await statusBar(page);
    R.check('status-bar: the repository file shows its harness bytes / lines / sha', sb && sb.bytes === repoStats.bytes && sb.lines === repoStats.lines && sb.sha === repoStats.sha, JSON.stringify(sb));
    R.check('status-bar: stored values equal the editor values and the state is "match"', sb.state === 'match' || sb.savedSha === undefined, `state=${sb.state} savedSha=${sb.savedSha}`);
    const exp = oneLineChanged(repo, tag('sb')); const e = statsOf(exp.text);
    await pasteViaClipboard(page, exp.text); await sleep(400); sb = await statusBar(page);
    R.check('status-bar: after a paste it shows the pasted text identity and "changed"', sb.bytes === e.bytes && sb.lines === e.lines && sb.sha === e.sha && sb.state === 'changed', JSON.stringify(sb));
    await save(page); sb = await statusBar(page);
    R.check('status-bar: after Save the stored identity equals the harness hash of the saved text and the state is "match"', String(sb.savedBytes) === String(e.bytes) && sb.savedSha === e.sha && sb.state === 'match', JSON.stringify(sb));
    const s = (await studioFile(MAIN)).json;
    R.check('status-bar: it equals the backend-reported bytes/sha of the stored file', s.bytes === e.bytes && String(s.sha256).startsWith(sb.savedSha));
  });

  // ---------------------------------------------------------------------------------------------- revisions end to end
  await test('revisions-compare-restore', browser, async ({ page }) => {
    const A = oneLineChanged(repo, tag('revA')); const B = oneLineChanged(repo, tag('revB'));
    await pasteViaClipboard(page, A.text); await save(page); const rA = await treeRev();
    await pasteViaClipboard(page, B.text); await save(page); const rB = await treeRev();
    await page.getByRole('tab', { name: 'Revisions' }).click(); await sleep(800);
    console.log('         side panel after clicking Revisions:', (await page.locator('[role=tab][aria-selected=true]').allTextContents()).join(' | '), '; rows:', await page.locator('[data-testid^="fw-rev-"]').count());
    R.check('revisions: both saves are listed', (await page.locator(`[data-testid="fw-rev-${rA}"]`).count()) === 1 && (await page.locator(`[data-testid="fw-rev-${rB}"]`).count()) === 1, `r${rA}, r${rB}`);
    await page.click(`[data-testid="fw-rev-${rA}"]`); await page.waitForSelector(`[data-testid="fw-rev-files-${rA}"]`, { timeout: 10000 });
    R.check('revisions: the files of a revision are listed with size and hash', /src\/main\.cpp/.test(await page.textContent(`[data-testid="fw-rev-files-${rA}"]`)) && new RegExp(String(statsOf(A.text).bytes)).test(await page.textContent(`[data-testid="fw-rev-files-${rA}"]`)));
    await page.click(`[data-testid="fw-rev-compare-${rA}"]`); await page.waitForSelector(`[data-testid="fw-rev-diff-${rA}"]`, { timeout: 15000 });
    R.check('revisions: compare shows the real difference against the current workspace', /differ|identical/.test(await page.textContent(`[data-testid="fw-rev-diff-${rA}"]`)) && (await page.locator('[class*="fw-patch-add"], [class*="fw-patch-del"]').count()) > 0);
    const before = (await revisions()).length;
    await page.click(`[data-testid="fw-rev-restore-${rA}"]`); await page.click(`[data-testid="fw-rev-restore-${rA}"]`);
    await page.waitForSelector('[data-testid=fw-rev-msg]', { timeout: 20000 }); await sleep(800);
    const after = await revisions();
    R.check('revisions: restore creates a NEW revision (history only grows)', after.length === before + 1 && after[0].revision > rB && /restore/i.test(after[0].what), `${before} -> ${after.length}; ${after[0].what}`);
    R.check('revisions: the backend holds revision A text again', statsOf(await stored(MAIN)).sha === statsOf(A.text).sha);
    R.check('revisions: the open editor (model, state, status bar) shows the restored text', same(await probeModel(page, MAIN), statsOf(A.text)) && same(await probeState(page, MAIN), statsOf(A.text)) && (await statusBar(page)).sha === statsOf(A.text).sha, fmt(await probeModel(page, MAIN)));
    R.check('revisions: no unsaved draft is left behind by the restore', (await page.locator('text=/\\d+ unsaved/').count()) === 0);
  });
  await test('hidden-model-restore-then-edit', browser, async ({ page }) => {
    const X = (await sourceFiles())[0].path; const x0 = (await studioFile(X)).json.text;
    await openFile(page, X); await typeEnd(page, `\n// x1-${tag('')}`); await save(page);
    const x1 = lf(await stored(X)); const r1 = await treeRev();
    await typeEnd(page, `\n// x2-${tag('')}`); await save(page);
    await openFile(page, MAIN);                                                // X is now a hidden model (its tab is not active)
    await page.getByRole('tab', { name: 'Revisions' }).click(); await sleep(600);
    await page.click(`[data-testid="fw-rev-restore-${r1}"]`); await page.click(`[data-testid="fw-rev-restore-${r1}"]`);
    await page.waitForSelector('[data-testid=fw-rev-msg]', { timeout: 20000 }); await sleep(800);
    R.check('hidden-model restore: the backend holds X as of the restored revision', statsOf(await stored(X)).sha === statsOf(x1).sha);
    await page.getByRole('tab', { name: 'Files' }).click(); await openFile(page, X);
    R.check('hidden-model restore: the hidden model was updated (opening X shows the restored text)', same(await probeModel(page, X), statsOf(x1)), fmt(await probeModel(page, X)));
    await typeEnd(page, 'Z'); await save(page);
    const want_ = x1 + 'Z';
    R.check('hidden-model restore: one more character + Save stores restored text + that character', statsOf(await stored(X)).sha === statsOf(want_).sha, `${fmt(statsOf(await stored(X)))} vs ${fmt(statsOf(want_))}`);
    await resetFile(X); void x0;
  });
  await test('reset-non-active-file-then-edit', browser, async ({ page }) => {
    const X = (await sourceFiles())[0].path; const x0 = lf((await studioFile(X)).json.text);
    await openFile(page, X); await typeEnd(page, `\n// mod-${tag('')}`); await save(page);
    await page.getByRole('button', { name: 'Reset to repository' }).click(); await sleep(1500);
    R.check('reset-non-active: Reset to repository restores the repository text in the editor', same(await probeModel(page, X), statsOf(x0)) && statsOf(await stored(X)).sha === statsOf(x0).sha);
    await openFile(page, MAIN); await sleep(300); await openFile(page, X);
    await typeEnd(page, 'Q'); await save(page);
    R.check('reset-non-active: after switching away and back, one char + Save stores repository text + that char', statsOf(await stored(X)).sha === statsOf(x0 + 'Q').sha, fmt(statsOf(await stored(X))));
    await resetFile(X);
  });

  // ---------------------------------------------------------------------------------------------- resizers
  await test('resizers-keyboard-and-persistence', browser, async ({ page }) => {
    for (const [id, key, grow, shrink] of [['fw-resize-side', 'torqva.fw.side.w', 'ArrowRight', 'ArrowLeft'], ['fw-resize-bottom', 'torqva.fw.bottom.h', 'ArrowUp', 'ArrowDown']]) {
      const el = page.locator(`[data-testid=${id}]`); await el.waitFor({ timeout: 10000 });
      const v = async () => Number(await el.getAttribute('aria-valuenow')); const lo = Number(await el.getAttribute('aria-valuemin')); const hi = Number(await el.getAttribute('aria-valuemax'));
      const def = await v(); await el.focus();
      await page.keyboard.press(grow); const up = await v();
      await page.keyboard.press(`Shift+${grow}`); const up2 = await v();
      await page.keyboard.press(shrink); const down = await v();
      await page.keyboard.press('Home'); const home = await v(); await page.keyboard.press('End'); const end = await v();
      R.check(`resizers: ${id} keyboard (arrow grows, Shift grows more, opposite arrow shrinks, Home/End hit the limits)`, up > def && up2 > up && down < up2 && home === lo && end === hi, `${def} ${up} ${up2} ${down} min ${home} max ${end}`);
      await page.keyboard.press('Home'); await page.keyboard.press(grow); await page.keyboard.press(grow); const chosen = await v();
      const stored_ = await page.evaluate((k) => localStorage.getItem(k), key);
      R.check(`resizers: ${id} persists its size in localStorage ${key}`, String(chosen) === stored_, `${chosen} vs ${stored_}`);
      await page.reload(); await page.waitForSelector('[data-testid=fw-strip]', { timeout: 30000 }); await openEditor(page);
      R.check(`resizers: ${id} keeps the size after a reload`, Number(await page.locator(`[data-testid=${id}]`).getAttribute('aria-valuenow')) === chosen);
      await page.locator(`[data-testid=${id}]`).focus(); await page.keyboard.press('Enter');
      R.check(`resizers: ${id} Enter resets to the default`, Number(await page.locator(`[data-testid=${id}]`).getAttribute('aria-valuenow')) === def && (await page.evaluate((k) => localStorage.getItem(k), key)) == null);
    }
  });

  // ---------------------------------------------------------------------------------------------- layout
  if (want('overflow-four-sizes')) await R.test('overflow-four-sizes', async () => {
    for (const theme of ['light', 'dark']) for (const [w, h] of [[1366, 768], [1440, 900], [1920, 1080], [1100, 700]]) {
      const c = await fresh(browser, { theme, width: w, height: h }); await sleep(500);
      const px = await overflowPx(c.page); const f = await shot(c.page, `features2-${theme}-${w}x${h}`);
      const toolbar = await c.page.evaluate(() => { const t = document.querySelector('.fw-toolbar'); if (!t) return null; const r = t.getBoundingClientRect(); return [...t.querySelectorAll('button')].filter((b) => b.getBoundingClientRect().right > r.right + 1).length; });
      R.check(`overflow-four-sizes: ${theme} ${w}x${h} no horizontal overflow and no toolbar button outside its toolbar`, px <= 0 && !toolbar, `${px} px, ${toolbar} outside; ${path.basename(f)}`);
      await c.ctx.close();
    }
  });

  // ---------------------------------------------------------------------------------------------- builds (compile for real)
  const build = (name, fn) => { if (!want(name)) return; if (NOBUILD) { R.pending(name, 'CE_BUILD=0'); return; } return test(name, browser, fn); };
  await build('build-and-flash-simulated-end-to-end', async ({ page }) => {
    const exp = oneLineChanged(repo, tag('bf')); await pasteViaClipboard(page, exp.text);
    const t = Math.floor(Date.now() / 1000);
    await page.click('[data-testid=fw-build-flash]'); await page.click('[data-testid=fw-build-flash]');
    let job = null; for (let i = 0; i < 60 && !job; i++) { job = await newestJob(t); if (!job) await sleep(500); }
    R.check('build-flash: the UI started a build_flash job', job?.kind === 'build_flash', job?.kind);
    const second = await api('POST', '/firmware/build-flash', { env: job.env, method: 'auto', device_id: 'SIM-RIG' });
    const secondBuild = await api('POST', '/firmware/builds', { project: 'torqva', env: job.env });
    R.check('build-flash: a second Build & Flash while one runs is refused with 409 BUSY (or is the same job)', second.status === 409 || second.json?.id === job.id, `HTTP ${second.status} ${second.json?.code || second.json?.detail?.code || ''}`);
    R.check('build-flash: a Build while a build_flash runs is refused with 409 BUSY', secondBuild.status === 409 && /BUSY/.test(JSON.stringify(secondBuild.json)), `HTTP ${secondBuild.status} ${JSON.stringify(secondBuild.json).slice(0, 100)}`);
    R.check('build-flash: the Build button is disabled while it runs', await page.isDisabled('[data-testid=fw-build]'));
    const done = await jobUntil(job.id, (j) => TERMINAL.includes(j.state), 1200000);
    R.check('build-flash: the SIMULATED board flow ends DONE / INSTALLED_VERIFIED', done?.state === 'DONE' && done?.result?.outcome === 'INSTALLED_VERIFIED', `${done?.state} ${done?.result?.outcome || ''} ${done?.reason || ''}`);
    await page.waitForSelector('[data-testid=fw-outcome]', { timeout: 20000 }).catch(() => {});
    R.check('build-flash: the UI shows the verified outcome', /verified/i.test((await page.textContent('[data-testid=fw-job]').catch(() => '')) || ''), ((await page.textContent('[data-testid=fw-outcome]').catch(() => '')) || '').slice(0, 100));
    const sn = done?.snapshot || {};
    R.check('build-flash: snapshot.files equals snapshot.workspace for main.cpp and both equal the pasted text', !!sn.files?.[MAIN] && sn.files[MAIN].sha256 === sn.workspace?.[MAIN]?.sha256 && String(sn.files[MAIN].sha256).startsWith(statsOf(exp.text).sha), `${sn.files?.[MAIN]?.sha256?.slice(0, 12)} / ${sn.workspace?.[MAIN]?.sha256?.slice(0, 12)}`);
  });
  await build('refresh-during-build', async ({ page }) => {
    await typeEnd(page, `\n// ${tag('refresh')}`);
    const job = await startBuildUi(page);
    await jobUntil(job.id, (j) => ['COMPILING', 'SIGNING'].includes(j.state) || TERMINAL.includes(j.state), 240000);
    await page.reload(); await page.waitForSelector('[data-testid=fw-strip]', { timeout: 30000 }); await openEditor(page);
    const adopted = await page.waitForFunction((id) => document.body.innerText.includes(id) || !!document.querySelector('[data-testid=fw-job]'), job.id, { timeout: 20000 }).then(() => true).catch(() => false);
    const jid = await page.locator('[data-testid=fw-job-id]').textContent().catch(() => '');
    R.check('refresh-during-build: the running job is adopted after the reload', adopted && (jid || '').includes(job.id), `job ${job.id}; page shows "${(jid || '').trim()}"`);
    await page.getByRole('tab', { name: 'Output' }).click().catch(() => {}); await sleep(1500);
    const lines1 = ((await page.textContent('[data-testid=fw-output]').catch(() => '')) || '').split('\n').length; await sleep(8000);
    const j2 = (await api('GET', `/firmware/jobs/${job.id}`)).json; const lines2 = ((await page.textContent('[data-testid=fw-output]').catch(() => '')) || '').split('\n').length;
    R.check('refresh-during-build: the log continues in the page (more lines, or the job ended)', lines2 > lines1 || TERMINAL.includes(j2.state), `${lines1} -> ${lines2} lines, job ${j2.state}`);
    await api('POST', `/firmware/jobs/${job.id}/cancel`, {}); await cancelActiveJobs();
  });
  await build('cancel-from-ui-then-rebuild', async ({ page }) => {
    await typeEnd(page, `\n// ${tag('cancel')}`);
    const job = await startBuildUi(page);
    await jobUntil(job.id, (j) => ['COMPILING'].includes(j.state) || TERMINAL.includes(j.state), 240000);
    await page.click('[data-testid=fw-job-cancel]', { timeout: 15000 });
    const c = await jobUntil(job.id, (j) => TERMINAL.includes(j.state), 60000);
    R.check('cancel-then-rebuild: Cancel in the UI ends the job as CANCELLED', c?.state === 'CANCELLED', c?.state);
    for (let i = 0; i < 30 && !(await page.isEnabled('[data-testid=fw-build]')); i++) await sleep(1000);
    const t2 = Math.floor(Date.now() / 1000); await page.click('[data-testid=fw-build]');
    let job2 = null; for (let i = 0; i < 40 && !job2; i++) { const l = (await api('GET', '/firmware/jobs')).json; const list = Array.isArray(l) ? l : (l?.jobs || []); job2 = list.find((j) => j.id !== job.id && j.created_at >= t2 - 1) || null; if (!job2) await sleep(500); }
    if (!job2) console.log('         jobs after the second Build click:', JSON.stringify(((await api('GET', '/firmware/jobs')).json?.jobs || (await api('GET', '/firmware/jobs')).json || []).map((j) => [j.id, j.state, j.created_at])).slice(0, 300), 'UI error:', await errText(page), '; fw-job-id:', await page.locator('[data-testid=fw-job-id]').textContent().catch(() => ''));
    R.check('cancel-then-rebuild: a new Build starts a NEW job that compiles', !!job2, `${job.id} -> ${job2?.id}`);
    const s2 = !job2 ? null : await jobUntil(job2.id, (j) => ['COMPILING'].includes(j.state) || TERMINAL.includes(j.state), 240000);
    R.check('cancel-then-rebuild: the second build reaches COMPILING', s2?.state === 'COMPILING' || s2?.state === 'DONE', s2?.state);
    if (job2) await api('POST', `/firmware/jobs/${job2.id}/cancel`, {}); await cancelActiveJobs();
  });

  // ---------------------------------------------------------------------------------------------- backend restart
  if (want('backend-restart-idle-session')) await R.test('backend-restart-idle-session', async () => {
    const c = await fresh(browser); const page = c.page;
    const A = oneLineChanged(repo, tag('restartA')); await pasteViaClipboard(page, A.text); await save(page);
    const revBefore = await treeRev(); const draft = `\n// draft-${tag('d')}`;
    await typeEnd(page, draft); await sleep(1500);                              // the draft is written 600 ms after the change
    const draftStats = statsOf(A.text + draft);
    await restartBackend({ simulated: true });
    await page.reload(); await signIn(page); await openEditor(page); await sleep(800);
    R.check('backend-restart: the saved revision survived (same revision number, same text)', (await treeRev()) === revBefore && statsOf(await stored(MAIN)).sha === statsOf(A.text).sha, `rev ${revBefore} -> ${await treeRev()}`);
    R.check('backend-restart: the browser draft survived and is still unsaved', same(await probeModel(page, MAIN), draftStats) && (await page.locator('text=/\\d+ unsaved/').count()) > 0, fmt(await probeModel(page, MAIN)));
    await save(page);
    R.check('backend-restart: Save works against the restarted backend and stores the draft', statsOf(await stored(MAIN)).sha === draftStats.sha && (await treeRev()) > revBefore);
    await c.ctx.close();
  });

  console.log(`\nphase-2 feature run took ${((Date.now() - t0) / 1000).toFixed(0)} s`);
  await browser.close();
} catch (e) {
  R.fail('harness', `fatal: ${String(e && e.stack || e).slice(0, 600)}`);
} finally {
  await stopStack();
  exit = R.finish(path.join(SCRATCH, 'codeeditor-features2-results.json'));
}
process.exit(exit);
