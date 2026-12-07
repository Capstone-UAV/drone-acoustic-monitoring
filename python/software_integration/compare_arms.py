"""
Spin arms one at a time to compare them by ear, and estimate which is louder
from the mics. Nothing is saved.

The estimate uses the mics that are not on the compared arms, so the same mics
hear every arm. Each arm's own mic has a different gain, so own-mic levels are
shown but not compared. Sound below 100 Hz is left out so prop wash doesn't count.
Room noise is measured first: if the mics can't hear the arms over it, no estimate
is given. That's likely without props, since bare motors are much quieter.

Run:  python compare_arms.py                          (arms 3 then 4, 35%, 10 s each)
      python compare_arms.py --arms 1 2 --percent 55
"""
from __future__ import annotations

import argparse

import numpy as np
import serial.tools.list_ports

import plan_runner as runner

SPIN_UP_S = 2.0
BAND_HZ = (100, 2400)
SAME_DB = 1.0
QUIET_S = 3.0
MIN_ABOVE_QUIET = 2.0  # an arm must be at least this many times the room noise
MIC_BOARD = 1


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arms", type=int, nargs="+", default=[3, 4], choices=[1, 2, 3, 4])
    parser.add_argument("--percent", type=float, default=35)
    parser.add_argument("--seconds", type=float, default=10)
    parser.add_argument("--pause", type=float, default=3, help="seconds between arms")
    return parser.parse_args()


def band_level(samples: np.ndarray, rate: int) -> float:
    y = samples.astype(float) - samples.mean()
    freqs = np.fft.rfftfreq(len(y), 1 / rate)
    power = np.abs(np.fft.rfft(y)) ** 2 / len(y) ** 2 * 2
    return float(np.sqrt(power[(freqs >= BAND_HZ[0]) & (freqs < BAND_HZ[1])].sum()))


def mic_levels(data: np.ndarray, rate: int) -> np.ndarray:
    return np.array([band_level(data[:, c], rate) for c in range(data.shape[1])])


def verdict(levels: dict[int, np.ndarray], quiet: np.ndarray) -> str:
    arms = list(levels)
    judges = [m for m in range(4) if m + 1 not in arms] or list(range(4))
    db = {arm: float(np.mean(20 * np.log10(levels[arm][judges]))) for arm in arms}
    print(f"\nRoom noise: " + ", ".join(f"mic{m + 1} {quiet[m]:.0f}" for m in range(len(quiet))))
    print(f"Judged by mic(s) {[m + 1 for m in judges]}:")
    for arm in arms:
        heard = ", ".join(f"mic{m + 1} {levels[arm][m]:.0f}" for m in judges)
        print(f"  Arm {arm}: {heard}   (own mic{arm}: {levels[arm][arm - 1]:.0f})")
    if any(levels[arm][m] < MIN_ABOVE_QUIET * quiet[m] for arm in arms for m in judges):
        return "No estimate: those mics can barely hear the arms over the room. Go by ear."
    ranked = sorted(arms, key=db.get, reverse=True)
    gap = db[ranked[0]] - db[ranked[1]]
    if gap < SAME_DB:
        return f"About the same: arms {ranked[0]} and {ranked[1]} are within {gap:.1f} dB."
    return f"Arm {ranked[0]} is louder than arm {ranked[1]} by about {gap:.1f} dB."


def open_mic_board() -> tuple[dict, object | None]:
    ports = [p.device for p in serial.tools.list_ports.comports()
             if p.vid is not None and p.vid != runner.CUBEPILOT_VID]
    if not ports:
        print("No sensor boards found: no mic estimate, by ear only.")
        return {}, None
    boards = runner.dv.open_boards(ports, runner.ESP_BAUD)
    mic = boards.get(MIC_BOARD)
    if mic is None:
        print("Mic board not found: no mic estimate, by ear only.")
    return boards, mic


def main() -> None:
    args = _parse_args()
    if not 0 < args.percent <= 55:
        raise SystemExit("--percent must be above 0 and at most 55, the plan's top throttle.")
    if args.seconds <= SPIN_UP_S:
        raise SystemExit(f"--seconds must be above {SPIN_UP_S:g}.")

    boards, mic = open_mic_board()
    cube = runner.CubePilot()
    cube.connect()
    try:
        battery = cube.read_battery()
        print(f"Battery: {battery}")
        minutes = len(args.arms) * args.seconds / 60
        problem = runner.battery_problem(battery, minutes, runner.PLAN_DRAIN_PCT_PER_MIN)
        if problem:
            raise SystemExit(f"Not starting: {problem}.")

        print(f"\nArms {args.arms}, {args.percent:g}% for {args.seconds:g} s each.")
        if runner.ask("Stand secured, area clear, cutoff in reach? Type RUN to start: ").strip().upper() != "RUN":
            print("Cancelled.")
            return
        levels, quiet = {}, None
        if mic:
            print(f"Measuring room noise for {QUIET_S:g} s, keep quiet...")
            mic.start_rec()
            runner.wait(QUIET_S)
            quiet = mic_levels(mic.stop_rec()["data"], mic.rate)
        for i, arm in enumerate(args.arms):
            print(f"\n=== ARM {arm} ===")
            if mic:
                mic.start_rec()
            cube.run_hold(arm, args.percent, args.seconds)
            if mic:
                levels[arm] = mic_levels(mic.stop_rec()["data"][int(SPIN_UP_S * mic.rate):], mic.rate)
            if i < len(args.arms) - 1:
                runner.wait(args.pause)
        if len(levels) >= 2:
            print(verdict(levels, quiet))
    except KeyboardInterrupt:
        print("\nSTOP REQUESTED.")
    except runner.LowBattery as exc:
        print(f"\nStopped: {exc}.")
    finally:
        cube.close()
        for board in boards.values():
            board.stop_flag = True


if __name__ == "__main__":
    main()
