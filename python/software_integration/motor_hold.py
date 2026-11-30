"""
Spin ONE motor through C1, C2 and C3 for set hold times, talking only to the
CubePilot. It never opens the ESP32 ports (COM9 / COM10), so the live detector
(python/realtime/live_detect.py) can listen to the sensors at the same time.
plan_runner.py cannot do that: it opens the ESP32 ports itself to record.

Motor control, battery reading and the low-battery self-stop are the same code
plan_runner.py uses (its CubePilot class), with the same throttles:
C1 25%, C2 35%, C3 55%. Default holds for live tests: C1 60 s, C2 60 s, C3 90 s
(the first ~30 s after a start score high, and the detector needs 20 s more).

SAFETY: this spins a motor WITH THE PROPELLER INSTALLED. Only a person at the rig
runs it, with the drone secured in the stand, everyone clear and the physical
emergency cutoff within reach. Ctrl+C sends a software stop to all motors, but do
not rely on it.

Usage (from the repo root, with live_detect.py already running in another terminal):
    python python/software_integration/motor_hold.py --location L4
    python python/software_integration/motor_hold.py --location L4 --hold 60 60 90 --pause 5
    python python/software_integration/motor_hold.py --location L4 --dry-run   (no CubePilot, no motor)
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plan_runner as pr  # noqa: E402  (CubePilot, throttles, battery checks)

LOG = os.path.join(pr.DEFAULT_OUT, "realtime", "motor_hold_log.jsonl")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--location", required=True, help="L1 to L4 (location N = arm N = PX4 motor N)")
    ap.add_argument("--hold", type=float, nargs=3, default=[60, 60, 90], metavar=("C1_S", "C2_S", "C3_S"),
                    help="hold seconds for C1, C2, C3 (default 60 60 90)")
    ap.add_argument("--pause", type=float, default=5.0, help="seconds with the motor stopped between conditions")
    ap.add_argument("--min-battery", type=int, default=pr.MIN_BATTERY_PCT, metavar="PCT",
                    help=f"stop below this battery percent (default {pr.MIN_BATTERY_PCT})")
    ap.add_argument("--note", default="", help="free text for the log, e.g. setup and hardware")
    ap.add_argument("--dry-run", action="store_true", help="print the schedule only; no CubePilot, no motor")
    args = ap.parse_args()

    loc = args.location.upper()
    if loc not in pr.LOCATION_TO_MOTOR:
        raise SystemExit(f"Unknown location {args.location}; use L1 to L4.")
    motor = pr.LOCATION_TO_MOTOR[loc]
    pr.MIN_BATTERY_PCT = args.min_battery
    steps = [(c, pr.THROTTLE_CONDITIONS[c][0], h) for c, h in zip(("C1", "C2", "C3"), args.hold)]
    minutes = (sum(h for _, _, h in steps) + 2 * args.pause) / 60

    print(f"{loc} = PX4 motor {motor}. Schedule:")
    for c, pct, h in steps:
        print(f"  {c}: {pct}% for {h:g} s")
    print(f"  {args.pause:g} s stopped between conditions, about {minutes:.1f} min in total.")
    if args.dry_run:
        print("DRY RUN: no CubePilot connection, no motor commands.")
        return

    cube = pr.CubePilot()
    cube.connect()
    log = {"location": loc, "motor": motor, "note": args.note, "started": datetime.now().isoformat(timespec="seconds"),
           "holds": {c: h for c, _, h in steps}, "battery": []}
    try:
        battery = cube.read_battery()
        print(f"Battery: {battery}")
        log["battery"].append({"when": "start", **(battery or {})})
        problem = pr.battery_problem(battery, minutes, pr.PLAN_DRAIN_PCT_PER_MIN)
        if problem:
            print(f"Warning: {problem}. Swap the battery first unless you are sure.")

        print("\nSAFETY: motor spins WITH PROPELLER. Drone secured, area clear, physical cutoff in reach.")
        print(f"Make sure live_detect.py --location {loc} is already listening.")
        if input("Type START to spin the motor: ").strip().upper() != "START":
            print("Cancelled.")
            return

        for i, (c, pct, h) in enumerate(steps):
            if i:
                print(f"\nMotor stopped for {args.pause:g} s...")
                time.sleep(args.pause)
            cube.run_hold(motor, pct, h)
            b = cube.read_battery(wait_s=2.0)
            log["battery"].append({"when": f"after {c}", **(b or {})})
            if b:
                print(f"Battery after {c}: {b['volts']} V, {b['pct']}%")
        log["result"] = "done"
        print("\nAll three conditions done. Now press Ctrl+C once in the live_detect window.")
    except pr.LowBattery as e:
        log["result"] = f"low battery: {e}"
        print(f"\nStopped: {e}. Swap the battery and repeat this location.")
    except KeyboardInterrupt:
        log["result"] = "stopped by Ctrl+C"
        print("\nStopped by Ctrl+C.")
    finally:
        cube.close()  # sends a stop to all four motors
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as fh:
            fh.write(json.dumps(log) + "\n")
        print(f"Logged to {LOG}")


if __name__ == "__main__":
    main()
