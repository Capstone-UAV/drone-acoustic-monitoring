"""Per-run timing evidence from meta.json: start offsets, session sample deficit, gap counts.

Read-only. Exploratory: the deficit converts to dropped packets only approximately,
because measured_rate_hz is rounded to 0.1 Hz.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

SAMPLES_PER_PACKET = 64
RATE_ROUNDING_HZ = 0.05


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", type=Path, help="folder holding manifest.csv and Setup_N/")
    return parser.parse_args()


def _deficit(board: dict) -> str:
    session_end = board["start_time_s"] + board["duration_s"]
    packets = (board["rate_hz"] - board["measured_rate_hz"]) * session_end / SAMPLES_PER_PACKET
    spread = RATE_ROUNDING_HZ * session_end / SAMPLES_PER_PACKET
    return f"{board['measured_rate_hz']:7.1f} {packets:5.1f}(+-{spread:.1f})"


def main() -> None:
    rec = _parse_args().recordings
    with open(rec / "manifest.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    metas = {r["folder"]: json.loads((rec / r["folder"] / "meta.json").read_text()) for r in rows}
    print("file      saved               | start mic-acc ms | session s | mic: Hz, est. lost packets in session | accel: same | gaps seq m/a, time m/a")
    for r in sorted(rows, key=lambda r: metas[r["folder"]]["saved"]):
        meta = metas[r["folder"]]
        mic, acc = meta["boards"]["mic"], meta["boards"]["accel"]
        start_diff_ms = (mic["start_time_s"] - acc["start_time_s"]) * 1e3
        print(f"{r['file_id']:9s} {meta['saved']} | {start_diff_ms:+7.1f} | {acc['start_time_s']:7.1f} | "
              f"{_deficit(mic)} | {_deficit(acc)} | "
              f"{mic['seq_gaps']}/{acc['seq_gaps']}, {mic['time_gaps']}/{acc['time_gaps']}")


if __name__ == "__main__":
    main()
