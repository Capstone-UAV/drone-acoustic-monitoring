# Drone acoustic recordings: release 2026-11-07 r1 (Setups 1–3)

Quadcopter test-rig recordings for motor/propeller fault detection: 4 microphones and 4 three-axis accelerometers, one per arm. In each run, one motor spins alone at a fixed throttle while all 8 sensors record.

**This release has 36 main runs: Setups 1, 2 and 3, 12 runs each. Setup 4 is not included; it has not been recorded yet.** Earlier test recordings (`Old_Data`) are not included either.

This release replaces any earlier copy of these recordings. In earlier copies, six Setup 1 runs had the wrong arm label (see below).

## Contents

```
README.md                    this file
HANDOFF_setup1_labels.md     short note on the Setup 1 label fix
manifest.csv                 one row per run: arm, sensor columns, hardware, class, split
progress.json                recording log (see the note on paths below)
SHA256SUMS.txt               SHA-256 of every other file in this release
Setup_1/ Setup_2/ Setup_3/   one folder per run: <File ID>_<Physical Run ID>/
    meta.json                full plan row, motor_channel, throttle, rates, link health, battery
    mic.csv                  time_s, mic1_arm1 … mic4_arm4         (5000 Hz, raw 12-bit ADC)
    accel.csv                time_s, accel1_x … accel4_z, accel1_vib … accel4_vib   (2000 Hz)
```

The `accelN_vib` columns are a vibration magnitude computed from accel N's three axes. The other sensor columns are raw ADC counts.

## Runs

| Setup | Runs | Hardware | Class / split | Run length |
|---|---|---|---|---|
| Setup 1 (Clean Healthy A) | 12 | healthy motors + props | Healthy: 9 Train (HTrain001–009), 3 Test (HTest001–003) | 180 s |
| Setup 2 | 12 | healthy, motors/props rearranged | Healthy: 9 Train (HTrain010–018), 3 Test (HTest004–006) | 180 s (files 180.5–182.1 s) |
| Setup 3 (Half motor / half prop fault) | 12 | arms 1–2 faulty props, arms 3–4 faulty motors | 6 Prop fault (PTest001–006), 6 Motor fault (MTest001–006), all Test | **90 s, on purpose** |

Conditions: C1 = 25%, C2 = 35%, C3 = 55% motor-test throttle (C3 is about 7900 RPM).

Healthy runs are 180 s. **Setup 3 fault runs are 90 s on purpose.** That was enough for test data and limited running time on the faulty hardware. Use the same clip length for all runs (e.g. 10 s clips); a 90 s run just gives half as many clips.

## Picking a run's own sensors

Each run spins **one** motor. Its own sensors are those on the same arm:

- `motor_channel` in `meta.json`, or `arm` in `manifest.csv`, is the arm whose motor ran (1–4). Location is always `L<arm>`.
- `mic_column` names its microphone, e.g. `mic3_arm3` in `mic.csv`.
- `accel_columns` names its accelerometer axes, e.g. `accel3_x;accel3_y;accel3_z` in `accel.csv`. `accel_vib_column` is the matching magnitude.

```python
import pandas as pd

manifest = pd.read_csv("manifest.csv")
for run in manifest.itertuples():
    mic = pd.read_csv(f"{run.folder}/mic.csv", usecols=["time_s", run.mic_column])
    accel = pd.read_csv(f"{run.folder}/accel.csv", usecols=["time_s", *run.accel_columns.split(";")])
```

`folder` is relative to this release's top folder. Use the manifest (or `motor_channel`) to choose sensors. Never parse it from the folder name or a hard-coded location number.

The other arms' sensors are recorded too. They pick up the running motor more weakly, plus frame vibration. Microphone gains differ from arm to arm, so compare a mic with itself across runs, not with other mics.

## Setup 1 label corrections

The original plan numbered locations 1–2–3–4 around the frame. The drone's arms (PX4 motors and sensors) are numbered 1–3–2–4 around the frame, and that numbering was adopted. Setup 1 was recorded before the change, so six runs were saved with the old location. `motor_channel` and the sensor data were always correct.

| File ID | Old folder / Location | Corrected folder / Location | Arm = motor_channel | Motor + Prop | Own sensors |
|---|---|---|---|---|---|
| HTrain004 | HTrain004_S1-L2-C1 / L2 | HTrain004_S1-L3-C1 / L3 | 3 | MH2 + PH2 | mic3_arm3, accel3_* |
| HTrain005 | HTrain005_S1-L2-C2 / L2 | HTrain005_S1-L3-C2 / L3 | 3 | MH2 + PH2 | mic3_arm3, accel3_* |
| HTrain006 | HTrain006_S1-L2-C3 / L2 | HTrain006_S1-L3-C3 / L3 | 3 | MH2 + PH2 | mic3_arm3, accel3_* |
| HTrain007 | HTrain007_S1-L3-C1 / L3 | HTrain007_S1-L2-C1 / L2 | 2 | MH3 + PH3 | mic2_arm2, accel2_* |
| HTrain008 | HTrain008_S1-L3-C2 / L3 | HTrain008_S1-L2-C2 / L2 | 2 | MH3 + PH3 | mic2_arm2, accel2_* |
| HTrain009 | HTrain009_S1-L3-C3 / L3 | HTrain009_S1-L2-C3 / L2 | 2 | MH3 + PH3 | mic2_arm2, accel2_* |

- **Changed:** `Location` and `Physical Run ID` in these six `meta.json` files and the folder names.
- **Kept:** the old values, as `location_original` / `physical_run_id_original` with a `label_correction` note. The manifest's `label_corrected`, `location_original` and `physical_run_id_original` columns show the same thing.
- **Unchanged:** every CSV byte (SHA-256 verified), File IDs, motor_channel, Motor, Prop, Class and Dataset. No run moved between Train and Test.

Anything built from an earlier copy using folder names or Location should be rebuilt. That code read a mic on an arm that was not running for these six runs, and mixed arms 2 and 3 when grouping by location.

## Data notes

- **Spin-up and tails.** Each recording starts with the motor at rest and spinning up during roughly the first second; drop that second when clipping. Setup 2 files run up to 182.1 s, and up to about 2 s at the end may have the motor off, so trim them to 180 s.
- **Dropped blocks.** A few packets with a bad CRC were dropped at recording: 0 in Setup 1, 2 in Setup 2 (HTrain017), 5 in Setup 3. Each is 64 samples of one board. Counts per run are in `meta.json` (`corrupt_blocks`, `seq_gaps`).
- **Battery.** Start and end voltages are in `meta.json` and the manifest. The battery was swapped before MTest003: it started at 16.83 V, vs 15.53 V for MTest002 just before. So MTest003 spins faster than the part-used battery would have given. Treat voltage as a confounder when comparing loudness or RPM between runs.
- **`progress.json`.** This is the recording log. Its `folder` values are absolute paths on the recording laptop and won't exist elsewhere. Use the manifest's relative `folder` instead.

## Unresolved questions (not blocking)

1. **Propeller direction labels.** In the test-plan workbook (`01_Hardware_Info`), the "Prop direction" column was not renumbered when the diagonals were. Diagonal partners now show opposite directions (L1 Left / L2 Right, L3 Left / L4 Right). On a quad-X, diagonal partners should spin the same way. It is unconfirmed what Left/Right means there, so it has not been changed. The sensor data is not affected.
2. **Setup 1 arm 2 airflow.** Nobody checked by hand whether arm 2 (MH3 + PH3; HTrain007–009) pushed air downward during Setup 1. Its accelerometer Z response looks like the other runs, which suggests a normal direction but doesn't prove it. The other Setup 1 arms were not hand-checked either. Setup 2's hardware was hand-checked after one motor was rewired.

## Checking this release

With `sha256sum` (Git Bash, Linux, macOS), from the release's top folder:

```
sha256sum -c SHA256SUMS.txt
```

The ZIP's own checksum is in the separate `.zip.sha256` file shipped next to it.
