// The Dataset & Recording Workspace downloads. They once requested /recording/sessions/<id>/export WITHOUT the /api/torqva prefix, so the dev server answered with the
// app's own index.html and that page was saved as the "CSV". These tests pin the URL and the way the file is saved.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { api } from '../shared/api.js';
import { recordingApi } from '../shared/recordingApi.js';

describe('recording export URLs', () => {
  it('go through the API prefix', () => {
    expect(api.recordingExportUrl('20261211_081149_physical')).toBe('/api/torqva/recording/sessions/20261211_081149_physical/export');
    expect(api.recordingReportUrl('20261211_081149_physical')).toBe('/api/torqva/recording/sessions/20261211_081149_physical/report');
    expect(recordingApi.exportUrl('s1', 'csv')).toBe('/api/torqva/recording/sessions/s1/export?format=csv');
    expect(recordingApi.exportUrl('s1', 'json')).toBe('/api/torqva/recording/sessions/s1/export?format=json');
    expect(recordingApi.exportUrl('s1')).toBe('/api/torqva/recording/sessions/s1/export');
  });

  it('encode an id that is not path-safe instead of changing the route', () => {
    expect(api.recordingExportUrl('a/b?c')).toBe('/api/torqva/recording/sessions/a%2Fb%3Fc/export');
  });
});

describe('recordingApi.downloadExport', () => {
  let clicked;
  beforeEach(() => {
    clicked = [];
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:test');
    globalThis.URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () { clicked.push({ href: this.href, download: this.download }); });
  });
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

  it.each([['csv', '_readings.csv'], ['json', '.json'], ['zip', '.zip']])('saves %s under the right file name and sends the sign-in', async (format, ext) => {
    const fetchMock = vi.fn(async () => ({ ok: true, status: 200, blob: async () => new Blob(['x']) }));
    vi.stubGlobal('fetch', fetchMock);
    await recordingApi.downloadExport('20261211_081149_physical', format);
    const [url, opts] = fetchMock.mock.calls[0];
    expect(url).toContain('/api/torqva/recording/sessions/20261211_081149_physical/export');
    expect(opts.headers.Authorization).toMatch(/^Bearer /);
    expect(clicked).toHaveLength(1);
    expect(clicked[0].download).toBe(`torqva_session_20261211_081149_physical${ext}`);
  });

  it('shows an error and saves nothing when the server refuses', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 404, blob: async () => new Blob(['<html>']) })));
    await expect(recordingApi.downloadExport('nope', 'csv')).rejects.toThrow(/HTTP 404/);
    expect(clicked).toHaveLength(0);
  });

  it('never saves a web page as a dataset, even when the answer is a 200', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, headers: new Headers({ 'content-type': 'text/html' }), blob: async () => new Blob(['<!DOCTYPE html>']) })));
    await expect(recordingApi.downloadExport('s1', 'csv')).rejects.toThrow(/web page/);
    expect(clicked).toHaveLength(0);
  });
});
