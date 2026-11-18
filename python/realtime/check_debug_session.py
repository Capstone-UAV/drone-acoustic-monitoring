"""Headless check of the debug window's pipeline (no window opens, no serial ports).

For each replay group it runs detect_gui.Session and the plain Engine (as validate_replay.py does)
and checks: same verdicts and scores, the own-arm data loaded identically, and the per-feature and
per-PC score terms add up to the model score.

Usage: python check_debug_session.py --rec <folder with manifest.csv> [--groups S2-L4 S3-L4] [--out <log dir>]
"""
from __future__ import annotations

import argparse
import queue
import sys
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from detect_gui import Session, SessionConfig, load_all, manifest_groups  # noqa: E402
from engine import Engine  # noqa: E402
from live_detect import load_folder  # noqa: E402

DEFAULT_GROUPS = ["S2-L4", "S1-L4", "S3-L1", "S3-L2", "S3-L3", "S3-L4"]


def reference(folders: tuple, arm: int) -> list[dict]:
    eng, out = Engine(), []
    for f in folders:
        m, a = load_folder(Path(f), arm)
        ma, aa = load_all(Path(f))
        assert np.array_equal(m, ma[:, arm - 1]) and np.array_equal(a, aa[:, 3 * (arm - 1):3 * arm]), f
        sm, sa = int(0.25 * eng.mfs), int(0.25 * eng.afs)
        for k in range(int(np.ceil(len(m) / sm))):
            out += [e for e in eng.feed(m[k * sm:(k + 1) * sm], a[k * sa:(k + 1) * sa]) if e["kind"] == "verdict"]
        eng.mark_gap()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rec", required=True)
    ap.add_argument("--groups", nargs="*", default=DEFAULT_GROUPS)
    ap.add_argument("--out", default=tempfile.mkdtemp(prefix="aerosense_check_"))
    args = ap.parse_args()
    rec = Path(args.rec)
    groups = manifest_groups(rec)
    ok = True
    for g in args.groups:
        gm = groups[g]
        folders = tuple(str(rec / f) for f in gm.folder)
        q: queue.Queue = queue.Queue()
        Session(SessionConfig(mode="replay", location=gm.location.iloc[0], folders=folders, speed=0.0,
                              out=args.out), q).run()
        items = []
        while not q.empty():
            items.append(q.get())
        ver = [kw for k, kw in items if k == "verdict"]
        errors = [kw["text"] for k, kw in items if k == "log" and kw["level"] == "error"]
        ref = reference(folders, int(gm.arm.iloc[0]))
        same = len(ref) == len(ver) and all(
            r["verdict"] == v["e"]["verdict"] and abs(r["score"] - v["e"]["score"]) < 1e-9 for r, v in zip(ref, ver))
        windows = [w for v in ver for w in v["windows"]]
        feat_err = max((abs(w.explanation.contrib.sum() - w.explanation.score) for w in windows), default=0.0)
        pc_err = max((abs(w.explanation.pc_contrib.sum() - w.explanation.score) for w in windows), default=0.0)
        good = same and not errors and feat_err < 1e-9 and pc_err < 1e-9
        ok &= good
        n_fault = sum(v["e"]["verdict"] == "FAULT DETECTED" for v in ver)
        print(f"{'OK  ' if good else 'FAIL'} {g}: {n_fault} of {len(ver)} fault verdicts | same as plain engine: {same}"
              f" | term sum error {feat_err:.1e} (features) {pc_err:.1e} (PCs) | errors: {errors or 'none'}")
    print(f"logs: {args.out}")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
