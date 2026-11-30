# drone-acoustic-monitoring: context for Claude

Read this first. It gives enough context to run the rig software and to write new scripts for it.

**Today's work:** if a file `LIVE_TEST_<date>.md` exists in this folder, read it next. It lists what changed
and what has to be done that day.

## Project in one paragraph

AeroSense is a pre-flight diagnostic station for a quadcopter (UC Applied Autonomy Lab, senior design).
The drone sits in a test stand. One motor at a time is spun at three throttle steps while a microphone
and an accelerometer on each arm record. A model trained on healthy recordings only gives
"SAFE TO FLY" or "FAULT DETECTED". Faults studied: faulty propeller (PF) and faulty motor (MF), compared
with healthy motor (MH) and healthy prop (PH). Props have 3 blades, so the main tone is 3 x shaft speed.
Team: Abhishek (ML, data), Taha (hardware, lab laptop), Muslim (software integration, motor control).

## Safety rules (never break these)

1. `plan_runner.py`, `plan_runner_gui.py`, `motor_test_runnerF.py` and `motor_hold.py` spin motors
   **with propellers installed**. Claude never runs them. Only the person at the rig does, with the drone
   secured, everyone clear and the physical power cutoff in reach. Claude may run them with `--dry-run`.
2. Any new script that commands motors must: talk to motors only through the CubePilot as below, ask the
   person to type START first, stop all motors in a `finally` block (also on Ctrl+C), keep the battery
   self-stop, and have a `--dry-run` that sends nothing. Reuse `plan_runner.CubePilot` instead of new code.
3. Never change, move or delete recorded data (`recordings/`, any `DATA/` folder). New outputs go in new files.
4. Do not edit `python/realtime/models/` or `python/realtime/aerosense_features.py` (exact copy of the
   training code). The model is re-exported from the ML repo, not edited here.
5. Work on a feature branch and commit there. Never push or force anything; the human pushes.

## Hardware and data links

| Part | Link | Details |
|---|---|---|
| ESP32 #1, mic board (board ID 1) | USB serial, usually COM9, 921600 baud | 4 mics (MAX4466), 5000 Hz each, 12-bit ADC |
| ESP32 #2, accel board (board ID 2) | USB serial, usually COM10, 921600 baud | 4 ADXL335, x/y/z, 2000 Hz each |
| CubePilot running PX4 | USB serial, found by USB vendor ID 0x2DAE, MAVLink 2 | motors, battery (BATTERY_STATUS) |

- ESP32 packets carry a CRC-16; parser in `python/packets.py`; background reader `Reader` and
  `open_boards()` in `python/drone_viewer.py`. Old firmware (no CRC) is rejected.
- **Only one program can open a serial port.** `plan_runner.py` opens both ESP32 ports to record, so it
  cannot run while `python/realtime/live_detect.py` listens. `motor_hold.py` and `motor_test_runnerF.py`
  open only the CubePilot, so they can.
- Location N = arm N = PX4 motor N = mic N = accel N (`LOCATION_TO_MOTOR` in `plan_runner.py`).
- Motor command: `MAV_CMD_DO_MOTOR_TEST`, throttle percent, re-sent every 2 s with a 3 s timeout so the
  motor stops by itself if the script dies (`CubePilot.send_motor` / `run_hold` in `plan_runner.py`).
- Throttle steps: C1 25%, C2 35%, C3 55% (C3 is about 7500 to 7900 shaft RPM).
- Battery: `CubePilot.read_battery()` gives percent and volts. Runs stop at 50%.
- Mics sit above the props facing down. Mic 4's gain trimpot is broken: leave it alone.

## Recording format

`recordings/<session or Setup_N>/<File ID>_<Physical Run ID>/` with
- `mic.csv`: `time_s, mic1_arm1 ... mic4_arm4` (raw ADC counts)
- `accel.csv`: `time_s, accel1_x ... accel4_z, accel1_vib ... accel4_vib`
- `meta.json`: plan row, rates (`boards.mic.measured_rate_hz`), packet gaps, battery start and end.

The test plan workbook is read by `plan_runner.py` (sheet `04_Data_Recording`, sections "Setup N ...",
tables starting at "File ID"). `test_plan_r3.xlsx` holds Setups 1 to 7; pass it with `--plan`.
Finished runs are tracked in `recordings/progress.json`.

## Folders

| Path | What |
|---|---|
| `arduino/` | ESP32 sketches (mic_logger, accel_logger) |
| `python/drone_viewer.py` | live viewer and manual recorder |
| `python/software_integration/` | `plan_runner.py` (automated recording), `plan_runner_gui.py`, `motor_hold.py` (one motor through C1 to C3, CubePilot only), `motor_test_runnerF.py` (interactive motor test), `telemetry_check.py`, test plan workbooks |
| `python/realtime/` | live fault detector; its own `CLAUDE.md` has the run steps and troubleshooting |

## Writing new scripts

- Python 3.10+, Windows. Dependencies: `pip install pyserial numpy scipy pandas matplotlib pymavlink openpyxl`.
- Reuse what exists: `drone_viewer.open_boards` / `Reader` for sensors, `plan_runner.CubePilot` for
  motors and battery, `drone_viewer.save_csv` / `with_vibration` for the recording format,
  `live_detect.load_folder` to read a recording.
- Test without the rig first: replay a recording (`live_detect.py --replay`) or use `--dry-run`.
- Put new scripts next to the code they belong with and add a line to the right README.
