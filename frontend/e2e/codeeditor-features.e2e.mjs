// Code Editor baseline feature spec: each feature is its own named PASS / FAIL / PENDING line, run in a REAL browser against an ISOLATED stack (backend 8013, Vite 5182,
// every state file in a temp dir, a SIMULATED connected board: scripts/development/code_editor_review_env.py --simulated-board; test-only, nothing real is flashed).
// PENDING = the feature does not exist in the current UI yet ("needs FE-Core feature X"); it is never counted as a failure.
//
//   node e2e/codeeditor-features.e2e.mjs                (from frontend/; starts and stops its own stack)
//   CE_ONLY=undo-redo,find-replace-widget node e2e/codeeditor-features.e2e.mjs      (subset)
//   CE_BUILD=0 skips the one compile-error build (it compiles for real with PlatformIO: minutes the first time)
//   CE_REUSE=1 BASE_URL=... API_URL=... CE_FW_DIR=...   use a stack that is already running
// Screenshots: C:\Users\vishu\AppData\Local\Temp\claude\s\554572944757\scratchpad\codeeditor-shots\
import path from 'path';
import {
  Report, SCRATCH, api, cancelActiveJobs, copyOutModel, fmt, focusEditor, launch, lf, newContext, openEditor, openFile, overflowPx, pasteViaClipboard, pending, probeModel, repoMain, resetFile,
  shot, signIn, sleep, startStack, statsOf, stopStack, studioFile, waitJob, oneLineChanged,
} from './codeeditor-lib.mjs';

const R = new Report('codeeditor-features');
const ONLY = (process.env.CE_ONLY || '').split(',').filter(Boolean);
const want = (n) => !ONLY.length || ONLY.includes(n);
const MAIN = 'src/main.cpp';
const repo = repoMain(); const repoSha = statsOf(repo).sha;
let n = 0; const tag = (s) => `${s}${Date.now().toString(36)}${++n}`;
const SAVED = 'text=/Saved as revision \\d+/';

const modelText = async (page) => copyOutModel(page);   // the active file's Monaco text (the probe returns identities, not text); the identity is asserted in codeeditor-features2
const typeEnd = async (page, text) => { await focusEditor(page); await page.keyboard.press('Control+End'); await page.keyboard.insertText(text); };
const unsavedPill = (page) => page.locator('text=/\\d+ unsaved/').first();
async function fresh(browser, { theme = 'light', width = 1440, height = 900, probe = true } = {}) {
  await cancelActiveJobs(); await resetFile(MAIN);
  const c = await newContext(browser, { theme, width, height, probe });
  c.page.on('dialog', (d) => d.accept().catch(() => {}));
  await signIn(c.page); await openEditor(c.page);
  return c;
}
const save = async (page) => { await page.click('[data-testid=fw-save]'); await page.waitForSelector(SAVED, { timeout: 25000 }); };
const storedText = async (p) => (await studioFile(p)).json?.text;
async function test(name, browser, fn, opts) {
  if (!want(name)) return;
  await R.test(name, async () => { const c = await fresh(browser, opts); try { await fn(c); } catch (e) { await shot(c.page, `FAILED-${name}`).catch(() => {}); console.log('         page text:', (await c.page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ').slice(0, 300)); throw e; } finally { await c.ctx.close().catch(() => {}); } });
}

let exit = 1;
try {
  await startStack({ simulated: true });
  const { browser } = await launch();
  const tree = (await api('GET', '/firmware/studio/torqva/tree')).json;
  const smallest = [...tree.files].filter((f) => f.editable && f.path !== MAIN && /\.(c|cpp|h|hpp)$/.test(f.path)).sort((a, b) => (a.size || 1e9) - (b.size || 1e9))[0];

  await test('open-large-file', browser, async ({ page }) => {
    const m = await modelText(page);
    R.check('open-large-file: src/main.cpp (the 60 KB file) opens with its full repository text', statsOf(m).sha === repoSha, fmt(statsOf(m)));
    R.check('open-large-file: the first lines are rendered', /TORQVA\sdevice\sfirmware/.test(await page.locator('.monaco-editor .view-lines').first().textContent()));
  });
  if (want('editable-means-saveable')) await R.test('editable-means-saveable', async () => {   // every file the tree offers as editable must be accepted by the backend (a no-op save of its own text)
    const t = (await api('GET', '/firmware/studio/torqva/tree')).json; const bad = [];
    for (const f of t.files.filter((x) => x.editable && !/\.(c|cpp|h|hpp)$/.test(x.path))) {
      const txt = (await studioFile(f.path)).json?.text; const cur = (await api('GET', '/firmware/studio/torqva/tree')).json.revision;
      const r = await api('PUT', '/firmware/studio/torqva/files', { files: { [f.path]: txt + '\n' }, expect_revision: cur });
      if (r.status !== 200) bad.push(`${f.path}: HTTP ${r.status} ${(r.json?.message || r.json?.detail?.message || '').slice(0, 70)}`); else await resetFile(f.path);
    }
    R.check('editable-means-saveable: every file the tree lists as editable can be saved', bad.length === 0, bad.join(' | '));
  });
  await test('open-small-file', browser, async ({ page }) => {
    await page.click(`[data-testid="fw-open-${smallest.path}"]`); await sleep(800);
    const want_ = (await studioFile(smallest.path)).json.text;
    const m = await modelText(page, smallest.path);
    R.check(`open-small-file: ${smallest.path} opens with exactly its stored text`, statsOf(m).sha === statsOf(want_).sha, `${fmt(statsOf(m))} vs ${fmt(statsOf(want_))}`);
  });
  await test('edit-and-unsaved-indicator', browser, async ({ page }) => {
    await typeEnd(page, `\n// ${tag('edit')}`); await sleep(300);
    R.check('edit-and-unsaved-indicator: an edit shows "N unsaved"', await unsavedPill(page).count() > 0);
    R.check('edit-and-unsaved-indicator: the open tab is marked', (/●/.test(await page.locator('.fw-tab.is-on').first().textContent()) || (await page.locator('.fw-tab.is-on .fw-dot, .fw-tab.is-on [aria-label*=unsaved]').count()) > 0));
    R.check('edit-and-unsaved-indicator: Save is enabled', await page.isEnabled('[data-testid=fw-save]'));
    await save(page);
    R.check('edit-and-unsaved-indicator: Save clears the indicator', (await unsavedPill(page).count()) === 0 && !(/●/.test(await page.locator('.fw-tab.is-on').first().textContent()) || (await page.locator('.fw-tab.is-on .fw-dot, .fw-tab.is-on [aria-label*=unsaved]').count()) > 0));
  });
  await test('select-all-paste', browser, async ({ page }) => {
    const exp = oneLineChanged(repo, tag('paste'));
    await pasteViaClipboard(page, exp.text); await sleep(300);
    R.check('select-all-paste: Ctrl+A, Ctrl+V replaces the whole file with the clipboard text', statsOf(await modelText(page)).sha === statsOf(exp.text).sha);
  });
  await test('undo-redo', browser, async ({ page }) => {
    const exp = oneLineChanged(repo, tag('undo'));
    await pasteViaClipboard(page, exp.text); await sleep(300);
    await focusEditor(page); await page.keyboard.press('Control+Z'); await sleep(300);
    R.check('undo-redo: Ctrl+Z restores the exact original text (bytes, lines, sha)', statsOf(await modelText(page)).sha === repoSha, fmt(statsOf(await modelText(page))));
    await focusEditor(page); await page.keyboard.press('Control+Y'); await sleep(300);
    R.check('undo-redo: Ctrl+Y restores exactly the pasted text', statsOf(await modelText(page)).sha === statsOf(exp.text).sha);
  });
  await test('find-replace-widget', browser, async ({ page }) => {
    const a = tag('zzfind'); await typeEnd(page, `\n// ${a} ${a}`);
    await focusEditor(page); await page.keyboard.press('Control+H');
    await page.waitForSelector('.monaco-editor .find-widget.visible', { timeout: 5000 });
    await page.keyboard.type(a); await page.locator('.find-widget textarea[aria-label^="Replace"]').fill('QQREPLACED');
    await page.keyboard.press('Control+Alt+Enter'); await sleep(400);
    const m = await modelText(page);
    R.check('find-replace-widget: Ctrl+H opens find/replace and replace-all changes every match', (m.match(/QQREPLACED/g) || []).length === 2 && !m.includes(a));
  });
  await test('search-panel', browser, async ({ page }) => {
    await page.getByRole('tab', { name: 'Search' }).click();
    await page.fill('[data-testid=fw-find]', 'Serial'); await page.keyboard.press('Enter');
    await page.waitForSelector('[aria-label="Search results"] li', { timeout: 30000 });
    R.check('search-panel: a project-wide search lists matches with file and line', /\.\w+:\d+/.test(await page.locator('[aria-label="Search results"] li').first().textContent()));
    await page.locator('[aria-label="Search results"] li button').first().click(); await sleep(500);
    R.check('search-panel: clicking a hit opens the file', (await page.locator('.fw-pathbar code:visible').first().textContent()).length > 0);
  });
  await test('syntax-highlighting', browser, async ({ page }) => {
    const cls = await page.evaluate(() => { const s = new Set(); document.querySelectorAll('.monaco-editor .view-lines span[class*="mtk"]').forEach((e) => (e.className.match(/mtk\d+/g) || []).forEach((c) => s.add(c))); return [...s]; });
    R.check('syntax-highlighting: more than one Monaco token class (mtk*) is present', cls.length > 1, cls.join(','));
  });
  await test('line-numbers', browser, async ({ page }) => {
    R.check('line-numbers: the gutter shows line numbers', (await page.locator('.monaco-editor .line-numbers').count()) > 5);
  });
  await test('multiple-tabs-keep-drafts', browser, async ({ page }) => {
    const mark = tag('draft'); await typeEnd(page, `\n// ${mark}`);
    await page.click(`[data-testid="fw-open-${smallest.path}"]`); await sleep(500);
    R.check('multiple-tabs-keep-drafts: two files are open as tabs', (await page.locator('.fw-tab').count()) >= 2);
    await page.locator('.fw-tab button[role=tab]').first().click(); await sleep(500);
    R.check('multiple-tabs-keep-drafts: switching back does not lose the draft', (await modelText(page)).includes(mark));
  });
  await test('create-and-delete-file', browser, async ({ page }) => {
    const p = `src/e2e_${Date.now().toString(36)}.cpp`;
    await page.fill('[data-testid=fw-newpath]', p); await page.press('[data-testid=fw-newpath]', 'Enter'); await sleep(600);
    await typeEnd(page, '// new file\n'); await save(page);
    R.check('create-and-delete-file: a new file is created and saved', (await storedText(p)) === '// new file\n', String(await storedText(p)).slice(0, 40));
    await page.click(`[data-testid="fw-open-${p}"]`).catch(() => {});
    const del = page.getByRole('button', { name: 'Delete file' });
    if (!(await del.count())) pending('Delete file button not reachable for the new file');
    await del.click(); await page.getByRole('button', { name: /Confirm delete/ }).click(); await sleep(1500);
    R.check('create-and-delete-file: the file is deleted', (await studioFile(p)).status === 404 || !((await api('GET', '/firmware/studio/torqva/tree')).json.files.some((f) => f.path === p && !/deleted/.test(f.state))));
  });
  await test('read-only-platformio-ini', browser, async ({ page }) => {
    await page.click('[data-testid="fw-open-platformio.ini"]'); await sleep(800);
    const before = await modelText(page, 'platformio.ini');
    await focusEditor(page); await page.keyboard.press('Control+End'); await page.keyboard.type('zzz-should-not-appear');
    await sleep(300);
    R.check('read-only-platformio-ini: typing into platformio.ini changes nothing', (await modelText(page, 'platformio.ini')) === before && (await unsavedPill(page).count()) === 0);
    R.check('read-only-platformio-ini: it is labelled read-only', /read-only/.test(await page.locator('.fw-pathbar').textContent()));
  });
  await test('reset-to-repository', browser, async ({ page }) => {
    await typeEnd(page, `\n// ${tag('reset')}`); await save(page);
    const btn = page.getByRole('button', { name: 'Reset to repository' });
    R.check('reset-to-repository: a saved change offers Reset to repository', (await btn.count()) > 0);
    await btn.click(); await sleep(1500);
    R.check('reset-to-repository: the file is the repository file again', statsOf(await modelText(page)).sha === repoSha && statsOf(await storedText(MAIN)).sha === repoSha);
  });
  await test('save-multiple-files', browser, async ({ page }) => {
    const a = `\n// ${tag('ma')}`, b = `\n// ${tag('mb')}`;
    await typeEnd(page, a); await openFile(page, smallest.path); await typeEnd(page, b);
    R.check('save-multiple-files: two unsaved files are counted', /2 unsaved/.test(await page.locator('text=/\\d+ unsaved/').first().textContent()));
    await save(page);
    const [sa, sb] = [await storedText(MAIN), await storedText(smallest.path)];
    R.check('save-multiple-files: one Save stores both files exactly', sa.endsWith(lf(a)) && sb.endsWith(lf(b)));
    await resetFile(smallest.path);
  });
  await test('drafts-survive-reload', browser, async ({ page }) => {
    const mark = tag('survive'); await typeEnd(page, `\n// ${mark}`); await sleep(1500);
    await page.reload(); await page.waitForSelector('[data-testid=fw-strip]', { timeout: 30000 }); await openEditor(page);
    R.check('drafts-survive-reload: the unsaved draft is back after a reload', (await modelText(page)).includes(mark) && (await unsavedPill(page).count()) > 0);
  });
  await test('stale-revision-second-tab', browser, async ({ page }) => {
    const b = await newContext(browser, {}); b.page.on('dialog', (d) => d.accept().catch(() => {})); await signIn(b.page); await openEditor(b.page);
    await typeEnd(page, `\n// ${tag('tabA')}`); await save(page);
    await typeEnd(b.page, `\n// ${tag('tabB')}`); await b.page.click('[data-testid=fw-save]'); await sleep(2500);
    const msg = await b.page.locator('[role=alert], .tq-error, [data-testid=fw-stale-overwrite]').first().textContent({ timeout: 3000 }).catch(() => null);
    R.check('stale-revision-second-tab: the stale Save is refused, not silently applied', !(await storedText(MAIN)).includes('tabB'));
    R.check('stale-revision-second-tab: the second tab says so', !!msg, (msg || '').replace(/\s+/g, ' ').slice(0, 100));
    await b.ctx.close();
  });
  await test('revisions-panel', browser, async ({ page }) => {
    await typeEnd(page, `\n// ${tag('rev')}`); await save(page);
    await page.getByRole('tab', { name: 'Revisions' }).click(); await sleep(800);
    R.check('revisions-panel: the saved revision is listed with its file', /src\/main\.cpp/.test(await page.textContent('[data-testid=fw-revisions]')));
    const cmp = await page.locator('[data-testid^="fw-rev-compare-"]').count(); const rst = await page.locator('[data-testid^="fw-rev-restore-"]').count();
    cmp ? R.check('revisions-panel: compare is offered', true) : R.pending('revisions-panel: compare', 'needs FE-Core feature fw-rev-compare-<n>');
    rst ? R.check('revisions-panel: restore is offered', true) : R.pending('revisions-panel: restore', 'needs FE-Core feature fw-rev-restore-<n>');
  });
  await test('environment-recommendation', browser, async ({ page }) => {
    const st = (await api('GET', '/firmware/status')).json; const rec = st.infrastructure.recommended_env;
    R.check('environment-recommendation: the SIMULATED board reports the Edge AI model and the backend recommends the Edge AI environment', /edge_ai/.test(rec), rec);
    R.check('environment-recommendation: the picker selects the recommended environment', (await page.inputValue('[data-testid=fw-env]')) === rec, await page.inputValue('[data-testid=fw-env]'));
    const plain = (await page.locator('[data-testid=fw-env] option').evaluateAll((o) => o.map((x) => x.value))).find((v) => !/edge_ai/.test(v));
    await page.selectOption('[data-testid=fw-env]', plain); await sleep(500);
    R.check('environment-recommendation: choosing the plain environment warns that Edge AI would be lost', await page.locator('[data-testid=fw-feature-loss]').count() > 0, plain);
  });
  await test('build-failure-shows-real-error', browser, async ({ page }) => {
    if (process.env.CE_BUILD === '0') pending('CE_BUILD=0');
    await focusEditor(page); await page.keyboard.press('Control+End'); await page.keyboard.insertText('\n}\n');   // a stray closing brace at the end of the file
    await save(page);
    await page.click('[data-testid=fw-build]');
    const t0 = Date.now(); let job = null;
    while (Date.now() - t0 < 900000) { const l = (await api('GET', '/firmware/jobs')).json; const list = Array.isArray(l) ? l : (l?.jobs || []); job = list.sort((a, b) => b.created_at - a.created_at)[0]; if (job && ['FAILED', 'DONE', 'CANCELLED'].includes(job.state)) break; await sleep(3000); }
    R.check('build-failure-shows-real-error: the build with the stray } FAILED', job?.state === 'FAILED', job?.state);
    await page.waitForSelector('[data-testid=fw-problems]', { timeout: 20000 });
    const items = await page.locator('[data-testid=fw-problems] li').allTextContents();
    const firstErr = items.findIndex((t) => /^\s*Error/.test(t)); const firstLib = items.findIndex((t) => /third-party library/.test(t));
    R.check('build-failure-shows-real-error: Problems lists the real compiler error', firstErr >= 0 && /main\.cpp:\d+/.test(items[firstErr]), (items[firstErr] || 'none').slice(0, 120));
    R.check('build-failure-shows-real-error: it comes before the library warnings', firstErr >= 0 && (firstLib < 0 || firstErr < firstLib), `error #${firstErr}, first library warning #${firstLib}`);
    await page.locator('[data-testid=fw-problem]').first().click(); await sleep(800);
    R.check('build-failure-shows-real-error: clicking it opens the file at the line', (await page.locator('.fw-pathbar code:visible').first().textContent()) === MAIN && (await page.locator('.monaco-editor .cursor').count()) > 0);
    await shot(page, 'features-build-failure-problems');
    await resetFile(MAIN);
    R.check('build-failure-shows-real-error: the deliberate error was removed (repository file restored)', statsOf(await storedText(MAIN)).sha === repoSha);
  });
  if (want('theme-and-overflow')) await R.test('theme-and-overflow', async () => {
    for (const theme of ['light', 'dark']) {
      for (const [w, h] of [[1366, 768], [1440, 900], [1920, 1080]]) {
        const c = await fresh(browser, { theme, width: w, height: h });
        const px = await overflowPx(c.page);
        const f = await shot(c.page, `features-${theme}-${w}x${h}`);
        R.check(`theme-and-overflow: ${theme} ${w}x${h} has no horizontal overflow`, px <= 0, `${px} px; ${path.basename(f)}`);
        if (theme === 'dark' && w === 1440) R.check('theme-and-overflow: the dark theme reaches Monaco (vs-dark)', await c.page.evaluate(() => !!document.querySelector('.monaco-editor.vs-dark')));
        if (theme === 'light' && w === 1440) R.check('theme-and-overflow: the light theme reaches Monaco', await c.page.evaluate(() => !!document.querySelector('.monaco-editor.vs') || !document.querySelector('.monaco-editor.vs-dark')));
        await c.ctx.close();
      }
    }
  });
  await browser.close();
} catch (e) {
  R.fail('harness', `fatal: ${String(e && e.stack || e).slice(0, 600)}`);
} finally {
  await stopStack();
  exit = R.finish(path.join(SCRATCH, 'codeeditor-features-results.json'));
}
process.exit(exit);
