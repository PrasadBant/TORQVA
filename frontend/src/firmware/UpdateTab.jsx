// Update Firmware: choose a signed application image, see what the backend checked, press Flash Firmware. OTA or USB is picked by the backend from what the board
// can do now (the operator may choose). Verification, transfer, restart and validation are the backend's job (see JobPanel); this page never advances a stage.
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { FileUp, Rocket, Upload } from 'lucide-react';
import { api } from '../shared/api.js';
import { AlertPanel, Card, CheckList, Disclosure, Empty, Pill } from '../components/components.jsx';
import { FwError } from './FwError.jsx';
import { FirmwareRuntimeDiagnostics } from '../device/wirelessWorkspace.jsx';
import { usePoll } from '../hardware/hwUtil.js';
import { JobPanel } from './JobPanel.jsx';
import { kb, short } from './fwUtil.js';

const CHECKS = [['image', 'Image validity'], ['chip', 'ESP32-S3 compatibility'], ['partition', 'Partition capacity'], ['integrity', 'SHA-256 integrity'], ['signature', 'Signature']];
const STATE = { VERIFIED: 'ok', FAILED: 'fail', PENDING: 'pending', UNAVAILABLE: 'unknown' };
const METHOD_LABEL = { auto: 'Automatic', ota: 'Wi-Fi OTA', usb: 'USB' };

export function checkRows(rel, device) {
  const rows = CHECKS.map(([k, label]) => {
    const c = rel?.checks?.[k];
    return { key: k, label, state: !rel ? 'pending' : STATE[c?.status] || 'unknown', status: !rel ? 'choose a file' : c?.status === 'VERIFIED' ? 'verified' : (c?.status || 'unavailable').toLowerCase(), detail: c?.status === 'FAILED' ? c.detail : undefined };
  });
  const dev = device || {};
  rows.push({ key: 'board', label: 'Board and firmware profile', state: !rel ? 'pending' : !dev.ota ? 'unknown' : rel.profile === (dev.profile || '') ? 'ok' : 'fail', status: !rel ? 'choose a file' : !dev.ota ? 'board not reporting' : rel.profile === (dev.profile || '') ? 'matches the board' : 'does not match the board' });
  rows.push({ key: 'auth', label: 'Device identity and session', state: dev.connected && dev.session_active ? 'ok' : dev.connected ? 'fail' : 'unknown', status: dev.connected ? (dev.session_active ? `${dev.device_id}, authenticated` : 'not authenticated') : 'no device connected' });
  rows.push({ key: 'motor', label: 'Motor stopped', state: dev.drive === 'IDLE' ? 'ok' : dev.connected ? 'fail' : 'unknown', status: dev.drive === 'IDLE' ? 'drive idle' : dev.connected ? (dev.drive ? `drive ${String(dev.drive).toLowerCase()}` : 'drive state unknown') : 'no device connected' });
  return rows;
}

export function UpdateTab({ status, admin, jobId, setJobId, reloadStatus }) {
  const [file, setFile] = useState(null);
  const [sigFile, setSigFile] = useState(null);
  const [sigText, setSigText] = useState('');
  const [rel, setRel] = useState(null);
  const [upErr, setUpErr] = useState(null);
  const [upBusy, setUpBusy] = useState(false);
  const [upPct, setUpPct] = useState(null);
  const [method, setMethod] = useState('auto');
  const [startErr, setStartErr] = useState(null);
  const [starting, setStarting] = useState(false);
  const input = useRef(null);
  const releases = usePoll(() => api.fwReleases(), 0, [jobId], (d) => !!d && Array.isArray(d.releases));
  const device = status?.device || {};
  const active = (status?.active || []).length > 0;

  const store = useCallback(async (f, sf, st) => {
    if (!f) return;
    setUpBusy(true); setUpErr(null); setUpPct(0); setRel(null);
    try {
      const fields = {};
      if (sf) fields.signature_file = sf; else if (st.trim()) fields.signature = st.trim();
      const rec = await api.fwUpload(f, fields, (a, b) => setUpPct(Math.round((100 * a) / b)));
      setRel(rec); releases.reload();
    } catch (e) { setUpErr(e); } finally { setUpBusy(false); setUpPct(null); }
  }, []);   // eslint-disable-line react-hooks/exhaustive-deps

  const pick = (f) => { setFile(f); setStartErr(null); store(f, sigFile, sigText); };
  const chooseStored = async (id) => {
    setFile(null); setUpErr(null);
    if (!id) { setRel(null); return; }
    try { setRel(await api.fwRelease(id)); } catch (e) { setUpErr(e); }
  };
  // Eligibility for the chosen release is re-read whenever the device or the library changes, so the page never offers a method the board cannot do now.
  useEffect(() => {
    if (!rel?.id) return undefined;
    let live = true;
    api.fwRelease(rel.id).then((r) => { if (live) setRel((cur) => (cur && cur.id === r.id ? { ...cur, ...r } : cur)); }).catch(() => {});
    return () => { live = false; };
  }, [rel?.id, device.device_id, device.connected, device.drive, device.session_active, (status?.methods || {}).recommended, jobId]);   // eslint-disable-line react-hooks/exhaustive-deps

  const methods = rel?.methods || status?.methods;
  const rec = rel ? methods?.recommended : null;
  const chosen = method === 'auto' ? rec : (methods?.[method]?.available ? method : null);
  const reasons = !rel ? ['choose a firmware file'] : !admin ? ['updating firmware needs the admin role']
    : active ? ['another firmware operation is running'] : !rel.deployable ? ['the image did not pass every validation check'] : !chosen ? [...((method === 'usb' ? methods?.usb?.why : method === 'ota' ? methods?.ota?.why : [...(methods?.ota?.why || []), ...(methods?.usb?.why || [])]) || ['no way to reach the board now'])] : [];
  const go = async () => {
    setStarting(true); setStartErr(null);
    try { const j = await api.fwFlash({ release_id: rel.id, method, device_id: device.device_id || '' }); setJobId(j.id); reloadStatus(); } catch (e) { setStartErr(e); } finally { setStarting(false); }
  };
  const stored = (releases.data?.releases || []).filter((r) => r.deployable);
  return (
    <div className="fw-update" data-testid="fw-update">
      {jobId && (
        <Card title="Progress" id="fw-progress" testid="fw-progress-card">
          <JobPanel jobId={jobId} admin={admin} onDone={reloadStatus} onClose={() => setJobId(null)} />
        </Card>)}
    <div className="fw-grid">
      <div className="fw-col">
        <Card title="Firmware file" icon={FileUp} id="fw-file" sub="A compiled, signed ESP32-S3 application image (.bin). It is checked here; nothing is sent to the board yet.">
          <div className="fw-pick">
            <input ref={input} type="file" accept=".bin" className="fw-hide" onChange={(e) => { pick(e.target.files?.[0] || null); e.target.value = ''; }} data-testid="fw-file-input" aria-label="Firmware file (.bin)" />
            <button type="button" className="tq-btn" disabled={!admin || upBusy} onClick={() => input.current?.click()} data-testid="fw-choose"><Upload size={14} aria-hidden="true" />{file ? 'Choose another file' : 'Select firmware file'}</button>
            <span className="fw-fname" data-testid="fw-fname">{file ? `${file.name} · ${kb(file.size)}` : rel ? `${rel.name || rel.version} (stored release)` : 'no file selected'}</span>
            {upBusy && <span className="tq-small tq-muted" role="status">{upPct != null ? `Uploading ${upPct}%` : 'Checking…'}</span>}
          </div>
          {stored.length > 0 && (
            <label className="fw-field">Or a stored release
              <select value={file ? '' : rel?.id || ''} onChange={(e) => chooseStored(e.target.value)} disabled={!admin} data-testid="fw-stored" aria-label="Stored release">
                <option value="">Select…</option>
                {stored.map((r) => <option key={r.id} value={r.id}>{r.version} · {r.source === 'built' ? 'built here' : 'uploaded'} · {short(r.sha256, 10)}</option>)}
              </select>
            </label>)}
          <Disclosure summary="Signature (only when it is not bundled with the build)" testid="fw-sig">
            <label className="fw-field">Signature file<input type="file" onChange={(e) => { const f = e.target.files?.[0] || null; setSigFile(f); if (file) store(file, f, sigText); }} aria-label="Signature file" /></label>
            <label className="fw-field">…or paste it<input type="text" value={sigText} onChange={(e) => setSigText(e.target.value)} onBlur={() => file && sigText && store(file, sigFile, sigText)} placeholder="base64 signature" aria-label="Signature text" spellCheck={false} /></label>
          </Disclosure>
          <FwError error={upErr} />
          {rel && <p className="tq-small tq-muted" data-testid="fw-rel">Version <strong>{rel.version}</strong> · {kb(rel.size)} · SHA-256 {short(rel.sha256, 16)}{rel.already_exists ? ' · already in the library' : ''}</p>}
        </Card>

        <Card title="Automatic checks" id="fw-checks" sub="Repeated by the backend when the update starts, and again by the board itself" testid="fw-checklist">
          <CheckList label="Update checks" items={checkRows(rel, device)} dense />
        </Card>
      </div>

      <div className="fw-col">
        <Card title="Flash Firmware" icon={Rocket} id="fw-flash" testid="fw-flash-card"
          right={chosen ? <Pill tone="ok">{METHOD_LABEL[chosen]}</Pill> : <Pill tone="off">no route</Pill>}>
          <fieldset className="fw-method" disabled={!admin}>
            <legend>Method</legend>
            {['auto', 'ota', 'usb'].map((m) => {
              const av = m === 'auto' ? !!rec : methods?.[m]?.available;
              return (
                <label key={m} className={`fw-radio ${method === m ? 'is-on' : ''}`}>
                  <input type="radio" name="fw-method" value={m} checked={method === m} onChange={() => setMethod(m)} data-testid={`fw-method-${m}`} />
                  <span><strong>{METHOD_LABEL[m]}</strong>
                    <small>{m === 'auto' ? (rec ? `will use ${METHOD_LABEL[rec]}` : 'no method is available now') : av ? 'available' : (methods?.[m]?.why || ['unavailable'])[0]}</small></span>
                </label>);
            })}
          </fieldset>
          <p className="tq-small tq-muted">Wi-Fi OTA installs into the inactive slot and keeps the running image for the bootloader's rollback. USB writes the application slot only; settings in flash (NVS) are never erased.</p>
          <button type="button" className="tq-btn tq-primary fw-big" disabled={!!reasons.length || starting} onClick={go} data-testid="fw-flash-btn">
            <Rocket size={15} aria-hidden="true" />{starting ? 'Starting…' : 'Flash Firmware'}
          </button>
          {reasons.length > 0 && <ul className="fw-why" aria-label="Why Flash Firmware is not available" data-testid="fw-why">{reasons.slice(0, 4).map((r) => <li key={r}>{r}</li>)}</ul>}
          <FwError error={startErr} />
          <p className="tq-small tq-muted">{status?.motor_operation}</p>
        </Card>

        {!jobId && <p className="tq-small tq-muted" data-testid="fw-idle">No firmware operation is running. The stages of the next one appear above this form, as the backend and the board report them.</p>}
        {device.connected && <Disclosure summary="Device runtime" testid="fw-runtime"><FirmwareRuntimeDiagnostics device={device} /></Disclosure>}
      </div>
    </div>
    </div>);
}

