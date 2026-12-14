// Device-side workspace components: Automatic ESP32 Discovery, Manual IP Fallback, Wi-Fi Network Manager, Remote Restart, the Wireless Serial Monitor,
// the runtime diagnostics and the advisory Firmware Assistant. The Firmware Manager's editor, build and flash pages live in src/firmware/.
import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Code2, Terminal, Wifi, Radar, Download, Search,
  Pause, Trash2, Cpu, RotateCcw, Globe,
} from 'lucide-react';
import { api } from '../shared/api.js';
import { Card, Empty, ErrorBox, Pill, MetricList, fmt } from '../components/components.jsx';

export function FirmwareAssistantPanel({ context = '', defaultTask = 'code_review' }) {
  const [status, setStatus] = useState(null); const [task, setTask] = useState(defaultTask); const [evidence, setEvidence] = useState(context);
  const [consent, setConsent] = useState(false); const [result, setResult] = useState(null); const [err, setErr] = useState(null); const [busy, setBusy] = useState(false);
  useEffect(() => { api.fwAssistantStatus().then(setStatus).catch((e) => setErr(e)); }, []);
  useEffect(() => { if (context) setEvidence(context); }, [context]);
  const run = async () => { setBusy(true); setErr(null); setResult(null); try { setResult(await api.fwAssistantAnalyze({ task, context: evidence, consent_external: consent })); } catch (e) { setErr(e); } finally { setBusy(false); } };
  return <Card title="AI Firmware Assistant" icon={Code2} sub="Advisory analysis only; it cannot edit, deploy, sign or command a device" testid="fw-ai-assistant" right={<Pill tone={status?.available ? 'ok' : 'off'}>{status?.available ? `${status.provider} · ${status.model}` : 'Unavailable'}</Pill>}>
    {!status?.available ? <Empty>{status?.detail || 'Checking configured AI provider…'}</Empty> : <>
      <div className="tq-row" style={{ gap: '0.5rem', flexWrap: 'wrap' }}><select value={task} onChange={(e) => setTask(e.target.value)} aria-label="AI firmware task">
        <option value="explain">Explain source</option><option value="compile_error">Analyze compilation error</option><option value="code_review">Review code quality</option>
        <option value="crash_analysis">Analyze crash log</option><option value="memory">Memory optimization</option><option value="performance">Performance review</option>
        <option value="security">Security review</option><option value="safety">Safety review</option><option value="compatibility">Hardware compatibility</option><option value="troubleshoot">Guided troubleshooting</option>
      </select><label className="tq-check"><input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} /> I authorize transmitting the evidence below to the configured provider</label></div>
      <textarea rows={7} value={evidence} onChange={(e) => setEvidence(e.target.value)} placeholder="Selected source, compiler diagnostics or crash logs" aria-label="AI evidence" />
      <button type="button" className="tq-btn tq-primary" onClick={run} disabled={busy || !consent || !evidence.trim()}>{busy ? 'Analyzing…' : 'Analyze Evidence'}</button>
      {result && <div className="tq-callout info tq-mt"><p><strong>Advisory result — review required</strong></p><pre style={{ whiteSpace: 'pre-wrap', maxHeight: 420, overflow: 'auto' }}>{result.analysis}</pre><p className="tq-small">{result.notice}</p></div>}
      <ErrorBox error={err} />
    </>}
  </Card>;
}

/* ------------------------------------------------------------------ 2. Discovery, Manual IP, Wi-Fi Manager & Remote Restart */
/** `part`: 'all' (default), 'discovery' (live info, mDNS, manual IP, restart: Hardware Manager) or 'wifi' (legacy direct Wi-Fi form only, for boards that cannot stage; Firmware Manager). */
export function WirelessControlCard({ admin, operator, snap, onRefreshed, part = 'all' }) {
  const [discovered, setDiscovered] = useState([]);
  const [scanning, setScanning] = useState(false);
  const [manualIp, setManualIp] = useState('');
  const [manualPort, setManualPort] = useState('80');
  const [probeRes, setProbeRes] = useState(null);
  const [wifiForm, setWifiForm] = useState({ ssid: '', password: '', base_url: '' });
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const [err, setErr] = useState(null);

  const scan = async () => {
    setScanning(true);
    setErr(null);
    try {
      const r = await api.deviceDiscover();
      setDiscovered(r.devices || []);
    } catch (e) {
      setErr(e);
    } finally {
      setScanning(false);
    }
  };

  const probeIp = async (e) => {
    e.preventDefault();
    if (!manualIp.trim()) return;
    setBusy(true);
    setErr(null);
    try {
      const r = await api.deviceConnectIp({ host: manualIp.trim(), port: Number(manualPort) || 80 });
      setProbeRes(r);
    } catch (e2) {
      setErr(e2);
    } finally {
      setBusy(false);
    }
  };

  const updateWifi = async (e) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    setMsg(null);
    try {
      const r = await api.deviceWifiUpdate(wifiForm);
      setMsg(r.message || 'Wi-Fi configuration updated.');
      setWifiForm((p) => ({ ...p, password: '' }));
      if (onRefreshed) onRefreshed();
    } catch (e2) {
      setErr(e2);
    } finally {
      setBusy(false);
    }
  };

  const restartDevice = async () => {
    setBusy(true);
    setErr(null);
    setMsg(null);
    try {
      const r = await api.deviceRestart();
      setMsg(r.message || 'Restart command sent.');
      if (onRefreshed) onRefreshed();
    } catch (e2) {
      setErr(e2);
    } finally {
      setBusy(false);
    }
  };

  const net = snap?.net_info;
  const connected = snap?.connection === 'CONNECTED' || snap?.connection === 'STALE';
  const showDiscovery = part !== 'wifi';
  const showWifi = part !== 'discovery';
  // Firmware Manager already offers staged Wi-Fi changes: only a board that cannot stage needs the legacy form.
  if (part === 'wifi' && (!admin || snap?.wifi_state?.supported)) return null;

  return (
    <Card
      title={part === 'wifi' ? 'Direct Wi-Fi update (older firmware)' : part === 'discovery' ? 'Wireless Discovery & Live Link' : 'Wireless Discovery, Wi-Fi & Device Control'}
      id="dev-wireless-mgr"
      icon={Wifi}
      testid="wireless-control-card"
      sub={part === 'wifi' ? 'Only for boards whose firmware cannot stage a network change' : part === 'discovery' ? 'mDNS discovery (_torqva._tcp), manual IP probe fallback, live Wi-Fi diagnostics and safe remote restart' : 'mDNS discovery (_torqva._tcp), manual IP probe fallback, live Wi-Fi diagnostics, credentials, and safe remote restart'}
      right={
        admin && showDiscovery && (
          <button
            type="button"
            className="tq-btn tq-small"
            disabled={busy || !connected}
            onClick={restartDevice}
            data-testid="btn-remote-restart"
          >
            <RotateCcw size={13} aria-hidden="true" /> Remote Restart
          </button>
        )
      }
    >
      <div className={showDiscovery && showWifi ? 'tq-grid tq-grid-wide' : undefined}>
        {showDiscovery && <div className="tq-wl-split">
          <div>
          <h4 className="tq-mon-subhead">Live Wireless Info</h4>
          <MetricList label="Network telemetry" items={[
            { key: 'ip', label: 'Device IP', value: net?.ip || snap?.transport?.remote || null, missingText: 'UNAVAILABLE' },
            { key: 'ssid', label: 'Wi-Fi SSID', value: net?.ssid || null, missingText: 'UNAVAILABLE' },
            { key: 'rssi', label: 'Signal (RSSI)', value: net?.rssi != null ? `${net.rssi} dBm` : null, missingText: 'UNAVAILABLE' },
            { key: 'mac', label: 'MAC Address', value: net?.mac || null, missingText: 'UNAVAILABLE' },
            { key: 'heap', label: 'Free Heap', value: net?.heap != null ? `${Math.round(net.heap / 1024)} KB` : null, missingText: 'UNAVAILABLE' },
            { key: 'up', label: 'Uptime', value: net?.uptime_s != null ? `${net.uptime_s} s` : null, missingText: 'UNAVAILABLE' },
          ]} />
          </div>

          <div>
          <h4 className="tq-mon-subhead">Automatic ESP32 Discovery (mDNS)</h4>
          <div className="tq-row" style={{ gap: '0.5rem', marginBottom: '0.5rem' }}>
            <button type="button" className="tq-btn tq-small" onClick={scan} disabled={scanning} data-testid="btn-discover">
              <Radar size={13} aria-hidden="true" /> {scanning ? 'Scanning LAN…' : 'Scan Network (mDNS)'}
            </button>
          </div>
          {discovered.length === 0 ? (
            <p className="tq-small tq-muted">No LAN devices listed yet. Click Scan Network to query `_torqva._tcp.local`.</p>
          ) : (
            <ul className="tq-list tq-small" data-testid="discovered-list">
              {discovered.map((d, i) => (
                <li key={i}>
                  <strong>{d.device_id}</strong> · {d.ip || d.port} ({d.source})
                  {d.firmware ? ` · fw ${d.firmware}` : ''} {d.connected ? '· CONNECTED' : ''}
                </li>
              ))}
            </ul>
          )}

          <h4 className="tq-mon-subhead tq-mt">Manual IP Connection Fallback</h4>
          <form className="tq-row" onSubmit={probeIp} style={{ gap: '0.4rem', flexWrap: 'wrap' }}>
            <input type="text" value={manualIp} onChange={(e) => setManualIp(e.target.value)} placeholder="192.168.1.50" aria-label="ESP32 IP address" style={{ maxWidth: '150px' }} data-testid="manual-ip-input" />
            <input type="number" value={manualPort} onChange={(e) => setManualPort(e.target.value)} aria-label="Fallback port" style={{ maxWidth: '75px' }} />
            <button type="submit" className="tq-btn tq-small" disabled={busy || !operator || !manualIp.trim()} data-testid="btn-probe-ip">
              <Globe size={13} aria-hidden="true" /> Probe IP
            </button>
          </form>
          {probeRes && (
            <p className="tq-small tq-mt" data-testid="manual-ip-result">
              {probeRes.reachable ? `Reachable (${probeRes.ip}, ${probeRes.latency_ms} ms${probeRes.device_id ? `, id ${probeRes.device_id}` : ''})` : `Unreachable: ${probeRes.error || 'no response'}`}
            </p>
          )}
          </div>
        </div>}

        {showWifi && <div>
          {part === 'all' && <h4 className="tq-mon-subhead">Wi-Fi Network Manager (Authenticated NVS Update)</h4>}
          {!admin ? (
            <Empty>Admin access required to update device Wi-Fi settings.</Empty>
          ) : snap?.wifi_state?.supported ? (
            <p className="tq-callout info tq-small" role="note" data-testid="wifi-legacy-retired">
              This board supports staged network changes, which keep your working network until the new one is verified and restore it automatically if the new one fails.
              Use <strong>Configure Wi-Fi</strong> above (Change Network); the direct update is not offered for this board.
            </p>
          ) : (
            <form className="tq-form" onSubmit={updateWifi}>
              <p className="tq-callout warn tq-small" role="note" data-testid="wifi-legacy-warning">
                This firmware cannot stage a change. Saving replaces the working network immediately; if the new one fails the board stays offline until it is reconnected over USB.
              </p>
              <label>Wi-Fi SSID
                <input type="text" value={wifiForm.ssid} onChange={(e) => setWifiForm({ ...wifiForm, ssid: e.target.value })} placeholder="BenchWiFi" maxLength={32} required data-testid="wifi-ssid-input" />
              </label>
              <label>Wi-Fi Password
                <input type="password" value={wifiForm.password} onChange={(e) => setWifiForm({ ...wifiForm, password: e.target.value })} placeholder="WPA2 passphrase" maxLength={64} data-testid="wifi-pass-input" />
              </label>
              <label>Backend HTTPS Gateway URL (optional override)
                <input type="text" value={wifiForm.base_url} onChange={(e) => setWifiForm({ ...wifiForm, base_url: e.target.value })} placeholder="https://192.168.1.10:8443" maxLength={128} />
              </label>
              <button type="submit" className="tq-btn tq-primary tq-small" disabled={busy || !connected} data-testid="btn-wifi-save">
                Save Wi-Fi &amp; Reconnect
              </button>
            </form>
          )}
          {msg && <p className="tq-callout ok tq-mt tq-small">{msg}</p>}
          <ErrorBox error={err} />
        </div>}
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------------ 3. Wireless Serial Monitor */
export function WirelessSerialMonitor() {
  const [logs, setLogs] = useState([]);
  const [search, setSearch] = useState('');
  const [level, setLevel] = useState('');
  const [paused, setPaused] = useState(false);
  const [err, setErr] = useState(null);
  const boxRef = useRef(null);

  const loadLogs = useCallback(async () => {
    try {
      const r = await api.deviceLogs(300, search, level);
      if (r && Array.isArray(r.logs)) setLogs(r.logs);
      setErr(null);
    } catch {
      /* ignore background poll failure if disconnected/unmocked */
    }
  }, [search, level]);

  useEffect(() => {
    if (paused) return undefined;
    loadLogs();
    const iv = setInterval(loadLogs, 1500);
    return () => clearInterval(iv);
  }, [loadLogs, paused]);

  useEffect(() => {
    if (!paused && boxRef.current) boxRef.current.scrollTop = boxRef.current.scrollHeight;
  }, [logs.length, paused]);

  const download = async (format) => {
    try {
      const content = await api.deviceLogsDownload(format);
      const blob = new Blob([content], { type: format === 'jsonl' ? 'application/x-ndjson' : 'text/plain' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `torqva_serial_logs.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setErr(e);
    }
  };

  return (
    <Card
      title="Wireless & USB Serial Monitor"
      id="dev-serial-mon"
      icon={Terminal}
      testid="wireless-serial-monitor"
      sub="Real-time device telemetry, OTA & system logs over Wi-Fi WebSocket or USB"
      right={<Pill tone={paused ? 'warn' : 'ok'}>{paused ? 'Paused' : 'Streaming'}</Pill>}
    >
      <div className="tq-row" style={{ gap: '0.45rem', flexWrap: 'wrap', marginBottom: '0.5rem', alignItems: 'center' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.3rem', flex: 1, minWidth: '180px' }}>
          <Search size={14} aria-hidden="true" />
          <input type="text" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search logs…" aria-label="Search serial logs" style={{ flex: 1 }} data-testid="serial-log-search" />
        </div>
        <select value={level} onChange={(e) => setLevel(e.target.value)} aria-label="Filter log level" data-testid="serial-log-level">
          <option value="">All levels</option>
          <option value="INFO">INFO</option>
          <option value="WARN">WARN</option>
          <option value="ERROR">ERROR</option>
        </select>
        <button type="button" className="tq-btn tq-small" onClick={() => setPaused((p) => !p)} data-testid="btn-log-pause">
          <Pause size={13} aria-hidden="true" /> {paused ? 'Resume' : 'Pause'}
        </button>
        <button type="button" className="tq-btn tq-small" onClick={() => setLogs([])}>
          <Trash2 size={13} aria-hidden="true" /> Clear view
        </button>
        <button type="button" className="tq-btn tq-small" onClick={() => download('txt')} data-testid="btn-log-dl-txt">
          <Download size={13} aria-hidden="true" /> .TXT
        </button>
        <button type="button" className="tq-btn tq-small" onClick={() => download('jsonl')} data-testid="btn-log-dl-json">
          <Download size={13} aria-hidden="true" /> .JSONL
        </button>
      </div>
      <ErrorBox error={err} />
      <pre
        ref={boxRef}
        data-testid="serial-log-output"
        style={{
          margin: 0, height: '210px', overflowY: 'auto', padding: '0.65rem', borderRadius: '6px',
          background: '#070b14', color: '#cbd5e1', fontSize: '0.78rem', lineHeight: '1.4', whiteSpace: 'pre-wrap',
        }}
      >
        {logs.length === 0
          ? 'No device log lines recorded yet.'
          : logs.map((r, i) => `[${new Date(r.ts_unix * 1000).toLocaleTimeString()}] [${r.level}] (${r.transport}) ${r.msg}`).join('\n')}
      </pre>
    </Card>
  );
}

export function FirmwareRuntimeDiagnostics({ device }) {
  const net = device?.net_info || {}; const runtime = device?.runtime || {};
  return <Card title="Firmware Runtime Diagnostics" icon={Cpu} sub="Device-reported metrics only; unsupported values are never estimated" testid="fw-runtime-diagnostics">
    <MetricList label="Runtime resources" items={[
      { key: 'up', label: 'Device uptime', value: net.uptime_s != null ? `${net.uptime_s} s` : null, missingText: 'UNAVAILABLE — device did not report uptime' },
      { key: 'heap', label: 'Free heap', value: net.heap != null ? `${Math.round(net.heap / 1024)} KB` : null, missingText: 'UNAVAILABLE — device did not report free heap' },
      { key: 'minheap', label: 'Minimum free heap', value: runtime.min_heap_bytes != null ? `${Math.round(runtime.min_heap_bytes / 1024)} KB` : null, missingText: 'UNAVAILABLE — current firmware protocol does not report it' },
      { key: 'psram', label: 'PSRAM usage', value: runtime.psram_used_bytes != null ? `${Math.round(runtime.psram_used_bytes / 1024)} KB` : null, missingText: 'UNAVAILABLE — current firmware protocol does not report it' },
      { key: 'flash', label: 'Runtime flash usage', value: runtime.flash_used_bytes != null ? `${Math.round(runtime.flash_used_bytes / 1024)} KB` : null, missingText: 'UNAVAILABLE — use signed build metadata' },
      { key: 'cpu', label: 'CPU utilization', value: runtime.cpu_pct != null ? `${fmt(runtime.cpu_pct, 1)}%` : null, missingText: 'UNAVAILABLE — not measured by the device' },
      { key: 'reset', label: 'Last restart reason', value: device?.reset_reason || null, missingText: 'UNAVAILABLE — firmware does not report reset reason' },
      { key: 'loss', label: 'Packet loss', value: runtime.packet_loss_pct != null ? `${fmt(runtime.packet_loss_pct, 2)}%` : null, missingText: 'UNAVAILABLE — sequence loss is not currently aggregated' },
    ]} />
    <p className="tq-small tq-muted">Watchdog and crash evidence appears in the bounded log console when the firmware emits it. Absence of a log is not evidence that no reset occurred.</p>
  </Card>;
}
