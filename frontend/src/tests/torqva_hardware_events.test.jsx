// The inventory refresh is driven by `hardware_change` events. This test sends them through the REAL stream reducer (useDeviceStream.pushEvent, including its
// merging of repeated events), not through a hand-written event object, so it pins the shape production produces.
import React from 'react';
import { render, screen, waitFor, cleanup, act } from '@testing-library/react';
import { vi, describe, it, expect, afterEach, beforeEach } from 'vitest';
import descriptor from './fixtures/hw_descriptor.json';
import states from './fixtures/hw_states.json';

const m = vi.hoisted(() => ({
  api: {},
  ApiError: class ApiError extends Error { constructor(status, message) { super(message); this.status = status; } },
}));
vi.mock('../shared/api.js', () => ({ api: m.api, ApiError: m.ApiError }));

import { useDeviceStream } from '../telemetry/useDeviceStream.js';
import { resetInventoryCache, useInventory } from '../hardware/hwUtil.js';

class FakeSocket {
  static last = null;
  constructor(url) { this.url = url; this.sent = []; FakeSocket.last = this; setTimeout(() => this.onopen && this.onopen(), 0); }
  send(msg) { this.sent.push(msg); }
  close() { this.onclose && this.onclose(); }
  emit(obj) { this.onmessage({ data: JSON.stringify(obj) }); }
}

const SNAP = { connection: 'CONNECTED', handshake: true, identity: 'verified', origin: 'physical_device', device_id: 'TORQVA-01', telemetry_fresh: true, values: {}, counters: {} };

const wsFactory = (url) => new FakeSocket(url);          // one function for the whole test: a new one per render would make the hook reconnect in a loop

function Probe() {
  const stream = useDeviceStream(true, wsFactory, 100000);
  const inv = useInventory(stream, { heartbeatMs: 100000, fallbackMs: 100000 });
  return <div data-testid="probe" data-ws={stream.ws} data-events={stream.events.length}>{inv.data ? 'ready' : 'loading'}</div>;
}

beforeEach(() => {
  resetInventoryCache();
  for (const k of Object.keys(m.api)) delete m.api[k];
  Object.assign(m.api, {
    hwDescriptor: vi.fn(async () => descriptor), hwStates: vi.fn(async () => states),
    deviceStatus: vi.fn(async () => SNAP), deviceCommands: vi.fn(async () => ({ commands: [] })),
  });
  FakeSocket.last = null;
});
afterEach(() => { cleanup(); });

const event = (type) => ({ type: 'event', name: 'hardware_change', data: { type, component: 'a3144', text: type }, ts: Date.now() / 1000 });

describe('hardware_change events through the real stream reducer', () => {
  it('every hardware change, including a repeat that the reducer merges into one row, makes the page read the states again', async () => {
    render(<Probe />);
    await waitFor(() => expect(FakeSocket.last).not.toBeNull());
    await act(async () => { FakeSocket.last.emit({ type: 'snapshot', data: SNAP }); });
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('ready'));
    expect(screen.getByTestId('probe').dataset.ws).toBe('open');
    await new Promise((r) => setTimeout(r, 300));
    const base = m.api.hwStates.mock.calls.length;                                   // quiet link: no event, no extra read (the heartbeat is far away)

    await act(async () => { FakeSocket.last.emit(event('communication_lost')); });
    await waitFor(() => expect(m.api.hwStates.mock.calls.length).toBe(base + 1));

    await act(async () => { FakeSocket.last.emit(event('communication_lost')); });   // identical and consecutive: the reducer merges it into the same row
    await waitFor(() => expect(m.api.hwStates.mock.calls.length).toBe(base + 2));
    expect(screen.getByTestId('probe').dataset.events).toBe('1');                    // one row, so the trigger had to come from its count, not a new row

    await act(async () => { FakeSocket.last.emit({ type: 'event', name: 'device_state_changed', data: { code: 'x' }, ts: Date.now() / 1000 }); });
    await act(async () => { FakeSocket.last.emit(event('communication_restored')); });
    await waitFor(() => expect(m.api.hwStates.mock.calls.length).toBeGreaterThanOrEqual(base + 3));
  });

  it('other events do not cause a read of the states', async () => {
    render(<Probe />);
    await waitFor(() => expect(FakeSocket.last).not.toBeNull());
    await act(async () => { FakeSocket.last.emit({ type: 'snapshot', data: SNAP }); });
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('ready'));
    await new Promise((r) => setTimeout(r, 300));
    const base = m.api.hwStates.mock.calls.length;
    await act(async () => { FakeSocket.last.emit({ type: 'event', name: 'command_ack', data: { id: 1 }, ts: Date.now() / 1000 }); });
    await new Promise((r) => setTimeout(r, 300));
    expect(m.api.hwStates.mock.calls.length).toBe(base);
  });
});
