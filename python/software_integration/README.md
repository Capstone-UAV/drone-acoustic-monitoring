# UAV Software Integration

Python software for controlling the UAV motors through a CubePilot running PX4, and for running the data-collection plan with both ESP32 sensor boards recording.

## Files
- `plan_runner.py`: automated data collection driven by `test_plan_updated.xlsx`. For each physical mount (Setup + Location) it pauses so you can install the motor/prop for that row, then runs C1 → C2 → C3 back to back while recording both ESP32 boards, saves one folder per plan row, and tracks finished runs in `recordings/progress.json` so you can stop and resume (e.g. between battery swaps).
- `plan_runner_gui.py`: the same plan runner in a window (status, battery, Approve / swap prompts).
- `test_plan_updated.xlsx`: the plan `plan_runner.py` reads (Setups 1–7, 84 runs). Same rows as the shared test-plan workbook, with the corrected Setup 1 locations, the location → motor/sensor mapping and conditions C1–C3.
- `motor_test_runnerF.py`: interactive CLI to run one motor, selected motors, or all four separately (C1–C4). Good for quick checks such as confirming motor numbering.
- `telemetry_check.py`: reads CubePilot telemetry, including IMU acceleration.
- `check_air_direction.py`: after changing motors, spins each arm alone and flags one whose airflow looks reversed.
- `compare_arms.py`: spins arms one at a time and compares how loud they are.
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
   Runs already saved in `recordings/` are never overwritten unless you add `--allow-replace`.

### Window version
`plan_runner_gui.py` runs the same plan in a window, with the same options. It shows the log, live battery %, the current run and overall progress, and has START/APPROVE buttons plus a Stop button:

```powershell
uv run --with openpyxl --with pymavlink --with pyserial --with numpy --with matplotlib python python/software_integration/plan_runner_gui.py --auto-setup 2
```

The whole window turns red when the battery needs swapping: before a run that's predicted to go below 50%, or during a run if the live reading stays at or below 50% for about 4 s (the motor stops and that run isn't saved). Unplug the battery, plug in a new one, wait for the ESC beeps, and click Approve; it re-reads the battery and carries on, repeating a run that was cut short. In the window, `--auto-setup` starts even if the battery might not last the whole setup, since it can swap partway.

To replace a bad run, click **Redo runs...** at the START prompt and tick it (or pass `--redo-ids HTrain010 HTrain016`), and add `--allow-replace`: without it the runner refuses, because the old folder is deleted once the new one saves. With `--auto-setup N`, only that setup's runs are listed.

To collect **more data of setups already recorded**, use a new session instead (next section). It keeps the originals.

To test the self-stop without draining a battery, set a limit just under the current reading, e.g. `--min-battery 95`.

Options:
- `--auto-setup 2`: runs only that setup without `APPROVE` prompts, then stops. Type `START` once. Install all four mounts first and keep someone watching with the physical cutoff in reach.
- `--duration 90`: seconds per condition for this launch, e.g. the shorter fault-hardware runs. The value used is saved in each run's `meta.json`.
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

Setup 1 was recorded before this numbering. HTrain004–006 ran on arm 3 and HTrain007–009 on arm 2, but were first saved as L2 and L3. On 2026-11-07 their folders, `Location` and `Physical Run ID` were corrected to L3 and L2 with `python/dataset/fix_setup1_labels.py`. The old labels are kept in `meta.json` as `location_original` and `physical_run_id_original`. The sensor data was not touched. See [python/dataset/README.md](../dataset/README.md).

### Where recordings go
```
<repo>/recordings/
    progress.json                        which File IDs are done
    Setup_3/                             one folder per setup, however many times you restart
        PTest001_S3-L1-C1/
            mic.csv  accel.csv  meta.json  (data.npz with --formats NPZ)
```
Every setup is in `recordings/Setup_N/`. `progress.json` lists every run's folder, and `recordings/manifest.csv` lists every run with its arm and sensor columns (rebuild it with `python/dataset/build_manifest.py` after recording).

Setup 2 recordings can run up to ~182 s, with the motor off for up to ~2 s at the end. Trim them to 180 s when splitting into clips.

`meta.json` holds the full plan row (Setup, Location, Motor, Prop, Class, Dataset, Role) plus `motor_channel`, throttle, duration, measured sample rates, and link health (`seq_gaps`, `time_gaps`, `corrupt_blocks`). The sensors that belong to the running motor are mic/accel number `motor_channel`.

`recordings/` is git-ignored: the full plan is ~3 GB of CSV. Copy the session folders to the team drive instead of committing them.

## Recording a setup again (new session)

`--session NAME` records the plan again into `recordings/sessions/NAME/` with its own `progress.json`.
The original recordings are never touched. Each run uses the duration of its original run
(Setups 1 and 2: 180 s, Setup 3: 90 s) unless you pass `--duration`, and `meta.json` gets `"session": "NAME"`.

1. Mount the setup's hardware exactly as in the plan (motor + prop per arm, from `test_plan_updated.xlsx`).
   Arms go 1-3-2-4 around the frame. Check airflow with `check_air_direction.py`. Use a charged battery.
2. Record one setup at a time (same session name for the whole day or campaign):
   ```
   uv run --no-project --with openpyxl --with pymavlink --with pyserial --with numpy --with matplotlib python python/software_integration/plan_runner_gui.py --session s2 --auto-setup 1
   ```
3. After each setup, check it:
   ```
   uv run --no-project --with openpyxl python python/dataset/build_manifest.py --session s2
   uv run --no-project --with openpyxl python python/dataset/validate_recordings.py --session s2
   uv run --no-project --with openpyxl --with numpy --with pandas --with scipy python python/dataset/compare_sessions.py --session s2
   ```
   `compare_sessions.py` compares every run with its original (RPM, loudest mic, mic and vibration level,
   duration, gaps). Look at every WARN line before you unmount: it is the cheap moment to redo a run
   (`--session s2 --redo-ids <ID>` replaces only the session's copy).

Keep the dataset split: a new recording of a Test group (S1-L4, S2-L4, all of Setup 3) stays Test.
The `session` column in each manifest tells the copies apart.

## Quick motor checks (`motor_test_runnerF.py`)

```powershell
uv run --with pymavlink --with pyserial python python/software_integration/motor_test_runnerF.py
```

Pick a mode, a motor and a condition, check the summary it prints, then type `RUN`. Mode 3 with C1 spins motors 1 → 2 → 3 → 4 at 10% for 2 s each, the quickest way to confirm motor numbering.

## Notes
- Both scripts send a ground-station heartbeat when connecting. PX4 keeps its USB MAVLink link quiet until it hears one, which used to cause "No heartbeat received".
- The CubePilot is found by its USB vendor ID (0x2DAE); the COM number doesn't matter.
