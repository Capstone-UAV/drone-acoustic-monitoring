"""
Plan-driven automated data collection: reads the test plan straight from
test_plan_updated.xlsx (sheet 04_Data_Recording) and drives both the motor and the
ESP32 sensor capture for every run in it.

Merges:
  - motor_test_runnerF.py  (CubePilot/PX4 motor control over MAVLink)
  - drone_viewer.py        (ESP32 mic + accelerometer data capture/saving)

Workflow (matches the plan's physical structure):
  Each "mount" = one Location (L1-L4) with one physical motor+prop installed,
  run through conditions C1 -> C2 -> C3 back to back. The script pauses
  before each mount so you can install/verify the hardware for that row,
  then on approval runs all of that mount's remaining conditions
  automatically: start sensor recording, hold the motor at the plan's
  throttle %, stop and save, label the files with the plan's File ID /
  Physical Run ID, and mark it done in progress.json. Progress survives
  across runs of the script, so you can stop and resume mid-plan (e.g.
  between battery swaps).

SAFETY: this plan runs motors WITH PROPELLERS INSTALLED. Only run with the
UAV secured in a test stand, everyone clear of the motors, and a physical
emergency cutoff within reach. Motor numbering/direction must be verified
before live testing.

Install:  uv run --with openpyxl --with pymavlink --with pyserial --with numpy --with matplotlib python plan_runner.py
          (or pip install -r requirements.txt)
Run:      python plan_runner.py
          python plan_runner.py --dry-run              (no CubePilot, exercises capture/save timing)
          python plan_runner.py --esp-ports COM3 COM6
          python plan_runner.py --redo                  (ignore progress.json, rerun everything)
          python plan_runner.py --session s2 --auto-setup 1
                (record the plan again into recordings/sessions/s2/; the original recordings
                 are never touched, and each run uses its original run's duration)

Existing run folders in recordings/ are never deleted unless --allow-replace is given.
"""
import argparse
import json
import os
import re
import shutil
import sys
import threading
import time
from datetime import datetime

import numpy as np
import openpyxl
import serial.tools.list_ports

# Must be set before importing mavutil. MAVLink 1 drops the BATTERY_STATUS
# charge_state and fault_bitmask fields that the battery checks read.
os.environ["MAVLINK20"] = "1"
from pymavlink import mavutil  # noqa: E402

# drone_viewer.py lives one directory up, in python/
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import drone_viewer as dv  # noqa: E402  (Reader, open_boards, BOARDS, save helpers)


HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PLAN = os.path.join(HERE, "test_plan_updated.xlsx")
DEFAULT_SHEET = "04_Data_Recording"

ESP_BAUD = 921600
CUBEPILOT_BAUD = 115200
CUBEPILOT_VID = 0x2DAE
# Fixed to the repo root, not the current directory, so progress.json is
# found again no matter where the script is started from.
DEFAULT_OUT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "recordings")
SESSIONS_DIR = os.path.join(DEFAULT_OUT, "sessions")

# ---------------------------------------------------------------------------
# EDIT THESE to match your frame wiring and finalized throttle values.
# Per the plan: C1/C2/C3 are steady holds; C4 (sweep) is dropped from main
# recording pending TP1A review, so it is not handled here.
# ---------------------------------------------------------------------------
# Location N = arm N = PX4 motor N = sensors mic N / accel N. Motors 1/2 and
# 3/4 are the diagonal pairs (verified on the rig).
LOCATION_TO_MOTOR = {"L1": 1, "L2": 2, "L3": 3, "L4": 4}

# (throttle percent, hold duration seconds). Plan says ~3-5 min continuous
# per condition (split into 10s clips afterward). 3 min matches the plan's
# battery budget: 4 locations x C1-C3 x 3 min ~= 36 min of a ~40 min battery,
# i.e. one setup per battery (4 min would need 48 min).
THROTTLE_CONDITIONS = {
    "C1": (25, 180),
    "C2": (35, 180),
    "C3": (55, 180),
}


# Hooks replaced by plan_runner_gui.py; the defaults are the terminal behaviour.
STOP = threading.Event()
swap_battery = None  # called with the reason; True once a new battery is in
REDO_IDS = set()  # finished File IDs to record again, replacing the old folder
RUN_SECONDS = {}  # File ID -> hold seconds; in --session mode, the original run's duration


class LowBattery(Exception):
    pass


def ask(text):
    return input(text)


def notify(kind, **data):
    pass


def wait(seconds):
    """Sleep that the GUI's Stop button can interrupt."""
    if STOP.wait(seconds):
        raise KeyboardInterrupt


MIN_BATTERY_PCT = 50
# Plan's estimate (a full battery lasts ~40 min). Replaced by the measured
# rate once MIN_DRAIN_SAMPLES runs have battery readings in progress.json.
PLAN_DRAIN_PCT_PER_MIN = 100 / 40
MIN_DRAIN_SAMPLES = 3
MIN_CONDITION_SAMPLES = 2
LOW_POLLS_TO_STOP = 2  # consecutive low readings during a run, about 4 s
BATTERY_STATE_LOW = 2  # MAV_BATTERY_CHARGE_STATE: 1 = OK, 2+ = low/critical/failed


# =========================================================
# PLAN LOADING
# =========================================================
def load_plan(path, sheet_name):
    """Parses the 04_Data_Recording-style sheet into a flat list of run dicts.
    Works off the 'Setup N - ...' section headers and 'File ID' table headers
    already in the sheet, so editing the spreadsheet (adding setups/rows)
    doesn't require touching this code."""
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet_name]
    rows = list(ws.iter_rows(values_only=True))

    runs = []
    setup_name = None
    headers = None
    in_table = False

    for row in rows:
        first = row[0]
        if isinstance(first, str) and first.startswith("Setup "):
            setup_name = first
            in_table = False
            continue
        if first == "File ID":
            headers = row
            in_table = True
            continue
        if in_table:
            if first is None:
                in_table = False
                continue
            rec = dict(zip(headers, row))
            rec["Setup"] = setup_name
            runs.append(rec)

    if not runs:
        raise SystemExit(f"No runs parsed from sheet {sheet_name!r} in {path}")
    return runs


def mount_key(run):
    """Runs sharing a physical mount share Setup + Location (same motor/prop
    installed for all conditions at that location)."""
    return (run["Setup"], run["Location"])


def group_mounts(runs):
    mounts = {}
    order = []
    for r in runs:
        k = mount_key(r)
        if k not in mounts:
            mounts[k] = []
            order.append(k)
        mounts[k].append(r)
    for k in order:
        mounts[k].sort(key=lambda r: r["Condition"])
    return [(k, mounts[k]) for k in order]


# =========================================================
# PROGRESS TRACKING (survives across script runs)
# =========================================================
def run_setting(r):
    """(throttle percent, hold seconds) for one plan row."""
    percent, seconds = THROTTLE_CONDITIONS[r["Condition"]]
    return percent, RUN_SECONDS.get(r["File ID"], seconds)


def same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def original_durations(progress):
    """File ID -> duration_s of the runs already in recordings/, read from their meta.json."""
    out = {}
    for file_id, entry in progress.items():
        meta_path = os.path.join(entry.get("folder", ""), "meta.json")
        if entry.get("status") == "done" and os.path.isfile(meta_path):
            with open(meta_path, encoding="utf-8") as fh:
                seconds = json.load(fh).get("duration_s")
            if isinstance(seconds, (int, float)) and seconds > 0:
                out[file_id] = seconds
    return out


def run_folder(out, setup_name, r):
    return os.path.join(out, "_".join(setup_name.split()[:2]),
                        f"{r['File ID']}_{dv.safe_name(r['Physical Run ID'])}")


def load_progress(path):
    if os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    return {}


def drain_pct_per_min(progress, condition_of=None, condition=None):
    """Measured battery drain from finished runs, or the plan's estimate.
    C3 sags far more than C1, so a condition's own runs are used when there
    are enough of them."""
    samples = {k: p for k, p in progress.items() if "battery_end_pct" in p}
    same = [p for k, p in samples.items() if condition_of and condition_of.get(k) == condition]
    if len(same) >= MIN_CONDITION_SAMPLES:
        chosen, label = same, f"measured over {len(same)} {condition} runs"
    elif len(samples) >= MIN_DRAIN_SAMPLES:
        chosen, label = list(samples.values()), f"measured over {len(samples)} runs"
    else:
        return PLAN_DRAIN_PCT_PER_MIN, "plan estimate"
    used = sum(p["battery_start_pct"] - p["battery_end_pct"] for p in chosen)
    minutes = sum(p["run_minutes"] for p in chosen)
    return max(used / minutes, 0.0), label


def battery_problem(battery, minutes_needed, drain):
    """Reason not to start, or None. Checks the battery's state and whether
    it would still be at or above MIN_BATTERY_PCT after minutes_needed."""
    if battery is None or battery["pct"] < 0:
        return "no battery reading from the CubePilot"
    if battery["fault"]:
        return f"battery fault reported (bitmask {battery['fault']})"
    if battery["state"] >= BATTERY_STATE_LOW:
        return f"PX4 reports the battery low (charge state {battery['state']})"
    after = battery["pct"] - minutes_needed * drain
    if after < MIN_BATTERY_PCT:
        return (f"battery {battery['pct']}% would reach about {after:.0f}% after {minutes_needed:g} min, "
                f"below the {MIN_BATTERY_PCT}% limit")
    return None


def save_progress(path, progress):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(progress, fh, indent=2)


# =========================================================
# MOTOR CONTROL (from motor_test_runnerF.py, refactored into a class so it
# can be driven programmatically instead of via its interactive CLI)
# =========================================================
class CubePilot:
    def __init__(self):
        self.vehicle = None

    def find_port(self):
        print("\nSearching for CubePilot...")
        for port in serial.tools.list_ports.comports():
            print(f"Found: {port.device} - {port.description}")
            if port.vid == CUBEPILOT_VID:
                print(f"\nCubePilot detected on {port.device}")
                return port.device
        print("\nCubePilot was NOT detected.")
        print("Connect the CubePilot USB cable and try again.")
        return None

    def connect(self):
        port = self.find_port()
        if port is None:
            raise SystemExit("No CubePilot found.")

        print("\nConnecting to CubePilot...")
        # Windows treats COM1-COM9 as reserved legacy device names, which
        # makes os.path.isfile() return True and causes pymavlink to
        # misidentify the port as a log file. The \\.\COMx form avoids that.
        if port.upper().startswith("COM"):
            port = "\\\\.\\" + port

        self.vehicle = mavutil.mavlink_connection(port, baud=CUBEPILOT_BAUD)

        print("Waiting for heartbeat...")
        # PX4 keeps its USB MAVLink link quiet until it hears from a ground
        # station, so announce ourselves as a GCS while waiting.
        heartbeat = None
        deadline = time.monotonic() + 10
        while heartbeat is None and time.monotonic() < deadline:
            self.vehicle.mav.heartbeat_send(mavutil.mavlink.MAV_TYPE_GCS,
                                            mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0, 0)
            heartbeat = self.vehicle.wait_heartbeat(timeout=1)
        if heartbeat is None:
            self.vehicle.close()
            raise SystemExit("No heartbeat received from CubePilot.")
        print("Connected to PX4.\n")

    def read_battery(self, wait_s=4.0):
        """Latest battery reading, or None. Unread telemetry piles up during a
        run, so the backlog is dropped first to get a current value."""
        self.vehicle.port.reset_input_buffer()
        self.vehicle.mav.heartbeat_send(mavutil.mavlink.MAV_TYPE_GCS,
                                        mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0, 0)
        msg = self.vehicle.recv_match(type="BATTERY_STATUS", blocking=True, timeout=wait_s)
        if msg is None:
            return None
        return self._battery_dict(msg)

    def _battery_dict(self, msg):
        battery = {"pct": msg.battery_remaining, "volts": round(msg.voltages[0] / 1000, 2),
                   "state": msg.charge_state, "fault": msg.fault_bitmask}
        notify("battery", **battery)
        return battery

    def poll_battery(self):
        """Shows the newest reading during a run without waiting for one."""
        latest = None
        while True:
            msg = self.vehicle.recv_match(type="BATTERY_STATUS", blocking=False)
            if msg is None:
                break
            latest = msg
        return None if latest is None else self._battery_dict(latest)

    def send_motor(self, motor, percent, timeout):
        self.vehicle.mav.command_long_send(
            self.vehicle.target_system,
            self.vehicle.target_component,
            mavutil.mavlink.MAV_CMD_DO_MOTOR_TEST,
            0,
            motor,
            mavutil.mavlink.MOTOR_TEST_THROTTLE_PERCENT,
            percent,
            timeout,
            1,
            mavutil.mavlink.MOTOR_TEST_ORDER_DEFAULT,
            0,
        )

    def stop_motor(self, motor):
        self.send_motor(motor, 0, 1)

    def stop_all(self):
        print("\nSTOPPING ALL MOTORS...")
        for motor in LOCATION_TO_MOTOR.values():
            try:
                self.stop_motor(motor)
                time.sleep(0.01)
            except Exception:
                pass
        print("Stop commands sent to all motors.")

    def run_hold(self, motor, percent, duration):
        print(f"\nHOLD: motor {motor} @ {percent}% for {duration}s")
        start = time.monotonic()
        low_polls = 0
        while True:
            elapsed = time.monotonic() - start
            if elapsed >= duration:
                break
            remaining = duration - elapsed
            command_timeout = max(min(3.0, remaining), 0.5)
            self.send_motor(motor, percent, command_timeout)
            print(f"{elapsed:.1f}/{duration} sec - {percent}%")
            battery = self.poll_battery()
            if battery is not None:
                low_polls = low_polls + 1 if 0 <= battery["pct"] <= MIN_BATTERY_PCT else 0
            if low_polls >= LOW_POLLS_TO_STOP:
                self.stop_motor(motor)
                raise LowBattery(f"battery reached {battery['pct']}% during the run")
            wait(min(2.0, remaining))
        self.stop_motor(motor)
        print("Condition complete.")

    def close(self):
        if self.vehicle is not None:
            try:
                self.stop_all()
            except Exception as exc:
                print(f"Warning: unable to confirm software stop: {exc}")
            finally:
                self.vehicle.close()
            print("CubePilot connection closed.")


# =========================================================
# RECORDING SAVE (adapted from drone_viewer.Viewer.write_recording,
# headless: no figure/buttons, just the Reader threads + a label)
# =========================================================
def start_recording(readers):
    for r in readers.values():
        r.start_rec()


def stop_and_save(readers, results, folder, label, formats, extra_meta=None):
    os.makedirs(folder, exist_ok=True)
    meta = {"label": label, "saved": datetime.now().isoformat(timespec="seconds"),
            "formats": formats, "boards": {}}
    if extra_meta:
        meta.update(extra_meta)
    npz = {}
    for bid, res in results.items():
        r, cfg = readers[bid], dv.BOARDS[bid]
        x = res["data"]
        t0 = r.t_offset + res["start_idx"] / r.rate
        t = t0 + np.arange(len(x)) / r.rate
        if "CSV" in formats:
            data, names_, n_int = dv.with_vibration(bid, x)
            dv.save_csv(os.path.join(folder, f"{cfg['name']}.csv"), t, data, names_, n_int)
        if "WAV" in formats and cfg["name"] == "mic":
            for c, ch in enumerate(cfg["channels"]):
                dv.save_wav(os.path.join(folder, f"{ch}.wav"), x[:, c], r.rate)
        if "NPZ" in formats:
            npz[cfg["name"]] = x
            npz[f"{cfg['name']}_t0"] = t0
            npz[f"{cfg['name']}_rate"] = r.rate
        mr = r.measured_rate()
        meta["boards"][cfg["name"]] = {
            "port": r.port, "board_id": bid, "rate_hz": r.rate,
            "measured_rate_hz": round(mr, 1) if mr else None,
            "channels": cfg["channels"], "samples": int(len(x)),
            "duration_s": round(len(x) / r.rate, 3), "start_time_s": round(t0, 6),
            "seq_gaps": res["seq_gaps"], "time_gaps": res["time_gaps"],
            "corrupt_blocks": res["corrupt_blocks"],
        }
    if npz:
        np.savez(os.path.join(folder, "data.npz"), **npz)
    with open(os.path.join(folder, "meta.json"), "w") as fh:
        json.dump(meta, fh, indent=2)
    print(f"Saved {os.path.basename(folder)}")


# =========================================================
# MAIN
# =========================================================
def main():
    global MIN_BATTERY_PCT
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", default=DEFAULT_PLAN, help="path to the test plan .xlsx")
    ap.add_argument("--sheet", default=DEFAULT_SHEET, help="sheet name to read runs from")
    ap.add_argument("--esp-ports", nargs="*", help="ESP32 serial ports, e.g. COM3 COM6 (default: auto-detect)")
    ap.add_argument("--esp-baud", type=int, default=ESP_BAUD)
    ap.add_argument("--out", default=DEFAULT_OUT, help="output directory (default: <repo>/recordings)")
    ap.add_argument("--pause", type=float, default=5.0, help="seconds between conditions within a mount")
    ap.add_argument("--formats", nargs="*", default=["CSV"], choices=["CSV", "WAV", "NPZ"],
                     help="which formats to save per run (default: CSV)")
    ap.add_argument("--dry-run", action="store_true",
                     help="skip the CubePilot entirely; just exercise ESP32 capture/saving timing")
    ap.add_argument("--redo", action="store_true", help="ignore progress.json and rerun everything")
    ap.add_argument("--redo-ids", nargs="*", default=[], metavar="ID",
                     help="finished File IDs to record again; the old folder is replaced once the new run saves")
    ap.add_argument("--duration", type=float, metavar="SECONDS",
                     help="seconds per condition for this launch (default: THROTTLE_CONDITIONS)")
    ap.add_argument("--min-battery", type=int, default=MIN_BATTERY_PCT, metavar="PCT",
                     help=f"battery limit in percent (default {MIN_BATTERY_PCT}); a higher value tests the self-stop")
    ap.add_argument("--session", metavar="NAME",
                     help="record into recordings/sessions/NAME (a new session of the same plan); "
                          "each run uses its original run's duration unless --duration is given")
    ap.add_argument("--allow-replace", action="store_true",
                     help="allow --redo/--redo-ids to delete run folders in the main recordings/ folder")
    ap.add_argument("--auto-setup", type=int, metavar="N",
                     help="run only setup N without APPROVE prompts, then stop (hardware must already be installed)")
    args = ap.parse_args()
    MIN_BATTERY_PCT = args.min_battery
    REDO_IDS.update(args.redo_ids)
    main_progress = load_progress(os.path.join(DEFAULT_OUT, "progress.json"))
    if args.session:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", args.session) or args.session == "original":
            raise SystemExit("--session: use letters, digits, _ or - (and not 'original').")
        if not same_path(args.out, DEFAULT_OUT):
            raise SystemExit("--session picks its own folder (recordings/sessions/NAME); don't combine it with --out.")
        args.out = os.path.join(SESSIONS_DIR, args.session)
        os.makedirs(args.out, exist_ok=True)
        if args.duration is None:
            RUN_SECONDS.update(original_durations(main_progress))
        print(f"Session {args.session}: saving to {args.out}. The original recordings are not touched.")
    if args.duration is not None:
        if args.duration <= 0:
            raise SystemExit("--duration must be positive.")
        for condition, (percent, _) in THROTTLE_CONDITIONS.items():
            THROTTLE_CONDITIONS[condition] = (percent, args.duration)

    # ---- Load plan + progress ----
    runs = load_plan(args.plan, args.sheet)
    condition_of = {r["File ID"]: r["Condition"] for r in runs}
    unknown = sorted({r["Condition"] for r in runs} - set(THROTTLE_CONDITIONS))
    if unknown:
        raise SystemExit(f"No throttle/duration configured for condition(s) {unknown}. "
                          f"Edit THROTTLE_CONDITIONS at the top of this file.")
    mounts = group_mounts(runs)
    if args.auto_setup is not None:
        # Limited to one setup: the next setup needs a hardware swap first.
        mounts = [m for m in mounts if m[0][0].startswith(f"Setup {args.auto_setup} ")]
        if not mounts:
            raise SystemExit(f"Setup {args.auto_setup} is not in the plan.")
        runs = [r for _, mount_runs in mounts for r in mount_runs]

    progress_path = os.path.join(args.out, "progress.json")
    progress = {} if args.redo else load_progress(progress_path)
    # A new session starts with no battery history; borrow the original session's for the drain estimate.
    def drain_history():
        return {**main_progress, **progress} if args.session else progress

    total = len(runs)
    done = sum(1 for r in runs if progress.get(r["File ID"], {}).get("status") == "done")
    print(f"Plan loaded: {len(mounts)} mounts, {total} runs total, {done} already done.")

    # ---- ESP32 boards (mic + accel) ----
    # Skip the CubePilot: probing it as an ESP32 holds its port open right
    # when cube.connect() needs it.
    esp_ports = args.esp_ports or [p.device for p in serial.tools.list_ports.comports()
                                   if p.vid is not None and p.vid != CUBEPILOT_VID]
    if not esp_ports:
        raise SystemExit("No USB serial ports found. Are the ESP32s plugged in?")
    print("Checking ports:", ", ".join(esp_ports))
    readers = dv.open_boards(esp_ports, args.esp_baud)
    if len(readers) < 2:
        print("Warning: not both ESP32 boards were found; continuing with what is connected.")

    # ---- CubePilot ----
    cube = None
    if not args.dry_run:
        cube = CubePilot()
        cube.connect()
        battery = cube.read_battery()
        drain, drain_source = drain_pct_per_min(drain_history())
        print(f"Battery: {battery}. Drain {drain:.2f} %/min ({drain_source}).")
        if args.auto_setup is not None:
            pending_min = sum(run_setting(r)[1] for r in runs
                              if progress.get(r["File ID"], {}).get("status") != "done") / 60
            problem = battery_problem(battery, pending_min, drain)
            if problem and swap_battery:
                print(f"Battery may need a swap during this setup: {problem}.")
            elif problem:
                cube.close()
                raise SystemExit(f"Not starting auto mode: {problem}.")

    print()
    print("======================================")
    print("SAFETY")
    print("======================================")
    print("This plan spins motors WITH PROPELLERS INSTALLED.")
    print("Confirm: UAV secured in its test stand, area clear, physical")
    print("emergency cutoff within reach, motor numbering verified.")
    if args.dry_run:
        print("DRY RUN: no motor commands will be sent.")
    print()
    notify("done_runs", items=[(r["File ID"], r["Physical Run ID"], f"{r['Motor']} + {r['Prop']}")
                               for r in runs if progress.get(r["File ID"], {}).get("status") == "done"])
    if ask("Type START to begin working through the plan: ").strip().upper() != "START":
        print("Cancelled.")
        for r in readers.values():
            r.stop_flag = True
        if cube:
            cube.close()
        return

    # Never delete a run in the main recordings/ folder by accident (redo, or progress.json lost).
    if same_path(args.out, DEFAULT_OUT) and not args.allow_replace:
        would_replace = [r["File ID"] for (setup_name, _), mount_runs in mounts for r in mount_runs
                         if (progress.get(r["File ID"], {}).get("status") != "done" or r["File ID"] in REDO_IDS)
                         and os.path.isdir(run_folder(args.out, setup_name, r))]
        if would_replace:
            for r in readers.values():
                r.stop_flag = True
            if cube:
                cube.close()
            raise SystemExit(f"Refusing to overwrite recordings in {args.out}: {', '.join(would_replace)}. "
                             f"To record them again, use --session NAME (keeps the originals). "
                             f"To really replace them, add --allow-replace.")

    battery_stop = False

    try:
        for (setup_name, location), mount_runs in mounts:
            pending = [r for r in mount_runs
                       if progress.get(r["File ID"], {}).get("status") != "done" or r["File ID"] in REDO_IDS]
            if not pending:
                continue

            sample = mount_runs[0]
            print("\n======================================")
            print(f"{setup_name} | {location}: motor {sample['Motor']}, prop {sample['Prop']} "
                  f"({sample['Class']})")
            print("======================================")
            print("Pending runs this mount:")
            for r in pending:
                percent, duration = run_setting(r)
                print(f"  {r['File ID']}  {r['Condition']} ({percent}% / {duration}s)  "
                      f"[{r['Physical Run ID']}]")

            if args.auto_setup is not None:
                print(f"Auto mode: starting in {args.pause:g}s. Ctrl+C stops all motors.")
                wait(args.pause)
                choice = "APPROVE"
            else:
                choice = ask("Mount ready - type APPROVE to run, S to skip, Q to quit: ").strip().upper()
            if choice == "Q":
                break
            if choice != "APPROVE":
                print("Skipped.")
                continue

            motor_channel = LOCATION_TO_MOTOR[location]
            for i, r in enumerate(pending):
                percent, duration = run_setting(r)
                print(f"\n--- {r['File ID']} ({r['Condition']}): motor {motor_channel} "
                      f"@ {percent}% for {duration}s ---")

                while True:
                    battery = None
                    if cube:
                        battery = cube.read_battery()
                        drain, drain_source = drain_pct_per_min(drain_history(), condition_of, r["Condition"])
                        print(f"Battery: {battery}. Drain {drain:.2f} %/min ({drain_source}).")
                        problem = battery_problem(battery, duration / 60, drain)
                        while problem and swap_battery and swap_battery(problem):
                            battery = cube.read_battery()
                            print(f"Battery after swap: {battery}.")
                            problem = battery_problem(battery, duration / 60, drain)
                        if problem:
                            print(f"\nSTOPPING BEFORE {r['File ID']}: {problem}.")
                            print("Swap the battery and run the same command to resume.")
                            battery_stop = True
                            break

                    notify("run", file_id=r["File ID"], run_id=r["Physical Run ID"], motor=motor_channel,
                           percent=percent, duration=duration, hardware=f"{r['Motor']} + {r['Prop']}",
                           done=sum(1 for x in runs if progress.get(x["File ID"], {}).get("status") == "done"),
                           total=total)
                    start_recording(readers)
                    try:
                        if args.dry_run:
                            wait(duration)
                        else:
                            cube.run_hold(motor_channel, percent, duration)
                        break
                    except LowBattery as exc:
                        for reader in readers.values():
                            reader.stop_rec()
                        print(f"\nSTOPPED {r['File ID']}, not saved: {exc}.")
                        if swap_battery and swap_battery(str(exc)):
                            continue
                        print("Swap the battery and run the same command to resume.")
                        battery_stop = True
                        break
                if battery_stop:
                    break

                # Stop recording first: the battery read below takes a few seconds with the motor off.
                results = {bid: reader.stop_rec() for bid, reader in readers.items()}
                folder = run_folder(args.out, setup_name, r)
                # A redo lands on the same path: keep the old run until the new one has saved.
                save_to = folder + "_new" if os.path.isdir(folder) else folder
                extra_meta = {k: v for k, v in r.items()}
                extra_meta["motor_channel"] = motor_channel
                extra_meta["throttle_percent"] = percent
                extra_meta["duration_s"] = duration
                extra_meta["dry_run"] = args.dry_run
                if args.session:
                    extra_meta["session"] = args.session
                battery_end = cube.read_battery() if cube else None
                extra_meta["battery_start"] = battery
                extra_meta["battery_end"] = battery_end
                stop_and_save(readers, results, save_to, r["File ID"], args.formats, extra_meta)
                if save_to != folder:
                    shutil.rmtree(folder)
                    os.rename(save_to, folder)

                old_folder = progress.get(r["File ID"], {}).get("folder")
                progress[r["File ID"]] = {
                    "status": "done",
                    "folder": folder,
                    "saved_at": datetime.now().isoformat(timespec="seconds"),
                }
                if battery and battery_end and battery_end["pct"] >= 0:
                    progress[r["File ID"]].update(battery_start_pct=battery["pct"],
                                                  battery_end_pct=battery_end["pct"],
                                                  run_minutes=duration / 60)
                save_progress(progress_path, progress)
                if r["File ID"] in REDO_IDS:
                    REDO_IDS.discard(r["File ID"])
                    if old_folder and old_folder != folder and os.path.isdir(old_folder):
                        shutil.rmtree(old_folder)
                        print(f"Replaced the old recording: {old_folder}")

                notify("saved", file_id=r["File ID"],
                       done=sum(1 for x in runs if progress.get(x["File ID"], {}).get("status") == "done"),
                       total=total)
                if i < len(pending) - 1:
                    wait(args.pause)

            if battery_stop:
                break
            print(f"Mount complete ({setup_name} | {location}). Ready for the next hardware swap.")

        print("\nAll pending runs complete (or quit early). Progress saved.")

    except KeyboardInterrupt:
        print("\nEMERGENCY STOP REQUESTED.")

    except Exception as exc:
        print(f"Run aborted due to an error: {exc}")
        raise

    finally:
        if cube:
            cube.close()
        for r in readers.values():
            r.stop_flag = True
        for r in readers.values():
            r.join(timeout=1)
        print("Done.")


if __name__ == "__main__":
    main()
