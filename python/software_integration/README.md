# UAV Software Integration

Python software for controlling the UAV motors through a CubePilot running PX4, and for running the data-collection plan with both ESP32 sensor boards recording.

## Files
- `plan_runner.py`: automated data collection driven by `test_plan_updated.xlsx`. For each physical mount (Setup + Location) it pauses so you can install the motor/prop for that row, then runs C1 → C2 → C3 back to back while recording both ESP32 boards, saves one folder per plan row, and tracks finished runs in `recordings/progress.json` so you can stop and resume (e.g. between battery swaps).
- `test_plan_updated.xlsx`: the plan `plan_runner.py` reads (48 runs over 4 setups). Same as `test_plan.xlsx` plus the location → motor/sensor mapping, the final sensor placements, and finalized conditions C1–C3.
- `test_plan.xlsx`: the original plan, kept unchanged for reference.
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

Options:
- `--dry-run`: no CubePilot and no motors, only exercises recording and saving.
- `--esp-ports COM10 COM11`: pick the ESP32 ports instead of auto-detecting them.
- `--formats CSV NPZ`: also save a compact `data.npz` (~16 MB per run instead of ~65 MB CSV).
- `--pause 10`: seconds between conditions.
- `--out D:\uav_data`: save somewhere other than `<repo>/recordings`.

### Conditions (same for every motor)
| Condition | Throttle | Duration |
|---|---|---|
| C1 | 25% | 3 min |
| C2 | 35% | 3 min |
| C3 | 55% | 3 min |

Set in `THROTTLE_CONDITIONS` at the top of `plan_runner.py`. 3 min keeps one setup (4 locations × 3 conditions ≈ 36 min) within one ~40 min battery. Percentages are motor-test commands, not RPM. C3 (55%) is about 7900 RPM on the rig, which is the speed the mic gains were tuned for.

### Location → motor → sensors
Locations are numbered around the frame. The plan's diagonal pairs are L1/L3 and L2/L4, and PX4's are motors 1/2 and 3/4, so:

| Location | PX4 motor | Sensors on that arm |
|---|---|---|
| L1 | 1 | mic1 / accel1 |
| L2 | 3 | mic3 / accel3 |
| L3 | 2 | mic2 / accel2 |
| L4 | 4 | mic4 / accel4 |

Set in `LOCATION_TO_MOTOR` in `plan_runner.py`. Motor N driving arm N, with sensor N on it, was verified on the rig with `motor_test_runnerF.py` mode 3 / C1 plus the sensor data.

### Where recordings go
```
<repo>/recordings/
    progress.json                        which File IDs are done
    20261103_153012/                     one folder per session
        HTrain001_S1-L1-C1/
            mic.csv  accel.csv  meta.json  (data.npz with --formats NPZ)
```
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
