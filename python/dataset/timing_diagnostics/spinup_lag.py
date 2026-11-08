"""Motor spin-up (and stop) time seen by the mic vs the accel, on the saved time_s axis.

Read-only. Inconclusive by design: the lag mixes the timeline offset with physics
(airflow and sound build up differently from structural vibration), so it is not
a measurement of the mic-accel offset.
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import numpy as np
import pandas as pd

ENVELOPE_WINDOW_S = 0.005


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", type=Path, help="folder holding manifest.csv and Setup_N/")
    return parser.parse_args()


def _envelope(t: np.ndarray, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    n = int(round(ENVELOPE_WINDOW_S / np.median(np.diff(t[:1000]))))
    k = len(x) // n
    seg = x[:k * n].reshape(k, n, -1)
    rms = np.sqrt(((seg - seg.mean(1, keepdims=True)) ** 2).sum(2).mean(1))
    return t[:k * n].reshape(k, n)[:, 0] + ENVELOPE_WINDOW_S / 2, rms


def _steady(e: np.ndarray) -> float:
    return float(np.median(e[len(e) // 3: 2 * len(e) // 3]))


def _onset(te: np.ndarray, e: np.ndarray, frac: float) -> float:
    base = np.median(e[:6])
    threshold = base + frac * (_steady(e) - base)
    return float(te[int(np.argmax(e > threshold))])


def _stop(te: np.ndarray, e: np.ndarray, frac: float) -> float:
    steady, tail = _steady(e), np.median(e[-40:])
    if tail > 0.3 * steady:
        return np.nan
    threshold = tail + frac * (steady - tail)
    return float(te[len(e) - 1 - int(np.argmax(e[::-1] > threshold))])


def main() -> None:
    rec = _parse_args().recordings
    with open(rec / "manifest.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        d = rec / r["folder"]
        mic = pd.read_csv(d / "mic.csv", usecols=["time_s", r["mic_column"]]).to_numpy(float)
        acc = pd.read_csv(d / "accel.csv", usecols=["time_s", *r["accel_columns"].split(";")]).to_numpy(float)
        tm, em = _envelope(mic[:, 0], mic[:, 1:])
        ta, ea = _envelope(acc[:, 0], acc[:, 1:])
        out.append({
            "id": r["file_id"], "setup": r["setup"], "cond": r["condition"],
            "start_gap_ms": (mic[0, 0] - acc[0, 0]) * 1e3,
            "on10_ms": (_onset(tm, em, 0.1) - _onset(ta, ea, 0.1)) * 1e3,
            "on50_ms": (_onset(tm, em, 0.5) - _onset(ta, ea, 0.5)) * 1e3,
            "stop50_ms": (_stop(tm, em, 0.5) - _stop(ta, ea, 0.5)) * 1e3,
        })
    df = pd.DataFrame(out)
    pd.set_option("display.width", 200)
    print(df.round(1).to_string(index=False))
    for setup, g in df.groupby("setup"):
        print(f"Setup {setup}: mic-accel spin-up lag @10% median {g.on10_ms.median():+.1f} ms, "
              f"range {g.on10_ms.min():+.1f}..{g.on10_ms.max():+.1f}; @50% median {g.on50_ms.median():+.1f}")


if __name__ == "__main__":
    main()
