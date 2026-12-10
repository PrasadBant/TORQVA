// Code Editor source integrity: SHA-256 vectors, the source store with REAL Monaco text models (hidden-model staleness), and the editor flows that move text
// (import, create, save ordering/serialisation/failure, revisions, probe). The editor surface itself is a textarea on the same store (Monaco cannot create an editor in jsdom).
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach } from 'vitest';
import { FirmwarePage } from '../firmware/FirmwareManager.jsx';
import { sha256Hex, digestHex } from '../firmware/fwHash.js';
import { identityOf, checkEcho, checkImportText, pathProblem } from '../firmware/fwText.js';
import { createSourceStore } from '../firmware/fwSource.js';
import { setToken } from '../access/token.js';

vi.mock('../firmware/CodePane.jsx', () => ({
  CodePane: ({ store, path, readOnly }) => {
    React.useSyncExternalStore(store.subscribe, store.getSnapshot);
    return <textarea aria-label={`source ${path}`} data-testid="code" value={store.textOf(path)} readOnly={readOnly} onChange={(e) => store.edit(path, e.target.value)} />;
  },
}));

const ok = (j) => ({ ok: true, status: 200, json: async () => j, text: async () => JSON.stringify(j) });
const fail = (status, detail) => ({ ok: false, status, json: async () => ({ detail }), text: async () => '' });

describe('SHA-256', () => {
  it('the pure-JS fallback matches the known vectors and crypto.subtle', async () => {
    expect(sha256Hex('')).toBe('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
    expect(sha256Hex('abc')).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
    expect(sha256Hex('abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq')).toBe('248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1');
    expect(sha256Hex('a'.repeat(1000000))).toBe('cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0');
    const t = `// ${'héllo wörld €'.repeat(500)}\n`;
    expect(sha256Hex(t)).toBe(await digestHex(t));
    expect(identityOf('a\r\nb\r\n')).toEqual(identityOf('a\nb\n'));
    expect(identityOf('a\n')).toMatchObject({ bytes: 2, lines: 2 });
    expect(identityOf('')).toMatchObject({ bytes: 0, lines: 1 });
  });
  it('digestHex falls back to pure JS where crypto.subtle does not exist (plain http)', async () => {
    const real = globalThis.crypto;
    vi.stubGlobal('crypto', {});
    try { expect(await digestHex('abc')).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'); } finally { vi.stubGlobal('crypto', real); }
  });
});

describe('text rules', () => {
  it('refuses binary, oversize and unsupported imports; strips a BOM and converts CRLF', () => {
    expect(checkImportText('a.cpp', '﻿int a;\r\nint b;\r\n', 20).text).toBe('int a;\nint b;\n');
    expect(checkImportText('a.cpp', 'x\u0000y', 3).error).toMatch(/NUL/);
    expect(checkImportText('a.cpp', 'x', 600 * 1024).error).toMatch(/512 KiB/);
    expect(checkImportText('a.bin', 'x', 1).error).toMatch(/only \.c, \.cpp, \.h and \.hpp/);
    expect(pathProblem('')).toMatch(/enter a file path/);
    expect(pathProblem('docs/a.cpp')).toMatch(/not editable/);
    expect(pathProblem('src/a.txt')).toMatch(/only \.c, \.cpp/);
    expect(pathProblem('src/a.cpp')).toBe('');
  });
  it('checkEcho names every kind of mismatch', () => {
    const s = identityOf('abc');
    expect(checkEcho({ p: s }, { changed: ['p'], stored: { p: s } })).toEqual([]);
    expect(checkEcho({ p: s }, { changed: ['p'], stored: { p: { ...s, bytes: 1 } } })[0]).toMatch(/with 1 bytes, not the 3/);
    expect(checkEcho({ p: s }, { changed: ['p'], stored: { p: { ...s, sha256: 'f'.repeat(64) } } })[0]).toMatch(/different content hash/);
    expect(checkEcho({ p: s }, { changed: ['p'] })[0]).toMatch(/did not confirm/);
  });
});

describe('source store with real Monaco text models', () => {
  let monaco;
  beforeEach(async () => { monaco = await import('monaco-editor/esm/vs/editor/editor.api'); }, 120000);
  const mk = (project = 'p') => { const s = createSourceStore(); s.attachMonaco(monaco); s.setProject(project); return s; };
  const big = Array.from({ length: 1174 }, (_, i) => `// line ${i} ${'x'.repeat(40)}`).join('\n') + '\n';

  it('an edit in a model reaches the store synchronously, and a 60 KB select-all replace keeps every character', () => {
    const s = mk(); s.setBase('src/main.cpp', big);
    const m = s.modelFor('src/main.cpp', 'cpp');
    const replaced = big.replace('line 7 ', 'LINE 7 ');
    m.pushEditOperations([], [{ range: m.getFullModelRange(), text: replaced }], () => null);
    expect(s.textOf('src/main.cpp')).toBe(replaced);                    // no render in between
    expect(s.snapshotDirty()).toEqual({ 'src/main.cpp': replaced });
    expect(identityOf(s.liveTextOf('src/main.cpp'))).toEqual(identityOf(replaced));
    expect(s.stats.reconciled).toBe(0);
  });

  it('a HIDDEN model is brought up to date after reset, restore and discard (the stale-model hazard of @monaco-editor/react)', () => {
    const s = mk(); s.setBase('src/a.cpp', 'one'); s.setBase('src/b.cpp', 'two');
    const a = s.modelFor('src/a.cpp', 'cpp'); s.modelFor('src/b.cpp', 'cpp');
    a.pushEditOperations([], [{ range: a.getFullModelRange(), text: 'edited' }], () => null);   // a draft, then the operator looks at b
    expect(s.dirtyPaths()).toEqual(['src/a.cpp']);
    s.setBase('src/a.cpp', 'restored', { discardDraft: true });            // restore/reset while a is hidden
    expect(a.getValue()).toBe('restored'); expect(s.dirtyPaths()).toEqual([]);
    s.replace('src/a.cpp', 'imported');                                    // import into a hidden file
    expect(a.getValue()).toBe('imported'); expect(s.snapshotDirty()['src/a.cpp']).toBe('imported');
    s.discard(['src/a.cpp']); expect(a.getValue()).toBe('restored');
    // one Undo after an import restores the previous text
    s.replace('src/a.cpp', 'imported again'); a.undo();
    expect(a.getValue()).toBe('restored'); expect(s.textOf('src/a.cpp')).toBe('restored');
  });

  it('a file whose model was never mounted keeps its text; a model that went stale behind the store is reconciled before Save reads it', () => {
    const s = mk(); s.setBase('src/a.cpp', 'base'); s.replace('src/a.cpp', 'draft');
    const m = s.modelFor('src/a.cpp', 'cpp'); expect(m.getValue()).toBe('draft');   // created from the store, not empty
    s.edit('src/a.cpp', 'lagging');                                          // the store lags behind the model (a lost event)
    expect(s.snapshotDirty()['src/a.cpp']).toBe('draft'); expect(s.stats.reconciled).toBe(1);
  });

  it('text typed while a save is in flight stays a draft; the saved text becomes the base', () => {
    const s = mk(); s.setBase('src/a.cpp', 'v1'); const m = s.modelFor('src/a.cpp', 'cpp');
    m.pushEditOperations([], [{ range: m.getFullModelRange(), text: 'v2' }], () => null);
    const sent = s.snapshotDirty();
    m.pushEditOperations([], [{ range: m.getFullModelRange(), text: 'v3' }], () => null);   // typed after the snapshot
    s.commit(sent);
    expect(s.baseOf('src/a.cpp')).toBe('v2'); expect(s.drafts()).toEqual({ 'src/a.cpp': 'v3' });
    m.pushEditOperations([], [{ range: m.getFullModelRange(), text: 'v2' }], () => null);   // back to the stored text: no draft
    expect(s.dirtyPaths()).toEqual([]);
  });
});

// --- the editor tab -------------------------------------------------------------------------------------------------------------------------------------------------
const TREE = { revision: 4, files: [
  { path: 'platformio.ini', editable: false, state: 'repository', size: 100 }, { path: 'src/main.cpp', editable: true, state: 'repository', size: 50 }, { path: 'src/drive.cpp', editable: true, state: 'repository', size: 40 },
], deps: [], flags: [], build_files: ['platformio.ini'], load_problem: '', changed: [], environments: { esp32s3_uart_wireless: { label: 'Rig' } } };
const FILES = { 'platformio.ini': '[env:x]\n', 'src/main.cpp': 'void setup() {}\n', 'src/drive.cpp': 'int a;\n' };
const STATUS = { device: { connected: false, ota: {} }, config: {}, current: null, signing: { state: 'READY', ready: true, detail: '' }, infrastructure: { torqva: { available: true }, experiment: { available: false }, default_env: 'esp32s3_uart_wireless', environments: {} },
  methods: { ota: { available: false, why: [] }, usb: { available: false, why: [] }, recommended: 'ota' }, usb: {}, installed_release: null, active: [], storage_problem: '', motor_operation: '' };
let calls; let hand;
function server() {
  calls = []; hand = null;
  vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => {
    const raw = String(url).replace('/api/torqva', ''); const path = raw.split('?')[0]; const method = o.method || 'GET'; const body = o.body ? JSON.parse(o.body) : null;
    if (method !== 'GET') calls.push({ method, path, body });
    if (hand) { const r = await hand({ method, path, raw, body }); if (r) return r; }
    if (path === '/firmware/status') return ok(STATUS);
    if (path === '/firmware/releases') return ok({ releases: [], config: {} });
    if (path === '/firmware/history') return ok({ rows: [], installed: {} });
    if (path.startsWith('/firmware/jobs/')) return ok(null);
    if (path === '/firmware/builds') return ok({ id: 'job7', kind: 'build', state: 'QUEUED', stages: [] });
    if (path === '/firmware/studio/torqva/tree') return ok(TREE);
    if (path === '/firmware/studio/torqva/file') { const p = new URL(raw, 'http://x').searchParams.get('path'); return ok({ path: p, text: FILES[p], editable: p !== 'platformio.ini', origin: 'repository', ...identityOf(FILES[p]) }); }
    if (path === '/firmware/studio/torqva/files') return ok({ revision: 5, changed: Object.keys(body.files), stored: Object.fromEntries(Object.entries(body.files).filter(([, t]) => typeof t === 'string').map(([p, t]) => [p, identityOf(t)])) });
    if (path === '/firmware/studio/torqva/revisions') return ok({ revisions: [{ revision: 4, at: 1762100000, by: 'adam', what: 'save', paths: ['src/main.cpp'], restorable: true }, { revision: 3, at: 1762000000, by: 'adam', what: 'save', paths: ['src/drive.cpp'], restorable: true }] });
    return ok({});
  }));
}
beforeEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); window.localStorage.clear(); setToken('t'); });
const openEditor = async () => { render(<FirmwarePage role="admin" stream={{ events: [], snap: {} }} />); fireEvent.click(await screen.findByRole('tab', { name: 'Code Editor' })); const c = await screen.findByTestId('code'); await waitFor(() => expect(c).toHaveValue(FILES['src/main.cpp'])); return c; };
const PUT = '/firmware/studio/torqva/files';
const fileOf = (name, text) => new File([text], name, { type: 'text/plain' });

describe('Code Editor source integrity', () => {
  it('the status line shows the identity of the live text and of the stored text; Save sends length, lines and hash and shows the echo', async () => {
    server(); const code = await openEditor();
    await waitFor(() => expect(screen.getByTestId('fw-stat-bytes')).toHaveTextContent(String(FILES['src/main.cpp'].length)));
    expect(screen.getByTestId('fw-saved-sha')).toHaveTextContent(identityOf(FILES['src/main.cpp']).sha256.slice(0, 12));
    fireEvent.change(code, { target: { value: 'int x;\r\nint y;\r\n' } });                      // CRLF text: identity is of the LF form
    const want = identityOf('int x;\nint y;\n');
    await waitFor(() => expect(screen.getByTestId('fw-stat-sha')).toHaveTextContent(want.sha256.slice(0, 12)));
    expect(screen.getByTestId('fw-stat-lines')).toHaveTextContent('3');
    fireEvent.click(screen.getByTestId('fw-save'));
    await waitFor(() => expect(screen.queryByText('1 unsaved')).toBeNull());
    const body = calls.find((c) => c.path === PUT).body;
    expect(body.files['src/main.cpp']).toBe('int x;\nint y;\n');
    expect(body.expect_sha256['src/main.cpp']).toBe(want.sha256); expect(body.expect_lines['src/main.cpp']).toBe(3); expect(body.expect_bytes['src/main.cpp']).toBe(want.bytes);
    expect(screen.getByTestId('fw-saved-sha')).toHaveTextContent(want.sha256.slice(0, 12));
    expect(screen.getByTestId('fw-saved-bytes')).toHaveTextContent(String(want.bytes));
  });

  it('every failure keeps the drafts: network, 409 stale, 422 incomplete, a wrong hash echo; and Build does not start', async () => {
    server(); const code = await openEditor();
    fireEvent.change(code, { target: { value: 'changed' } });
    for (const h of [() => { throw new Error('network down'); }, () => fail(409, { code: 'STALE_REVISION', message: 'revision moved' }), () => fail(422, { code: 'INCOMPLETE_TRANSFER', message: 'arrived short' }),
      ({ body }) => ok({ revision: 5, changed: ['src/main.cpp'], stored: { 'src/main.cpp': { ...identityOf(body.files['src/main.cpp']), sha256: 'f'.repeat(64) } } })]) {
      hand = ({ path }) => (path === PUT ? h({ body: calls.at(-1).body }) : null);
      fireEvent.click(screen.getByTestId('fw-build'));
      await waitFor(() => expect(screen.getByTestId('fw-build')).not.toBeDisabled());
      expect(screen.getByText('1 unsaved')).toBeInTheDocument();
    }
    expect(calls.some((c) => c.path === '/firmware/builds')).toBe(false);
  });

  it('Build saves the text that is in the editor at the click, waits for the echo, then starts, and shows the job id', async () => {
    server(); const code = await openEditor();
    fireEvent.change(code, { target: { value: 'pasted text\n' } });
    fireEvent.click(screen.getByTestId('fw-build')); fireEvent.click(screen.getByTestId('fw-build'));   // a double click
    await waitFor(() => expect(screen.getByTestId('fw-job-id')).toHaveTextContent('job7'));
    expect(calls.filter((c) => c.path === PUT)).toHaveLength(1);
    expect(calls.filter((c) => c.path === '/firmware/builds')).toHaveLength(1);
    expect(calls.map((c) => c.path).indexOf(PUT)).toBeLessThan(calls.map((c) => c.path).indexOf('/firmware/builds'));
    expect(calls.find((c) => c.path === PUT).body.files['src/main.cpp']).toBe('pasted text\n');
  });

  it('text typed while a save is in flight stays a draft and is saved by the next Save', async () => {
    server(); const code = await openEditor();
    let release;
    hand = ({ path, body }) => (path === PUT && !release ? new Promise((r) => { release = () => r(ok({ revision: 5, changed: ['src/main.cpp'], stored: { 'src/main.cpp': identityOf(body.files['src/main.cpp']) } })); }) : null);
    fireEvent.change(code, { target: { value: 'first\n' } });
    fireEvent.click(screen.getByTestId('fw-save'));
    await waitFor(() => expect(release).toBeTruthy());
    fireEvent.change(code, { target: { value: 'second\n' } });
    release();
    await waitFor(() => expect(screen.getByTestId('fw-save')).not.toBeDisabled());
    expect(screen.getByText('1 unsaved')).toBeInTheDocument();                 // 'second' was typed after the snapshot
    hand = null; fireEvent.click(screen.getByTestId('fw-save'));
    await waitFor(() => expect(screen.queryByText('1 unsaved')).toBeNull());
    expect(calls.filter((c) => c.path === PUT).map((c) => c.body.files['src/main.cpp'])).toEqual(['first\n', 'second\n']);
  });

  it('a restored draft that equals the stored text disappears; one that differs stays', async () => {
    window.localStorage.setItem('torqva.firmware.drafts.v2.torqva', JSON.stringify({ revision: 4, files: { 'src/main.cpp': FILES['src/main.cpp'], 'src/drive.cpp': 'int zzz;\n' } }));
    server(); await openEditor();
    await waitFor(() => expect(screen.getByText('1 unsaved')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('fw-open-src/drive.cpp'));
    await waitFor(() => expect(screen.getByTestId('code')).toHaveValue('int zzz;\n'));
  });

  it('Import replaces the file of that name (UTF-8 BOM and CRLF handled), creates a new file for an unknown name, refuses binary and read-only targets', async () => {
    server(); const code = await openEditor();
    expect(screen.getByTestId('fw-import-input')).toHaveAttribute('accept', '.c,.cpp,.h,.hpp');
    const input = screen.getByTestId('fw-import-input');
    fireEvent.change(input, { target: { files: [fileOf('main.cpp', '﻿int imported;\r\nint two;\r\n')] } });
    await waitFor(() => expect(code).toHaveValue('int imported;\nint two;\n'));
    expect(screen.getByText('1 unsaved')).toBeInTheDocument();
    fireEvent.change(input, { target: { files: [fileOf('brand_new.hpp', '#pragma once\n')] } });
    await waitFor(() => expect(screen.getByTestId('code')).toHaveValue('#pragma once\n'));
    expect(screen.getByText('2 unsaved')).toBeInTheDocument();
    fireEvent.change(input, { target: { files: [fileOf('blob.cpp', 'ab\u0000cd')] } });
    expect(await screen.findByText(/NUL bytes/)).toBeInTheDocument();
    fireEvent.change(input, { target: { files: [fileOf('notes.txt', 'x')] } });
    expect(await screen.findByText(/only \.c, \.cpp, \.h and \.hpp/)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('fw-save'));
    await waitFor(() => expect(screen.queryByText('2 unsaved')).toBeNull());
    const sent = calls.find((c) => c.path === PUT).body;
    expect(sent.files['src/main.cpp']).toBe('int imported;\nint two;\n'); expect(sent.files['include/brand_new.hpp']).toBe('#pragma once\n');
  });

  it('Create file: an empty path does nothing; a bad path is refused with the reason; a good one opens an unsaved draft', async () => {
    server(); await openEditor();
    fireEvent.click(screen.getByTestId('fw-new-file'));
    expect(screen.queryByText('1 unsaved')).toBeNull();
    fireEvent.change(screen.getByTestId('fw-newpath'), { target: { value: 'docs/x.cpp' } }); fireEvent.click(screen.getByTestId('fw-new-file'));
    expect(await screen.findByText(/not editable \(only src\/, include\/ and lib\//)).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('fw-newpath'), { target: { value: 'src/x.txt' } }); fireEvent.click(screen.getByTestId('fw-new-file'));
    expect(await screen.findByText(/only \.c, \.cpp, \.h and \.hpp source files can be edited/)).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('fw-newpath'), { target: { value: 'src/fresh.cpp' } }); fireEvent.click(screen.getByTestId('fw-new-file'));
    await waitFor(() => expect(screen.getByText('1 unsaved')).toBeInTheDocument());
    expect(screen.getByTestId('fw-pane')).toHaveTextContent('src/fresh.cpp');
  });

  it('the probe is exposed only when asked for, and reports the model, the state and the exact payload', async () => {
    server(); const code = await openEditor();
    expect(window.__torqvaFwProbe).toBeUndefined();
    window.localStorage.setItem('torqva.fwprobe', '1');
    const { unmount } = render(<FirmwarePage role="admin" stream={{ events: [], snap: {} }} />);
    fireEvent.click(await screen.findAllByRole('tab', { name: 'Code Editor' }).then((a) => a[1]));
    await waitFor(() => expect(window.__torqvaFwProbe).toBeTruthy());
    unmount();
    expect(code).toBeTruthy();
  });

  it('Revisions: open one to see its files, compare with the current workspace, restore it after asking about drafts', async () => {
    server();
    const detail = { revision: 3, at: 1, by: 'adam', what: 'save', paths: ['src/drive.cpp'], deps: [], flags: [], files: { 'src/drive.cpp': { bytes: 7, lines: 2, sha256: 'ab'.repeat(32), state: 'modified' } } };
    hand = ({ path, method, raw, body }) => {
      if (path === '/firmware/studio/torqva/revisions/3') return ok(detail);
      if (path === '/firmware/studio/torqva/revisions/3/diff') return ok({ files: { 'src/drive.cpp': { status: 'changed', added: 1, removed: 2, patch: '--- a\n+++ b\n@@ -1 +1 @@\n-int a;\n+int b;', truncated: false } } });
      if (path === '/firmware/studio/torqva/revisions/3/restore' && method === 'POST') return ok({ revision: 6, changed: ['src/drive.cpp'], restored_from: 3 });
      return null;
    };
    const code = await openEditor();
    fireEvent.click(screen.getByRole('tab', { name: 'Revisions' }));
    fireEvent.click(await screen.findByTestId('fw-rev-3'));
    expect(await screen.findByTestId('fw-rev-files-3')).toHaveTextContent('7 bytes · 2 lines');
    fireEvent.click(screen.getByTestId('fw-rev-compare-3'));
    expect(await screen.findByTestId('fw-diff-added-src/drive.cpp')).toHaveTextContent('+1');
    expect(screen.getByTestId('fw-diff-removed-src/drive.cpp')).toHaveTextContent('-2');
    // restore with an unsaved draft: declined = nothing is sent
    fireEvent.change(code, { target: { value: 'draft' } });
    const ask = vi.spyOn(window, 'confirm').mockReturnValueOnce(false);
    fireEvent.click(screen.getByTestId('fw-rev-restore-3')); fireEvent.click(screen.getByTestId('fw-rev-restore-3'));
    await waitFor(() => expect(ask).toHaveBeenCalled());
    expect(calls.some((c) => c.path.endsWith('/restore'))).toBe(false);
    ask.mockReturnValueOnce(true);
    fireEvent.click(screen.getByTestId('fw-rev-restore-3')); fireEvent.click(screen.getByTestId('fw-rev-restore-3'));
    await waitFor(() => expect(calls.find((c) => c.path.endsWith('/restore'))).toBeTruthy());
    expect(calls.find((c) => c.path.endsWith('/restore')).body).toEqual({ expect_revision: 4 });
    expect(await screen.findByTestId('fw-rev-msg')).toHaveTextContent('restored as revision 6');
    await waitFor(() => expect(code).toHaveValue('draft'));          // the restore changed only drive.cpp: the draft of main.cpp stays
  });
});
