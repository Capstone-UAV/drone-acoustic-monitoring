# Timing validation procedure (motors off), draft, not yet run

## Purpose and scope

The mic board and the accel board have independent clocks and no shared trigger. `time_s` places both on one host timeline. Each board's offset on that timeline is estimated once per acquisition session, from the host's receipt time of that board's first packet. Samples after a lost packet are joined with no gap. The true mic–accel offset has never been measured.

This procedure measures, for the acquisition chain as it is when tested:

1. **Offset:** the apparent mic–accel time difference of one physical event inside a session.
2. **Variation across restarts:** how much that offset changes each time the logger is started.
3. **Change over a session:** drift and loss-related steps during one long session.

**What it cannot do.** It does not measure the offsets of past sessions (Setups 1–3, or anything recorded before the test). Those depended on each session's own first-packet latency and packet losses, which were not recorded and can't be reconstructed. Results describe this method under test conditions. Report them that way, and never as a correction or error bound for earlier recordings.

## Safety

- **Disconnect the propulsion battery** for the whole test, and keep it out of reach. Remove the props too, if convenient.
- The CubePilot is not needed. Leave its USB unplugged.
- Do not run `plan_runner.py`, `plan_runner_gui.py`, `motor_test_runnerF.py`, `check_air_direction.py` or `compare_arms.py` during the test. Only the two sensor boards are used, powered over USB.

## Configuration to record (before starting)

- Commit or hash of `mic_logger.ino`, `accel_logger.ino`, `drone_viewer.py`, `packets.py`. Firmware must be the version used for acquisition; nothing is changed for this test.
- Laptop, USB ports/hub, cables. Use the same ones as for acquisition.
- Other programs running.
- Date and time, room.
- Tap tool and tap point. Measure the distance `d` from the tap point to the mic capsule with a ruler, to ±1 cm.

Keep a test sheet with the start time of every logger launch, restart type, tap block times and anything unusual.

## Marker

A sharp tap on the frame that one mic and one accelerometer both pick up.

- **Tap point:** on arm 1, within about 2 cm of accelerometer 1. Mark it with tape. Repeat the full set once on a second arm (arm 4), because channel position within a sample row differs between arms.
- **Tool:** the same hard object every time, e.g. a screwdriver handle. A steel ball dropped from a fixed height gives more repeatable taps.
- **Tap block:** 10 taps about 2 s apart (about 25 s). Tap hard enough to stand well above the noise, but not so hard that the mic hits 0 or 4095.
- **Physical delays:**
  - Sound reaches the mic after `d / 343 m/s`, about 0.15–0.3 ms for 5–10 cm. Subtract it.
  - The structural path to an accelerometer 2 cm away is well under 0.01 ms. Neglect it.

## Recording tool

Use `python/drone_viewer.py`. It contains no motor-control code, and it uses the same `Reader`, `open_boards` and offset logic as `plan_runner.py`. The process environment still differs from acquisition (no CubePilot link, no plan GUI), so record that as a limitation.

```powershell
uv run --with pyserial --with numpy --with matplotlib python python/drone_viewer.py --label timing_T1 --out C:\Users\mehdi\Desktop\Vibration\timing_validation\<date>
```

Never write test recordings into `recordings/`.

## Tests

**T1: offset within a session.** Launch the viewer and wait 60 s. Record 60 s containing one tap block, then stop.

**T2: variation across restarts.** Repeat T1 ten times, quitting and relaunching the viewer each time, with 30 s between runs.
- In five of the restarts, also unplug and replug both board USB cables before relaunching (board reset). Note which.
- Each launch has its own first-packet offsets, so the spread of offsets across launches is the quantity of interest.

**T3: change over a session.** One launch, one continuous recording of at least 45 min, with a tap block every 5 min (10 blocks).
- The longest acquisition session so far ran about 41 min (Setup 1).
- One continuous recording means every in-recording loss is counted in `meta.json`, about 1.5 GB of CSV.
- Read the gap counts (`seq_gaps`, `corrupt_blocks`) at the end.

**Repeat** T1–T2 on arm 4 (shorter: five restarts is enough).

## Analysis (fix these settings before looking at the data)

Implement this as a script and freeze its parameters before the test: proposed `python/dataset/timing_markers.py`, not written yet.

1. **Per-channel time.**
   - Formula: `t = time_s + c × 41 µs`, where `c` is the channel's position in its board's sample row (mic 0–3, accel 0–11).
   - The 41 µs per conversion is nominal and unverified (≤0.45 ms effect). Report results with and without this term.
2. **Mic onset.**
   - Subtract the mean of the 0.5 s before the tap and take the absolute value.
   - The noise level σ comes from that 0.5 s window.
   - The onset is the first sample above `baseline + 6σ`, refined by linear interpolation between samples.
3. **Accel onset.** For the three axes of the tapped arm's accelerometer:
   - subtract a 0.2 s running median;
   - take the vector magnitude;
   - apply the same onset rule as the mic.
4. **Pairing.** Pair the mic and accel onsets of each tap within ±0.5 s. Discard and count unpaired or clipped taps.
5. **Per-tap offset.** `δ = (t_mic_onset − d/343) − t_accel_onset`. It would be 0 if the timeline were exact.
6. **Per block:** the median δ, the within-block SD and n.
7. **T2:** the median δ of each launch, then the range and SD across launches.
8. **T3:** fit δ against session time. Report the slope (ppm ± SE) and any steps.
   - A mic packet loss should make later mic times about 12.8 ms too early.
   - An accel packet loss should make later accel times about 32 ms too early.
   - Compare the steps with the gap counts. Their exact positions stay unknown, but they are bracketed by the tap blocks.

## Marker-detection uncertainty

Report these separately; don't fold them into a single "accuracy" number.

| Source | Size | Treatment |
|---|---|---|
| Sample spacing | 0.2 ms (mic), 0.5 ms (accel) | interpolation; include as ± half-sample |
| Threshold choice | unknown | recompute δ at 4σ, 6σ, 10σ and at 10/20/50% of each tap's peak; report the spread as a systematic term |
| Sensor response | unknown: the ADXL335's analog bandwidth is set by its output capacitors, unknown on our breakouts, and slows its rise. The mic response differs too. | biases the absolute δ; cancels when comparing launches (T2) or time points (T3), but not in the T1 offset itself |
| Tap-to-tap scatter | measured | SD / √n per block |
| Acoustic path | ±1 cm ≈ ±0.03 ms | from the measured `d` |
| Channel-skew assumption | ≤0.45 ms | report with and without the skew term |

So the absolute offset from T1 is only as good as its sensor-response and threshold terms. The variation across restarts (T2) and the change over time (T3) are more robust, because those biases mostly cancel.

## Reporting

For each test: configuration, date, n taps used and dropped, median δ, within-block SD, threshold spread, and gap counts. For T2, the range and SD across launches; for T3, slope and steps.

State that results characterize the acquisition chain as tested on that date. If the firmware, host code, laptop or USB setup changes, the results no longer apply. They are not measurements of the Setup 1–3 offsets.
