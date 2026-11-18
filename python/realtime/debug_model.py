"""Model wrapper for debugging: records what the Engine scored and explains each score.

Scoring is unchanged: DebugModel only overrides vector() and score() to call the parent and keep a
copy of the inputs and outputs. explain() splits a score into exact per-feature and per-PC terms.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from aerosense_model import DEFAULT, Model

CLIP = 50.0


@dataclass(frozen=True)
class Explanation:
    score: float
    z: np.ndarray             # standardized feature values (clipped like the model)
    contrib: np.ndarray       # signed per-feature terms, sum == score
    pc_contrib: np.ndarray    # signed per-PC terms, sum == score
    clipped: np.ndarray       # bool per feature, |z| hit the clip


@dataclass(frozen=True)
class ScoredWindow:
    features: dict            # name -> raw value as computed (NaN if not computable)
    x: np.ndarray             # row given to the model (NaNs replaced by the training mean)
    filled: list              # feature names that were missing / NaN
    explanation: Explanation


class DebugModel(Model):
    def __init__(self, name: str = DEFAULT):
        super().__init__(name)
        c = self.a["pca_components"][:self.n_pc]
        self.n_pc_used = len(c)
        self._c = c
        # Mahalanobis centre mapped back to standardized-feature space (PCA rows are orthonormal).
        self._z_loc = self.a["lw_location"] @ c
        self._pending: list[tuple[dict, np.ndarray, list]] = []
        self.last: list[ScoredWindow] = []

    def vector(self, feats: dict) -> tuple[np.ndarray, int]:
        x, n_filled = super().vector(feats)
        filled = [n for n in self.features if not np.isfinite(feats.get(n, np.nan))]
        self._pending.append((dict(feats), x.copy(), filled))
        return x, n_filled

    def score(self, X: np.ndarray) -> np.ndarray:
        s = super().score(X)
        rows = self._pending[-len(np.atleast_2d(X)):]
        self._pending.clear()
        self.last = [ScoredWindow(f, x, filled, self.explain(x)) for f, x, filled in rows]
        return s

    def take(self) -> list[ScoredWindow]:
        out, self.last = self.last, []
        return out

    def explain(self, x: np.ndarray) -> Explanation:
        a = self.a
        z = np.clip((x - a["scaler_mean"]) / a["scaler_scale"], -CLIP, CLIP)
        zc = z - a["pca_mean"]
        d = zc @ self._c.T - a["lw_location"]
        pd_ = a["lw_precision"] @ d
        contrib = (zc - self._z_loc) * (self._c.T @ pd_)
        return Explanation(score=float(d @ pd_), z=z, contrib=contrib, pc_contrib=d * pd_,
                           clipped=np.abs(z) >= CLIP)
