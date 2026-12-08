"""
Checks every main run in recordings/Setup_N against its own metadata,
progress.json, the updated test plan and manifest.csv. Exits with code 1 if
any check fails. Read-only.

Errors (must be fixed): missing files, folder name != File ID + Physical Run ID,
duplicate File IDs, Location != L<motor_channel>, wrong throttle for the
condition, missing sensor columns, progress.json path or status wrong,
disagreement with test_plan_updated.xlsx, stale manifest.csv.

Warnings (look, but not proof of a problem): with --mic-check, a run whose
loudest mic is not the one over motor_channel. Mic gains differ and nearby
props leak into other mics, so this is a hint only.

With --session <name>, checks a re-recording session in recordings/sessions/<name>
the same way, plus: every run is tagged with that session, and (warning) its
duration matches the original run of the same File ID.

Run:  uv run --with openpyxl python python/dataset/validate_recordings.py
      uv run --with openpyxl python python/dataset/validate_recordings.py --session s2
      uv run --with openpyxl --with numpy --with pandas python python/dataset/validate_recordings.py --mic-check
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from pathlib import Path

from build_manifest import manifest_rows
from recordings import (ORIGINAL_SESSION, PLAN, PLAN_FIELDS, Root, Run, accel_columns, csv_header, folder_name,
                        load_plan, load_runs, mic_column, read_json, root_for)

THROTTLE = {"C1": 25, "C2": 35, "C3": 55}
SENSOR_FILES = ("meta.json", "mic.csv", "accel.csv")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mic-check", action="store_true", help="also warn when the loudest mic is not motor_channel")
    parser.add_argument("--session", help="re-recording session in recordings/sessions/<name> (default: original)")
    return parser.parse_args()


def check_run(run: Run) -> list[str]:
    missing = [f for f in SENSOR_FILES if not (run.folder / f).exists()]
    if missing or not run.meta:
        return [f"missing {missing or ['meta.json content']}"]
    m, errors = run.meta, []
    if m.get("label") != m["File ID"]:
        errors.append(f"label {m.get('label')} != File ID {m['File ID']}")
    if run.folder.name != folder_name(m):
        errors.append(f"folder name should be {folder_name(m)}")
    if not 1 <= m["motor_channel"] <= 4 or m["Location"] != f"L{m['motor_channel']}":
        errors.append(f"Location {m['Location']} does not match motor_channel {m['motor_channel']}")
    if m["Physical Run ID"] != f"S{run.setup}-{m['Location']}-{m['Condition']}":
        errors.append(f"Physical Run ID {m['Physical Run ID']} != S{run.setup}-{m['Location']}-{m['Condition']}")
    if not str(m["Setup"]).startswith(f"Setup {run.setup} "):
        errors.append(f"Setup {m['Setup']!r} is not in folder Setup_{run.setup}")
    if THROTTLE.get(m["Condition"]) != m["throttle_percent"]:
        errors.append(f"throttle {m['throttle_percent']}% for {m['Condition']}")
    if mic_column(run.arm) not in csv_header(run.folder / "mic.csv"):
        errors.append(f"mic.csv has no {mic_column(run.arm)}")
    if not set(accel_columns(run.arm)) <= set(csv_header(run.folder / "accel.csv")):
        errors.append(f"accel.csv lacks {accel_columns(run.arm)}")
    if "location_original" in m and not {"physical_run_id_original", "label_correction"} <= m.keys():
        errors.append("label correction is missing its original Run ID or note")
    return errors


def check_session(run: Run, root: Root) -> list[str]:
    tag = run.meta.get("session", ORIGINAL_SESSION)
    return [] if tag == root.session else [f"session tag {tag!r}, folder belongs to {root.session!r}"]


def duration_warnings(runs: list[Run], root: Root) -> list[str]:
    if root.session == ORIGINAL_SESSION:
        return []
    original = {r.meta.get("File ID"): r.meta.get("duration_s") for r in load_runs()}
    return [f"{r.folder.name}: {r.meta['duration_s']} s, original run was {original[r.file_id]} s"
            for r in runs if r.file_id in original and r.meta.get("duration_s") != original[r.file_id]]


def check_progress(runs: list[Run], root: Root) -> list[str]:
    progress = read_json(root.progress)
    errors = []
    for run in runs:
        entry = progress.get(run.meta.get("File ID"), {})
        if entry.get("status") != "done":
            errors.append(f"{run.folder.name}: progress.json has no finished entry")
        elif Path(entry["folder"]).resolve() != run.folder.resolve():
            errors.append(f"{run.folder.name}: progress.json points to {entry['folder']}")
    recorded = {r.meta.get("File ID") for r in runs}
    for file_id, entry in progress.items():
        if entry.get("status") == "done" and file_id not in recorded:
            errors.append(f"progress.json lists {file_id} as done but no Setup_N folder has it")
    return errors


def check_plan(runs: list[Run]) -> tuple[list[str], int]:
    plan = load_plan()
    errors = []
    for run in runs:
        row = plan.get(run.meta.get("File ID"))
        if row is None:
            errors.append(f"{run.folder.name}: File ID not in {PLAN.name}")
            continue
        diff = [f"{k}: meta {run.meta.get(k)!r} vs plan {row.get(k)!r}"
                for k in PLAN_FIELDS if str(run.meta.get(k)) != str(row.get(k))]
        if diff:
            errors.append(f"{run.folder.name}: " + "; ".join(diff))
    return errors, len(plan.keys() - {r.meta.get("File ID") for r in runs})


def check_manifest(runs: list[Run], root: Root) -> list[str]:
    hint = "run build_manifest.py" + ("" if root.session == ORIGINAL_SESSION else f" --session {root.session}")
    if not root.manifest.exists():
        return [f"{root.manifest.name} missing; {hint}"]
    with open(root.manifest, encoding="utf-8", newline="") as fh:
        saved = list(csv.DictReader(fh))
    return [] if saved == manifest_rows(runs, root.path) else [f"{root.manifest.name} is out of date; {hint}"]


def mic_warnings(runs: list[Run]) -> list[str]:
    import pandas as pd

    warnings = []
    for run in runs:
        mics = pd.read_csv(run.folder / "mic.csv", usecols=[mic_column(a) for a in range(1, 5)]).to_numpy(float)
        steady = mics[len(mics) // 5: 9 * len(mics) // 10].std(axis=0)
        loudest = int(steady.argmax()) + 1
        if loudest != run.arm:
            warnings.append(f"{run.folder.name}: loudest mic is {loudest}, motor_channel is {run.arm}")
    return warnings


def find_problems(mic_check: bool = False, session: str | None = None) -> tuple[list[str], list[str], str]:
    """Errors, warnings and a one-line summary for every run in the session's Setup_N folders."""
    root = root_for(session)
    runs = load_runs(root.path)
    errors = [f"{r.folder.parent.name}/{r.folder.name}: {e}" for r in runs
              for e in check_run(r) + (check_session(r, root) if r.meta else [])]
    duplicates = [i for i, n in Counter(r.meta.get("File ID") for r in runs).items() if n > 1]
    errors += [f"File ID {i} appears in more than one folder" for i in duplicates]
    valid = [r for r in runs if r.meta and all((r.folder / f).exists() for f in SENSOR_FILES)]
    errors += check_progress(valid, root) if root.progress.exists() else [f"{root.progress} missing"]
    plan_errors, not_recorded = check_plan(valid)
    errors += plan_errors + check_manifest(valid, root)
    warnings = duration_warnings(valid, root) + (mic_warnings(valid) if mic_check else [])
    per_setup = Counter(r.setup for r in runs)
    summary = (f"Session {root.session} ({root.path}). Runs checked: {len(runs)} ({', '.join(f'Setup {s}: {n}' for s, n in sorted(per_setup.items()))}); "
               f"corrected labels: {sum('location_original' in r.meta for r in runs)}; "
               f"plan rows not recorded yet: {not_recorded}")
    return errors, warnings, summary


def main() -> None:
    args = _parse_args()
    errors, warnings, summary = find_problems(args.mic_check, args.session)
    print(summary)
    for w in warnings:
        print(f"WARNING {w}")
    if args.mic_check and not warnings:
        print("Mic check: loudest mic matches motor_channel in every run")
    for e in errors:
        print(f"ERROR {e}")
    print("FAILED" if errors else "PASSED: all checks")
    raise SystemExit(1 if errors else 0)


if __name__ == "__main__":
    main()
