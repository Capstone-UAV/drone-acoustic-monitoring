# Drone Acoustic Monitoring Rig

Data collection code for the acoustic UAV health monitoring test rig (UC Applied Autonomy Lab senior design). Two ESP32s stream sensor data over USB to a laptop, where a Python viewer plots it live and saves recordings for model training.

## Hardware

| Board | Sketch | Sensors | Rate |
|---|---|---|---|
| ESP32 #1 | `arduino/mic_logger` | 4x MAX4466 microphones | 5000 Hz per mic |
| ESP32 #2 | `arduino/accel_logger` | 4x ADXL335 accelerometers (X, Y, Z) | 2000 Hz per axis |

Each of the 4 arms carries one mic and one accelerometer, mounted in the same spot on every arm. Mic N and accelerometer N are on arm N, which is driven by PX4 motor N (verified on the rig). Motors 1/2 and 3/4 are the diagonal pairs (standard PX4 quad-X), so going around the frame the arms are 1-3-2-4.

Mics sit above their props, facing down, about 40 mm higher than the original 1-inch mount (closer than that, even minimum gain clips at full throttle). The gains are tuned so no mic clips over its own motor at the top test speed (~7900 RPM). Mic 4's gain trimpot is broken (spins freely); leave it alone.

Board type in Arduino IDE: **ESP32 Dev Module**. All sensors: VCC to 3V3, GND to GND.

On the rig laptop the mic board is **COM9** and the accelerometer board is **COM10**. The boards identify themselves, so other ports also work.

### Mic pins (ESP32 #1, COM9)

| Mic | Position | Pin |
|---|---|---|
| 1 | Arm 1 | GPIO36 (VP) |
| 2 | Arm 2 | GPIO39 (VN) |
| 3 | Arm 3 | GPIO34 |
| 4 | Arm 4 | GPIO35 |

### Accelerometer pins (ESP32 #2, COM10)

| Accel | X | Y | Z |
|---|---|---|---|
| 1 | 14 | 13 | 4 (D4) |
| 2 | 35 | 32 | 33 |
| 3 | 36 (VP) | 39 (VN) | 34 |
| 4 | 25 | 26 | 27 |

Pins are set in the table at the top of `accel_logger.ino`. Only analog pins work, and the sketch will not compile if a pin is invalid or used twice. Mic pins are set in `PINS[]` at the top of `mic_logger.ino`.

### Sample rates

Each `analogRead` takes about 41 us on the ESP32 (arduino-esp32 3.3.7), so a board can only sample as fast as its pins can be read in turn:

| Board | Reads per sample | Time per sample | Budget at set rate |
|---|---|---|---|
| Mic | 4 | ~165 us | 200 us at 5000 Hz |
| Accel | 12 | ~490 us | 500 us at 2000 Hz |

The mic board used to run at 8000 Hz but could only deliver about 6060 samples/s, which made the live mic trace drift left and mislabelled the recordings. Mic recordings made before the switch to 5000 Hz should not be used. Going above these rates needs the ESP32's continuous (DMA) ADC mode, not a bigger number in the sketch.

If you change a rate, change it in both places: `SAMPLE_RATE_HZ` in the sketch, and the matching rate in `python/drone_viewer.py` (`BOARDS`) plus `RATE` in `python/mic_test.py` or `python/accel_test.py`.

## Sketches

- `arduino/mic_logger` and `arduino/accel_logger`: the main loggers. Set `DEBUG_PLOTTER 1` to check wiring in the Arduino Serial Plotter, and `0` for normal use with the Python viewer. In normal mode the Serial Monitor shows garbage characters, which is expected (the data is binary).
- `arduino/accel_single_test`: reads one accelerometer at 115200 baud for checking pins one at a time.

### Packet format and CRC

Each block is 64 samples of every channel, sent as one packet: header (`A5 5B`, board ID, channel count, samples per block, sequence number, ESP32 timestamp), the raw 12-bit samples, then a **CRC-16** (CCITT-FALSE, the same as Python's `binascii.crc_hqx(data, 0xFFFF)`). The parser lives in `python/packets.py` and every viewer uses it.

A packet that fails its CRC, or holds a value above 4095, is dropped and counted as a bad block instead of being saved. Before the CRC existed, a single byte lost on USB shifted a whole packet and showed up as spikes up to 65535 on every mic at once.

**Both boards must run the current sketches.** Old firmware (header `A5 5A`, no CRC) is rejected, and the viewer says `board runs old firmware (no CRC), upload the current sketch`.

## Python viewer

```
uv run --with pyserial --with numpy --with matplotlib python python/drone_viewer.py
```

(or `pip install pyserial numpy matplotlib` and `python python/drone_viewer.py`)

Plug in both boards and close the Arduino Serial Monitor first. The script uses COM9 and COM10 when both are present, otherwise it scans every USB port and finds the boards on its own. Pass `--ports COMx COMy` to pick them by hand.

- Live view: 4 mic rows plus 4 vibration rows (X, Y, Z combined into one vibration size per accelerometer)
- Auto Y scaling, shared across each sensor group so rows stay comparable
- **Label**: type the test name and press Enter before each recording
- **Record / Stop recording**: saves the full run to `recordings/<session>/rec_<time>_<label>/`
  - `mic.csv`, `accel.csv`: raw ADC values for every channel and axis (`micN_armN`, `accelN_x/y/z`), plus `time_s` and `accelN_vib` columns
  - optional WAV (one per mic) and NPZ
  - `meta.json`: start time, label, sample counts, gap counts, `corrupt_blocks`
- **Save image** / **Export window**: PNG or CSV of what is on screen
- **Status line** (top): measured rate per board, `gaps A/B` and `bad C`. A = blocks missing from the sequence (lost on USB or rejected), B = times the ESP32 timestamps jumped, C = blocks rejected by the CRC check. All should stay at 0; a rising `bad` count means the USB link is dropping or corrupting bytes (cable, port, hub, or noise near the motor wires). A board running more than 2% off its expected rate shows `(SLOW, expected …)`.

Mic and accelerometer files share the same `time_s` host timeline, but the two boards have independent clocks and no shared trigger. So `time_s` only lines them up approximately. Each board's offset is estimated once per session from the laptop's receipt time of its first packet, and samples after a lost packet are joined with no gap. The true offset between boards has not been measured. See [python/dataset/timing_validation_procedure.md](python/dataset/timing_validation_procedure.md).

## Quick sensor tests

Simple live plots for checking wiring on one board, no recording:

```
uv run --with pyserial --with numpy --with matplotlib python python/accel_test.py   # 4 plots, X/Y/Z per accelerometer
uv run --with pyserial --with numpy --with matplotlib python python/mic_test.py     # 4 plots, one per mic, with peak-to-peak level
```

Both find their board on their own, or take `--port COM10` / `--port COM9`. Tilt an arm (accelerometer) or clap near it (mic) and check that the matching plot moves. Tapping shakes the whole frame, so several plots move; tilting one sensor is the cleaner test.

`python/legacy/mic_viewer.py` is the earlier mic-only viewer. It only understands the old packet format without CRC, so it does not work with the current sketches.

## Automated data collection (test plan)

`python/software_integration/plan_runner.py` runs the whole recording plan in `python/software_integration/test_plan_updated.xlsx`: it spins each motor through the CubePilot and records both ESP32 boards, one file per plan row. See [python/software_integration/README.md](python/software_integration/README.md) for the full instructions.

Recordings land in `recordings/`, which is git-ignored: a 3-minute run is about 65 MB of CSV, about 3 GB for the full plan, so keep them on a shared drive instead.

`recordings/manifest.csv` lists every run with the arm that ran and its mic/accel columns. `python/dataset/validate_recordings.py` checks the recordings against their metadata, `progress.json` and the plan. See [python/dataset/README.md](python/dataset/README.md).
