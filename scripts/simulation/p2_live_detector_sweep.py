"""Live-path sweep (dev seeds 70000+): healthy scenario runs and single-fault runs through the real SimulationService, auto-approve ON (the Simulation
default). Counts flagged windows, incidents opened and whether the pipeline changed the motor's speed. Truth is only the scenario construction."""
import os, sys, json, tempfile, time
from pathlib import Path
tmp = Path(tempfile.mkdtemp(prefix="p2sweep_"))
os.environ["PYTEST_CURRENT_TEST"] = "probe"; os.environ["TORQVA_AUTOCONNECT"] = "0"
os.environ["TORQVA_DEVICE_KEYS_FILE"] = str(tmp / "k.json"); os.environ["TORQVA_DEVICE_CONFIG_FILE"] = str(tmp / "d.json"); os.environ["TORQVA_SIM_DATASETS_DIR"] = str(tmp / "ds")
sys.path.insert(0, sys.argv[1])
from torqva.service import SimulationService
svc = SimulationService(store=str(tmp / "s.db"))
t0 = time.time(); svc._models_for("bench_12v", supply_v=12.0); fit_s = time.time() - t0
res = {"fit_wall_s": round(fit_s, 1), "healthy": [], "faults": []}
seed = 70000
for rpm in (700, 900, 1100, 1300, 1500, 1700):
    for k in range(3):
        seed += 1
        sc = {"schema": "torqva.sim.scenario/1", "id": f"h{seed}", "name": "h", "engine": "bench_12v", "seed": seed, "duration_s": 600, "initial": {},
              "stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": rpm}], "faults": [], "comms": {"latency_s": 0.0, "loss_rate": 0.0}}
        svc.load_scenario(sc, hardware_like_approval=False)
        while svc.orch.now < 599:
            svc.step(1)
        o = svc.orch; sc_ = [s for s in o.scores if s.value is not None and s.threshold]
        res["healthy"].append({"rpm": rpm, "seed": seed, "flagged": int(sum(s.anomalous for s in sc_)), "scored": len(sc_),
                               "incidents": len(o.incidents_done) + (1 if o.inc else 0), "final_rpm": round(o.buf[-1].rpm)})
for kind in ("rotor_imbalance", "bearing_degradation", "excess_friction", "cooling_degradation", "shaft_misalignment"):
    for rpm in (1000, 1500):
        seed += 1
        sc = {"schema": "torqva.sim.scenario/1", "id": f"f{seed}", "name": "f", "engine": "bench_12v", "seed": seed, "duration_s": 500, "initial": {},
              "stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": rpm}], "faults": [{"kind": kind, "severity": 0.6, "start_s": 200, "ramp_s": 10}],
              "comms": {"latency_s": 0.0, "loss_rate": 0.0}}
        try:
            svc.load_scenario(sc, hardware_like_approval=False)
        except Exception as e:
            res["faults"].append({"kind": kind, "rpm": rpm, "error": str(e)[:120]}); continue
        while svc.orch.now < 499:
            svc.step(1)
        o = svc.orch
        post = [(w, s) for w, s in zip(o.buf, o.scores) if w.t >= 200 and s.value is not None and s.threshold]
        pre = [(w, s) for w, s in zip(o.buf, o.scores) if w.t < 200 and s.value is not None and s.threshold]
        first = next((w.t for w, s in post if s.anomalous), None)
        res["faults"].append({"kind": kind, "rpm": rpm, "seed": seed, "pre_flagged": int(sum(s.anomalous for _, s in pre)), "pre_scored": len(pre),
                              "post_flagged": int(sum(s.anomalous for _, s in post)), "post_scored": len(post),
                              "first_flag_after_onset_s": None if first is None else round(first - 200, 1), "incidents": len(o.incidents_done) + (1 if o.inc else 0)})
print(json.dumps(res))
