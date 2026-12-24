// Firmware Manager: three tabs and nothing else.
//   Update Firmware · Code Editor · History
// It shares the Hardware Manager's device link, authentication and operation lock (the backend owns all three); the Hardware Manager owns ports, networks and discovery.
// A firmware update never starts the motor. Every state, percentage and result on these pages is read from the backend (GET /firmware/status and the job records).
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Code2, History as HistoryIcon, Upload } from 'lucide-react';
import { api } from '../shared/api.js';
import { Empty, ErrorBox, PageHead, Pill, TabPanel, Tabs } from '../components/components.jsx';
import { HwBoundary } from '../hardware/HwBoundary.jsx';
import { usePoll } from '../hardware/hwUtil.js';
import { EditorTab } from './EditorTab.jsx';
import { HistoryTab } from './HistoryTab.jsx';
import { UpdateTab } from './UpdateTab.jsx';
import '../app/styles/hardware.css';
import '../app/styles/firmware.css';

const TABS = [{ key: 'update', label: 'Update Firmware', icon: Upload }, { key: 'editor', label: 'Code Editor', icon: Code2 }, { key: 'history', label: 'History', icon: HistoryIcon }];
const shapeOk = (d) => !!d && !!d.device && !!d.methods && !!d.infrastructure;

function Chip({ tone = 'off', glyph, children }) { return <span className={`hw-chip hw-${tone}`}><i aria-hidden="true">{glyph}</i>{children}</span>; }

/** Device, board, installed firmware, transport and availability: the same strip the Hardware Manager shows, from the backend's firmware status. */
export function DeviceStrip({ status, error }) {
  // Before the first answer nothing is known: no "No device", "none" or "unknown" is derived from an empty status.
  if (!status) {
    return (
      <div className="hw-strip" data-testid="fw-strip-loading" role="group" aria-label="Device summary" aria-busy={!error}>
        {['Device', 'Board', 'Installed firmware', 'Transport', 'Availability', 'Signing'].map((k) => (
          <div key={k}><span className="hw-k">{k}</span><span className="tq-muted">{error ? 'Could not be read' : 'Reading…'}</span></div>))}
      </div>);
  }
  const d = status.device || {};
  const hs = !!(d.connected && d.handshake);
  const kind = d.transport?.kind;
  const busy = (status?.active || []).length > 0;
  const m = status?.methods || {};
  const avail = !hs ? ['off', '–', 'No device connected'] : busy ? ['warn', '!', 'Busy: a firmware operation is running']
    : m.recommended ? ['ok', '✓', m.recommended === 'ota' ? 'Ready: Wi-Fi OTA' : 'Ready: USB'] : ['warn', '!', 'Connected, cannot be updated now'];
  const rel = status?.installed_release;
  return (
    <div className="hw-strip" data-testid="fw-strip" role="group" aria-label="Device summary">
      <div><span className="hw-k">Device</span><strong data-testid="fw-device-id">{hs ? d.device_id || 'unnamed' : 'No device'}</strong><span className="tq-small tq-muted">{d.connection || 'DISCONNECTED'}</span></div>
      <div><span className="hw-k">Board</span><strong>{hs ? d.chip || 'ESP32-S3' : 'ESP32-S3'}</strong><span className="tq-small tq-muted">{hs ? d.profile_label || '' : ''}</span></div>
      <div><span className="hw-k">Installed firmware</span><strong data-testid="fw-installed">{hs && d.firmware ? d.firmware : '—'}</strong><span className="tq-small tq-muted">{rel?.build_env || (hs && d.build?.src ? `src ${d.build.src.slice(0, 8)}` : '')}</span></div>
      <div><span className="hw-k">Transport</span><strong>{!hs ? 'none' : kind === 'wifi' ? 'Wi-Fi' : kind === 'usb' ? 'USB' : '—'}</strong><span className="tq-small tq-muted">{hs && kind === 'wifi' ? d.transport?.remote : hs && kind === 'usb' ? d.transport?.port || '' : ''}</span></div>
      <div><span className="hw-k">Availability</span><Chip tone={avail[0]} glyph={avail[1]}>{avail[2]}</Chip></div>
      <div><span className="hw-k">Signing</span><Chip tone={status?.signing?.ready ? 'ok' : 'warn'} glyph={status?.signing?.ready ? '✓' : '!'}>{status?.signing?.ready ? 'Ready' : (status?.signing?.state || 'unknown').replaceAll('_', ' ').toLowerCase()}</Chip></div>
    </div>);
}

export function FirmwareManager({ role, stream, dark = false }) {
  const [tab, setTab] = useState('update');
  const [seenEditor, setSeenEditor] = useState(false);          // the editor keeps its open files and cursor while another tab is shown
  useEffect(() => { if (tab === 'editor') setSeenEditor(true); }, [tab]);
  const [jobId, setJobId] = useState(null);
  const admin = role === 'admin';
  // The stream's events (hardware_change after an install, a link change) refresh the status at once; otherwise it is read every few seconds, faster while a job runs.
  const ev = (stream?.events || []).find((e) => e.name === 'hardware_change');
  const trigger = [ev?.k, ev?.total, stream?.snap?.connection, stream?.snap?.firmware, stream?.snap?.transport?.kind, stream?.snap?.device_id].join('|');
  const [fast, setFast] = useState(false);
  const status = usePoll(() => api.fwStatus(), fast ? 1500 : 5000, [trigger, fast], shapeOk);
  const s = status.data;
  const running = (s?.active || []).length > 0;
  useEffect(() => { setFast(running); }, [running]);
  // A job that is running when the page opens (a reload, a second tab, a restarted backend that re-attached) is adopted, not lost.
  useEffect(() => { if (!jobId && s?.active?.length) setJobId(s.active[0].id); }, [s?.active, jobId]);
  const reload = status.reload;
  const goUpdate = useCallback(() => setTab('update'), []);
  const common = useMemo(() => ({ status: s, admin, jobId, setJobId, reloadStatus: reload }), [s, admin, jobId, reload]);
  return (
    <div className="fw-page">
      <PageHead title="Firmware Manager" sub="Update, build and restore the firmware of the ESP32-S3 rig."
        right={<Pill tone="info">Physical device</Pill>} />
      {(tab !== 'editor' || !s) && <DeviceStrip status={s} error={status.error} />}      {/* the editor shows the same facts in its toolbar, so the source gets the screen */}
      {s?.storage_problem && <p className="tq-callout warn" role="alert">{s.storage_problem}</p>}
      <ErrorBox error={status.error} />
      <Tabs label="Firmware Manager sections" idBase="tq-fw" value={tab} onChange={setTab} tabs={TABS} />
      <TabPanel tab={tab} idBase="tq-fw">
        <HwBoundary resetKey={tab}>
          {!s ? (status.error
            ? <div className="tq-row" role="status"><span className="tq-muted">The firmware status could not be read; trying again every few seconds.</span><button type="button" className="tq-btn tq-small" onClick={reload}>Try again now</button></div>
            : <Empty loading>Reading the firmware status…</Empty>) : (
            <>
              {tab === 'update' && <UpdateTab {...common} />}
              {seenEditor && <div hidden={tab !== 'editor'}><EditorTab {...common} dark={dark} /></div>}
              {tab === 'history' && <HistoryTab admin={admin} setJobId={setJobId} goUpdate={goUpdate} status={s} tick={`${jobId}|${running}`} />}
            </>)}
        </HwBoundary>
      </TabPanel>
    </div>);
}

export const FirmwarePage = FirmwareManager;
