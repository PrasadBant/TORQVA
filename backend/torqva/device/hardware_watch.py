"""Hardware watch: the memory behind the hardware registry.

``hardware_registry.evaluate_inventory`` is a pure function of one snapshot. This module adds what a single snapshot cannot know:

* the last good evidence per component, so a device that goes quiet leaves its parts STALE (last known, unverified) and never "removed";
* a debounced, bounded change history: a state must hold for ``DEBOUNCE_S`` before it is recorded, so a flickering link never writes a stream of events;
* the operator's physical-inspection attestations ("I looked at this wiring"). They are the ONLY way a component becomes ``physically_verified``, and they lapse
  when the firmware's pin table (its signature) changes;
* the pin signature and firmware version last seen, so a changed pin assignment or a firmware update is recorded with its evidence.

One state file, written atomically and only when something changed. No hardware access of any kind.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from torqva.intelligence.snapshots import load_json_store, write_json_atomic
from torqva.shared.loop_health import LoopHealth
from torqva.device import hardware_registry as hr

DEBOUNCE_S = 3.0                    # a new state must hold this long before it becomes an event
LAST_GOOD_WRITE_S = 30.0            # last-good timestamps are persisted at most this often
MAX_EVENTS = 500
GOOD = ("signal_valid", "responding", "detected")
BAD = ("unresponsive", "invalid_readings", "unidentified")
EVENT_TYPES = ("newly_detected", "communication_lost", "communication_restored", "invalid_readings", "unidentified_hardware", "sensor_replaced", "driver_unavailable",
               "configuration_changed", "pin_assignment_changed", "calibration_applicability_changed", "capability_changed_after_firmware_update",
               "device_offline", "device_online", "wiring_inspected", "wiring_attestation_lapsed")


def pin_signature(table: Optional[Dict[str, Any]] = None) -> str:
    t = table or hr.pin_table()
    flat = sorted(f"{r['component']}:{r['signal']}={r['gpio']}" for r in t["rows"])
    return hashlib.sha256("|".join(flat).encode()).hexdigest()[:16]


class HardwareWatch:
    def __init__(self, path: Optional[str] = None, *, clock: Callable[[], float] = time.time, publish: Optional[Callable[[str, Dict[str, Any]], None]] = None,
                 debounce_s: float = DEBOUNCE_S):
        self.path = Path(path) if path else None
        self._clock = clock
        self._publish = publish
        self.debounce_s = debounce_s
        self._lock = threading.RLock()
        self._memory: Dict[str, Dict[str, Any]] = {}          # component -> {last_good, state (stable), since}
        self._pending: Dict[str, Dict[str, Any]] = {}         # component -> {state, since}
        self._events: List[Dict[str, Any]] = []
        self._attest: Dict[str, Dict[str, Any]] = {}
        self._pin_sig: Optional[str] = None
        self._pins: Dict[str, Any] = {}
        self._fw: Optional[str] = None
        self._device_live: Optional[bool] = None
        self._device_pending: Optional[Dict[str, Any]] = None
        self._ds_warn: Optional[str] = None
        self._last_save = 0.0
        self._dirty = False
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.loop_health = LoopHealth("hardware watch")
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        if self.path:
            load_json_store(self.path, self._apply_stored, lists=("events",), maps=("memory", "attestations", "pins"))

    def _apply_stored(self, d: Dict[str, Any]) -> None:
        self._memory = {k: v for k, v in (d.get("memory") or {}).items() if isinstance(v, dict)}
        self._events = [e for e in (d.get("events") or []) if isinstance(e, dict)][-MAX_EVENTS:]
        self._attest = {k: v for k, v in (d.get("attestations") or {}).items() if isinstance(v, dict)}
        self._pin_sig = d.get("pin_signature")
        self._pins = d.get("pins") or {}
        self._fw = d.get("firmware")

    def _save(self, force: bool = False) -> None:
        if not self.path or not (self._dirty or force):
            return
        now = self._clock()
        if not force and now - self._last_save < 1.0:
            return
        doc = {"version": 1, "memory": self._memory, "events": self._events[-MAX_EVENTS:], "attestations": self._attest, "pin_signature": self._pin_sig, "pins": self._pins, "firmware": self._fw}
        self._last_save = now                                # also after a failure: the next change tries again, not every tick
        if write_json_atomic(self.path, doc, prefix="hardware_state.", indent=1):
            self._dirty = False

    # ------------------------------------------------------------------ events
    def record(self, etype: str, text: str, *, component: Optional[str] = None, device_id: Optional[str] = None, transport: Optional[str] = None,
               evidence: Optional[List[str]] = None, quiet: bool = False) -> Dict[str, Any]:
        ev = {"at": self._clock(), "type": etype, "component": component, "device_id": device_id, "transport": transport, "text": text, "evidence": list(evidence or [])[:6]}
        with self._lock:
            self._events.append(ev)
            del self._events[:-MAX_EVENTS]
            self._dirty = True
        if self._publish and not quiet:
            try:
                self._publish("hardware_change", {"type": etype, "component": component, "text": text})
            except Exception:
                pass
        return ev

    def firmware_installed(self, version: str, device_id: Optional[str], text: str, transport: Optional[str] = None) -> Dict[str, Any]:
        """The Firmware Manager verified an installation. Record it as the firmware-change event the registry already has (one event, not one from here and another from
        ``observe``), so every open page re-reads the inventory, capabilities, pins and calibration applicability through the ``hardware_change`` event."""
        previous = self._fw
        with self._lock:
            self._fw, self._dirty = version, True
        return self.record("capability_changed_after_firmware_update", text, component="esp32", device_id=device_id, transport=transport,
                           evidence=[f"previous {previous}" if previous else "previous version unknown", f"now {version}", "verified by the Firmware Manager after restart"])

    def events(self, limit: int = 200, component: Optional[str] = None, etype: Optional[str] = None, search: str = "") -> List[Dict[str, Any]]:
        q = search.strip().lower()
        with self._lock:
            out = [e for e in self._events if (not component or e.get("component") == component) and (not etype or e.get("type") == etype)
                   and (not q or q in json.dumps(e).lower())]
        return out[-limit:][::-1]

    # ------------------------------------------------------------------ attestations
    def attest(self, component: str, user: str, note: str, wiring_id: Optional[str]) -> Dict[str, Any]:
        if component not in {c["id"] for c in hr.CATALOG} or component == "esp32":
            raise ValueError("unknown component")
        rec = {"by": user, "at": self._clock(), "note": (note or "").strip()[:300], "wiring_id": wiring_id, "pin_signature": pin_signature()}
        with self._lock:
            self._attest[component] = rec
            self._dirty = True
        self.record("wiring_inspected", f"{component}: wiring physically inspected by {user}", component=component, evidence=[rec["note"] or "no note", f"pin signature {rec['pin_signature']}"])
        self._save(force=True)
        return rec

    def revoke_attestation(self, component: str, user: str) -> bool:
        with self._lock:
            had = self._attest.pop(component, None) is not None
            self._dirty = self._dirty or had
        if had:
            self.record("wiring_attestation_lapsed", f"{component}: inspection record withdrawn by {user}", component=component)
            self._save(force=True)
        return had

    def _valid_attestations(self) -> Dict[str, Dict[str, Any]]:
        sig = pin_signature()
        return {k: v for k, v in self._attest.items() if v.get("pin_signature") == sig}

    # ------------------------------------------------------------------ observation
    def _check_config(self, snap: Dict[str, Any], dev: Optional[str], transport: Optional[str]) -> None:
        table = hr.pin_table()
        if not table["source"]["available"]:
            return
        sig = pin_signature(table)
        pins = {f"{r['component']}:{r['signal']}": r["gpio"] for r in table["rows"]}
        if self._pin_sig is None:
            self._pin_sig, self._pins, self._dirty = sig, pins, True
        elif sig != self._pin_sig:
            for k in sorted(set(pins) | set(self._pins)):
                if pins.get(k) != self._pins.get(k):
                    self.record("pin_assignment_changed", f"{k}: GPIO {self._pins.get(k, '—')} -> {pins.get(k, '—')} in the firmware source", component=k.split(":")[0],
                                device_id=dev, evidence=[f"pin signature {self._pin_sig} -> {sig}"])
            lapsed = [c for c, a in self._attest.items() if a.get("pin_signature") != sig]
            for c in lapsed:
                self.record("wiring_attestation_lapsed", f"{c}: the pin table changed after the inspection, so it no longer applies", component=c, device_id=dev)
            self._pin_sig, self._pins, self._dirty = sig, pins, True
        fw = snap.get("firmware") if snap.get("handshake") else None
        if fw and fw != self._fw:
            if self._fw is not None:
                self.record("capability_changed_after_firmware_update", f"running firmware changed {self._fw} -> {fw}; hardware capabilities and calibration applicability must be re-checked",
                            device_id=dev, transport=transport, evidence=[f"previous {self._fw}", f"now {fw}"])
            self._fw, self._dirty = fw, True

    def observe(self, snap: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
        """Evaluate one snapshot, update memory, record debounced changes, return the inventory (with attestations applied)."""
        now = self._clock() if now is None else now
        with self._lock:
            inv = hr.evaluate_inventory(snap, now, self._memory, self._valid_attestations())
            dev = inv["device"]["device_id"] or (snap.get("device_id") if snap.get("handshake") else None)
            transport = inv["device"]["transport"]
            live = inv["device"]["live"]
            # device-level transitions (one event, not one per component)
            if self._device_live is None:
                self._device_live = live
            elif live != self._device_live:
                if self._device_pending is None or self._device_pending["live"] != live:
                    self._device_pending = {"live": live, "since": now}
                if now - self._device_pending["since"] >= self.debounce_s:
                    self._device_live = live
                    self._device_pending = None
                    if live:
                        self.record("device_online", "device is sending fresh telemetry; component evidence resumes", device_id=dev, transport=transport)
                    else:
                        self.record("device_offline", "device stopped sending fresh telemetry: its components are now STALE (last known, unverified), not removed", device_id=dev, transport=transport)
            else:
                self._device_pending = None
            self._check_config(snap, dev, transport)
            warn = snap.get("ds18b20_warning") if live else self._ds_warn
            if live and warn != self._ds_warn:
                if warn:
                    self.record("sensor_replaced", "DS18B20 reports a ROM id that is not the configured one: replaced, or an additional unknown sensor", component="ds18b20", device_id=dev,
                                transport=transport, evidence=[str(warn)])
                self._ds_warn = warn
            for it in inv["items"]:
                cid, state = it["id"], it["state"]
                m = self._memory.setdefault(cid, {})
                if live and state in GOOD:
                    if now - float(m.get("last_good") or 0) >= LAST_GOOD_WRITE_S:
                        m["last_good"] = now
                        self._dirty = True
                if not live or cid == "esp32" or it["output_only"]:
                    self._pending.pop(cid, None)
                    continue                                          # nothing is concluded about a component while the device itself is silent
                p = self._pending.get(cid)
                if m.get("state") == state:
                    self._pending.pop(cid, None)
                    continue
                if p is None or p["state"] != state:
                    self._pending[cid] = {"state": state, "since": now}
                    continue
                if now - p["since"] < self.debounce_s:
                    continue
                prev = m.get("state")
                m["state"], m["since"] = state, now
                self._pending.pop(cid, None)
                self._dirty = True
                ev = [f"state {prev or 'unknown'} -> {state}"] + it["evidence"][:2]
                if state in GOOD and prev is None and not m.get("ever_good"):
                    self.record("newly_detected", f"{it['name']} is {it['state_label'].lower()} for the first time on this record", component=cid, device_id=dev, transport=transport, evidence=ev)
                elif state in GOOD and prev in BAD + ("stale",):
                    self.record("communication_restored", f"{it['name']} is {it['state_label'].lower()} again", component=cid, device_id=dev, transport=transport, evidence=ev)
                elif state == "unresponsive":
                    self.record("communication_lost", f"{it['name']} stopped responding (firmware health state FAULT). The cause is not known: a wiring, power or sensor fault all look the same from here.",
                                component=cid, device_id=dev, transport=transport, evidence=ev)
                elif state == "invalid_readings":
                    self.record("invalid_readings", f"{it['name']} is reporting invalid readings", component=cid, device_id=dev, transport=transport, evidence=ev)
                elif state == "unidentified":
                    self.record("unidentified_hardware", f"{it['name']}: unidentified hardware — configuration or driver required", component=cid, device_id=dev, transport=transport, evidence=ev)
                if state in GOOD:
                    m["ever_good"] = True
            self._save()
        return inv

    def evaluate(self, snap: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
        """The inventory for a snapshot with the stored memory and attestations applied, WITHOUT recording events (reads are side-effect free)."""
        with self._lock:
            return hr.evaluate_inventory(snap, self._clock() if now is None else now, self._memory, self._valid_attestations())

    def memory(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._memory))

    def attestations(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return self._valid_attestations()

    # ------------------------------------------------------------------ background sampling
    def start(self, snapshot_fn: Callable[[], Dict[str, Any]], interval_s: float = 2.0) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            while not self._stop.wait(interval_s):
                try:
                    self.observe(snapshot_fn())
                    self.loop_health.ok()
                except Exception as e:                       # noqa: BLE001 - the loop survives; the failure is counted and shown
                    self.loop_health.failed("observe", e)
        self._thread = threading.Thread(target=loop, name="torqva-hardware-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._save(force=True)
