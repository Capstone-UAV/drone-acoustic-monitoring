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

Install:  pip install -r requirements.txt
Run:      python plan_runner.py
          python plan_runner.py --dry-run              (no CubePilot, exercises capture/save timing)
          python plan_runner.py --esp-ports COM3 COM6
          python plan_runner.py --redo                  (ignore progress.json, rerun everything)
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

import numpy as np
import openpyxl
import serial.tools.list_ports
from pymavlink import mavutil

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

# ---------------------------------------------------------------------------
# EDIT THESE to match your frame wiring and finalized throttle values.
# Per the plan: C1/C2/C3 are steady holds; C4 (sweep) is dropped from main
# recording pending TP1A review, so it is not handled here.
# ---------------------------------------------------------------------------
# Locations are numbered around the frame; PX4 quad-X motors 1/2 and 3/4 are
# the diagonal pairs (verified on the rig), matching the plan's L1/L3 and
# L2/L4 diagonals. Sensor N sits on motor N's arm, so L2 uses mic3/accel3.
LOCATION_TO_MOTOR = {"L1": 1, "L2": 3, "L3": 2, "L4": 4}

# (throttle percent, hold duration seconds). Plan says ~3-5 min continuous
# per condition (split into 10s clips afterward). 3 min matches the plan's
# battery budget: 4 locations x C1-C3 x 3 min ~= 36 min of a ~40 min battery,
# i.e. one setup per battery (4 min would need 48 min).
THROTTLE_CONDITIONS = {
    "C1": (25, 180),
    "C2": (35, 180),
    "C3": (55, 180),
}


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
def load_progress(path):
    if os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    return {}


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
        while True:
            elapsed = time.monotonic() - start
            if elapsed >= duration:
                break
            remaining = duration - elapsed
            command_timeout = max(min(3.0, remaining), 0.5)
            self.send_motor(motor, percent, command_timeout)
            print(f"{elapsed:.1f}/{duration} sec - {percent}%")
            time.sleep(min(2.0, remaining))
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


def stop_and_save(readers, folder, label, formats, extra_meta=None):
    results = {bid: r.stop_rec() for bid, r in readers.items()}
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
    args = ap.parse_args()

    # ---- Load plan + progress ----
    runs = load_plan(args.plan, args.sheet)
    unknown = sorted({r["Condition"] for r in runs} - set(THROTTLE_CONDITIONS))
    if unknown:
        raise SystemExit(f"No throttle/duration configured for condition(s) {unknown}. "
                          f"Edit THROTTLE_CONDITIONS at the top of this file.")
    mounts = group_mounts(runs)

    progress_path = os.path.join(args.out, "progress.json")
    progress = {} if args.redo else load_progress(progress_path)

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
    if input("Type START to begin working through the plan: ").strip().upper() != "START":
        print("Cancelled.")
        for r in readers.values():
            r.stop_flag = True
        if cube:
            cube.close()
        return

    session_dir = os.path.join(args.out, datetime.now().strftime("%Y%m%d_%H%M%S"))

    try:
        for (setup_name, location), mount_runs in mounts:
            pending = [r for r in mount_runs
                       if progress.get(r["File ID"], {}).get("status") != "done"]
            if not pending:
                continue

            sample = mount_runs[0]
            print("\n======================================")
            print(f"{setup_name} | {location}: motor {sample['Motor']}, prop {sample['Prop']} "
                  f"({sample['Class']})")
            print("======================================")
            print("Pending runs this mount:")
            for r in pending:
                percent, duration = THROTTLE_CONDITIONS[r["Condition"]]
                print(f"  {r['File ID']}  {r['Condition']} ({percent}% / {duration}s)  "
                      f"[{r['Physical Run ID']}]")

            choice = input("Mount ready - type APPROVE to run, S to skip, Q to quit: ").strip().upper()
            if choice == "Q":
                break
            if choice != "APPROVE":
                print("Skipped.")
                continue

            motor_channel = LOCATION_TO_MOTOR[location]
            for i, r in enumerate(pending):
                percent, duration = THROTTLE_CONDITIONS[r["Condition"]]
                print(f"\n--- {r['File ID']} ({r['Condition']}): motor {motor_channel} "
                      f"@ {percent}% for {duration}s ---")

                start_recording(readers)
                if args.dry_run:
                    time.sleep(duration)
                else:
                    cube.run_hold(motor_channel, percent, duration)

                folder = os.path.join(session_dir, f"{r['File ID']}_{dv.safe_name(r['Physical Run ID'])}")
                extra_meta = {k: v for k, v in r.items()}
                extra_meta["motor_channel"] = motor_channel
                extra_meta["throttle_percent"] = percent
                extra_meta["duration_s"] = duration
                extra_meta["dry_run"] = args.dry_run
                stop_and_save(readers, folder, r["File ID"], args.formats, extra_meta)

                progress[r["File ID"]] = {
                    "status": "done",
                    "folder": folder,
                    "saved_at": datetime.now().isoformat(timespec="seconds"),
                }
                save_progress(progress_path, progress)

                if i < len(pending) - 1:
                    time.sleep(args.pause)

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
