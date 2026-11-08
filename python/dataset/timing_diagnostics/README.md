# Timing diagnostics (experimental branch)

Exploratory, read-only scripts used for the mic–accel timing audit of Setups 1–3. They read the recordings and print tables. They change nothing and are not used by acquisition.

**No synchronization is implemented.** Acquisition on `main` is unchanged: each board's offset on the host timeline is estimated once per session from the receipt time of its first packet, and lost packets are joined without filling. These scripts only describe that behaviour.

| Script | What it prints | Status |
|---|---|---|
| `session_timing.py` | Per run: mic−accel start difference, session sample deficit converted to approximate lost packets, gap counts from `meta.json` | Approximate: `measured_rate_hz` is rounded to 0.1 Hz |
| `spinup_lag.py` | Mic vs accel spin-up/stop time on the saved `time_s` axis | Inconclusive: mixes timeline offset with physics |
| `clock_ratio.py` | Relative sample-clock rate (ppm) from the blade-pass tone seen by both boards | Exploratory, not a calibration. The +3.6 ppm median (range −1.5 to +13.2) uses 19 C1/C2 runs with \|ppm\| < 20, a selection made after looking at the results |

None of these measure the true mic–accel offset of any run. `../timing_validation_procedure.md` describes a planned motors-off test for the acquisition method; it can't recover offsets of past sessions either.

```powershell
uv run --no-project python python/dataset/timing_diagnostics/session_timing.py recordings
uv run --no-project --with numpy --with pandas python python/dataset/timing_diagnostics/spinup_lag.py recordings
uv run --no-project --with numpy --with pandas python python/dataset/timing_diagnostics/clock_ratio.py recordings
```

They need `recordings/manifest.csv` (from `python/dataset/build_manifest.py`) and the `Setup_N/` folders.
