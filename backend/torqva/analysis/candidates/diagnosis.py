"""Phase 2 fault-diagnosis candidates (SIMULATION only). A diagnosis is conditional on an alarm episode raised by the detector; evidence is the signed per-feature
z-vector of the flagged windows in the first CLASSIFY_WINDOW_S seconds of the episode (the same evidence unit as the shipped HypothesisModel).

HypothesisGaussian    class-conditional Gaussians over z (diagonal = the shipped form; `full` = shrunk full covariance), per-window log-likelihood averaged over the
                      evidence windows (effective count capped), temperature-scaled softmax, prior-weighted.
Outcomes (never forced): "confident" (top_p and margin above the gates), "ambiguous" (evidence present, gates not met), "unknown" (best class likelihood below the
                      out-of-distribution floor: the evidence resembles no learned class), "insufficient" (fewer than MIN_Z flagged windows: decided=False).
Calibration: temperature and the OOD floor are set on the `cal` split from its labelled events; gates are fixed constants (0.7, 0.3, the shipped values).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from torqva.analysis import sim_evaluation as se
from torqva.analysis.hypotheses import HYPS
from torqva.analysis.candidates.anomaly import RobustRegimeCandidate

CLIP = 30.0


def _events_with_z(cand: RobustRegimeCandidate, split) -> List[Dict[str, Any]]:
    """Single-event, single-hypothesis experiments of `split`: the flagged-window z-vectors during the event (same selection rule as fit_from_dataset)."""
    rows = split.rows()
    gt_all = se._label_index(split.labels())
    out = []
    for e in split.ids:
        gt = gt_all.get(e, {})
        evs = se._events(sorted(gt), gt, max(gt) if gt else 0.0)
        ev = next((x for x in evs if len(x["hyps"]) == 1 and not x["unmapped"]), None) if len(evs) == 1 else None
        if ev is None:
            continue
        flags, _, aux = cand.detect(rows[e])
        t = aux["t"]
        idx = [i for i in range(len(flags)) if flags[i] and ev["onset"] <= t[i] - t[0] + rows[e][0]["t"] <= ev["end"]]
        out.append({"hyp": ev["hyps"][0], "z": [aux["Z"][i] for i in idx if np.isfinite(aux["Z"][i]).all()], "exp": e})
    return out


class DiagnosisCandidate(RobustRegimeCandidate):
    def __init__(self, *, full: bool = True, shrink_cov: float = 0.2, max_eff: int = 8, p_conf: float = 0.7, margin: float = 0.3, min_z: int = 8,
                 ood_q: Optional[float] = 0.05, cal_temperature: bool = True, classify_window_s: float = 45.0, tag: str = "", **kw):
        kw.setdefault("noise", True)
        super().__init__(tag=tag or f"p2:diag:full={int(full)}:ood={ood_q}", **kw)
        self.full, self.shrink_cov, self.max_eff, self.p_conf, self.margin, self.min_z = full, shrink_cov, max_eff, p_conf, margin, min_z
        self.ood_q, self.cal_temperature, self.win_s = ood_q, cal_temperature, classify_window_s
        self.cls: Dict[str, Dict[str, Any]] = {}
        self.T, self.ood_floor = 1.0, -np.inf

    # ---- class model
    def fit(self, train, val=None):
        info = super().fit(train, val)
        by: Dict[str, List[np.ndarray]] = {}
        n_ev = 0
        for ev in _events_with_z(self, train):
            n_ev += 1
            by.setdefault(ev["hyp"], []).extend(ev["z"][-20:])
        self.cls = {}
        for h, zs in by.items():
            if len(zs) < 5:
                continue
            Z = np.clip(np.vstack(zs), -CLIP, CLIP)
            mu = Z.mean(axis=0)
            if self.full:
                S = np.cov(Z, rowvar=False)
                d = np.maximum(np.diag(S), 1.0)
                S = (1 - self.shrink_cov) * S + self.shrink_cov * np.diag(d) + 1e-6 * np.eye(S.shape[0])
                S = S + np.eye(S.shape[0]) * 1.0 * 0.0
                var = None
            else:
                S, var = None, Z.var(axis=0) + 1.0
            self.cls[h] = {"mu": mu, "S": S, "var": var, "n": len(zs)}
            if S is not None:
                self.cls[h]["prec"], self.cls[h]["logdet"] = np.linalg.inv(S), float(np.linalg.slogdet(S)[1])
        self.info.update({"train_events": n_ev, "class_samples": {h: c["n"] for h, c in self.cls.items()}, "classes_without_enough_samples": sorted({h.value for h in HYPS} - set(self.cls))})
        return self.info

    def _ll(self, h: str, Z: np.ndarray) -> np.ndarray:
        c = self.cls[h]
        D = np.clip(Z, -CLIP, CLIP) - c["mu"]
        if c["S"] is not None:
            return -0.5 * (np.einsum("ij,jk,ik->i", D, c["prec"], D) + c["logdet"])
        return -0.5 * np.sum(D ** 2 / c["var"] + np.log(c["var"]), axis=1)

    def _mean_ll(self, Z: np.ndarray) -> Dict[str, float]:
        return {h: float(self._ll(h, Z).mean()) for h in self.cls}

    def _post(self, Z: np.ndarray) -> Dict[str, float]:
        hs = list(self.cls)
        ll = np.array([self._mean_ll(Z)[h] for h in hs])
        n_eff = min(len(Z), self.max_eff)
        lp = n_eff * ll / self.T
        lp -= lp.max()
        p = np.exp(lp)
        p /= p.sum()
        return dict(zip(hs, map(float, p)))

    # ---- calibration on cal events: temperature by NLL, OOD floor as a quantile of known-class events' best likelihood
    def calibrate(self, cal):
        info = super().calibrate(cal) or {}
        evs = [e for e in _events_with_z(self, cal) if len(e["z"]) >= self.min_z and e["hyp"] in self.cls]
        if self.cal_temperature and evs:
            best = (None, np.inf)
            for T in (1, 2, 4, 8, 16, 32, 64, 128):
                self.T = float(T)
                nll = np.mean([-np.log(max(self._post(np.vstack(e["z"][-15:]))[e["hyp"]], 1e-9)) for e in evs])
                if nll < best[1] - 1e-12:
                    best = (float(T), float(nll))
            self.T = best[0]
            info["temperature"], info["cal_nll"] = best
        if self.ood_q is not None and evs:
            top = [max(self._mean_ll(np.vstack(e["z"][-15:])).values()) for e in evs]
            self.ood_floor = float(np.quantile(top, self.ood_q))
            info["ood_floor"] = self.ood_floor
        info["cal_events_used"] = len(evs)
        return info

    # ---- classify one alarm episode
    def classify(self, rows, flags, scores, aux, episode):
        if not self.cls:
            return None
        t = aux["t"]
        stop = episode.normal if episode.normal is not None else len(flags)
        idx = [i for i in range(episode.start, stop) if flags[i] and t[i] - t[episode.start] <= self.win_s and np.isfinite(aux["Z"][i]).all()][-15:]
        if len(idx) < self.min_z:
            return {"decided": False, "n_z": len(idx), "label": "insufficient"}
        Z = np.vstack([aux["Z"][i] for i in idx])
        post = self._post(Z)
        ranked = sorted(post.items(), key=lambda kv: kv[1], reverse=True)
        top, tp = ranked[0]
        marg = tp - (ranked[1][1] if len(ranked) > 1 else 0.0)
        if max(self._mean_ll(Z).values()) < self.ood_floor:
            label = "unknown"
        else:
            label = "confident" if (tp >= self.p_conf and marg >= self.margin) else "ambiguous"
        return {"decided": True, "n_z": len(idx), "top": top, "top_p": tp, "label": label, "ranked": [h for h, _ in ranked[:2]], "probs": post}
