# UAV Software Integration

Python software for controlling UAV motors and collecting telemetry using a CubePilot flight controller running PX4.

## Files
- `plan_runner.py` — Automated data collection driven by `test_plan.xlsx`. For each physical mount (Location + motor/prop) in the plan, pauses for you to install/verify the hardware, then on approval runs that mount's C1/C2/C3 conditions back to back: spins the motor via the CubePilot, records both ESP32 boards (mic + accel) the whole time via `drone_viewer.py`'s capture code, saves CSV/WAV/NPZ labeled with the plan's File ID, and tracks completed runs in `recordings/progress.json` so you can stop and resume across sessions/battery swaps. See the script's module docstring for flags (`--dry-run`, `--redo`, `--formats`, etc.) and edit `LOCATION_TO_MOTOR` / `THROTTLE_CONDITIONS` at the top of the file to match your frame wiring and finalized throttle values.
- `test_plan.xlsx` — The data-collection plan (hardware IDs, locations, sensor placements, and the 48-run recording plan across 4 setups) that `plan_runner.py` reads from.
- `motor_test_runnerF.py` — Interactive CLI: runs individual motors, selected motors, or all four motors separately using C1, C2, and C3 test conditions.
- `telemetry_check.py` — Reads CubePilot telemetry, including IMU acceleration data.
- `requirements.txt` — Python dependencies.

## Running the automated plan

```powershell
py -m pip install -r requirements.txt
py plan_runner.py
```

Plug in both ESP32 boards and the CubePilot (close QGroundControl first — `plan_runner.py` talks MAVLink directly over USB, no GCS needed), then follow the prompts: confirm the safety banner once with `START`, then for each mount type `APPROVE` once the hardware for that row is installed.

**Safety:** unlike `motor_test_runnerF.py`'s generic bench-test warning, this plan runs motors **with propellers installed**. Only run with the UAV secured in a test stand, everyone clear of the motors, and a physical emergency cutoff within reach.

## Requirements
- Python 3
- CubePilot flight controller with PX4
- USB data cable
- pymavlink
- pyserial

## Installation

Install the dependencies:

```powershell
py -m pip install -r requirements.txt
```

## Running the Program

Connect the CubePilot to your computer by USB and close QGroundControl if it is using the same COM port.

Run:

```powershell
py motor_test_runnerF.py
```

Select Mode 3 to test motors 1, 2, 3, and 4 individually using C1, C2, or C3.

## Safety

This software controls physical motors. Only perform live tests with the UAV securely mounted, all propellers removed, motor numbering verified, and the lab-approved emergency cutoff available. Motor-control behavior must be validated on the actual PX4 hardware before experimental use.

**Note:** Power percentages are commanded outputs, not measured RPM.
