# Drone Acoustic Monitoring Rig

Data collection code for the acoustic UAV health monitoring test rig (UC Applied Autonomy Lab senior design). Two ESP32s stream sensor data over USB to a laptop, where a Python viewer plots it live and saves recordings for model training.

## Hardware

| Board | Sketch | Sensors | Rate |
|---|---|---|---|
| ESP32 #1 | `arduino/mic_logger` | 4x MAX4466 microphones | 8000 Hz per mic |
| ESP32 #2 | `arduino/accel_logger` | 4x ADXL335 accelerometers (X, Y, Z) | 2000 Hz per axis |

Board type in Arduino IDE: **ESP32 Dev Module**. All sensors: VCC to 3V3, GND to GND.

### Mic pins (ESP32 #1)

| Mic | Position | Pin |
|---|---|---|
| 1 | Under prop, angled at motor | GPIO36 (VP) |
| 2 | Under prop, facing up | GPIO39 (VN) |
| 3 | Side, facing inward | GPIO34 |
| 4 | Above prop, facing down | GPIO35 |

### Accelerometer pins (ESP32 #2)

| Accel | X | Y | Z |
|---|---|---|---|
| 1 | 36 (VP) | 39 (VN) | 34 |
| 2 | 35 | 32 | 33 |
| 3 | 4 | 15 | 2 |
| 4 | 25 | 26 | 27 |

Pins are set in the table at the top of `accel_logger.ino`. Only analog pins work, and the sketch will not compile if a pin is invalid or used twice. GPIO 2 and 15 are boot pins: if an upload fails, unplug those wires during upload.

## Sketches

- `arduino/mic_logger` and `arduino/accel_logger`: the main loggers. Set `DEBUG_PLOTTER 1` to check wiring in the Arduino Serial Plotter, and `0` for normal use with the Python viewer. In normal mode the Serial Monitor shows garbage characters, which is expected (the data is binary).
- `arduino/accel_single_test`: reads one accelerometer at 115200 baud for checking pins one at a time.

## Python viewer

```
pip install pyserial numpy matplotlib
python python/drone_viewer.py
```

Plug in both boards and close the Arduino Serial Monitor first. The script finds both boards on its own.

- Live view: 4 mic rows plus 4 vibration rows (X, Y, Z combined into one vibration size per accelerometer)
- Auto Y scaling, shared across each sensor group so rows stay comparable
- **Label**: type the test name and press Enter before each recording
- **Record / Stop recording**: saves the full run to `recordings/<session>/rec_<time>_<label>/`
  - `mic.csv`, `accel.csv`: raw ADC values for every channel and axis, plus `time_s` and `accelN_vib` columns
  - optional WAV (one per mic) and NPZ
  - `meta.json`: start time, label, sample counts, gap counts
- **Save image** / **Export window**: PNG or CSV of what is on screen

Mic and accelerometer files share the same `time_s` clock, so they line up.

`python/legacy/mic_viewer.py` is the earlier mic-only viewer.
