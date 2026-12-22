// Reliability of the browser's side of the link: hung reads, shared reads after a write, silent or dead sockets, late answers, and reconnection.
import React from 'react';
import { render, renderHook, screen, fireEvent, waitFor, act, cleanup } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach, afterEach } from 'vitest';
import { api, inflightReads, READ_TIMEOUT_MS } from '../shared/api.js';
import { useDeviceStream } from '../telemetry/useDeviceStream.js';
import { usePoll } from '../hardware/hwUtil.js';
import { setToken } from '../access/token.js';
import { recordingApi } from '../shared/recordingApi.js';
import TorqvaApp from '../app/TorqvaApp.jsx';
import { EngineeringLab } from '../pages/simulation/engineLab.jsx';

const ok = (j) => ({ ok: true, status: 200, json: async () => j });
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
const SNAP = { connection: 'CONNECTED', handshake: true, identity: 'verified', origin: 'physical_device', device_id: 'RIG-1', telemetry_fresh: true, drive: 'IDLE', values: {}, counters: {} };

let sockets = [];
class FakeSocket {
  constructor() { this.sent = []; this.closed = false; sockets.push(this); }
  send(m) { this.sent.push(JSON.parse(m)); }
  close() { this.closed = true; this.onclose?.({ code: 1000 }); }
  emit(obj) { this.onmessage?.({ data: JSON.stringify(obj) }); }
  snapshot(data = SNAP) { this.onopen?.(); this.emit({ type: 'snapshot', data, commands: [] }); }
}
const wsFactory = () => new FakeSocket();
const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(1); });

beforeEach(() => { cleanup(); sockets = []; setToken('t'); window.localStorage.clear(); window.history.replaceState(null, '', '#/overview'); });
afterEach(async () => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('reads', () => {
  it('a reply whose body never arrives times out and does not wedge later reads of that URL', async () => {
    vi.useFakeTimers();
    const fetch = vi.fn(async (url, o) => ({ ok: true, status: 200, json: () => new Promise((_, reject) => o.signal.addEventListener('abort', () => reject(new Error('aborted')))) }));
    vi.stubGlobal('fetch', fetch);
    let outcome = 'pending';
    api.status().then(() => { outcome = 'resolved'; }, (e) => { outcome = e.message; });
    await act(async () => { await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS + 10); });
    expect(outcome).toMatch(/did not answer/);
    expect(inflightReads()).toBe(0);
  });

  it('a read made after a write does not join a read that started before the write', async () => {
    const slow = deferred();
    let reads = 0;
    vi.stubGlobal('fetch', vi.fn(async (url, o) => {
      if (o.method === 'POST') return ok({});
      reads += 1; if (reads === 1) return slow.promise;
      return ok({ clock: 'after' });
    }));
    const before = api.status();
    await api.simClock({ action: 'pause' });
    const after = api.status();
    slow.resolve(ok({ clock: 'before' }));
    expect((await before).clock).toBe('before');
    expect((await after).clock).toBe('after');
  });
});

function streamServer(initial = SNAP) {
  const s = { snap: initial, status: null, commands: 0, posts: [] };
  vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => {
    const path = String(url).replace('/api/torqva', '').split('?')[0];
    if (o.method && o.method !== 'GET') { s.posts.push(path); return ok({}); }
    if (path === '/device/status') return s.status ? s.status() : ok(s.snap);
    s.commands += 1;
    return ok({ commands: [] });
  }));
  return s;
}

describe('device stream', () => {
  it('an open socket that stops answering is not shown as live, and is replaced', async () => {
    vi.useFakeTimers();
    const server = streamServer();
    const h = renderHook(() => useDeviceStream(true, wsFactory, 3000));
    await flush();
    act(() => sockets[0].snapshot());
    expect(h.result.current.connState).toBe('connected');
    server.status = () => new Promise(() => {});                              // the whole backend is hung, not just the socket
    await act(async () => { await vi.advanceTimersByTimeAsync(12000); });
    expect(sockets[0].sent.some((m) => m.type === 'ping')).toBe(true);
    expect(h.result.current.snap.telemetry_fresh).toBe(false);
    expect(h.result.current.ws).not.toBe('open');
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(sockets.length).toBeGreaterThan(1);
  });

  it('a quiet but healthy socket (no device, only pongs) is kept', async () => {
    vi.useFakeTimers();
    streamServer();
    const h = renderHook(() => useDeviceStream(true, wsFactory, 3000));
    await flush();
    act(() => sockets[0].snapshot());
    for (let i = 0; i < 60; i++) {
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      if (sockets[0].sent.at(-1)?.type === 'ping') act(() => sockets[0].emit({ type: 'pong' }));
    }
    expect(sockets).toHaveLength(1);
    expect(h.result.current.ws).toBe('open');
    expect(h.result.current.connState).toBe('connected');
  });

  it('a closed socket stops presenting the last telemetry as fresh while the API answers with errors', async () => {
    vi.useFakeTimers();
    const server = streamServer();
    const h = renderHook(() => useDeviceStream(true, wsFactory, 3000));
    await flush();
    act(() => sockets[0].snapshot());
    server.status = () => ({ ok: false, status: 500, json: async () => ({ detail: 'boom' }) });
    act(() => sockets[0].onclose({ code: 1006 }));
    await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    expect(h.result.current.snap.telemetry_fresh).toBe(false);
  });

  it('a slow status read does not overwrite a newer socket snapshot', async () => {
    const server = streamServer();
    const slow = deferred();
    server.status = () => slow.promise;
    const h = renderHook(() => useDeviceStream(true, wsFactory, 100000));
    act(() => sockets[0].snapshot({ ...SNAP, device_id: 'NEW' }));
    await act(async () => { slow.resolve(ok({ ...SNAP, device_id: 'OLD' })); await new Promise((r) => setTimeout(r, 10)); });
    expect(h.result.current.snap.device_id).toBe('NEW');
  });

  it('a disconnect event reads the state again instead of joining the read already in flight', async () => {
    const server = streamServer();
    const slow = deferred();
    let n = 0;
    server.status = () => { n += 1; return n === 1 ? slow.promise : ok({ ...SNAP, connection: 'DISCONNECTED', handshake: false }); };
    const h = renderHook(() => useDeviceStream(true, wsFactory, 100000));
    act(() => sockets[0].snapshot());
    act(() => sockets[0].emit({ type: 'event', name: 'device_disconnected', ts: 1, data: {} }));
    await act(async () => { slow.resolve(ok(SNAP)); await new Promise((r) => setTimeout(r, 10)); });
    expect(h.result.current.snap.connection).toBe('DISCONNECTED');
  });

  it('a 401 that answers after the session was replaced does not sign the new session out', async () => {
    const server = streamServer();
    const late = deferred();
    let n = 0;
    server.status = () => { n += 1; return n === 1 ? late.promise : ok(SNAP); };
    const lost = vi.fn();
    const h = renderHook(({ on }) => useDeviceStream(on, wsFactory, 100000, lost), { initialProps: { on: true } });
    h.rerender({ on: false }); setToken('t2'); h.rerender({ on: true });
    await act(async () => { late.resolve({ ok: false, status: 401, json: async () => ({ detail: 'old' }) }); await new Promise((r) => setTimeout(r, 10)); });
    expect(lost).not.toHaveBeenCalled();
  });

  it('reconnect delays are jittered so several tabs do not return in lock step', async () => {
    vi.useFakeTimers();
    streamServer();
    vi.spyOn(Math, 'random').mockReturnValue(0.999);
    renderHook(() => useDeviceStream(true, wsFactory, 100000));
    act(() => sockets[0].onclose({ code: 1006 }));
    await act(async () => { await vi.advanceTimersByTimeAsync(1600); });      // nominal first delay is 2000 ms
    expect(sockets).toHaveLength(2);
  });

  it('a rejected session (4401) is not retried', async () => {
    vi.useFakeTimers();
    streamServer();
    const lost = vi.fn();
    renderHook(() => useDeviceStream(true, wsFactory, 100000, lost));
    act(() => sockets[0].onclose({ code: 4401 }));
    await act(async () => { await vi.advanceTimersByTimeAsync(120000); });
    expect(sockets).toHaveLength(1);
    expect(lost).toHaveBeenCalledTimes(1);
  });

  it('unmounting leaves no socket, timer or ping behind', async () => {
    vi.useFakeTimers();
    streamServer();
    const h = renderHook(() => useDeviceStream(true, wsFactory, 3000));
    await flush();
    act(() => sockets[0].snapshot());
    h.unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(sockets).toHaveLength(1);
    expect(sockets[0].closed).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('a second snapshot inside one connection (the server sends one after a slow client lost events)', () => {
  it('replaces the whole state and command list, is not overwritten by a pending frame, and sends nothing', async () => {
    vi.useFakeTimers();
    const server = streamServer();
    const h = renderHook(() => useDeviceStream(true, wsFactory, 100000));
    await flush();
    act(() => sockets[0].snapshot({ ...SNAP, trip_reason: 'OVERCURRENT' }));
    act(() => {
      for (let i = 0; i < 2; i++) sockets[0].emit({ type: 'event', name: 'telemetry', ts: i, data: { ...SNAP, device_id: 'OLD-FRAME' } });   // the second one waits for the flush timer
      sockets[0].emit({ type: 'snapshot', data: { ...SNAP, device_id: 'RESYNC' }, commands: [{ id: 7, action: 'START', state: 'ACKNOWLEDGED' }] });
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(200); });
    expect(h.result.current.snap.device_id).toBe('RESYNC');
    expect(h.result.current.snap.trip_reason).toBeUndefined();
    expect(h.result.current.commands.map((c) => c.id)).toEqual([7]);
    expect(server.posts).toEqual([]);
    expect(sockets).toHaveLength(1);
    for (const m of sockets[0].sent) expect(['auth', 'ping']).toContain(m.type);
  });
});

describe('simulation jobs', () => {
  const answer = (status, body) => ({ ok: status < 400, status, json: async () => body });
  const lab = (jobs, post) => vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => {
    const path = String(url).replace('/api/torqva', '').split('?')[0];
    if (path === '/simulation/jobs') return o.method === 'POST' ? post() : jobs();
    if (path === '/simulation/scenarios') return answer(200, { templates: [{ id: 'healthy_baseline', name: 'Healthy baseline' }], saved: [] });
    return answer(200, path === '/simulation/engine' ? {} : []);
  }));

  it.each(['n_experiments must be between 1 and 2000', '8 jobs already queued (limit 8); wait for one to finish or cancel one'])('shows why a job was refused: %s', async (detail) => {
    lab(() => answer(200, { jobs: [] }), () => answer(422, { detail }));
    render(<EngineeringLab role="operator" />);
    await waitFor(() => expect(screen.getByLabelText('Sweep scenario').options.length).toBeGreaterThan(1));
    fireEvent.change(screen.getByLabelText('Sweep scenario'), { target: { value: 'healthy_baseline' } });
    fireEvent.click(screen.getByTestId('job-start'));
    expect(await screen.findByTestId('sim-error')).toHaveTextContent(detail);
  });

  it('after a backend restart drops the vanished job, clears the outage message and stops polling', async () => {
    vi.useFakeTimers();
    let state = 'running'; let reads = 0;
    lab(() => { reads += 1; if (state === 'down') throw new TypeError('Failed to fetch'); return answer(200, { jobs: state === 'running' ? [{ id: 'abc', kind: 'sweep', status: 'RUNNING', progress: 0.4 }] : [] }); });
    render(<EngineeringLab role="operator" />);
    await flush();
    expect(screen.getByTestId('job-abc')).toBeInTheDocument();
    state = 'down';
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    expect(screen.getByTestId('sim-error')).toBeInTheDocument();
    state = 'restarted';
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    expect(screen.queryByTestId('job-abc')).toBeNull();
    expect(screen.queryByTestId('sim-error')).toBeNull();
    const after = reads;
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(reads).toBe(after);
  });
});

describe('hardware polling', () => {
  it('a late answer for earlier dependencies does not replace the newer result', async () => {
    const old = deferred();
    const h = renderHook(({ id }) => usePoll(() => (id === 'a' ? old.promise : Promise.resolve(`data-${id}`)), 0, [id]), { initialProps: { id: 'a' } });
    h.rerender({ id: 'b' });
    await waitFor(() => expect(h.result.current.data).toBe('data-b'));
    await act(async () => { old.resolve('data-a'); });
    expect(h.result.current.data).toBe('data-b');
  });
});

// Drop the live socket, wait only until its replacement exists, and deliver the replacement's first snapshot while it is still listening.
async function reconnect(snap) {
  const before = sockets.length;
  act(() => sockets.at(-1).onclose({ code: 1006 }));
  for (let i = 0; i < 160 && sockets.length === before; i++) await act(async () => { await vi.advanceTimersByTimeAsync(100); });
  expect(sockets).toHaveLength(before + 1);
  expect(typeof sockets.at(-1).onmessage).toBe('function');
  act(() => sockets.at(-1).snapshot(snap));
  await flush();
}

function appServer({ status = { mode: 'SIMULATION', device: {}, models: {} } } = {}) {
  const s = { posts: [], fail: false };
  vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => {
    const path = String(url).replace('/api/torqva', '').split('?')[0];
    if (o.method && o.method !== 'GET') {
      s.posts.push(`${path} ${o.body}`);
      if (s.fail) throw new TypeError('Failed to fetch');
      return ok({ id: s.posts.length, action: JSON.parse(o.body || '{}').action, state: 'SENT', reasons: [] });
    }
    if (path === '/me') return ok({ user: 'tester', role: 'operator' });
    if (path === '/status') return ok(status);
    if (path === '/device/status') return ok({ ...SNAP, limits: { max_duty_pct: 100, max_rpm: 3000 } });
    if (path === '/device/commands') return ok({ commands: [] });
    return ok(path === '/telemetry' ? { samples: [] } : []);
  }));
  return s;
}
const posted = (server, path) => server.posts.filter((p) => p.startsWith(`${path} `));

describe('no motion command is replayed after a reconnect', () => {
  it('START and SET_SPEED (the second one not delivered) are each sent once, across drops and restarted-backend snapshots', async () => {
    const server = appServer();
    const snap = { ...SNAP, limits: { max_duty_pct: 100, max_rpm: 3000 } };
    window.localStorage.setItem('torqva.mode', 'PHYSICAL');
    render(<TorqvaApp pollMs={100000} wsFactory={wsFactory} />);
    await screen.findByText(/tester · /);
    await waitFor(() => expect(sockets.length).toBe(1));
    act(() => sockets[0].snapshot(snap));
    fireEvent.change(await screen.findByLabelText('Duty percent'), { target: { value: '30' } });
    await waitFor(() => expect(screen.getByTestId('btn-start')).not.toBeDisabled());
    fireEvent.click(screen.getByTestId('btn-start'));
    await waitFor(() => expect(posted(server, '/device/commands')).toHaveLength(1));
    fireEvent.change(screen.getByLabelText('Speed setpoint rpm'), { target: { value: '1200' } });
    await waitFor(() => expect(screen.getByTestId('btn-speed')).not.toBeDisabled());
    server.fail = true;                                                       // the backend goes away: this command is not delivered
    fireEvent.click(screen.getByTestId('btn-speed'));
    await waitFor(() => expect(posted(server, '/device/commands')).toHaveLength(2));
    const total = server.posts.length;
    vi.useFakeTimers();
    for (let i = 0; i < 3; i++) {
      await reconnect({ ...snap, drive: 'IDLE', t: 0 });
      server.fail = false;
      expect(screen.getByText('Backend live stream')).toBeInTheDocument();
    }
    expect(server.posts).toHaveLength(total);
    for (const s of sockets) for (const m of s.sent) expect(['auth', 'ping']).toContain(m.type);
  }, 30000);

  it('a clock run is sent once and is not sent again when a restarted, paused backend comes back', async () => {
    const status = { mode: 'SIMULATION', device: {}, models: {}, t: 5, clock: { state: 'PAUSED', t: 5, rate: 5 } };
    const server = appServer({ status });
    window.localStorage.setItem('torqva.mode', 'SIMULATION');
    window.history.replaceState(null, '', '#/scenario');
    render(<TorqvaApp pollMs={500} wsFactory={wsFactory} />);
    const run = await screen.findByRole('button', { name: /^Run$/ });
    await waitFor(() => expect(sockets.length).toBe(1));
    act(() => sockets[0].snapshot(SNAP));
    await waitFor(() => expect(run).not.toBeDisabled());
    fireEvent.click(run);
    await waitFor(() => expect(posted(server, '/simulation/clock')).toHaveLength(1));
    const total = server.posts.length;
    vi.useFakeTimers();
    for (let i = 0; i < 3; i++) { await reconnect(SNAP); await act(async () => { await vi.advanceTimersByTimeAsync(3000); }); }
    expect(posted(server, '/simulation/clock')).toHaveLength(1);
    expect(server.posts).toHaveLength(total);
  }, 30000);
});

describe('further late and shared reads', () => {
  it('a failed read while the socket is down withdraws freshness that an earlier read had restored', async () => {
    vi.useFakeTimers();
    const server = streamServer();
    const h = renderHook(() => useDeviceStream(true, wsFactory, 3000));
    await flush();
    act(() => sockets[0].snapshot());
    act(() => sockets[0].onclose({ code: 1006 }));
    await act(async () => { await vi.advanceTimersByTimeAsync(3500); });
    expect(h.result.current.snap.telemetry_fresh).toBe(true);                  // the API still says so
    server.status = () => ({ ok: false, status: 500, json: async () => ({ detail: 'boom' }) });
    await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
    expect(h.result.current.snap.telemetry_fresh).toBe(false);
  });

  it('a read after a recording write does not join a read that started before it', async () => {
    const slow = deferred(); let reads = 0;
    vi.stubGlobal('fetch', vi.fn(async (url, o = {}) => {
      if (o.method === 'POST') return ok({});
      reads += 1; return reads === 1 ? slow.promise : ok({ active: false });
    }));
    const before = api.recordingStatus();
    await recordingApi.annotate('s1', { notes: 'x' });
    const after = api.recordingStatus();
    slow.resolve(ok({ active: true }));
    expect((await before).active).toBe(true);
    expect((await after).active).toBe(false);
  });

  it('a 401 for the previous sign-in does not end the new one', async () => {
    const late = deferred(); let statusReads = 0;
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      const path = String(url).replace('/api/torqva', '').split('?')[0];
      if (path === '/me') return ok({ user: 'tester', role: 'operator' });
      if (path === '/status') { statusReads += 1; return statusReads === 1 ? late.promise : new Promise(() => {}); }
      if (path === '/device/status') return ok(SNAP);
      if (path === '/device/commands') return ok({ commands: [] });
      return ok(path === '/telemetry' ? { samples: [] } : []);
    }));
    window.localStorage.setItem('torqva.mode', 'SIMULATION');
    render(<TorqvaApp pollMs={100000} wsFactory={wsFactory} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }));
    fireEvent.change(screen.getByLabelText('Access token'), { target: { value: 't2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await screen.findByText(/tester · /);
    await act(async () => { late.resolve({ ok: false, status: 401, json: async () => ({ detail: 'old' }) }); await new Promise((r) => setTimeout(r, 10)); });
    expect(screen.queryByRole('form', { name: 'Sign in' })).toBeNull();
  });
});
