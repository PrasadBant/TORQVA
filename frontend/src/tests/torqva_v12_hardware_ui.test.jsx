import React from 'react';
import { render, screen, cleanup } from '@testing-library/react';
import { vi, describe, it, expect, afterEach } from 'vitest';
import { DevicePage } from '../device/device.jsx';
import { DeviceLive } from '../telemetry/DeviceLive.jsx';
import { AlarmProvider } from '../safety/alarmContext.jsx';

vi.mock('../shared/lazyCharts.jsx', () => ({
  HistoryChart: () => <div data-testid="mock-chart" />,
}));

vi.mock('../shared/api.js', () => ({
  api: {
    devicePorts: async () => ({ ports: [] }),
    deviceHistory: async () => ({ points: [] }),
  },
}));

vi.mock('../device/wirelessWorkspace.jsx', () => ({
  WirelessControlCard: () => <div data-testid="mock-wireless-card" />,
}));

afterEach(() => {
  cleanup();
});

const now = Date.now() / 1000;
const val = (v, unit) => ({ value: v, valid: v !== null, stale: false, origin: 'device_measurement', unit, received_unix: now });

const SNAP_V12 = {
  connection: 'CONNECTED',
  handshake: true,
  device_id: 'TORQVA-V12',
  origin: 'physical_device',
  state_label: 'PHYSICAL DEVICE CONNECTED',
  port: 'COM7',
  firmware: '3.3.0',
  device_profile: 'esp32s3_uart_wireless',
  telemetry_fresh: true,
  last_rx_unix: now,
  counters: { frames: 42 },
  hardware_inventory: { mcu: 'ESP32-S3 N16R8 (CH343 UART + Wi-Fi + OTA)' },
  operating_range: { nominal_rpm_min: 0, nominal_rpm_max: 3000 },
  sensor_health_leds: [1, 1, 1, 1, 1],
  audio: { valid: true, clipping: false, crest_factor: 2.8, band_low_pct: 41.2, band_mid_pct: 46.5, band_high_pct: 12.3 },
  rfid: { health: 1, events: [{ tag_hash: 'a1b2****', event: 'TAP', action: 'STOP', reason: 'ALLOWED_STOP' }] },
  values: {
    rpm: val(2450, 'rpm'),
    current: val(1.42, 'A'),
    voltage: val(24.0, 'V'),
    power: val(34.1, 'W'),
    housing: val(35.2, '°C'),
    acceleration: val(1.01, 'g'),
    sound_dbfs: val(-28.4, 'dBFS'),
    sound_dom_freq: val(245, 'Hz'),
    sound_centroid: val(580, 'Hz'),
    duty: { value: 72, valid: true, origin: 'device_command_state', received_unix: now },
  },
  sensor_status: {
    rpm: 'valid', current: 'valid', voltage: 'valid', housing: 'valid',
    acceleration: 'valid', sound_dbfs: 'valid',
  },
};

describe('TORQVA v12 Hardware Manager & Live Monitor UI', () => {
  it('renders Hardware Inventory, 0-3000 RPM range, 5 LEDs, RFID, and GPIO pin map on DevicePage', () => {
    const stream = { snap: SNAP_V12, events: [], ws: 'open', refresh: vi.fn() };
    render(<DevicePage stream={stream} role="admin" go={vi.fn()} />);

    const card = screen.getByTestId('dev-hw-inventory');
    expect(card).toHaveTextContent('ESP32-S3 N16R8');
    expect(card).toHaveTextContent('0–3000 RPM nominal');
    expect(card).toHaveTextContent('INMP441 I2S Mic');
    expect(card).toHaveTextContent('HALL:OK');
    expect(card).toHaveTextContent('MIC:OK');
    expect(card).toHaveTextContent('esp32s3_uart_wireless');
    expect(screen.getByTestId('dev-pinmap')).toHaveTextContent('DIN(SD) GPIO 46');
  });

  it('renders INMP441 uncalibrated dBFS acoustic channels, band energy, MIC pill, and RFID card on DeviceLive', () => {
    const stream = { snap: SNAP_V12, frameRate: 10, droppedCount: 0, commands: [] };
    render(
      <AlarmProvider>
        <DeviceLive stream={stream} />
      </AlarmProvider>
    );

    expect(screen.getByTestId('sensor-status-sound_dbfs')).toHaveTextContent('MIC: VALID');
    const acCard = screen.getByTestId('dev-acoustic-rfid');
    expect(acCard).toHaveTextContent('MIC ONLINE');
    expect(acCard).toHaveTextContent('-28.4');
    expect(acCard).toHaveTextContent('41.2% / 46.5% / 12.3%');
    expect(acCard).toHaveTextContent('a1b2****');
    expect(screen.getByTestId('dev-chart-sound_dbfs')).toHaveTextContent('uncalibrated relative dBFS');
  });
});
