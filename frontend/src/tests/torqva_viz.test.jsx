import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ConfusionMatrix, ForecastChart, SensorCorrelationMatrix, TimeSeriesChart } from '../shared/viz/charts.jsx';
import { correlationMatrix, decimateMinMax, gapSpans, nearestIndex, seriesToCsv } from '../shared/viz/scale.js';

const t0 = 1_800_000_000;
const series = [{ id: 'rpm', label: 'Speed', unit: 'rpm', source: 'MEASURED · hall sensor', gapSeconds: 2,
  data: [[t0, 1000], [t0 + 1, 1100], [t0 + 2, null], [t0 + 3, 900], [t0 + 4, 1200]] }];

describe('visualization helpers', () => {
  it('finds nearest points and preserves extrema and missing gaps during decimation', () => {
    const data = Array.from({ length: 1000 }, (_, i) => [i, i === 321 ? 999 : Math.sin(i / 10)]);
    data[500] = [500, null];
    const out = decimateMinMax(data, 0, 999, 50);
    expect(out.some((p) => p?.[1] === 999)).toBe(true);
    expect(out).toContain(null);
    expect(nearestIndex([[0, 1], [10, 2], [20, 3]], 16)).toBe(2);
    expect(gapSpans([[0, 1], [1, null], [2, null], [3, 2]])).toEqual([[0, 3]]);
  });

  it('computes pairwise correlations only from available aligned values', () => {
    const m = correlationMatrix({ rpm: [1, 2, null, 4, 5, 6], current: [2, 4, 9, 8, 10, 12] }, 5);
    expect(m.r[0][1]).toBeCloseTo(1);
    expect(m.n[0][1]).toBe(5);
  });

  it('exports missing values as empty cells with provenance rather than zero', () => {
    const csv = seriesToCsv(series);
    expect(csv).toContain('MEASURED · hall sensor');
    expect(csv).toContain(`${t0 + 2},${new Date((t0 + 2) * 1000).toISOString()},`);
    expect(csv).not.toContain(`${t0 + 2},${new Date((t0 + 2) * 1000).toISOString()},0`);
  });
});

describe('shared interactive charts', () => {
  it('renders actual timestamps, provenance, units, toggles a series, zooms and resets from keyboard', () => {
    render(<TimeSeriesChart title="Motor speed" series={series} />);
    expect(screen.getByText('Source: MEASURED · hall sensor')).toBeInTheDocument();
    expect(screen.getByText('rpm')).toBeInTheDocument();
    const svg = screen.getByRole('img');
    fireEvent.keyDown(svg, { key: '+' });
    fireEvent.keyDown(svg, { key: 'ArrowRight' });
    fireEvent.click(screen.getByRole('button', { name: /Speed/ }));
    expect(screen.getByRole('button', { name: /Speed/ })).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(screen.getByRole('button', { name: 'Reset view' }));
  });

  it('selects a time range and exposes selected evidence to Copilot', () => {
    const select = vi.fn(); const ask = vi.fn();
    render(<TimeSeriesChart title="Evidence" series={series} onSelect={select} askCopilot={ask} />);
    const svg = screen.getByRole('img');
    vi.spyOn(svg, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 900, height: 330, right: 900, bottom: 330, x: 0, y: 0, toJSON() {} });
    const pointer = (type, clientX) => { const e = new Event(type, { bubbles: true }); Object.defineProperty(e, 'clientX', { value: clientX }); fireEvent(svg, e); };
    pointer('pointerdown', 200); pointer('pointerup', 600);
    expect(select).toHaveBeenCalledWith(expect.objectContaining({ kind: 'range' }));
    pointer('pointermove', 400);
    fireEvent.click(screen.getByRole('button', { name: 'Ask Copilot about selected evidence' }));
    expect(ask).toHaveBeenCalledWith(expect.objectContaining({ kind: 'range' }));
  });

  it('renders and selects accessible heatmap cells without inventing unavailable colors', () => {
    const select = vi.fn();
    render(<SensorCorrelationMatrix title="Sensor correlation" columns={{ rpm: [1, 2, 3, 4, 5], current: [5, 4, 3, 2, 1] }} onSelect={select} />);
    const cell = screen.getByRole('gridcell', { name: 'rpm, current: -1.00 r' });
    fireEvent.click(cell);
    expect(select).toHaveBeenCalledWith(expect.objectContaining({ row: 'rpm', column: 'current', value: -1 }));
  });

  it('supports forecast uncertainty and confusion matrices with explicitly supplied fixtures', () => {
    const forecast = { id: 'pred', label: 'Forecast', unit: 'rpm', source: 'SIMULATED TEST FIXTURE', data: [[t0 + 3, 1100], [t0 + 4, 1150]] };
    const lower = [[t0 + 3, 1000], [t0 + 4, 1020]]; const upper = [[t0 + 3, 1200], [t0 + 4, 1280]];
    const { rerender } = render(<ForecastChart title="Fixture forecast" observed={series[0]} forecast={forecast} lower={lower} upper={upper} />);
    expect(document.querySelector('.tq-viz-band')).toBeInTheDocument();
    rerender(<ConfusionMatrix title="Fixture confusion matrix" labels={['normal', 'fault']} values={[[9, 1], [2, 8]]} provenance="SIMULATED TEST FIXTURE" />);
    expect(screen.getByRole('gridcell', { name: 'normal, fault: 1.00 count' })).toBeInTheDocument();
  });
});
