// History: one row per firmware release the backend knows, with what was recorded about it. Statuses are derived by the backend from the connected board's own report and
// the recorded jobs; nothing here is a sample. Restore says which kind it is: the bootloader's slot rollback, or reinstalling the stored image.
import React, { useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { api } from '../shared/api.js';
import { Card, ConfirmButton, Disclosure, Empty, MetricList, Pill } from '../components/components.jsx';
import { usePoll } from '../hardware/hwUtil.js';
import { FwError } from './FwError.jsx';
import { RESULT_LABEL, dur, kb, releaseStatus, short, when } from './fwUtil.js';

const shapeOk = (d) => !!d && Array.isArray(d.rows) && !!d.installed;

function Row({ r, admin, busy, onRestore, device }) {
  const [tone, label, why] = releaseStatus(r);
  const last = r.attempts[r.attempts.length - 1];
  const plan = r.restore;
  const canAct = admin && plan.available && !busy;
  const reinstall = plan.kind === 'reinstall';
  const verb = r.status === 'PREVIOUS' || r.status === 'ROLLED_BACK' || r.status === 'FAILED' ? (reinstall ? 'Reinstall' : 'Restore') : 'Install';
  return (
    <li className={`fw-hrow is-${tone}`} data-testid={`fw-row-${r.id}`}>
      <div className="fw-hmain">
        <div className="fw-hver"><strong>{r.version}</strong><Pill tone={tone} title={why || undefined}>{label}</Pill>{r.recovered && <Pill tone="info">Recovered</Pill>}</div>
        {why && <p className="tq-small fw-hwhy" data-testid={`fw-why-${r.id}`}>{why}</p>}
        <div className="fw-hmeta">
          <span title="Built or uploaded">{when(r.at)}</span>
          <span>{r.source === 'built' ? `Built here${r.build_env ? ` · ${r.build_env}` : ''}` : 'Uploaded'}</span>
          <span title="Source fingerprint (matches what the board reports)">{r.source_hash ? `src ${short(r.source_hash)}` : 'no source fingerprint'}</span>
          <span>{kb(r.size)}</span>
          <span>{last ? `${RESULT_LABEL[last.result] || last.result}${last.method ? ` · ${last.method === 'usb' ? 'USB' : 'Wi-Fi OTA'}` : ''}` : 'never deployed'}</span>
        </div>
        <Disclosure summary="Details" testid={`fw-details-${r.id}`}>
          <MetricList label={`Release ${r.version}`} items={[
            { key: 'sha', label: 'Image SHA-256', value: r.sha256 ? <code>{r.sha256}</code> : null }, { key: 'src', label: 'Source fingerprint', value: r.source_hash ? <code>{r.source_hash}</code> : null, missingText: 'not recorded (uploaded image)' },
            { key: 'rev', label: 'Source revision', value: r.workspace_revision != null ? `r${r.workspace_revision}${r.changed_files.length ? ` · ${r.changed_files.join(', ')}` : ''}` : null, missingText: 'not recorded' },
            { key: 'env', label: 'Environment', value: r.build_env || null, missingText: 'not recorded' }, { key: 'prof', label: 'Firmware profile', value: r.profile_label || null },
            { key: 'by', label: r.source === 'built' ? 'Built by' : 'Uploaded by', value: r.built_by || r.uploaded_by || null }, { key: 'bt', label: 'Build time', value: r.build_seconds != null ? dur(r.build_seconds) : null, missingText: 'not recorded' },
            { key: 'sig', label: 'Signature', value: String(r.signature || '').toLowerCase() }, { key: 'dep', label: 'Deployable', value: r.deployable ? 'yes, every check passed' : 'no: a validation check failed' },
          ]} />
          <h5 className="fw-h5">Attempts</h5>
          {r.attempts.length === 0 ? <p className="tq-small tq-muted">This image has never been sent to a board.</p> : (
            <table className="fw-att"><thead><tr><th>When</th><th>Method</th><th>Target</th><th>Result</th><th>Verification</th><th>Replaced</th></tr></thead>
              <tbody>{[...r.attempts].reverse().map((a) => (
                <tr key={a.id}><td>{when(a.at)}</td><td>{a.kind === 'restore' ? 'restore · ' : ''}{a.method ? (a.method === 'usb' ? 'USB' : 'Wi-Fi OTA') : '—'}</td><td>{a.device || '—'}</td>
                  <td>{RESULT_LABEL[a.result] || a.result}{a.reconciled ? <small className="fw-reason" data-testid={`fw-reconciled-${a.id}`}> settled later from the board's own report</small> : null}{a.reason ? <small className="fw-reason"> {a.reason}</small> : null}</td>
                  <td>{a.identity ? `identity ${a.identity.source_matches === false ? 'mismatch' : 'verified'}, authenticated` : a.result === 'INSTALLED_VERIFIED' ? 'confirmed by the board' : '—'}</td><td>{a.from_version || '—'}</td></tr>))}</tbody></table>)}
        </Disclosure>
      </div>
      <div className="fw-hact">
        {r.status !== 'INSTALLED' && (r.deployable) && (
          <>
            <ConfirmButton className="tq-btn tq-small" disabled={!canAct} onConfirm={() => onRestore(r)} icon={RotateCcw} confirmLabel={`Confirm ${verb.toLowerCase()} ${r.version}`} testid={`fw-restore-${r.id}`}>{verb}</ConfirmButton>
            <span className="tq-small tq-muted fw-kind" data-testid={`fw-kind-${r.id}`}>{plan.available ? plan.label : (plan.why || [])[0] || 'not available'}</span>
          </>)}
        {r.status === 'INSTALLED' && <span className="tq-small tq-muted">Running on {device?.device_id || 'the board'}</span>}
      </div>
    </li>);
}

export function HistoryTab({ admin, setJobId, goUpdate, status, tick }) {
  const hist = usePoll(() => api.fwHistory(), 5000, [tick], shapeOk);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const d = hist.data;
  const restore = async (r) => {
    setBusy(true); setErr(null);
    try { const j = await api.fwRestore({ release_id: r.id, device_id: d?.installed?.device_id || '' }); setJobId(j.id); goUpdate(); } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const inst = d?.installed;
  return (
    <div className="fw-hist" data-testid="fw-history">
      <Card title="Firmware history" id="fw-hist" sub="Every build and upload, and what happened when it was sent to a board"
        right={inst?.connected ? <Pill tone={inst.listed ? 'ok' : 'warn'}>{inst.listed ? `${inst.version} is in the library` : `${inst.version} is not in the library`}</Pill> : <Pill tone="off">no board connected</Pill>}>
        <FwError error={hist.error || err} />
        {!d ? <Empty loading>Reading the history…</Empty> : d.rows.length === 0 ? <Empty>No firmware has been built or uploaded yet. Build in the Code Editor or select a file in Update Firmware.</Empty> : (
          <ul className="fw-hlist" aria-label="Firmware releases">{d.rows.map((r) => <Row key={r.id} r={r} admin={admin} busy={busy || (status?.active || []).length > 0} onRestore={restore} device={status?.device} />)}</ul>)}
      </Card>
    </div>);
}
