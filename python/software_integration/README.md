# UAV Software Integration

Python software for controlling UAV motors and collecting telemetry using a CubePilot flight controller running PX4.

## Files
- `motor_test_runnerF.py` — Runs individual motors, selected motors, or all four motors separately using C1, C2, and C3 test conditions.
- `telemetry_check.py` — Reads CubePilot telemetry, including IMU acceleration data.
- `requirements.txt` — Python dependencies.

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
