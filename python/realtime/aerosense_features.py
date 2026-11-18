"""Features for one segment (one throttle condition): own-arm mic + accel x, y, z.

Copied from Capstone-UAV/ML-diagnostics R2_modeling/features.py (branch feature/r2-modeling)
so the live detector computes exactly what the model was trained on. If you change one copy,
change the other and re-export the model.

Shaft rate per segment = mic blade-pass peak (180 to 450 Hz) / 3. The accel channels of the
same condition reuse the mic estimate.
"""
from __future__ import annotations

import numpy as np
from scipy import signal, stats

MIC_FS = 5000.0
ACC_FS = 2000.0
N_BLADES = 3

ORDERS_MIC = [0.5, 1, 2, 3, 4, 5, 6, 9, 12]
ORDERS_ACC = [0.5, 1, 2, 3, 4, 5, 6]
BANDS_MIC = [(20, 200), (200, 500), (500, 1000), (1000, 1500), (1500, 2500)]
BANDS_ACC = [(5, 100), (100, 250), (250, 500), (500, 750), (750, 1000)]


def _psd(x, fs, nper):
    nper = min(nper, len(x))
    return signal.welch(x - x.mean(), fs=fs, nperseg=nper, noverlap=nper // 2)


def blade_pass_peak(mic: np.ndarray) -> tuple[float, float]:
    """(shaft rate Hz, peak prominence) from the mic blade-pass peak in 180 to 450 Hz.
    Prominence = peak power / median power in that band; low means no motor tone."""
    f, p = _psd(mic, MIC_FS, 8192)
    s = np.where((f >= 180) & (f <= 450))[0]
    i = s[np.argmax(p[s])]
    if 0 < i < len(p) - 1:  # parabolic peak interpolation on log power
        a, b, c = np.log(p[i - 1: i + 2])
        d = 0.5 * (a - c) / (a - 2 * b + c)
    else:
        d = 0.0
    prom = float(p[i] / (np.median(p[s]) + 1e-12))
    return (f[i] + d * (f[1] - f[0])) / N_BLADES, prom


def shaft_hz(mic: np.ndarray) -> float:
    return blade_pass_peak(mic)[0]


def handcrafted(x: np.ndarray, fs: float, f0: float, kind: str) -> dict:
    x = x.astype(np.float64)
    xc = x - x.mean()
    rms = xc.std() + 1e-9
    f, p = _psd(x, fs, 4096 if kind == "mic" else 2048)
    p = p + 1e-12
    tot = p.sum()
    pn = p / tot
    out = {
        "rms_abs": np.log10(rms),
        "crest": np.abs(xc).max() / rms,
        "kurt": stats.kurtosis(xc),
        "skew": stats.skew(xc),
        "centroid": (f * pn).sum(),
        "bandwidth": np.sqrt(((f - (f * pn).sum()) ** 2 * pn).sum()),
        "flatness": np.exp(np.log(p).mean()) / p.mean(),
        "entropy": -(pn * np.log(pn)).sum() / np.log(len(pn)),
        "rolloff85": f[np.searchsorted(np.cumsum(pn), 0.85)],
        "f0_hz": f0,
    }
    for lo, hi in (BANDS_MIC if kind == "mic" else BANDS_ACC):
        out[f"band_{lo}_{hi}"] = 10 * np.log10(pn[(f >= lo) & (f < hi)].sum() + 1e-12)
    harm = np.zeros_like(f, dtype=bool)
    for o in (ORDERS_MIC if kind == "mic" else ORDERS_ACC):
        fo = o * f0
        if fo >= f[-1]:
            out[f"ord_{o:g}"] = np.nan
            continue
        s = np.abs(f - fo) <= max(0.02 * fo, 2 * (f[1] - f[0]))
        harm |= s
        out[f"ord_{o:g}"] = 10 * np.log10(pn[s].sum() + 1e-12)
    floor = np.median(p[(~harm) & (f > 20)])
    out["floor_rel"] = 10 * np.log10(floor / p.max())
    out["harm_frac"] = 10 * np.log10(pn[harm].sum() + 1e-12)
    return out


def segment_features(mic: np.ndarray, acc: np.ndarray, prefix: str) -> dict:
    """All channels of one condition: mic + accel x, y, z. Column names like C1_mic_crest."""
    f0 = shaft_hz(mic)
    feats = {}
    for name, x, fs, kind in [("mic", mic, MIC_FS, "mic"),
                              ("ax", acc[:, 0], ACC_FS, "acc"),
                              ("ay", acc[:, 1], ACC_FS, "acc"),
                              ("az", acc[:, 2], ACC_FS, "acc")]:
        for k, v in handcrafted(x, fs, f0, kind).items():
            if k == "f0_hz" and name != "mic":
                continue
            feats[f"{prefix}_{name}_{k}"] = v
    return feats
