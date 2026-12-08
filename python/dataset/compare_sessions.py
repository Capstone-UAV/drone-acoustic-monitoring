"""
Compares each run of a re-recording session with the original run of the same File ID,
to catch setup mistakes right after recording: wrong arm or motor numbering, a different
prop or motor, a loose mount, a weak battery. Read-only.

Per run (own arm = motor_channel):
  rpm              shaft RPM from the mic blade-pass peak (180-450 Hz) / 3, steady middle part
  loudest_mic      arm whose mic is loudest in the steady part (hint only: gains differ)
  mic_ratio        own-arm mic RMS, new / original
  vib_ratio        own-arm accel vibration RMS, new / original
  duration_s, battery_start_volts, timing_flag   from meta.json / the manifests

Warnings use loose limits, because a new day is never identical (battery, temperature,
mounting). A warning means "look at this run", not "the run is bad".

Run:  uv run --with openpyxl --with numpy --with pandas --with scipy python python/dataset/compare_sessions.py --session s2
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import signal

from recordings import Run, accel_columns, load_runs, mic_column, root_for

MIC_FS = 5000
BLADES = 3
STEADY = (0.2, 0.9)          # fraction of the run used: skips spin-up and the end
RPM_TOL = 0.06               # day-to-day battery/temperature spread is a few percent
RATIO_LIMITS = (0.5, 2.0)


@dataclass(frozen=True)
class Stats:
    rpm: float
    loudest_mic: int
    mic_rms: float
    vib_rms: float


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", required=True, help="re-recording session in recordings/sessions/<name>")
    parser.add_argument("--out", type=Path, help="CSV to write the table to (default: <session>/session_compare.csv)")
    return parser.parse_args()


def _steady(x: np.ndarray) -> np.ndarray:
    return x[int(STEADY[0] * len(x)): int(STEADY[1] * len(x))]


def run_stats(run: Run) -> Stats:
    mics = _steady(pd.read_csv(run.folder / "mic.csv", usecols=[mic_column(a) for a in range(1, 5)])
                   .to_numpy(float))
    acc = _steady(pd.read_csv(run.folder / "accel.csv", usecols=accel_columns(run.arm)).to_numpy(float))
    own = mics[:, run.arm - 1]
    f, p = signal.welch(own - own.mean(), fs=MIC_FS, nperseg=8192)
    band = (f >= 180) & (f <= 450)
    rpm = float(f[band][np.argmax(p[band])] / BLADES * 60)
    centred = acc - acc.mean(0)
    return Stats(rpm=rpm, loudest_mic=int(mics.std(0).argmax()) + 1, mic_rms=float(own.std()),
                 vib_rms=float(np.sqrt((centred ** 2).sum(1).mean())))


def _manifest(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8", newline="") as fh:
        return {r["file_id"]: r for r in csv.DictReader(fh)}


def compare(new: Run, old: Run, new_row: dict, old_row: dict) -> tuple[dict, list[str]]:
    a, b = run_stats(new), run_stats(old)
    row = {
        "file_id": new.file_id, "arm": new.arm, "condition": new.meta["Condition"],
        "motor_prop": f"{new.meta['Motor']}+{new.meta['Prop']}",
        "rpm_new": round(a.rpm), "rpm_original": round(b.rpm),
        "rpm_change_pct": round(100 * (a.rpm / b.rpm - 1), 1),
        "loudest_mic_new": a.loudest_mic, "loudest_mic_original": b.loudest_mic,
        "mic_ratio": round(a.mic_rms / b.mic_rms, 2), "vib_ratio": round(a.vib_rms / b.vib_rms, 2),
        "duration_new": new.meta.get("duration_s"), "duration_original": old.meta.get("duration_s"),
        "battery_v_new": new_row.get("battery_start_volts", ""), "battery_v_original": old_row.get("battery_start_volts", ""),
        "timing_flag_new": new_row.get("timing_flag", ""),
    }
    warn = []
    if abs(a.rpm / b.rpm - 1) > RPM_TOL:
        warn.append(f"RPM {row['rpm_new']} vs {row['rpm_original']} ({row['rpm_change_pct']:+}%): battery, motor or prop?")
    if a.loudest_mic != b.loudest_mic:
        warn.append(f"loudest mic is arm {a.loudest_mic}, was arm {b.loudest_mic}: right arm / motor numbering?")
    for name in ("mic_ratio", "vib_ratio"):
        if not RATIO_LIMITS[0] <= row[name] <= RATIO_LIMITS[1]:
            warn.append(f"{name} {row[name]}: mounting, sensor or hardware differs?")
    if row["duration_new"] != row["duration_original"]:
        warn.append(f"duration {row['duration_new']} s vs {row['duration_original']} s")
    if row["timing_flag_new"] == "gap_in_recording":
        warn.append("data gap in the new recording")
    return row, warn


def main() -> None:
    args = _parse_args()
    root, original = root_for(args.session), root_for(None)
    new_runs = {r.file_id: r for r in load_runs(root.path) if r.meta}
    old_runs = {r.file_id: r for r in load_runs(original.path) if r.meta}
    new_m, old_m = _manifest(root.manifest), _manifest(original.manifest)
    rows, n_warn = [], 0
    for file_id in sorted(new_runs):
        if file_id not in old_runs:
            print(f"{file_id}: no original run to compare with (new plan row)")
            continue
        row, warn = compare(new_runs[file_id], old_runs[file_id], new_m.get(file_id, {}), old_m.get(file_id, {}))
        row["warnings"] = "; ".join(warn)
        rows.append(row)
        n_warn += bool(warn)
        print(f"{'WARN' if warn else 'ok  '} {file_id:9s} arm {row['arm']} {row['condition']}  RPM {row['rpm_new']} "
              f"(orig {row['rpm_original']}, {row['rpm_change_pct']:+}%)  loudest mic {row['loudest_mic_new']}  "
              f"mic x{row['mic_ratio']}  vib x{row['vib_ratio']}" + (f"\n       {row['warnings']}" if warn else ""))
    out = args.out or root.path / "session_compare.csv"
    if rows:
        pd.DataFrame(rows).to_csv(out, index=False)
    print(f"\n{len(rows)} runs compared, {n_warn} with warnings. Table: {out}")


if __name__ == "__main__":
    main()
