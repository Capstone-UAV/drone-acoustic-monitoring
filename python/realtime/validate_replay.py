"""Check the real-time pipeline against the offline holdout result before using it on the rig.

1. Features: the copied aerosense_features.py must give the same numbers as the training code
   (needs the ML-diagnostics R2_modeling folder, --ml path).
2. Replay: every holdout test group of the r2 release (S2-L4, S1-L4, all of Setup 3) is replayed
   C1 -> C2 -> C3 through the same Engine the live script uses. Expected: S2-L4 all SAFE,
   faults mostly FAULT, S1-L4 some false alarms (HTest003 battery sag), as in the offline test.

Usage: python validate_replay.py --r2 <r2 release folder with manifest.csv> [--ml <R2_modeling folder>]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import aerosense_features as af  # noqa: E402
from engine import Engine  # noqa: E402
from live_detect import load_folder  # noqa: E402

TEST_GROUPS = ["S2-L4", "S1-L4", "S3-L1", "S3-L2", "S3-L3", "S3-L4"]


def check_features(ml: Path, r2: Path, m: pd.DataFrame):
    sys.path.insert(0, str(ml))
    import features as ref  # training copy
    row = m.iloc[0]
    arm = int(row.arm)
    mic, acc = load_folder(r2 / row.folder, arm)
    seg_m, seg_a = mic[50000:100000], acc[20000:40000]
    a, b = af.segment_features(seg_m, seg_a, "C1"), ref.segment_features(seg_m, seg_a, "C1")
    assert a.keys() == b.keys()
    diff = max(abs(a[k] - b[k]) for k in a if np.isfinite(a[k]))
    print(f"feature check: {len(a)} features, max abs difference vs training code {diff:.2e}")
    assert diff < 1e-9


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--r2", required=True)
    ap.add_argument("--ml", help="ML-diagnostics R2_modeling folder (for the feature check)")
    args = ap.parse_args()
    r2 = Path(args.r2)
    m = pd.read_csv(r2 / "manifest.csv")
    m["group"] = "S" + m.setup.astype(str) + "-" + m.location
    if args.ml:
        check_features(Path(args.ml), r2, m)

    rows = []
    for g in TEST_GROUPS:
        gm = m[m.group == g].sort_values("condition")
        arm = int(gm.arm.iloc[0])
        eng = Engine()
        events = []
        for r in gm.itertuples():
            mic, acc = load_folder(r2 / r.folder, arm)
            step = int(0.25 * eng.mfs), int(0.25 * eng.afs)
            for k in range(int(np.ceil(len(mic) / step[0]))):
                events += eng.feed(mic[k * step[0]:(k + 1) * step[0]], acc[k * step[1]:(k + 1) * step[1]])
            eng.mark_gap()  # motor stops between recordings
        v = [e for e in events if e["kind"] == "verdict"]
        st = pd.DataFrame([e for e in events if e["kind"] == "status"])
        n_fault = sum(e["verdict"] == "FAULT DETECTED" for e in v)
        rows.append(dict(group=g, hardware=f"{gm.motor.iloc[0]}+{gm.prop.iloc[0]}", truth=gm["class"].iloc[0],
                         verdicts=len(v), fault_verdicts=n_fault,
                         median_score=round(float(np.median([e["score"] for e in v])), 1) if v else None,
                         first_verdict_s=v[0]["t"] if v else None,
                         settled_s={c: int((st.state == c).sum()) for c in ("C1", "C2", "C3")}))
        print(rows[-1])
    out = pd.DataFrame(rows)
    print("\n" + out.to_string(index=False))


if __name__ == "__main__":
    main()
