# UAV Software Integration

Python software for controlling the UAV motors through a CubePilot running PX4, and for running the data-collection plan with both ESP32 sensor boards recording.

## Files
- `plan_runner.py`: automated data collection driven by `test_plan_updated.xlsx`. For each physical mount (Setup + Location) it pauses so you can install the motor/prop for that row, then runs C1 → C2 → C3 back to back while recording both ESP32 boards, saves one folder per plan row, and tracks finished runs in `recordings/progress.json` so you can stop and resume (e.g. between battery swaps).
- `test_plan_updated.xlsx`: the plan `plan_runner.py` reads (48 runs over 4 setups). Same as `test_plan.xlsx` plus the location → motor/sensor mapping, the final sensor placements, and finalized conditions C1–C3.
- `test_plan.xlsx`: the original plan, kept unchanged for reference.
- `motor_hold.py`: spins one motor through C1 (25%), C2 (35%) and C3 (55%) for set holds (default 60, 60, 90 s), talking only to the CubePilot, so `python/realtime/live_detect.py` can listen to the ESP32 boards at the same time. Uses `plan_runner.py`'s motor and battery code. `--dry-run` prints the schedule only.
- `test_plan_r3.xlsx`: the plan with Setups 1 to 7 (copy of the shared workbook, 2026-11-18). Pass it with `--plan` for Setups 5 to 7. Its Setup 1 locations for HTrain004 to 009 are the old ones; those runs are already done.
- `motor_test_runnerF.py`: interactive CLI to run one motor, selected motors, or all four separately (C1–C4). Good for quick checks such as confirming motor numbering.
- `telemetry_check.py`: reads CubePilot telemetry, including IMU acceleration.
- `requirements.txt`: Python dependencies.

## Before you start
1. Both ESP32 boards run the current `mic_logger` / `accel_logger` sketches (packets with CRC). Old firmware is rejected.
2. Plug in both ESP32 boards and the CubePilot (USB). Close QGroundControl, `drone_viewer.py`, and the Arduino Serial Monitor: they would hold the ports.
3. **Safety:** the plan spins motors **with propellers installed**. Only run with the UAV secured in the test stand, everyone clear, and a physical emergency power cutoff within reach. Ctrl+C sends a software stop, but don't rely on it.

## Running the plan
From the repo root:

```powershell
uv run --with openpyxl --with pymavlink --with pyserial --with numpy --with matplotlib python python/software_integration/plan_runner.py
```

1. It loads the plan, finds the two ESP32 boards (the CubePilot is skipped automatically), and connects to the CubePilot.
2. Type `START` after the safety banner.
3. For each mount it prints the setup, location, motor, prop and the pending File IDs. Install that hardware, then type `APPROVE` (`S` skips the mount, `Q` quits).
4. Each condition runs for 3 minutes, with 5 s between conditions. The motor is held at the plan's throttle and both boards record the whole time.
5. To resume later, run the same command: finished File IDs are skipped. `--redo` ignores progress and starts over.

### Window version
`plan_runner_gui.py` runs the same plan in a window, with the same options. It shows the log, live battery %, the current run and overall progress, and has START/APPROVE buttons plus a Stop button:

```powershell
uv run --with openpyxl --with pymavlink --with pyserial --with numpy --with matplotlib python python/software_integration/plan_runner_gui.py --auto-setup 2
```

The whole window turns red when the battery needs swapping: before a run that's predicted to go below 50%, or during a run if the live reading stays at or below 50% for about 4 s (the motor stops and that run isn't saved). Unplug the battery, plug in a new one, wait for the ESC beeps, and click Approve; it re-reads the battery and carries on, repeating a run that was cut short. In the window, `--auto-setup` starts even if the battery might not last the whole setup, since it can swap partway.

To record finished runs again, click **Redo runs...** at the START prompt and tick them (or pass `--redo-ids HTrain010 HTrain016`). A run's old folder is deleted only after the new one saves. With `--auto-setup N`, only that setup's runs are listed.

To test the self-stop without draining a battery, set a limit just under the current reading, e.g. `--min-battery 95`.

Options:
- `--auto-setup 2`: runs only that setup without `APPROVE` prompts, then stops. Type `START` once. Install all four mounts first and keep someone watching with the physical cutoff in reach.
- `--dry-run`: no CubePilot and no motors, only exercises recording and saving.
- `--esp-ports COM10 COM11`: pick the ESP32 ports instead of auto-detecting them.
- `--formats CSV NPZ`: also save a compact `data.npz` (~16 MB per run instead of ~65 MB CSV).
- `--pause 10`: seconds between conditions.
- `--out D:\uav_data`: save somewhere other than `<repo>/recordings`.

### Battery checks
With a CubePilot connected, the runner reads the battery before every run. It stops before starting a run if PX4 reports a fault or low battery, there's no reading, or the run would take it below 50% (`MIN_BATTERY_PCT`). It also stops during a run if the live reading stays at or below 50% for about 4 s; that run isn't saved. Swap the battery and run the same command to resume.

In the terminal, `--auto-setup` also refuses to start if the battery can't cover all the setup's remaining runs and stay at or above 50%. The drain rate starts as the plan's estimate (2.5 %/min, a full battery in ~40 min), which is too high for a full setup to pass. After 3 runs with battery readings it switches to the measured rate from `progress.json`, and to the rate for that condition once there are 2 runs of it (C3 sags much more than C1). Battery percentages are PX4's estimate, and each run's `meta.json` stores the start and end readings.

### Conditions (same for every motor)
| Condition | Throttle | Duration |
|---|---|---|
| C1 | 25% | 3 min |
| C2 | 35% | 3 min |
| C3 | 55% | 3 min |

Set in `THROTTLE_CONDITIONS` at the top of `plan_runner.py`. 3 min keeps one setup (4 locations × 3 conditions ≈ 36 min) within one ~40 min battery. Percentages are motor-test commands, not RPM. C3 (55%) is about 7900 RPM on the rig, which is the speed the mic gains were tuned for.

### Location → motor → sensors
Location N is arm N: it runs PX4 motor N and uses mic N / accel N. Motors 1/2 and 3/4 are the diagonal pairs. Set in `LOCATION_TO_MOTOR` in `plan_runner.py`.

Before each setup, spin each motor and check that it pushes air **down**. Motor spin direction depends on how the three motor wires are connected, so it can change when motors are swapped. To reverse a motor, disconnect the battery first, then swap any two of its three wires.

Setup 1 was recorded before this numbering: `test_plan_updated.xlsx` lists its L2/L3 rows by the arm that really ran, so HTrain004–006 are arm 3 and HTrain007–009 are arm 2. Their recording folders keep the old `S1-L2`/`S1-L3` names and `Location` values; `motor_channel` in `meta.json` is the arm that ran.

### Where recordings go
```
<repo>/recordings/
    progress.json                        which File IDs are done
    Setup_3/                             one folder per setup, however many times you restart
        PTest001_S3-L1-C1/
            mic.csv  accel.csv  meta.json  (data.npz with --formats NPZ)
```
Setup 1 is still in `recordings/20261103_150657/`; `progress.json` lists every run's folder.

Setup 2 recordings can run up to ~182 s, with the motor off for up to ~2 s at the end. Trim them to 180 s when splitting into clips.

`meta.json` holds the full plan row (Setup, Location, Motor, Prop, Class, Dataset, Role) plus `motor_channel`, throttle, duration, measured sample rates, and link health (`seq_gaps`, `time_gaps`, `corrupt_blocks`). The sensors that belong to the running motor are mic/accel number `motor_channel`.

`recordings/` is git-ignored: the full plan is ~3 GB of CSV. Copy the session folders to the team drive instead of committing them.

## Quick motor checks (`motor_test_runnerF.py`)

```powershell
uv run --with pymavlink --with pyserial python python/software_integration/motor_test_runnerF.py
```

Pick a mode, a motor and a condition, check the summary it prints, then type `RUN`. Mode 3 with C1 spins motors 1 → 2 → 3 → 4 at 10% for 2 s each, the quickest way to confirm motor numbering.

## Notes
- Both scripts send a ground-station heartbeat when connecting. PX4 keeps its USB MAVLink link quiet until it hears one, which used to cause "No heartbeat received".
- The CubePilot is found by its USB vendor ID (0x2DAE); the COM number doesn't matter.
