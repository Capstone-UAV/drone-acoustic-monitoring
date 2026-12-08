# Drone acoustic recordings: release 2026-11-18 r3 (Setups 1, 2, 3 and 5)

Quadcopter test-rig recordings for motor/propeller fault detection: 4 microphones and 4 three-axis accelerometers, one per arm. In each run, one motor spins alone at a fixed throttle while all 8 sensors record.

**This release has 48 main runs: Setups 1, 2, 3 and 5, 12 runs each.** Setup 4 (demo mixed) has not been recorded yet, so the numbering skips it on purpose. Earlier test recordings (`Old_Data`) are not included.

This release replaces any earlier copy of these recordings, including releases r1 and r2.
- **Same as r2:** every Setup 1–3 file. Each sensor CSV and `meta.json` is byte-for-byte identical.
- **New in r3:** Setup 5 (12 new runs, recorded 2026-11-18), see [Setup 5](#setup-5-new-in-r3). `manifest.csv` has one new column, `session` (`original` for every run here).
- **From r2, still applies:** the [Timing and alignment](#timing-and-alignment) notes and the timing/gap columns in `manifest.csv`.
- **From r1, still applies:** in copies made before r1, six Setup 1 runs had the wrong arm label (see below).

## Contents

```
README.md                    this file
HANDOFF_setup1_labels.md     short note on the Setup 1 label fix
manifest.csv                 one row per run: arm, sensor columns, hardware, class, split, timing/gap columns
progress.json                recording log (see the note on paths below)
SHA256SUMS.txt               SHA-256 of every other file in this release
Setup_1/ Setup_2/ Setup_3/ Setup_5/   one folder per run: <File ID>_<Physical Run ID>/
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
| Setup 5 (Clean Healthy C, new pairings) | 12 | healthy, new motor + prop pairings | Healthy: 9 Train (HTrain019–027), 3 Test (HTest013–015) | 180 s |

Totals: 27 Train runs (all healthy), 21 Test runs (9 healthy holdout, 6 prop fault, 6 motor fault).

Conditions: C1 = 25%, C2 = 35%, C3 = 55% motor-test throttle (C3 is about 7900 RPM).

Healthy runs are 180 s. **Setup 3 fault runs are 90 s on purpose.** That was enough for test data and limited running time on the faulty hardware. Use the same clip length for all runs (e.g. 10 s clips); a 90 s run just gives half as many clips.

## Setup 5 (new in r3)

| Arm | Motor + Prop | Runs | Split |
|---|---|---|---|
| L1 (arm 1) | MH2 + PH1 | HTrain019–021 | Train |
| L2 (arm 2) | MH3 + PH2 | HTrain022–024 | Train |
| L3 (arm 3) | MH1 + PH3 | HTrain025–027 | Train |
| L4 (arm 4) | MH4 + PH4 | HTest013–015 | Test (clean healthy holdout, third round) |

- **Why this setup:** it fills the three healthy motor + prop pairings not recorded before (MH2+PH1, MH3+PH2, MH1+PH3). Each motor runs on an arm where it hasn't run with that prop.
- **Design check:** arm 3 puts PH3 back on arm 3 with a different motor (MH1). That tests whether the earlier false alarms on S2-L3 came from the MH2+PH3 pairing or from PH3 on arm 3.
- **L4:** MH4 + PH4 again, a third healthy holdout round after Setups 1 and 2. Never train on it.
- **Quality check after recording:**
  - All 12 runs are 180 s on both boards.
  - In every run, the loudest mic is the one on the arm that ran.
  - Shaft RPM: C1 about 5000–5240, C2 about 5650–6030, C3 about 7310–7690. This is the same range as Setups 1–2.
- **Battery swap inside arm 3.** HTrain025 and HTrain026 (C1, C2) ran on a part-used battery: about 15.3 V at the start, 61–63%. The battery was then swapped, and HTrain027 (C3) started at 16.5 V (92%). HTrain019–021 also ran on a fresh battery (16.8 V at the start). Voltage changes RPM and loudness, so treat it as a confounder, as for MTest003 in Setup 3.
- **Two runs have a data gap** (`timing_flag = gap_in_recording`): HTest013 and HTrain027. See the table under [Timing and alignment](#timing-and-alignment).
- **Workbook warning:** the shared copy of the test-plan workbook (`Drone_HealthyOnly_Acoustic_Vibration_Test_Plan.xlsx`, 2026-11-18) still shows the **old** Setup 1 locations for HTrain004–009 (L2 and L3 swapped). Use this release's `manifest.csv` / `meta.json`, not that workbook, for Setup 1 locations. Its Setup 5 rows match this release.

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

## Timing and alignment

**How `time_s` is made.** The mic board and the accel board each sample on their own clock. They share no clock and no start trigger. On the laptop, each board's stream gets a time origin once per acquisition session: the laptop's receipt time of that board's first valid packet. Each sample's `time_s` is that origin plus its sample index divided by the nominal rate (5000 Hz mic, 2000 Hz accel). The boards' own packet timestamps were used only to count gaps and were not saved.

**What this means.**
- `mic.csv` and `accel.csv` share a host timeline, so they are only **approximately** aligned.
- **True offset unknown.** The real mic–accel offset in each run was not measured and is unknown. It includes host serial-read latency for each board's first packet (reads are batched over up to about 0.1 s), packets lost earlier in the same session, and clock-rate differences.
- **No validated bound.** We have no validated accuracy figure or guaranteed bound for the offset; a test procedure is planned.
- **`time_s` is session-relative.** It counts seconds from the start of the logger's session, not wall-clock time, and it isn't comparable between sessions.
- **Different intervals.** The two files of a run cover slightly different intervals. The manifest gives `common_start_time_s` / `common_end_time_s` for the overlap.

**Lost packets are joined, not filled.**
- When a packet was lost or rejected, the following packets were appended directly, with no gap or placeholder. Every later sample of that board is then stamped earlier than it was taken, by about one packet duration (12.8 ms mic, 32 ms accel) per lost packet. This lasts for the rest of the session, including later recordings.
- **Exact losses unknown.** The exact number of missing samples was not recorded, nor where in a file the losses are. No gaps or offsets were inserted or guessed in this release.

**Manifest timing columns** (per board, prefix `mic_` / `accel_`). An empty cell means the value was not recorded, which is different from 0.

| Column | Meaning |
|---|---|
| `*_start_time_s`, `*_duration_s`, `*_samples` | from `meta.json` |
| `*_seq_gap_events` | breaks in the packet sequence during this recording: **events**, not packets |
| `*_time_gap_events` | breaks in the board's own sample timing during this recording (events) |
| `*_corrupt_blocks` | candidate packets rejected by the CRC/range check during this recording. One damaged packet can count more than once, so this is not a count of lost packets. |
| `*_missing_packets_lower_bound`, `*_missing_samples_lower_bound` | at least one packet (64 samples) per sequence-gap event; the true number may be higher |
| `*_session_deficit` | `detected` if the board's session-cumulative `measured_rate_hz` is below nominal by more than its 0.1 Hz rounding. That means samples went missing somewhere in the session up to this save, not necessarily in this recording. `not_detected` doesn't prove that none were lost. |
| `timing_flag` | `gap_in_recording`, `none_detected` or `unknown` (metadata missing) |
| `timing_warnings` | semicolon-separated codes, e.g. `mic_gap_in_recording`, `accel_rejected_packets`, `mic_session_deficit` |

Six runs have `timing_flag = gap_in_recording`:

| Run | Setup | Mic | Accel |
|---|---|---|---|
| HTrain017 | 2 | 1 gap event | 1 gap event |
| PTest005 | 3 | — | 1 gap event |
| MTest001 | 3 | 1 gap event | — |
| MTest005 | 3 | 1 gap event | 1 gap event |
| HTest013 | 5 | 1 gap event | 2 gap events |
| HTrain027 | 5 | 2 gap events | — |

In these runs, samples after the gap are shifted, and where the gap falls is unknown. A session deficit is detected for 29 of 48 runs (mic) and 32 of 48 (accel). That affects how their recordings sit on the session timeline, not the samples inside them.

**Within-row channel skew.** Each board reads its channels one after another within a sample period, about 41 µs per conversion (a nominal figure). Every channel of a row still gets the row's time. So the last channel of a row was really sampled about 0.12 ms (mic) or about 0.45 ms (accel) after the first.

**Clock-rate difference (exploratory).**
- **What we tried:** an exploratory comparison of the blade-pass tone as measured by both boards. On the 19 runs where both boards clearly locked onto the same tone, the median relative rate difference was about +3.6 ppm (range −1.5 to +13 ppm). The method found an inconsistent peak in the other 17 runs.
- **Status:** this is not a calibration, and it was not used to change any data.

**What to do.**
- Treat the two modalities as separately clocked, and crop to the common interval.
- Check `timing_flag` before relying on time inside a run.
- Don't assume sample-level alignment between `mic.csv` and `accel.csv`. Any method that needs it requires its own alignment step and its own check of how well that step works.

## Data notes

- **Spin-up and tails.** Each recording starts with the motor at rest and spinning up during roughly the first second; drop that second when clipping. Setup 2 files run up to 182.1 s, and up to about 2 s at the end may have the motor off, so trim them to 180 s.
- **Lost and rejected packets.** Per-run counts are in the manifest timing columns and in `meta.json` (`seq_gaps`, `time_gaps`, `corrupt_blocks`). Rejected candidate packets total 0 in Setup 1, 2 in Setup 2 (HTrain017), 5 in Setup 3 and 5 in Setup 5 (HTest013, HTrain027). See [Timing and alignment](#timing-and-alignment) for what these counts do and don't tell you.
- **Battery.** Start and end voltages are in `meta.json` and the manifest. The battery was swapped before MTest003: it started at 16.83 V, vs 15.53 V for MTest002 just before. So MTest003 spins faster than the part-used battery would have given. Treat voltage as a confounder when comparing loudness or RPM between runs.
- **`session` column.** Every run in this release is `original`. Later re-recordings of the same plan rows will be released as separate sessions with the same File IDs. They are second recordings of the same physical run and belong in the same Train/Test split.
- **`progress.json`.** This is the recording log. Its `folder` values are absolute paths on the recording laptop and won't exist elsewhere. Use the manifest's relative `folder` instead.

## Unresolved questions (not blocking)

1. **Propeller direction labels.** In the test-plan workbook (`01_Hardware_Info`), the "Prop direction" column was not renumbered when the diagonals were. Diagonal partners now show opposite directions (L1 Left / L2 Right, L3 Left / L4 Right). On a quad-X, diagonal partners should spin the same way. It is unconfirmed what Left/Right means there, so it has not been changed. The sensor data is not affected.
2. **Setup 1 arm 2 airflow.** Nobody checked by hand whether arm 2 (MH3 + PH3; HTrain007–009) pushed air downward during Setup 1. Its accelerometer Z response looks like the other runs, which suggests a normal direction but doesn't prove it. The other Setup 1 arms were not hand-checked either. Setup 2's hardware was hand-checked after one motor was rewired.
3. **Mic–accel offset.** The true offset in each run, and where lost packets fall inside a file, are unknown (see [Timing and alignment](#timing-and-alignment)). A motors-off timing test of the acquisition method is planned. It will describe the method as tested, not measure the offsets in these recordings, which can't be reconstructed.

## Checking this release

With `sha256sum` (Git Bash, Linux, macOS), from the release's top folder:

```
sha256sum -c SHA256SUMS.txt
```

The ZIP's own checksum is in the separate `.zip.sha256` file shipped next to it.
