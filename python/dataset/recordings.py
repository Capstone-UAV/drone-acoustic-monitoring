"""Shared access to the recordings folder, progress.json and the test plan."""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import openpyxl

REPO = Path(__file__).resolve().parents[2]
RECORDINGS = REPO / "recordings"
PROGRESS = RECORDINGS / "progress.json"
MANIFEST = RECORDINGS / "manifest.csv"
SESSIONS = RECORDINGS / "sessions"
ORIGINAL_SESSION = "original"
SESSION_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
PLAN = REPO / "python" / "software_integration" / "test_plan_updated.xlsx"
PLAN_SHEET = "04_Data_Recording"
SETUP_DIR = re.compile(r"^Setup_(\d+)$")
PLAN_FIELDS = ("Condition", "Physical Run ID", "Location", "Motor", "Prop", "Class", "Dataset", "Role", "Setup")


@dataclass(frozen=True)
class Run:
    setup: int
    folder: Path
    meta: dict

    @property
    def file_id(self) -> str:
        return self.meta["File ID"]

    @property
    def arm(self) -> int:
        return int(self.meta["motor_channel"])


@dataclass(frozen=True)
class Root:
    """One recording session: the original recordings/ folder, or recordings/sessions/<name>/
    (a later re-recording of the same plan, written by plan_runner --session <name>)."""
    session: str
    path: Path

    @property
    def progress(self) -> Path:
        return self.path / "progress.json"

    @property
    def manifest(self) -> Path:
        return self.path / "manifest.csv"


def root_for(session: str | None) -> Root:
    if session is None or session == ORIGINAL_SESSION:
        return Root(ORIGINAL_SESSION, RECORDINGS)
    if not SESSION_NAME.match(session):
        raise SystemExit(f"Session name {session!r}: use letters, digits, _ or - only.")
    path = SESSIONS / session
    if not path.is_dir():
        raise SystemExit(f"No session folder {path}")
    return Root(session, path)


def safe_name(text: str) -> str:
    """Same rule plan_runner uses (drone_viewer.safe_name) to name run folders."""
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", text.strip()).strip("_") or "test"


def folder_name(meta: dict) -> str:
    return f"{meta['File ID']}_{safe_name(meta['Physical Run ID'])}"


def mic_column(arm: int) -> str:
    return f"mic{arm}_arm{arm}"


def accel_columns(arm: int) -> list[str]:
    return [f"accel{arm}_{axis}" for axis in "xyz"]


def read_json(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data: dict) -> None:
    """Rewrites in the file's existing style (indent 2, ASCII escapes, same line
    endings) through a temp file, so an interrupted write never leaves half a file."""
    newline = "\r\n" if path.exists() and b"\r\n" in path.read_bytes() else "\n"
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline=newline) as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def setup_dirs(root: Path = RECORDINGS) -> list[tuple[int, Path]]:
    found = [(int(m.group(1)), p) for p in root.iterdir()
             if p.is_dir() and (m := SETUP_DIR.match(p.name))]
    return sorted(found)


def load_runs(root: Path = RECORDINGS) -> list[Run]:
    runs = []
    for setup, path in setup_dirs(root):
        for folder in sorted(p for p in path.iterdir() if p.is_dir()):
            meta_path = folder / "meta.json"
            meta = read_json(meta_path) if meta_path.exists() else {}
            runs.append(Run(setup, folder, meta))
    return runs


def csv_header(path: Path) -> list[str]:
    with open(path, encoding="utf-8") as fh:
        return fh.readline().lstrip("# ").strip().split(",")


def load_plan(path: Path = PLAN) -> dict[str, dict]:
    """Plan rows by File ID, parsed the same way as plan_runner.load_plan."""
    rows = list(openpyxl.load_workbook(path, data_only=True)[PLAN_SHEET].iter_rows(values_only=True))
    plan, setup, headers = {}, None, None
    for row in rows:
        first = row[0]
        if isinstance(first, str) and first.startswith("Setup "):
            setup, headers = first, None
        elif first == "File ID":
            headers = row
        elif headers is not None:
            if first is None:
                headers = None
                continue
            plan[first] = {**dict(zip(headers, row)), "Setup": setup}
    return plan
