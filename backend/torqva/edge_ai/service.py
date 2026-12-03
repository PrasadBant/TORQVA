"""Edge AI service: the single read-only entry point the API and the other pages use.

Everything here is advisory and read-only. It never sends a device command, never writes a recording, and never raises into the caller: an
Edge AI problem becomes an `available: false` answer with a reason, so the rest of the application keeps working.

Execution sources, kept strictly apart (schema.EXECUTION_SOURCES):
  esp32s3          the frame came from a real, handshaken physical board over the authenticated link
  host_firmware_c  the firmware code ran on the host (the device's own simulation mode)
  host_python      this module ran the INT8 model on the laptop
  simulated_input  host_python on a window synthesised from MotorSim state
  historical       replay of stored data (none exists for the neural model yet)
  unavailable      nothing ran
"""
from __future__ import annotations

import collections
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from torqva.telemetry.device_state import OVERSPEED_PROTECT_RPM, operating_envelope_dict

from . import dataset as D
from . import model as M
from . import schema as S
from . import registry as R
from . import synth
from . import acoustic as AC
from . import lifecycle as LC
from .capture import CaptureError, CaptureStore
from .capture_link import CaptureAssembler
from .engine import HostEdgeEngine
from .features import extract, float_from_words

DEVICE_VERSION = "ea-0.1.0"          # the model compiled into the firmware header
SIM_VERSION = "ea-sim-0.1.0"         # host-only Simulation-mode reference

ADVISORY = ("Advisory only: the neural score measures how unfamiliar the sound is compared with a healthy reference. It is not a fault probability, "
            "and a persistent anomaly is not a confirmed mechanical fault.")

SCENARIOS = [
    {"id": "healthy_steady", "title": "Healthy, steady speed", "kind": "healthy", "severity": 0.0, "rpm_mode": "steady", "seed": 4101,
     "note": "Baseline: a healthy motor at constant speed stays NORMAL."},
    {"id": "speed_change", "title": "Normal speed change", "kind": "healthy", "severity": 0.0, "rpm_mode": "ramp", "seed": 4102,
     "note": "A healthy speed ramp is not a fault; the model is conditioned on speed."},
    {"id": "imbalance_like", "title": "Imbalance-like acoustic signature", "kind": "imbalance", "severity": 0.75, "rpm_mode": "steady", "seed": 4103,
     "onset": 20, "note": "Strong shaft-order tones appear at window 20."},
    {"id": "gradual_degradation", "title": "Gradual acoustic degradation", "kind": "bearing", "severity": 1.0, "rpm_mode": "steady", "seed": 4104,
     "onset": 15, "ramp": True, "note": "A bearing-like high-frequency component grows slowly from window 15."},
    {"id": "background_noise", "title": "Background noise bursts", "kind": "ambient_noise", "severity": 0.0, "rpm_mode": "steady", "seed": 4105,
     "note": "Intermittent room noise on a healthy motor: unfamiliar, but not a fault; persistence limits sustained alarms."},
    {"id": "clipping", "title": "Microphone clipping", "kind": "clipping", "severity": 0.0, "rpm_mode": "steady", "seed": 4106,
     "note": "Clipped windows are rejected (UNAVAILABLE), never scored as an anomaly."},
    {"id": "missing_microphone", "title": "Missing microphone data", "kind": "mic_dropout", "severity": 0.0, "rpm_mode": "steady", "seed": 4107,
     "note": "Silent windows are rejected; missing data is never treated as a healthy or a faulty sound."},
    {"id": "conflicting_evidence", "title": "Conflicting evidence (acoustic only)", "kind": "electrical", "severity": 0.75, "rpm_mode": "steady", "seed": 4108,
     "onset": 20, "note": "An electrical-noise-like change is heard but vibration stays at its healthy level: the sensors disagree."},
    {"id": "unfamiliar_conditions", "title": "Unfamiliar operating conditions", "kind": "healthy", "severity": 0.0, "rpm_mode": "steady", "seed": 4109,
     "shift": True, "note": "Different microphone placement and noise floor on a healthy motor: unfamiliar conditions can raise the score without a fault."},
]


def _spawn(target) -> None:
    """Background work (the recording audit) never runs on a request thread."""
    threading.Thread(target=target, name="edge-ai-audit", daemon=True).start()


def _safe(fn):
    def w(self, *a, **k):
        try:
            return fn(self, *a, **k)
        except Exception as e:                                           # an Edge AI problem must never become an application-wide failure
            return {"available": False, "reason": f"{type(e).__name__}: {e}", "execution_source": "unavailable", "advisory": ADVISORY}
    return w


class EdgeAiService:
    def __init__(self, sim_service: Any = None):
        self.svc = sim_service
        self._lock = threading.Lock()
        self._sim_engine: Optional[HostEdgeEngine] = None
        self._sim_hist: collections.deque = collections.deque(maxlen=600)
        self._sim_last_t: Optional[float] = None
        self._sim_last: Optional[dict] = None
        self._sim_window: Optional[np.ndarray] = None
        self._audit_cache: Optional[tuple] = None
        self.capture_store = CaptureStore()
        self.capture = CaptureAssembler(self.capture_store)
        self._cap_request: Optional[int] = None
        self.acoustic_tracker = AC.AcousticTracker()                 # bounded host history of peak/crest/bands/quality and any device spectra
        self._audit_refreshing = False
        try:                                                              # raw capture frames from the device reach the assembler through the bridge's optional sink
            if sim_service is not None:
                sim_service.bridge.capture_sink = self.capture.on_frame
        except Exception:
            pass

    # ------------------------------------------------------------------ bounded raw acoustic capture (explicit, authenticated, bounded; never continuous)
    @_safe
    def capture_start(self, windows: int, every: int, capture_id: Optional[str], user: str, role: Any) -> Dict[str, Any]:
        if self.svc is None:
            return {"available": False, "reason": "no device service"}
        capture_id = capture_id or ("c" + time.strftime("%H%M%S"))
        try:
            self.capture.arm(capture_id, int(windows), int(every), user, {"requested_by": user})
        except CaptureError as e:
            return {"available": True, "ok": False, "reason": str(e)}
        ok, why, rid = self.svc.bridge.request_capture_start(capture_id, int(windows), int(every), user, role)
        if not ok:
            self.capture.disarm(why)
            return {"available": True, "ok": False, "reason": why}
        self._cap_request = rid
        return {"available": True, "ok": True, "capture_id": capture_id, "request_id": rid,
                "note": "the device acknowledges asynchronously; poll /capture/status. Capture is bounded (at most 120 windows, one in every 2 to 20, 300 s) and ends by itself."}

    @_safe
    def capture_stop(self, user: str, role: Any) -> Dict[str, Any]:
        if self.svc is None:
            return {"available": False, "reason": "no device service"}
        ok, why, rid = self.svc.bridge.request_capture_stop(user, role)
        return {"available": True, "ok": ok, "reason": why, "request_id": rid}

    @_safe
    def capture_status(self) -> Dict[str, Any]:
        s = self.capture.status()
        ack = self.svc.bridge.sys_ack(self._cap_request) if (self.svc is not None and self._cap_request is not None) else None
        if ack and ack.get("status") == "REJECTED" and s["state"] == "armed":      # the device said no: nothing was captured
            self.capture.disarm(ack.get("reason") or "REJECTED")
            s = self.capture.status()
        return {"available": True, **s, "device_ack": ack, "limits": {"max_windows": 120, "min_every": 2, "max_every": 20, "device_max_seconds": 300},
                "note": "raw capture is off unless started here; the manifest it saves is always 'unverified' until an operator qualifies it"}

    @_safe
    def capture_sessions(self) -> Dict[str, Any]:
        return {"available": True, "sessions": self.capture_store.list_sessions(), "readiness": LC.readiness(self._qualified_captures())}

    @_safe
    def readiness(self) -> Dict[str, Any]:
        caps = self._qualified_captures()
        return {"available": True, **LC.readiness(caps), "sessions": caps, "advisory": ADVISORY}

    @_safe
    def ledger(self, ledger_path: Optional[Path] = None) -> Dict[str, Any]:
        led = LC.ModelLedger(ledger_path)
        return {"available": True, "events": led.events(), **led.summary(), "advisory": ADVISORY}

    def prepare_physical_candidate(
        self,
        version: str,
        *,
        capture_root: Optional[Path] = None,
        out_dir: Optional[Path] = None,
        ledger_path: Optional[Path] = None,
        epochs: int = 120,
        esp32: bool = False,
        actor: str = "operator",
    ) -> Dict[str, Any]:
        """Train, validate independently, export INT8 ONNX + C header, verify parity, and record in ModelLedger.

        Requires qualified verified_healthy and confirmed_fault captures passing lifecycle.readiness().
        Never promotes unverified models and never auto-deploys or flashes hardware.
        """
        from . import workflow as WF

        root = Path(capture_root) if capture_root is not None else self.capture_store.root.parent
        target_dir = Path(out_dir) if out_dir is not None else (R.ARTIFACT_DIR / version)
        champ_overall = None
        try:
            ev = R.evaluation(DEVICE_VERSION)
            sp = ev.get("test_main") or next(iter(ev.values()), None)
            if isinstance(sp, dict):
                champ_overall = ((sp.get("methods") or {}).get("neural_int8") or {}).get("overall")
        except Exception:
            champ_overall = None
        res = WF.run(
            root,
            allow_fixture=False,
            version=version,
            esp32=esp32,
            epochs=epochs,
            out_dir=target_dir,
            ledger_path=ledger_path,
            champion_overall=champ_overall,
            actor=actor,
        )
        return {
            "available": True,
            "version": version,
            "artifact_dir": res["dir"],
            "deployable": False,
            "auto_deploy": False,
            "stages": res["stages"],
            "verification": res.get("verification"),
            "comparison": res.get("comparison"),
            "ledger_events": res.get("ledger_events", []),
        }

    # ------------------------------------------------------------------ models
    @_safe
    def models(self) -> Dict[str, Any]:
        deployed = self._deployed_versions()
        out = []
        for v in R.versions():
            a = R.load(v)
            out.append(a.summary(deployed))
        return {"available": bool(out), "models": out, "device_model_version": DEVICE_VERSION, "physically_deployed_versions": deployed, "advisory": ADVISORY,
                "dataset_manifest": D.freeze_manifest()}

    @_safe
    def model_detail(self, version: str) -> Dict[str, Any]:
        a = R.load(version)
        m = dict(a.meta)
        m["summary"] = a.summary(self._deployed_versions())
        vf = a.path / "verification.json"
        if vf.exists():                                                  # host parity and compile-time firmware figures; never ESP32 runtime measurements
            m["verification"] = json.loads(vf.read_text(encoding="utf-8"))
        m["available"] = True
        return m

    @_safe
    def evaluation(self, version: str) -> Dict[str, Any]:
        ev = R.evaluation(version)
        return {"available": True, "version": version, "splits": ev, "origin": next(iter(ev.values())).get("origin"), "advisory": ADVISORY}

    @_safe
    def datasets(self) -> Dict[str, Any]:
        now = time.time()
        if self._audit_cache and now - self._audit_cache[0] < 600:
            audit = self._audit_cache[1]
        else:
            audit = D.audit_recordings()
            self._audit_cache = (now, audit)
        return {"available": True, "audit": audit, "manifest": D.freeze_manifest(),
                "future_physical_collection": {"raw_capture": "implemented as authenticated, explicitly enabled and bounded device capture; requires a deployed Edge-enabled profile",
                                               "records": ["experiment id", "operating speed", "load context", "microphone placement", "background noise", "sensor calibration version",
                                                           "operator observations", "evidence qualification"]}}

    # ------------------------------------------------------------------ progressive availability (live acoustic first; neural levels only on real evidence)
    def _audit_cached(self) -> Optional[Dict[str, Any]]:
        """The recording audit scans every readings.csv, so it never runs on a request: return the cache and refresh it in a background thread."""
        now = time.time()
        if (self._audit_cache is None or now - self._audit_cache[0] >= 600) and not self._audit_refreshing:
            self._audit_refreshing = True

            def run() -> None:
                try:
                    self._audit_cache = (time.time(), D.audit_recordings())
                except Exception:
                    pass
                finally:
                    self._audit_refreshing = False
            _spawn(run)
        return self._audit_cache[1] if self._audit_cache else None

    def _qualified_captures(self) -> List[Dict[str, Any]]:
        out = []
        for m in self.capture_store.list_sessions():
            sid = str(m.get("session_id", ""))
            ev = {}
            evp = self.capture_store.root / sid / "evidence.json"
            try:
                if evp.exists():
                    ev = json.loads(evp.read_text(encoding="utf-8"))
            except Exception:
                ev = {}
            rpm_mean = None
            try:
                r = np.load(self.capture_store.root / sid / "rpm.npy")
                rpm_mean = float(np.nanmean(r)) if np.isfinite(r).any() else None
            except Exception:
                pass
            out.append({"session_id": sid, "category": LC.qualify_session(m, ev), "windows": int(m.get("windows", 0)), "rpm_mean": rpm_mean})
        return out

    @_safe
    def acoustic(self, mode: str, n: int = 240) -> Dict[str, Any]:
        mode = (mode or "PHYSICAL").upper()
        models = AC.registry_facts(R.ARTIFACT_DIR)
        captures = self._qualified_captures()
        audit = self._audit_cached()
        if mode == "SIMULATION":
            st = self.svc.state() if self.svc is not None else None
            return AC.build(None, [], {}, models, captures, audit, mode, n, sim_window=(st or {}).get("last_window"))
        snap = (self.svc.bridge.snapshot() or {}) if self.svc is not None else {}
        hist = []
        if self.svc is not None:
            try:
                hist = list(self.svc.bridge.model.audio_history)[-n:]
            except Exception:
                hist = []
        self.acoustic_tracker.observe(snap, session_key=(snap.get("device_id"), snap.get("firmware"), bool(snap.get("handshake"))))
        return AC.build(snap, hist, self.acoustic_tracker.view(), models, captures, audit, mode, n)

    def acoustic_summary(self, mode: str) -> Dict[str, Any]:
        """Bounded digest for the intelligence pages; reuses one build per mode for 1.5 s so eight polling pages do not repeat the work."""
        mode = (mode or "PHYSICAL").upper()
        cache = self.__dict__.setdefault("_ac_sum_cache", {})
        hit = cache.get(mode)
        now = time.time()
        if hit and now - hit[0] < 1.5:
            return hit[1]
        full = self.acoustic(mode, 60)
        out = AC.summarize(full if isinstance(full, dict) and "levels" in full else None)
        if not out.get("levels") and isinstance(full, dict) and full.get("reason"):
            out["reason"] = full.get("reason")
        cache[mode] = (now, out)
        return out

    def _deployed_versions(self) -> List[str]:
        """A model is `physically deployed` only when a real handshaken board reports its version."""
        try:
            e = (self.svc.bridge.snapshot() or {}).get("edge") if self.svc is not None else None
            if e and e.get("execution_source") == "esp32s3" and not e.get("stale") and e.get("model_version"):
                ver = str(e["model_version"])
                dh = str(e.get("model_hash") or e.get("model_sha256") or "").strip().lower()
                if dh:
                    try:
                        art = R.load(ver)
                        reg_hash = M.compiled_model_hash(art.int8, art.norm, art.thresholds)
                    except Exception:
                        reg_hash = None
                    if reg_hash is None or len(dh) < 16 or not reg_hash.lower().startswith(dh):
                        return []
                return [ver]
        except Exception:
            pass
        return []

    # ------------------------------------------------------------------ live
    def _device_view(self) -> Optional[Dict[str, Any]]:
        snap = self.svc.bridge.snapshot() if self.svc is not None else None
        if not snap:
            return None
        e = snap.get("edge")
        if e is None:
            return {"edge_ai_available": False, "reason": "the connected firmware does not report Edge AI (build without TORQVA_EDGE_AI), or no device is connected",
                    "edge_execution_source": "unavailable", "device_connected": bool(snap.get("handshake"))}
        ok = bool(e.get("valid"))
        dh = e.get("model_hash") or e.get("model_sha256")
        hash_verified = False
        if dh and e.get("model_version"):
            try:
                art = R.load(str(e["model_version"]))
                reg_hash = M.compiled_model_hash(art.int8, art.norm, art.thresholds)
                dh_s = str(dh).strip().lower()
                hash_verified = len(dh_s) >= 16 and reg_hash.lower().startswith(dh_s)
            except Exception:
                hash_verified = False
        return {"edge_ai_available": True, "edge_ai_valid": ok and not e.get("stale"), "edge_model_version": e.get("model_version"), "edge_feature_version": e.get("feature_version"),
                "edge_model_hash": dh, "edge_quantization": e.get("quantization"), "edge_hash_verified": hash_verified,
                "edge_anomaly_score": e.get("score"), "edge_anomaly_threshold": e.get("threshold"), "edge_anomaly_state": S.STATE_NAMES.get(e.get("state_code"), "UNAVAILABLE"),
                "edge_state_code": e.get("state_code"), "edge_severity": e.get("severity"),
                "edge_severity_tier": (
                    "UNAVAILABLE"
                    if (not ok or e.get("stale"))
                    else S.severity_tier_for_edge(
                        e.get("state_code"),
                        e.get("severity"),
                        e.get("quality_code"),
                        e.get("rpm"),
                        overspeed_protect_rpm=OVERSPEED_PROTECT_RPM,
                    )
                ),
                "edge_mse": e.get("mse"), "edge_speed_bin": e.get("speed_bin"),
                "edge_inference_ms": None if e.get("inference_us") is None else e["inference_us"] / 1000.0,
                "edge_feature_ms": None if e.get("feature_us") is None else e["feature_us"] / 1000.0,
                "edge_max_total_ms": None if e.get("max_total_us") is None else e["max_total_us"] / 1000.0,
                "edge_window_timestamp": e.get("received_unix"), "edge_input_quality": S.QUALITY_NAMES.get(e.get("quality_code"), "BAD_FEATURES"),
                "edge_dropped_windows": e.get("dropped_windows"), "edge_window_count": e.get("window_count"), "edge_rpm": e.get("rpm"),
                "edge_execution_source": e.get("execution_source"), "stale": bool(e.get("stale")), "device_connected": bool(snap.get("handshake")),
                "operating_envelope": operating_envelope_dict()}

    def _poll_sim(self) -> Optional[Dict[str, Any]]:
        """Run host inference on the newest simulated window (once per simulated second)."""
        if self.svc is None:
            return None
        st = self.svc.state()
        w = (st or {}).get("last_window")
        if not w:
            return None
        with self._lock:
            if self._sim_engine is None:
                self._sim_engine = HostEdgeEngine(R.load(SIM_VERSION))
            t = w["t"]
            if t == self._sim_last_t and self._sim_last is not None:
                return self._sim_last
            if self._sim_last_t is not None and t < self._sim_last_t:           # a new simulation started
                self._sim_engine.reset()
                self._sim_hist.clear()
            words = synth.window_from_sim(w["rpm"], w["sound_rms"], w["sound_crest"], (w["sound_band_low_pct"], w["sound_band_mid_pct"], w["sound_band_high_pct"]),
                                          bool(w["sound_clipping"]), bool(w["sound_valid"]), seed=int(t * 7) + 1)
            res = self._sim_engine.process(words, w["rpm"], source="simulated_input", ts=float(t))
            res["sim_t"] = t
            res["stage"] = self._sim_engine.art.meta["stage"]
            res["edge_severity_tier"] = S.severity_tier_for_edge(
                res.get("edge_state_code"),
                res.get("edge_severity"),
                S.Q_OK if w.get("sound_valid", True) else S.Q_NO_SIGNAL,
                w.get("rpm"),
                overspeed_protect_rpm=OVERSPEED_PROTECT_RPM,
            )
            res["operating_envelope"] = operating_envelope_dict()
            self._sim_last_t, self._sim_last, self._sim_window = t, res, words
            self._sim_hist.append({k: res.get(k) for k in ("sim_t", "edge_anomaly_score", "edge_anomaly_state", "edge_state_code", "edge_rpm", "edge_input_quality")})
            return res

    @_safe
    def overview(self, mode: str) -> Dict[str, Any]:
        mode = (mode or "PHYSICAL").upper()
        if mode == "SIMULATION":
            r = self._poll_sim()
            if r is None:
                return {"available": False, "mode": mode, "reason": "no simulation is running; start one to see host neural inference on simulated acoustic windows",
                        "execution_source": "unavailable", "advisory": ADVISORY, "severity_tier": "UNAVAILABLE", "operating_envelope": operating_envelope_dict()}
            return {"available": True, "mode": mode, "execution_source": "simulated_input", "advisory": ADVISORY, "reading": r,
                    "severity_tier": r.get("edge_severity_tier", "NORMAL"), "operating_envelope": operating_envelope_dict(),
                    "label": "SIMULATED acoustic window, HOST inference (Python INT8 model). Not the ESP32-S3 and not a physical measurement."}
        d = self._device_view()
        if d is None or not d.get("edge_ai_available"):
            return {"available": False, "mode": mode, "reason": (d or {}).get("reason", "no device"), "execution_source": "unavailable", "advisory": ADVISORY,
                    "severity_tier": "UNAVAILABLE", "operating_envelope": operating_envelope_dict(),
                    "device_connected": bool((d or {}).get("device_connected"))}
        if not d.get("edge_ai_valid"):
            if d.get("stale"):
                reason = "the latest Edge AI frame is stale"
            elif d.get("edge_state_code") == S.ST_NOT_RUNNING:
                reason = ("the motor is stopped or below 150 RPM: on-device inference only runs while the motor runs, so there is no score. "
                          "This is not a healthy result; live acoustic monitoring (L1/L2) stays active")
            else:
                reason = "the latest Edge AI frame is invalid and the model abstained"
            return {"available": False, "mode": mode, "reason": reason, "execution_source": d.get("edge_execution_source", "unavailable"),
                    "severity_tier": d.get("edge_severity_tier", "UNAVAILABLE"), "operating_envelope": operating_envelope_dict(),
                    "advisory": ADVISORY, "device_connected": bool(d.get("device_connected")), "reading": d}
        return {"available": True, "mode": mode, "execution_source": d["edge_execution_source"], "advisory": ADVISORY, "reading": d,
                "severity_tier": d.get("edge_severity_tier", "NORMAL"), "operating_envelope": operating_envelope_dict(),
                "label": ("Inference ran ON the ESP32-S3 and was reported over the authenticated link." if d["edge_execution_source"] == "esp32s3"
                          else "The firmware's own code ran on the host in its device-simulation mode; this is not the ESP32-S3.")}

    @_safe
    def history(self, mode: str, n: int = 240) -> Dict[str, Any]:
        """Rows share one shape in both modes: t (unix s, or simulated s), score, state, state_code, threshold, rpm, quality."""
        mode = (mode or "PHYSICAL").upper()
        if mode == "SIMULATION":
            self._poll_sim()
            with self._lock:
                src = list(self._sim_hist)[-n:]
            rows = [{"t": r["sim_t"], "score": r["edge_anomaly_score"], "state": r["edge_anomaly_state"], "state_code": r["edge_state_code"], "threshold": None,
                     "rpm": r["edge_rpm"], "quality": r["edge_input_quality"]} for r in src]
            return {"available": True, "mode": mode, "rows": rows, "execution_source": "simulated_input", "time_unit": "simulated_s"}
        hist = list(self.svc.bridge.model.edge_history)[-n:] if self.svc is not None else []
        rows = [{"t": r["t"], "score": r["score"], "state": S.STATE_NAMES.get(r["state"], "UNAVAILABLE"), "state_code": r["state"], "threshold": r["threshold"],
                 "rpm": r["rpm"], "quality": None} for r in hist]
        return {"available": bool(rows), "mode": mode, "rows": rows, "execution_source": "esp32s3" if hist else "unavailable", "time_unit": "unix_s",
                "reason": None if rows else "no physical Edge AI history has been reported"}

    @_safe
    def signal(self, mode: str) -> Dict[str, Any]:
        """Acoustic picture for the page. Physical mode has summaries only (no raw samples exist off the device), so no waveform is drawn."""
        mode = (mode or "PHYSICAL").upper()
        if mode == "SIMULATION":
            r = self._poll_sim()
            if r is None or self._sim_window is None:
                return {"available": False, "mode": mode, "reason": "no simulation is running"}
            words = self._sim_window
            x = float_from_words(words)
            x = x - x.mean()
            sp = np.fft.rfft(x * np.hanning(S.WINDOW))
            pw = (sp.real ** 2 + sp.imag ** 2) / (np.hanning(S.WINDOW).sum() ** 2)
            return {"available": True, "mode": mode, "origin": "SIMULATED", "waveform_label": "Synthesised from the simulator's acoustic summary for host inference; not a measured waveform",
                    "sample_rate_hz": S.SAMPLE_RATE_HZ, "waveform": [round(float(v), 6) for v in x[::2]], "waveform_step": 2,
                    "spectrum_db": [round(float(v), 1) for v in 10 * np.log10(pw[:512] + 1e-12)], "bin_hz": S.BIN_HZ,
                    "band_db": r.get("band_db"), "band_edges_hz": [round(b * S.BIN_HZ, 1) for b in S.BAND_EDGES_BINS], "features": r.get("features"),
                    "clipping": r.get("edge_input_quality") == "CLIPPED"}
        snap = (self.svc.bridge.snapshot() or {}) if self.svc is not None else {}
        a = snap.get("audio")
        if not a or a.get("stale") or not a.get("valid"):
            return {"available": False, "mode": mode, "reason": "no fresh microphone summary from the device"}
        return {"available": True, "mode": mode, "origin": "PHYSICAL_SUMMARY", "waveform": None,
                "waveform_label": "No raw samples leave the device: a waveform or spectrogram cannot be drawn from summary measurements",
                "summary": {k: a.get(k) for k in ("rms", "dbfs", "peak", "crest_factor", "dominant_hz", "spectral_centroid_hz", "band_low_pct", "band_mid_pct", "band_high_pct", "clipping")},
                "relative_level_note": "dBFS is relative to digital full scale and uncalibrated: it is not dB SPL"}

    # ------------------------------------------------------------------ scenarios (host inference on synthetic input)
    def scenarios(self) -> Dict[str, Any]:
        return {"available": True, "scenarios": [{k: v for k, v in s.items() if k in ("id", "title", "note")} for s in SCENARIOS],
                "origin": "synthetic", "execution_source": "simulated_input",
                "label": "Controlled synthetic scenarios, scored by the host INT8 model. Hidden ground truth is never a model input."}

    @_safe
    def run_scenario(self, sid: str, n_windows: int = 60) -> Dict[str, Any]:
        sc = next((s for s in SCENARIOS if s["id"] == sid), None)
        if sc is None:
            return {"available": False, "reason": "unknown scenario", "execution_source": "unavailable"}
        s = synth.make_session(sc["seed"], sc["kind"], sc["severity"], sc["rpm_mode"], n_windows=n_windows, shift=bool(sc.get("shift")), onset=sc.get("onset"),
                               ramp=bool(sc.get("ramp")))
        eng = HostEdgeEngine(R.load(DEVICE_VERSION))
        series = []
        for i in range(len(s.rpm)):
            r = eng.process(s.words[i], float(s.rpm[i]), source="simulated_input", ts=float(i))
            series.append({"i": i, "rpm": round(float(s.rpm[i]), 1), "score": r["edge_anomaly_score"], "state": r["edge_anomaly_state"], "quality": r["edge_input_quality"],
                           "severity": r["edge_severity"], "vib_rms_g": round(float(s.vib[i, 0]), 4), "fault_present": bool(s.fault[i]), "nuisance": bool(s.nuisance[i])})
        pick = sorted({0, n_windows // 2, n_windows - 1})
        ex = []
        for i in pick:
            f, q = extract(s.words[i])
            ex.append({"i": i, "band_db": None if not np.isfinite(f).all() else [round(float(v), 2) for v in f[0, 8:]], "quality": S.QUALITY_NAMES[int(q[0])]})
        return {"available": True, "id": sid, "title": sc["title"], "note": sc["note"], "execution_source": "simulated_input", "origin": "synthetic",
                "model_version": DEVICE_VERSION, "series": series, "examples": ex, "advisory": ADVISORY,
                "ground_truth_note": "fault_present and nuisance are hidden labels used only to draw the shaded evidence; the model never sees them"}
