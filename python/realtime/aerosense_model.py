"""Load the exported AeroSense detector and score feature rows. numpy only, no sklearn.

Model files (models/<name>.npz + .json) are written by export_realtime_model.py in
Capstone-UAV/ML-diagnostics. The .json holds the feature order, cutoff and settings.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

MODELS = Path(__file__).resolve().parent / "models"
DEFAULT = "aerosense_r2_v1"


class Model:
    def __init__(self, name: str = DEFAULT):
        self.meta = json.loads((MODELS / f"{name}.json").read_text())
        a = np.load(MODELS / f"{name}.npz")
        self.a = {k: a[k] for k in a.files}
        self.features: list[str] = self.meta["features"]
        self.cutoff: float = self.meta["cutoff"]
        self.n_pc: int = self.meta["n_pc"]

    def vector(self, feats: dict) -> np.ndarray:
        """Feature dict -> row in training order. A missing or NaN value is set to the training mean
        (z = 0), so it does not push the score either way; how many were filled is returned too."""
        x = np.array([feats.get(c, np.nan) for c in self.features], dtype=float)
        bad = ~np.isfinite(x)
        x[bad] = self.a["scaler_mean"][bad]
        return x, int(bad.sum())

    def score(self, X: np.ndarray) -> np.ndarray:
        """Squared Mahalanobis distance from healthy. Higher = less like healthy training data."""
        X = np.atleast_2d(X)
        Z = np.clip((X - self.a["scaler_mean"]) / self.a["scaler_scale"], -50, 50)
        P = ((Z - self.a["pca_mean"]) @ self.a["pca_components"].T)[:, :self.n_pc]
        d = P - self.a["lw_location"]
        return np.einsum("ij,jk,ik->i", d, self.a["lw_precision"], d)
