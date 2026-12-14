// Firmware Manager UI (wave 2): resizable explorer and output panels (keyboard, double-click reset, persisted), the visible Import action, plain-words error codes, the status line
// states, the Problems ordering with the library badge, the output copy button, and the truthful History / job states (INTERRUPTED, EXPIRED, CANCELLED, reconciled, drive state).
import React from 'react';
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach } from 'vitest';
import { FirmwarePage } from '../firmware/FirmwareManager.jsx';
import { Resizer, usePersistedSize } from '../firmware/Resizer.jsx';
import { EditorStatus } from '../firmware/EditorStatus.jsx';
import { FwError } from '../firmware/FwError.jsx';
import { ERROR_WORDS, explainError, releaseStatus, sortDiagnostics } from '../firmware/fwUtil.js';
import { identityOf } from '../firmware/fwText.js';
import { setToken } from '../access/token.js';

vi.mock('../firmware/CodePane.jsx', () => ({
  CodePane: ({ store, path, readOnly }) => {
    React.useSyncExternalStore(store.subscribe, store.getSnapshot);
    return <textarea aria-label={`source ${path}`} data-testid="code" value={store.textOf(path)} readOnly={readOnly} onChange={(e) => store.edit(path, e.target.value)} />;
  },
}));

const ok = (j) => ({ ok: true, status: 200, json: async () => j, text: async () => JSON.stringify(j) });
const fail = (status, detail) => ({ ok: false, status, json: async () => ({ detail }), text: async () => '' });
const INFO = { cap: 1, why: '', run: 'ota_0', psz: 3342336, pend: 0, last: '', lver: '', blk: '', busy: 0 };
const CHECKS = Object.fromEntries(['image', 'chip', 'partition', 'integrity', 'signature'].map((k) => [k, { status: 'VERIFIED', detail: 'ok' }]));
const REL = { id: '0123456789ab', sha256: '0123456789ab' + '0'.repeat(52), version: '3.1.0', name: 'rig-3.1.0.bin', size: 956016, profile: '', deployable: true, source: 'uploaded', checks: CHECKS,
  methods: { ota: { available: true, why: [] }, usb: { available: false, why: ['no serial port'], port: null }, recommended: 'ota' } };
const DEVICE = { connected: true, connection: 'CONNECTED', handshake: true, device_id: 'RIG-1', firmware: '3.0.1', chip: 'ESP32-S3', transport: { kind: 'wifi', remote: '192.168.1.50' }, session_active: true, drive: 'IDLE', ota: INFO,
  profile: '', profile_label: 'production', build: { src: 'abcdef0123456789', build: 'b', elf: 'e', ts_unix: 1 }, telemetry_fresh: true };
function status(over = {}) {
  return { device: DEVICE, config: {}, current: null, signing: { state: 'READY', ready: true, detail: 'signed' }, infrastructure: { torqva: { available: true, version: '6.1' }, experiment: { available: false, error: 'docker not found' }, default_env: 'esp32s3_uart_wireless', environments: {}, active: [] },
    methods: { ota: { available: true, why: [] }, usb: { available: false, why: ['no serial port'] }, recommended: 'ota' }, usb: {}, installed_release: { id: 'aaaaaaaaaaaa', version: '3.0.1', build_env: 'esp32s3_uart_wireless' },
    active: [], storage_problem: '', motor_operation: 'Firmware updates never enable motor operation.', ...over };
}
const TREE = { revision: 4, files: [
  { path: 'platformio.ini', editable: false, state: 'repository', size: 100 }, { path: 'src/main.cpp', editable: true, state: 'repository', size: 50 }, { path: 'src/drive.cpp', editable: true, state: 'repository', size: 40 },
], deps: ['bblanchon/ArduinoJson@^7.0.0'], flags: [], build_files: ['platformio.ini'], load_problem: '', changed: [], environments: { esp32s3_uart_wireless: { label: 'CH343 UART + Wi-Fi link (rig default)' }, esp32s3: { label: 'Native USB' } } };
const FILES = { 'platformio.ini': '[env:esp32s3]\n', 'src/main.cpp': 'void setup() {}\nint answer = 41;\n', 'src/drive.cpp': 'int answer = 40;\n' };
const row = (over = {}) => ({ id: 'bbbbbbbbbbbb', version: '3.0.0', name: '3.0.0', status: 'PREVIOUS', recovered: false, installed: false, source: 'built', built_at: 1762100000, uploaded_at: null, at: 1762100000, size: 900000, sha256: 'b'.repeat(64), profile: '',
  profile_label: 'production', deployable: true, signature: 'VERIFIED', checks: CHECKS, source_hash: 'c'.repeat(64), build_env: 'esp32s3_uart_wireless', workspace_revision: 2, changed_files: ['src/main.cpp'], built_by: 'adam', build_seconds: 61, attempts: [],
  last_result: null, restore: { available: true, kind: 'slot', why: [], label: 'Switch to the previous slot (rollback supported by the bootloader)' }, ...over });

let calls; let state;
function server(over = {}) {
  calls = [];
  state = { st: status(), job: null, tree: TREE, files: FILES, history: { rows: [], installed: { version: '3.0.1', source_hash: null, release_id: null, listed: false, connected: true, device_id: 'RIG-1' } }, ...over };
  vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => {
    const raw = String(url).replace('/api/torqva', '');
    const path = raw.split('?')[0];
    const method = o.method || 'GET';
    const body = o.body ? JSON.parse(o.body) : null;
    if (method !== 'GET') calls.push({ method, path, body });
    if (state.handler) { const r = state.handler({ method, path, raw, body }); if (r) return r; }
    if (path === '/firmware/status') return ok(state.st);
    if (path === '/firmware/releases') return ok({ releases: state.releases || [REL], config: {} });
    if (path.startsWith('/firmware/releases/')) return ok(REL);
    if (path === '/firmware/history') return ok(state.history);
    if (path.startsWith('/firmware/jobs/')) return ok(state.job);
    if (path === '/firmware/flash' || path === '/firmware/restore' || path === '/firmware/build-flash' || path === '/firmware/builds') return ok(state.started || { id: 'job1', kind: 'flash', state: 'QUEUED', stages: [] });
    if (path === '/firmware/studio/torqva/tree') return ok(state.tree);
    if (path === '/firmware/studio/torqva/file') { const p = new URL(raw, 'http://x').searchParams.get('path'); return ok({ path: p, text: state.files[p], editable: !raw.includes('platformio'), origin: 'repository', ...identityOf(state.files[p] ?? '') }); }
    if (path === '/firmware/studio/torqva/files') return ok({ revision: 5, changed: Object.keys(body.files), stored: Object.fromEntries(Object.entries(body.files).filter(([, t]) => typeof t === 'string').map(([p, t]) => [p, identityOf(t)])) });
    if (path === '/firmware/studio/torqva/revisions') return ok({ revisions: [{ revision: 4, at: 1762100000, by: 'adam', what: 'save', paths: ['src/main.cpp'] }] });
    return ok({});
  }));
}
beforeEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); window.localStorage.clear(); setToken('t'); });
const page = (role = 'admin') => render(<FirmwarePage role={role} stream={{ events: [], snap: {} }} />);
const tab = async (name) => { fireEvent.click(await screen.findByRole('tab', { name })); };


const openEditor = async (role = 'admin') => { page(role); await tab('Code Editor'); await screen.findByTestId('fw-editor'); return screen.findByTestId('code'); };
const sep = (id) => screen.getByTestId(id);

describe('plain-words error codes', () => {
  const CODES = ['INCOMPLETE_TRANSFER', 'LARGE_SHRINK', 'STALE_REVISION', 'READ_ONLY', 'BINARY_CONTENT', 'DUPLICATE_VERSION', 'BUSY', 'WORKSPACE_MISMATCH', 'RELEASE_MISMATCH', 'NOT_DEPLOYABLE'];
  it('every code the Code Editor and the deployment can report has a title and an explanation', () => {
    expect(Object.keys(ERROR_WORDS).sort()).toEqual([...CODES].sort());
    for (const c of CODES) { const x = explainError(Object.assign(new Error('backend text'), { code: c })); expect(x.code).toBe(c); expect(x.title.length).toBeGreaterThan(10); expect(x.text.length).toBeGreaterThan(30); expect(x.detail).toBe('backend text'); }
  });
  it('a job error that begins with the code is translated too; an unknown code is not', () => {
    expect(explainError('NOT_DEPLOYABLE: the stored image does not pass every check').code).toBe('NOT_DEPLOYABLE');
    expect(explainError('NOT_DEPLOYABLE: the stored image does not pass every check').detail).toBe('the stored image does not pass every check');
    expect(explainError(new Error('HTTP 500'))).toBeNull();
    expect(explainError(Object.assign(new Error('x'), { code: 'SOMETHING_ELSE' }))).toBeNull();
    expect(explainError(null)).toBeNull();
  });
  it('FwError shows the plain title, the explanation and the backend message; an unknown error keeps the plain box', () => {
    const { rerender } = render(<FwError error={Object.assign(new Error('src/main.cpp: 10 bytes sent, 8 stored'), { code: 'INCOMPLETE_TRANSFER' })} />);
    expect(screen.getByRole('alert')).toHaveTextContent('The text did not arrive complete');
    expect(screen.getByTestId('fw-error-detail')).toHaveTextContent('10 bytes sent, 8 stored');
    rerender(<FwError error={new Error('boom')} />);
    expect(screen.getByRole('alert')).toHaveTextContent('boom');
    expect(screen.queryByTestId('fw-error-detail')).toBeNull();
  });
  it('a refused save in the Code Editor is explained in plain words and the draft stays', async () => {
    server({ handler: ({ path, method }) => (path === '/firmware/studio/torqva/files' && method === 'PUT' ? fail(409, { code: 'STALE_REVISION', message: 'the workspace is at revision 5, not 4: another save came first' }) : null) });
    const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.change(code, { target: { value: 'x' } });
    fireEvent.click(screen.getByTestId('fw-save'));
    expect(await screen.findByText('The workspace changed since you opened it')).toBeInTheDocument();
    expect(screen.getByTestId('fw-error-detail')).toHaveTextContent('another save came first');
    expect(screen.getByText('1 unsaved')).toBeInTheDocument();
  });
  it('a stored copy that differs from what was sent is reported as an incomplete transfer', async () => {
    server({ handler: ({ path, method, body }) => (path === '/firmware/studio/torqva/files' && method === 'PUT' ? ok({ revision: 5, changed: Object.keys(body.files), stored: { 'src/main.cpp': { bytes: 1, lines: 1, sha256: 'f'.repeat(64) } } }) : null) });
    const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.change(code, { target: { value: 'int answer = 42;\n' } });
    fireEvent.click(screen.getByTestId('fw-save'));
    expect(await screen.findByText('The text did not arrive complete')).toBeInTheDocument();
    expect(screen.getByText('1 unsaved')).toBeInTheDocument();
  });
});

describe('Resizer and persisted sizes', () => {
  function Probe({ axis = 'x', grow }) {
    const [v, set, reset] = usePersistedSize('test.size', 200, 100, 300);
    return (<div><Resizer axis={axis} grow={grow} label="Resize" testid="rz" value={v} min={100} max={300} def={200} step={10} onChange={(n) => (n === 200 ? reset() : set(n))} /><output data-testid="v">{v}</output></div>);
  }
  beforeEach(() => window.localStorage.clear());
  it('arrow keys move by one step, Shift by four, Home and End jump to the limits, and the value stays inside them', () => {
    render(<Probe />);
    const r = screen.getByTestId('rz');
    expect(r).toHaveAttribute('role', 'separator'); expect(r).toHaveAttribute('aria-valuenow', '200'); expect(r).toHaveAttribute('aria-orientation', 'vertical'); expect(r).toHaveAttribute('tabindex', '0');
    fireEvent.keyDown(r, { key: 'ArrowRight' }); expect(screen.getByTestId('v')).toHaveTextContent('210');
    fireEvent.keyDown(r, { key: 'ArrowLeft' }); fireEvent.keyDown(r, { key: 'ArrowLeft' }); expect(screen.getByTestId('v')).toHaveTextContent('190');
    fireEvent.keyDown(r, { key: 'ArrowRight', shiftKey: true }); expect(screen.getByTestId('v')).toHaveTextContent('230');
    fireEvent.keyDown(r, { key: 'End' }); expect(screen.getByTestId('v')).toHaveTextContent('300'); expect(r).toHaveAttribute('aria-valuenow', '300');
    fireEvent.keyDown(r, { key: 'ArrowRight' }); expect(screen.getByTestId('v')).toHaveTextContent('300');
    fireEvent.keyDown(r, { key: 'Home' }); expect(screen.getByTestId('v')).toHaveTextContent('100');
    fireEvent.keyDown(r, { key: 'ArrowLeft', shiftKey: true }); expect(screen.getByTestId('v')).toHaveTextContent('100');
  });
  it('a horizontal bar of a panel below grows with ArrowUp and shrinks with ArrowDown', () => {
    render(<Probe axis="y" grow="up" />);
    const r = screen.getByTestId('rz');
    expect(r).toHaveAttribute('aria-orientation', 'horizontal');
    fireEvent.keyDown(r, { key: 'ArrowUp' }); expect(screen.getByTestId('v')).toHaveTextContent('210');
    fireEvent.keyDown(r, { key: 'ArrowDown' }); fireEvent.keyDown(r, { key: 'ArrowDown' }); expect(screen.getByTestId('v')).toHaveTextContent('190');
  });
  it('a double-click restores the default; a non-default size is stored, the default is not, and a stored size is restored (clamped)', () => {
    const { unmount } = render(<Probe />);
    const r = screen.getByTestId('rz');
    fireEvent.keyDown(r, { key: 'ArrowRight' });
    expect(window.localStorage.getItem('test.size')).toBe('210');
    unmount();
    render(<Probe />); expect(screen.getByTestId('v')).toHaveTextContent('210');
    fireEvent.doubleClick(screen.getByTestId('rz')); expect(screen.getByTestId('v')).toHaveTextContent('200'); expect(window.localStorage.getItem('test.size')).toBeNull();
    window.localStorage.setItem('test.size', '9999'); cleanup_();
    render(<Probe />); expect(screen.getByTestId('v')).toHaveTextContent('300');
  });
  function cleanup_() { document.body.innerHTML = ''; }
  it('pointer drag changes the size by the distance moved', () => {
    if (!window.PointerEvent) window.PointerEvent = class extends MouseEvent { constructor(t, i = {}) { super(t, i); this.pointerId = i.pointerId; } };   // jsdom has no PointerEvent
    render(<Probe />);
    const r = screen.getByTestId('rz');
    fireEvent.pointerDown(r, { clientX: 100, button: 0, pointerId: 1 }); fireEvent.pointerMove(r, { clientX: 140, pointerId: 1 }); expect(screen.getByTestId('v')).toHaveTextContent('240');
    fireEvent.pointerUp(r, { pointerId: 1 }); fireEvent.pointerMove(r, { clientX: 400, pointerId: 1 }); expect(screen.getByTestId('v')).toHaveTextContent('240');
  });
});

describe('Code Editor layout', () => {
  it('the explorer and the output panel have drag handles that the keyboard can move; sizes are stored and restored after a reload', async () => {
    server(); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    const side = sep('fw-resize-side'); const bottom = sep('fw-resize-bottom');
    expect(side).toHaveAttribute('aria-valuenow', '264'); expect(bottom).toHaveAttribute('aria-valuenow', '230');
    fireEvent.keyDown(side, { key: 'ArrowRight' }); fireEvent.keyDown(side, { key: 'ArrowRight' });
    expect(side).toHaveAttribute('aria-valuenow', '296'); expect(screen.getByTestId('fw-editor').querySelector('.fw-workbench').style.getPropertyValue('--fw-side-w')).toBe('296px');
    expect(window.localStorage.getItem('torqva.fw.side.w')).toBe('296');
    expect(screen.getByTestId('fw-bottom-toggle')).toHaveAttribute('aria-expanded', 'false');
    fireEvent.keyDown(bottom, { key: 'ArrowUp' });
    expect(bottom).toHaveAttribute('aria-valuenow', '246'); expect(screen.getByTestId('fw-bottom-toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(window.localStorage.getItem('torqva.fw.bottom.h')).toBe('246');
    fireEvent.keyDown(side, { key: 'Home' }); expect(side).toHaveAttribute('aria-valuenow', '190');
    fireEvent.doubleClick(side); expect(side).toHaveAttribute('aria-valuenow', '264'); expect(window.localStorage.getItem('torqva.fw.side.w')).toBeNull();
    cleanup_(); window.localStorage.setItem('torqva.fw.bottom.h', '300');
    const c2 = await openEditor(); await waitFor(() => expect(c2).toHaveValue(FILES['src/main.cpp']));
    expect(sep('fw-resize-bottom')).toHaveAttribute('aria-valuenow', '300');
  });
  function cleanup_() { document.body.innerHTML = ''; }
  it('the explorer can be hidden, the choice is kept, and the editor stays', async () => {
    server(); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.click(screen.getByTestId('fw-side-toggle'));
    expect(screen.queryByTestId('fw-files')).toBeNull(); expect(screen.queryByTestId('fw-resize-side')).toBeNull(); expect(screen.getByTestId('fw-side-toggle')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByTestId('code')).toBeInTheDocument(); expect(window.localStorage.getItem('torqva.fw.side.open')).toBe('0');
    fireEvent.click(screen.getByTestId('fw-side-toggle')); expect(await screen.findByTestId('fw-files')).toBeInTheDocument(); expect(window.localStorage.getItem('torqva.fw.side.open')).toBeNull();
  });
  it('Import file is visible in the toolbar for an admin, names the supported extensions, and is absent for a viewer', async () => {
    server(); await openEditor();
    const imp = screen.getByTestId('fw-import');
    expect(imp).toBeVisible(); expect(imp).toHaveTextContent('Import file');
    for (const ext of ['.c', '.cpp', '.h', '.hpp']) expect(imp.getAttribute('title')).toContain(ext);
    expect(screen.getByTestId('fw-import-input')).toHaveAttribute('accept', '.c,.cpp,.h,.hpp');
    cleanup_(); server(); await openEditor('viewer');
    expect(screen.queryByTestId('fw-import')).toBeNull();
  });
  function cleanup_() { document.body.innerHTML = ''; }
  it('Save, Build and Build & Flash are grouped as one action group', async () => {
    server(); await openEditor();
    const group = screen.getByRole('group', { name: 'Save and build' });
    expect(within(group).getByTestId('fw-save')).toBeInTheDocument(); expect(within(group).getByTestId('fw-build')).toBeInTheDocument(); expect(within(group).getByTestId('fw-build-flash')).toBeInTheDocument();
  });
  it('the environment says it is recommended for the connected board, and says which one the board runs when another is selected', async () => {
    server({ st: status({ infrastructure: { ...status().infrastructure, recommended_env: 'esp32s3' } }) }); await openEditor();
    await waitFor(() => expect(screen.getByTestId('fw-env')).toHaveValue('esp32s3'));
    expect(screen.getByTestId('fw-env-note')).toHaveTextContent('Recommended for the connected board');
    fireEvent.change(screen.getByTestId('fw-env'), { target: { value: 'esp32s3_uart_wireless' } });
    expect(screen.getByTestId('fw-env-note')).toHaveTextContent('The board runs Native USB');
  });
  it('with no board connected the environment is the rig default and never claims to be recommended for a connected board', async () => {
    server({ st: status({ device: { ...DEVICE, connected: false, handshake: false }, infrastructure: { ...status().infrastructure, recommended_env: 'esp32s3' } }) }); await openEditor();
    await waitFor(() => expect(screen.getByTestId('fw-env')).toHaveValue('esp32s3'));
    expect(screen.queryByTestId('fw-env-note')).toBeNull();
    expect(screen.getByTestId('fw-env').textContent).not.toMatch(/connected board/);
  });
});

describe('status line states', () => {
  const t = 'void setup() {}\n';
  it('says Matches stored when the live text has the stored identity, Unsaved changes when it differs, Not stored yet without one', () => {
    const id = identityOf(t);
    const { rerender } = render(<EditorStatus text={t} stored={id} />);
    expect(screen.getByTestId('fw-sync')).toHaveTextContent('Matches stored'); expect(screen.getByTestId('fw-status')).toHaveAttribute('data-state', 'match');
    expect(screen.getByTestId('fw-stat-bytes')).toHaveTextContent(String(id.bytes)); expect(screen.getByTestId('fw-stat-lines')).toHaveTextContent(String(id.lines)); expect(screen.getByTestId('fw-stat-sha')).toHaveTextContent(id.sha256.slice(0, 12));
    expect(screen.getByTestId('fw-saved-sha')).toHaveTextContent(id.sha256.slice(0, 12));
    rerender(<EditorStatus text={t + 'x'} stored={id} />);
    expect(screen.getByTestId('fw-sync')).toHaveTextContent('Unsaved changes'); expect(screen.getByTestId('fw-status')).toHaveAttribute('data-state', 'changed');
    rerender(<EditorStatus text={t} stored={null} />);
    expect(screen.getByTestId('fw-sync')).toHaveTextContent('Not stored yet'); expect(screen.getByTestId('fw-saved-none')).toBeInTheDocument();
  });
  it('CRLF text and the same text with LF have one identity, so the line is Matches stored either way', () => {
    render(<EditorStatus text={'a\r\nb\r\n'} stored={identityOf('a\nb\n')} />);
    expect(screen.getByTestId('fw-sync')).toHaveTextContent('Matches stored');
  });
});

describe('Problems and Output', () => {
  const diag = (o) => ({ file: 'src/main.cpp', line: 1, col: 1, severity: 'error', origin: 'project', message: 'm', ...o });
  it('sortDiagnostics puts errors first, then own warnings, notes, and third-party library warnings last, keeping the order within a group', () => {
    const l = [diag({ severity: 'warning', origin: 'library', message: 'lib1' }), diag({ severity: 'note', message: 'note1' }), diag({ severity: 'warning', message: 'w1' }), diag({ severity: 'fatal error', message: 'e1' }), diag({ severity: 'error', message: 'e2' }), diag({ severity: 'warning', message: 'w2' }), diag({ severity: 'warning', origin: 'library', message: 'lib2' })];
    expect(sortDiagnostics(l).map((d) => d.message)).toEqual(['e1', 'e2', 'w1', 'w2', 'note1', 'lib1', 'lib2']);
    expect(sortDiagnostics(undefined)).toEqual([]);
  });
  const job = { id: 'job9', kind: 'build', state: 'FAILED', error: 'BUILD_FAILED: x', detail: '', created_at: 1, stages: [{ state: 'COMPILING', at: 1, detail: '' }, { state: 'FAILED', at: 2, detail: '' }],
    diagnostics: [diag({ file: '.pio/libdeps/e/OneWire/OneWire.cpp', line: 5, severity: 'warning', origin: 'library', message: 'lib warn', hint: 'not your code' }), diag({ severity: 'warning', message: 'own warn' }), diag({ message: 'own error', hint: 'check the line above' })],
    logs: ['Compiling a.cpp', 'Compiling b.cpp', 'error: boom'] };
  it('lists errors first, marks the library warning with a badge and its hint, and the rows open the file; the summary counts them', async () => {
    server({ job, st: status({ active: [job] }) }); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.click(screen.getByTestId('fw-bottom-toggle'));
    const list = await screen.findByTestId('fw-problems');
    const items = [...list.querySelectorAll('li')];
    expect(items.map((li) => li.className)).toEqual(['is-err', 'is-warn', 'is-warn']);
    expect(items[0]).toHaveTextContent('own error'); expect(items[0]).toHaveTextContent('check the line above'); expect(items[2].getAttribute('data-origin')).toBe('library');
    expect(within(items[2]).getByText('third-party library')).toBeInTheDocument(); expect(items[2]).toHaveTextContent('not your code');
    expect(items[0].querySelector('button')).not.toBeNull(); expect(items[2].querySelector('button')).toBeNull();
    expect(screen.getByTestId('fw-problems-summary')).toHaveTextContent('1 error, 2 warnings (1 in third-party libraries, not in your code)');
  });
  it('the Output panel shows the whole log with a line count and copies it', async () => {
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    server({ job, st: status({ active: [job] }) }); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.click(screen.getByTestId('fw-bottom-toggle')); await tab(/^Output/);
    expect(await screen.findByTestId('fw-output')).toHaveTextContent('Compiling a.cpp'); expect(screen.getByTestId('fw-output-count')).toHaveTextContent('3 lines');
    fireEvent.click(screen.getByTestId('fw-output-copy'));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('Compiling a.cpp\nCompiling b.cpp\nerror: boom'));
    expect(await screen.findByText('Copied')).toBeInTheDocument();
  });
  it('a failed job whose error is a known code explains it in plain words beside the outcome', async () => {
    const j = { ...job, error: 'WORKSPACE_MISMATCH: the build workspace does not hold exactly the saved source' };
    server({ job: j, st: status({ active: [j] }) }); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.click(screen.getByTestId('fw-bottom-toggle'));
    expect(await screen.findByTestId('fw-outcome-why')).toHaveTextContent('The build workspace did not match your saved source');
  });
});

describe('History and job honesty', () => {
  const att = (id, result, extra = {}) => ({ id, kind: 'flash', method: 'ota', result, state: result, at: 1762100000, started_at: 1762100000, by: 'adam', device: 'RIG-1', from_version: '3.0.1', reason: '', identity: null, ...extra });
  it('releaseStatus keeps the backend FAILED bucket for a real failure and names an interrupted, expired, cancelled or refused attempt', () => {
    expect(releaseStatus({ status: 'FAILED', last_result: 'FAILED' })).toEqual(['crit', 'Failed', '']);
    expect(releaseStatus({ status: 'FAILED', last_result: 'INTERRUPTED' }).slice(0, 2)).toEqual(['warn', 'Interrupted']);
    expect(releaseStatus({ status: 'FAILED', last_result: 'EXPIRED' }).slice(0, 2)).toEqual(['warn', 'Expired']);
    expect(releaseStatus({ status: 'FAILED', last_result: 'CANCELLED' }).slice(0, 2)).toEqual(['off', 'Cancelled']);
    expect(releaseStatus({ status: 'FAILED', last_result: 'REFUSED' }).slice(0, 2)).toEqual(['crit', 'Refused']);
    expect(releaseStatus({ status: 'INSTALLED' }).slice(0, 2)).toEqual(['ok', 'Installed']);
  });
  it('an interrupted attempt is shown as Interrupted with the reason it is unknown, not as Failed; an install settled later says so', async () => {
    const rows = [
      row({ id: 'r1', version: '3.2.1', status: 'FAILED', last_result: 'INTERRUPTED', attempts: [att('a1', 'INTERRUPTED', { reason: 'INTERRUPTED' })] }),
      row({ id: 'r2', version: '3.2.2', status: 'FAILED', last_result: 'EXPIRED', attempts: [att('a2', 'EXPIRED')] }),
      row({ id: 'r3', version: '3.2.3', status: 'FAILED', last_result: 'FAILED', attempts: [att('a3', 'FAILED', { reason: 'refused by the board' })] }),
      row({ id: 'r4', version: '3.2.4', status: 'PREVIOUS', last_result: 'INSTALLED_VERIFIED', attempts: [att('a4', 'INSTALLED_VERIFIED', { reconciled: true })] })];
    server({ history: { rows, installed: { version: '3.0.1', source_hash: null, release_id: null, listed: false, connected: true, device_id: 'RIG-1' } } }); page(); await tab('History');
    const r1 = await screen.findByTestId('fw-row-r1');
    const head = (id) => within(screen.getByTestId(id).querySelector('.fw-hver'));
    expect(head('fw-row-r1').getByText('Interrupted')).toBeInTheDocument(); expect(head('fw-row-r1').queryByText('Failed')).toBeNull();
    expect(screen.getByTestId('fw-why-r1')).toHaveTextContent('outcome was never recorded');
    expect(head('fw-row-r2').getByText('Expired')).toBeInTheDocument();
    expect(head('fw-row-r3').getByText('Failed')).toBeInTheDocument(); expect(screen.queryByTestId('fw-why-r3')).toBeNull();
    fireEvent.click(within(screen.getByTestId('fw-details-r4')).getByText('Details'));
    expect(await screen.findByTestId('fw-reconciled-a4')).toHaveTextContent("settled later from the board's own report");
  });
  it('a job settled later from the board shows where the correction came from, and the drive state is the one the board reported', async () => {
    const job = { id: 'job1', kind: 'flash', state: 'DONE', version: '3.1.0', method: 'ota', device_id: 'RIG-1', detail: '', created_at: 1, finished_at: 9, duration_s: 8,
      stages: ['VERIFYING', 'INTERRUPTED', 'DONE'].map((s, i) => ({ state: s, at: i + 1, detail: '' })),
      result: { outcome: 'INSTALLED_VERIFIED', version: '3.1.0', previous: '3.0.1', identity: { device: 'RIG-1', version_matches: true, source_matches: true, authenticated: true },
        essential: { telemetry_fresh: true, drive_idle: true, drive_state: 'IDLE' }, reconciled: { from_state: 'INTERRUPTED', evidence: { version: '3.1.0', at: 1762100000 } } } };
    server({ st: status({ active: [job] }), job }); page();
    const rec = await screen.findByTestId('fw-reconciled');
    expect(rec).toHaveTextContent('had ended as interrupted'); expect(rec).toHaveTextContent('version 3.1.0');
    expect(screen.getAllByTestId('fw-verified')[0]).toHaveTextContent('drive idle');
  });
  it('when the board did not report a drive state and only a flag, the line says what is known; a running drive is not called idle', async () => {
    const mk = (essential) => ({ id: 'job1', kind: 'flash', state: 'DONE', version: '3.1.0', method: 'ota', device_id: 'RIG-1', detail: '', created_at: 1, finished_at: 9, duration_s: 8, stages: [{ state: 'DONE', at: 1, detail: '' }],
      result: { outcome: 'INSTALLED_VERIFIED', identity: { source_matches: true }, essential } });
    const j = mk({ telemetry_fresh: true, drive_idle: false, drive_state: 'RUN' });
    server({ st: status({ active: [j] }), job: j }); page();
    expect((await screen.findAllByTestId('fw-verified'))[0]).toHaveTextContent('drive run');
  });
  it('a running job shows its backend stage and detail, and no percentage unless the board is transferring', async () => {
    const job = { id: 'job1', kind: 'build_flash', state: 'COMPILING', version: '3.1.0', detail: 'compiling src/main.cpp', created_at: 1, progress: 55, stages: [{ state: 'SAVING', at: 1762100000, detail: '' }, { state: 'COMPILING', at: 1762100005, detail: 'compiling src/main.cpp' }] };
    server({ st: status({ active: [job] }), job }); page();
    expect(await screen.findByTestId('fw-now')).toHaveTextContent('COMPILING'); expect(screen.getByTestId('fw-now')).toHaveTextContent('compiling src/main.cpp');
    expect(screen.queryByTestId('fw-percent')).toBeNull();
  });
});
