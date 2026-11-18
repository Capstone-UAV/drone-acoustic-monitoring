# AeroSense real-time fault detection

Listens to the two ESP32 boards while one motor runs and prints **SAFE TO FLY** or **FAULT DETECTED**.

**Listen only.** These scripts never command the motors. Spin the motor the usual way
(`plan_runner.py`, QGroundControl). Props on: follow the normal rig safety steps.

## Test sequence (one location at a time)

1. Start the detector: `python python/realtime/live_detect.py --location L1`
2. Spin motor 1 through C1, C2 and C3 and hold each step for 60 s (25 s is the minimum for a verdict, but the
   first ~30 s after a start score high). Any order works. `plan_runner.py` uses the same ports, so spin the motor
   another way (QGroundControl motor test).
3. The script works out the throttle step from RPM, keeps only settled data, and gives the first
   verdict once each step has 20 s. It then updates every 10 s of new data.

Default RPM bands: C1 4300 to 5370, C2 5370 to 6500, C3 6500 to 9000 (from the r2 recordings:
C1 about 5000, C2 about 5750, C3 about 7450). Watch the RPM column. If a step lands in the wrong band,
pass your own: `--bands '{"C1":[4300,5370],"C2":[5370,6500],"C3":[6500,9000]}'`.

Logs: `recordings/realtime/<date_time>_<location>/status.csv` and `verdicts.csv` (git ignored).
Live runs also save the raw stream there when stopped with Ctrl+C: `mic.csv`, `accel.csv`, `meta.json` in the
plan_runner format, so a live run can be replayed with `--replay <that folder>`. `--no-raw` turns it off;
`--note "..."` stores free text (hardware, battery voltage) in `meta.json`.

## Replay (no rig needed)

```
python python/realtime/live_detect.py --location L4 --replay <C1 folder> <C2 folder> <C3 folder>
```
Folders are recordings with `mic.csv` and `accel.csv` (drone_viewer / plan_runner format).
`--speed 1` replays in real time; the default runs as fast as possible.

## Debug window

`detect_gui.py` runs the same Engine and model in a window that shows every step on the way to the verdict.
Listen only, like `live_detect.py`.

```
python python/realtime/detect_gui.py                                   # pick Live or Replay in the window
python python/realtime/detect_gui.py --replay-dir recordings --group S3-L4 --start
```

| Part of the window | What it tells you |
|---|---|
| Banner | Verdict, score vs cutoff, "borderline" (within 15% of the cutoff), "features missing" |
| Data source | Live: per board port, measured vs nominal rate, sample count, seq/time gaps, corrupt packets, data age, backlog, host start offset. Replay: file and position |
| Engine | Step (OFF/C1/C2/C3), RPM and which band it falls in, blade-pass prominence vs the minimum, the last 3 labels that decide "settled", running and ready seconds |
| Per-arm levels | Mic RMS and accel vibration of all four arms; flags when another arm is louder than the selected one (a wrong `Location` hint) |
| Progress bars | Settled seconds per step (20 needed) |
| Plots | Own-arm mic and accel waveforms (CLIPPING flag), mic spectrum with the detected blade-pass peak and band ranges, RPM over the whole session coloured by step, score history with window scores and cutoff, top 12 feature terms |
| Score breakdown | The median window's score split exactly into per-feature terms (they sum to the score), grouped by step and by sensor, plus top PCs and clipped z-values |
| Events | State changes, verdicts, gaps, corrupt packets, stalled boards, missing features, errors |

Buttons: Reset engine (clear collected data), Mark segment break, Pause plots, Save snapshot (plots PNG,
window PNG, JSON with every feature value, z and term of the last verdict, panel text and events),
Open log folder.

Ports: leave Ports empty and Live scans every USB serial port except the CubePilot (USB vendor 0x2DAE).
The boards identify themselves (mic ID 1, accel ID 2), so the order doesn't matter. Type ports only to force them.

### Spinning the motor from the window

**Run motor...** opens a dialog: motor 1 to 4, and up to three steps of throttle % and seconds (default
C1 25%, C2 35%, C3 55%, 50 s each, run back to back). **Props on**: tick the safety box, then Run.

- RPM can't be set directly. PX4's motor test takes throttle %, so the dialog shows the RPM each throttle
  gave on the r2 rig, and the window shows the measured RPM. The RPM plot marks the commanded throttle in orange.
- "Start the Live detector first" starts listening on that motor's arm and only starts the motor once both
  boards stream. If the detector stops while the motor runs, the motor is stopped.
- **STOP MOTORS** (or **Esc**, from anywhere in the window) stops it within about 0.5 s. Each command also carries
  a 2 s timeout, so PX4 stops the motor by itself if the program hangs. Closing the window stops all motors.
- Limits: 60% throttle, 300 s per step. A run is refused at or below `--min-battery` (default 50%) and stopped
  when the battery reads low twice in a row.
- It talks only to the CubePilot (found by USB vendor ID) through `plan_runner.CubePilot`, never to the sensor
  ports, so don't run `plan_runner.py` at the same time.
- `--motor-dry-run` goes through the whole flow without sending anything.
- Why 50 s per step: each throttle change costs about 3 s before data counts as settled (3 matching 1 s
  RPM labels), plus the real ramp. The first verdict needs 20 s settled in every step and comes about 23 s
  into the last step; each further verdict needs 10 s more. So 30 s steps give 1 verdict with little margin,
  50 s give about 3 (at about 23, 33 and 43 s into C3).
- When the run ends the banner shows a **run summary** (all verdicts of that run, SAFE / FAULT / MIXED /
  NO VERDICT) and a row is added to `runs.csv` in the log folder. The engine is reset when the motor starts,
  so a run's verdicts never mix in an earlier spin.

Logs go to `recordings/realtime/<date_time>_<location>_debug/`: the same `status.csv`, `verdicts.csv` and
`run.json` as `live_detect.py`, plus `features.csv` (all 270 features of every scored window) and `events.log`.

Headless self-check (no window, no rig): `python python/realtime/check_debug_session.py --rec recordings`.
It replays the holdout groups through the window's pipeline and the plain Engine and checks they agree
and that the score terms add up.

`debug_model.py` subclasses `Model` only to record inputs and explain scores. Scoring is unchanged.

## Validation

```
python python/realtime/validate_replay.py --r2 <r2 release folder> --ml <ML-diagnostics R2_modeling folder>
```
Checks the feature code matches the training code, then replays every r2 holdout group.
Result on 2026-11-18 (verdict updates per group):

| Group | Truth | Fault verdicts |
|---|---|---|
| S2 L4 MH4+PH4 | healthy | 0 of 16 |
| S1 L4 MH4+PH4 | healthy (HTest003 battery sag) | 9 of 14 |
| S3 L1 MH3+PF1 | prop fault | 7 of 7 |
| S3 L2 MH1+PF2 | prop fault | 3 of 7 |
| S3 L3 MF1+PH3 | motor fault | 6 of 7 |
| S3 L4 MF2+PH4 | motor fault | 7 of 7 |

## Model

`models/aerosense_r2_v1.npz` + `.json`, exported by `export_realtime_model.py` in Capstone-UAV/ML-diagnostics
(branch feature/r2-modeling). Mahalanobis distance from healthy, trained on healthy S1 + S2 L1 to L3,
mic + accel, all three throttle steps, 20 s per step scored as three 10 s windows (median vote),
cutoff = 90th percentile of out-of-group training scores (21.72).

## Known limits

- Healthy test data is one motor + prop pairing. A pairing never seen in training can false-alarm.
- Prop faults are missed more often than motor faults.
- Battery sag lowers RPM; a sagging C3 can fall into the C2 band. Use a charged battery.
- `aerosense_features.py` is a copy of the training feature code. Change both together and re-export.

Needs: `pip install pyserial numpy scipy pandas matplotlib` (plus `pillow` for the window screenshot in snapshots, `pymavlink` and `openpyxl` for Run motor)
