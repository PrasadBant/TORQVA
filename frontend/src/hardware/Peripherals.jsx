// Peripheral Configuration: the RFID reader's cards, and what the firmware reports about the display, LEDs and buzzer. The firmware has no command to test the
// display, an LED or the buzzer without side effects, so no such button exists; a control is offered only where the device can honour it.
import React from 'react';
import { MonitorSmartphone, Lightbulb, Volume2 } from 'lucide-react';
import { api } from '../shared/api.js';
import { Card, Disclosure, Empty, ErrorBox, Pill } from '../components/components.jsx';
import { RfidManagerCard } from '../device/rfidManager.jsx';
import { SHAPE, usePoll } from './hwUtil.js';

export function Peripherals({ stream, role }) {
  const p = usePoll(() => api.hwPeripherals(), 5000, [], SHAPE.peripherals);
  const d = p.data;
  return (
    <div className="hw-page" data-testid="hw-peripherals">
      <RfidManagerCard snap={stream.snap} operator={role === 'operator' || role === 'admin'} />
      {!d ? (p.error ? <ErrorBox error={p.error} /> : <Empty loading>Reading peripherals…</Empty>) : (
        <div className="hw-two">
          <Card title="OLED display" icon={MonitorSmartphone} id="hw-oled" testid="hw-oled" sub={`${d.oled.model} · ${d.oled.resolution} · ${d.oled.interface}`} right={<Pill tone="info">{d.oled.state}</Pill>}>
            <p className="tq-small">{d.oled.detail}</p>
            <p className="tq-small tq-muted">{d.oled.test}</p>
            <p className="tq-small">Pins: {d.oled.pins.map((x) => `${x.signal} GPIO ${x.gpio}`).join(' · ')}</p>
          </Card>
          <Card title="Status LEDs and buzzer" icon={Lightbulb} id="hw-leds" testid="hw-leds" sub="What the firmware commands them to show">
            {d.leds.mirror ? (
              <ul className="hw-leds" aria-label="LED states">{d.leds.mirror.map((l) => <li key={l.name}><span className={`hw-led hw-led-${l.value}`} aria-hidden="true" /> {l.name}: <strong>{l.state}</strong></li>)}</ul>)
              : <p className="tq-small tq-muted">No LED state reported yet.</p>}
            <ul className="tq-list tq-small">{d.leds.meanings.map((m) => <li key={m.name}><strong>{m.name}:</strong> {m.text}</li>)}</ul>
            <p className="tq-small tq-muted">{d.leds.test}</p>
            <h4 className="tq-mon-subhead"><Volume2 size={14} aria-hidden="true" /> Buzzer</h4>
            <p className="tq-small" data-testid="hw-buzzer-meaning">{d.buzzer.meaning}</p>
            <p className="tq-small tq-muted">{d.buzzer.settings}</p>
            <p className="tq-small tq-muted">{d.buzzer.test}</p>
          </Card>
        </div>)}
      {d?.needs_firmware && <NeedsFirmware list={d.needs_firmware} />}
    </div>);
}

/** What an operator might expect to set here but the firmware cannot do yet. A list, never a control. */
export function NeedsFirmware({ list, testid = 'hw-needs-firmware' }) {
  return (
    <Disclosure summary="Not configurable yet: needs a firmware change" meta={`${list.length} items`} testid={testid}>
      <ul className="tq-list tq-small">{list.map((n) => <li key={n.area}><strong>{n.area}:</strong> {n.wanted}. <span className="tq-muted">Needs: {n.needs}.</span></li>)}</ul>
    </Disclosure>);
}
