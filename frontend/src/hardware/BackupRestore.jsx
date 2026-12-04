// Backup and restore of the host-side hardware configuration: wiring inspections and calibration. Never contains a password, key, token or RFID card; the
// operating limits are exported for reference and are never restored from a file, so a restore cannot loosen a protection.
import React, { useRef, useState } from 'react';
import { Download, Upload } from 'lucide-react';
import { api } from '../shared/api.js';
import { Disclosure, ErrorBox, Pill } from '../components/components.jsx';
import { saveText } from './hwUtil.js';

export function BackupRestore({ role }) {
  const [doc, setDoc] = useState(null);
  const [plan, setPlan] = useState(null);
  const [result, setResult] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const file = useRef(null);
  const admin = role === 'admin';
  const run = async (fn) => { setBusy(true); setErr(null); try { await fn(); } catch (e) { setErr(e); } finally { setBusy(false); } };
  const exportIt = () => run(async () => saveText('torqva_hardware_config.json', await api.hwBackup(), 'application/json'));
  const pick = (e) => run(async () => {
    const f = e.target.files?.[0];
    if (!f) return;
    if (f.size > 1_000_000) throw new Error('That file is too large to be a TORQVA configuration backup.');
    let parsed;
    try { parsed = JSON.parse(await f.text()); } catch { throw new Error('That file is not valid JSON.'); }
    setDoc(parsed); setResult(null);
    setPlan((await api.hwRestore(parsed, false)).plan);
  });
  const apply = () => run(async () => { const r = await api.hwRestore(doc, true); setPlan(r.plan); setResult(r); });
  const s = plan?.sections;
  const can = plan?.valid && (s?.calibration?.applicable || s?.wiring_inspections?.applicable);
  return (
    <Disclosure summary="Backup and restore" meta="calibration and wiring inspections · no secrets" testid="hw-backup">
      {!admin ? <p className="tq-small tq-muted">Backup and restore need the admin role.</p> : (<>
        <div className="tq-row">
          <button type="button" className="tq-btn" onClick={exportIt} disabled={busy} data-testid="hw-backup-export"><Download size={14} aria-hidden="true" /> Export configuration</button>
          <button type="button" className="tq-btn" onClick={() => file.current?.click()} disabled={busy} data-testid="hw-backup-import"><Upload size={14} aria-hidden="true" /> Check a backup file…</button>
          <input ref={file} type="file" accept="application/json,.json" hidden onChange={pick} aria-label="Backup file" data-testid="hw-backup-file" />
        </div>
        <p className="tq-small tq-muted">The export has a version, the device identity and a pin-table fingerprint. It leaves out Wi-Fi passwords, device keys, tokens and RFID card data. Operating limits are included for reference only.</p>
        {plan && (
          <div data-testid="hw-restore-plan">
            {!plan.valid ? <p className="tq-callout crit tq-small" role="alert">{plan.problems.join(' ')}</p> : (<>
              <p className="tq-small">This backup was made for device <strong>{doc?.device?.device_id || 'unknown'}</strong>. Same device: <Pill tone={plan.device_matches ? 'ok' : 'warn'}>{plan.device_matches ? 'yes' : 'no'}</Pill> · pin table unchanged: <Pill tone={plan.pin_table_matches ? 'ok' : 'warn'}>{plan.pin_table_matches ? 'yes' : 'no'}</Pill></p>
              <ul className="tq-list tq-small">
                <li>Calibration: {s.calibration.applicable_channels.length ? `will restore ${s.calibration.applicable_channels.join(', ')}` : 'nothing applies'}{s.calibration.skipped.map((k) => <div key={k.channel} className="tq-muted">skipped {k.channel}: {k.reason}</div>)}</li>
                <li>Wiring inspections: {s.wiring_inspections.applicable ? `${s.wiring_inspections.count} will be restored` : s.wiring_inspections.reason || 'none in this backup'}</li>
                <li>Saved network names: {s.saved_networks.reason}</li>
                <li>Operating limits: {s.operating_limits.reason}</li>
              </ul>
              <p className="tq-small tq-muted">{plan.warning}</p>
              <button type="button" className="tq-btn tq-primary" disabled={busy || !can} onClick={apply} data-testid="hw-restore-apply">Restore what applies</button>
            </>)}
          </div>)}
        {result?.applied && <p className="tq-callout ok tq-small" role="status">Restored: calibration {result.done.calibration.join(', ') || 'none'}; {result.done.wiring_inspections} wiring inspection(s).</p>}
        {result && !result.applied && result.message && <p className="tq-callout tq-small" role="status">{result.message}</p>}
        <ErrorBox error={err} />
      </>)}
    </Disclosure>);
}
