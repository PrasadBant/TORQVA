import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DataPage } from '../pages/data/DataPage.jsx';
import { ago, bytes, int, secs, toCsv } from '../pages/data/format.js';
import { api } from '../shared/api.js';
import { parseRoute } from '../app/TorqvaApp.jsx';

// Test FIXTURES only (shapes follow docs/architecture/DATA_PLATFORM.md); nothing here is measured data.
const EMPTY = { exists: false, versions: {}, backlog: { available: 3, new: 3, changed: 0, outdated_version: 0 }, live: { on: false }, sources: {}, layers: [], runs: [], quality: {}, last_success: null, totals: {} };
const FULL = {
  ...EMPTY, exists: true, backlog: { available: 2, new: 0, changed: 0, outdated_version: 0 }, sources: { 'recording/PHYSICAL': 2 }, source_bytes: 2048, excluded_sources: 1, disk_bytes: 5000, last_rate_rows_s: 1234,
  layers: [{ layer: 'bronze', files: 1, rows: 100, bytes: 1024 }], quality: { PASS: 1, WARN: 0, FAIL: 1 }, totals: { read: 100, accepted: 90, rejected: 10, unusable_values: 0, rejected_by_reason: { FOREIGN_CLOCK: 10 } },
  last_success: { finished: 1, duration_s: 2 }, runs: [{ run_id: 'r1', kind: 'update', status: 'SUCCEEDED', started: 1, rows_in: 100, rows_out: 90, rows_rejected: 10, sources_done: 2, sources_skipped: 0, sources_failed: 0, duration_s: 2 }],
};
const SOURCES = { sources: [
  { source_id: 'rec:a_physical', kind: 'recording', mode: 'PHYSICAL', bytes: 10, updated: 2, ready: true, excluded: false, origin_class: 'VERIFIED_PHYSICAL', origin_reason: 'verified', quality: { status: 'PASS', score: 1, accepted: 80, rejected: 0 } },
  { source_id: 'rec:b_physical', kind: 'recording', mode: 'PHYSICAL', bytes: 10, updated: 1, ready: true, excluded: true, origin_class: 'TEST_GENERATED_PHYSICAL', origin_reason: 'contaminated: rows of a simulator', quality: { status: 'FAIL', score: 0.5, accepted: 10, rejected: 10 } }] };
const TABLES = { tables: [{ name: 'telemetry', about: 'x', rows: 90, files: 1, bytes: 10, columns: [{ name: 'rpm', type: 'DOUBLE', unit: 'rpm' }] }], examples: [{ id: 'a', title: 'Average speed', sql: 'SELECT 1' }, { id: 'b', title: 'Energy', sql: 'SELECT 2' }] };
const VERSION = { name: 'v', version: 1, kind: 'telemetry', mode: 'PHYSICAL', records: 80, splits: { train: ['a'], val: [], test: [] }, content_hash: 'c'.repeat(64), created_at: 1, spec: {}, files: { data: { name: 'data.parquet', bytes: 10 } } };

let ov;
beforeEach(() => {
  ov = FULL;
  const answer = { dataOverview: () => ov, dataJobs: () => ({ jobs: [] }), dataSources: () => SOURCES, dataTables: () => TABLES, dataDatasets: () => ({ datasets: [VERSION] }), dataRun: () => ({ job_id: 'j' }), dataDatasetBuild: () => ({ job_id: 'k' }),
    dataSchemas: () => ({ version: 's/1', signals: [{ name: 'rpm', unit: 'rpm', kind: 'measured', sensor: 'hall', low: 0, high: 60000 }], headers: [{ fingerprint: 'f', compatible: true, sources: 2, columns: 19, signals: ['rpm'], absent: ['sound_dbfs'] }] }) };
  Object.entries(answer).forEach(([k, f]) => vi.spyOn(api, k).mockImplementation(async () => f()));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const open = async (role = 'operator') => { render(<DataPage role={role} />); await screen.findByTestId('data-live-state'); };
const tab = (name) => fireEvent.click(screen.getByRole('tab', { name }));

describe('Data Engineering page', () => {
  it('has its own route', () => expect(parseRoute('#/data')).toEqual({ view: 'data', tab: null, sub: null }));

  it('shows the counts of the backend and why rows were rejected', async () => {
    await open();
    expect(screen.getByTestId('data-rejected').textContent).toContain('10 foreign clock');
    expect(screen.getByTestId('data-backlog').textContent).toContain('up to date');
    expect(within(screen.getByTestId('data-runs')).getByText('SUCCEEDED')).toBeTruthy();
  });

  it('invents nothing before the first run, and other sections say so', async () => {
    ov = EMPTY;
    await open('viewer');
    expect(screen.getByTestId('data-empty').textContent).toContain('3 sources');
    expect(screen.queryByTestId('data-rejected')).toBeNull();
    tab('SQL');
    expect(screen.getByText(/Nothing has been processed yet/)).toBeTruthy();
    expect(api.dataTables).not.toHaveBeenCalled();
  });

  it('starts a run only on a press, and a viewer has no such button', async () => {
    await open();
    expect(api.dataRun).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('data-run'));
    await waitFor(() => expect(api.dataRun).toHaveBeenCalledWith('update'));
    cleanup();
    await open('viewer');
    ['data-run', 'data-live'].forEach((x) => expect(screen.queryByTestId(x)).toBeNull());
  });

  it('shows a running job with its progress and can cancel it', async () => {
    api.dataJobs.mockResolvedValue({ jobs: [{ id: 'j1', kind: 'warehouse', status: 'RUNNING', progress: 0.4, message: 'validate' }] });
    vi.spyOn(api, 'dataJobCancel').mockResolvedValue({ cancel_requested: true });
    await open();
    expect(screen.getByTestId('data-job').textContent).toContain('40%');
    fireEvent.click(screen.getByTestId('data-cancel'));
    await waitFor(() => expect(api.dataJobCancel).toHaveBeenCalledWith('j1'));
  });

  it('says why a source failed, and shows a failed job only while it is the latest', async () => {
    ov = { ...FULL, runs: [{ ...FULL.runs[0], status: 'PARTIAL', sources_failed: 1 }] };
    api.dataJobs.mockResolvedValue({ jobs: [{ id: 'old', kind: 'warehouse', status: 'FAILED', error: 'disk full', finished: 1 }, { id: 'new', kind: 'warehouse', status: 'DONE', finished: 2 }] });
    vi.spyOn(api, 'dataRunDetail').mockResolvedValue({ run_id: 'r1', error: null, errors: [{ source_id: 'rec:x', layer: 'silver', error: 'unknown unit [K]' }] });
    await open();
    expect(screen.queryByTestId('data-job-failed')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Why' }));
    expect((await screen.findByTestId('data-run-errors')).textContent).toContain('unknown unit [K]');
    cleanup();
    api.dataJobs.mockResolvedValue({ jobs: [{ id: 'new', kind: 'warehouse', status: 'FAILED', error: 'disk full', finished: 2 }] });
    await open();
    expect(screen.getByTestId('data-job-failed').textContent).toContain('disk full');
  });

  it('marks a contaminated recording as hidden and filters', async () => {
    await open();
    tab('Sources & Quality');
    const t = await screen.findByTestId('data-sources');
    expect(within(t).getByTitle(/contaminated/).textContent).toBe('hidden');
    fireEvent.change(screen.getByLabelText('Quality'), { target: { value: 'PASS' } });
    expect(screen.queryByText('rec:b_physical')).toBeNull();
    expect(screen.getByText('rec:a_physical')).toBeTruthy();
  });

  it('runs the text of the editor, shows null as null and a refusal with its reason', async () => {
    vi.spyOn(api, 'dataQuery').mockResolvedValue({ columns: [{ name: 'a', type: 'DOUBLE' }, { name: 'b', type: 'VARCHAR' }], rows: [[1.23456789, null]], row_count: 1, truncated: null, elapsed_ms: 3, limit: 1000, excluded_sources_hidden: 1 });
    await open();
    tab('SQL');
    fireEvent.change(await screen.findByTestId('data-sql'), { target: { value: 'SELECT 5' } });
    fireEvent.click(screen.getByTestId('data-query-run'));
    const r = await screen.findByTestId('data-result');
    expect(api.dataQuery).toHaveBeenCalledWith({ sql: 'SELECT 5', include_excluded: false });
    expect(within(r).getByText('1.2346').getAttribute('title')).toBe('1.23456789');
    expect(within(r).getByText('null')).toBeTruthy();
    expect(r.textContent).toContain('not part of it: 1');
    api.dataQuery.mockRejectedValue(new Error('only SELECT is allowed'));
    fireEvent.click(screen.getByTestId('data-query-run'));
    expect((await screen.findByTestId('data-query-error')).textContent).toContain('only SELECT is allowed');
    expect(screen.queryByTestId('data-result')).toBeNull();
  });

  it('builds a version from usable sources only', async () => {
    await open();
    tab('Dataset Versions');
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'set1' } });
    fireEvent.click(screen.getByTestId('data-build'));
    await waitFor(() => expect(api.dataDatasetBuild).toHaveBeenCalledWith({ name: 'set1', kind: 'telemetry', format: 'parquet', sources: ['rec:a_physical'] }));
  });

  it('shows the format of the sources and what they did not record', async () => {
    await open();
    tab('Tables & Schema');
    expect((await screen.findByTestId('data-formats')).textContent).toContain('sound_dbfs');
  });
});

describe('values', () => {
  it('shows a missing value as a dash, never as zero', () => expect([int(null), secs(undefined), bytes(NaN), ago(null)]).toEqual(['—', '—', '—', '—']));
  it('writes a CSV that a spreadsheet reads as data', () => {
    expect(toCsv([{ name: 'a' }, { name: 'b,c' }], [[-1.5, '=1+1'], [null, 'say "x"']])).toBe('a,"b,c"\r\n-1.5,\'=1+1\r\n,"say ""x"""');
  });
});
