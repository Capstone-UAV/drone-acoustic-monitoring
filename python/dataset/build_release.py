"""
Packages the validated recordings into a versioned release ZIP.

The ZIP holds one top folder named after the release:
  README.md, HANDOFF_setup1_labels.md, manifest.csv, progress.json,
  Setup_N/<run>/{meta.json, mic.csv, accel.csv} for every run in the manifest,
  SHA256SUMS.txt (SHA-256 of every other file, sha256sum format).
A separate <name>.zip.sha256 is written next to the ZIP.

Refuses to build if validation fails, if a Setup folder holds anything the
manifest doesn't list, or if the ZIP already exists (never overwrites).
Old_Data, backups and temporary files are never included.

Run:  uv run --with openpyxl python python/dataset/build_release.py --name <release-name> --readme <README.md>
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import zipfile
from pathlib import Path

from recordings import MANIFEST, PROGRESS, RECORDINGS, REPO
from validate_recordings import SENSOR_FILES, find_problems

DEFAULT_OUT = REPO.parent / "releases"
HANDOFF = RECORDINGS / "HANDOFF_setup1_labels.md"
CHECKSUMS = "SHA256SUMS.txt"
CHUNK = 1 << 20


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True, help="release name, also the ZIP's top folder")
    parser.add_argument("--readme", type=Path, required=True, help="release README, stored as README.md")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    return parser.parse_args()


def release_files(readme: Path) -> dict[str, Path]:
    with open(MANIFEST, encoding="utf-8", newline="") as fh:
        folders = [row["folder"] for row in csv.DictReader(fh)]
    files = {"README.md": readme, HANDOFF.name: HANDOFF, MANIFEST.name: MANIFEST, PROGRESS.name: PROGRESS}
    for folder in folders:
        for name in SENSOR_FILES:
            files[f"{folder}/{name}"] = RECORDINGS / folder / name
    setups = {folder.split("/")[0] for folder in folders}
    on_disk = {p.relative_to(RECORDINGS).as_posix() for s in setups for p in (RECORDINGS / s).rglob("*") if p.is_file()}
    extra = sorted(on_disk - files.keys())
    if extra:
        raise SystemExit(f"Files in the Setup folders that the manifest doesn't cover: {extra}")
    missing = sorted(rel for rel, path in files.items() if not path.is_file())
    if missing:
        raise SystemExit(f"Missing release files: {missing}")
    return files


def write_zip(zip_path: Path, top: str, files: dict[str, Path]) -> list[str]:
    lines = []
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        for rel, path in sorted(files.items()):
            digest = hashlib.sha256()
            with open(path, "rb") as src, zf.open(f"{top}/{rel}", "w", force_zip64=True) as dst:
                for block in iter(lambda: src.read(CHUNK), b""):
                    digest.update(block)
                    dst.write(block)
            lines.append(f"{digest.hexdigest()}  {rel}")
        zf.writestr(f"{top}/{CHECKSUMS}", "\n".join(lines) + "\n")
    return lines


def main() -> None:
    args = _parse_args()
    zip_path = args.out / f"{args.name}.zip"
    if zip_path.exists():
        raise SystemExit(f"{zip_path} already exists. Pick a new release name; nothing was overwritten.")
    errors, _, summary = find_problems()
    print(summary)
    if errors:
        raise SystemExit("Validation failed, no release built:\n" + "\n".join(errors))
    files = release_files(args.readme)
    args.out.mkdir(parents=True, exist_ok=True)
    partial = zip_path.with_name(zip_path.name + ".partial")
    partial.unlink(missing_ok=True)
    lines = write_zip(partial, args.name, files)
    partial.rename(zip_path)
    digest = hashlib.sha256()
    with open(zip_path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            digest.update(block)
    sha_path = zip_path.with_name(zip_path.name + ".sha256")
    # LF only: sha256sum -c reads a CRLF line as a filename ending in "\r".
    sha_path.write_bytes(f"{digest.hexdigest()}  {zip_path.name}\n".encode())
    print(f"Wrote {zip_path} ({zip_path.stat().st_size / 1e6:.1f} MB, {len(lines) + 1} files)")
    print(f"SHA-256 {digest.hexdigest()}  ({sha_path.name})")


if __name__ == "__main__":
    main()
