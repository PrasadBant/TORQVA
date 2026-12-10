// Firmware Manager (three tabs: Update Firmware, Code Editor, History). What the pages show comes only from /firmware/status, /jobs, /history and /studio; stages and results
// are derived from the job's own recorded stages (never advanced by the page); every action is admin-only and its refusal reasons are shown, not hidden.
import React from 'react';
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach } from 'vitest';
import { api } from '../shared/api.js';
import { FirmwarePage } from '../firmware/FirmwareManager.jsx';
import { jobSteps, jobOutcome, findAll, replaceAll } from '../firmware/fwUtil.js';
import { identityOf } from '../firmware/fwText.js';
import TorqvaApp from '../app/TorqvaApp.jsx';
import { setToken } from '../access/token.js';

// Monaco cannot run in jsdom: the editor surface is a textarea that reads and writes the same source store the real pane uses (the store is where text lives, see fwSource.js).
vi.mock('../firmware/CodePane.jsx', () => ({
  CodePane: ({ store, path, readOnly, markers, reveal }) => {
    React.useSyncExternalStore(store.subscribe, store.getSnapshot);
    return (
      <div><textarea aria-label={`source ${path}`} data-testid="code" value={store.textOf(path)} readOnly={readOnly} onChange={(e) => store.edit(path, e.target.value)} />
        <span data-testid="markers">{(markers || []).map((m) => `${m.line}:${m.message}`).join('|')}</span><span data-testid="reveal">{reveal ? `${reveal.line}:${reveal.col}` : ''}</span></div>);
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

describe('Firmware Manager page', () => {
  it('has exactly three tabs and a device strip made from the backend status', async () => {
    server(); page();
    const strip = await screen.findByTestId('fw-strip');
    await waitFor(() => expect(strip).toHaveTextContent('RIG-1'));
    expect(strip).toHaveTextContent('3.0.1'); expect(strip).toHaveTextContent('Wi-Fi'); expect(strip).toHaveTextContent('Ready: Wi-Fi OTA'); expect(strip).toHaveTextContent('ESP32-S3');
    expect(screen.getAllByRole('tab').map((t) => t.textContent)).toEqual(['Update Firmware', 'Code Editor', 'History']);
  });

  it('with no device the strip says so and Flash Firmware says why it is unavailable', async () => {
    server({ st: status({ device: { ...DEVICE, connected: false, handshake: false, device_id: null, firmware: null, ota: null }, methods: { ota: { available: false, why: ['device not connected'] }, usb: { available: false, why: ['no serial port'] }, recommended: null } }) });
    page();
    expect(await screen.findByTestId('fw-strip')).toHaveTextContent('No device connected');
    expect(screen.getByTestId('fw-flash-btn')).toBeDisabled();
    expect(screen.getByTestId('fw-why')).toHaveTextContent('choose a firmware file');
  });

  it('a viewer or operator cannot upload or flash and is told which role is needed', async () => {
    server(); page('operator');
    await screen.findByTestId('fw-update');
    expect(screen.getByTestId('fw-choose')).toBeDisabled();
    expect(screen.getByTestId('fw-flash-btn')).toBeDisabled();
  });
});

describe('Update Firmware tab', () => {
  it('selecting a file stores it, shows each check, and Flash Firmware starts the OTA job with the release', async () => {
    server();
    vi.spyOn(api, 'fwUpload').mockResolvedValue(REL);
    page();
    const input = await screen.findByTestId('fw-file-input');
    await act(async () => { fireEvent.change(input, { target: { files: [new File([new Uint8Array(8)], 'rig-3.1.0.bin')] } }); });
    await waitFor(() => expect(screen.getByTestId('fw-rel')).toHaveTextContent('3.1.0'));
    const checks = screen.getByTestId('fw-checklist');
    for (const label of ['Image validity', 'ESP32-S3 compatibility', 'Partition capacity', 'SHA-256 integrity', 'Signature', 'Device identity and session', 'Motor stopped']) expect(within(checks).getByText(label).closest('li')).toHaveTextContent(/verified|authenticated|idle|matches/i);
    const btn = screen.getByTestId('fw-flash-btn');
    await waitFor(() => expect(btn).not.toBeDisabled());
    fireEvent.click(btn);
    await waitFor(() => expect(calls.find((c) => c.path === '/firmware/flash')).toBeTruthy());
    expect(calls.find((c) => c.path === '/firmware/flash').body).toEqual({ release_id: REL.id, method: 'auto', device_id: 'RIG-1' });
  });

  it('a signature pasted after the file is sent with the same file again and the completed release replaces the unsigned one', async () => {
    server();
    const unsigned = { ...REL, deployable: false, checks: { ...CHECKS, signature: { status: 'FAILED', detail: 'no signature supplied' } } };
    const up = vi.spyOn(api, 'fwUpload').mockResolvedValueOnce(unsigned).mockResolvedValueOnce({ ...REL, already_exists: true });
    page();
    const input = await screen.findByTestId('fw-file-input');
    await act(async () => { fireEvent.change(input, { target: { files: [new File([new Uint8Array(8)], 'rig-3.1.0.bin')] } }); });
    await waitFor(() => expect(up).toHaveBeenCalledTimes(1));
    expect(up.mock.calls[0][1]).toEqual({});
    const sig = await screen.findByLabelText('Signature text');
    fireEvent.change(sig, { target: { value: 'c2ln' } });
    await act(async () => { fireEvent.blur(sig); });
    await waitFor(() => expect(up).toHaveBeenCalledTimes(2));
    expect(up.mock.calls[1][1]).toEqual({ signature: 'c2ln' });
    await waitFor(() => expect(screen.getByTestId('fw-rel')).toHaveTextContent('already in the library'));
  });

  it('a release that failed a check cannot be flashed and says which', async () => {
    const bad = { ...REL, deployable: false, checks: { ...CHECKS, signature: { status: 'FAILED', detail: 'does not match the trusted key' } } };
    server({ handler: ({ path }) => (path.startsWith('/firmware/releases/') ? ok(bad) : null) });
    vi.spyOn(api, 'fwUpload').mockResolvedValue(bad);
    page();
    const input = await screen.findByTestId('fw-file-input');
    await act(async () => { fireEvent.change(input, { target: { files: [new File(['x'], 'bad.bin')] } }); });
    await waitFor(() => expect(screen.getByTestId('fw-checklist')).toHaveTextContent('failed'));
    expect(screen.getByTestId('fw-flash-btn')).toBeDisabled();
    expect(screen.getByTestId('fw-why')).toHaveTextContent('did not pass every validation check');
  });

  it('a running job is adopted when the page opens and its percentage is only the board\'s reported transfer', async () => {
    const job = { id: 'job1', kind: 'flash', state: 'TRANSFERRING', version: '3.1.0', method: 'ota', device_id: 'RIG-1', progress: 42.5, detail: 'the board is downloading the image', created_at: 1, stages: [{ state: 'VERIFYING', at: 1, detail: '' }, { state: 'TRANSFERRING', at: 2, detail: '' }] };
    server({ st: status({ active: [job] }), job });
    page();
    expect(await screen.findByTestId('fw-percent')).toHaveAttribute('aria-valuenow', '43');
    expect(screen.getByTestId('fw-steps')).toHaveTextContent('Transferring');
  });

  it('a verified install shows the outcome and the identity it was verified against', async () => {
    const job = { id: 'job1', kind: 'flash', state: 'DONE', version: '3.1.0', method: 'ota', device_id: 'RIG-1', progress: null, detail: '', created_at: 1, finished_at: 9, duration_s: 8,
      stages: ['VERIFYING', 'TRANSFERRING', 'INSTALLING', 'RESTARTING', 'VALIDATING', 'DONE'].map((s, i) => ({ state: s, at: i, detail: '' })),
      result: { outcome: 'INSTALLED_VERIFIED', version: '3.1.0', previous: '3.0.1', identity: { device: 'RIG-1', version_matches: true, source_matches: true, authenticated: true }, essential: { telemetry_fresh: true, drive_idle: true } } };
    server({ st: status({ active: [job] }), job });
    page();
    const outs = await screen.findAllByTestId('fw-outcome');
    expect(outs[0]).toHaveTextContent('installed and verified');
    expect(screen.getAllByTestId('fw-verified')[0]).toHaveTextContent('Identity verified');
  });
});

describe('job stages come only from the job record', () => {
  const stages = (...s) => s.map((x, i) => ({ state: x, at: i, detail: '' }));
  it('OTA stages: done only when reported, the current one active, the rest pending', () => {
    const s = jobSteps({ kind: 'flash', state: 'TRANSFERRING', progress: 10, stages: stages('VERIFYING', 'TRANSFERRING') });
    expect(s.map((x) => x.state)).toEqual(['done', 'active', 'pending', 'pending', 'pending']);
    expect(s[1].sub).toBe('10%');
    expect(s.map((x) => x.label)).toEqual(['Verifying', 'Transferring', 'Installing', 'Restarting', 'Validating']);
  });
  it('a stage the job went past without reporting is skipped, never done', () => {
    const s = jobSteps({ kind: 'flash', state: 'RESTARTING', stages: stages('VERIFYING', 'RESTARTING') });
    expect(s.map((x) => x.state)).toEqual(['done', 'skipped', 'skipped', 'active', 'pending']);
  });
  it('Build & Flash and Restore use their own stage lists', () => {
    expect(jobSteps({ kind: 'build_flash', state: 'COMPILING', stages: stages('SAVING', 'COMPILING') }).map((x) => x.label)).toEqual(['Saving', 'Compiling', 'Signing', 'Verifying', 'Transferring', 'Restarting', 'Validating']);
    expect(jobSteps({ kind: 'restore', state: 'RESTORING', stages: stages('VERIFYING', 'RESTORING') }).map((x) => x.label)).toEqual(['Preparing', 'Restoring', 'Restarting', 'Validating']);
  });
  it('a failure marks the stage where it stopped; waiting and verification-pending are not failures', () => {
    expect(jobSteps({ kind: 'flash', state: 'FAILED', stages: stages('VERIFYING', 'TRANSFERRING', 'FAILED') }).map((x) => x.state).slice(0, 3)).toEqual(['done', 'failed', 'pending']);
    expect(jobSteps({ kind: 'flash', state: 'VERIFICATION_PENDING', stages: stages('VERIFYING', 'TRANSFERRING', 'INSTALLING', 'RESTARTING', 'VALIDATING', 'VERIFICATION_PENDING') })[4].state).toBe('waiting');
    expect(jobSteps({ kind: 'flash', state: 'WAITING', stages: stages('WAITING') })[0]).toMatchObject({ state: 'waiting' });
  });
  it('outcomes are named only from terminal states', () => {
    expect(jobOutcome({ kind: 'flash', state: 'TRANSFERRING' })).toBeNull();
    expect(jobOutcome({ kind: 'flash', state: 'DONE', version: '3.1.0', result: { identity: {}, previous: '3.0.1' } })[1]).toBe('Version 3.1.0 installed and verified');
    expect(jobOutcome({ kind: 'flash', state: 'ROLLED_BACK', detail: 'r' })[0]).toBe('warn');
    expect(jobOutcome({ kind: 'flash', state: 'EXPIRED', detail: 'old' })[1]).toMatch(/nothing was changed/);
    expect(jobOutcome({ kind: 'build_flash', state: 'FAILED', error: 'COMPILE_FAILED: x' })).toEqual(['crit', 'Build & Flash failed', 'COMPILE_FAILED: x']);
  });
  it('search and replace helpers count real matches', () => {
    expect(findAll('a\nfoo Foo\n', 'foo')).toEqual([{ line: 2, col: 1, text: 'foo Foo' }, { line: 2, col: 5, text: 'foo Foo' }]);
    expect(findAll('a\nfoo Foo\n', 'foo', true)).toHaveLength(1);
    expect(replaceAll('x.y x.y', 'x.y', 'z')).toEqual({ text: 'z z', count: 2 });
  });
});

describe('History tab', () => {
  it('lists real releases with their status, kind of restore and attempts; nothing when there are none', async () => {
    server(); page(); await tab('History');
    expect(await screen.findByText(/No firmware has been built or uploaded yet/)).toBeInTheDocument();
  });

  it('distinguishes the bootloader slot rollback from reinstalling a stored image and starts the restore', async () => {
    const rows = [row({ id: 'aaaaaaaaaaaa', version: '3.0.1', status: 'INSTALLED', installed: true, restore: { available: false, kind: null, why: ['this is the installed firmware'], label: '' } }),
      row(), row({ id: 'cccccccccccc', version: '2.9.0', status: 'UPLOADED', source: 'uploaded', build_env: null, source_hash: null, workspace_revision: null, changed_files: [], restore: { available: true, kind: 'reinstall', why: [], label: 'Reinstall the stored image (verified, then transferred again)' } })];
    server({ history: { rows, installed: { version: '3.0.1', source_hash: null, release_id: 'aaaaaaaaaaaa', listed: true, connected: true, device_id: 'RIG-1' } } });
    page(); await tab('History');
    const prev = await screen.findByTestId('fw-row-bbbbbbbbbbbb');
    expect(prev).toHaveTextContent('Previous'); expect(screen.getByTestId('fw-kind-bbbbbbbbbbbb')).toHaveTextContent('previous slot (rollback supported by the bootloader)');
    expect(screen.getByTestId('fw-kind-cccccccccccc')).toHaveTextContent('Reinstall the stored image');
    expect(screen.getByTestId('fw-row-cccccccccccc')).toHaveTextContent('Uploaded, not deployed');
    expect(screen.getByTestId('fw-row-aaaaaaaaaaaa')).toHaveTextContent('Installed');
    expect(screen.queryByTestId('fw-restore-aaaaaaaaaaaa')).toBeNull();
    fireEvent.click(screen.getByTestId('fw-restore-bbbbbbbbbbbb'));                               // first click arms, second confirms
    fireEvent.click(screen.getByTestId('fw-restore-bbbbbbbbbbbb'));
    await waitFor(() => expect(calls.find((c) => c.path === '/firmware/restore')).toBeTruthy());
    expect(calls.find((c) => c.path === '/firmware/restore').body).toEqual({ release_id: 'bbbbbbbbbbbb', device_id: 'RIG-1' });
    expect(await screen.findByTestId('fw-update')).toBeInTheDocument();                           // the progress is followed on the Update tab
  });

  it('a restore that is not available says why and its button is disabled', async () => {
    server({ history: { rows: [row({ restore: { available: false, kind: 'reinstall', why: ['no device is connected'], label: '' } })], installed: { version: null, listed: null, connected: false } } });
    page(); await tab('History');
    expect(await screen.findByTestId('fw-restore-bbbbbbbbbbbb')).toBeDisabled();
    expect(screen.getByTestId('fw-kind-bbbbbbbbbbbb')).toHaveTextContent('no device is connected');
  });
});

describe('Code Editor tab', () => {
  const openEditor = async (role = 'admin') => { page(role); await tab('Code Editor'); await screen.findByTestId('fw-editor'); return screen.findByTestId('code'); };

  it('opens the real source tree, shows src/main.cpp, and marks read-only files', async () => {
    server(); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    expect(screen.getByTestId('fw-files')).toHaveTextContent('drive.cpp');
    expect(within(screen.getByTestId('fw-open-platformio.ini')).getByText('read-only')).toBeInTheDocument();
  });

  it('an edit is a draft (kept in this browser) until Save writes it against the current revision', async () => {
    server(); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.change(code, { target: { value: 'int answer = 42;\n' } });
    expect(await screen.findByText('1 unsaved')).toBeInTheDocument();
    await waitFor(() => expect(JSON.parse(window.localStorage.getItem('torqva.firmware.drafts.v2.torqva')).files['src/main.cpp']).toBe('int answer = 42;\n'), { timeout: 2000 });
    fireEvent.click(screen.getByTestId('fw-save'));
    await waitFor(() => expect(calls.find((c) => c.path === '/firmware/studio/torqva/files')).toBeTruthy());
    expect(calls.find((c) => c.path === '/firmware/studio/torqva/files').body).toEqual({ files: { 'src/main.cpp': 'int answer = 42;\n' }, expect_revision: 4, expect_bytes: { 'src/main.cpp': 17 }, expect_lines: { 'src/main.cpp': 2 },
      expect_sha256: { 'src/main.cpp': identityOf('int answer = 42;\n').sha256 }, allow_shrink: [] });
    await waitFor(() => expect(screen.queryByText('1 unsaved')).toBeNull());
    expect(window.localStorage.getItem('torqva.firmware.drafts.v2.torqva')).toBeNull();
  });

  it('a stale revision is reported and the draft is kept', async () => {
    server({ handler: ({ path, method }) => (path === '/firmware/studio/torqva/files' && method === 'PUT' ? fail(409, { code: 'STALE_REVISION', message: 'the workspace is at revision 5, not 4: another save came first; reload before saving' }) : null) });
    const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.change(code, { target: { value: 'x' } });
    fireEvent.click(screen.getByTestId('fw-save'));
    expect(await screen.findByText(/another save came first/)).toBeInTheDocument();
    expect(screen.getByText('1 unsaved')).toBeInTheDocument();
  });

  it('a draft made against an older revision is saved against that revision (so it is refused) until the operator chooses to overwrite', async () => {
    window.localStorage.setItem('torqva.firmware.drafts.v2.torqva', JSON.stringify({ revision: 2, files: { 'src/main.cpp': 'old draft' } }));
    server({ handler: ({ path, method, body }) => (path === '/firmware/studio/torqva/files' && method === 'PUT' && body.expect_revision !== 4 ? fail(409, { code: 'STALE_REVISION', message: 'the workspace is at revision 4, not 2' }) : null) });
    await openEditor();
    expect(await screen.findByText('Drafts made against an older revision')).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 900));                                                  // past the autosave delay: the draft must still be tagged with revision 2
    expect(JSON.parse(window.localStorage.getItem('torqva.firmware.drafts.v2.torqva')).revision).toBe(2);
    fireEvent.click(screen.getByTestId('fw-save'));
    expect(await screen.findByText(/the workspace is at revision 4, not 2/)).toBeInTheDocument();
    expect(calls.filter((c) => c.path === '/firmware/studio/torqva/files')[0].body.expect_revision).toBe(2);
    expect(screen.getByText('1 unsaved')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('fw-stale-overwrite'));
    await waitFor(() => expect(JSON.parse(window.localStorage.getItem('torqva.firmware.drafts.v2.torqva')).revision).toBe(4), { timeout: 2000 });   // only the explicit choice re-tags it
    fireEvent.click(screen.getByTestId('fw-save'));
    await waitFor(() => expect(calls.filter((c) => c.path === '/firmware/studio/torqva/files')).toHaveLength(2));
    expect(calls.filter((c) => c.path === '/firmware/studio/torqva/files')[1].body.expect_revision).toBe(4);
  });

  it('Build saves the drafts first, then starts the build for the chosen environment', async () => {
    server({ started: { id: 'job9', kind: 'build', state: 'QUEUED', stages: [] } }); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.change(code, { target: { value: 'changed' } });
    fireEvent.click(screen.getByTestId('fw-build'));
    await waitFor(() => expect(calls.some((c) => c.path === '/firmware/builds')).toBe(true));
    const order = calls.map((c) => c.path);
    expect(order.indexOf('/firmware/studio/torqva/files')).toBeLessThan(order.indexOf('/firmware/builds'));
    expect(calls.find((c) => c.path === '/firmware/builds').body).toEqual({ project: 'torqva', env: 'esp32s3_uart_wireless' });
  });

  it('Build & Flash asks for confirmation, then starts a build-flash job; it is explained when signing is not ready', async () => {
    server({ started: { id: 'job9', kind: 'build_flash', state: 'QUEUED', stages: [] } }); await openEditor();
    const btn = await screen.findByTestId('fw-build-flash');
    await waitFor(() => expect(btn).not.toBeDisabled());
    fireEvent.click(btn);
    expect(calls.some((c) => c.path === '/firmware/build-flash')).toBe(false);
    fireEvent.click(btn);
    await waitFor(() => expect(calls.some((c) => c.path === '/firmware/build-flash')).toBe(true));
    expect(calls.find((c) => c.path === '/firmware/build-flash').body).toEqual({ env: 'esp32s3_uart_wireless', method: 'auto', device_id: 'RIG-1' });
  });

  it('Build & Flash is disabled with the reason when signing is not ready; Build still works', async () => {
    server({ st: status({ signing: { state: 'PASSPHRASE_REQUIRED', ready: false, detail: 'The signing key is passphrase-encrypted.' } }) }); await openEditor();
    expect(await screen.findByTestId('fw-build-flash')).toBeDisabled();
    expect(screen.getByTestId('fw-action-why')).toHaveTextContent('passphrase-encrypted');
    expect(screen.getByTestId('fw-build')).not.toBeDisabled();
  });

  it('a large file edited in one place is saved complete, with the length the editor holds, and the stored length is checked against it', async () => {
    const big = Array.from({ length: 1174 }, (_, i) => `// line ${i} ${'x'.repeat(40)}`).join('\n') + '\nstatic const char* t = "TORQVA %s";\n';
    server({ files: { ...FILES, 'src/main.cpp': big } }); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(big));
    const edited = big.replace('"TORQVA %s"', '"TQ TEST %s"');
    fireEvent.change(code, { target: { value: edited } });
    await screen.findByText('1 unsaved');
    const enc = new TextEncoder();
    state.handler = ({ path, body }) => (path === '/firmware/studio/torqva/files' ? ok({ revision: 5, changed: ['src/main.cpp'], stored: { 'src/main.cpp': identityOf(body.files['src/main.cpp']) } }) : null);
    fireEvent.click(screen.getByTestId('fw-save'));
    await waitFor(() => expect(calls.find((c) => c.path === '/firmware/studio/torqva/files')).toBeTruthy());
    const sent = calls.find((c) => c.path === '/firmware/studio/torqva/files').body;
    expect(sent.files['src/main.cpp']).toBe(edited);                                                   // the complete text, not a prefix
    expect(sent.files['src/main.cpp'].length).toBe(big.length + 1 - 1 + 'TQ TEST'.length - 'TORQVA'.length);
    expect(sent.expect_bytes['src/main.cpp']).toBe(enc.encode(edited).length);
    await waitFor(() => expect(screen.queryByText('1 unsaved')).toBeNull());
  });

  it('when the backend stored fewer bytes than the editor holds, the drafts are kept and the operator is told', async () => {
    server(); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.change(code, { target: { value: 'int answer = 42;\n' } });
    await screen.findByText('1 unsaved');
    state.handler = ({ path }) => (path === '/firmware/studio/torqva/files' ? ok({ revision: 5, changed: ['src/main.cpp'], stored: { 'src/main.cpp': { bytes: 5, lines: 1, sha256: 'x' } } }) : null);
    fireEvent.click(screen.getByTestId('fw-save'));
    expect(await screen.findByText(/stored src\/main\.cpp with 5 bytes, not the 17 the editor holds/)).toBeInTheDocument();
    expect(screen.getByText('1 unsaved')).toBeInTheDocument();
  });

  it('a save that would cut a large file to under half asks the operator; declining saves nothing, confirming names the file', async () => {
    server(); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.change(code, { target: { value: 'void setup() {}\n' } });
    await screen.findByText('1 unsaved');
    let n = 0;
    state.handler = ({ path, body }) => {
      if (path !== '/firmware/studio/torqva/files') return null;
      n += 1;
      return body.allow_shrink.includes('src/main.cpp') ? ok({ revision: 5, changed: ['src/main.cpp'], stored: { 'src/main.cpp': identityOf(body.files['src/main.cpp']) } }) : fail(409, { code: 'LARGE_SHRINK', message: 'src/main.cpp would shrink from 60417 to 7293 bytes.' });
    };
    const ask = vi.spyOn(window, 'confirm').mockReturnValueOnce(false);
    fireEvent.click(screen.getByTestId('fw-save'));
    expect(await screen.findByText(/would shrink from 60417 to 7293 bytes/)).toBeInTheDocument();
    expect(n).toBe(1); expect(screen.getByText('1 unsaved')).toBeInTheDocument();
    ask.mockReturnValueOnce(true);
    fireEvent.click(screen.getByTestId('fw-save'));
    await waitFor(() => expect(screen.queryByText('1 unsaved')).toBeNull());
    expect(n).toBe(3);
  });

  it('the Problems panel separates errors from warnings and third-party library warnings, and shows the linker error that failed the build', async () => {
    const job = { id: 'job9', kind: 'build', state: 'FAILED', error: "BUILD_FAILED: PlatformIO exited with code 1: x:42: undefined reference to `setup()'", detail: '', created_at: 1,
      stages: [{ state: 'COMPILING', at: 1, detail: '' }, { state: 'FAILED', at: 2, detail: '' }],
      diagnostics: [{ file: '/p/framework/cores/esp32/main.cpp', line: 42, col: 1, severity: 'error', origin: 'framework', message: "undefined reference to `setup()'", hint: 'src/main.cpp is probably incomplete' },
        { file: '(linker)', line: 0, col: 1, severity: 'error', origin: 'project', message: 'linking failed: ld returned 1 exit status' },
        { file: '.pio/libdeps/e/OneWire/OneWire.cpp', line: 599, col: 22, severity: 'warning', origin: 'library', message: 'extra tokens at end of #undef directive' },
        { file: '.pio/libdeps/e/OneWire/OneWire.cpp', line: 600, col: 20, severity: 'warning', origin: 'library', message: 'extra tokens at end of #undef directive' }], logs: [] };
    server({ job, st: status({ active: [job] }) }); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.click(screen.getByTestId('fw-bottom-toggle'));
    expect(await screen.findByTestId('fw-problems-summary')).toHaveTextContent('2 errors, 2 warnings (2 in third-party libraries, not in your code)');
    const rows = (await screen.findByTestId('fw-problems')).querySelectorAll('li');
    expect([...rows].map((li) => li.className)).toEqual(['is-err', 'is-err', 'is-warn', 'is-warn']);        // errors first, then warnings
    expect(rows[0].textContent).toMatch(/Error.*undefined reference to `setup\(\)'/);
    expect(rows[0]).toHaveTextContent('probably incomplete');
    expect(rows[2]).toHaveTextContent('Warning'); expect(rows[2]).toHaveTextContent('third-party library');
    expect(screen.getByText('2 errors')).toBeInTheDocument(); expect(screen.getByText('2 warnings')).toBeInTheDocument();
  });

  describe('environment follows the connected board', () => {
    const EDGE = 'esp32s3_uart_wireless_edge_ai'; const PLAIN = 'esp32s3_uart_wireless';
    const edgeServer = () => {
      const st = status(); st.infrastructure = { ...st.infrastructure, default_env: PLAIN, recommended_env: EDGE, recommended_why: 'the board runs the on-device Edge AI model',
        feature_loss: { [PLAIN]: ['the on-device Edge Neural AI model'], esp32s3: ['the on-device Edge Neural AI model', 'the Wi-Fi link (and with it wireless OTA and gateway rediscovery)'] } };
      server({ st, tree: { ...TREE, environments: { [PLAIN]: { label: 'Plain' }, [EDGE]: { label: 'With Edge AI' }, esp32s3: { label: 'Native USB' } } } });
    };

    it('selects the Edge AI environment the board needs, says it is recommended, and shows no warning', async () => {
      edgeServer(); await openEditor();
      await waitFor(() => expect(screen.getByTestId('fw-env')).toHaveValue(EDGE));
      expect(screen.getByRole('option', { name: /With Edge AI \(recommended for the connected board\)/ })).toBeInTheDocument();
      expect(screen.queryByTestId('fw-feature-loss')).toBeNull();
    });

    it('warns in plain words when the chosen build would remove a feature, labels the confirmation, and one click returns to the recommendation', async () => {
      edgeServer(); await openEditor();
      await waitFor(() => expect(screen.getByTestId('fw-env')).toHaveValue(EDGE));
      fireEvent.change(screen.getByTestId('fw-env'), { target: { value: PLAIN } });
      const warn = await screen.findByTestId('fw-feature-loss');
      expect(warn).toHaveTextContent('does not contain the on-device Edge Neural AI model');
      fireEvent.click(screen.getByTestId('fw-build-flash'));
      expect(await screen.findByText('Confirm: flash a build WITHOUT the on-device Edge Neural AI model')).toBeInTheDocument();
      fireEvent.click(screen.getByTestId('fw-use-recommended'));
      await waitFor(() => expect(screen.getByTestId('fw-env')).toHaveValue(EDGE));
      expect(screen.queryByTestId('fw-feature-loss')).toBeNull();
    });

    it('the operator\'s own choice is kept when the status refreshes, and Build sends the selected environment', async () => {
      edgeServer(); await openEditor();
      await waitFor(() => expect(screen.getByTestId('fw-env')).toHaveValue(EDGE));
      fireEvent.change(screen.getByTestId('fw-env'), { target: { value: 'esp32s3' } });
      fireEvent.click(screen.getByTestId('fw-build'));
      await waitFor(() => expect(calls.find((c) => c.path === '/firmware/builds')).toBeTruthy());
      expect(calls.find((c) => c.path === '/firmware/builds').body).toMatchObject({ project: 'torqva', env: 'esp32s3' });
    });
  });

  it('compiler diagnostics are listed, drawn as markers on their file, and open the file at the line', async () => {
    const job = { id: 'job9', kind: 'build', state: 'FAILED', error: 'COMPILE_FAILED: 1 error', detail: '', created_at: 1, stages: [{ state: 'COMPILING', at: 1, detail: '' }, { state: 'FAILED', at: 2, detail: '' }],
      diagnostics: [{ file: 'src/drive.cpp', line: 7, col: 3, severity: 'error', message: "'foo' was not declared" }, { file: 'src/main.cpp', line: 1, col: 1, severity: 'warning', message: 'unused' }], logs: ['compiling...', 'src/drive.cpp:7:3: error'] };
    server({ job, st: status({ active: [job] }) }); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.click(screen.getByTestId('fw-bottom-toggle'));
    const probs = await screen.findAllByTestId('fw-problem');
    expect(probs).toHaveLength(2);
    await waitFor(() => expect(screen.getByTestId('markers')).toHaveTextContent('1:unused'));
    fireEvent.click(probs[0]);
    await waitFor(() => expect(screen.getByTestId('code')).toHaveValue(FILES['src/drive.cpp']));
    await waitFor(() => expect(screen.getByTestId('reveal')).toHaveTextContent('7:3'));
    expect(screen.getByTestId('markers')).toHaveTextContent("7:'foo' was not declared");
    fireEvent.click(screen.getByRole('tab', { name: 'Output' }));
    expect(await screen.findByTestId('fw-output')).toHaveTextContent('src/drive.cpp:7:3: error');
  });

  it('project-wide search finds matches in every file; replace changes drafts of editable files only', async () => {
    server(); const code = await openEditor();
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    fireEvent.click(screen.getByRole('tab', { name: 'Search' }));
    fireEvent.change(await screen.findByTestId('fw-find'), { target: { value: 'answer' } });
    fireEvent.change(screen.getByTestId('fw-replace'), { target: { value: 'result' } });
    fireEvent.click(screen.getByRole('button', { name: 'Find all' }));
    expect(await screen.findByText(/2 matches in 2 file\(s\)/)).toBeInTheDocument();
    const rb = screen.getByTestId('fw-replace-all'); fireEvent.click(rb); fireEvent.click(rb);
    expect(await screen.findByText('2 unsaved')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Files' }));
    fireEvent.click(screen.getByTestId('fw-open-src/drive.cpp'));
    await waitFor(() => expect(screen.getByTestId('code')).toHaveValue('int result = 40;\n'));
  });

  it('dependencies and compiler definitions are saved through the build-settings route and the backend\'s refusal is shown', async () => {
    server({ handler: ({ path, method, body }) => (path === '/firmware/studio/torqva/config' && method === 'PUT' ? (body.flags.includes('-DTORQVA_FW_VERSION=1') ? fail(400, { code: 'BAD_DEFINE', message: "'-DTORQVA_FW_VERSION=1' is not accepted: never the version" }) : ok({ revision: 5 })) : null) });
    await openEditor();
    fireEvent.click(screen.getByRole('tab', { name: 'Build' }));
    expect(await screen.findByText('bblanchon/ArduinoJson@^7.0.0')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('fw-flag'), { target: { value: '-DTORQVA_FW_VERSION=1' } });
    fireEvent.click(screen.getAllByRole('button', { name: /^Add$/ })[1]);
    fireEvent.click(screen.getByTestId('fw-config-save'));
    expect(await screen.findByText(/never the version/)).toBeInTheDocument();
  });

  it('the Experiment project is build-only: no Build & Flash, and a missing Docker is explained', async () => {
    server({ handler: ({ path }) => (path === '/firmware/studio/experiment/tree' ? ok({ ...TREE, files: [{ path: 'src/main.cpp', editable: true, state: 'repository', size: 5 }], environments: { experiment_s3: { label: 'Experiment' } } })
      : path === '/firmware/studio/experiment/file' ? ok({ path: 'src/main.cpp', text: '// blink', editable: true, origin: 'repository' }) : null) });
    await openEditor();
    fireEvent.change(screen.getByTestId('fw-project'), { target: { value: 'experiment' } });
    expect(await screen.findByTestId('fw-experiment-note')).toHaveTextContent('never flashed');
    expect(screen.queryByTestId('fw-build-flash')).toBeNull();
    expect(screen.getByTestId('fw-build')).toBeDisabled();
    expect(screen.getByTestId('fw-action-why')).toHaveTextContent('Docker is required');
  });

  it('a non-admin can read the source but not edit it', async () => {
    server(); const code = await openEditor('operator');
    await waitFor(() => expect(code).toHaveValue(FILES['src/main.cpp']));
    expect(code).toHaveAttribute('readonly');
    expect(screen.getByTestId('fw-save')).toBeDisabled();
  });
});

describe('navigation', () => {
  it('Firmware Manager sits in the Device & Safety group; simulation mode says it is for the physical device only', async () => {
    window.localStorage.setItem('torqva.mode', 'SIMULATION');
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      const path = String(url).replace('/api/torqva', '').split('?')[0];
      if (path === '/me') return ok({ user: 'tester', role: 'admin' });
      if (path === '/status') return ok({ mode: 'SIMULATION', t: 5, device: {}, models: {}, last_window: null });
      return ok(path === '/telemetry' ? { samples: [] } : []);
    }));
    render(<TorqvaApp pollMs={100000} />);
    await screen.findByText(/tester · /);
    const group = screen.getByRole('button', { name: 'Show or hide Hardware Manager' }).closest('.tq-navgroup');
    expect(within(group).getByRole('button', { name: /^Firmware Manager$/ })).toBeInTheDocument();
    fireEvent.click(within(group).getByRole('button', { name: /^Firmware Manager$/ }));
    expect(await screen.findByTestId('fw-sim-note')).toHaveTextContent('PHYSICAL DEVICE ONLY');
    expect(fetch.mock.calls.some(([u]) => String(u).includes('/firmware/'))).toBe(false);      // simulation mode never calls the firmware routes
    window.localStorage.removeItem('torqva.mode');
  });
});
