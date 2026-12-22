import { getToken } from '../access/token.js';
import { api, ApiError, READ_TIMEOUT_MS, dropSharedReads } from './api.js';
import { plainify, plainText } from './plain.js';
import { downloadBlob } from './download.js';

const BASE = (import.meta.env && import.meta.env.VITE_API_BASE_URL) || '';

async function reqJson(path, { method = 'GET', body } = {}) {
  const ctl = method === 'GET' && typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = ctl ? setTimeout(() => ctl.abort(), READ_TIMEOUT_MS) : null;
  try {                                                                     // the timer covers the body too
    return await exchange(path, { method, body, signal: ctl ? ctl.signal : undefined });
  } catch (e) {
    if (ctl && ctl.signal.aborted && !(e instanceof ApiError)) {
      throw new Error(`The backend did not answer within ${READ_TIMEOUT_MS / 1000} s`);
    }
    throw e;
  } finally {
    if (timer) clearTimeout(timer);
    if (method !== 'GET') dropSharedReads?.();          // later reads must not join one that started before this write
  }
}

async function exchange(path, { method, body, signal }) {
  const res = await fetch(`${BASE}/api/torqva${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${getToken()}`,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
  if (!res.ok) {
    const j = await res.json().catch(() => ({}));
    const d = j.detail;
    const text = typeof d === 'string'
      ? d
      : d && typeof d.message === 'string'
        ? d.message
        : d
          ? JSON.stringify(d)
          : `HTTP ${res.status}`;
    throw new ApiError(res.status, plainText(text));
  }
  return res.json().then(plainify);
}

function buildQuery(params = {}) {
  const sp = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v === undefined || v === null || v === '') return;
    sp.set(k, String(v));
  });
  const qs = sp.toString();
  return qs ? `?${qs}` : '';
}

function uploadDatasetMultipart(file, fields = {}, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open('POST', `${BASE}/api/torqva/recording/import`);
    x.setRequestHeader('Authorization', `Bearer ${getToken()}`);
    if (onProgress && x.upload) {
      x.upload.onprogress = (e) => {
        if (e.lengthComputable) onProgress(e.loaded, e.total);
      };
    }
    x.onerror = () => reject(new Error('Dataset upload did not reach the backend'));
    x.onload = () => {
      let j = {};
      try { j = JSON.parse(x.responseText || '{}'); } catch { /* ignore */ }
      if (x.status >= 200 && x.status < 300) {
        resolve(plainify(j));
        return;
      }
      const d = j.detail;
      const msg = typeof d === 'string'
        ? d
        : d && typeof d.message === 'string'
          ? d.message
          : `HTTP ${x.status}`;
      reject(new ApiError(x.status, plainText(msg)));
    };
    const f = new FormData();
    f.append('file', file, file.name);
    Object.entries(fields).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') {
        f.append(k, Array.isArray(v) ? v.join(',') : String(v));
      }
    });
    x.send(f);
  });
}

export const recordingApi = {
  status: () => api.recordingStatus(),
  start: (mode = 'PHYSICAL') => api.recordingStart(mode),
  startWithMetadata: async (mode = 'PHYSICAL', metadata = null) => {
    const res = await api.recordingStart(mode);
    const sid = res?.session_id;
    if (sid && metadata && (metadata.notes || metadata.experiment_template || (metadata.tags && metadata.tags.length))) {
      try {
        await reqJson(`/recording/sessions/${encodeURIComponent(sid)}/annotate`, {
          method: 'POST',
          body: metadata,
        });
      } catch (_) {
        // Recording started even if optional metadata annotation fails on older backends
      }
    }
    return res;
  },
  stop: () => api.recordingStop(),
  sessions: (params = null) => {
    if (!params || Object.keys(params).length === 0) return api.recordingSessions();
    return reqJson(`/recording/sessions${buildQuery(params)}`);
  },
  session: (sid) => api.recordingSession(sid),
  rows: (sid, maxPoints = 600) => api.recordingRows(sid, maxPoints),
  summary: () => api.recordingSummary(),
  sessionSummary: (sid) => api.recordingSessionSummary(sid),
  workspace: (params = {}) => reqJson(`/recording/workspace${buildQuery(params)}`),
  templates: () => reqJson('/recording/templates'),
  quality: (sid) => reqJson(`/recording/sessions/${encodeURIComponent(sid)}/quality`),
  annotate: (sid, body) => reqJson(`/recording/sessions/${encodeURIComponent(sid)}/annotate`, { method: 'POST', body }),
  recover: (sid) => reqJson(`/recording/sessions/${encodeURIComponent(sid)}/recover`, { method: 'POST' }),
  compare: (sessionIds, maxPoints = 180) =>
    reqJson('/recording/compare', { method: 'POST', body: { session_ids: sessionIds, max_points: maxPoints } }),
  importFile: (file, fields = {}, onProgress) => uploadDatasetMultipart(file, fields, onProgress),
  importJson: (body) => reqJson('/recording/import', { method: 'POST', body }),
  exportUrl: (sid, format = 'zip') => {
    const baseUrl = api.recordingExportUrl(sid);
    return format === 'zip' ? baseUrl : `${baseUrl}?format=${encodeURIComponent(format)}`;
  },
  downloadExport: async (sid, format = 'zip') => {
    const url = recordingApi.exportUrl(sid, format);
    const res = await fetch(url, { headers: { Authorization: `Bearer ${getToken()}` } });
    if (!res.ok) throw new ApiError(res.status, `Export failed (HTTP ${res.status})`);
    if (/^text\/html/i.test(res.headers?.get?.('content-type') || '')) throw new ApiError(res.status, 'Export failed: the server answered with a web page instead of the file');
    const blob = await res.blob();
    const ext = format === 'csv' ? '_readings.csv' : format === 'json' ? '.json' : '.zip';
    downloadBlob(`torqva_session_${sid}${ext}`, blob);
  },
  reportUrl: (sid) => api.recordingReportUrl(sid),
  openReport: (sid) => api.openSessionReport(sid),
};
