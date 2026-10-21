# Drone Acoustic Monitoring Rig

Data collection code for the acoustic UAV health monitoring test rig (UC Applied Autonomy Lab senior design). Two ESP32s stream sensor data over USB to a laptop, where a Python viewer plots it live and saves recordings for model training.

## Hardware

| Board | Sketch | Sensors | Rate |
|---|---|---|---|
| ESP32 #1 | `arduino/mic_logger` | 4x MAX4466 microphones | 5000 Hz per mic |
| ESP32 #2 | `arduino/accel_logger` | 4x ADXL335 accelerometers (X, Y, Z) | 2000 Hz per axis |

Each of the 4 arms carries one mic and one accelerometer, mounted in the same spot on every arm. Mic N and accelerometer N are on arm N.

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
  - `meta.json`: start time, label, sample counts, gap counts
- **Save image** / **Export window**: PNG or CSV of what is on screen
- **Status line** (top): measured rate per board and `gaps A/B`. A = packets lost on USB, B = times the ESP32 fell behind and skipped. Both should stay at 0. A board running more than 2% off its expected rate shows `(SLOW, expected …)`.

Mic and accelerometer files share the same `time_s` clock, so they line up.

## Quick sensor tests

Simple live plots for checking wiring on one board, no recording:

```
uv run --with pyserial --with numpy --with matplotlib python python/accel_test.py   # 4 plots, X/Y/Z per accelerometer
uv run --with pyserial --with numpy --with matplotlib python python/mic_test.py     # 4 plots, one per mic, with peak-to-peak level
```

Both find their board on their own, or take `--port COM10` / `--port COM9`. Tilt an arm (accelerometer) or clap near it (mic) and check that the matching plot moves. Tapping shakes the whole frame, so several plots move; tilting one sensor is the cleaner test.

`python/legacy/mic_viewer.py` is the earlier mic-only viewer.
