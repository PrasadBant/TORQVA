"""Simulated device: MotorSim behind the same JSON-line command/ack protocol the firmware speaks.

It re-implements the firmware's validation rules in Python for the end-to-end simulation. Conformance with
the real C++ `torqva_core` is NOT proven by this file (see docs/reports/TORQVA_PROGRESS.md: firmware-in-the-loop task).
All telemetry is SIMULATED.

In bus_voltage_mode="bench_12v" the device also speaks the firmware's open-loop commands (START duty, SET_PWM, SET_RAMP, SET_OPMODE) with the
same validation rules as firmware/lib/torqva_core/control/commands.cpp, and applies the link-layer faults of the sim's FaultSchedule
(telemetry_corruption, comm_latency, packet_loss, device_disconnect) to what advance() delivers and to acks. Link faults are deterministic
functions of virtual time (a Bresenham-style accumulator for loss rates), never of an RNG.
"""
from __future__ import annotations

import copy
import json
from typing import Any, Dict, List, Optional

from torqva.simulation.sim import MotorSim, SimPeripherals, Window


class SimDevice:
    def __init__(self, sim: MotorSim, key: str = "sim-key", control_enabled: bool = True,
                 max_rpm: float = 3000.0, vib_limit_commissioned: bool = True, heartbeat_timeout_s: float = 2.0,
                 volt_min_v: float = 9.0, volt_max_v: float = 25.5):
        self.sim = sim
        self.volt_min_v, self.volt_max_v = float(volt_min_v), float(volt_max_v)     # protective voltage window while driven (24 V research mode only)
        self.key = key
        self.control_enabled = control_enabled
        self.max_rpm = max_rpm
        self.vib_ok = vib_limit_commissioned
        self.hb_timeout = heartbeat_timeout_s
        self.windows: List[Window] = []
        self.out: List[str] = []
        self.estop = False
        self.estop_reason = ""
        self.last_seq = -1
        self._acks: Dict[int, dict] = {}
        self._last_hb: Optional[float] = None
        self._test: Optional[dict] = None
        self._test_cmd: Optional[int] = None
        # failure injection (communication faults / device misbehaviour)
        self.drop_incoming = False
        self.drop_acks = False
        self.reject_next: Optional[str] = None
        self.ignore_stop = False          # test hook ONLY: simulates a stuck driver, to exercise "motor still turning"
        self.stuck_sensor = False
        self._mode = "IDLE"               # IDLE | OPEN | CLOSED  (mirrors firmware DriveMode)
        self.peripherals = SimPeripherals()
        self._late: List[tuple] = []      # (due virtual time, Window) held back by a comm_latency fault
        self._loss_acc = 0.0              # packet_loss accumulator (windows)
        self._ack_loss_acc = 0.0          # packet_loss accumulator (acks and incoming commands)
        self._link: Dict[str, Any] = {"disconnect": False, "loss": 0.0, "latency": 0.0, "corrupt": False}
        self.lost_windows = 0
        self.late_windows = 0

    # ------------- protocol -------------
    def _link_drops(self) -> bool:
        """True when a link fault swallows the next frame in either direction (deterministic)."""
        lk = self._link
        if lk["disconnect"]:
            return True
        if lk["loss"] > 0.0:
            before = int(self._ack_loss_acc)
            self._ack_loss_acc += lk["loss"]
            return int(self._ack_loss_acc) > before
        return False

    def _ack(self, cid: int, status: str, reason: str) -> None:
        rec = {"t": "ack", "id": cid, "status": status, "reason": reason}
        self._acks[cid] = rec
        if not self.drop_acks and not self._link_drops():
            self.out.append(json.dumps(rec, separators=(",", ":")))

    def poll_lines(self) -> List[str]:
        o, self.out = self.out, []
        return o

    def send_line(self, line: str) -> None:
        if self.drop_incoming:
            return
        if self._link["disconnect"]:
            return
        m = json.loads(line)
        cid, typ = int(m["id"]), m["type"]
        if cid in self._acks:                          # idempotent replay
            if not self.drop_acks:
                self.out.append(json.dumps(self._acks[cid], separators=(",", ":")))
            return
        if typ == "STOP":
            if not self.ignore_stop:
                self.sim.stop()
                self._mode = "IDLE"
                self._abort_test("STOP_CMD")
            self._ack(cid, "ACCEPTED", "OK"); self._ack(cid, "COMPLETED", "STOPPED")
            return
        if m.get("k") != self.key:
            return self._ack(cid, "REJECTED", "UNAUTHORIZED")
        ttl, age = int(m.get("ttl", 0)), int(m.get("age", 0))
        if ttl <= 0 or ttl > 30000:
            return self._ack(cid, "REJECTED", "BAD_TTL")
        if age >= ttl:
            return self._ack(cid, "REJECTED", "EXPIRED")
        if int(m["seq"]) <= self.last_seq:
            return self._ack(cid, "REJECTED", "OUT_OF_SEQUENCE")
        if self.estop and typ not in ("HEARTBEAT", "RESET_ESTOP"):
            return self._ack(cid, "REJECTED", "PROTECTIVE_TRIP_LATCHED")
        if self.reject_next and typ != "HEARTBEAT":
            why, self.reject_next = self.reject_next, None
            return self._ack(cid, "REJECTED", why)
        bench = self.sim.bench
        if typ in ("SET_SPEED", "START", "RUN_TEST") + (("SET_PWM", "SET_RAMP") if bench else ()) and not self.control_enabled:
            return self._ack(cid, "REJECTED", "NOT_IN_HARDWARE_CONTROL")
        self.last_seq = int(m["seq"])
        p, p2, p3 = float(m.get("p", 0)), float(m.get("p2", 0)), float(m.get("p3", 0))

        if typ == "HEARTBEAT":
            self._last_hb = self.sim.t
            return self._ack(cid, "ACCEPTED", "OK")
        if typ == "SET_SPEED":
            if self.max_rpm <= 0:
                return self._ack(cid, "REJECTED", "NOT_COMMISSIONED")
            if not (0 <= p <= self.max_rpm):
                return self._ack(cid, "REJECTED", "RPM_OUT_OF_RANGE")
            if self._test:
                return self._ack(cid, "REJECTED", "TEST_ACTIVE")
            if p > 0:
                self.sim.set_setpoint(p); self._mode = "CLOSED"
            else:
                self.sim.stop(); self._mode = "IDLE"
            return self._ack(cid, "ACCEPTED", "OK")
        if typ == "START":
            if bench:
                # firmware validator: duty in (0, 100]; the REGULAR 70 % duty cap is applied by the drive controller, as in firmware
                if not (0 < p <= 100):
                    return self._ack(cid, "REJECTED", "DUTY_OUT_OF_RANGE")
                self.sim.set_duty(p); self._mode = "OPEN"
                return self._ack(cid, "ACCEPTED", "OK")
            if not (0 < p <= 70):
                return self._ack(cid, "REJECTED", "DUTY_OUT_OF_RANGE")
            self.sim.set_setpoint(p * self.sim.p.rpm_per_pct); self._mode = "OPEN"
            return self._ack(cid, "ACCEPTED", "OK")
        if bench and typ == "SET_PWM":
            if not (0 <= p <= 100):
                return self._ack(cid, "REJECTED", "DUTY_OUT_OF_RANGE")
            if self._test:
                return self._ack(cid, "REJECTED", "TEST_ACTIVE")
            if not (p == 0 and self._mode == "IDLE"):          # firmware: SET_PWM 0 while idle is a no-op
                self.sim.set_duty(p); self._mode = "OPEN"
            self._ack(cid, "ACCEPTED", "OK")
            return self._ack_update(cid, "COMPLETED", "SETPOINT_APPLIED")
        if bench and typ == "SET_RAMP":
            if not (0.001 <= p <= 3.0e38 and 0.001 <= p2 <= 3.0e38):      # the firmware validator's range (control/commands.cpp); refuses NaN and infinity
                return self._ack(cid, "REJECTED", "RAMP_OUT_OF_RANGE")
            self.sim.set_ramp(p, p2)
            self._ack(cid, "ACCEPTED", "OK")
            return self._ack_update(cid, "COMPLETED", "SETPOINT_APPLIED")
        if bench and typ == "SET_OPMODE":
            if not (p == 0.0 or p == 1.0):
                return self._ack(cid, "REJECTED", "BAD_MODE")
            self.sim.set_operating_mode("EXTENDED" if p == 1.0 else "REGULAR")
            # firmware Device::execute SET_OPMODE calls set_limits(), which calls DriveController::set_limits() -> ramp_.set_rate(limits.ramp_pct_per_s):
            # a SET_RAMP the operator sent is overwritten by the limits' ramp (firmware/lib/torqva_core/shared/device.cpp:520-521, control/control.cpp:46-50).
            self.sim.set_ramp(self.sim.p.ramp_pct_per_s, self.sim.p.ramp_down_pct_per_s)
            self._ack(cid, "ACCEPTED", "OK")
            return self._ack_update(cid, "COMPLETED", "OPMODE_APPLIED")
        if typ == "RUN_TEST":
            return self._start_test(cid, int(p), p2, p3)
        if typ == "ABORT_TEST":
            self._abort_test("COMMAND")
            return self._ack(cid, "ACCEPTED", "OK")
        if typ == "RESET_ESTOP":
            if not self.estop:
                return self._ack(cid, "REJECTED", "NOT_LATCHED")
            if not self._fault_clear():                    # mirrors firmware Device::protective_fault_clear: the cause must be gone first
                return self._ack(cid, "REJECTED", "FAULT_ACTIVE")
            self._ack(cid, "ACCEPTED", "OK")
            self._pending_reset = cid                      # completes on local button
            return
        self._ack(cid, "REJECTED", "UNKNOWN_TYPE")

    def _fault_clear(self) -> bool:
        """Is the condition behind the latched trip demonstrably gone? (firmware Device::protective_fault_clear). Clearing never restarts the motor."""
        w = self.windows[-1] if self.windows else None
        r = self.estop_reason
        if r == "HEARTBEAT_LOST":
            return self._last_hb is not None and self.sim.t - self._last_hb < self.hb_timeout
        if r == "TEMP_STOP":
            return w is not None and w.housing <= 60
        if r == "OVER_CURRENT_INSTANT":
            return w is not None and w.current <= 5.0
        if r == "VOLTAGE":
            return w is not None and (not w.driven or self.volt_min_v <= w.voltage <= self.volt_max_v)
        return True                                        # injected / reset-type trips: the explicit reset alone clears them

    def press_button(self) -> None:
        cid = getattr(self, "_pending_reset", None)
        if self.estop and cid is not None and self._fault_clear():
            self.estop = False
            self._pending_reset = None
            self._ack_update(cid, "COMPLETED", "RESET")

    def _ack_update(self, cid, status, reason):
        rec = {"t": "ack", "id": cid, "status": status, "reason": reason}
        self._acks[cid] = rec
        if not self.drop_acks and not self._link["disconnect"]:
            self.out.append(json.dumps(rec, separators=(",", ":")))

    # ------------- on-device test executor -------------
    def _start_test(self, cid: int, test: int, p2: float, p3: float) -> None:
        # Same check order as torqva_core: validator (known id, no active test), then TestExecutor::start.
        if test not in (1, 3, 4):
            return self._ack(cid, "REJECTED", "UNKNOWN_TEST")
        if self._test:
            return self._ack(cid, "REJECTED", "TEST_ACTIVE")
        sp = self.sim.setpoint
        if self._mode != "CLOSED" or sp <= 0:
            return self._ack(cid, "REJECTED", "NOT_RUNNING")
        if not self.vib_ok:
            return self._ack(cid, "REJECTED", "VIB_LIMIT_NOT_SET")
        if test == 1:
            if not (0.3 <= p2 <= 1.0):
                return self._ack(cid, "REJECTED", "FRACTION_OUT_OF_RANGE")
            if not (5000 <= p3 <= 60000):
                return self._ack(cid, "REJECTED", "HOLD_OUT_OF_RANGE")
            self._test = {"id": 1, "end": self.sim.t + p3 / 1000.0, "start_sp": sp}
            self.sim.set_setpoint(sp * p2)
        elif test == 3:
            if not (1000 <= p2 <= 600000):
                return self._ack(cid, "REJECTED", "DURATION_OUT_OF_RANGE")
            self._test = {"id": 3, "end": self.sim.t + p2 / 1000.0, "start_sp": sp}
        else:
            self._test = {"id": 4, "end": self.sim.t + 60.0, "start_sp": sp}
            self.sim.stop()
        self._test_cmd = cid
        self._ack(cid, "ACCEPTED", "OK")

    def _abort_test(self, why: str) -> None:
        if self._test and self._test_cmd is not None:
            self._ack_update(self._test_cmd, "ABORTED", why)
        self._test = None
        self._test_cmd = None

    def _finish_test_if_due(self) -> None:
        t = self._test
        if not t:
            return
        done = self.sim.t >= t["end"] or (t["id"] == 4 and self.sim.rpm <= 0.05 * t["start_sp"])
        if done:
            self._ack_update(self._test_cmd, "COMPLETED", "TEST_DONE")
            self._test = None
            self._test_cmd = None

    # ------------- time -------------
    def _check_safety(self, w: Window) -> None:
        if self.sim.bench:
            # bench_12v mirrors the deployed firmware, whose SafetyMonitor::update() evaluates NO threshold: `drive_allowed` is always true and trip() and latch_external()
            # do nothing (firmware/lib/torqva_core/safety/safety.cpp:31-33, 46-58, since commit d893acc "fully direct mode"; native tests pin it, e.g.
            # firmware/test/test_device/test_main.cpp test_direct_mode_stops_drive_on_heartbeat_loss_and_sensor_invalid). The motor stops on STOP only (or an injected
            # estop). The limits the firmware stores and reports (current, voltage window, temperature, heartbeat) are not compared against anything on the rig, so the
            # bench device does not compare them either. compat_24v keeps its own protections (frozen research mode).
            return
        reason = ""
        if w.housing > 60:
            reason = "TEMP_STOP"
        elif w.current > 5.0:
            reason = "OVER_CURRENT_INSTANT"
        elif w.driven and not (self.volt_min_v <= w.voltage <= self.volt_max_v):
            reason = "VOLTAGE"
        elif self.control_enabled and self._last_hb is not None and self.sim.t - self._last_hb >= self.hb_timeout:
            reason = "HEARTBEAT_LOST"
        if reason and not self.estop:
            self.estop, self.estop_reason = True, reason
            self.sim.stop()
            self._abort_test("SAFETY_TRIP")

    def inject_estop(self, reason: str = "EXTERNAL_ESTOP") -> None:
        self.estop, self.estop_reason = True, reason
        self.sim.stop()
        self._abort_test("SAFETY_TRIP")

    # ------------- isolated virtual peripherals (SIMULATED only) -------------
    def tap_rfid(self, tag_id: str = SimPeripherals.DEFAULT_TAG_ID, authorized: Optional[bool] = None) -> Dict[str, Any]:
        """Simulate an isolated RC522 RFID tap on the virtual device (never touches physical serial/hardware)."""
        ev = self.peripherals.tap_rfid(self.sim, tag_id=tag_id, authorized=authorized, estop=self.estop)
        if ev.get("action") == "START":
            self._mode = "CLOSED"
        elif ev.get("action") == "STOP":
            self._mode = "IDLE"
            self._abort_test("RFID_STOP")
        return ev

    def hardware_snapshot(self) -> Dict[str, Any]:
        """Return strictly SIMULATED peripheral snapshot (RC522, 5 LEDs, OLED, buzzer)."""
        last_w = self.windows[-1] if self.windows else None
        return self.peripherals.snapshot(self.sim, last_w, estop=self.estop, estop_reason=self.estop_reason)

    def _refresh_link(self) -> None:
        lk = {"disconnect": False, "loss": 0.0, "latency": 0.0, "corrupt": False}
        if self.sim.bench and len(self.sim.faults):
            for spec, lv in self.sim.faults.active(self.sim.t):
                if spec.kind == "device_disconnect":
                    lk["disconnect"] = True
                elif spec.kind == "packet_loss":
                    lk["loss"] = max(lk["loss"], min(1.0, float(spec.params.get("loss_rate", 0.5)) * lv / max(spec.severity, 1e-9)))
                elif spec.kind == "comm_latency":
                    lk["latency"] = max(lk["latency"], float(spec.params.get("latency_s", 2.0)))
                elif spec.kind == "telemetry_corruption":
                    lk["corrupt"] = True
        self._link = lk

    def advance(self, seconds: int = 1) -> List[Window]:
        """Run `seconds` windows; returns the windows DELIVERED to the host (link faults may drop, corrupt or delay them).

        The device's own history (`self.windows`) always holds every generated window. A downstream consumer must tolerate gaps and late
        windows: the Orchestrator ingests whatever is returned and uses sim time (not a window count) for its clock.
        """
        delivered = []
        for _ in range(int(seconds)):
            if self._last_hb is None:
                self._last_hb = self.sim.t
            self._refresh_link()
            w = self.sim.step(1.0)
            if self.stuck_sensor:
                w.valid = False
            self._check_safety(w)
            self._finish_test_if_due()
            self.windows.append(w)
            lk = self._link
            if lk["disconnect"]:
                self.lost_windows += 1
            elif lk["loss"] > 0.0 and self._lose_window(lk["loss"]):
                self.lost_windows += 1
            else:
                if lk["corrupt"]:
                    w = copy.copy(w)
                    w.valid = False                       # corrupted fields are rejected as invalid by the host
                if lk["latency"] > 0.0:
                    self._late.append((w.t + lk["latency"], w))
                    self.late_windows += 1
                else:
                    delivered.append(w)
            if self._late:
                due = [x for x in self._late if x[0] <= self.sim.t + 1e-9]
                if due:
                    self._late = [x for x in self._late if x[0] > self.sim.t + 1e-9]
                    delivered.extend(x[1] for x in due)
        return delivered

    def _lose_window(self, rate: float) -> bool:
        before = int(self._loss_acc)
        self._loss_acc += rate
        return int(self._loss_acc) > before
