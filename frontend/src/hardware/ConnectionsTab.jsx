// Connections: who the device is, how it is reached, and the two ways to reach it. The backend owns the one transport; this page only asks it.
import React, { useState } from 'react';
import { Usb, Wifi, RefreshCw, Unplug, Plug, Trash2, Save, ShieldCheck, Radio } from 'lucide-react';
import { api } from '../shared/api.js';
import { Card, Empty, ErrorBox, Pill, Disclosure, ConfirmButton } from '../components/components.jsx';
import { originOf, transportOf, clock } from '../telemetry/devicePresentation.js';
import { LinkDiag } from '../device/device.jsx';
import { WifiProvisioningCard } from '../device/wifiProvisioning.jsx';
import { WirelessControlCard } from '../device/wirelessWorkspace.jsx';
import { SHAPE, usePoll, useInventory, when } from './hwUtil.js';

/** One fact with a glyph and a word: state is never colour alone. */
function Chip({ tone = 'off', glyph, children, testid }) {
  return <span className={`hw-chip hw-${tone}`} data-testid={testid}><i aria-hidden="true">{glyph}</i>{children}</span>;
}
const yes = (v) => (v ? ['ok', '✓'] : ['off', '–']);

/** Identity, board, firmware, availability, active transport and mode, in one strip. */
function ConnPill({ snap }) {
  const c = snap?.connection || 'DISCONNECTED';
  return <Pill tone={c === 'CONNECTED' ? 'ok' : c === 'STALE' || c === 'CONNECTING' ? 'warn' : c === 'ERROR' ? 'crit' : 'off'}>{c}</Pill>;
}

export function SummaryStrip({ snap, inventory, simMode, reading = false }) {
  // Until the first status read has ended nothing is known: "No device" and "none" would be claims.
  if (!snap && reading) {
    return (
      <div className="hw-strip" data-testid="hw-summary-loading" role="group" aria-label="Device summary" aria-busy="true">
        {['Device', 'Board', 'Firmware', 'Connection', 'Availability', 'Active transport', 'Mode'].map((k) => <div key={k}><span className="hw-k">{k}</span><span className="tq-muted">Reading…</span></div>)}
      </div>);
  }
  const o = originOf(snap);
  const rdy = snap?.readiness;
  const handshake = !!snap?.handshake;
  const via = transportOf(snap);
  const availability = !handshake ? ['off', 'Not connected'] : !snap.telemetry_fresh ? ['warn', 'Telemetry stale'] : rdy && !rdy.ready ? ['warn', 'Telemetry only: commands not routed yet'] : ['ok', 'Available'];
  const board = inventory?.board?.module || 'ESP32-S3 N16R8';
  // With no handshake the label follows the application mode: Physical mode without a device is "no device", never "simulation".
  const modeLabel = handshake ? o.label : simMode ? 'SIMULATION' : 'NO DEVICE HANDSHAKE';
  const modeTone = handshake ? o.tone : simMode ? 'info' : 'off';
  return (
    <div className="hw-strip" data-testid="hw-summary" role="group" aria-label="Device summary">
      <div><span className="hw-k">Device</span><strong data-testid="hw-device-id">{handshake ? (snap.device_id || 'unnamed') : 'No device'}</strong><span className="tq-small tq-muted" data-testid="state-label">{snap?.state_label || 'DISCONNECTED'}</span></div>
      <div><span className="hw-k">Board</span><strong>{board}</strong></div>
      <div><span className="hw-k">Firmware</span><strong>{handshake && snap.firmware ? snap.firmware : '—'}</strong></div>
      <div><span className="hw-k">Connection</span><ConnPill snap={snap} /></div>
      <div><span className="hw-k">Availability</span><Chip tone={availability[0]} glyph={availability[0] === 'ok' ? '✓' : availability[0] === 'warn' ? '!' : '–'} testid="hw-availability">{availability[1]}</Chip></div>
      <div><span className="hw-k">Active transport</span><strong data-testid="hw-transport">{via || 'none'}</strong></div>
      <div><span className="hw-k">Mode</span><Pill tone={modeTone}>{modeLabel}</Pill></div>
    </div>);
}

/* ------------------------------------------------------------------ USB */
function UsbWorkspace({ snap, admin, stream, ports }) {
  const [form, setForm] = useState({ port: '', baud: 115200, expected: '' });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const list = ports.data?.ports || [];
  const kind = snap?.transport?.kind || (snap?.port ? 'usb' : null);       // a snapshot without a transport record is a serial link when it names a port
  const usbOpen = kind === 'usb' && snap?.connection && snap.connection !== 'DISCONNECTED' && snap.connection !== 'ERROR';
  const connecting = snap?.connection === 'CONNECTING';
  const candidates = list.filter((p) => p.likely_esp32);
  const port = form.port || (candidates.length === 1 ? candidates[0].device : '');
  const act = (fn) => async () => { setBusy(true); setErr(null); try { await fn(); } catch (e) { setErr(e); } finally { setBusy(false); stream.refresh(); ports.reload(); } };
  const standby = snap?.readiness?.wifi_standby;
  return (
    <Card title="USB connection" icon={Usb} id="hw-usb" testid="hw-usb"
      right={<Chip tone={usbOpen ? (snap.handshake ? 'ok' : 'warn') : 'off'} glyph={usbOpen ? (snap.handshake ? '✓' : '…') : '–'}>{usbOpen ? (snap.handshake ? 'Active' : connecting ? 'Opening' : 'Open, no handshake') : 'Not connected'}{usbOpen && snap?.port ? ` · ${snap.port}` : ''}</Chip>}>
      {!admin ? <Empty>Connecting a device requires the admin role.</Empty> : (
        <form className="tq-form" onSubmit={(e) => { e.preventDefault(); act(() => api.deviceConnect({ port, baud: Number(form.baud) || 115200, expected_device_id: form.expected || null }))(); }}>
          <label>Serial port
            <span className="hw-inline">
              <select value={port} onChange={(e) => setForm({ ...form, port: e.target.value })} disabled={usbOpen || busy} data-testid="hw-port" aria-label="Serial port">
                <option value="">{list.length ? 'Select a port…' : 'No serial ports found'}</option>
                {list.map((p) => <option key={p.device} value={p.device}>{p.device} — {p.description}{p.likely_esp32 ? ' · likely ESP32' : ''}{p.in_use ? ' · in use' : ''}</option>)}
              </select>
              <button type="button" className="tq-btn tq-small" onClick={() => ports.reload()} aria-label="Refresh serial ports" data-testid="hw-port-refresh"><RefreshCw size={13} aria-hidden="true" /></button>
            </span>
          </label>
          <div className="tq-row">
            <button type="submit" className="tq-btn tq-primary" disabled={busy || usbOpen || !port} data-testid="hw-usb-connect"><Plug size={14} aria-hidden="true" /> Connect</button>
            <button type="button" className="tq-btn" disabled={busy || !usbOpen} onClick={act(() => api.deviceDisconnect())} data-testid="hw-usb-disconnect"><Unplug size={14} aria-hidden="true" /> Disconnect</button>
          </div>
          <Disclosure summary="Advanced serial configuration" testid="hw-usb-advanced">
            <label>Baud rate
              <input type="number" value={form.baud} onChange={(e) => setForm({ ...form, baud: e.target.value })} disabled={usbOpen} aria-describedby="hw-baud-note" />
            </label>
            <p className="tq-small tq-muted" id="hw-baud-note">The board's USB port ignores the baud rate, so there is nothing to detect or tune; this value is only used if a different bridge chip is fitted.</p>
            <label>Expected device id (a different board is refused)
              <input type="text" value={form.expected} onChange={(e) => setForm({ ...form, expected: e.target.value })} disabled={usbOpen} maxLength={32} />
            </label>
          </Disclosure>
        </form>)}
      <ErrorBox error={err || ports.error} />
      <Disclosure summary="Connection checks" meta={usbOpen && snap.handshake ? 'handshake' : 'not proven'} testid="hw-usb-checks">
      <div className="hw-chips"  aria-label="USB status" data-testid="hw-usb-status">
        <Chip tone={list.length ? (candidates.length ? 'ok' : 'info') : 'off'} glyph={candidates.length ? '✓' : list.length ? '○' : '–'}>{!list.length ? 'No serial port' : candidates.length ? `${candidates.length} likely ESP32 port${candidates.length > 1 ? 's' : ''}` : `${list.length} serial port${list.length > 1 ? 's' : ''}, none recognised as ESP32`}</Chip>
        <Chip {...{ tone: yes(usbOpen && snap.handshake)[0], glyph: yes(usbOpen && snap.handshake)[1] }}>USB communication {usbOpen && snap.handshake ? 'proven (handshake)' : 'not proven'}</Chip>
        <Chip {...{ tone: yes(usbOpen && snap?.session?.active)[0], glyph: yes(usbOpen && snap?.session?.active)[1] }}>Authenticated {usbOpen && snap?.session?.active ? 'yes' : 'no'}</Chip>
        <Chip {...{ tone: yes(usbOpen && snap?.telemetry_fresh)[0], glyph: yes(usbOpen && snap?.telemetry_fresh)[1] }}>Fresh telemetry {usbOpen && snap?.telemetry_fresh ? 'yes' : 'no'}</Chip>
      </div>
      <p className="tq-small tq-muted" data-testid="hw-usb-note">
        A port that opens is not proof of a TORQVA board: the device is shown only after it sends a valid TORQVA status frame
        {snap?.identity === 'verified' ? ' and proves its per-device key' : ''}. Disconnect releases the port and keeps automatic USB reconnection paused until you connect again.
        {!usbOpen && standby ? ` Wi-Fi standby: ${standby.ready ? 'ready, so the Wi-Fi link takes over' : standby.reason || standby.state}.` : ''}
      </p>
      </Disclosure>
    </Card>);
}

/* ------------------------------------------------------------------ Wi-Fi */
/** The one visible control of the Wi-Fi link: end it, or allow the board to dial again. Everything about the link itself is under Advanced. */
function WifiActions({ snap, admin, stream }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const wl = snap?.wifi_link;
  const onWifi = snap?.transport?.kind === 'wifi';
  const held = wl?.held_by;
  const act = (fn) => async () => { setBusy(true); setErr(null); try { await fn(); } catch (e) { setErr(e); } finally { setBusy(false); stream.refresh(); } };
  if (!(admin && wl?.enabled)) return null;
  return (
    <div className="hw-wifi-actions">
      {held && <p className="tq-callout warn tq-small" role="status" data-testid="hw-wifi-held">The Wi-Fi link was ended by {held}. The board's redials are refused until you allow them again.</p>}
      <div className="tq-row">
          {!held
            ? <ConfirmButton className="tq-btn" onConfirm={act(() => api.wifiLinkHold())} disabled={busy || (!onWifi && !wl?.standby)} confirmLabel="End the Wi-Fi link?" testid="hw-wifi-hold"><Unplug size={14} aria-hidden="true" /> Disconnect Wi-Fi</ConfirmButton>
            : <button type="button" className="tq-btn tq-primary" disabled={busy} onClick={act(() => api.wifiLinkRelease())} data-testid="hw-wifi-release"><Radio size={14} aria-hidden="true" /> Allow Wi-Fi again</button>}
      </div>
      <ErrorBox error={err} />
    </div>);
}

function WifiStatus({ snap, admin, stream }) {
  const wl = snap?.wifi_link;
  const net = snap?.net_info;
  const onWifi = snap?.transport?.kind === 'wifi';
  const standby = snap?.readiness?.wifi_standby;
  const joined = net?.ssid && net.ssid !== '' ? net : null;
  const role = onWifi ? 'Active' : wl?.standby ? (standby?.ready ? 'Standby, ready' : 'Standby') : 'Not in use';
  return (
    <>
      <div className="hw-chips" aria-label="Wi-Fi status" data-testid="hw-wifi-status">
        <Chip tone={joined ? 'ok' : 'off'} glyph={joined ? '✓' : '–'}>{joined ? `Joined ${joined.ssid}${Number.isFinite(joined.rssi) ? ` · ${joined.rssi} dBm` : ''}` : 'Network join not reported'}</Chip>
        <Chip tone={onWifi && snap?.session?.active ? 'ok' : 'off'} glyph={onWifi && snap?.session?.active ? '✓' : '–'}>Authenticated wireless {onWifi && snap?.session?.active ? 'yes' : 'no'}</Chip>
        <Chip tone={onWifi ? 'ok' : wl?.standby ? 'info' : 'off'} glyph={onWifi ? '✓' : wl?.standby ? '◔' : '–'} testid="hw-wifi-role">{role}</Chip>
        <Chip tone={onWifi && snap?.telemetry_fresh ? 'ok' : 'off'} glyph={onWifi && snap?.telemetry_fresh ? '✓' : '–'}>Fresh telemetry {onWifi && snap?.telemetry_fresh ? 'yes' : 'no'}</Chip>
      </div>
      {onWifi && snap?.transport?.remote && <p className="tq-small tq-muted" data-testid="hw-wifi-from">Wi-Fi link from {snap.transport.remote}{snap?.session?.active ? '' : ' · the per-device key has not been proven yet'}</p>}
      {wl?.enabled && !onWifi && standby && (
        <p className="tq-small" data-testid="wifi-standby">Wi-Fi standby (ready to unplug USB?) <Pill tone={standby.ready ? 'ok' : standby.state === 'NONE' ? 'off' : 'warn'}>{standby.ready ? 'ready' : String(standby.state || '').toLowerCase()}</Pill> <span className="tq-muted">{standby.reason}</span></p>)}
      {!wl?.enabled && <p className="tq-callout tq-small" role="note">Wi-Fi device links are off in this backend (TORQVA_DEVICE_LINK is not set), so the board cannot reach it over Wi-Fi.</p>}
      {wl && (wl.enabled || wl.events?.length > 0) && (
        <Disclosure summary="Wi-Fi device link details" meta={wl.active ? 'active' : wl.standby ? 'standby' : 'idle'} testid="hw-wifi-details">
          <dl className="tq-kv">
            <dt>Active link</dt><dd>{wl.active ? `from ${wl.remote}, since ${clock(wl.since)}${wl.silent_s != null ? ` · last data ${wl.silent_s} s ago` : ''}` : 'none'}</dd>
            <dt>Standby link</dt><dd data-testid="wifi-standby-link">{wl.standby ? `from ${wl.standby.remote}, since ${clock(wl.standby.since)} · claims ${wl.standby.claimed_device_id || '—'} · ${wl.standby.authenticated ? `key proven (${wl.standby.verified_device_id})` : 'key not proven yet'} · ${wl.standby.messages ?? 0} messages · last ${wl.standby.silent_s ?? '—'} s ago` : 'none'}</dd>
            <dt>Connection attempts</dt><dd className="tq-num">{wl.attempts}</dd>
            <dt>Promotions (USB → Wi-Fi)</dt><dd className="tq-num">{wl.promotions ?? 0}</dd>
          </dl>
          {snap?.net_info?.link && <LinkDiag n={snap.net_info} />}
          {wl.events?.length > 0 && <ol className="tq-mon-events">{wl.events.slice().reverse().map((e, i) => <li key={i}>{clock(e.at)} · {e.kind}{e.remote ? ` · ${e.remote}` : ''}{e.reason ? ` · ${e.reason}` : ''}</li>)}</ol>}
        </Disclosure>)}
    </>);
}

function SavedNetworks({ snap, admin, stream }) {
  const nets = usePoll(() => (admin ? api.netList() : Promise.resolve({ networks: [] })), 8000, [admin], SHAPE.networks);
  const [form, setForm] = useState({ ssid: '', password: '' });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [msg, setMsg] = useState(null);
  const [laptop, setLaptop] = useState(null);
  const list = nets.data?.networks || [];
  const onWifi = snap?.transport?.kind === 'wifi';
  const act = (fn, ok) => async () => { setBusy(true); setErr(null); setMsg(null); try { await fn(); if (ok) setMsg(ok); } catch (e) { setErr(e); } finally { setBusy(false); nets.reload(); stream.refresh(); } };
  const save = (e) => { e.preventDefault(); const f = form; setForm({ ssid: '', password: '' }); return act(() => api.netSave(f.ssid.trim(), f.password), `Saved ${f.ssid.trim()} on this computer.`)(); };
  const check = async (ssid) => { setErr(null); try { setLaptop(await api.netLaptop(ssid)); } catch (e) { setErr(e); } };
  if (!admin) return null;
  return (
    <Card title="Saved networks" icon={ShieldCheck} id="hw-saved" testid="hw-saved-networks" sub="Encrypted on this computer; passwords are never shown">
      {!list.length ? <Empty>No saved networks yet. Add one below; it can be saved while it is out of range.</Empty> : (
        <ul className="hw-netlist" aria-label="Saved networks">
          {list.map((n) => (
            <li key={n.id} className={n.active ? 'is-active' : ''} data-testid="hw-net">
              <span className="hw-netname"><strong>{n.ssid}</strong>{n.active && <Chip tone="ok" glyph="✓">Active</Chip>}{nets.data?.previous_working === n.ssid && !n.active && <Chip tone="info" glyph="↺">Last working</Chip>}{!n.has_password && <Chip tone="warn" glyph="!">No password stored</Chip>}</span>
              <span className="tq-small tq-muted">{n.last_result ? `Last switch: ${n.last_result.state.toLowerCase().replaceAll('_', ' ')}${n.last_result.at ? ` · ${when(n.last_result.at)}` : ''}` : 'Never used from here'}</span>
              <span className="hw-netact">
                <button type="button" className="tq-btn tq-small tq-primary" disabled={busy || n.active || !n.has_password || !onWifi} onClick={act(() => api.netConnect(n.id), `Switching to ${n.ssid}; watch the progress above.`)}
                  title={!onWifi ? 'A staged network change needs the board connected over Wi-Fi; otherwise use the USB setup above' : n.active ? 'Already the active network' : 'Connect and switch: this computer follows the board and returns if it fails (the working network is kept until this one is verified)'} data-testid="hw-net-connect">Connect &amp; switch</button>
                <button type="button" className="tq-btn tq-small" onClick={() => check(n.ssid)} data-testid="hw-net-check">Check</button>
                <button type="button" className="tq-btn tq-small" disabled={busy} onClick={act(() => api.netRemove(n.id), `Removed ${n.ssid}.`)} aria-label={`Remove ${n.ssid}`} data-testid="hw-net-remove"><Trash2 size={13} aria-hidden="true" /></button>
              </span>
            </li>))}
        </ul>)}
      <Disclosure summary="Add or update a network" testid="hw-net-add">
      <form className="tq-form hw-netform" onSubmit={save} autoComplete="off">
        <label>Network name (SSID)<input type="text" value={form.ssid} maxLength={32} onChange={(e) => setForm({ ...form, ssid: e.target.value })} data-testid="hw-net-ssid" /></label>
        <label>Password (8–63 characters; leave empty to keep the stored one)<input type="password" value={form.password} maxLength={63} autoComplete="new-password" onChange={(e) => setForm({ ...form, password: e.target.value })} data-testid="hw-net-password" /></label>
        <button type="submit" className="tq-btn" disabled={busy || !form.ssid.trim() || (form.password !== '' && form.password.length < 8)} data-testid="hw-net-save"><Save size={14} aria-hidden="true" /> Save network</button>
      </form>
      </Disclosure>
      {msg && <p className="tq-callout ok tq-small" role="status">{msg}</p>}
      <ErrorBox error={err || nets.error} />
      {laptop && (
        <div className="tq-callout tq-small" role="note" data-testid="hw-laptop-check">
          <strong>This computer (read-only check; nothing is changed)</strong>
          {laptop.ok === false
            ? <p className="tq-muted" data-testid="hw-laptop-problem">{laptop.message}</p>
            : <>
              <p data-testid="hw-laptop-plan">{laptop.reason}</p>
              {(laptop.notes || []).length > 0 && <ul className="tq-list">{laptop.notes.map((t) => <li key={t}>{t}</li>)}</ul>}
              {(laptop.adapters || []).length > 1 && <p className="tq-muted">Wi-Fi adapters here: {laptop.adapters.map((a) => `${a.name}${a.ssid ? ` (${a.ssid})` : ''}`).join(', ')}</p>}
            </>}
          <p className="tq-muted">When you press Connect &amp; switch, this computer joins the new network with you and returns to the current one if the change fails. Windows asks for nothing; the password stays on this computer only inside a short-lived file that is erased at once.</p>
        </div>)}
    </Card>);
}

export function ConnectionsTab({ stream, role, physicalMode, simMode }) {
  const { snap, ws } = stream;
  const admin = role === 'admin';
  const inventory = useInventory(stream).data;
  const ports = usePoll(() => (admin ? api.portsIdentified() : Promise.resolve({ ports: [] })), 8000, [admin], SHAPE.ports);
  const rdy = snap?.readiness;
  const connected = snap?.connection && snap.connection !== 'DISCONNECTED' && snap.connection !== 'ERROR';
  return (
    <div className="hw-page hw-connections" data-testid="hw-connections">
      <SummaryStrip snap={snap} inventory={inventory} simMode={simMode} reading={stream.answered === false} />
      {rdy && connected && (
        <p className={`tq-callout ${rdy.ready ? 'ok' : rdy.state === 'COMMUNICATION_FAILURE' ? 'crit' : 'warn'} tq-small`} role="status" data-testid="conn-readiness">
          <strong>{rdy.label}</strong>{rdy.ready ? ' — commands are routed over this link.' : ' — commands are not routed yet.'}{rdy.reasons?.length > 0 && <> {rdy.reasons.map((r) => `${r.charAt(0).toUpperCase()}${r.slice(1).replace(/\.?\s*$/, '.')}`).join(' ')}</>}
        </p>)}
      {snap?.error && (
        <div className="tq-callout crit" role="alert" data-testid="device-error">
          <strong>{snap.error.message}</strong> <span className="tq-chip">{snap.error.code}</span>
          <Disclosure summary="Technical detail and recovery steps" testid="device-error-detail">
            <p className="tq-muted">{snap.error.detail}</p>
            {Array.isArray(snap.error.recovery) && snap.error.recovery.length > 0 && <ol>{snap.error.recovery.map((r) => <li key={r}>{r}</li>)}</ol>}
          </Disclosure>
        </div>)}
      {snap?.connection === 'CONNECTING' && !snap?.error && <p className="tq-callout tq-small" data-testid="device-connecting">Port opened, waiting for the device handshake (a valid TORQVA status frame). Until then nothing is shown as a physical device.</p>}
      {snap && !snap.handshake && <p className="tq-small tq-muted" data-testid="hw-no-handshake">No device handshake. {simMode ? <>The application is in <strong>SIMULATION</strong>; physical</> : 'Physical'}-device telemetry is unavailable and physical motor controls are disabled.</p>}
      <div className="hw-two">
        <div className="hw-col">
          <UsbWorkspace snap={snap} admin={admin} stream={stream} ports={ports} />
        </div>
        <div className="hw-col">
          <WifiProvisioningCard admin={admin} snap={snap} onDone={stream.refresh} />
          <WifiActions snap={snap} admin={admin} stream={stream} />
          <SavedNetworks snap={snap} admin={admin} stream={stream} />
        </div>
      </div>
      <Disclosure summary="Advanced connection details" meta="addresses, link state, discovery" testid="hw-advanced">
        <div className="hw-adv">
          <p className="tq-small tq-muted" data-testid="hw-live-updates">Live updates to this page (browser WebSocket only; says nothing about USB): {ws === 'open' ? <Pill tone="ok">connected</Pill> : <Pill tone="warn">{ws === 'idle' ? 'off' : ws}</Pill>}</p>
          <Card title="Wi-Fi link" icon={Wifi} id="hw-wifi" testid="hw-wifi"><WifiStatus snap={snap} admin={admin} stream={stream} /></Card>
          <WirelessControlCard part="discovery" admin={admin} operator={role === 'operator' || admin} snap={snap} onRefreshed={stream.refresh} />
          <WirelessControlCard part="wifi" admin={admin} operator={role === 'operator' || admin} snap={snap} onRefreshed={stream.refresh} />
          <p className="tq-small tq-muted">Trust boundary: {snap?.usb_trust_boundary || 'USB serial is unauthenticated; it is treated as inside the host computer’s physical trust boundary.'}</p>
        </div>
      </Disclosure>
    </div>);
}
