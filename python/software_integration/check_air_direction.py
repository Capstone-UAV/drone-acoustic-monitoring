"""
Quick check after changing motors: spin each arm alone, record the mics and
vibration, and flag any arm that doesn't match the others.

An arm is flagged "maybe pushing wrong way" if its accelerometer Z swings the
opposite way from the other arms. A mic much louder than the others is shown as
extra evidence. This is a hint, so check a flagged arm by hand.

Run:  python check_air_direction.py
      python check_air_direction.py --percent 30
"""
from __future__ import annotations

import argparse

import numpy as np
import serial.tools.list_ports

import plan_runner as runner

REST_S = 2.0
SPIN_S = 5.0
MAX_PERCENT = 35
SMOOTH_S = 0.067
LOUD_RATIO = 1.5
MIC_BOARD, ACCEL_BOARD = 1, 2


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--percent", type=float, default=25)
    return parser.parse_args()


def z_swing(rest_z: np.ndarray, spin_z: np.ndarray, rate: int) -> float:
    """Largest smoothed Z movement in the first second of the spin."""
    z = spin_z.astype(float) - float(rest_z.mean())
    width = int(SMOOTH_S * rate)
    smooth = np.convolve(z, np.ones(width) / width, "valid")[:rate]
    return float(smooth[np.argmax(np.abs(smooth))])


def report(swings: dict[int, float], loudness: dict[int, float]) -> None:
    if not np.isfinite(list(swings.values()) + list(loudness.values())).all():
        print("Bad sensor readings, no result. Check the sensor boards and run again.")
        return
    typical_swing = float(np.median(list(swings.values())))
    typical_loudness = float(np.median(list(loudness.values())))
    print("\narm  Z swing  own-mic level  result")
    flagged = 0
    for arm, swing in swings.items():
        opposite = swing * typical_swing < 0
        loud = loudness[arm] > LOUD_RATIO * typical_loudness
        flagged += opposite
        note = "MAYBE PUSHING WRONG WAY" if opposite else "matches the others"
        if loud:
            note += " (mic louder than the others)"
        print(f"{arm:3d}  {swing:+7.0f}  {loudness[arm]:13.0f}  {note}")
    print("\nCheck the flagged arm by hand." if flagged else "\nNo arm stands out.")


def main() -> None:
    args = _parse_args()
    if not 0 < args.percent <= MAX_PERCENT:
        raise SystemExit(f"--percent must be above 0 and at most {MAX_PERCENT}.")

    ports = [p.device for p in serial.tools.list_ports.comports()
             if p.vid is not None and p.vid != runner.CUBEPILOT_VID]
    boards = runner.dv.open_boards(ports, runner.ESP_BAUD) if ports else {}
    if MIC_BOARD not in boards or ACCEL_BOARD not in boards:
        raise SystemExit("Both sensor boards are needed. Nothing was spun.")
    mic, accel = boards[MIC_BOARD], boards[ACCEL_BOARD]

    cube = runner.CubePilot()
    cube.connect()
    swings, loudness = {}, {}
    try:
        battery = cube.read_battery()
        print(f"Battery: {battery}")
        problem = runner.battery_problem(battery, 4 * SPIN_S / 60, runner.PLAN_DRAIN_PCT_PER_MIN)
        if problem:
            raise SystemExit(f"Not starting: {problem}.")
        print(f"\nArms 1-4, {args.percent:g}% for {SPIN_S:g} s each.")
        if runner.ask("Stand secured, area clear, cutoff in reach? Type RUN to start: ").strip().upper() != "RUN":
            print("Cancelled.")
            return
        for arm in (1, 2, 3, 4):
            print(f"\n=== ARM {arm} ===", flush=True)
            accel.start_rec()
            mic.start_rec()
            runner.wait(REST_S)
            cube.run_hold(arm, args.percent, SPIN_S)
            z = accel.stop_rec()["data"][:, 3 * (arm - 1) + 2]
            sound = mic.stop_rec()["data"][:, arm - 1].astype(float)
            split = int(REST_S * accel.rate)
            swings[arm] = z_swing(z[:split], z[split:], accel.rate)
            loudness[arm] = float(sound[int((REST_S + 2) * mic.rate):].std())
            runner.wait(2)
        report(swings, loudness)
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
