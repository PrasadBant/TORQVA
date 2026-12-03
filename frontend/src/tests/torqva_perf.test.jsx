import React from 'react';
import { render, screen, fireEvent, waitFor, act, cleanup } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { useDeviceHistories } from '../telemetry/DeviceLive.jsx';
import { TimeSeriesChart } from '../shared/viz/charts.jsx';
import { RecordingIndicator } from '../shared/recording.jsx';
import EdgeEvidence from '../shared/EdgeEvidence.jsx';
import { api } from '../shared/api.js';

function HistoryProbe({ signals, seconds = 60, enabled = true, everyMs = 2500 }) {
  const { series, err } = useDeviceHistories(signals, seconds, enabled, everyMs);
  return (
    <div>
      <span data-testid="rpm-len">{(series.rpm || []).length}</span>
      <span data-testid="cur-len">{(series.current || []).length}</span>
      <span data-testid="err">{err ? err.message : ''}</span>
    </div>
  );
}

describe('Workstream 9 frontend performance optimizations', () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
  });

  it('useDeviceHistories uses 1 batched /device/histories call and pauses when document.hidden is true', async () => {
    vi.useFakeTimers();
    const calls = [];
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      const u = String(url);
      calls.push(u);
      if (u.includes('/device/histories')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            series: {
              rpm: [[100, 1200], [101, 1210]],
              current: [[100, 1.2]],
            },
          }),
        };
      }
      throw new Error(`Unexpected URL: ${u}`);
    }));

    render(<HistoryProbe signals={['rpm', 'current']} everyMs={2500} />);
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByTestId('rpm-len')).toHaveTextContent('2');
    expect(screen.getByTestId('cur-len')).toHaveTextContent('1');
    expect(calls).toHaveLength(1);
    expect(calls[0]).toContain('/device/histories?');

    // Hide tab -> interval ticks must not poll
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    await act(async () => { await vi.advanceTimersByTimeAsync(7500); });
    expect(calls).toHaveLength(1);

    // Unhide tab -> immediate refresh on visibilitychange
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
      await Promise.resolve();
    });
    expect(calls).toHaveLength(2);
  });

  it('useDeviceHistories falls back cleanly to individual /device/history calls on 404', async () => {
    const calls = [];
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      const u = String(url);
      calls.push(u);
      if (u.includes('/device/histories')) {
        return { ok: false, status: 404, json: async () => ({ detail: 'Not Found' }) };
      }
      if (u.includes('/device/history')) {
        return { ok: true, status: 200, json: async () => ({ points: [[1, 42]] }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    }));

    render(<HistoryProbe signals={['rpm', 'current']} everyMs={60000} />);
    await waitFor(() => expect(screen.getByTestId('rpm-len')).toHaveTextContent('1'));
    expect(screen.getByTestId('cur-len')).toHaveTextContent('1');
    expect(calls.filter((u) => u.includes('/device/histories'))).toHaveLength(1);
    expect(calls.filter((u) => u.includes('/device/history?'))).toHaveLength(2);
  });

  it('TimeSeriesChart throttles pointermove hover via requestAnimationFrame and preserves static path DOM nodes', async () => {
    const rafCallbacks = [];
    let rafId = 0;
    const cancelSpy = vi.fn((id) => {
      const idx = rafCallbacks.findIndex((c) => c.id === id);
      if (idx >= 0) rafCallbacks.splice(idx, 1);
    });
    vi.stubGlobal('requestAnimationFrame', vi.fn((cb) => {
      const id = ++rafId;
      rafCallbacks.push({ id, cb });
      return id;
    }));
    vi.stubGlobal('cancelAnimationFrame', cancelSpy);

    const series = [{
      id: 'rpm',
      label: 'Speed',
      unit: 'rpm',
      data: [[1000, 100], [1001, 200], [1002, 300], [1003, 400]],
    }];

    const { unmount } = render(<TimeSeriesChart title="Hover test" series={series} />);
    const svg = screen.getByRole('img');
    vi.spyOn(svg, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 900, height: 360, right: 900, bottom: 360, x: 0, y: 0, toJSON() {} });
    const pathEl = document.querySelector('path[data-series="rpm"]');
    expect(pathEl).toBeTruthy();

    // Multiple rapid pointermoves coalesce into a single rAF callback
    const move = (x) => {
      const e = new Event('pointermove', { bubbles: true });
      Object.defineProperty(e, 'clientX', { value: x });
      fireEvent(svg, e);
    };
    move(200);
    move(400);
    move(600);
    expect(rafCallbacks).toHaveLength(1);

    await act(async () => {
      const item = rafCallbacks.shift();
      item.cb(16);
    });
    expect(document.querySelector('.tq-viz-tip')).toBeInTheDocument();
    expect(document.querySelector('path[data-series="rpm"]')).toBe(pathEl);

    // Scheduling a frame then leaving cancels the pending rAF
    move(300);
    expect(rafCallbacks).toHaveLength(1);
    fireEvent.pointerLeave(svg);
    expect(cancelSpy).toHaveBeenCalled();

    // Scheduling a frame then unmounting cancels the pending rAF
    move(350);
    expect(rafCallbacks).toHaveLength(1);
    unmount();
    expect(cancelSpy).toHaveBeenCalledTimes(2);
  });

  it('RecordingIndicator and EdgeEvidence skip polling while document.hidden is true', async () => {
    vi.useFakeTimers();
    const recSpy = vi.spyOn(api, 'recordingStatus').mockResolvedValue({ active: false, session_id: null, readings_count: 0, duration_s: 0 });
    const edgeSpy = vi.spyOn(api, 'edgeEvidence').mockResolvedValue({ available: false, reason: 'offline' });

    render(
      <>
        <RecordingIndicator />
        <EdgeEvidence mode="PHYSICAL" variant="chip" />
      </>
    );
    await act(async () => { await Promise.resolve(); });
    expect(recSpy).toHaveBeenCalledTimes(1);
    expect(edgeSpy).toHaveBeenCalledTimes(1);

    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    await act(async () => { await vi.advanceTimersByTimeAsync(12000); });
    expect(recSpy).toHaveBeenCalledTimes(1);
    expect(edgeSpy).toHaveBeenCalledTimes(1);

    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
      await Promise.resolve();
    });
    expect(recSpy).toHaveBeenCalledTimes(2);
    expect(edgeSpy).toHaveBeenCalledTimes(2);
  });
});
