// Diagnostics: one non-motion hardware check, measured communication health (each metric names its source; unsupported = "not reported", never 0),
// structured logs with a safe export, and one recovery action that reuses the existing connection machinery and never flashes or moves the motor.
import React, { useState } from 'react';
import { Stethoscope, LifeBuoy, Download, Search } from 'lucide-react';
import { api } from '../shared/api.js';
import { plainLabel } from '../shared/plain.js';
import { Card, Disclosure, Empty, ErrorBox, Pill, StepTracker, DataTable, title } from '../components/components.jsx';
import { clock } from '../telemetry/devicePresentation.js';
import { SHAPE, saveText, usePoll, when, hhmmss } from './hwUtil.js';

const CHECK = { pass: ['ok', '✓', 'Pass'], warn: ['warn', '!', 'Warning'], fail: ['crit', '✕', 'Fail'], info: ['info', 'i', 'Info'], not_tested: ['off', '–', 'Not tested'] };
const Chip = ({ s }) => { const [tone, glyph, word] = CHECK[s] || CHECK.not_tested; return <span className={`hw-chip hw-${tone}`}><i aria-hidden="true">{glyph}</i>{word}</span>; };

/* ------------------------------------------------------------------ Hardware check */
function HardwareCheck() {
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const run = async () => { setBusy(true); setErr(null); setRes(null); try { setRes(await api.hwCheck()); } catch (e) { setErr(e); } finally { setBusy(false); } };
  // Stage state comes from the response itself: nothing advances on a timer.
  const steps = (res?.stages || [{ name: 'Checking connection' }, { name: 'Checking components' }, { name: 'Evaluating results' }]).map((s, i, a) => {
    const checks = res ? res.checks.filter((c) => s.ids?.includes(c.id)) : [];
    // A stage whose checks could not run is "skipped", never "complete": a green tick would claim a check that did not happen.
    const untested = checks.filter((c) => c.status === 'not_tested').length;
    const state = busy ? (i === 0 ? 'active' : 'pending') : !res ? 'pending' : checks.some((c) => c.status === 'fail') ? 'failed' : checks.length && untested === checks.length ? 'skipped' : 'done';
    const sub = res && checks.length ? `${checks.length} check${checks.length > 1 ? 's' : ''}${untested ? ` · ${untested === checks.length ? 'none' : `${checks.length - untested}`} tested` : ''}` : undefined;
    return { key: s.name, label: s.name, state, sub, _i: a.length };
  });
  const tone = !res ? 'info' : res.overall === 'pass' ? 'ok' : res.overall === 'not_tested' ? 'info' : res.overall === 'warn' ? 'warn' : 'crit';
  return (
    <Card title="Hardware check" icon={Stethoscope} id="hw-check" testid="hw-check" sub="Reads what the device already reports. Sends nothing, never starts the motor."
      right={<button type="button" className="tq-btn tq-primary" onClick={run} disabled={busy} data-testid="hw-check-run">{busy ? 'Checking…' : 'Run Hardware Check'}</button>}>
      <StepTracker steps={steps} label="Check progress" testid="hw-check-steps" />
      <ErrorBox error={err} />
      {res && (
        <div data-testid="hw-check-result">
          <p className={`tq-callout ${tone} tq-small`} role="status">{res.overall === 'warn' || res.overall === 'fail' ? <strong>Attention needed. </strong> : null}{res.summary}</p>
          <p className="tq-small tq-muted">{res.traffic_sent === false && res.motor_started === false ? 'Non-motion check: no frame was sent to the device and the motor was not started.' : ''}</p>
          <ul className="hw-checks" aria-label="Check results">
            {res.checks.map((c) => (
              <li key={c.id} data-testid={`hw-chk-${c.id}`}><Chip s={c.status} /><span><strong>{c.label}</strong> — {c.summary}
                {c.next_step && <span className="tq-small"> <em>Next: {c.next_step}</em></span>}
                <span className="tq-small tq-muted hw-how"> Source: {c.how}.</span></span></li>))}
          </ul>
          <Disclosure summary="What this check cannot see" meta={`${res.not_verified.length} items`} testid="hw-check-notverified">
            <ul className="tq-list">{res.not_verified.map((t) => <li key={t}><strong>NOT VERIFIED:</strong> {t}</li>)}</ul>
          </Disclosure>
        </div>)}
    </Card>);
}

/* ------------------------------------------------------------------ Communication health */
const METRICS = [['active_transport', 'Active transport'], ['connection_duration_s', 'Connected for'], ['last_packet_age_s', 'Last packet'], ['latency_ms', 'Command latency'], ['telemetry_loss_pct', 'Telemetry loss'],
  ['heartbeat_loss_pct', 'Heartbeat loss'], ['sequence_gaps', 'Sequence gaps'], ['device_restarts', 'Device restarts'], ['wifi_rssi_dbm', 'Wi-Fi signal (board)'], ['reconnection_attempts', 'Reconnection attempts'], ['authentication', 'Authentication']];
function metricText(k, m) {
  const v = m.value;
  if (v === null || v === undefined) return 'not reported';
  if (k === 'latency_ms') return `median ${v.median} ms · p95 ${v.p95} ms · max ${v.max} ms (${v.samples} samples)`;
  if (k === 'authentication') return v.state ? `${v.state}${v.active ? ' · active' : ''}${v.expires_in_s != null ? ` · renews in ${Math.round(v.expires_in_s)} s` : ''}` : 'not reported';
  if (k === 'last_command_response_unix') return hhmmss(v);
  return `${v}${m.unit && m.unit !== 'count' ? ` ${m.unit}` : ''}`;
}
function CommsHealth() {
  const c = usePoll(() => api.hwComms(), 3000, [], SHAPE.comms);
  const d = c.data;
  return (
    <Disclosure summary="Communication metrics" meta="measured by the backend · “not reported” means the link does not provide it" testid="hw-comms">
      <ErrorBox error={c.error} />
      {!d ? <Empty loading>Reading link measurements…</Empty> : (
        <dl className="hw-metrics">
          {METRICS.map(([k, label]) => (d[k] ? (
            <div key={k} data-testid={`hw-m-${k}`} title={d[k].how}><dt>{label}</dt><dd className={d[k].value == null ? 'tq-muted' : 'tq-num'}>{metricText(k, d[k])}</dd></div>) : null))}
        </dl>)}
      {d && (
        <Disclosure summary="How each value is measured" meta={`${METRICS.length} metrics`} testid="hw-comms-sources">
          <dl className="tq-kv tq-small">{METRICS.map(([k, label]) => (d[k] ? <React.Fragment key={k}><dt>{label}</dt><dd>{d[k].how}</dd></React.Fragment> : null))}</dl>
        </Disclosure>)}
    </Disclosure>);
}

/* ------------------------------------------------------------------ Recovery */
function Recovery({ role, stream }) {
  const plan = usePoll(() => api.hwRecoveryPlan(), 5000, [], SHAPE.recovery);
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const admin = role === 'admin';
  const p = plan.data;
  const go = async () => { setBusy(true); setErr(null); setRes(null); try { setRes(await api.hwRecover()); } catch (e) { setErr(e); } finally { setBusy(false); plan.reload(); stream.refresh?.(); } };
  return (
    <Card title="Recover connection" icon={LifeBuoy} id="hw-recover" testid="hw-recover" sub="Bounded; never flashes firmware or moves the motor"
      right={<button type="button" className="tq-btn tq-primary" onClick={go} disabled={busy || !admin || (p && !p.needed)} data-testid="hw-recover-run">{busy ? 'Recovering…' : 'Recover Connection'}</button>}>
      {!admin && <p className="tq-small tq-muted">Recovery needs the admin role.</p>}
      {p && !p.needed && <p className="tq-callout ok tq-small" role="status">{p.note}</p>}
      {p?.needed && (<>
        <p className="tq-small">The connection is not command-ready{p.state ? ` (${p.state.toLowerCase().replaceAll('_', ' ')})` : ''}. Recovery would, in order:</p>
        <ol className="hw-plan" data-testid="hw-recover-plan">{p.steps.map((s) => <li key={s.id}>{s.text}</li>)}</ol>
        <p className="tq-small tq-muted">It will not: {p.never.join('; ')}.</p></>)}
      <ErrorBox error={err || plan.error} />
      {res && (
        <div data-testid="hw-recover-result">
          <p className={`tq-callout tq-small ${res.recovered ? 'ok' : 'warn'}`} role="status"><strong>{res.message}</strong></p>
          <ul className="tq-list tq-small">{res.attempted.map((a) => <li key={a.id}><span aria-hidden="true">{a.ok === true ? '✓' : a.ok === false ? '✕' : '–'}</span> {a.text}</li>)}</ul>
          {res.next_step && <p className="tq-small"><strong>Next:</strong> {res.next_step}</p>}
        </div>)}
    </Card>);
}

/* ------------------------------------------------------------------ Logs */
const SOURCES = [['', 'All sources'], ['hardware', 'Hardware changes'], ['transport', 'Transport'], ['provisioning', 'Wi-Fi changes'], ['device console', 'Device console (admin)']];
function Logs({ role }) {
  const [q, setQ] = useState('');
  const [src, setSrc] = useState('');
  const logs = usePoll(() => api.hwLogs(300, q, src), 5000, [q, src], SHAPE.logs);
  const [err, setErr] = useState(null);
  const rows = logs.data?.logs || [];
  const exportAs = async (fmt) => { setErr(null); try { saveText(`torqva_hardware_log.${fmt}`, await api.hwLogsExport(fmt, q, src), fmt === 'csv' ? 'text/csv' : 'application/x-ndjson'); } catch (e) { setErr(e); } };
  return (
    <Disclosure summary="Logs" meta="redacted at the source and on export: no password, key or token" testid="hw-logs">
      <div className="hw-filters" role="search">
        <label className="hw-search"><Search size={14} aria-hidden="true" /><input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search the log…" aria-label="Search logs" data-testid="hw-log-search" /></label>
        <select value={src} onChange={(e) => setSrc(e.target.value)} aria-label="Filter by source">{SOURCES.map(([k, l]) => (k === 'device console' && role !== 'admin' ? null : <option key={k} value={k}>{l}</option>))}</select>
        <span className="hw-exports"><button type="button" className="tq-btn tq-small" onClick={() => exportAs('csv')}><Download size={13} aria-hidden="true" /> CSV</button><button type="button" className="tq-btn tq-small" onClick={() => exportAs('jsonl')}>JSON lines</button></span>
      </div>
      <ErrorBox error={err || logs.error} />
      {!rows.length ? <Empty>{logs.loading ? 'Reading logs…' : 'No log entries match.'}</Empty> : (
        <ol className="hw-loglist" aria-label="Log entries" data-testid="hw-loglist">
          {rows.map((r, i) => (
            <li key={`${r.at}-${i}`}>
              <details>
                <summary><span className="tq-num">{hhmmss(r.at)}</span> <Pill tone={r.error ? 'crit' : 'info'}>{r.source}</Pill> <strong>{String(r.type).replaceAll('_', ' ')}</strong> {r.text}</summary>
                <dl className="tq-kv tq-small">
                  <dt>Time</dt><dd>{when(r.at)}</dd>
                  {r.device_id && <><dt>Device</dt><dd>{r.device_id}</dd></>}{r.transport && <><dt>Transport</dt><dd>{r.transport}</dd></>}{r.component && <><dt>Component</dt><dd>{r.component}</dd></>}
                  {r.error && <><dt>Error</dt><dd>{r.error}</dd></>}{r.recovery && <><dt>Recovery</dt><dd>{r.recovery}</dd></>}{r.detail && <><dt>Detail</dt><dd>{r.detail}</dd></>}
                </dl>
              </details>
            </li>))}
        </ol>)}
    </Disclosure>);
}

/** The events the page itself received from the device WebSocket in this session (repeats merged into one row with a count). */
function LiveEvents({ events }) {
  return (
    <Disclosure summary="Live device events" meta="this browser session; repeats are merged" testid="hw-live-events">
      {!events?.length ? <Empty>No events yet.</Empty> : (
        <ul className="tq-feed">{events.slice(0, 12).map((e) => (
          <li key={e.k}><Pill tone={/error|disconnected|fault|timed|unknown|rejected/.test(e.name) ? 'crit' : 'info'}>{title(e.name)}{e.total > 1 ? ` ×${e.total}` : ''}</Pill>
            <span className="tq-muted hw-wrap">{clock(e.ts)} · {auditText(e.data)}</span></li>))}</ul>)}
    </Disclosure>);
}

/** Event details as words: lists joined, nested records unfolded, nothing cut off mid-value. */
const KEY_LABEL = { frm: 'From' };
const valueText = (v) => (Array.isArray(v) ? (v.length ? v.map(valueText).join(', ') : 'none')
  : v && typeof v === 'object' ? Object.entries(v).map(([k, x]) => `${KEY_LABEL[k] || plainLabel(k)}: ${valueText(x)}`).join('; ') || 'none' : String(v ?? 'none'));
const auditText = (x) => (x && typeof x === 'object'
  ? Object.entries(x).map(([k, v]) => `${KEY_LABEL[k] || plainLabel(k)}: ${valueText(v)}`).join(' · ') : String(x ?? ''));

/** What this sign-in may do to the hardware. The backend enforces it; this only tells the person. */
function SessionAccess({ user, role }) {
  const operator = role === 'operator' || role === 'admin';
  return (
    <Disclosure summary="Your access in this session" meta={role} testid="hw-session">
      <dl className="tq-kv">
        <dt>Signed in as</dt><dd>{user?.user || '—'} ({role})</dd>
        <dt>Hardware Manager</dt><dd>{role === 'admin' ? 'connect, switch networks, verify, calibrate, restore, recover' : operator ? 'read everything; capture and preview calibration' : 'read-only'}</dd>
        <dt>Physical motor</dt><dd>{role === 'admin' ? 'START and speed requests (still checked by the backend and the firmware) and STOP' : 'STOP only'}</dd>
        <dt>Token storage</dt><dd>this browser tab only</dd>
      </dl>
    </Disclosure>);
}

export function DiagnosticsTab({ stream, role, user, auditRows, auditError }) {
  const admin = role === 'admin';
  return (
    <div className="hw-page hw-diag" data-testid="hw-diagnostics">
      <div className="hw-two">
        <HardwareCheck />
        <Recovery role={role} stream={stream} />
      </div>
      <div className="hw-details" aria-label="Detailed measurements and logs">
        <CommsHealth />
        <LiveEvents events={stream.events} />
        <Logs role={role} />
        <SessionAccess user={user} role={role} />
        {!admin && <p className="tq-small tq-muted" data-testid="audit-admin-only">The audit history is visible to admins only.</p>}
        {admin && (
          <Disclosure summary="Audit history (append-only)" meta={auditRows?.length ? `${auditRows.length} entries` : 'none yet'} testid="audit-trail-disclosure">
            <ErrorBox error={auditError} />
            <DataTable testid="audit-trail" caption="Audit history" rows={(auditRows || []).slice(-30).reverse()} rowKey={(r) => r.n} empty="No audit events yet." stack
              columns={[{ key: 'n', label: '#', align: 'num' }, { key: 'kind', label: 'Event', render: (r) => plainLabel(r.kind) }, { key: 'actor', label: 'By' },
                { key: 'detail', label: 'Detail', render: (r) => <span className="tq-muted hw-wrap">{auditText(r.detail)}</span> }]} />
          </Disclosure>)}
      </div>
    </div>);
}
