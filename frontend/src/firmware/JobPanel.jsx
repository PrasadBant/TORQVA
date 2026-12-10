// One firmware job (update, build & flash, restore, build): the stage tracker, the board's real transfer percentage, the outcome, and the expandable detail.
// The job record is the backend's; this panel only reads it (GET /firmware/jobs/<id>, polled while the job runs).
import React, { useState } from 'react';
import { Download, XCircle } from 'lucide-react';
import { api } from '../shared/api.js';
import { AlertPanel, Disclosure, ErrorBox, MetricList, StepTracker } from '../components/components.jsx';
import { FwError } from './FwError.jsx';
import { saveText, usePoll } from '../hardware/hwUtil.js';
import { JOB_TITLE, dur, explainError, isTerminal, jobOutcome, jobSteps, when } from './fwUtil.js';

/** The drive state the board reported at verification, in words; never inferred when the board did not say. */
export const driveWords = (e) => (e?.drive_state ? `drive ${String(e.drive_state).toLowerCase()}` : e?.drive_idle === true ? 'drive idle' : e?.drive_idle === false ? 'drive NOT idle' : 'drive state not reported');
const lastStage = (job) => { const st = (job.stages || []).filter((x) => x.state === job.state); return st[st.length - 1] || (job.stages || [])[(job.stages || []).length - 1] || null; };

const CANCELLABLE = new Set(['QUEUED', 'SAVING', 'COMPILING', 'SIGNING']);
const shapeOk = (j) => !!j && typeof j.id === 'string' && typeof j.state === 'string';

export function JobPanel({ jobId, admin, onDone, onClose, onJob }) {
  const [err, setErr] = useState(null);
  const [fin, setFin] = useState(null);
  const poll = usePoll(() => api.fwJob(jobId), fin === jobId ? 0 : 1000, [jobId, fin], shapeOk);
  const job = poll.data && poll.data.id === jobId ? poll.data : null;
  const terminal = isTerminal(job);
  React.useEffect(() => { if (job) onJob?.(job); }, [job]);   // eslint-disable-line react-hooks/exhaustive-deps
  React.useEffect(() => { if (terminal && fin !== jobId) { setFin(jobId); onDone?.(job); } }, [terminal, jobId]);   // eslint-disable-line react-hooks/exhaustive-deps
  if (!job) return poll.error ? <ErrorBox error={poll.error} /> : <p className="tq-muted" role="status">Reading the job…</p>;
  const out = jobOutcome(job);
  const steps = jobSteps(job);
  const cancel = async () => { setErr(null); try { await api.fwCancelJob(jobId); poll.reload(); } catch (e) { setErr(e); } };
  const log = async () => { try { saveText(`torqva-firmware-job-${job.id}.log`, await api.fwJobLog(job.id)); } catch (e) { setErr(e); } };
  const showPct = !terminal && job.progress != null && job.state === 'TRANSFERRING';
  return (
    <div className="fw-job" data-testid="fw-job" aria-live="polite">
      <div className="fw-job-head">
        <strong>{JOB_TITLE[job.kind] || 'Job'}{job.version ? ` ${job.version}` : ''}</strong>
        <span className="tq-small tq-muted">{job.method ? `${job.method === 'usb' ? 'USB' : 'Wi-Fi OTA'} · ` : ''}{job.device_id || ''}{job.env ? ` · ${job.env}` : ''}</span>
        <span className="fw-spacer" />
        {admin && !terminal && CANCELLABLE.has(job.state) && <button type="button" className="tq-btn tq-small" onClick={cancel} data-testid="fw-job-cancel"><XCircle size={13} aria-hidden="true" />Cancel</button>}
        {terminal && onClose && <button type="button" className="tq-btn tq-small" onClick={onClose}>Dismiss</button>}
      </div>
      <StepTracker steps={steps} label={`${JOB_TITLE[job.kind] || 'Job'} progress`} testid="fw-steps" />
      {showPct && (
        <div className="fw-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(job.progress)} aria-label="Transfer progress reported by the board" data-testid="fw-percent">
          <span style={{ width: `${Math.max(0, Math.min(100, job.progress))}%` }} /><em>{Math.round(job.progress)}%</em>
        </div>)}
      {!terminal && (
        <p className="fw-now" data-testid="fw-now"><strong>{String(job.state).replaceAll('_', ' ')}</strong>{lastStage(job)?.at ? <time className="tq-muted"> since {new Date(lastStage(job).at * 1000).toLocaleTimeString()}</time> : null}{job.detail ? `: ${job.detail}` : ''}</p>)}
      {out && <AlertPanel tone={out[0]} title={out[1]} testid="fw-outcome">{out[2]}{explainError(job.error) && <span className="fw-err-detail tq-small" data-testid="fw-outcome-why"><strong>{explainError(job.error).title}.</strong> {explainError(job.error).text}</span>}</AlertPanel>}
      {job.result?.reconciled && (
        <AlertPanel tone="info" title="Settled later from the board's own report" testid="fw-reconciled">
          This job had ended as {String(job.result.reconciled.from_state || 'unknown').replaceAll('_', ' ').toLowerCase()}. When the board reconnected it reported version {job.result.reconciled.evidence?.version || job.version || '?'} running and confirmed, so the record was corrected{job.result.reconciled.evidence?.at ? ` (${when(job.result.reconciled.evidence.at)})` : ''}.
        </AlertPanel>)}
      {job.kind !== 'build' && job.state === 'DONE' && job.result?.essential && (
        <p className="tq-small tq-muted" data-testid="fw-verified">Identity {job.result.identity?.source_matches === false ? 'mismatch' : 'verified'}; authenticated session; {driveWords(job.result.essential)}; live telemetry {job.result.essential.telemetry_fresh ? 'resumed' : 'not yet resumed'}.</p>)}
      <FwError error={err} />
      <Disclosure summary="Details" testid="fw-job-details">
        <MetricList label="Job details" items={[
          { key: 'id', label: 'Job', value: job.id }, { key: 'by', label: 'Requested by', value: job.requested_by },
          { key: 'start', label: 'Started', value: when(job.created_at) }, { key: 'end', label: 'Finished', value: job.finished_at ? when(job.finished_at) : null, missingText: 'running' },
          { key: 'dur', label: 'Duration', value: job.finished_at ? dur(job.duration_s) : null, missingText: 'running' },
          { key: 'from', label: 'Replaced', value: job.from_version || null, missingText: 'unknown' },
          { key: 'src', label: 'Source fingerprint', value: job.source_hash ? job.source_hash.slice(0, 16) : null, missingText: '—' },
        ]} />
        <ol className="fw-timeline" aria-label="Stage timeline">
          {(job.stages || []).map((s, i) => <li key={`${s.state}-${i}`}><time>{new Date(s.at * 1000).toLocaleTimeString()}</time> <strong>{s.state.replaceAll('_', ' ')}</strong> <span>{s.detail}</span></li>)}
        </ol>
        <button type="button" className="tq-btn tq-small" onClick={log}><Download size={13} aria-hidden="true" />Full log</button>
      </Disclosure>
    </div>);
}
