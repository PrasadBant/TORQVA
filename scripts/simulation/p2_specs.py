"""Dataset specs of the Phase 2 AI/ML data work (SIMULATED data only). One registry so every script and the frozen-suite manifest use the same definitions.

RC_*    root-cause datasets: the Baseline 2 spec on fresh seeds; the R30 twin of an R300 dataset has the identical plan and seeds, only the duty ramp
        differs (30 %/s, the physics-2.0.0 value, against the deployed firmware's 300 %/s), so the pair is a paired ramp contrast.
PILOT   the learning-curve dataset (diverse spec, own seeds): sizes are chosen on it before the frozen suite is generated.
suite_specs(n_train)  the five roles of benchmark suite v1: train, val, cal, test (in-distribution, unseen motor configurations and seeds) and ood.
"""
from typing import Any, Dict

LEGACY_LIKE = {"n_experiments": 200, "duration_s": 300, "recovery_fraction": 0.4, "noise_profiles": {"nominal": 1.0, "noisy": 2.0}}

RC: Dict[str, Dict[str, Any]] = {
    "RC_300_a": {**LEGACY_LIKE, "base_seed": 31001},
    "RC_300_b": {**LEGACY_LIKE, "base_seed": 31002},
    "RC_30_a": {**LEGACY_LIKE, "base_seed": 31001, "ramp_pct_per_s": 30.0},
    "RC_30_b": {**LEGACY_LIKE, "base_seed": 31002, "ramp_pct_per_s": 30.0},
}

TRAIN_CLASSES = ("rotor_imbalance", "mechanical_looseness", "excess_friction", "cooling_degradation", "supply_fluctuation", "sensor_drift", "bearing_degradation")
# in-distribution motor-parameter ranges (multipliers of the engine defaults) and the shifted ranges used for the OOD role (disjoint from them)
MOTOR_IN = {"ra_ohm": [0.9, 1.1], "ke_v_per_krpm": [0.95, 1.05], "viscous_b": [0.8, 1.3], "coulomb_nm": [0.8, 1.3], "r_th_c_per_w": [0.85, 1.15],
            "c_th_j_per_c": [0.85, 1.15], "inertia_kg_m2": [0.9, 1.1], "supply_path_ohm": [0.9, 1.1]}
MOTOR_OOD = {"ra_ohm": [1.15, 1.35], "ke_v_per_krpm": [0.85, 0.93], "viscous_b": [1.4, 1.7], "coulomb_nm": [1.4, 1.7], "r_th_c_per_w": [1.2, 1.4],
             "c_th_j_per_c": [0.7, 0.82], "inertia_kg_m2": [1.15, 1.4], "supply_path_ohm": [1.15, 1.35]}
PROFILES_IN = {"steady": 0.4, "speed_steps": 0.2, "stop_restart": 0.2, "load_steps": 0.2}
PROFILES_OOD = {"accel_decel": 0.5, "start_open_loop": 0.5}
OOD_CLASSES = ("shaft_misalignment", "thermal_degradation", "mechanical_overload", "sensor_dropout", "sensor_frozen", "rotor_imbalance")

DIVERSE = {"duration_s": 300, "speed_range": [500.0, 1750.0], "load_range": [0.0, 0.03], "ambient_range": [18.0, 28.0], "severity_range": [0.15, 0.9],
           "noise_profiles": {"quiet": 0.6, "nominal": 1.0, "noisy": 2.0}, "recovery_fraction": 0.3, "fault_classes": list(TRAIN_CLASSES),
           "engine_param_ranges": MOTOR_IN, "n_motor_configs": 8, "operating_profiles": PROFILES_IN, "stratify_conditions": True,
           "intermittent_fraction": 0.15, "simultaneous_fraction": 0.1, "progressive_fraction": 0.2, "disturbance_fraction": 0.1, "onset_range": [0.15, 0.55],
           "extra_features": True, "split_fractions": [1.0, 0.0, 0.0]}

PILOT = {**DIVERSE, "n_experiments": 800, "base_seed": 32001, "config_seed": 32001, "split_fractions": [0.75, 0.25, 0.0]}


OOD_OPERATING = {"speed_range": [250.0, 480.0], "load_range": [0.032, 0.040], "ambient_range": [30.0, 42.0], "operating_profiles": PROFILES_OOD}


def suite_specs(n_train: int, n_val: int = 200, n_cal: int = 200, n_test: int = 400, n_ood: int = 150) -> Dict[str, Dict[str, Any]]:
    """Every role is its own dataset with its own base seed AND its own motor-configuration seed, so motor configurations are never shared between roles.
    The OOD challenge is split into three single-axis roles and one combined role so a final failure can be attributed:
    ood_motor (unseen motor-parameter ranges), ood_operating (unseen speed / load / ambient ranges and operating profiles), ood_faults (unseen fault kinds and
    simultaneous faults), ood (all three together)."""
    base = {**DIVERSE}
    ood = {**base, "n_experiments": n_ood}
    return {
        "train": {**base, "n_experiments": n_train, "base_seed": 41001, "config_seed": 41001},
        "val": {**base, "n_experiments": n_val, "base_seed": 41002, "config_seed": 41002},
        "cal": {**base, "n_experiments": n_cal, "base_seed": 41003, "config_seed": 41003},
        "test": {**base, "n_experiments": n_test, "base_seed": 41004, "config_seed": 41004},
        "ood_motor": {**ood, "base_seed": 41005, "config_seed": 41005, "engine_param_ranges": MOTOR_OOD, "n_motor_configs": 6},
        "ood_operating": {**ood, "base_seed": 41006, "config_seed": 41006, **OOD_OPERATING},
        "ood_faults": {**ood, "base_seed": 41007, "config_seed": 41007, "fault_classes": list(OOD_CLASSES), "simultaneous_fraction": 0.3},
        "ood": {**ood, "base_seed": 41008, "config_seed": 41008, "fault_classes": list(OOD_CLASSES), "engine_param_ranges": MOTOR_OOD, "n_motor_configs": 6,
                "simultaneous_fraction": 0.3, **OOD_OPERATING},
    }
