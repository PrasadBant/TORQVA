import { getToken } from '../access/token.js';
// TORQVA API client. Token is kept in sessionStorage only (cleared when the tab closes).
import { plainify, plainifyJson, plainText } from './plain.js';

const BASE = (import.meta.env && import.meta.env.VITE_API_BASE_URL) || '';
export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

// Reads time out so a backend that stops answering (rather than refusing) cannot leave the polling loop waiting forever. Writes are not timed
// out: aborting a POST would not undo it on the server, it would only hide whether it happened.
export const READ_TIMEOUT_MS = 20000;

// Analyze-now calls only read evidence and record an assessment; aborting one that hangs cannot leave a half-applied change, so they time out like reads
// and the button never stays loading forever.
const PASSIVE_POST = /^\/(diagnostics|anomaly|prediction|recommendations|investigation|recovery)\/(analy[sz]e|refresh)(\?|$)/;

const RAW = /^\/simulation\/workbench\/receipts/;
// Network names, device ids and job text come from the user's router and the board, not from TORQVA's analysis layers. An SSID such as "C4 Lab" must never be
// reworded into product language, so provisioning responses and their error messages are shown exactly as received.
// Data platform answers are data (file and column names, query results): rewording a cell would falsify it.
const VERBATIM = /^\/(provisioning\/|device\/networks|warehouse\/)/;

// Identical reads that are already in flight share one request. Pages poll on a timer and also refresh on every live frame, so while the backend
// is busy the same URL used to be queued again and again, which made a slow answer slower. A shared read costs the backend nothing extra.
const inflight = new Map();
export const inflightReads = () => inflight.size;
// A read that started before a write, or before an event announced a change, may answer with the old state: later readers must not join it.
export const dropSharedReads = () => inflight.clear();

function req(path, opts = {}) {
  if ((opts.method || 'GET') !== 'GET') return send(path, opts).finally(dropSharedReads);
  const key = `${getToken()}|${path}`;
  const hit = inflight.get(key);
  if (hit) return hit.p;                                                    // one URL has at most one in-flight GET; its own timeout releases every waiter
  const p = send(path, opts).finally(() => { if (inflight.get(key)?.p === p) inflight.delete(key); });
  inflight.set(key, { p });
  return p;
}

async function send(path, { method = 'GET', body } = {}) {
  const ctl = (method === 'GET' || PASSIVE_POST.test(path)) && typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = ctl ? setTimeout(() => ctl.abort(), READ_TIMEOUT_MS) : null;
  try {                                                                     // the timer covers the body too: headers can arrive and the body never
    return await exchange(path, { method, body, signal: ctl ? ctl.signal : undefined });
  } catch (e) {
    if (ctl && ctl.signal.aborted && !(e instanceof ApiError)) throw new Error(`The backend did not answer within ${READ_TIMEOUT_MS / 1000} s`);
    throw e;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function exchange(path, { method, body, signal }) {
  const res = await fetch(`${BASE}/api/torqva${path}`, {
    method,
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${getToken()}` },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
  if (!res.ok) {
    const j = await res.json().catch(() => ({}));
    const d = j.detail;
    const text = typeof d === 'string' ? d : d && typeof d.message === 'string' ? d.message : d ? JSON.stringify(d) : `HTTP ${res.status}`;
    const apiErr = new ApiError(res.status, VERBATIM.test(path) ? text : plainText(text));
    if (d && typeof d === 'object' && typeof d.code === 'string') apiErr.code = d.code;
    apiErr.detail = d;                                                     // the structured detail (a FastAPI 422 is a list of {loc, msg}), for callers that list the fields
    throw apiErr;
  }
  // Prose from the backend is shown in product language (no internal layer ids). Decision summaries are kept exactly as recorded:
  // they carry a SHA-256 digest and are exported as JSON, so their text must match the record byte for byte.
  if (RAW.test(path) || VERBATIM.test(path)) return res.json();
  if (typeof Response !== 'undefined' && res instanceof Response && typeof res.text === 'function') {
    return res.text().then(plainifyJson);
  }
  return res.json().then(plainify);
}

/** Firmware upload (multipart) with real upload progress via XMLHttpRequest. A field that is a File (the signature file) is sent as a file, any other as text. */
function uploadFirmware(file, fields, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open('POST', `${BASE}/api/torqva/firmware/releases`);
    x.setRequestHeader('Authorization', `Bearer ${getToken()}`);
    if (onProgress && x.upload) x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded, e.total); };
    x.onerror = () => reject(new Error('The upload did not reach the backend'));
    x.onload = () => {
      let j = {};
      try { j = JSON.parse(x.responseText || '{}'); } catch { /* not JSON */ }
      if (x.status >= 200 && x.status < 300) { resolve(plainify(j)); return; }
      const d = j.detail;
      const e = new ApiError(x.status, plainText(typeof d === 'string' ? d : d && typeof d.message === 'string' ? d.message : `HTTP ${x.status}`));
      e.code = d && d.code;
      reject(e);
    };
    const f = new FormData();
    f.append('file', file, file.name);
    Object.entries(fields || {}).forEach(([k, v]) => { if (typeof Blob !== 'undefined' && v instanceof Blob) f.append(k, v, v.name || k); else f.append(k, v ?? ''); });
    x.send(f);
  });
}

// A binary the backend built (an experiment image): sent with the token, returned as a Blob for the browser to save.
async function downloadBlob(path) {
  const res = await fetch(`${BASE}/api/torqva${path}`, { headers: { Authorization: `Bearer ${getToken()}` } });
  if (!res.ok) throw new ApiError(res.status, `HTTP ${res.status}`);
  return res.blob();
}

// A file the backend builds (export, backup). Sent with the token, returned as text; the caller offers it to the browser as a download.
async function download(path) {
  const res = await fetch(`${BASE}/api/torqva${path}`, { headers: { Authorization: `Bearer ${getToken()}` } });
  if (!res.ok) {
    const j = await res.json().catch(() => ({}));
    const d = j.detail;
    throw new ApiError(res.status, typeof d === 'string' ? d : d && typeof d.message === 'string' ? d.message : `HTTP ${res.status}`);
  }
  return res.text();
}

export const api = {
  dropSharedReads,
  // Data Engineering (torqva/warehouse): reads recordings, writes only its own tables. SQL is read-only and checked by the backend.
  dataOverview: () => req('/warehouse/overview'),
  dataSources: () => req('/warehouse/sources'),
  dataQuality: (id) => req(`/warehouse/sources/${encodeURIComponent(id)}/quality`),
  dataLineage: (id) => req(`/warehouse/sources/${encodeURIComponent(id)}/lineage`),
  dataSchemas: () => req('/warehouse/schemas'),
  dataTables: () => req('/warehouse/tables'),
  dataQuery: (body) => req('/warehouse/query', { method: 'POST', body }),
  dataRunDetail: (id) => req(`/warehouse/runs/${encodeURIComponent(id)}`),
  dataJobs: () => req('/warehouse/jobs'),
  dataRun: (action) => req('/warehouse/jobs', { method: 'POST', body: { action } }),
  dataJobCancel: (id) => req(`/warehouse/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  dataLive: (on) => req('/warehouse/live', { method: 'POST', body: { on } }),
  dataDatasets: () => req('/warehouse/datasets'),
  dataDatasetBuild: (body) => req('/warehouse/datasets', { method: 'POST', body }),
  dataDatasetFile: (name, version, part) => downloadBlob(`/warehouse/datasets/${encodeURIComponent(name)}/${version}/${part}`),
  // Firmware Manager: Update Firmware, Code Editor, History. The backend owns every state, percentage and result.
  fwStatus: () => req('/firmware/status'),
  fwHistory: () => req('/firmware/history'),
  fwReleases: () => req('/firmware/releases'),
  fwRelease: (id) => req(`/firmware/releases/${encodeURIComponent(id)}`),
  fwUpload: uploadFirmware,
  fwFlash: (body) => req('/firmware/flash', { method: 'POST', body }),
  fwBuildFlash: (body) => req('/firmware/build-flash', { method: 'POST', body }),
  fwBuild: (body) => req('/firmware/builds', { method: 'POST', body }),
  fwRestore: (body) => req('/firmware/restore', { method: 'POST', body }),
  fwJobs: () => req('/firmware/jobs'),
  fwJob: (id) => req(`/firmware/jobs/${encodeURIComponent(id)}`),
  fwJobLog: (id) => download(`/firmware/jobs/${encodeURIComponent(id)}/log`),
  fwExperimentArtifact: (sha) => downloadBlob(`/firmware/experiment/artifacts/${encodeURIComponent(sha)}`),
  fwCancelJob: (id) => req(`/firmware/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  fwStudioTree: (project) => req(`/firmware/studio/${project}/tree`),
  fwStudioFile: (project, path) => req(`/firmware/studio/${project}/file?path=${encodeURIComponent(path)}`),
  fwStudioSave: (project, body) => req(`/firmware/studio/${project}/files`, { method: 'PUT', body }),
  fwStudioReset: (project, path, expectRevision) => req(`/firmware/studio/${project}/reset`, { method: 'POST', body: expectRevision == null ? { path } : { path, expect_revision: expectRevision } }),
  fwStudioConfig: (project, body) => req(`/firmware/studio/${project}/config`, { method: 'PUT', body }),
  fwStudioRevisions: (project) => req(`/firmware/studio/${project}/revisions`),
  fwStudioRevision: (project, n) => req(`/firmware/studio/${project}/revisions/${n}`),
  fwStudioRevisionFile: (project, n, path) => req(`/firmware/studio/${project}/revisions/${n}/file?path=${encodeURIComponent(path)}`),
  fwStudioRevisionDiff: (project, n, against = 'current') => req(`/firmware/studio/${project}/revisions/${n}/diff?against=${encodeURIComponent(against)}`),
  fwStudioRestore: (project, n, body) => req(`/firmware/studio/${project}/revisions/${n}/restore`, { method: 'POST', body }),
  fwDeployments: () => req('/firmware/deployments'),
  fwAssistantStatus: () => req('/firmware/assistant/status'),
  fwAssistantAnalyze: (body) => req('/firmware/assistant/analyze', { method: 'POST', body }),
  // Wi-Fi provisioning over USB. The password travels only in the POST body and is never part of a URL or a response.
  provStatus: () => req('/provisioning/status'),
  provStart: (body) => req('/provisioning/jobs', { method: 'POST', body }),
  provJob: (id) => req(`/provisioning/jobs/${encodeURIComponent(id)}`),
  provHistory: () => req('/provisioning/history?limit=15'),
  provScan: () => req('/provisioning/scan', { method: 'POST' }),
  provSwitch: (body) => req('/provisioning/network-switch', { method: 'POST', body }),
  provRecoveryClear: () => req('/provisioning/recovery/clear', { method: 'POST', body: { confirm: true } }),
  provGatewayCert: () => req('/provisioning/gateway-cert', { method: 'POST', body: {} }),
  deviceDiscover: () => req('/device/discover'),
  deviceConnectIp: (body) => req('/device/connect-ip', { method: 'POST', body }),
  deviceWifi: () => req('/device/wifi'),
  deviceWifiUpdate: (body) => req('/device/wifi', { method: 'POST', body }),
  deviceRestart: () => req('/device/restart', { method: 'POST' }),
  deviceLogs: (limit = 300, search = '', level = '') => req(`/device/logs?limit=${Number(limit)}&search=${encodeURIComponent(search)}&level=${encodeURIComponent(level)}`),
  deviceLogsDownload: async (format = 'txt') => {
    const res = await fetch(`${BASE}/api/torqva/device/logs/download?format=${encodeURIComponent(format)}`, {
      headers: { Authorization: `Bearer ${getToken()}` },
    });
    if (!res.ok) throw new ApiError(res.status, `HTTP ${res.status}`);
    return res.text();
  },
  // Hardware Manager: one registry, one evidence model. Reads never send anything to the device.
  hwDescriptor: () => req('/hardware/descriptor'),
  hwStates: () => req('/hardware/states'),
  hwPins: () => req('/hardware/pins'),
  hwPinsExport: (format = 'csv') => download(`/hardware/pins/export?format=${encodeURIComponent(format)}`),
  hwEvents: (limit = 200, component = '', search = '') => req(`/hardware/events?limit=${Number(limit)}&component=${encodeURIComponent(component)}&search=${encodeURIComponent(search)}`),
  hwVerify: (component, note = '') => req('/hardware/verification', { method: 'POST', body: { component, note } }),
  hwUnverify: (component) => req(`/hardware/verification/${encodeURIComponent(component)}`, { method: 'DELETE' }),
  hwCalibration: () => req('/hardware/calibration'),
  hwCalCapture: (channel, seconds = 8) => req(`/hardware/calibration/${encodeURIComponent(channel)}/capture`, { method: 'POST', body: { seconds } }),
  hwCalPreview: (channel, body) => req(`/hardware/calibration/${encodeURIComponent(channel)}/preview`, { method: 'POST', body }),
  hwCalSave: (channel, body) => req(`/hardware/calibration/${encodeURIComponent(channel)}/save`, { method: 'POST', body }),
  hwCalRestore: (channel, record_id) => req(`/hardware/calibration/${encodeURIComponent(channel)}/restore`, { method: 'POST', body: { record_id } }),
  hwMotor: () => req('/hardware/motor'),
  hwPeripherals: () => req('/hardware/peripherals'),
  hwBackup: () => download('/hardware/backup'),
  hwRestore: (document, apply = false) => req('/hardware/restore', { method: 'POST', body: { document, apply } }),
  hwComms: () => req('/hardware/comms'),
  hwCheck: () => req('/hardware/check', { method: 'POST' }),
  hwLogs: (limit = 300, search = '', source = '') => req(`/hardware/logs?limit=${Number(limit)}&search=${encodeURIComponent(search)}&source=${encodeURIComponent(source)}`),
  hwLogsExport: (format = 'csv', search = '', source = '') => download(`/hardware/logs/export?format=${encodeURIComponent(format)}&search=${encodeURIComponent(search)}&source=${encodeURIComponent(source)}`),
  hwRecoveryPlan: () => req('/hardware/recovery'),
  hwRecover: () => req('/hardware/recovery', { method: 'POST' }),
  portsIdentified: () => req('/device/ports/identified'),
  netList: () => req('/device/networks'),
  netSave: (ssid, password) => req('/device/networks', { method: 'POST', body: { ssid, password: password || null } }),
  netRemove: (id) => req(`/device/networks/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  netConnect: (id) => req(`/device/networks/${encodeURIComponent(id)}/connect`, { method: 'POST' }),
  netLaptop: (ssid = '', adapter = '') => req(`/device/networks/laptop?ssid=${encodeURIComponent(ssid)}&adapter=${encodeURIComponent(adapter)}`),
  wifiLinkHold: () => req('/device/wifi-link/hold', { method: 'POST' }),
  wifiLinkRelease: () => req('/device/wifi-link/release', { method: 'POST' }),
  me: () => req('/me'),
  status: () => req('/status'),
  telemetry: (last = 300) => req(`/telemetry?last=${last}`),
  incidents: () => req('/incidents'),
  decisions: () => req('/decisions'),
  predictions: () => req('/predictions'),
  commands: () => req('/commands'),
  outcomes: () => req('/outcomes'),
  cases: () => req('/cases'),
  log: () => req('/log'),
  evaluation: () => req('/evaluation/latest'),
  evaluationPhysical: () => req('/evaluation/physical'),
  evaluationC2C4: () => req('/evaluation/c2c4'),
  predictionChecks: () => req('/prediction-checks'),
  deviceDiagnostics: () => req('/device/diagnostics'),
  deviceStatus: () => req('/device/status'),
  deviceCommands: () => req('/device/commands'),
  deviceHistory: (signal, seconds) => req(`/device/history?signal=${encodeURIComponent(signal)}&seconds=${Number(seconds)}`),
  deviceHistories: (signals, seconds) => req(`/device/histories?signals=${encodeURIComponent(Array.isArray(signals) ? signals.join(',') : signals)}&seconds=${Number(seconds)}`),
  devicePorts: () => req('/device/ports'),
  deviceConnect: (body) => req('/device/connect', { method: 'POST', body }),
  deviceDisconnect: () => req('/device/disconnect', { method: 'POST' }),
  deviceCommand: (body) => req('/device/commands', { method: 'POST', body }),
  rfidEnroll: (window_s) => req('/device/rfid/enroll', { method: 'POST', body: { window_s } }),
  rfidCancel: () => req('/device/rfid/cancel', { method: 'POST' }),
  rfidRemove: (slot) => req('/device/rfid/remove', { method: 'POST', body: { slot } }),
  audit: () => req('/audit'),
  // Simulation Engine V2 (docs/architecture/SIMULATION_ENGINE.md section 7). Simulation only: nothing here reaches /device/* or a serial port.
  // Virtual time is advanced by the backend clock; the browser sends clock actions and never steps time itself.
  simEngine: () => req('/simulation/engine'),
  simModelsStatus: () => req('/simulation/models/status'),                                   // not_initialised | fitting | ready | failed (read-only)
  simModelsWarm: () => req('/simulation/models/warm', { method: 'POST' }),                   // the operator entered the Simulation workspace: fit or load the models in the background
  simClock: (body) => req('/simulation/clock', { method: 'POST', body }),                    // {action: run|pause|step|reset, rate?, steps?}
  simDrive: (body) => req('/simulation/drive', { method: 'POST', body }),                    // {command: START|SET_PWM|SET_SPEED|SET_RAMP|STOP, duty_pct?, rpm?, ramp_up?, ramp_down?}
  simFaults: () => req('/simulation/faults'),
  simFaultAdd: (body) => req('/simulation/faults', { method: 'POST', body }),
  simFaultRemove: (id) => req(`/simulation/faults/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  simSamples: (sensor, last = 1) => req(`/simulation/samples?sensor=${encodeURIComponent(sensor)}&last=${Number(last)}`),
  simGroundTruth: (last = 60) => req(`/simulation/ground-truth?last=${Number(last)}`),
  simScenarios: () => req('/simulation/scenarios'),
  simScenarioSave: (body) => req('/simulation/scenarios', { method: 'POST', body }),
  simScenarioDuplicate: (id) => req(`/simulation/scenarios/${encodeURIComponent(id)}/duplicate`, { method: 'POST' }),
  simScenarioDelete: (id) => req(`/simulation/scenarios/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  simScenarioImport: (body) => req('/simulation/scenarios/import', { method: 'POST', body }),
  simScenarioExport: (id) => download(`/simulation/scenarios/${encodeURIComponent(id)}/export`),   // raw text: an export is saved byte for byte
  simScenarioRun: (id) => req(`/simulation/scenarios/${encodeURIComponent(id)}/run`, { method: 'POST' }),
  simJobStart: (kind, spec) => req('/simulation/jobs', { method: 'POST', body: { kind, spec } }),   // kind: sweep | dataset | evaluation
  simJobs: () => req('/simulation/jobs'),
  simJob: (id) => req(`/simulation/jobs/${encodeURIComponent(id)}`),
  simJobCancel: (id) => req(`/simulation/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  simDatasets: () => req('/simulation/datasets'),
  simDatasetExport: (id, format = 'csv') => downloadBlob(`/simulation/datasets/${encodeURIComponent(id)}/export?format=${encodeURIComponent(format)}`),   // a Blob (zip is binary)
  // Analyst workbench: simulation only (the backend refuses these without a software simulation; nothing here reaches a device).
  wbPlan: () => req('/simulation/workbench/plan'),
  wbSequence: (body) => req('/simulation/workbench/sequence', { method: 'POST', body }),
  wbPredict: (targets) => req(`/simulation/workbench/predict?${targets.map((t) => `targets=${encodeURIComponent(t)}`).join('&')}`),   // a pure read
  wbCheck: (body) => req('/simulation/workbench/check', { method: 'POST', body }),
  wbRequest: (body) => req('/simulation/workbench/request', { method: 'POST', body }),
  wbAdaptive: (budget) => req('/simulation/workbench/adaptive', { method: 'POST', body: { budget } }),
  wbCounterfactual: (body) => req('/simulation/workbench/counterfactual', { method: 'POST', body }),
  wbCounterfactualGet: (id) => req(`/simulation/workbench/counterfactual/${encodeURIComponent(id)}`),
  wbCounterfactualRerun: (id) => req(`/simulation/workbench/counterfactual/${encodeURIComponent(id)}/rerun`, { method: 'POST' }),
  wbTrace: (incident) => req(`/simulation/workbench/trace${incident ? `?incident=${encodeURIComponent(incident)}` : ''}`),
  wbReceipts: () => req('/simulation/workbench/receipts'),
  wbReceipt: (id) => req(`/simulation/workbench/receipts/${encodeURIComponent(id)}`),
  // Unified diagnostic workflow (both modes; the backend enforces mode isolation, roles and every safety gate).
  wfPatterns: (mode) => req(`/workflow/patterns?mode=${encodeURIComponent(mode)}`),
  wfStart: (body) => req('/workflow/runs', { method: 'POST', body }),
  wfRuns: (mode) => req(`/workflow/runs?mode=${encodeURIComponent(mode)}`),
  wfGet: (id) => req(`/workflow/runs/${encodeURIComponent(id)}`),
  wfAuthorize: (id) => req(`/workflow/runs/${encodeURIComponent(id)}/authorize`, { method: 'POST' }),
  wfCancel: (id, reason = '') => req(`/workflow/runs/${encodeURIComponent(id)}/cancel`, { method: 'POST', body: { reason } }),
  approve: () => req('/approvals/approve', { method: 'POST' }),
  reject: () => req('/approvals/reject', { method: 'POST' }),
  stop: () => req('/commands/stop', { method: 'POST' }),
  labRegimes: () => req('/lab/regimes'),
  labChecklist: () => req('/lab/checklist'),
  labSessions: () => req('/lab/sessions'),
  labExperiments: () => req('/lab/experiments'),
  labCreate: (body) => req('/lab/sessions', { method: 'POST', body }),
  labChecklistConfirm: (id, items) => req(`/lab/sessions/${id}/checklist`, { method: 'POST', body: { items } }),
  labRun: (id) => req(`/lab/sessions/${id}/run`, { method: 'POST' }),
  labReveal: (id) => req(`/lab/sessions/${id}/reveal`, { method: 'POST' }),
  labReproduce: (id) => req(`/lab/sessions/${id}/reproduce`, { method: 'POST' }),
  labExperiment: (body) => req('/lab/experiments', { method: 'POST', body }),
  attList: () => req('/attestation/candidates'),
  attOne: (id) => req(`/attestation/candidates/${id}`),
  attRefs: () => req('/attestation/references'),
  attEvents: () => req('/attestation/events'),
  attHold: () => req('/attestation/warmup'),
  attHoldStart: (body) => req('/attestation/warmup/start', { method: 'POST', body }),
  attHoldEnd: () => req('/attestation/warmup/end', { method: 'POST' }),
  attCapture: () => req('/attestation/candidates', { method: 'POST' }),
  attRefresh: (id, rev) => req(`/attestation/candidates/${id}/refresh`, { method: 'POST', body: { expected_rev: rev } }),
  attAttest: (id, body) => req(`/attestation/candidates/${id}/attest`, { method: 'POST', body }),
  attReject: (id, body) => req(`/attestation/candidates/${id}/reject`, { method: 'POST', body }),
  attRevoke: (id, body) => req(`/attestation/candidates/${id}/revoke`, { method: 'POST', body }),
  attActivate: (v, reason) => req(`/attestation/references/${v}/activate`, { method: 'POST', body: { reason } }),
  attRollback: (reason) => req('/attestation/references/rollback', { method: 'POST', body: { reason } }),
  // Physical Recovery Verification (C5) and Continuous Intelligence (C6)
  recoveryPhysical: () => req('/recovery/physical'),
  recoveryVerifyPhysical: () => req('/recovery/verify-physical', { method: 'POST' }),
  attPhysicalCandidates: () => req('/attestation/physical/candidates'),
  attPhysicalOne: (id) => req(`/attestation/physical/candidates/${id}`),
  attPhysicalCapture: () => req('/attestation/physical/capture', { method: 'POST' }),
  attPhysicalAttest: (id, body) => req(`/attestation/physical/candidates/${id}/attest`, { method: 'POST', body }),
  attPhysicalReject: (id, body) => req(`/attestation/physical/candidates/${id}/reject`, { method: 'POST', body }),
  attPhysicalRevoke: (id, body) => req(`/attestation/physical/candidates/${id}/revoke`, { method: 'POST', body }),
  attPhysicalReferences: () => req('/attestation/physical/references'),
  attPhysicalActivate: (v, reason) => req(`/attestation/physical/references/${v}/activate`, { method: 'POST', body: { reason } }),
  attPhysicalRollback: (reason) => req('/attestation/physical/references/rollback', { method: 'POST', body: { reason } }),
  attPhysicalWarmup: () => req('/attestation/physical/warmup'),
  attPhysicalWarmupStart: (body) => req('/attestation/physical/warmup/start', { method: 'POST', body }),
  attPhysicalWarmupEnd: () => req('/attestation/physical/warmup/end', { method: 'POST' }),
  // Edge Neural AI (read-only and advisory: nothing here can command the motor, deploy a model or train one)
  edgeOverview: (mode = 'PHYSICAL') => req(`/edge-ai/overview?mode=${encodeURIComponent(mode)}`),
  edgeEvidence: (mode = 'PHYSICAL') => req(`/edge-ai/evidence?mode=${encodeURIComponent(mode)}`),
  edgeHistory: (mode = 'PHYSICAL', n = 240) => req(`/edge-ai/history?mode=${encodeURIComponent(mode)}&n=${n}`),
  edgeSignal: (mode = 'PHYSICAL') => req(`/edge-ai/signal?mode=${encodeURIComponent(mode)}`),
  // Progressive availability: live acoustic monitoring, classical features, training readiness, validated and embedded neural levels (each with its own status and reason)
  edgeAcoustic: (mode = 'PHYSICAL', n = 240) => req(`/edge-ai/acoustic?mode=${encodeURIComponent(mode)}&n=${n}`),
  edgeAcousticSummary: (mode = 'PHYSICAL') => req(`/edge-ai/acoustic?mode=${encodeURIComponent(mode)}&view=summary`),
  edgeModels: () => req('/edge-ai/models'),
  edgeModel: (version) => req(`/edge-ai/models/${encodeURIComponent(version)}`),
  edgeEvaluation: (version) => req(`/edge-ai/evaluation/${encodeURIComponent(version)}`),
  edgeDatasets: () => req('/edge-ai/datasets'),
  edgeScenarios: () => req('/edge-ai/scenarios'),
  edgeScenario: (id) => req(`/edge-ai/scenarios/${encodeURIComponent(id)}`),
  edgeCaptureStart: ({ windows = 30, every = 2, capture_id } = {}) => req('/edge-ai/capture/start', {
    method: 'POST',
    body: { windows, every, ...(capture_id ? { capture_id } : {}) },
  }),
  edgeCaptureStop: () => req('/edge-ai/capture/stop', { method: 'POST' }),
  edgeCaptureStatus: () => req('/edge-ai/capture/status'),
  edgeCaptureSessions: () => req('/edge-ai/capture/sessions'),
  // Session recording (CSV recording, events, summary, export)
  recordingStatus: () => req('/recording/status'),
  recordingStart: (mode = 'PHYSICAL') => req(`/recording/start?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  recordingStop: () => req('/recording/stop', { method: 'POST' }),
  recordingSessions: () => req('/recording/sessions'),
  recordingSession: (sid) => req(`/recording/sessions/${encodeURIComponent(sid)}`),
  recordingRows: (sid, n = 600) => req(`/recording/sessions/${encodeURIComponent(sid)}/rows?max_points=${n}`),
  recordingSessionSummary: (sid) => req(`/recording/sessions/${encodeURIComponent(sid)}/summary`),
  recordingSummary: () => req('/recording/summary'),
  recordingExportUrl: (sid) => `${BASE}/api/torqva/recording/sessions/${encodeURIComponent(sid)}/export`,
  recordingReportUrl: (sid) => `${BASE}/api/torqva/recording/sessions/${encodeURIComponent(sid)}/report`,
  resetHistory: () => req('/history/reset', { method: 'POST' }),
  // Limits configuration (Feature 1)
  getLimits: () => req('/limits'),
  updateLimit: (key, value, enabled) => req('/limits', { method: 'PUT', body: { key, value, enabled } }),
  resetLimits: () => req('/limits/reset', { method: 'POST' }),
  // Diagnostic Workflow coordinator (passive: none of these operates the motor) and the shared incident registry.
  dgOverview: (mode) => req(`/diagnostics/overview?mode=${encodeURIComponent(mode)}`),
  dgMeasurements: (mode) => req(`/diagnostics/measurements?mode=${encodeURIComponent(mode)}`),
  dgAnalyze: (mode) => req(`/diagnostics/analyze?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  dgAssessments: (mode, limit = 20) => req(`/diagnostics/assessments?mode=${encodeURIComponent(mode)}&limit=${limit}`),
  dgIncidents: (mode, { q = '', state = '', openOnly = false } = {}) => req(`/diagnostics/incidents?mode=${encodeURIComponent(mode)}&q=${encodeURIComponent(q)}&state=${encodeURIComponent(state)}${openOnly ? '&open_only=true' : ''}`),
  dgIncident: (mode, id) => req(`/diagnostics/incidents/${encodeURIComponent(id)}?mode=${encodeURIComponent(mode)}`),
  dgNote: (mode, id, kind, text) => req(`/diagnostics/incidents/${encodeURIComponent(id)}/notes?mode=${encodeURIComponent(mode)}`, { method: 'POST', body: { kind, text } }),
  dgReopen: (mode, id, reason = '') => req(`/diagnostics/incidents/${encodeURIComponent(id)}/reopen?mode=${encodeURIComponent(mode)}`, { method: 'POST', body: { reason } }),
  dgClose: (mode, id, reason) => req(`/diagnostics/incidents/${encodeURIComponent(id)}/close?mode=${encodeURIComponent(mode)}`, { method: 'POST', body: { reason } }),
  dgTimeline: (mode, incident) => req(`/diagnostics/timeline?mode=${encodeURIComponent(mode)}${incident ? `&incident=${encodeURIComponent(incident)}` : ''}`),
  dgSessions: (mode) => req(`/diagnostics/sessions?mode=${encodeURIComponent(mode)}`),
  dgAnalyzeSession: (mode, sid) => req(`/diagnostics/sessions/${encodeURIComponent(sid)}/analyze?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  // Page 2: Adaptive Anomaly Detection (passive read/acknowledge; never commands hardware).
  anomalyState: (mode) => req(`/anomaly/state?mode=${encodeURIComponent(mode)}`),
  anomalyAnalyze: (mode) => req(`/anomaly/analyze?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  anomalyCorrelation: (mode) => req(`/anomaly/correlation?mode=${encodeURIComponent(mode)}`),
  anomalyAcknowledge: (mode, id, reason = '') => req(`/anomaly/acknowledge/${encodeURIComponent(id)}?mode=${encodeURIComponent(mode)}`, { method: 'POST', body: { reason } }),
  anomalyAnalyzeSession: (mode, sid) => req(`/anomaly/sessions/${encodeURIComponent(sid)}/analyze?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  // Page 3: Failure Prediction (passive forecasting & hypothetical what-if; never commands hardware).
  predState: (mode, horizonS = 60) => req(`/prediction/state?mode=${encodeURIComponent(mode)}&horizon_s=${Number(horizonS)}`),
  predGenerate: (mode, horizonS = 60, target = '') => req(`/prediction/generate?mode=${encodeURIComponent(mode)}&horizon_s=${Number(horizonS)}${target ? `&target=${encodeURIComponent(target)}` : ''}`, { method: 'POST' }),
  predWhatIf: (mode, body) => req(`/prediction/what-if?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  predBacktest: (mode, sid, horizonS = 30) => req(`/prediction/sessions/${encodeURIComponent(sid)}/backtest?mode=${encodeURIComponent(mode)}&horizon_s=${Number(horizonS)}`, { method: 'POST' }),
  // Page 4: Action Recommendations (passive decision intelligence & intervention records; never commands hardware).
  recState: (mode, incident = '') => req(`/recommendations/state?mode=${encodeURIComponent(mode)}${incident ? `&incident=${encodeURIComponent(incident)}` : ''}`),
  recRefresh: (mode, incident = '') => req(`/recommendations/refresh?mode=${encodeURIComponent(mode)}${incident ? `&incident=${encodeURIComponent(incident)}` : ''}`, { method: 'POST' }),
  recGet: (mode, recId) => req(`/recommendations/${encodeURIComponent(recId)}?mode=${encodeURIComponent(mode)}`),
  recDecide: (mode, recId, body) => req(`/recommendations/${encodeURIComponent(recId)}/decide?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  recWhatIf: (mode, body) => req(`/recommendations/what-if?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  recIntervention: (mode, body) => req(`/recommendations/interventions?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  recApplySimulation: (body) => req('/recommendations/interventions/apply-simulation?mode=SIMULATION', { method: 'POST', body }),
  recHistory: (mode, { category = '', status = '', q = '' } = {}) => req(`/recommendations/interventions/history?mode=${encodeURIComponent(mode)}&category=${encodeURIComponent(category)}&status=${encodeURIComponent(status)}&q=${encodeURIComponent(q)}`),
  recHandover: (mode, intId) => req(`/recommendations/handover/${encodeURIComponent(intId)}?mode=${encodeURIComponent(mode)}`),
  // Page 5: Diagnostic Investigation (root-cause hypotheses, graph, history, observations, simulation tests).
  invState: (mode, incident = '') => req(`/investigation/state?mode=${encodeURIComponent(mode)}${incident ? `&incident=${encodeURIComponent(incident)}` : ''}`),
  invRun: (mode, body = {}) => req(`/investigation/run?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  invSelectHypothesis: (mode, hid) => req(`/investigation/hypotheses/${encodeURIComponent(hid)}/select?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  invConfirmHypothesis: (mode, hid, body) => req(`/investigation/hypotheses/${encodeURIComponent(hid)}/confirm?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  invSimilar: (mode, incident = '') => req(`/investigation/similar?mode=${encodeURIComponent(mode)}${incident ? `&incident=${encodeURIComponent(incident)}` : ''}`),
  invObserve: (mode, body) => req(`/investigation/observations?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  invExperiment: (mode, body) => req(`/investigation/experiments?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  invHistory: (mode, { q = '', status = '' } = {}) => req(`/investigation/history?mode=${encodeURIComponent(mode)}&q=${encodeURIComponent(q)}&status=${encodeURIComponent(status)}`),
  invReport: (mode) => req(`/investigation/report?mode=${encodeURIComponent(mode)}`),
  invHandover: (mode) => req(`/investigation/handover?mode=${encodeURIComponent(mode)}`),
  // Page 6 — Recovery Verification (authoritative before/after effectiveness, criteria & Page 7 learning evidence)
  recoveryState: (mode, incident = '', interventionId = '') => req(`/recovery/state?mode=${encodeURIComponent(mode)}${incident ? `&incident=${encodeURIComponent(incident)}` : ''}${interventionId ? `&intervention_id=${encodeURIComponent(interventionId)}` : ''}`),
  recoveryVerify: (mode, body = {}) => req(`/recovery/verify?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  recoveryReevaluate: (mode, rid, body = {}) => req(`/recovery/records/${encodeURIComponent(rid)}/reevaluate?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  recoveryHistory: (mode, { q = '', verdict = '', incident_id = '' } = {}) => req(`/recovery/history?mode=${encodeURIComponent(mode)}&q=${encodeURIComponent(q)}&verdict=${encodeURIComponent(verdict)}&incident_id=${encodeURIComponent(incident_id)}`),
  recoveryRecord: (mode, rid) => req(`/recovery/records/${encodeURIComponent(rid)}?mode=${encodeURIComponent(mode)}`),
  recoveryReport: (mode, { recovery_id = '', format = 'json' } = {}) => req(`/recovery/report?mode=${encodeURIComponent(mode)}${recovery_id ? `&recovery_id=${encodeURIComponent(recovery_id)}` : ''}&format=${encodeURIComponent(format)}`),
  recoveryHandover: (mode, recovery_id = '') => req(`/recovery/handover?mode=${encodeURIComponent(mode)}${recovery_id ? `&recovery_id=${encodeURIComponent(recovery_id)}` : ''}`),
  continuousState: (mode) => req(`/continuous/state?mode=${encodeURIComponent(mode)}`),
  continuousLearn: (mode, body = {}) => req(`/continuous/learn?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  continuousDataset: (mode, body = {}) => req(`/continuous/datasets?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  continuousTrain: (mode, body = {}) => req(`/continuous/training?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  continuousJob: (mode, id) => req(`/continuous/jobs/${encodeURIComponent(id)}?mode=${encodeURIComponent(mode)}`),
  continuousCancel: (mode, id) => req(`/continuous/jobs/${encodeURIComponent(id)}/cancel?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  continuousCompare: (mode, id) => req(`/continuous/models/${encodeURIComponent(id)}/compare?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  continuousShadow: (mode, id) => req(`/continuous/models/${encodeURIComponent(id)}/shadow?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  continuousActivate: (mode, id, body = {}) => req(`/continuous/models/${encodeURIComponent(id)}/activate?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  continuousReject: (mode, id, body = {}) => req(`/continuous/models/${encodeURIComponent(id)}/reject?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  continuousRollback: (mode, body = {}) => req(`/continuous/rollback?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  continuousKnowledgeRevoke: (mode, id, body = {}) => req(`/continuous/knowledge/${encodeURIComponent(id)}/revoke?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  continuousKnowledge: (mode, body) => req(`/continuous/knowledge?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  evaluationState: (mode) => req(`/evaluation/state?mode=${encodeURIComponent(mode)}`),
  evaluationApplied: () => req('/evaluation/applied'),
  evaluationRun: (mode, body = {}) => req(`/evaluation/runs?mode=${encodeURIComponent(mode)}`, { method: 'POST', body }),
  evaluationRunGet: (mode, id) => req(`/evaluation/runs/${encodeURIComponent(id)}?mode=${encodeURIComponent(mode)}`),
  evaluationCancel: (mode, id) => req(`/evaluation/runs/${encodeURIComponent(id)}/cancel?mode=${encodeURIComponent(mode)}`, { method: 'POST' }),
  continuousReport: (mode, format = 'json') => req(`/continuous/report?mode=${encodeURIComponent(mode)}&format=${encodeURIComponent(format)}`),
  evaluationReport: (mode, id, format = 'json') => req(`/evaluation/runs/${encodeURIComponent(id)}/report?mode=${encodeURIComponent(mode)}&format=${encodeURIComponent(format)}`),
  /** The shared session report (HTML), fetched with the bearer token and opened as a local blob so the token never appears in a URL. */
  openSessionReport: async (sid) => {
    const res = await fetch(`${BASE}/api/torqva/recording/sessions/${encodeURIComponent(sid)}/report`, { headers: { Authorization: `Bearer ${getToken()}` } });
    if (!res.ok) throw new ApiError(res.status, `The session report is not available (HTTP ${res.status})`);
    const url = URL.createObjectURL(new Blob([await res.text()], { type: 'text/html' }));
    window.open(url, '_blank', 'noopener');
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  },
  // Copilot (one assistant for every page). chat() streams NDJSON events; abort the signal to stop generating.
  copilotStatus: () => req('/copilot/status'),
  copilotFeedback: (body) => req('/copilot/feedback', { method: 'POST', body }),
  // Model Manager and reports: these affect only the Copilot's own settings and read-only documents; no motor or control path is involved.
  copilotModels: () => req('/copilot/models'),
  copilotSelect: (body) => req('/copilot/models/select', { method: 'POST', body }),
  copilotModelAction: (body) => req('/copilot/models/action', { method: 'POST', body }),
  copilotReport: (body) => req('/copilot/report', { method: 'POST', body }),
  copilotChat: async (body, onEvent, signal) => {
    const res = await fetch(`${BASE}/api/torqva/copilot/chat`, {
      method: 'POST', signal, headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${getToken()}` }, body: JSON.stringify(body),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      const d = j.detail;
      throw new ApiError(res.status, plainText(typeof d === 'string' ? d : d?.message || `HTTP ${res.status}`));
    }
    // Everything that reaches the screen goes through the wording layer: streamed pieces, the final text, the context chip labels and
    // the cited document headings (the project's documents use internal layer ids).
    const emit = (line) => {
      if (!line.trim()) return;
      const ev = JSON.parse(line);
      if (typeof ev.text === 'string') ev.text = plainText(ev.text);
      if (typeof ev.model_text === 'string') ev.model_text = plainText(ev.model_text);
      if (typeof ev.reason === 'string') ev.reason = plainText(ev.reason);
      if (Array.isArray(ev.sources)) ev.sources = ev.sources.map((s) => ({ ...s, heading: plainText(s.heading || '') }));
      if (Array.isArray(ev.context)) ev.context = ev.context.map((c) => ({ ...c, label: plainText(c.label || '') }));
      onEvent(ev);
    };
    if (!res.body?.getReader) { (await res.text()).split('\n').forEach(emit); return; }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n')) >= 0) { emit(buf.slice(0, i)); buf = buf.slice(i + 1); }
    }
    emit(buf);
  },
};
