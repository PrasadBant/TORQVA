"""JSON-lines protocol shared by USB and Wi-Fi."""

import json
import math
import re
from typing import Any, Dict, Optional

MAX_LINE = 512
WIRE_PROTOCOL = 1
OTA_STATES = {"IDLE", "REFUSED", "AUTHORIZED", "PREPARING", "WIFI", "MANIFEST", "DOWNLOADING", "VERIFYING", "READY", "REBOOTING", "SELF_TEST", "CONFIRMED", "ROLLBACK", "FAILED"}
Q_BITS = {"current": 1, "voltage": 2, "housing": 4, "rpm": 16, "vibration": 32}
UINT32 = 2 ** 32 - 1
# Largest ramp a device can report: the firmware accepts SET_RAMP up to 3.0e38 %/s (control/commands.cpp) and reports it as a 32-bit float. This is the range of a number on
# the wire, not an operating limit. A lower bound here would reject the whole frame, and with it the measured speed, current and voltage.
RAMP_REPORT_MAX = 3.4028235e38

def escape_sample(raw: bytes, limit: int = 120) -> str:
    """Printable, truncated rendering of a rejected line so an operator can recognise what the device is actually sending. Never parsed, never trusted."""
    return "".join(chr(b) if 32 <= b < 127 else "." for b in bytes(raw)[:limit]) + ("…" if len(raw) > limit else "")


class FrameError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


# --------------------------------------------------------------------------------------------------------------- parsing and validation
def _const(name):
    raise FrameError("NON_FINITE_NUMBER", name)


def _num(o: Dict[str, Any], k: str, lo: float, hi: float) -> float:
    v = o.get(k)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise FrameError("BAD_FIELD", k)
    if not math.isfinite(v):
        raise FrameError("NON_FINITE_NUMBER", k)
    if not (lo <= v <= hi):
        raise FrameError("OUT_OF_RANGE", k)
    return float(v)


def wifi_canon_v2(tag: str, cid: int, seq: int, sid: str, ssid: str, password: str, base_url: str, trial_s: "int | None" = None) -> str:
    """The string the Wi-Fi configuration MAC (version 2) covers: EVERY field the frame acts on, the passphrase included, each variable-length field prefixed with its
    length in bytes so that no value can shift into its neighbour whatever characters it holds. Must stay byte-identical to wifi_canon_v2 in firmware
    lib/torqva_core/shared/device.cpp (pinned by the same golden vector in both test suites). tag: "wifi2" (wifi_cfg) or "wstage2" (wifi_stage, with trial_s)."""
    def f(s: str) -> str:
        return f"{len(s.encode('utf-8'))}:{s}"
    out = f"{tag}|{cid}|{seq}|{sid}|{f(ssid)}|{f(password)}|{f(base_url)}"
    return out if trial_s is None else f"{out}|{trial_s}"


def _uint(o: Dict[str, Any], k: str, hi: int = UINT32) -> int:
    v = o.get(k)
    if isinstance(v, bool) or not isinstance(v, int) or not (0 <= v <= hi):
        raise FrameError("BAD_FIELD", k)
    return v


def _str(o: Dict[str, Any], k: str, maxlen: int = 64, allow_empty: bool = True) -> str:
    v = o.get(k)
    if not isinstance(v, str) or len(v) > maxlen or (not allow_empty and not v):
        raise FrameError("BAD_FIELD", k)
    return v


def _hex(o: Dict[str, Any], k: str, n: int) -> str:
    v = o.get(k)
    if not isinstance(v, str) or len(v) != n or not re.fullmatch(r"[0-9a-f]+", v):
        raise FrameError("BAD_FIELD", k)
    return v


def _opm(o: Dict[str, Any]) -> Optional[str]:
    """Operating mode reported by the firmware (additive status field). Absent = an older image that has no modes: reported as None, never guessed."""
    if "opm" not in o:
        return None
    v = o.get("opm")
    if v not in ("REGULAR", "EXTENDED"):
        raise FrameError("BAD_FIELD", "opm")
    return v


def parse_frame(line: "bytes | str") -> Dict[str, Any]:
    """Validate ONE line from the device. Raises FrameError; never returns a partially valid frame."""
    raw = line if isinstance(line, (bytes, bytearray)) else line.encode("utf-8")
    if len(raw) > MAX_LINE:
        raise FrameError("OVERSIZE")
    try:
        o = json.loads(raw.decode("utf-8"), parse_constant=_const)
    except FrameError:
        raise
    except (UnicodeDecodeError, ValueError):
        raise FrameError("MALFORMED")
    if not isinstance(o, dict):
        raise FrameError("MALFORMED", "not an object")
    t = o.get("t")
    if t == "fast":
        base = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "rpm": _num(o, "rpm", 0, 70000), "sp": _num(o, "sp", 0, 70000), "duty": _num(o, "duty", 0, 100),
                "v": _num(o, "v", -1, 60), "i": _num(o, "i", -50, 50), "p": _num(o, "p", -3000, 3000), "q": _uint(o, "q", 63)}
        for key, hi in (("pwm_req", 1000), ("ramp_up", RAMP_REPORT_MAX), ("ramp_down", RAMP_REPORT_MAX)):
            if key in o:
                base[key] = _num(o, key, 0, hi)
        if "stop_reason" in o:
            base["stop_reason"] = _str(o, "stop_reason", 32)
        return base
    if t == "ctl":                                                # controller + Hall diagnostics (additive; firmware protocol.cpp encode_ctl). Observation only.
        per = o.get("p")
        if not isinstance(per, list) or len(per) != 3 or any(isinstance(x, bool) or not isinstance(x, int) or not (0 <= x <= UINT32) for x in per):
            raise FrameError("BAD_FIELD", "p")
        out = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "p": [int(x) for x in per], "fl": _uint(o, "fl", 65535)}
        for k in ("acc", "rej", "rc", "ag", "ps", "pf", "lx", "lp"):
            out[k] = _uint(o, k)
        for k in ("rr", "rw", "rf", "mn", "mx"):
            out[k] = _num(o, k, 0, 100000)
        for k in ("ff", "kp", "ki", "rq", "ap"):
            out[k] = _num(o, k, -1000, 1000)
        out["vc"] = _num(o, "vc", 0, 100)
        return out
    if t == "cfgx":                                               # effective configuration and image identity (additive; encode_cfgx)
        out = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "elf": _str(o, "elf", 80), "build": _str(o, "build", 40), "src": _str(o, "src", 40)}
        for k in ("kp", "ki", "max_rpm", "max_duty", "vmin", "vmax", "db", "dbh", "vnom", "trim"):
            out[k] = _num(o, k, -1000000, 1000000)
        for k in ("ru", "rd"):
            out[k] = _num(o, k, 0, RAMP_REPORT_MAX)
        for k in ("ff", "pg", "ffn", "nvs", "nl"):
            out[k] = _uint(o, k, 255)
        if "dbp" in o:
            out["dbp"] = _num(o, "dbp", 0, 1)
        if "ff20" in o:
            out["ff20"] = _uint(o, "ff20", 1)
        if "vprof" in o:
            out["vprof"] = _uint(o, "vprof", 100)
        return out
    if t == "slow":
        base = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "housing": _num(o, "housing", -60, 200), "q": _uint(o, "q", 63)}
        for k in ("rom0", "rom_housing"):
            if k in o and isinstance(o[k], str):
                base[k] = o[k]
        return base
    if t == "accel":
        ok = o.get("ok")
        if ok not in (0, 1) or isinstance(ok, bool):
            raise FrameError("BAD_FIELD", "ok")
        base = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "ok": ok}
        if ok == 1:
            base.update({"ax": _num(o, "ax", -20, 20), "ay": _num(o, "ay", -20, 20), "az": _num(o, "az", -20, 20), "mag": _num(o, "mag", 0, 35)})
        elif any(k in o for k in ("ax", "ay", "az", "mag")):
            raise FrameError("BAD_FIELD", "numbers on an invalid accel frame")      # an invalid reading carries no numbers
        return base
    if t == "status":
        if o.get("proto") != WIRE_PROTOCOL:
            raise FrameError("UNSUPPORTED_PROTOCOL", str(o.get("proto"))[:12])
        st = _str(o, "state", 16, False)
        if st not in ("OK", "WARN", "EMERGENCY_STOP"):
            raise FrameError("BAD_FIELD", "state")
        mode = _str(o, "mode", 8, False)
        if mode not in ("SIM", "HW"):
            raise FrameError("BAD_FIELD", "mode")
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "fw": _str(o, "fw", 32, False), "wiring": _str(o, "wiring", 32), "limits_v": _uint(o, "limits_v", 65535),
                "state": st, "reason": _str(o, "reason", 32, False), "mode": mode, "drive": _str(o, "drive", 16, False), "ctl": _uint(o, "ctl", 1), "hb_age": _uint(o, "hb_age"),
                "test": _uint(o, "test", 255), "proto": WIRE_PROTOCOL, "dev": _str(o, "dev", 64), "blk": _str(o, "blk", 48), "fm": _uint(o, "fm"),
                "cfg": _uint(o, "cfg", 65535) if "cfg" in o else 0, "es": _uint(o, "es", 3) if "es" in o else 0,
                **({"opm": _opm(o)} if "opm" in o else {})}
    if t == "ack":
        s = o.get("status")
        if s not in ("ACCEPTED", "REJECTED", "COMPLETED", "ABORTED"):
            raise FrameError("BAD_ACK_STATUS", str(s)[:16])
        out = {"t": t, "id": _uint(o, "id"), "status": s, "reason": _str(o, "reason", 48)}
        if "dev" in o:
            out["dev"] = _str(o, "dev", 64)
        if "sid" in o:
            out["sid"] = _str(o, "sid", 33)
        return out
    if t == "cfg_ack":
        ok = o.get("ok")
        if ok not in (0, 1) or isinstance(ok, bool):
            raise FrameError("BAD_FIELD", "ok")
        return {"t": t, "ver": _uint(o, "ver", 65535), "ok": ok, "reason": _str(o, "reason", 32)}
    if t == "auth_ch":                                           # device challenge response (authenticated session)
        return {"t": t, "dn": _hex(o, "dn", 32), "proof": _hex(o, "proof", 64)}
    if t == "auth_ok":
        out = {"t": t, "sid": _hex(o, "sid", 16), "ttl": _uint(o, "ttl", 600000)}
        if "rn" in o:                                           # 1 = the firmware supports in-session renewal ("renew"), which never stops the drive
            out["rn"] = _uint(o, "rn", 1)
        return out
    if t == "id_ok":                                             # standby-link identity proof (no session effect; firmware auth.cpp "id_ch")
        return {"t": t, "dn": _hex(o, "dn", 32), "proof": _hex(o, "proof", 64), "dev": _str(o, "dev", 64, False)}
    if t == "auth_err":
        return {"t": t, "reason": _str(o, "reason", 24)}
    if t == "ota":                                               # over-the-air update progress (additive to protocol 1; lib/torqva_core/ota.h)
        st = _str(o, "st", 16)
        if st not in OTA_STATES:
            raise FrameError("BAD_FIELD", "st")
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "id": _uint(o, "id"), "st": st, "rel": _str(o, "rel", 12), "ver": _str(o, "ver", 23), "b": _uint(o, "b"), "n": _uint(o, "n"), "why": _str(o, "why", 32)}
    if t == "log":
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "lvl": _str(o, "lvl", 12) if "lvl" in o else "INFO", "msg": _str(o, "msg", 256)}
    if t == "net_info":
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "ip": _str(o, "ip", 48), "ssid": _str(o, "ssid", 64), "rssi": _num(o, "rssi", -127, 20), "mac": _str(o, "mac", 24), "heap": _uint(o, "heap"), "up_s": _uint(o, "up_s"),
                **({"rr": _uint(o, "rr", 20), "lc": _uint(o, "lc", 20), "le": _num(o, "le", -2147483648, 2147483647), "lu": _uint(o, "lu"), "ln": _uint(o, "ln"), "lr": _num(o, "lr", -127, 20), "sm": _uint(o, "sm")} if "rr" in o else {})}
    if t == "link_diag":                                         # the board's own Wi-Fi link measurements (additive; firmware src/communication/wifi_link.cpp)
        sh = o.get("sh")
        if not isinstance(sh, list) or len(sh) != 5 or any(isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= UINT32 for v in sh):
            raise FrameError("BAD_FIELD", "sh")
        out = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "sh": list(sh)}
        for k, hi in (("ps", 2), ("nd", 16), ("wdr", 255), ("wdn", UINT32), ("mh", UINT32), ("pq", 64), ("tq", 64), ("td", UINT32), ("pd", UINT32), ("rd", UINT32),
                      ("fr", UINT32), ("sa", UINT32), ("rx", UINT32), ("cc", 65535), ("lu", UINT32), ("sl", 65535), ("so", 65535)):
            out[k] = _uint(o, k, hi)
        for k, hi in (("ph", 16), ("pa", UINT32), ("st", UINT32), ("sx", UINT32), ("lw", UINT32), ("dr", UINT32), ("as", UINT32)):    # additive in 3.2.1: link-task phase / phase age, TCP stalls / longest stall
            if k in o:
                out[k] = _uint(o, k, hi)
        return out
    if t == "wifi_state":                                      # staged Wi-Fi support and trial state (additive; firmware lib/torqva_core/communication/wifi_trial.h)
        wst, trial = o.get("wst"), o.get("trial")
        if any(v not in (0, 1) or isinstance(v, bool) for v in (wst, trial)):
            raise FrameError("BAD_FIELD", "wst")
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "wst": wst, "trial": trial, "left": _uint(o, "left", 600), "act": _str(o, "act", 64)}
    if t == "wifi_net":                                          # one network of a scan (seq 0: not part of the telemetry sequence)
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "i": _uint(o, "i", 63), "n": _uint(o, "n", 64), "ssid": _str(o, "ssid", 64, False),
                "rssi": _num(o, "rssi", -127, 0), "ch": _uint(o, "ch", 14), "auth": _str(o, "auth", 16, False)}
    if t == "wifi_scan_end":
        ok = o.get("ok")
        if ok not in (0, 1) or isinstance(ok, bool):
            raise FrameError("BAD_FIELD", "ok")
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "n": _uint(o, "n", 64), "ok": ok, "why": _str(o, "why", 24)}
    if t == "vsp":                                              # compact vibration spectrum (RMS mg per frequency group)
        mg = o.get("mg")
        if not isinstance(mg, list) or not 1 <= len(mg) <= 64 or any((not isinstance(x, int)) or isinstance(x, bool) or not 0 <= x <= 65535 for x in mg):
            raise FrameError("BAD_FIELD", "mg")
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "f1": _num(o, "f1", 0, 1000), "df": _num(o, "df", 0.01, 500), "mg": list(mg)}
    if t == "asp":                                              # compact acoustic spectrum (INMP441), modelled on vsp: f1 = first bin Hz, df = bin width Hz
        out = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "f1": _num(o, "f1", 0, 48000), "df": _num(o, "df", 0.01, 24000)}
        if ("mag" in o) == ("db" in o):
            raise FrameError("BAD_FIELD", "exactly one of mag / db")
        key = "mag" if "mag" in o else "db"
        lo, hi = (0, 1.0e6) if key == "mag" else (-200.0, 20.0)
        vals = o.get(key)
        if (not isinstance(vals, list) or not 1 <= len(vals) <= 128
                or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or not lo <= x <= hi for x in vals)):
            raise FrameError("BAD_FIELD", key)
        out[key] = [float(x) for x in vals]
        if "fs" in o:
            out["fs"] = _uint(o, "fs", 192000)
        if "nfft" in o:
            out["nfft"] = _uint(o, "nfft", 65536)
        return out
    if t == "edm":                                              # Edge AI model identity / footprint (every 10 s; edge_ai profile only)
        ml = o.get("ml")
        if ml not in (0, 1) or isinstance(ml, bool):
            raise FrameError("BAD_FIELD", "ml")
        out = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "ml": ml}
        for k, n in (("mv", 16), ("fv", 24), ("qz", 16)):
            v = _str(o, k, n)
            if not re.fullmatch(r"[A-Za-z0-9._-]*", v):
                raise FrameError("BAD_FIELD", k)
            out[k] = v
        mh = _str(o, "mh", 16)
        if not re.fullmatch(r"[0-9a-f]{16}", mh):
            raise FrameError("BAD_FIELD", "mh")
        out["mh"] = mh
        for k in ("fb", "rb", "ab", "fus", "ius", "mx", "n"):
            out[k] = _uint(o, k)
        return out
    if t == "vib":                                              # ADXL345 vibration window computed on the device from 400 Hz FIFO samples
        ok = o.get("ok")
        if ok not in (0, 1) or isinstance(ok, bool):
            raise FrameError("BAD_FIELD", "ok")
        base = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "ok": ok, "q": _uint(o, "q", 15) if "q" in o else 0, "ovr": _uint(o, "ovr") if "ovr" in o else 0}
        if ok == 1:
            base.update({"fs": _num(o, "fs", 50, 3200), "n": _uint(o, "n", 4096), "rms": _num(o, "rms", 0, 40), "pk": _num(o, "pk", 0, 60), "cf": _num(o, "cf", 0, 1000),
                         "f0": _num(o, "f0", 0, 1600), "a0": _num(o, "a0", 0, 40), "dg": _uint(o, "dg", 65535) if "dg" in o else 0, "lo": _uint(o, "lo") if "lo" in o else 0, "bl": _num(o, "bl", 0, 100.5), "bm": _num(o, "bm", 0, 100.5), "bh": _num(o, "bh", 0, 100.5)})
            if "sh" in o:                                       # shaft-order amplitudes exist only with a valid, steady speed; -1 = that order is outside the usable band
                base.update({"sh": _num(o, "sh", 0, 1000), "o1": _num(o, "o1", -1, 40), "o2": _num(o, "o2", -1, 40), "o3": _num(o, "o3", -1, 40)})
        elif any(k in o for k in ("rms", "pk", "f0")):
            raise FrameError("BAD_FIELD", "numbers on an invalid vib frame")
        return base
    if t == "audio":
        ok = o.get("ok")
        if ok not in (0, 1) or isinstance(ok, bool):
            raise FrameError("BAD_FIELD", "ok")
        base = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "ok": ok, "q": _uint(o, "q", 10) if "q" in o else 0}
        if ok == 1:
            base.update({
                "rms": _num(o, "rms", 0, 1.0),
                "dbfs": _num(o, "dbfs", -120.0, 0.0),
                "pk": _num(o, "pk", 0, 1.0),
                "cf": _num(o, "cf", 0, 100.0),
                "f0": _num(o, "f0", 0, 24000.0),
                "fc": _num(o, "fc", 0, 24000.0),
                "bl": _num(o, "bl", 0, 100.5),
                "bm": _num(o, "bm", 0, 100.5),
                "bh": _num(o, "bh", 0, 100.5),
                "clip": _uint(o, "clip", 1) if "clip" in o else 0,
                "cal": _uint(o, "cal", 1) if "cal" in o else 0,
            })
        elif any(k in o for k in ("rms", "dbfs", "pk", "f0", "fc")):
            raise FrameError("BAD_FIELD", "numbers on an invalid audio frame")
        return base
    if t in ("caps", "capc", "capw"):
        # Bounded raw acoustic capture (optional; only after an authenticated cap_start). capc = one 16-sample chunk, capw = window end with CRC-32, caps = status.
        cid = _str(o, "cid", 12, False)
        if not re.fullmatch(r"[A-Za-z0-9]{1,12}", cid):
            raise FrameError("BAD_FIELD", "cid")
        base = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "cid": cid}
        if t == "capc":
            base.update({"w": _uint(o, "w", 65535), "c": _uint(o, "c", 63), "nc": _uint(o, "nc", 64), "d": _hex(o, "d", 96)})
            if base["nc"] != 64:
                raise FrameError("BAD_FIELD", "nc")
        elif t == "capw":
            base.update({"w": _uint(o, "w", 65535), "ws": _uint(o, "ws"), "rpm": _num(o, "rpm", 0, 70000), "rv": _uint(o, "rv", 1), "n": _uint(o, "n", 1024),
                         "nc": _uint(o, "nc", 64), "crc": _hex(o, "crc", 8), "fs": _uint(o, "fs", 96000), "sk": _uint(o, "sk")})
            if base["n"] != 1024 or base["nc"] != 64:
                raise FrameError("BAD_FIELD", "n/nc")
        else:
            st = _str(o, "st", 12, False)
            if st not in ("started", "done", "cancelled", "aborted"):
                raise FrameError("BAD_FIELD", "st")
            why = _str(o, "why", 28)
            if not re.fullmatch(r"[A-Z0-9_]*", why):
                raise FrameError("BAD_FIELD", "why")
            base.update({"st": st, "n": _uint(o, "n", 120), "ev": _uint(o, "ev", 20), "fs": _uint(o, "fs", 96000), "bits": _uint(o, "bits", 32), "win": _uint(o, "win", 4096),
                         "sent": _uint(o, "sent", 65535), "skip": _uint(o, "skip"), "why": why})
        return base
    if t == "edge":
        # Optional Edge Neural AI frame (firmware built with TORQVA_EDGE_AI). Advisory telemetry: the score is an unfamiliarity measure, not a fault probability.
        ok = o.get("ok")
        if ok not in (0, 1) or isinstance(ok, bool):
            raise FrameError("BAD_FIELD", "ok")
        mv, fv = _str(o, "mv", 16), _str(o, "fv", 24)
        if not re.fullmatch(r"[A-Za-z0-9._-]*", mv) or not re.fullmatch(r"[A-Za-z0-9._-]*", fv):
            raise FrameError("BAD_FIELD", "mv/fv")
        base = {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "ok": ok, "st": _uint(o, "st", 4), "q": _uint(o, "q", 5), "drop": _uint(o, "drop"),
                "n": _uint(o, "n"), "wts": _uint(o, "wts"), "mv": mv, "fv": fv}
        # Optional model-footprint / identity fields (additive; validated, passed through when present, never required).
        for k in ("ram_bytes", "flash_bytes", "arena_bytes"):
            if k in o:
                base[k] = _uint(o, k)
        for k, n in (("model_hash", 64), ("quantization", 16), ("parity", 24)):
            if k in o:
                v = _str(o, k, n)
                if not re.fullmatch(r"[A-Za-z0-9._-]*", v):
                    raise FrameError("BAD_FIELD", k)
                base[k] = v
        if ok == 1:
            base.update({"sev": _uint(o, "sev", 3), "bin": _uint(o, "bin", 3), "sc": _num(o, "sc", 0, 1.0e6), "mse": _num(o, "mse", 0, 1.0e6),
                         "th": _num(o, "th", 0, 1.0e6), "rpm": _num(o, "rpm", 0, 70000), "fus": _uint(o, "fus"), "ius": _uint(o, "ius"), "mx": _uint(o, "mx")})
        elif any(k in o for k in ("sc", "mse", "th")):
            raise FrameError("BAD_FIELD", "numbers on an invalid edge frame")
        return base
    if t == "hw":
        sens = o.get("sens")
        if not isinstance(sens, list) or len(sens) != 5 or any(isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 2 for v in sens):
            raise FrameError("BAD_FIELD", "sens")
        return {
            "t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "sens": list(sens),
            "rfid": _uint(o, "rfid", 2), "wifi": _uint(o, "wifi", 1),
            "caps": _uint(o, "caps", 65535), "rpm_nom": _num(o, "rpm_nom", 0, 30000),
        }
    if t == "rfid_keys":                                         # registered RFID keys (pseudonymous hashes only) and the enrolment window
        keys = o.get("keys")
        if not isinstance(keys, list) or len(keys) > 8 or any((not isinstance(k, str)) or len(k) != 16 or any(ch not in "0123456789abcdef" for ch in k) for k in keys):
            raise FrameError("BAD_FIELD", "keys")
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "n": _uint(o, "n", 8), "max": _uint(o, "max", 8), "enr": _uint(o, "enr", 1), "left": _uint(o, "left", 3600),
                "sv": _uint(o, "sv", 1) if "sv" in o else 1, "keys": list(keys)}
    if t == "rfid":
        out = {
            "t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"),
            "ev": _str(o, "ev", 24, False), "rdr": _uint(o, "rdr", 2), "auth": _uint(o, "auth", 1),
            "tag": _str(o, "tag", 32), "act": _str(o, "act", 16, False), "rsn": _str(o, "rsn", 48),
        }
        if "sp" in o:
            out["sp"] = _num(o, "sp", 0, 35000)
        return out
    if t == "ota_info":                                          # this boot's OTA capability and the device's own eligibility verdict
        cap, pend, busy = o.get("cap"), o.get("pend"), o.get("busy")
        if any(v not in (0, 1) or isinstance(v, bool) for v in (cap, pend, busy)):
            raise FrameError("BAD_FIELD", "cap")
        return {"t": t, "seq": _uint(o, "seq"), "ts": _uint(o, "ts"), "cap": cap, "why": _str(o, "why", 32), "run": _str(o, "run", 8), "psz": _uint(o, "psz"), "pend": pend, "last": _str(o, "last", 16),
                "lver": _str(o, "lver", 23), "blk": _str(o, "blk", 32), "busy": busy, "prof": _str(o, "prof", 24) if "prof" in o else "",
                "wm": _uint(o, "wm", 9) if "wm" in o else 0,   # prof: additive (LED bench firmware only)
                "kfp": _hex(o, "kfp", 16) if "kfp" in o else ""}   # kfp: additive, the fingerprint of the release key the build verifies updates with
    raise FrameError("UNKNOWN_TYPE", str(t)[:16])


# --------------------------------------------------------------------------------------------------------------- device model
