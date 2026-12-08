"""
Verifies a release ZIP from build_release.py by extracting it into a new,
empty folder and checking only what came out of the ZIP:

  - the ZIP matches <name>.zip.sha256 and every member's CRC is good
  - one top folder; nothing unsafe (absolute paths, ..) or excluded
    (Old_Data, backups, .tmp/.partial files)
  - every file matches SHA256SUMS.txt, with no extra or missing files
  - manifest.csv has the expected number of unique runs; each row's folder is
    a relative path that exists with meta.json, mic.csv and accel.csv; meta.json
    agrees with the row (File ID, arm, Location, Physical Run ID, folder name);
    the named mic/accel columns exist in the CSV headers

  - if the manifest has timing columns: each is recomputed from the extracted
    meta.json and must match, and the flagged runs must equal --expect-flagged

Run:  uv run --with openpyxl python python/dataset/verify_release.py <release.zip> --into <new folder> --runs 36
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import zipfile
from pathlib import Path, PurePosixPath

from build_manifest import BOARD_NAMES, TIMING_FIELDS, board_timing, timing_flag

EXCLUDED_PARTS = {"Old_Data", "backups", "__pycache__"}
EXCLUDED_SUFFIXES = {".tmp", ".partial", ".bak", ".pyc"}
CHECKSUMS = "SHA256SUMS.txt"
SENSOR_FILES = {"meta.json", "mic.csv", "accel.csv"}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--into", type=Path, required=True, help="folder to extract into; must not exist yet")
    parser.add_argument("--runs", type=int, required=True, help="expected number of runs in the manifest")
    parser.add_argument("--expect-flagged", default=None,
                        help="comma-separated File IDs expected to have timing_flag=gap_in_recording")
    return parser.parse_args()


def check_timing(root: Path, rows: list[dict[str, str]], expect_flagged: str | None) -> tuple[list[str], list[str]]:
    if "timing_flag" not in rows[0]:
        return ([] if expect_flagged is None else ["manifest has no timing columns"]), []
    errors = []
    for r in rows:
        meta = json.loads((root / r["folder"] / "meta.json").read_text(encoding="utf-8"))
        timing = {name: board_timing(meta["boards"][name]) for name in BOARD_NAMES}
        flag, warnings = timing_flag(timing)
        expected = {f"{n}_{f}": "" if t[f] is None else str(t[f]) for n, t in timing.items() for f in TIMING_FIELDS}
        expected.update(timing_flag=flag, timing_warnings=";".join(warnings))
        bad = sorted(k for k, v in expected.items() if r[k] != v)
        if bad:
            errors.append(f"{r['file_id']}: timing columns disagree with meta.json: {bad}")
    flagged = sorted(r["file_id"] for r in rows if r["timing_flag"] == "gap_in_recording")
    if expect_flagged is not None and flagged != sorted(expect_flagged.split(",")):
        errors.append(f"flagged runs {flagged} != expected {sorted(expect_flagged.split(','))}")
    return errors, flagged


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check_zip(zip_path: Path) -> tuple[list[str], str]:
    errors = []
    expected = zip_path.with_name(zip_path.name + ".sha256").read_text(encoding="utf-8").split()[0]
    actual = sha256(zip_path)
    if actual != expected:
        errors.append(f"ZIP SHA-256 {actual} != {expected}")
    with zipfile.ZipFile(zip_path) as zf:
        bad = zf.testzip()
        if bad:
            errors.append(f"CRC error in {bad}")
        names = [PurePosixPath(n) for n in zf.namelist()]
    tops = {n.parts[0] for n in names}
    for n in names:
        if n.is_absolute() or ".." in n.parts or ":" in n.parts[0]:
            errors.append(f"unsafe path {n}")
        if EXCLUDED_PARTS & set(n.parts) or n.suffix in EXCLUDED_SUFFIXES or n.name.startswith("~$"):
            errors.append(f"excluded file included: {n}")
    if len(tops) != 1:
        errors.append(f"expected one top folder, found {sorted(tops)}")
    return errors, actual


def check_checksums(root: Path) -> tuple[list[str], int]:
    listed = {}
    for line in (root / CHECKSUMS).read_text(encoding="utf-8").splitlines():
        digest, rel = line.split("  ", 1)
        listed[rel] = digest
    on_disk = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} - {CHECKSUMS}
    errors = [f"not in {CHECKSUMS}: {r}" for r in sorted(on_disk - listed.keys())]
    errors += [f"listed but missing: {r}" for r in sorted(listed.keys() - on_disk)]
    errors += [f"checksum mismatch: {r}" for r in sorted(listed.keys() & on_disk) if sha256(root / r) != listed[r]]
    return errors, len(listed)


def check_manifest(root: Path, expected_runs: int) -> tuple[list[str], list[dict[str, str]]]:
    with open(root / "manifest.csv", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    errors = []
    if len(rows) != expected_runs:
        errors.append(f"manifest has {len(rows)} runs, expected {expected_runs}")
    ids = [r["file_id"] for r in rows]
    if len(set(ids)) != len(ids):
        errors.append("duplicate File IDs in manifest")
    for r in rows:
        rel = PurePosixPath(r["folder"])
        folder = root / rel
        tag = r["file_id"]
        if rel.is_absolute() or ".." in rel.parts or "\\" in r["folder"] or ":" in r["folder"]:
            errors.append(f"{tag}: folder {r['folder']!r} is not a clean relative path")
            continue
        if not folder.is_dir() or {p.name for p in folder.iterdir()} != SENSOR_FILES:
            errors.append(f"{tag}: {r['folder']} missing or not exactly {sorted(SENSOR_FILES)}")
            continue
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        arm = int(r["arm"])
        checks = {
            "File ID": meta["File ID"] == tag,
            "motor_channel": meta["motor_channel"] == arm == int(r["motor_channel"]),
            "Location": meta["Location"] == r["location"] == f"L{arm}",
            "Physical Run ID": meta["Physical Run ID"] == r["physical_run_id"],
            "folder name": rel.name == f"{tag}_{meta['Physical Run ID']}",
            "Motor/Prop/Class/Dataset": (meta["Motor"], meta["Prop"], meta["Class"], meta["Dataset"])
            == (r["motor"], r["prop"], r["class"], r["dataset"]),
            "correction fields": (meta.get("location_original", ""), "location_original" in meta)
            == (r["location_original"], r["label_corrected"] == "yes"),
        }
        errors += [f"{tag}: {name} disagrees between meta.json and manifest" for name, ok in checks.items() if not ok]
        mic_header = (folder / "mic.csv").open(encoding="utf-8").readline().strip().split(",")
        accel_header = (folder / "accel.csv").open(encoding="utf-8").readline().strip().split(",")
        if r["mic_column"] != f"mic{arm}_arm{arm}" or r["mic_column"] not in mic_header:
            errors.append(f"{tag}: mic column {r['mic_column']} wrong or not in mic.csv")
        accel = r["accel_columns"].split(";")
        if accel != [f"accel{arm}_{a}" for a in "xyz"] or not set(accel + [r["accel_vib_column"]]) <= set(accel_header):
            errors.append(f"{tag}: accel columns {r['accel_columns']} wrong or not in accel.csv")
    return errors, rows


def main() -> None:
    args = _parse_args()
    if args.into.exists():
        raise SystemExit(f"{args.into} already exists; extract into a new folder.")
    errors, zip_sha = check_zip(args.zip)
    print(f"ZIP SHA-256 {zip_sha}: {'matches' if not errors else 'see errors'}; CRC test done")
    with zipfile.ZipFile(args.zip) as zf:
        zf.extractall(args.into)
    (root,) = [p for p in args.into.iterdir() if p.is_dir()]
    sum_errors, n_files = check_checksums(root)
    print(f"Checked {n_files} files against {CHECKSUMS}: {len(sum_errors)} problems")
    manifest_errors, rows = check_manifest(root, args.runs)
    per_setup = {}
    for r in rows:
        per_setup[r["setup"]] = per_setup.get(r["setup"], 0) + 1
    print(f"Manifest: {len(rows)} runs {per_setup}, {sum(r['label_corrected'] == 'yes' for r in rows)} corrected; "
          f"{len(manifest_errors)} problems")
    errors += sum_errors + manifest_errors
    if not manifest_errors:
        timing_errors, flagged = check_timing(root, rows, args.expect_flagged)
        print(f"Timing columns: {len(timing_errors)} problems; gap_in_recording: {', '.join(flagged) or 'none'}")
        errors += timing_errors
    for e in errors:
        print(f"ERROR {e}")
    print(f"FAILED ({len(errors)} errors)" if errors else f"PASSED: {root}")
    raise SystemExit(1 if errors else 0)


if __name__ == "__main__":
    main()
