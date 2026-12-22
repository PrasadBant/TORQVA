"""Copilot model management: discovery, benchmark-driven mode assignment, resource readings, warm-up and per-request diagnostics.

* Nothing here is required for the motor, the telemetry or the control path; every call degrades to "unavailable" with a reason when Ollama is absent.
* Mode -> model assignments are read from ``config/copilot_models.json`` (written from the benchmark results, see docs/reports/copilot_bench/),
  not hard-coded; when the file or a model is missing the first installed model is used and the reason is reported.
* Resource numbers are real readings (psutil / nvidia-smi / Ollama /api/ps). A reading that cannot be taken is reported as unavailable, never estimated.
* Warm-up runs on a background thread started after application start, never inside service construction.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

from torqva.intelligence.snapshots import write_json_atomic

MODES = ("fast", "balanced", "deep")
# Generation limits per mode (context window, answer cap). Thinking is only requested where the benchmark showed a benefit and only for Qwen3.
PROFILES: Dict[str, Dict[str, Any]] = {
    # ALL modes use the same context window: Ollama reloads the model (about 6 s here) whenever num_ctx changes, so differing windows made every mode switch cost a reload (measured).
    # The modes differ in what is actually sent and allowed: documents retrieved, snippet size, conversation turns kept, and the answer cap.
    "fast": {"num_ctx": 4096, "num_predict": 200, "docs_k": 1, "doc_chars": 300, "history_n": 2, "think": False, "label": "Fast", "detail": "short answer, one document, last 2 turns"},
    "balanced": {"num_ctx": 4096, "num_predict": 320, "docs_k": 2, "doc_chars": 420, "history_n": 4, "think": False, "label": "Balanced", "detail": "standard answer, two documents, last 4 turns"},
    "deep": {"num_ctx": 4096, "num_predict": 560, "docs_k": 3, "doc_chars": 600, "history_n": 6, "think": False, "label": "Deep Analysis", "detail": "longer answer, three documents with longer excerpts, last 6 turns; Qwen3 thinking stays off (it used the whole answer budget on this laptop, see the benchmark)"},
}
DEFAULT_ASSIGNMENT = {"fast": "llama3.2:3b", "balanced": "llama3.2:3b", "deep": "llama3.2:3b"}


def _get(url: str, timeout: float = 0.75) -> Dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class ModelFitError(ValueError):
    """The selected model would not fit in memory. `fallback` is an installed model that does."""
    def __init__(self, message: str, fallback: Optional[str] = None):
        super().__init__(message)
        self.fallback = fallback


class ModelManager:
    GPU_TTL_S = 15.0

    def __init__(self, url: str, config_path: Path, state_path: Optional[Path] = None):
        self.url = url.rstrip("/")
        self.config_path = Path(config_path)
        self.state_path = Path(state_path) if state_path else None            # per-user selection; written only when the user changes it
        self._lock = threading.Lock()
        self.runs: Deque[Dict[str, Any]] = deque(maxlen=30)                   # recent per-request diagnostics
        self._res: Any = (0.0, {})
        self._gpu_res: Any = (0.0, None)
        self._gpu_refreshing: bool = False
        self._disc: Any = (0.0, {})
        self._state = self._load_state()

    # ------------------------------------------------------------------ configuration
    def config(self) -> Dict[str, Any]:
        try:
            c = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(c.get("assignment"), dict):
                return c
        except (OSError, ValueError):
            pass
        return {"assignment": dict(DEFAULT_ASSIGNMENT), "source": "built-in fallback (no benchmark config found)", "default": DEFAULT_ASSIGNMENT["balanced"]}

    def _load_state(self) -> Dict[str, Any]:
        try:
            st = json.loads(self.state_path.read_text(encoding="utf-8")) if self.state_path else {}
        except (OSError, ValueError):
            return {}
        return st if isinstance(st, dict) else {}                        # a damaged file means automatic selection

    # ------------------------------------------------------------------ resource-aware fit
    def _bench_row(self, model: str) -> Optional[Dict[str, Any]]:
        bdir = self.config_path.parent.parent / "docs" / "reports" / "copilot_bench"
        for f in sorted(bdir.glob(f"{model.replace(':', '-')}__*__heldout.json")) if bdir.exists() else []:
            if f.name.startswith("routed__"):
                continue
            try:
                return json.loads(f.read_text(encoding="utf-8"))["summary"]
            except (OSError, ValueError, KeyError):
                continue
        return None

    def fit(self, model: str) -> Dict[str, Any]:
        """Will this model run without starving the machine? level: ok | slow | too_large. Uses live free RAM and VRAM, the model's file size and, when one exists, its
        measured benchmark speed. An estimate from file size alone is labelled as such. The measured resident/file ratio on this laptop was 1.12-1.39 (see the benchmark)."""
        d = self.discover()
        m = next((x for x in d.get("models", []) if x["name"] == model), None)
        if m is None:
            return {"level": "unknown", "reason": f"{model} is not installed", "estimated": True}
        res = self.resources(max_age_s=30.0)                                                    # memory moves slowly; a fresh nvidia-smi call per question cost ~110 ms
        need = (m.get("resident_mb") or m["size_mb"] * 1.4)
        # Other loaded models are unloaded before this one is loaded (one slot), so the memory they hold counts as available.
        held_vram = sum((x.get("vram_mb") or 0) for x in d["models"] if x.get("loaded") and x["name"] != model)
        held_ram = sum(max(0, (x.get("resident_mb") or 0) - (x.get("vram_mb") or 0)) for x in d["models"] if x.get("loaded") and x["name"] != model)
        vram_free = (res["vram_total_mb"] - res["vram_used_mb"] + held_vram) if res.get("vram_total_mb") is not None and res.get("vram_used_mb") is not None else None
        ram_free = None if res.get("ram_available_mb") is None else res["ram_available_mb"] + held_ram
        if m.get("loaded"):
            return {"level": "ok", "reason": "already loaded", "estimated": False}
        if vram_free is None or ram_free is None:
            return {"level": "unknown", "reason": "free RAM or VRAM cannot be read, so the fit is not assessed", "estimated": True}
        on_gpu = min(need, max(0.0, vram_free * 0.6))                                          # 40 % of VRAM is left for the display and the KV cache
        on_cpu = max(0.0, need - on_gpu)
        b = self._bench_row(model)
        measured = f" Measured on this machine: {b['tokens_per_s_median']} tokens/s, {b['warm_total_s']['median']} s per answer." if b and b.get("tokens_per_s_median") and (b.get("warm_total_s") or {}).get("median") else ""
        if on_cpu > ram_free * 0.7:
            return {"level": "too_large", "estimated": not b, "need_mb": round(need), "ram_free_mb": round(ram_free), "on_cpu_mb": round(on_cpu),
                    "reason": f"needs about {need / 1024:.1f} GB, of which {on_cpu / 1024:.1f} GB would sit in system RAM; only {ram_free / 1024:.1f} GB is free, so the system would page and the whole computer slow down.{measured}"}
        measured_median = ((b or {}).get("warm_total_s") or {}).get("median")
        # A measured speed decides when one exists (llama3.2:3b spills ~15 % to the CPU yet answers in 2 s); the spill fraction is only a guess for an unmeasured model.
        if (measured_median is not None and measured_median > 10) or (measured_median is None and on_cpu > 0.35 * need):
            return {"level": "slow", "estimated": not b, "need_mb": round(need), "ram_free_mb": round(ram_free), "on_cpu_mb": round(on_cpu),
                    "reason": f"will run partly on the CPU ({on_cpu / 1024:.1f} GB of {need / 1024:.1f} GB), so answers are slower.{measured}"}
        return {"level": "ok", "estimated": not b, "need_mb": round(need), "ram_free_mb": round(ram_free), "on_cpu_mb": round(on_cpu), "reason": "fits in memory" + (f".{measured}" if measured else "")}

    def fallback_for(self, model: str) -> Optional[str]:
        """An installed model that fits, preferring the benchmark-assigned one."""
        cfg = self.config()
        installed = [m["name"] for m in self.discover().get("models", [])]
        order = [c for c in dict.fromkeys([cfg.get("default"), *cfg["assignment"].values(), *installed]) if c and c != model and c in installed]
        for levels in (("ok", "unknown"), ("slow",)):                                       # a model that fully fits first, a slower one only if nothing else is usable
            for cand in order:
                if self.fit(cand)["level"] in levels:
                    return cand
        return None

    def keep_alive(self, model: str) -> str:
        """How long Ollama keeps the model resident after an answer: a model that spills to the CPU is released quickly so it does not keep the machine's RAM."""
        return {"ok": "10m", "unknown": "5m"}.get(self.fit(model)["level"], "1m")

    def select(self, model: Optional[str], mode: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
        """Persist the user's choice. model=None or 'auto' returns to automatic selection. Only an installed model is accepted. A model that would not fit in memory is refused
        with the reason and a suitable fallback unless `force` (an explicit 'use anyway'); a slow one is accepted with a warning."""
        d = self.discover(max_age_s=0)
        warning = None
        if model not in (None, "auto") and model not in [m["name"] for m in d.get("models", [])]:
            raise ValueError(f"model {model} is not installed (installed: {', '.join(m['name'] for m in d.get('models', [])) or 'none'})")
        if mode is not None and mode not in MODES:
            raise ValueError(f"unknown mode {mode}")
        if model not in (None, "auto"):
            f = self.fit(model)
            if f["level"] == "too_large" and not force:
                alt = self.fallback_for(model)
                raise ModelFitError(f"{model} {f['reason']}" + (f" Suggested instead: {alt}." if alt else ""), alt)
            if f["level"] in ("too_large", "slow"):
                warning = f"{model} {f['reason']}"
        with self._lock:
            if mode is not None:
                self._state["mode"] = mode
            if model is not None or mode is None:
                self._state["model"] = None if model in (None, "auto") else model
                self._state["forced"] = bool(force and model not in (None, "auto"))
            if self.state_path and not write_json_atomic(self.state_path, self._state, prefix="copilot_selection_"):
                warning = " ".join(filter(None, [warning, "The choice could not be saved: it applies until the application restarts."]))
        return {**self.selection(), "warning": warning}

    def selection(self) -> Dict[str, Any]:
        return {"model": self._state.get("model"), "mode": self._state.get("mode", "balanced"), "auto": not self._state.get("model"), "forced": bool(self._state.get("forced"))}

    # ------------------------------------------------------------------ discovery
    def discover(self, max_age_s: float = 5.0) -> Dict[str, Any]:
        at, d = self._disc
        if d and (max_age_s > 0 or at > time.time() + 60.0):
            ttl = max_age_s if d.get("connected") else max(max_age_s, 15.0)
            if at > time.time() + 60.0 or time.time() - at < ttl:
                return d
        out: Dict[str, Any] = {"connected": False, "models": [], "loaded": [], "ollama_version": None, "reason": None}
        try:
            tags = _get(self.url + "/api/tags")
            ps = _get(self.url + "/api/ps").get("models", [])
            try:
                out["ollama_version"] = _get(self.url + "/api/version").get("version")
            except Exception:                                                                        # noqa: BLE001
                pass
            loaded = {m.get("name"): m for m in ps}
            out["connected"] = True
            out["models"] = [{"name": m.get("name"), "size_mb": round((m.get("size") or 0) / 2**20), "family": (m.get("details") or {}).get("family"),
                              "parameters": (m.get("details") or {}).get("parameter_size"), "quantization": (m.get("details") or {}).get("quantization_level"),
                              "loaded": m.get("name") in loaded,
                              "vram_mb": round((loaded[m["name"]].get("size_vram") or 0) / 2**20) if m.get("name") in loaded else None,
                              "resident_mb": round((loaded[m["name"]].get("size") or 0) / 2**20) if m.get("name") in loaded else None}
                             for m in tags.get("models", [])]
            out["loaded"] = [m["name"] for m in out["models"] if m["loaded"]]
        except Exception as e:                                                                       # noqa: BLE001
            out["reason"] = f"Ollama not reachable at {self.url} ({type(e).__name__})"
        self._disc = (time.time(), out)
        return out

    def resolve(self, mode: Optional[str] = None, requested: Optional[str] = None) -> Dict[str, Any]:
        """The model to use now: an explicit request, else the user's selection, else the benchmark assignment for the mode; falls back to an installed model and says why."""
        d = self.discover()
        mode = mode if mode in MODES else self._state.get("mode", "balanced")
        installed = [m["name"] for m in d.get("models", [])]
        cfg = self.config()
        want = requested or self._state.get("model") or cfg["assignment"].get(mode) or cfg.get("default")
        if not d["connected"]:
            return {"model": want, "mode": mode, "available": False, "reason": d["reason"], "fallback_from": None}
        if want in installed:
            f = self.fit(want)
            if f["level"] == "too_large" and not (self._state.get("forced") and want == self._state.get("model")):      # never load what would starve the machine, unless the user insisted
                alt = self.fallback_for(want)
                if alt:
                    return {"model": alt, "mode": mode, "available": True, "fallback_from": want, "reason": f"{want} {f['reason']} Using {alt} instead."}
            return {"model": want, "mode": mode, "available": True, "reason": None, "fallback_from": None}
        alt = next((m for m in [cfg.get("default"), *cfg["assignment"].values(), *installed] if m in installed), None)
        return {"model": alt, "mode": mode, "available": alt is not None, "fallback_from": want,
                "reason": f"model {want} is not installed; using {alt}" if alt else "no model is installed"}

    def profile(self, mode: str, model: str) -> Dict[str, Any]:
        p = dict(PROFILES.get(mode, PROFILES["balanced"]))
        if not str(model).startswith("qwen3"):
            p["think"] = None                                                                         # the parameter is only meaningful for Qwen3
        return p

    # ------------------------------------------------------------------ resources (real readings only)
    def _probe_gpu(self) -> None:
        gpu_data: Dict[str, Any] = {}
        try:
            o = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3,
            ).stdout.strip().splitlines()[0]
            n, u, mu, mt = [x.strip() for x in o.split(",")]
            gpu_data = {"gpu_name": n, "gpu_util_pct": float(u), "vram_used_mb": float(mu), "vram_total_mb": float(mt)}
        except Exception:                                                                             # noqa: BLE001
            gpu_data = {"note": "nvidia-smi not available: GPU utilisation and VRAM unavailable"}
        finally:
            with self._lock:
                self._gpu_res = (time.time(), gpu_data)
                self._gpu_refreshing = False

    def _refresh_gpu_async(self) -> None:
        with self._lock:
            if self._gpu_refreshing:
                return
            self._gpu_refreshing = True
        threading.Thread(target=self._probe_gpu, name="copilot-gpu-probe", daemon=True).start()

    def resources(self, max_age_s: float = 15.0) -> Dict[str, Any]:
        at, r = self._res
        gpu_at, gpu_data = self._gpu_res
        now = time.time()
        if r and (now - at) < max_age_s and not (gpu_at > at):
            return r
        out: Dict[str, Any] = {"cpu_pct": None, "ram_used_mb": None, "ram_total_mb": None, "ram_available_mb": None, "gpu_name": None, "gpu_util_pct": None, "vram_used_mb": None, "vram_total_mb": None, "notes": []}
        try:
            import psutil                                                                             # type: ignore
            vm = psutil.virtual_memory()
            out.update(cpu_pct=psutil.cpu_percent(interval=None), ram_used_mb=round(vm.used / 2**20), ram_total_mb=round(vm.total / 2**20), ram_available_mb=round(vm.available / 2**20))
        except Exception:                                                                             # noqa: BLE001
            out["notes"].append("psutil not available: CPU and RAM unavailable")
        if gpu_data is None or (now - gpu_at) >= self.GPU_TTL_S:
            self._refresh_gpu_async()
        if gpu_data:
            if "gpu_name" in gpu_data:
                out.update(gpu_data)
            elif gpu_data.get("note"):
                out["notes"].append(gpu_data["note"])
        else:
            out["notes"].append("nvidia-smi probe running in background")
        if gpu_data is not None:
            self._res = (now, out)
        return out

    # ------------------------------------------------------------------ warm-up and unload (never blocks the caller)
    def warm_async(self, model: str, keep_alive: Optional[str] = None) -> None:
        """Load a model in the background. Other loaded models are unloaded first (one slot, 4 GB of VRAM), and a model that does not fit is not loaded at all."""
        def run():
            try:
                if self.fit(model)["level"] == "too_large" and not self._state.get("forced"):
                    return
                for other in [m["name"] for m in self.discover(max_age_s=0).get("models", []) if m.get("loaded") and m["name"] != model]:
                    self.unload(other)
                body = {"model": model, "prompt": "", "keep_alive": keep_alive or self.keep_alive(model)}
                req = urllib.request.Request(self.url + "/api/generate", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=120).read()
            except Exception:                                                                         # noqa: BLE001
                pass
        threading.Thread(target=run, name="copilot-warmup", daemon=True).start()

    def unload(self, model: str) -> bool:
        try:
            body = {"model": model, "prompt": "", "keep_alive": 0}
            req = urllib.request.Request(self.url + "/api/generate", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=20).read()
            self._disc = (0.0, {})
            return True
        except Exception:                                                                             # noqa: BLE001
            return False

    # ------------------------------------------------------------------ per-request diagnostics
    def record(self, model: str, mode: str, done: Dict[str, Any], first_token_s: Optional[float], wall_s: float) -> None:
        ns = 1e9
        ev, dur = done.get("eval_count") or 0, done.get("eval_duration") or 0
        self.runs.append({"at": round(time.time()), "model": model, "mode": mode, "first_token_s": None if first_token_s is None else round(first_token_s, 3), "total_s": round(wall_s, 3),
                          "load_s": round((done.get("load_duration") or 0) / ns, 3), "prompt_eval_s": round((done.get("prompt_eval_duration") or 0) / ns, 3),
                          "prompt_tokens": done.get("prompt_eval_count"), "gen_tokens": ev, "tokens_per_s": round(ev / (dur / ns), 1) if ev and dur else None})

    def diagnostics(self) -> Dict[str, Any]:
        runs: List[Dict[str, Any]] = list(self.runs)
        d = self.discover()
        bench: List[Dict[str, Any]] = []
        bdir = self.config_path.parent.parent / "docs" / "reports" / "copilot_bench"
        for f in sorted(bdir.glob("*__heldout.json")) if bdir.exists() else []:
            if f.name.startswith("routed__"):                                             # routed results measure the whole pipeline; this table is the raw model alone
                continue
            try:
                s = json.loads(f.read_text(encoding="utf-8"))["summary"]
                bench.append({k: s.get(k) for k in ("model", "think", "pass", "n", "hallucinations", "cold", "warm_first_answer_s", "warm_total_s", "tokens_per_s_median", "placement")})
            except (OSError, ValueError, KeyError):
                continue
        return {"ollama": {k: d.get(k) for k in ("connected", "ollama_version", "reason")}, "models": [{**m, "fit": self.fit(m["name"])} for m in d["models"]], "resources": self.resources(), "recent_runs": runs[-10:],
                "last_run": runs[-1] if runs else None, "benchmark": bench, "selection": self.selection(), "config": self.config()}
