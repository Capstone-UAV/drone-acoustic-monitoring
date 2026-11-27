"""AeroSense real-time fault detection for one drone location.

LISTEN ONLY: this script never commands the motors. Spin the motor with plan_runner.py or
QGroundControl as usual; this script reads the ESP32 boards and prints a verdict.

Test sequence per location: hold C1, C2 and C3 for at least ~25 s each (20 s of settled data
per condition is needed; the throttle step is recognised from RPM, any order works).
First verdict arrives once all three are collected, then it updates every 10 s of new data.

Live:    python live_detect.py --location L1
         python live_detect.py --location L2 --ports COM9 COM10
Replay:  python live_detect.py --location L1 --replay <C1 folder> <C2 folder> <C3 folder> [--speed 0]
         (folders hold mic.csv + accel.csv as written by drone_viewer.py / plan_runner.py;
          --speed 1 = real time, 0 = as fast as possible)

Logs go to recordings/realtime/<date_time>_<location>/ (status.csv, verdicts.csv). Live runs also save
the raw stream of all channels there (mic.csv, accel.csv, meta.json) when stopped with Ctrl+C, so the run
can be replayed afterwards: --replay <that folder>. Turn off with --no-raw.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from aerosense_model import DEFAULT, Model  # noqa: E402
from engine import DEFAULT_BANDS, MIN_PROMINENCE, Engine  # noqa: E402

POLL_S = 0.25


def arm_of(location: str) -> int:
    arm = int(location.upper().lstrip("L"))
    assert 1 <= arm <= 4, location
    return arm


class Log:
    def __init__(self, folder: Path, args):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        (folder / "run.json").write_text(json.dumps(vars(args), indent=1, default=str))
        self.fs = open(folder / "status.csv", "w", newline="")
        self.fv = open(folder / "verdicts.csv", "w", newline="")
        self.ws = csv.writer(self.fs); self.ws.writerow(["t_s", "state", "settled", "rpm", "prominence",
                                                          "C1_s", "C2_s", "C3_s"])
        self.wv = csv.writer(self.fv); self.wv.writerow(["t_s", "verdict", "score", "cutoff", "w1", "w2", "w3",
                                                          "rpm_C1", "rpm_C2", "rpm_C3", "filled_features"])

    def write(self, e):
        if e["kind"] == "status":
            c = e["collected"]
            self.ws.writerow([e["t"], e["state"], int(e["settled"]), f"{e['rpm']:.0f}", f"{e['prominence']:.1f}",
                              c["C1"], c["C2"], c["C3"]])
        else:
            w = e["window_scores"]
            self.wv.writerow([e["t"], e["verdict"], f"{e['score']:.2f}", f"{e['cutoff']:.2f}", *[f"{x:.2f}" for x in w],
                              *[f"{e['rpm'][c]:.0f}" for c in ("C1", "C2", "C3")], e["filled_features"]])
            self.fv.flush()

    def close(self):
        self.fs.close(); self.fv.close()


def show(e, quiet=False):
    if e["kind"] == "verdict":
        bar = "#" * 60
        print(f"\n{bar}\n  t={e['t']:.0f} s   {e['verdict']}   score {e['score']:.1f} (cutoff {e['cutoff']:.1f})"
              f"\n  window scores {', '.join(f'{s:.1f}' for s in e['window_scores'])}"
              f"   RPM C1 {e['rpm']['C1']:.0f}  C2 {e['rpm']['C2']:.0f}  C3 {e['rpm']['C3']:.0f}"
              + (f"\n  warning: {e['filled_features']} features could not be computed" if e["filled_features"] else "")
              + f"\n{bar}\n")
    elif not quiet:
        c = e["collected"]
        rpm = "    -" if np.isnan(e["rpm"]) else f"{e['rpm']:5.0f}"
        print(f"t={e['t']:6.0f} s  RPM {rpm}  {e['state']:>3}{' settled' if e['settled'] else '        '}"
              f"   collected  C1 {c['C1']:4.0f} s  C2 {c['C2']:4.0f} s  C3 {c['C3']:4.0f} s  (need 20 each)")


# ---------------------------------------------------------------------- replay
def load_folder(folder: Path, arm: int):
    mic = pd.read_csv(folder / "mic.csv", usecols=["time_s", f"mic{arm}_arm{arm}"])
    acc = pd.read_csv(folder / "accel.csv", usecols=["time_s", *[f"accel{arm}_{a}" for a in "xyz"]])
    t0 = max(mic.time_s.iloc[0], acc.time_s.iloc[0])  # start both streams at the same session time
    t1 = min(mic.time_s.iloc[-1], acc.time_s.iloc[-1])
    m = mic[(mic.time_s >= t0) & (mic.time_s <= t1)].iloc[:, 1].to_numpy(np.float32)
    a = acc[(acc.time_s >= t0) & (acc.time_s <= t1)].iloc[:, 1:].to_numpy(np.float32)
    return m, a


def replay(eng: Engine, folders, arm, speed, log, quiet):
    out = []
    for f in folders:
        mic, acc = load_folder(Path(f), arm)
        n = int(np.ceil(len(mic) / eng.mfs / POLL_S))
        for k in range(n):
            ms = slice(int(k * POLL_S * eng.mfs), int((k + 1) * POLL_S * eng.mfs))
            as_ = slice(int(k * POLL_S * eng.afs), int((k + 1) * POLL_S * eng.afs))
            for e in eng.feed(mic[ms], acc[as_]):
                log.write(e); show(e, quiet); out.append(e)
            if speed > 0:
                time.sleep(POLL_S / speed)
    return out


# ---------------------------------------------------------------------- raw save
def save_raw(folder: Path, boards, results, info: dict):
    """Writes mic.csv, accel.csv and meta.json in the drone_viewer / plan_runner format (all channels),
    so the run can be replayed with --replay or analysed like any recording."""
    from drone_viewer import BOARDS, save_csv, with_vibration
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"label": info.get("label"), "started": info.get("started"), "formats": ["CSV"],
            "source": "realtime/live_detect.py", "realtime": info, "boards": {}}
    for bid, res in results.items():
        r, cfg = boards[bid], BOARDS[bid]
        x = res["data"]
        t0 = r.t_offset + res["start_idx"] / r.rate
        t = t0 + np.arange(len(x)) / r.rate
        data, names, n_int = with_vibration(bid, x)
        save_csv(folder / f"{cfg['name']}.csv", t, data, names, n_int)
        mr = r.measured_rate()
        meta["boards"][cfg["name"]] = {
            "port": r.port, "board_id": bid, "rate_hz": r.rate,
            "measured_rate_hz": round(mr, 1) if mr else None,
            "channels": cfg["channels"], "samples": int(len(x)),
            "duration_s": round(len(x) / r.rate, 3), "start_time_s": round(t0, 6),
            "seq_gaps": res["seq_gaps"], "time_gaps": res["time_gaps"],
            "corrupt_blocks": res["corrupt_blocks"],
        }
    (folder / "meta.json").write_text(json.dumps(meta, indent=2))


# ---------------------------------------------------------------------- live
def live(eng: Engine, ports, baud, arm, log, quiet, raw_info=None):
    from drone_viewer import DEFAULT_PORTS, open_boards  # serial reader shared with the viewer
    boards = open_boards(ports or DEFAULT_PORTS, baud)
    if 1 not in boards or 2 not in boards:
        raise SystemExit("Both the mic board (ID 1) and the accel board (ID 2) are needed.")
    mic_r, acc_r = boards[1], boards[2]
    while mic_r.t_offset is None or acc_r.t_offset is None:
        time.sleep(0.05)
    if raw_info is not None:  # keep every sample of every channel from here until Ctrl+C
        raw_info["started"] = datetime.now().isoformat(timespec="seconds")
        for r in boards.values():
            r.start_rec()
    try:
        _listen(eng, boards, arm, log, quiet)
    finally:
        for r in boards.values():
            r.stop_flag = True
        if raw_info is not None:
            results = {b: r.stop_rec() for b, r in boards.items()}
            print("Saving raw data (mic.csv, accel.csv, meta.json). Do not press Ctrl+C again...")
            save_raw(log.folder, boards, results, raw_info)
            print(f"Raw data saved: {results[1]['data'].shape[0] / mic_r.rate:.0f} s mic, "
                  f"{results[2]['data'].shape[0] / acc_r.rate:.0f} s accel, "
                  f"gaps mic {results[1]['seq_gaps']} accel {results[2]['seq_gaps']}")


def _listen(eng: Engine, boards, arm, log, quiet):
    mic_r, acc_r = boards[1], boards[2]
    # start both streams at the same session time: skip the head of whichever board started first
    skip = {1: max(0.0, acc_r.t_offset - mic_r.t_offset) * mic_r.rate,
            2: max(0.0, mic_r.t_offset - acc_r.t_offset) * acc_r.rate}
    seen = {1: int(round(skip[1])), 2: int(round(skip[2]))}
    gaps0 = {b: (r.seq_gaps, r.time_gaps) for b, r in boards.items()}
    print(f"Listening on arm {arm}. Spin the motor through C1, C2, C3 (hold each 60 s). Ctrl+C to stop.\n")
    try:
        while True:
            time.sleep(POLL_S)
            for b, r in boards.items():
                if r.error:
                    raise SystemExit(r.error)
                g = (r.seq_gaps, r.time_gaps)
                if g != gaps0[b]:
                    print(f"warning: {r.name} board lost data (sequence/time gap); current segment restarted")
                    eng.mark_gap(); gaps0[b] = g
            got = {}
            for b, r in boards.items():
                n_new = r.n_samples - seen[b]
                if n_new <= 0:
                    got[b] = None
                    continue
                res = r.latest(n_new)
                x = res[1] if res else None
                seen[b] += 0 if x is None else len(x)
                got[b] = x
            mic = None if got[1] is None else got[1][:, arm - 1]
            acc = None if got[2] is None else got[2][:, 3 * (arm - 1): 3 * arm]
            for e in eng.feed(mic, acc):
                log.write(e); show(e, quiet)
    except KeyboardInterrupt:
        print("\nStopped.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--location", required=True, help="L1 to L4 (motor/arm under test)")
    ap.add_argument("--ports", nargs="*", help="serial ports (default: COM9 COM10, else auto)")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--replay", nargs="+", help="recording folders to replay instead of live serial")
    ap.add_argument("--speed", type=float, default=0.0, help="replay speed, 1 = real time, 0 = max")
    ap.add_argument("--model", default=DEFAULT)
    ap.add_argument("--bands", help='RPM bands as JSON, e.g. \'{"C1":[4300,5370],"C2":[5370,6500],"C3":[6500,9000]}\'')
    ap.add_argument("--min-prominence", type=float, default=MIN_PROMINENCE)
    ap.add_argument("--quiet", action="store_true", help="print verdicts only")
    ap.add_argument("--out", default=str(HERE.parent.parent / "recordings" / "realtime"))
    ap.add_argument("--no-raw", action="store_true",
                    help="live only: do not save raw mic.csv / accel.csv (saved by default)")
    ap.add_argument("--note", default="", help="free text stored in meta.json, e.g. hardware and battery voltage")
    args = ap.parse_args()

    arm = arm_of(args.location)
    bands = {k: tuple(v) for k, v in json.loads(args.bands).items()} if args.bands else DEFAULT_BANDS
    eng = Engine(Model(args.model), bands, args.min_prominence)
    folder = Path(args.out) / f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{args.location.upper()}"
    log = Log(folder, args)
    print(f"Model {args.model}: cutoff {eng.model.cutoff:.2f}, RPM bands {bands}")
    try:
        if args.replay:
            replay(eng, args.replay, arm, args.speed, log, args.quiet)
        else:
            raw = None if args.no_raw else dict(label=f"realtime_{args.location.upper()}", location=args.location.upper(),
                                                arm=arm, model=str(args.model), cutoff=eng.model.cutoff,
                                                bands=bands, note=args.note)
            live(eng, args.ports, args.baud, arm, log, args.quiet, raw)
    finally:
        log.close()
        print(f"Log: {folder}")


if __name__ == "__main__":
    main()
