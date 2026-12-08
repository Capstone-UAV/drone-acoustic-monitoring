# Dataset tools

Scripts for checking and describing the recordings in `recordings/Setup_N/`. They don't need the rig, only the files.

| Script | What it does |
|---|---|
| `build_manifest.py` | Writes `recordings/manifest.csv`: one row per main run, with the arm that ran and its mic/accel columns. |
| `validate_recordings.py` | Checks every run against its `meta.json`, `progress.json`, `test_plan_updated.xlsx` and the manifest. Exits with code 1 on any error. Read-only. |
| `fix_setup1_labels.py` | One-time Setup 1 label correction (already applied 2026-11-07). Safe to rerun: it only verifies. |
| `build_release.py` | Validates, then packs the manifest's runs plus a release README into `Desktop/Vibration/releases/<name>.zip`, with `SHA256SUMS.txt` inside and `<name>.zip.sha256` beside it. Never overwrites a ZIP. Release READMEs live in `release_notes/`. |
| `verify_release.py` | Extracts a release ZIP into a new folder and checks the ZIP checksum, CRCs, every file checksum, all manifest rows, paths and sensor columns. |
| `compare_sessions.py` | Compares a re-recording session with the original runs of the same File IDs (RPM, loudest mic, levels, duration, gaps) to catch setup mistakes. Read-only. |
| `recordings.py` | Shared paths and helpers. |

```powershell
uv run --with openpyxl python python/dataset/build_manifest.py
uv run --with openpyxl python python/dataset/validate_recordings.py
uv run --with openpyxl --with numpy --with pandas python python/dataset/validate_recordings.py --mic-check
```

Run `build_manifest.py` and then `validate_recordings.py` after each recording session and before sharing the data.

## Sessions

The original recordings are session `original` (`recordings/`). Later re-recordings of the same plan
(`plan_runner --session NAME`) live in `recordings/sessions/NAME/`, each with its own `progress.json` and
`manifest.csv`. `build_manifest.py` and `validate_recordings.py` take `--session NAME`; without it they work
on the original. Every manifest has a `session` column. A session run with the same File ID is a second
recording of the same physical run, so keep it in the same Train/Test split as the original.

## Picking a run's sensors

Each run spins one motor. Its own sensors are in the manifest:

- `arm` / `motor_channel`: the arm whose motor ran (1–4). Location `L<arm>`.
- `mic_column`: e.g. `mic3_arm3` in `mic.csv`.
- `accel_columns`: e.g. `accel3_x;accel3_y;accel3_z` in `accel.csv`. `accel_vib_column` is the matching vibration magnitude.

Always use these columns, or `motor_channel` from `meta.json`. Don't work the sensor out from the folder name. Sensor columns are named by the physical sensor, and sensor N sits on arm N.

## Timing columns

- **Alignment is approximate.** The two boards have independent clocks. `time_s` aligns them only approximately, and the true offset is unknown.
- **Per-board columns** (`mic_*`, `accel_*`): start, duration, samples, gap events, rejected packets, lower bounds on missing packets/samples, and a session-deficit indicator.
- **Run-level columns:** `common_start_time_s`, `common_end_time_s`, `timing_flag`, `timing_warnings`.
- **Empty means not recorded**, which is different from 0. Exact missing-sample counts and gap positions were never recorded.
- **Full definitions** are in the docstring of `build_manifest.py` and in the release README.
- **Timing test:** a planned motors-off procedure is in `timing_validation_procedure.md`.

## What the validator checks

Errors:

- `meta.json`, `mic.csv`, `accel.csv` present.
- Folder name = `<File ID>_<Physical Run ID>`.
- File IDs unique.
- `Location` = `L<motor_channel>`.
- `Physical Run ID` = `S<setup>-<Location>-<Condition>`.
- Throttle matches the condition (C1 25%, C2 35%, C3 55%).
- Sensor columns present.
- `progress.json` marks the run done and points at its folder.
- Plan fields match `test_plan_updated.xlsx`: Condition, Physical Run ID, Location, Motor, Prop, Class, Dataset, Role, Setup.
- `manifest.csv` up to date.

Warning only, with `--mic-check`: the loudest mic is not the one over `motor_channel`. Mic gains differ and neighbouring props leak into other mics, so this is a hint, not proof.

## Setup 1 label correction (2026-11-07)

The original Excel numbered locations 1–2–3–4 around the frame. The arms (PX4 motors and sensors) go 1–3–2–4 around the frame, and the arm numbering was adopted. Setup 1 was recorded before the switch. Its runs were saved with the old Location, while `motor_channel` and the sensor data were always correct.

| File ID | Old folder | Corrected folder | Location | Arm / motor_channel | Motor + Prop | Sensors |
|---|---|---|---|---|---|---|
| HTrain004 | HTrain004_S1-L2-C1 | HTrain004_S1-L3-C1 | L2 → L3 | 3 | MH2 + PH2 | mic3_arm3, accel3_* |
| HTrain005 | HTrain005_S1-L2-C2 | HTrain005_S1-L3-C2 | L2 → L3 | 3 | MH2 + PH2 | mic3_arm3, accel3_* |
| HTrain006 | HTrain006_S1-L2-C3 | HTrain006_S1-L3-C3 | L2 → L3 | 3 | MH2 + PH2 | mic3_arm3, accel3_* |
| HTrain007 | HTrain007_S1-L3-C1 | HTrain007_S1-L2-C1 | L3 → L2 | 2 | MH3 + PH3 | mic2_arm2, accel2_* |
| HTrain008 | HTrain008_S1-L3-C2 | HTrain008_S1-L2-C2 | L3 → L2 | 2 | MH3 + PH3 | mic2_arm2, accel2_* |
| HTrain009 | HTrain009_S1-L3-C3 | HTrain009_S1-L2-C3 | L3 → L2 | 2 | MH3 + PH3 | mic2_arm2, accel2_* |

Changed:

- `Location` and `Physical Run ID` in those six `meta.json` files. The old values are kept as `location_original`, `physical_run_id_original`, plus a `label_correction` note.
- The six folder names.
- The `folder` path of all 12 Setup 1 entries in `progress.json`. These had pointed at the old `20261103_150657` session folder.

Unchanged: every CSV (SHA-256 verified), File ID, `motor_channel`, Motor, Prop, Class, Dataset, Role.

The originals and their checksums are in `Desktop/Vibration/backups/setup1_label_fix/`, outside the repo.

## Unresolved

- **Prop direction column.** In `test_plan_updated.xlsx` → `01_Hardware_Info`, the "Prop direction" column was not renumbered with the diagonals, so diagonal partners show opposite directions (L1 Left / L2 Right, L3 Left / L4 Right). The original sheet had diagonal partners matching. Left unchanged until someone confirms what Left/Right means there.
- **Setup 1 arm 2 airflow.** Nobody checked by hand whether arm 2 (MH3 + PH3, HTrain007–009) pushed air down during Setup 1. Accel Z behaves like the other runs, but that is a hint, not proof.
