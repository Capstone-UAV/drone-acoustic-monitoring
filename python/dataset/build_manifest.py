"""
Writes recordings/manifest.csv: one row per main run (every recordings/Setup_N
folder), naming the arm whose motor ran and the exact mic/accel columns that
belong to it. Old_Data and other folders are not included.

Pick each run's own sensors with mic_column / accel_columns (or motor_channel),
never from the folder name or Location number alone.

Timing columns (per board, prefix mic_ / accel_) are copied from meta.json or
derived from it without estimation. An empty cell means the value was not
recorded, which is different from 0:
  *_seq_gap_events       breaks in the packet sequence (events, not packets)
  *_time_gap_events      breaks in the board's sample timing (events)
  *_corrupt_blocks       candidate packets rejected by CRC/range checks
  *_missing_packets_lower_bound / *_missing_samples_lower_bound
                         at least one packet (64 samples) per sequence-gap event;
                         the exact number of missing samples was not recorded
  *_session_deficit      "detected" if the board's session-cumulative
                         measured_rate_hz is below nominal beyond its 0.1 Hz
                         rounding, i.e. samples went missing somewhere in that
                         acquisition session up to this save (not necessarily in
                         this recording); "not_detected" is not proof of zero
  timing_flag            gap_in_recording | none_detected | unknown

  session                "original" for recordings/, else the name of the
                         re-recording session (recordings/sessions/<name>/)

Run:  uv run --with openpyxl python python/dataset/build_manifest.py
      uv run --with openpyxl python python/dataset/build_manifest.py --session s2
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from recordings import ORIGINAL_SESSION, RECORDINGS, Run, accel_columns, load_runs, mic_column, root_for

BOARD_NAMES = ("mic", "accel")
SAMPLES_PER_PACKET = 64
RATE_ROUNDING_HZ = 0.1
TIMING_FIELDS = (
    "start_time_s", "duration_s", "samples", "seq_gap_events", "time_gap_events", "corrupt_blocks",
    "missing_packets_lower_bound", "missing_samples_lower_bound", "session_deficit",
)
COLUMNS = (
    "file_id", "setup", "setup_name", "folder", "physical_run_id", "location", "arm", "motor_channel",
    "mic_column", "accel_columns", "accel_vib_column", "motor", "prop", "class", "dataset", "role",
    "condition", "throttle_percent", "duration_s", "mic_rate_hz", "accel_rate_hz",
    "battery_start_volts", "battery_end_volts", "label_corrected", "location_original",
    "physical_run_id_original",
    *(f"{b}_{f}" for b in BOARD_NAMES for f in TIMING_FIELDS),
    "common_start_time_s", "common_end_time_s", "timing_flag", "timing_warnings", "session",
)


def _count(board: dict, key: str) -> int | None:
    value = board.get(key)
    return value if isinstance(value, int) else None


def _text(value: object) -> str:
    return "" if value is None else str(value)


def board_timing(board: dict) -> dict[str, object]:
    seq, tgap, corrupt = (_count(board, k) for k in ("seq_gaps", "time_gaps", "corrupt_blocks"))
    rate, measured = board.get("rate_hz"), board.get("measured_rate_hz")
    if isinstance(rate, (int, float)) and isinstance(measured, (int, float)):
        deficit = "detected" if measured <= rate - RATE_ROUNDING_HZ + 1e-9 else "not_detected"
    else:
        deficit = None
    return {
        "start_time_s": board.get("start_time_s"),
        "duration_s": board.get("duration_s"),
        "samples": board.get("samples"),
        "seq_gap_events": seq,
        "time_gap_events": tgap,
        "corrupt_blocks": corrupt,
        "missing_packets_lower_bound": seq,
        "missing_samples_lower_bound": None if seq is None else seq * SAMPLES_PER_PACKET,
        "session_deficit": deficit,
    }


def timing_flag(timing: dict[str, dict[str, object]]) -> tuple[str, list[str]]:
    warnings, unknown, gap = [], False, False
    for name, t in timing.items():
        counts = [t["seq_gap_events"], t["time_gap_events"], t["corrupt_blocks"]]
        if any(c is None for c in counts):
            unknown = True
            warnings.append(f"{name}_gap_metadata_unavailable")
        if (t["seq_gap_events"] or 0) or (t["time_gap_events"] or 0):
            gap = True
            warnings.append(f"{name}_gap_in_recording")
        if t["corrupt_blocks"]:
            warnings.append(f"{name}_rejected_packets")
        if t["session_deficit"] == "detected":
            warnings.append(f"{name}_session_deficit")
    return ("gap_in_recording" if gap else "unknown" if unknown else "none_detected"), warnings


def manifest_row(run: Run, root: Path = RECORDINGS) -> dict[str, str]:
    m = run.meta
    boards = m["boards"]
    timing = {name: board_timing(boards[name]) for name in BOARD_NAMES}
    flag, warnings = timing_flag(timing)
    starts = [t["start_time_s"] for t in timing.values()]
    ends = [t["start_time_s"] + t["duration_s"] if t["start_time_s"] is not None and t["duration_s"] is not None
            else None for t in timing.values()]
    common = (max(starts), min(ends)) if None not in starts and None not in ends else (None, None)
    timing_columns = {f"{name}_{field}": _text(t[field]) for name, t in timing.items() for field in TIMING_FIELDS}
    return {
        "file_id": m["File ID"],
        "setup": str(run.setup),
        "setup_name": m["Setup"],
        "folder": run.folder.relative_to(root).as_posix(),
        "physical_run_id": m["Physical Run ID"],
        "location": m["Location"],
        "arm": str(run.arm),
        "motor_channel": str(m["motor_channel"]),
        "mic_column": mic_column(run.arm),
        "accel_columns": ";".join(accel_columns(run.arm)),
        "accel_vib_column": f"accel{run.arm}_vib",
        "motor": m["Motor"],
        "prop": m["Prop"],
        "class": m["Class"],
        "dataset": m["Dataset"],
        "role": m["Role"],
        "condition": m["Condition"],
        "throttle_percent": str(m["throttle_percent"]),
        "duration_s": str(m["duration_s"]),
        "mic_rate_hz": str(boards["mic"]["rate_hz"]),
        "accel_rate_hz": str(boards["accel"]["rate_hz"]),
        "battery_start_volts": str((m.get("battery_start") or {}).get("volts", "")),
        "battery_end_volts": str((m.get("battery_end") or {}).get("volts", "")),
        "label_corrected": "yes" if "location_original" in m else "no",
        "location_original": m.get("location_original", ""),
        "physical_run_id_original": m.get("physical_run_id_original", ""),
        **timing_columns,
        "common_start_time_s": _text(None if common[0] is None else round(common[0], 6)),
        "common_end_time_s": _text(None if common[1] is None else round(common[1], 6)),
        "timing_flag": flag,
        "timing_warnings": ";".join(warnings),
        "session": m.get("session", ORIGINAL_SESSION),
    }


def manifest_rows(runs: list[Run], root: Path = RECORDINGS) -> list[dict[str, str]]:
    return [manifest_row(r, root) for r in sorted(runs, key=lambda r: (r.setup, r.meta["File ID"]))]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", help="re-recording session in recordings/sessions/<name> (default: original)")
    return parser.parse_args()


def main() -> None:
    root = root_for(_parse_args().session)
    rows = manifest_rows(load_runs(root.path), root.path)
    tmp = root.manifest.with_name(root.manifest.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(root.manifest)
    print(f"Wrote {len(rows)} runs to {root.manifest}")


if __name__ == "__main__":
    main()
