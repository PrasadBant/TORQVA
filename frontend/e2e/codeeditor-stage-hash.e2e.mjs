// Code Editor source-integrity harness: reproduces the owner's workflow in a REAL browser (Chrome via playwright-core) against an ISOLATED stack and records
// (bytes, lines, first-12 sha256) of the SAME text at every stage, in the order it travels:
//   clipboard -> Monaco model -> React state -> API payload (PUT .../files) -> stored file -> stored revision -> build snapshot.files -> build snapshot.workspace
//   -> the file in the PlatformIO workspace -> that file again after the build (the compiler input)
// A mismatch is a FAIL that names the FIRST stage that diverged. Stages the product does not expose yet (the probe window.__torqvaFwProbe, snapshot.files / .workspace)
// are reported as n/a, and a copy-out of the Monaco model through the clipboard stands in for the probe's model stage.
//
//   node e2e/codeeditor-stage-hash.e2e.mjs            (from frontend/; starts and stops its own isolated stack on 8013 / 5182 with the SIMULATED board)
//   CE_ONLY=paste-immediate-build,node-fetch-sanity node e2e/codeeditor-stage-hash.e2e.mjs      (run a subset)
//   CE_HEAVY=0 skips the one real, complete Build & Flash compile;  CE_REUSE=1 ... uses a stack that is already running (see codeeditor-lib.mjs)
// Never uses the owner's stack. The SIMULATED board is test-only: see scripts/development/code_editor_review_env.py.
import fs from 'fs';
import path from 'path';
import {
  Report, SCRATCH, api, cancelActiveJobs, copyOutModel, fmt, hasProbe, launch, lf, linesOf, newContext, oneLineChanged, openEditor, openFile, pasteViaClipboard, pasteViaEvent, pasteViaInsertText,
  probeModel, probeState, probePayloads, probeReconciled, statusBar, recordPuts, repoMain, resetFile, signIn, sleep, startStack, statsOf, stack, stopStack, studioFile, tab, waitJob, focusEditor, pending,
} from './codeeditor-lib.mjs';

const R = new Report('codeeditor-stage-hash');
const ONLY = (process.env.CE_ONLY || '').split(',').filter(Boolean);
const HEAVY = process.env.CE_HEAVY !== '0';
const want = (n) => !ONLY.length || ONLY.includes(n);
const MAIN = 'src/main.cpp';
const repo = repoMain();
const repoStats = statsOf(repo);
const TERMINAL = ['DONE', 'FAILED', 'CANCELLED', 'ROLLED_BACK', 'INTERRUPTED'];
let uniq = 0;
const tag = (n) => `${n}-${Date.now().toString(36)}-${++uniq}`;

// ------------------------------------------------------------------------------------------------ stage table
const eqStats = (a, b) => !!a && !!b && a.bytes === b.bytes && a.sha === b.sha && a.lines === b.lines;
function report(name, expected, stages) {
  console.log(`\n  [${name}] expected ${fmt(expected)}`);
  let first = null;
  for (const s of stages) {
    const st = s.stats; const ok = st == null ? null : eqStats(st, expected);
    const lineNote = st && ok && st.lines !== expected.lines && st.lines !== expected.lines + 1 ? '  (line count convention differs)' : st && ok && st.lines !== expected.lines ? '  (counts the empty last line)' : '';
    console.log(`    ${ok === null ? 'n/a ' : ok ? 'ok  ' : 'DIFF'} ${s.stage.padEnd(30)} ${fmt(st).padEnd(34)} ${s.note || ''}${lineNote}`);
    if (ok === false && !first) first = s.stage;
  }
  return first;
}
function verdict(name, expected, stages, { requireStages = [] } = {}) {
  const first = report(name, expected, stages);
  const missing = requireStages.filter((r) => !stages.find((s) => s.stage === r && s.stats));
  if (first) R.fail(name, `first diverging stage: ${first}`);
  else if (missing.length) R.fail(name, `a required stage produced nothing: ${missing.join(', ')}`);
  else R.pass(name, `all ${stages.filter((s) => s.stats).length} observed stages equal ${fmt(expected)}`);
  const na = stages.filter((s) => !s.stats).map((s) => s.stage);
  if (na.length) console.log(`    (not observable yet: ${na.join(', ')})`);
}

/** What the PAGE holds for the active file `p` right now: the live Monaco model and React state through the probe, the status bar the user reads, and the last save payload. */
async function uiStages(page, p) {
  const out = [];
  out.push({ stage: 'Monaco model (probe.model)', stats: await probeModel(page, p), note: 'window.__torqvaFwProbe' });
  out.push({ stage: 'React state (probe.state)', stats: await probeState(page, p) });
  const sb = await statusBar(page);
  out.push({ stage: 'status bar (fw-stat-*)', stats: sb ? { bytes: sb.bytes, lines: sb.lines, sha: sb.sha } : null, note: sb ? `state=${sb.state}` : '' });
  const pl = (await probePayloads(page)).filter((x) => x.path === p).pop();
  out.push({ stage: 'API payload (probe.payloads)', stats: pl ? { bytes: pl.bytes, lines: pl.lines, sha: String(pl.sha256 || '').slice(0, 12) } : null, note: pl ? `revision ${pl.revision}` : 'no save yet' });
  return out;
}
const UI_REQUIRED = ['Monaco model (probe.model)', 'React state (probe.state)', 'status bar (fw-stat-*)'];

async function jobsSince(sec) {
  const r = await api('GET', '/firmware/jobs'); const list = Array.isArray(r.json) ? r.json : (r.json?.jobs || []);
  return list.filter((j) => j.created_at >= sec - 3).sort((a, b) => b.created_at - a.created_at);
}
const shaStat = (o) => (o && typeof o.bytes === 'number' ? { bytes: o.bytes, lines: o.lines, sha: String(o.sha256 || o.sha || '').slice(0, 12) } : null);
const readWorkspaceFile = (env, p) => { if (!stack.fwDir || !env) return null; const f = path.join(stack.fwDir, 'build', env, 'project', p); try { return fs.readFileSync(f, 'utf8'); } catch { return null; } };

/** Everything the backend can tell about `p` after a save and (optionally) a build job. */
async function backendStages(p, job, put) {
  const out = [];
  const pl = put?.body?.files?.[p];
  out.push({ stage: 'API payload (PUT body)', stats: typeof pl === 'string' ? statsOf(pl) : null, note: put ? `${put.raw?.length} raw chars; expect_bytes=${put.body?.expect_bytes?.[p]}` : 'no PUT seen' });
  const f = await studioFile(p);
  const text = f.json?.text;
  out.push({ stage: 'stored file (GET .../file)', stats: typeof text === 'string' ? statsOf(text) : null, note: f.status !== 200 ? `HTTP ${f.status}` : '' });
  if (f.json && 'sha256' in f.json) out.push({ stage: 'stored file: backend-reported', stats: shaStat(f.json), note: 'bytes/lines/sha256 fields of GET .../file' });
  const tree = await api('GET', '/firmware/studio/torqva/tree');
  const rev = tree.json?.revision;
  const rf = rev != null ? await api('GET', `/firmware/studio/torqva/revisions/${rev}/file?path=${encodeURIComponent(p)}`) : null;
  out.push({ stage: `stored revision ${rev} file`, stats: typeof rf?.json?.text === 'string' ? statsOf(rf.json.text) : null, note: rf && rf.status !== 200 ? `HTTP ${rf.status}` : '' });
  if (job) {
    const sn = job.snapshot || {};
    out.push({ stage: 'build snapshot.files', stats: shaStat(sn.files?.[p] || job.files?.[p]), note: sn.files ? '' : 'not in the job yet' });
    out.push({ stage: 'build snapshot.workspace', stats: shaStat(sn.workspace?.[p] || job.workspace?.[p]), note: sn.workspace ? '' : 'not in the job yet' });
    const w = readWorkspaceFile(job.env, p);
    out.push({ stage: 'PlatformIO workspace file', stats: w == null ? null : statsOf(w), note: `${job.env}/project/${p}` });
  }
  return { stages: out, rev };
}

/** Wait for the build job the page started, cancel it once it compiles (or take it to the end when `toEnd`). */
async function followJob(page, sinceSec, { toEnd = false, kind = null } = {}) {
  let job = null;
  for (let i = 0; i < 40 && !job; i++) { job = (await jobsSince(sinceSec)).find((j) => !kind || j.kind === kind) || null; if (!job) await sleep(500); }
  if (!job) return null;
  const t0 = Date.now();
  while (Date.now() - t0 < (toEnd ? 1200000 : 240000)) {
    job = (await api('GET', `/firmware/jobs/${job.id}`)).json || job;
    if (TERMINAL.includes(job.state)) break;
    if (!toEnd && (['COMPILING', 'SIGNING'].includes(job.state))) break;
    await sleep(toEnd ? 4000 : 800);
  }
  return job;
}
async function stopJob(job) { if (job && !TERMINAL.includes(job.state)) await api('POST', `/firmware/jobs/${job.id}/cancel`, {}); await cancelActiveJobs(); }

async function freshPage(browser, { theme = 'light', probe = true } = {}) {
  const c = await newContext(browser, { theme, probe });
  c.page.on('dialog', (d) => d.accept().catch(() => {}));
  await signIn(c.page);
  return c;
}

const isolateMain = async () => { await cancelActiveJobs(); await resetFile(MAIN); };

// ------------------------------------------------------------------------------------------------ the owner's workflow: paste -> immediate Build / Build & Flash
async function pasteScenario(browser, name, { method, action }, existing = null) {
  const { page, errors } = existing || await freshPage(browser);
  if (!existing) { await isolateMain(); await openEditor(page); }
  const exp = oneLineChanged(repo, tag(name)); const expected = statsOf(exp.text);
  const before = (await modelText(page)).text;
  if (!existing) R.check(`${name}: the editor opened the real repository source (${fmt(repoStats)})`, statsOf(before).sha === repoStats.sha, fmt(statsOf(before)));
  const puts = recordPuts(page);
  const t0 = Math.floor(Date.now() / 1000);
  let clip = null;
  if (method === 'ctrl-v') clip = await pasteViaClipboard(page, exp.text);
  else if (method === 'paste-event') await pasteViaEvent(page, exp.text);
  else {
    await pasteViaInsertText(page, exp.text);
    const pre = statsOf((await modelText(page)).text);
    if (pre.sha !== expected.sha) {   // the Monaco model is wrong BEFORE any TORQVA save/build code ran: Chrome's Input.insertText of 60 KB into Monaco's textarea (observed: 3,246,368 bytes, ~54 copies), not a product path
      console.log(`    insertText: Monaco model holds ${fmt(pre)} instead of ${fmt(expected)} before any save: harness/Monaco artefact`);
      await page.context().close();
      pending(`${name}: page.keyboard.insertText of 60 KB corrupts the Monaco model itself (${pre.bytes} bytes) before any product code runs; the owner's paste paths (Ctrl+V, paste event) are the valid variants`);
    }
  }
  // IMMEDIATELY: no waiting between the paste and the click
  if (action === 'build') await page.click('[data-testid=fw-build]');
  else if (action === 'build_flash') { await page.click('[data-testid=fw-build-flash]'); await page.click('[data-testid=fw-build-flash]'); }
  const tClick = Date.now();
  const stages = [{ stage: 'expected source in the harness', stats: expected }];
  if (clip != null) stages.push({ stage: 'clipboard (readText after write)', stats: statsOf(clip) });
  const m = await modelText(page, MAIN);
  stages.push({ stage: 'Monaco model (copy-out)', stats: statsOf(m.text) });
  stages.push(...(await uiStages(page, MAIN)).filter((x) => x.stage !== 'API payload (probe.payloads)'));
  for (let i = 0; i < 60 && !puts.length; i++) await sleep(250);
  const kind = action === 'build_flash' ? 'build_flash' : 'build';
  const toEnd = action === 'build_flash' && HEAVY && name === HEAVY_NAME;
  const job = await followJob(page, t0, { toEnd, kind: null });
  const { stages: bs } = await backendStages(MAIN, job, puts[puts.length - 1]);
  stages.push(...bs);
  if (job) { const w2 = readWorkspaceFile(job.env, MAIN); stages.push({ stage: 'compiler input (workspace file after build)', stats: w2 == null ? null : statsOf(w2), note: `job ${job.id} ${job.state} (${job.kind})` }); }
  console.log(`    save-before-build: first PUT at +${puts[0] ? puts[0].at - tClick : 'none'} ms after the click; ${puts.length} PUT(s); job ${job ? `${job.kind}/${job.state}` : 'NONE'}`);
  stages.push(...(await uiStages(page, MAIN)).filter((x) => x.stage === 'API payload (probe.payloads)'));
  verdict(name, expected, stages, { requireStages: ['stored file (GET .../file)', 'API payload (PUT body)', 'API payload (probe.payloads)', ...UI_REQUIRED] });
  R.check(`${name}: a build job started from the saved text (not before the save)`, !!job && (!!puts.length), job ? `${job.kind} ${job.state}` : 'no job');
  if (toEnd && job) {
    R.check(`${name}: the full Build & Flash reached DONE with the identity verified`, job.state === 'DONE' && job.result?.outcome === 'INSTALLED_VERIFIED', `${job.state} ${job.result?.outcome || ''} ${job.reason || job.detail || ''}`);
    const fm = (await api('GET', '/firmware/status')).json;
    R.check(`${name}: the (simulated) board reports the new version`, fm?.device?.firmware === job.version, `${fm?.device?.firmware} vs ${job.version}`);
  }
  R.check(`${name}: no page errors`, errors.filter((e) => !/WebSocket|ws:/.test(e)).length === 0, errors.slice(0, 2).join(' | '));
  await stopJob(job);
  if (!existing) await page.context().close();
}
const modelText = async (page) => ({ text: await copyOutModel(page), via: 'copy-out' });
const HEAVY_NAME = 'paste-immediate-build-flash';

// ------------------------------------------------------------------------------------------------ main
let exit = 1;
try {
  await startStack({ simulated: true });
  console.log(`stack ready; firmware dir ${stack.fwDir}`);
  const { browser } = await launch();     // one Chrome; each scenario gets its own context (own storage, own drafts)

  if (want('node-fetch-sanity')) await R.test('node-fetch-sanity', async () => {   // harness sanity: no browser, no Monaco
    await isolateMain();
    const exp = oneLineChanged(repo, tag('sanity'));
    const cur = (await api('GET', '/firmware/studio/torqva/tree')).json;
    const put = await api('PUT', '/firmware/studio/torqva/files', { files: { [MAIN]: exp.text }, expect_revision: cur.revision, expect_bytes: { [MAIN]: statsOf(exp.text).bytes } });
    R.check('node-fetch-sanity: the backend accepts the PUT', put.status === 200, `${put.status} ${put.text.slice(0, 120)}`);
    const { stages } = await backendStages(MAIN, null, { body: { files: { [MAIN]: exp.text }, expect_bytes: {} }, raw: exp.text });
    verdict('node-fetch-sanity (harness vs backend, no browser)', statsOf(exp.text), stages, { requireStages: ['stored file (GET .../file)'] });
    const bad = await api('PUT', '/firmware/studio/torqva/files', { files: { [MAIN]: exp.text + '\n// x' }, expect_revision: put.json?.revision, expect_bytes: { [MAIN]: statsOf(exp.text).bytes } });
    R.check('node-fetch-sanity: a wrong expect_bytes is refused and nothing is saved', bad.status >= 400 && (await studioFile(MAIN)).json?.text === lf(exp.text), `HTTP ${bad.status} ${bad.json?.code || bad.json?.detail?.code || ''}`);
    await resetFile(MAIN);
  });

  if (want('paste-immediate-build')) await R.test('paste-immediate-build', () => pasteScenario(browser, 'paste-immediate-build', { method: 'ctrl-v', action: 'build' }));
  if (want('paste-event-immediate-build')) await R.test('paste-event-immediate-build', () => pasteScenario(browser, 'paste-event-immediate-build', { method: 'paste-event', action: 'build' }));
  if (process.env.CE_INSERT === '1' && want('inserttext-immediate-build')) await R.test('inserttext-immediate-build', () => pasteScenario(browser, 'inserttext-immediate-build', { method: 'insert-text', action: 'build' }).catch((e) => { if (e.pending || !/Timeout/.test(String(e.message))) throw e; pending('page.keyboard.insertText of 60 KB leaves the page unresponsive (click timed out; seen to corrupt the Monaco model to 3.2 MB on another run): a Chrome/CDP input artefact before any TORQVA save code, not a product path'); }));
  if (want(HEAVY_NAME)) await R.test(HEAVY_NAME, () => pasteScenario(browser, HEAVY_NAME, { method: 'ctrl-v', action: 'build_flash' }));

  if (want('paste-loop-5')) await R.test('paste-loop-5', async () => {   // the owner's workflow, five times in a row in ONE page: Ctrl+A, paste, immediate Build
    const c = await freshPage(browser); await isolateMain(); await openEditor(c.page);
    for (let i = 1; i <= 5; i++) { console.log(`  --- repetition ${i}/5`); await pasteScenario(browser, `paste-loop-5 #${i}`, { method: 'ctrl-v', action: 'build' }, c); await sleep(300); }
    R.check('paste-loop-5: the editor never reconciled (no text was replaced behind the user)', (await probeReconciled(c.page)) === 0 || (await probeReconciled(c.page)) == null, String(await probeReconciled(c.page)));
    await c.page.context().close();
  });

  if (want('paste-wait-save-build')) await R.test('paste-wait-save-build', async () => {
    const name = 'paste-wait-save-build';
    const { page } = await freshPage(browser); await isolateMain(); await openEditor(page);
    const exp = oneLineChanged(repo, tag(name)); const expected = statsOf(exp.text); const puts = recordPuts(page);
    const clip = await pasteViaClipboard(page, exp.text); await sleep(2500);
    await page.click('[data-testid=fw-save]'); await page.waitForSelector('text=/Saved as revision \\d+/', { timeout: 20000 });
    const t0 = Math.floor(Date.now() / 1000); await page.click('[data-testid=fw-build]');
    const job = await followJob(page, t0);
    const m = await modelText(page);
    const { stages } = await backendStages(MAIN, job, puts[puts.length - 1]);
    verdict(name, expected, [{ stage: 'clipboard', stats: statsOf(clip) }, { stage: 'Monaco model (copy-out)', stats: statsOf(m.text) }, ...(await uiStages(page, MAIN)), ...stages], { requireStages: ['stored file (GET .../file)'] });
    await stopJob(job); await page.context().close();
  });

  if (want('import-file-chooser')) await R.test('import-file-chooser', async () => {
    const name = 'import-file-chooser';
    const { page } = await freshPage(browser); await isolateMain(); await openEditor(page);
    if (!(await page.locator('[data-testid=fw-import-input]').count())) pending('needs FE-Core feature fw-import / fw-import-input');
    const exp = oneLineChanged(repo, tag(name)); const expected = statsOf(exp.text); const puts = recordPuts(page);
    const dir = path.join(SCRATCH, 'codeeditor-import'); fs.mkdirSync(dir, { recursive: true }); const f = path.join(dir, 'main.cpp'); fs.writeFileSync(f, exp.text);   // the importer replaces the file with the same name
    await page.setInputFiles('[data-testid=fw-import-input]', f); await sleep(800);
    const m = await modelText(page);
    await page.click('[data-testid=fw-save]'); await page.waitForSelector('text=/Saved as revision \\d+/', { timeout: 20000 });
    const { stages } = await backendStages(MAIN, null, puts[puts.length - 1]);
    verdict(name, expected, [{ stage: 'Monaco model (copy-out)', stats: statsOf(m.text) }, ...(await uiStages(page, MAIN)), ...stages], { requireStages: ['stored file (GET .../file)'] });
    await page.context().close();
  });

  const typed = async (page, text) => { await focusEditor(page); await page.keyboard.press('Control+End'); await page.keyboard.insertText(text); };
  if (want('switch-files-and-back-save')) await R.test('switch-files-and-back-save', async () => {
    const name = 'switch-files-and-back-save';
    const { page } = await freshPage(browser); await isolateMain(); await openEditor(page);
    const tree = (await api('GET', '/firmware/studio/torqva/tree')).json;
    const other = (tree.files.find((f) => f.editable && f.path !== MAIN && /^src\/.*\.(cpp|h)$/.test(f.path)) || tree.files.find((f) => f.editable && f.path !== MAIN)).path;
    const puts = recordPuts(page);
    await typed(page, `\n// A-${tag('a')}`);
    await openFile(page, other); await typed(page, `\n// B-${tag('b')}`);
    const bModel = (await modelText(page, other)).text;
    await openFile(page, MAIN);
    const aModel = (await modelText(page, MAIN)).text;
    await page.click('[data-testid=fw-save]'); await page.waitForSelector('text=/Saved as revision \\d+/', { timeout: 20000 });
    const a = (await backendStages(MAIN, null, puts[puts.length - 1])).stages; const b = (await backendStages(other, null, puts[puts.length - 1])).stages;
    verdict(`${name} (${MAIN}: model before Save vs stored)`, statsOf(aModel), [{ stage: 'Monaco model before Save', stats: statsOf(aModel) }, ...a], { requireStages: ['stored file (GET .../file)'] });
    verdict(`${name} (${other}: model before Save vs stored)`, statsOf(bModel), [{ stage: 'Monaco model before Save', stats: statsOf(bModel) }, ...b], { requireStages: ['stored file (GET .../file)'] });
    await resetFile(other); await page.context().close();
  });

  if (want('reset-then-edit-save')) await R.test('reset-then-edit-save', async () => {
    const name = 'reset-then-edit-save';
    await isolateMain();
    const mod = oneLineChanged(repo, tag('seed')); const cur = (await api('GET', '/firmware/studio/torqva/tree')).json;
    await api('PUT', '/firmware/studio/torqva/files', { files: { [MAIN]: mod.text }, expect_revision: cur.revision });
    const { page } = await freshPage(browser); await openEditor(page);
    const before = statsOf((await modelText(page)).text);
    R.check(`${name}: the editor opened the modified workspace file`, before.sha === statsOf(mod.text).sha, fmt(before));
    const btn = page.getByRole('button', { name: 'Reset to repository' });
    if (!(await btn.count())) pending('Reset to repository button not present');
    await btn.click(); await sleep(1500);
    const afterReset = statsOf((await modelText(page)).text);
    R.check(`${name}: Reset to repository shows exactly the repository file`, afterReset.sha === repoStats.sha, fmt(afterReset));
    const puts = recordPuts(page);
    await typed(page, `\n// R-${tag('r')}`);
    const m = (await modelText(page)).text;
    await page.click('[data-testid=fw-save]'); await page.waitForSelector('text=/Saved as revision \\d+/', { timeout: 20000 });
    const { stages } = await backendStages(MAIN, null, puts[puts.length - 1]);
    verdict(name, statsOf(m), [{ stage: 'Monaco model before Save', stats: statsOf(m) }, ...stages], { requireStages: ['stored file (GET .../file)'] });
    await resetFile(MAIN); await page.context().close();
  });

  if (want('reload-with-draft-then-save')) await R.test('reload-with-draft-then-save', async () => {
    const name = 'reload-with-draft-then-save';
    const { page } = await freshPage(browser); await isolateMain(); await openEditor(page);
    const exp = oneLineChanged(repo, tag(name)); const expected = statsOf(exp.text);
    await pasteViaClipboard(page, exp.text); await sleep(1500);                              // the draft is written 600 ms after the last change
    await page.reload(); await page.waitForSelector('[data-testid=fw-strip]', { timeout: 30000 });
    await openEditor(page);
    const m = await modelText(page); const puts = recordPuts(page);
    R.check(`${name}: the draft survived the reload byte for byte`, statsOf(m.text).sha === expected.sha, `${fmt(statsOf(m.text))} via ${m.via}`);
    await page.click('[data-testid=fw-save]'); await page.waitForSelector('text=/Saved as revision \\d+/', { timeout: 20000 });
    const { stages } = await backendStages(MAIN, null, puts[puts.length - 1]);
    verdict(name, expected, [{ stage: `Monaco model after reload (${m.via})`, stats: statsOf(m.text) }, ...stages], { requireStages: ['stored file (GET .../file)'] });
    await page.context().close();
  });

  if (want('two-tabs-stale-revision')) await R.test('two-tabs-stale-revision', async () => {
    const name = 'two-tabs-stale-revision';
    await isolateMain();
    const A = await freshPage(browser); await openEditor(A.page);
    const B = await freshPage(browser); await openEditor(B.page);
    const ea = oneLineChanged(repo, tag('tabA')); const eb = oneLineChanged(repo, tag('tabB'));
    await pasteViaClipboard(A.page, ea.text); await A.page.click('[data-testid=fw-save]'); await A.page.waitForSelector('text=/Saved as revision \\d+/', { timeout: 20000 });
    await pasteViaClipboard(B.page, eb.text); await B.page.click('[data-testid=fw-save]'); await sleep(2500);
    const stored = (await studioFile(MAIN)).json?.text;
    R.check(`${name}: the second tab's stale Save did not silently overwrite the first tab's revision`, stored != null && statsOf(stored).sha === statsOf(ea.text).sha, `stored ${fmt(statsOf(stored || ''))}, A ${fmt(statsOf(ea.text))}`);
    const msg = await B.page.locator('[role=alert], .tq-error, [data-testid=fw-stale-overwrite]').first().textContent({ timeout: 3000 }).catch(() => null);
    R.check(`${name}: the second tab is told about it`, !!msg, (msg || 'no message').replace(/\s+/g, ' ').slice(0, 120));
    await resetFile(MAIN); await A.page.context().close(); await B.page.context().close();
  });

  await browser.close();
} catch (e) {
  R.fail('harness', `fatal: ${String(e && e.stack || e).slice(0, 600)}`);
} finally {
  await stopStack();
  exit = R.finish(path.join(SCRATCH, 'codeeditor-stage-hash-results.json'));
}
process.exit(exit);
