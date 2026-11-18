# Running the AeroSense real-time detector (instructions for Claude)

You are helping a team member run a fault detector on a quadcopter test stand. Read this whole file
before running anything.

## What this is

A drone sits in a test stand. Each arm has one microphone and one accelerometer, read by two ESP32
boards over USB serial. One motor at a time is spun at three throttle steps (C1, C2, C3). The script
`live_detect.py` listens to the sensors of that motor's arm and prints **SAFE TO FLY** or
**FAULT DETECTED**.

The model was trained offline on healthy recordings only (repo Capstone-UAV/ML-diagnostics,
branch feature/r2-modeling, `R2_modeling/export_realtime_model.py`). It scores how far the sound and
vibration are from healthy. Details are in `README.md` in this folder.

## Current status (read first, updated 2026-11-27)

- 2026-11-18 first live run: healthy L4 (MH4 + PH4) gave FAULT DETECTED on every update, scores 34 to 40
  (cutoff 21.7). The same arm recorded the same day and replayed offline scores about 5 to 6. Cause unknown.
  Suspects: the live serial path, board timing, arm 4 wiring, battery. No raw data was saved that day.
- Since 2026-11-27 live runs save the raw stream (`mic.csv`, `accel.csv`, `meta.json`) by default, so every
  live run can be replayed afterwards. Always keep this on during tests.
- Offline, scores are high in the first ~30 s after a motor starts. Hold each throttle step **60 s**, not
  25 s, so the later verdicts use data after that warm-up. Do not judge from the first verdict.
- `plan_runner.py` opens the same ESP32 ports, so it cannot run while `live_detect.py` listens. During live
  tests the motor is spun with `python/software_integration/motor_hold.py`, which talks only to the
  CubePilot (C1 25% 60 s, C2 35% 60 s, C3 55% 90 s, battery read before and after).
- The checklist for a test day is `LIVE_TEST_<date>.md` in the repo root; the full plan is a Claude Doc
  ("Live Test Day Plan") owned by Abhishek.

## Safety rules (do not break these)

1. `live_detect.py`, `check_debug_session.py` and `validate_replay.py` only read data. They never move a motor.
   `detect_gui.py` only reads data **unless someone presses Run motor... without `--motor-dry-run`**: that spins a
   motor with props on (`motor_control.py`). Claude may launch `detect_gui.py` and test the motor flow only with
   `--motor-dry-run`. Never press Run, call `request_motor_run`/`MotorController.run_plan` in real mode, or tell
   the human it is safe to; the human at the rig does that.
2. `python/software_integration/plan_runner.py`, `motor_test_runnerF.py` and `motor_hold.py` spin motors **with props on**.
   Never run them yourself. Only a human at the rig starts the motors. If asked to, use `--dry-run`
   only, or tell the human to run the command themselves.
3. Never change, move or delete recorded data (`recordings/`, the `DATA/` folder).
4. Do not change the model files in `models/` or the feature code. If the model must change, it is
   re-exported from the ML-diagnostics repo, not edited here.
5. Commit only on a feature branch; never push. The human pushes.

## Setup (once per machine)

```
pip install pyserial numpy scipy pandas matplotlib
```
Run every command from the repo root (`drone-acoustic-monitoring/`). The scripts work on Windows
(Git Bash or PowerShell) and need Python 3.10 or newer.

## Step 1: check the code works without the rig (replay)

Replay a saved recording of one location, C1 then C2 then C3:
```
python python/realtime/live_detect.py --location L4 --replay <C1 folder> <C2 folder> <C3 folder>
```
Each folder must contain `mic.csv` and `accel.csv` (the format written by `drone_viewer.py` and
`plan_runner.py`). Expected: status lines with RPM and seconds collected, then verdict blocks.

Full check against the known result (needs the r2 data release and the ML repo on disk):
```
python python/realtime/validate_replay.py --r2 <folder with manifest.csv> --ml <ML-diagnostics/R2_modeling>
```
Expected: `feature check ... max abs difference 0.00e+00`, then a table. On 2026-11-18 it gave
S2-L4 0 of 16 fault verdicts, S3 faults 23 of 28. A big change from that means something is broken. Stop
and report it.

## Step 2: live run at the rig

1. Plug in both ESP32 boards. `detect_gui.py` scans every USB serial port except the CubePilot and the boards
   identify themselves; `live_detect.py` defaults to COM9 COM10. Close the Arduino
   Serial Monitor and `drone_viewer.py` first (only one program can open a port).
2. Ask the human which location is being tested (L1 to L4). Use the same label as the test plan /
   `plan_runner.py`. The script reads the sensors of arm N for location LN.
3. Start the detector:
   ```
   python python/realtime/live_detect.py --location L1
   ```
   Other ports: `--ports COM3 COM6` (any order; the boards identify themselves).
   Fewer lines on screen: `--quiet` (verdicts only).
   Add a note with the hardware and battery voltage, it is stored in `meta.json`:
   `--note "S6 L4 MH4+PH4, battery 16.6 V"`.
4. Tell the human to spin that motor from a second terminal with
   `python python/software_integration/motor_hold.py --location L1` (they type START). It holds
   **C1 60 s, C2 60 s, C3 90 s**, in that order.
   (Throttles C1 25%, C2 35%, C3 55%.) 25 s per step is the minimum for a verdict, but the first ~30 s
   after a start score high, so only verdicts after C3 has run 50 s count.
5. Watch the status lines:
   - `RPM` should read roughly C1 ~5000, C2 ~5750, C3 ~7450, and the step name should match.
   - `settled` means that second of data is being kept.
   - `collected` counts seconds per step; each needs 20.
6. The first verdict appears once all three steps have 20 s. It updates every 10 s after that.
7. Ctrl+C **once** to stop. The script then writes the raw data; wait for `Raw data saved` and the
   log folder path. A second Ctrl+C during saving loses the raw files.
8. Check the raw save right away by replaying it:
   `python python/realtime/live_detect.py --location L4 --replay <that log folder> --quiet`.
   Live and replay verdicts should match within about 0.1. If live scores are high but the replay of
   the same files is low, the problem is in the live path. If both are high, it is in the data.

## Debug window (preferred for testing)

`python python/realtime/detect_gui.py` opens a window with the same detector plus every intermediate value
(board health, RPM and step, settled seconds, spectra, score history, per-feature score terms, event log).
Replay a manifest group first: `--replay-dir recordings --group S3-L4 --start`. Before trusting it on a new
machine run `python python/realtime/check_debug_session.py --rec recordings` (all lines must say OK).
To spin the motor from the same window: **Run motor...** (motor, throttle % and seconds per step; default
C1 25% / C2 35% / C3 55%, 50 s each, back to back; about 3 verdicts, then a run summary). It can start the Live detector first and waits for both
boards before the motor starts. **STOP MOTORS** or **Esc** stops it. Check the flow without spinning:
`--motor-dry-run`. Needs `pymavlink` and `openpyxl` too (it reuses `plan_runner.CubePilot`).
When something looks wrong, press Save snapshot and read the `snapshot_*.json` in the log folder: it has the
panel text, events and every feature value, z and score term of the last verdict.

## Reading the result

```
t=386 s   SAFE TO FLY   score 6.6 (cutoff 21.7)
window scores 6.1, 6.6, 7.0   RPM C1 5003  C2 5708  C3 7439
```
- `score` = median of three window scores. Above `cutoff` gives FAULT DETECTED.
- Healthy runs usually score about 3 to 15; faults about 18 to 40.
- Judge from several updates, not one. A score just above the cutoff is borderline. Say so.
- `warning: N features could not be computed` means some inputs were missing. Treat that verdict as unreliable.

Logs: `recordings/realtime/<date_time>_<location>/` holds `status.csv` (each second: step, RPM),
`verdicts.csv` (each verdict), `run.json` (the settings used) and, for live runs, the raw
`mic.csv`, `accel.csv` (all 4 mics, all 12 accel axes, same format as plan_runner) and `meta.json`
(board rates, packet gaps, location, cutoff, note). `--no-raw` turns raw saving off; do not use it in tests.
Raw files are about 20 MB per minute of listening (a 4 min run is about 80 MB); they are git ignored with the rest of `recordings/`.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `Could not open COMx` | Port busy or wrong | Close Serial Monitor / drone_viewer; check Device Manager for the COM numbers; pass `--ports` |
| `board runs old firmware (no CRC)` | Old sketch on the ESP32 | Human must upload the current sketch from `arduino/` |
| Stays `OFF` while the motor spins | Weak motor tone at the mic, or wrong location | Check `--location`; try `--min-prominence 10` |
| Wrong step name (e.g. C3 shown as C2) | RPM outside the default bands, often battery sag | Charge or swap the battery; or set bands, e.g. `--bands '{"C1":[4300,5370],"C2":[5370,6500],"C3":[6500,9000]}'` |
| `collected` keeps resetting | Throttle not steady, or serial data loss (a warning is printed) | Hold the throttle steady; check USB cables |
| No verdict ever | One step never reached 20 s settled | Check which step has under 20 in `collected` and hold it longer |

## Known limits (tell the human when relevant)

- Only one healthy motor + prop pairing was available for testing. A pairing the model never saw can
  give false alarms.
- Prop faults are missed more often than motor (bearing) faults.
- This is a prototype for testing, not a flight approval.

## Files in this folder

| File | Role |
|---|---|
| `live_detect.py` | Command line entry point: live serial or replay |
| `engine.py` | Finds the throttle step from RPM, collects settled data, votes, gives the verdict |
| `aerosense_features.py` | Feature code, an exact copy of the training code |
| `aerosense_model.py` | Loads `models/*.npz` + `.json` and scores (numpy only) |
| `validate_replay.py` | Checks features and replays the r2 holdout groups |
| `detect_gui.py` | Debug window: live or replay, all intermediate values on screen |
| `debug_model.py` | Model subclass that records scored rows and splits scores into per-feature terms |
| `motor_control.py` | Spins one motor through throttle steps over the CubePilot (props on); used by the Run motor button |
| `check_debug_session.py` | Headless check that the debug window's pipeline matches the plain Engine |
| `models/aerosense_r2_v1.*` | Exported model: arrays, feature order, cutoff, provenance |

Live serial reading reuses `Reader` / `open_boards` from `python/drone_viewer.py` and the packet parser
`python/packets.py`.
