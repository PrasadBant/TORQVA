// Dataset & Recording Workspace list behaviour: accurate counts, filter state, stale responses and note precedence.
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, act } from '@testing-library/react';

vi.mock('../shared/recordingApi.js', () => ({
  recordingApi: {
    workspace: vi.fn(),
    templates: vi.fn(async () => ({ templates: [] })),
    rows: vi.fn(async () => null),
    quality: vi.fn(async () => null),
    annotate: vi.fn(async () => ({})),
    compare: vi.fn(async () => null),
    downloadExport: vi.fn(async () => {}),
  },
}));
vi.mock('../shared/api.js', () => ({
  api: {
    recordingSummary: vi.fn(async () => null),
    recordingSessions: vi.fn(async () => []),
    recordingExportUrl: (id) => `/x/${id}`,
    recordingReportUrl: (id) => `/r/${id}`,
    openSessionReport: vi.fn(async () => {}),
  },
}));

import { RecordingModal, formatDuration } from '../shared/recording.jsx';
import { recordingApi } from '../shared/recordingApi.js';

const sess = (id, extra = {}) => ({ session_id: id, mode: 'PHYSICAL', classification: 'VERIFIED_PHYSICAL', readings_count: 10, duration_s: 5, annotations: {}, ...extra });
const ws = (sessions, extra = {}) => ({ sessions, total: sessions.length, total_pages: 1, page: 1, facets: { total_sessions: sessions.length, total_points: 0, indexed_dirs: [] }, ...extra });
const mount = () => render(<RecordingModal open onClose={() => {}} status={{ active: false }} role="operator" />);

beforeEach(() => { vi.clearAllMocks(); window.localStorage.clear(); recordingApi.templates.mockResolvedValue({ templates: [] }); });

describe('formatDuration', () => {
  it('rolls minutes over into hours instead of printing 313:57', () => {
    expect(formatDuration(75)).toBe('01:15');
    expect(formatDuration(18837.81)).toBe('5:13:57');
    expect(formatDuration(null)).toBe('00:00');
  });
});

describe('RecordingModal list', () => {
  it('shows the true range and the recorded total, not just the page length', async () => {
    recordingApi.workspace.mockResolvedValue(ws(Array.from({ length: 25 }, (_, i) => sess(`s${i}`)), { total: 306, total_pages: 13, facets: { total_sessions: 416, total_points: 1, indexed_dirs: [] } }));
    mount();
    await screen.findByText(/Showing 1–25 of 306 matching sessions \(416 recorded\) · page 1 \/ 13/);
  });

  it('explains an empty filter result and offers a way back', async () => {
    recordingApi.workspace.mockResolvedValue(ws([]));
    mount();
    fireEvent.change(await screen.findByLabelText('Search recorded sessions'), { target: { value: 'nothing' } });
    await screen.findByText(/No recorded sessions match these filters/);
    fireEvent.click(screen.getByTestId('recording-clear-filters'));
    await waitFor(() => expect(screen.getByLabelText('Search recorded sessions').value).toBe(''));
  });

  it('ignores a slow older response that arrives after a newer one', async () => {
    let releaseFirst;
    recordingApi.workspace
      .mockImplementationOnce(() => new Promise((res) => { releaseFirst = () => res(ws([sess('OLD')])); }))
      .mockResolvedValue(ws([sess('NEW')]));
    mount();
    fireEvent.change(await screen.findByLabelText('Filter by mode'), { target: { value: 'PHYSICAL' } });
    await screen.findAllByText('NEW');
    await act(async () => { releaseFirst(); });
    expect(screen.queryAllByText('OLD')).toHaveLength(0);
    expect(screen.queryAllByText('NEW').length).toBeGreaterThan(0);
  });

  it('shows the server note, not a stale browser-local copy', async () => {
    window.localStorage.setItem('torqva.session_notes', JSON.stringify({ s1: 'old local note' }));
    recordingApi.workspace.mockResolvedValue(ws([sess('s1', { annotations: { notes: 'server note' } })]));
    mount();
    await screen.findAllByText('server note');
    expect(screen.queryAllByText('old local note')).toHaveLength(0);
  });

  it('tells the user when a note could not be saved on the server', async () => {
    recordingApi.workspace.mockResolvedValue(ws([sess('s1')]));
    recordingApi.annotate.mockRejectedValueOnce(new Error('403 forbidden'));
    mount();
    fireEvent.click(await screen.findByText('+ Add note'));
    fireEvent.change(screen.getByLabelText('Note for s1'), { target: { value: 'hello' } });
    fireEvent.keyDown(screen.getByLabelText('Note for s1'), { key: 'Enter' });
    await screen.findByText(/kept in this browser only: 403 forbidden/);
  });
});
