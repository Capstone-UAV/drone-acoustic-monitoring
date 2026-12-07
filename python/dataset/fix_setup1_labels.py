"""
One-time correction of the Setup 1 arm labels (HTrain004-009).

Setup 1 was recorded while Location still used the original Excel numbering
(1-2-3-4 around the frame). The arms are numbered 1-3-2-4 around the frame,
so the runs labelled L2 ran on arm 3 and the runs labelled L3 ran on arm 2.
motor_channel and the sensor data were always right; only Location, the
Physical Run ID and the folder names were wrong.

What it does:
  1. Backs up recordings/Setup_1, progress.json and the plan workbook outside
     the repo, with SHA-256 checksums, and verifies the copy.
  2. Sets Location and Physical Run ID in the six meta.json files, keeping the
     old values in location_original / physical_run_id_original plus a note.
  3. Renames the six folders to match the corrected Physical Run ID.
  4. Points all 12 Setup 1 entries in progress.json at their real folders.
  5. Verifies that every CSV is byte-for-byte unchanged and that nothing else
     in meta.json or progress.json changed.

Safe to rerun: finished steps are detected and skipped.

Run:  uv run --with openpyxl python python/dataset/fix_setup1_labels.py            (dry run)
      uv run --with openpyxl python python/dataset/fix_setup1_labels.py --apply
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from recordings import PLAN, PROGRESS, RECORDINGS, REPO, folder_name, read_json, sha256, write_json

SETUP_1 = RECORDINGS / "Setup_1"
BACKUP = REPO.parent / "backups" / "setup1_label_fix"
CHECKSUMS = "SHA256SUMS.json"
CORRECTION_DATE = "2026-11-07"
# File ID -> (label recorded, corrected label, arm that really ran)
CORRECTIONS = {
    "HTrain004": ("L2", "L3", 3),
    "HTrain005": ("L2", "L3", 3),
    "HTrain006": ("L2", "L3", 3),
    "HTrain007": ("L3", "L2", 2),
    "HTrain008": ("L3", "L2", 2),
    "HTrain009": ("L3", "L2", 2),
}
CHANGED_META_FIELDS = {"Location", "Physical Run ID"}
ADDED_META_FIELDS = {"location_original", "physical_run_id_original", "label_correction"}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="make the changes (default: only show them)")
    return parser.parse_args()


def _sources() -> dict[str, Path]:
    files = {f"Setup_1/{p.relative_to(SETUP_1).as_posix()}": p for p in sorted(SETUP_1.rglob("*")) if p.is_file()}
    files["progress.json"] = PROGRESS
    files[PLAN.name] = PLAN
    return files


def _is_corrected() -> bool:
    return any("location_original" in read_json(m) for m in SETUP_1.glob("*/meta.json"))


def make_backup(apply: bool) -> dict[str, str]:
    """Returns the checksums of the original files, from a verified backup."""
    if (BACKUP / CHECKSUMS).exists():
        sums = read_json(BACKUP / CHECKSUMS)
        bad = [rel for rel, digest in sums.items() if sha256(BACKUP / rel) != digest]
        if bad:
            raise SystemExit(f"Backup at {BACKUP} is damaged: {bad}. Stopping.")
        print(f"Backup already in place and verified: {BACKUP} ({len(sums)} files)")
        return sums
    if BACKUP.exists():
        raise SystemExit(f"{BACKUP} exists without {CHECKSUMS}. Check it by hand; nothing was changed.")
    if _is_corrected():
        raise SystemExit("Setup_1 is already corrected but there is no backup of the originals. Stopping.")
    sources = _sources()
    sums = {rel: sha256(path) for rel, path in sources.items()}
    if not apply:
        print(f"Would back up {len(sums)} files to {BACKUP}")
        return sums
    staging = BACKUP.with_name(BACKUP.name + ".partial")
    shutil.rmtree(staging, ignore_errors=True)
    for rel, path in sources.items():
        target = staging / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    bad = [rel for rel, digest in sums.items() if sha256(staging / rel) != digest]
    if bad:
        raise SystemExit(f"Backup copy does not match the originals: {bad}. Nothing was changed.")
    write_json(staging / CHECKSUMS, sums)
    staging.rename(BACKUP)
    print(f"Backed up and verified {len(sums)} files: {BACKUP}")
    return sums


def _run_folder(file_id: str) -> Path:
    matches = [p for p in SETUP_1.iterdir() if p.is_dir() and p.name.split("_", 1)[0] == file_id]
    if len(matches) != 1:
        raise SystemExit(f"Expected one Setup_1 folder for {file_id}, found {[p.name for p in matches]}.")
    return matches[0]


def correct_run(file_id: str, recorded: str, corrected: str, arm: int, apply: bool) -> Path:
    folder = _run_folder(file_id)
    meta_path = folder / "meta.json"
    meta = read_json(meta_path)
    if meta.get("File ID") != file_id or meta.get("motor_channel") != arm:
        raise SystemExit(f"{folder.name}: expected File ID {file_id} on motor_channel {arm}, "
                         f"found {meta.get('File ID')} on {meta.get('motor_channel')}. Stopping.")
    if meta["Location"] == recorded and "location_original" not in meta:
        old_run_id = meta["Physical Run ID"]
        meta["Location"] = corrected
        meta["Physical Run ID"] = old_run_id.replace(f"-{recorded}-", f"-{corrected}-")
        meta["location_original"] = recorded
        meta["physical_run_id_original"] = old_run_id
        meta["label_correction"] = (
            f"{CORRECTION_DATE}: Location and Physical Run ID corrected from the original Excel numbering "
            f"(1-2-3-4 around the frame) to the arm numbering (1-3-2-4 around the frame). This run's motor "
            f"spun on arm {arm}, recorded by mic{arm}/accel{arm}. Sensor data, motor_channel, Motor and Prop "
            f"are unchanged.")
        print(f"{file_id}: Location {recorded} -> {corrected}, Physical Run ID {old_run_id} -> {meta['Physical Run ID']}")
        if apply:
            write_json(meta_path, meta)
    elif meta["Location"] == corrected and meta.get("location_original") == recorded:
        print(f"{file_id}: meta.json already corrected")
    else:
        raise SystemExit(f"{folder.name}: unexpected labels Location={meta['Location']}, "
                         f"location_original={meta.get('location_original')}. Stopping.")
    target = SETUP_1 / folder_name(meta)
    if folder == target:
        print(f"{file_id}: folder already {target.name}")
        return target
    if target.exists():
        raise SystemExit(f"Cannot rename {folder.name}: {target.name} already exists. Stopping.")
    print(f"{file_id}: folder {folder.name} -> {target.name}")
    if apply:
        folder.rename(target)
    return target


def repair_progress(final_folders: dict[str, Path], apply: bool) -> None:
    progress = read_json(PROGRESS)
    changed = 0
    for file_id, expected in sorted(final_folders.items()):
        entry = progress.get(file_id)
        if entry is None or entry.get("status") != "done":
            raise SystemExit(f"progress.json has no finished entry for {file_id}. Stopping.")
        if Path(entry["folder"]) != expected:
            print(f"progress.json {file_id}: {entry['folder']} -> {expected}")
            entry["folder"] = str(expected)
            changed += 1
    if not changed:
        print("progress.json: Setup 1 paths already correct")
    elif apply:
        write_json(PROGRESS, progress)


def verify(original: dict[str, str]) -> None:
    before = {}
    for rel, digest in original.items():
        parts = rel.split("/")
        if parts[0] == "Setup_1" and parts[-1].endswith(".csv"):
            before[(parts[1].split("_", 1)[0], parts[-1])] = digest
    after = {(p.parent.name.split("_", 1)[0], p.name): sha256(p) for p in SETUP_1.glob("*/*.csv")}
    if before != after:
        diff = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        raise SystemExit(f"CSV CHECKSUM MISMATCH: {diff}")
    print(f"Verified: {len(after)} CSV files byte-for-byte identical to the backup")

    for old_meta in sorted(BACKUP.glob("Setup_1/*/meta.json")):
        file_id = old_meta.parent.name.split("_", 1)[0]
        old, new = read_json(old_meta), read_json(_run_folder(file_id) / "meta.json")
        allowed = CHANGED_META_FIELDS | ADDED_META_FIELDS if file_id in CORRECTIONS else set()
        diff = {k for k in old.keys() | new.keys() if old.get(k) != new.get(k)}
        if diff - allowed:
            raise SystemExit(f"{file_id}: unexpected meta.json changes in {sorted(diff - allowed)}")
    print("Verified: meta.json changes limited to Location, Physical Run ID and the added correction fields")

    old, new = read_json(BACKUP / "progress.json"), read_json(PROGRESS)
    setup_1_ids = {read_json(m)["File ID"] for m in SETUP_1.glob("*/meta.json")}
    for file_id in old.keys() | new.keys():
        o, n = old.get(file_id, {}), new.get(file_id, {})
        diff = {k for k in o.keys() | n.keys() if o.get(k) != n.get(k)}
        if diff - ({"folder"} if file_id in setup_1_ids else set()):
            raise SystemExit(f"progress.json {file_id}: unexpected changes in {sorted(diff)}")
    print(f"Verified: progress.json changes limited to the folder path of the {len(setup_1_ids)} Setup 1 runs")


def main() -> None:
    args = _parse_args()
    original = make_backup(args.apply)
    final_folders = {read_json(p / "meta.json")["File ID"]: p for p in SETUP_1.iterdir() if p.is_dir()}
    for file_id, (recorded, corrected, arm) in CORRECTIONS.items():
        final_folders[file_id] = correct_run(file_id, recorded, corrected, arm, args.apply)
    repair_progress(final_folders, args.apply)
    if args.apply:
        verify(original)
    else:
        print("\nDry run: nothing changed. Add --apply to make these changes.")


if __name__ == "__main__":
    main()
