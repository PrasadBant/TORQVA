import { ago, originOf } from '../telemetry/devicePresentation.js';
import React from 'react';
import { Card, Pill, CardLink } from '../components/components.jsx';

function ConnPill({ snap }) {
  const c = snap?.connection || 'DISCONNECTED';
  const tone = c === 'CONNECTED' ? 'ok' : c === 'STALE' || c === 'CONNECTING' ? 'warn' : c === 'ERROR' ? 'crit' : 'off';
  return <Pill tone={tone}>{c}</Pill>;
}

// The board's own measurements of its Wi-Fi link (net_info + link_diag frames). Only device-reported values; nothing here is estimated.
export function LinkDiag({ n }) {
  const l = n.link || {};
  const hist = Object.entries(l.send_histogram || {});
  return (
    <dl className="tq-kv" data-testid="wifi-link-diag">
      <dt>Signal (RSSI)</dt><dd className="tq-num">{n.rssi} dBm{n.ip ? ` · IP ${n.ip}` : ''}</dd>
      <dt>Last firmware reset</dt><dd>{n.reset_reason || '—'}</dd>
      <dt>Last link end (board)</dt><dd>{n.link_close_cause || '—'}{l.last_close_code ? ` · close code ${l.last_close_code}` : ''}{n.last_link_s != null ? ` · lasted ${n.last_link_s} s` : ''}</dd>
      <dt>Links since boot</dt><dd className="tq-num">{n.links_since_boot ?? '—'}</dd>
      <dt>Wi-Fi disconnects</dt><dd>{l.wifi_disconnects ?? '—'}{l.wifi_disconnect_reason ? ` · last: ${l.wifi_disconnect_reason}` : ''}</dd>
      {l.link_phase && <><dt>Board link task</dt><dd>{l.link_phase} for {l.link_phase_s} s</dd></>}
      {l.tcp_stalls != null && <><dt>TCP stalls waited out</dt><dd className="tq-num">{l.tcp_stalls} · longest {l.longest_stall_ms} ms</dd></>}
      <dt>Wi-Fi power save</dt><dd>{l.power_save || '—'} · TCP no-delay {l.tcp_nodelay_sockets ? 'on' : 'off'}</dd>
      <dt>Send time (this link)</dt><dd className="tq-num">avg {l.avg_send_ms ?? '—'} ms · max {n.max_send_ms ?? '—'} ms · {l.frames_sent ?? 0} messages</dd>
      {hist.length > 0 && <><dt>Send time histogram</dt><dd className="tq-num">{hist.map(([k, v]) => `${k}: ${v}`).join(' · ')}</dd></>}
      <dt>Dropped (telemetry / priority / inbound)</dt><dd className="tq-num">{l.telemetry_dropped ?? 0} / {l.priority_dropped ?? 0} / {l.rx_dropped ?? 0}</dd>
      <dt>Queue peaks (priority / telemetry)</dt><dd className="tq-num">{l.prio_queue_peak ?? '—'} / 16 · {l.tele_queue_peak ?? '—'} / 24</dd>
      <dt>Heap (free / minimum)</dt><dd className="tq-num">{n.heap ?? '—'} / {l.min_free_heap ?? '—'} B</dd>
      <dt>Stack left (link / OLED task)</dt><dd className="tq-num">{l.link_task_stack_free ?? '—'} / {l.oled_task_stack_free ?? '—'} B</dd>
    </dl>);
}

export function DeviceCard({ stream, go }) {
  const { snap } = stream;
  const o = originOf(snap);
  return (
    <Card title="Device (USB)" id="c-devcard" right={<Pill tone={o.tone}>{o.label}</Pill>}>
      <dl className="tq-kv">
        <dt>USB connection</dt><dd><ConnPill snap={snap} /></dd>
        <dt>Last telemetry</dt><dd className="tq-num">{snap?.handshake ? (snap.telemetry_fresh ? `live · ${ago(snap.last_rx_unix)}` : `STALE · ${ago(snap.last_rx_unix)}`) : 'none (no device)'}</dd>
        <dt>Device state</dt><dd>{snap?.safety_state || '—'}</dd>
      </dl>
      <CardLink onClick={() => go('connection')}>Open the connection section</CardLink>
    </Card>
  );
}
