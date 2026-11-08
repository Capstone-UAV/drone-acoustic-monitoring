"""Relative mic/accel sample-clock rate (ppm) from the blade-pass tone both boards record.

Read-only. Exploratory, not a calibration: the estimate spreads widely between runs
and has no independent reference.
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import numpy as np
import pandas as pd

MIC_RATE_HZ = 5000
ACCEL_RATE_HZ = 2000
TONE_SEARCH_HZ = (200, 480)
EDGE_TRIM_S = 5
SETUP2_MAX_WINDOW_S = 170
MIN_SNR = 20
MAX_LOCKED_PPM = 20


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", type=Path, help="folder holding manifest.csv and Setup_N/")
    return parser.parse_args()


def _peak(x: np.ndarray, fs: float, lo: float, hi: float) -> tuple[float, float]:
    x = (x - x.mean()) * np.hanning(len(x))
    n = 1 << int(np.ceil(np.log2(len(x) * 8)))
    spectrum = np.abs(np.fft.rfft(x, n))
    freqs = np.fft.rfftfreq(n, 1 / fs)
    band = np.where((freqs > lo) & (freqs < hi))[0]
    i = band[np.argmax(spectrum[band])]
    a, b, c = np.log(spectrum[i - 1:i + 2])
    vertex = 0.5 * (a - c) / (a - 2 * b + c)
    return (i + vertex) * fs / n, spectrum[i] / np.median(spectrum[band])


def main() -> None:
    rec = _parse_args().recordings
    with open(rec / "manifest.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    print("run       setup cond  window_s  f_mic(Hz)    f_acc(Hz)   snr m/a   mic-vs-accel ppm")
    res = []
    for r in rows:
        d = rec / r["folder"]
        mic = pd.read_csv(d / "mic.csv", usecols=["time_s", r["mic_column"]]).to_numpy(float)
        acc = pd.read_csv(d / "accel.csv", usecols=["time_s", *r["accel_columns"].split(";")]).to_numpy(float)
        t0 = max(mic[0, 0], acc[0, 0]) + EDGE_TRIM_S
        t1 = min(mic[-1, 0], acc[-1, 0]) - EDGE_TRIM_S
        if r["setup"] == "2":
            t1 = min(t1, t0 + SETUP2_MAX_WINDOW_S)
        m = mic[(mic[:, 0] >= t0) & (mic[:, 0] < t1), 1]
        a = acc[(acc[:, 0] >= t0) & (acc[:, 0] < t1), 1:]
        rough, _ = _peak(m, MIC_RATE_HZ, *TONE_SEARCH_HZ)
        f_acc, snr_acc = max((_peak(a[:, j], ACCEL_RATE_HZ, rough - 3, rough + 3) for j in range(a.shape[1])),
                             key=lambda p: p[1])
        f_mic, snr_mic = _peak(m, MIC_RATE_HZ, rough - 3, rough + 3)
        ppm = (f_mic / f_acc - 1) * 1e6
        res.append((r["setup"], r["condition"], ppm, snr_mic, snr_acc))
        print(f"{r['file_id']:9s} {r['setup']}     {r['condition']}   {t1 - t0:6.1f}  {f_mic:10.4f}  "
              f"{f_acc:10.4f}  {snr_mic:5.0f}/{snr_acc:4.0f}  {ppm:+8.1f}")
    df = pd.DataFrame(res, columns=["setup", "cond", "ppm", "snr_m", "snr_a"])
    snr_ok = df[(df.snr_m > MIN_SNR) & (df.snr_a > MIN_SNR)]
    print(f"\nboth SNR > {MIN_SNR}: {len(snr_ok)}/{len(df)}; ppm median {snr_ok.ppm.median():+.1f}")
    # Post-hoc selection behind the +3.6 ppm in the r2 notes: runs where both boards
    # locked onto the same peak; C3 and gross mismatches are dropped after looking.
    locked = df[df.cond.isin(["C1", "C2"]) & (df.ppm.abs() < MAX_LOCKED_PPM)]
    print(f"C1/C2 with |ppm| < {MAX_LOCKED_PPM}: {len(locked)}/{len(df)}; ppm median {locked.ppm.median():+.1f}, "
          f"range {locked.ppm.min():+.1f}..{locked.ppm.max():+.1f}")
    print(locked.groupby("setup").ppm.describe().round(1).to_string())


if __name__ == "__main__":
    main()
