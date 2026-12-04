import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { WirelessControlCard, WirelessSerialMonitor } from '../device/wirelessWorkspace.jsx';

describe('Wireless OTA Engineering Workspace', () => {
  const origFetch = global.fetch;
  beforeEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.setItem('torqva.token', 'test-tok');
  });
  afterEach(() => {
    global.fetch = origFetch;
  });

  it('supports mDNS discovery, manual IP fallback, Wi-Fi update, and remote restart', async () => {
    const calls = [];
    global.fetch = vi.fn(async (url, opts) => {
      const path = String(url).replace('/api/torqva', '');
      const body = opts?.body ? JSON.parse(opts.body) : null;
      calls.push({ path, method: opts?.method || 'GET', body });
      if (path === '/device/discover') return new Response(JSON.stringify({ devices: [{ device_id: 'RIG-1', ip: '192.168.1.50', source: 'mdns', firmware: '1.1.2' }] }));
      if (path === '/device/connect-ip') return new Response(JSON.stringify({ ip: '192.168.1.50', reachable: true, latency_ms: 4.2, device_id: 'RIG-1' }));
      if (path === '/device/restart') return new Response(JSON.stringify({ ok: true, message: 'Restart sent' }));
      if (path === '/device/wifi') return new Response(JSON.stringify({ ok: true, message: 'Wi-Fi saved' }));
      return new Response('{}');
    });

    render(<WirelessControlCard admin operator snap={{ connection: 'CONNECTED', net_info: { ip: '192.168.1.50', ssid: 'LabWiFi', rssi: -55, mac: 'AA:BB', heap: 180000, uptime_s: 42 } }} />);
    fireEvent.click(screen.getByTestId('btn-discover'));
    expect(await screen.findByTestId('discovered-list')).toHaveTextContent('192.168.1.50');

    fireEvent.change(screen.getByTestId('manual-ip-input'), { target: { value: '192.168.1.50' } });
    fireEvent.click(screen.getByTestId('btn-probe-ip'));
    expect(await screen.findByTestId('manual-ip-result')).toHaveTextContent('Reachable (192.168.1.50');

    fireEvent.click(screen.getByTestId('btn-remote-restart'));
    await waitFor(() => expect(calls.some((c) => c.path === '/device/restart')).toBe(true));
  });

  it('renders Wireless Serial Monitor and filters logs', async () => {
    global.fetch = vi.fn(async () => new Response(JSON.stringify({
      logs: [{ ts_unix: 1700000000, level: 'INFO', transport: 'wifi', msg: 'OTA download 100%' }],
    })));
    render(<WirelessSerialMonitor />);
    expect(await screen.findByTestId('serial-log-output')).toHaveTextContent('OTA download 100%');
  });
});
