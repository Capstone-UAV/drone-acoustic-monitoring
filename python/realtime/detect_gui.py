"""AeroSense detector debug window: live serial or replay, with every intermediate value on screen.

The detector itself only listens. The "Run motor..." button (motor_control.py) can spin ONE motor
through throttle steps over the CubePilot: PROPS ON, a human at the rig presses Run. STOP / Esc stops it.
Test that flow without spinning anything with --motor-dry-run.

    python python/realtime/detect_gui.py                       # pick Live or Replay in the window
    python python/realtime/detect_gui.py --replay-dir recordings --group S3-L4 --start

Uses the same Engine, feature code and model as live_detect.py. The only addition is DebugModel,
which records what was scored and splits each score into per-feature terms.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, ttk
from tkinter.scrolledtext import ScrolledText

import numpy as np
import pandas as pd
import matplotlib

matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import aerosense_features as af  # noqa: E402
from aerosense_model import DEFAULT  # noqa: E402
from debug_model import DebugModel, ScoredWindow  # noqa: E402
from engine import DEFAULT_BANDS, MIN_PROMINENCE, Engine  # noqa: E402
from live_detect import Log, arm_of, load_folder, save_raw  # noqa: E402
from motor_control import (DEFAULT_MIN_BATTERY_PCT, DEFAULT_PAUSE_S, MAX_PERCENT, MAX_STEP_S,  # noqa: E402
                           PRESETS, MotorController, MotorPlan, Step)

POLL_S = 0.25
UI_MS = 200
EXTRA_EVERY_S = 0.25           # min wall time between waveform/spectrum snapshots sent to the window
STALE_S = 1.0                  # no new samples for this long -> warning
RPM_HISTORY_S = 3600          # status points kept for the RPM plot (1 per engine second)
WAVE_S = 2.0
SPEEDS = {"real time": 1.0, "2x": 2.0, "5x": 5.0, "10x": 10.0, "max": 0.0}
COND_COLORS = {"OFF": "#9e9e9e", "C1": "#1f77b4", "C2": "#2ca02c", "C3": "#d62728"}
SENSORS = ("mic", "ax", "ay", "az")
CUBEPILOT_VID = 0x2DAE         # same as plan_runner: never open the flight controller as a sensor port
# A verdict counts for pass/fail only once every step has this many settled seconds: the first ~30 s
# after a motor starts score high, and a verdict scores the latest 20 s (LIVE_TEST_2026-11-30.md).
COUNT_AFTER_S = 50.0
SUMMARY_DELAY_MS = 2500        # wait for a verdict from the last buffered data before summarizing a run


@dataclass(frozen=True)
class SessionConfig:
    mode: str                          # "live" or "replay"
    location: str
    ports: tuple = ()
    baud: int = 921600
    folders: tuple = ()
    speed: float = 5.0
    bands: dict = field(default_factory=lambda: dict(DEFAULT_BANDS))
    min_prominence: float = MIN_PROMINENCE
    model: str = DEFAULT
    out: str = str(REPO / "recordings" / "realtime")
    note: str = ""


# ---------------------------------------------------------------------- data loading
def load_all(folder: Path) -> tuple[np.ndarray, np.ndarray]:
    """All 4 mic and 12 accel channels, cropped to the interval both files cover
    (same crop as live_detect.load_folder, so the own-arm columns are identical)."""
    mic = pd.read_csv(folder / "mic.csv")
    acc = pd.read_csv(folder / "accel.csv")
    t0 = max(mic.time_s.iloc[0], acc.time_s.iloc[0])
    t1 = min(mic.time_s.iloc[-1], acc.time_s.iloc[-1])
    mcols = [f"mic{a}_arm{a}" for a in range(1, 5)]
    acols = [f"accel{a}_{x}" for a in range(1, 5) for x in "xyz"]
    m = mic[(mic.time_s >= t0) & (mic.time_s <= t1)][mcols].to_numpy(np.float32)
    a = acc[(acc.time_s >= t0) & (acc.time_s <= t1)][acols].to_numpy(np.float32)
    return m, a


def sensor_ports() -> list[str]:
    """Every USB serial port except the CubePilot. Boards identify themselves (mic ID 1, accel ID 2),
    so the order doesn't matter; ports that send no board data are skipped by open_boards."""
    from serial.tools import list_ports
    return [p.device for p in list_ports.comports() if p.vid is not None and p.vid != CUBEPILOT_VID]


def manifest_groups(rec_dir: Path) -> dict[str, pd.DataFrame]:
    m = pd.read_csv(rec_dir / "manifest.csv")
    m["group"] = "S" + m.setup.astype(str) + "-" + m.location
    return {g: gm.sort_values("condition") for g, gm in m.groupby("group")}


def arm_levels(mic_all: np.ndarray | None, acc_all: np.ndarray | None) -> dict:
    """RMS (AC part) per arm, to spot a wrong --location: the running motor is usually loudest."""
    out = {}
    if mic_all is not None and len(mic_all) > 10:
        out["mic"] = (mic_all - mic_all.mean(0)).std(0).tolist()
    if acc_all is not None and len(acc_all) > 10:
        ac = acc_all - acc_all.mean(0)
        out["acc"] = [float(np.sqrt((ac[:, 3 * i:3 * i + 3] ** 2).sum(1).mean())) for i in range(4)]
    return out


# ---------------------------------------------------------------------- worker
class Session(threading.Thread):
    """Runs the data source + Engine off the UI thread and posts events to a queue."""

    def __init__(self, cfg: SessionConfig, q: queue.Queue):
        super().__init__(daemon=True)
        self.cfg, self.q = cfg, q
        self.arm = arm_of(cfg.location)
        self.stop_flag = False
        self.reset_flag = False
        self.gap_flag = False
        self.model = DebugModel(cfg.model)
        self.eng = self._new_engine()
        self.folder = Path(cfg.out) / f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{cfg.location.upper()}_debug"
        self.log = Log(self.folder, argparse.Namespace(**asdict(cfg)))
        self.feat_csv = open(self.folder / "features.csv", "w", newline="")
        self.feat_w = csv.writer(self.feat_csv)
        self.feat_w.writerow(["t_s", "window", "score", "n_filled", *self.model.features])
        self.events_log = open(self.folder / "events.log", "w", encoding="utf-8")
        self._last_extra = 0.0
        self._levels = deque(maxlen=int(1 / POLL_S))
        self._source = {}
        self._note_lock = threading.Lock()
        self.raw_saved = False

    def _new_engine(self) -> Engine:
        return Engine(self.model, {k: tuple(v) for k, v in self.cfg.bands.items()}, self.cfg.min_prominence)

    def post(self, kind: str, **kw):
        self.q.put((kind, kw))

    def note(self, text: str, level: str = "info"):
        stamp = datetime.now().strftime("%H:%M:%S")
        with self._note_lock:
            if not self.events_log.closed:
                self.events_log.write(f"{stamp} [{level}] {text}\n")
                self.events_log.flush()
        self.post("log", text=f"{stamp}  {text}", level=level)

    def run(self):
        try:
            self.note(f"Model {self.cfg.model}: cutoff {self.model.cutoff:.2f}, {len(self.model.features)} features, "
                      f"{self.model.n_pc_used} PCs used (meta n_pc {self.model.n_pc})")
            self.note(f"Arm {self.arm} ({self.cfg.location}), bands {self.cfg.bands}, "
                      f"min prominence {self.cfg.min_prominence}")
            self.note(f"Logs: {self.folder}")
            if self.cfg.mode == "replay":
                self._replay()
            else:
                self._live()
        except SystemExit as e:
            self.note(str(e), "error")
        except Exception as e:  # keep the window alive and show what broke
            import traceback
            self.note(f"{type(e).__name__}: {e}\n{traceback.format_exc()}", "error")
        finally:
            self.log.close()
            self.feat_csv.close()
            with self._note_lock:
                self.events_log.close()
            self.post("done", folder=str(self.folder))

    # ------------------------------------------------------------ control
    def _controls(self):
        if self.reset_flag:
            self.reset_flag = False
            self.eng = self._new_engine()
            self.model.take()
            self.note("Engine reset by user: collected data cleared", "warn")
            self.post("reset")
        if self.gap_flag:
            self.gap_flag = False
            self.eng.mark_gap()
            self.note("Segment break marked by user (running segments cleared)", "warn")

    def _feed(self, mic_all, acc_all):
        mic = None if mic_all is None else mic_all[:, self.arm - 1]
        acc = None if acc_all is None else acc_all[:, 3 * (self.arm - 1): 3 * self.arm]
        if mic_all is not None or acc_all is not None:
            self._levels.append(arm_levels(mic_all, acc_all))
        prev_state = self.eng.last_state
        for e in self.eng.feed(mic, acc):
            self.log.write(e)
            if e["kind"] == "status":
                if e["state"] != prev_state:
                    self.note(f"t={e['t']:.0f} s  state {prev_state} -> {e['state']} "
                              f"(RPM {e['rpm']:.0f}, prominence {e['prominence']:.1f})")
                    prev_state = e["state"]
                self.post("status", e=e)
            else:
                self._verdict(e)
        now = time.monotonic()
        if now - self._last_extra >= EXTRA_EVERY_S:
            self._last_extra = now
            self._extra()

    def _extra(self):
        eng = self.eng
        n_m, n_a = int(WAVE_S * eng.mfs), int(WAVE_S * eng.afs)
        mic, acc = eng.mic[-n_m:], eng.acc[-n_a:]
        psd = None
        n3 = int(3 * eng.mfs)
        if len(eng.mic) >= n3:
            f, p = af._psd(eng.mic[-n3:], af.MIC_FS, 8192)
            keep = (f >= 100) & (f <= 600)
            f0, prom = af.blade_pass_peak(eng.mic[-n3:])
            psd = dict(f=f[keep], p=p[keep], bp=f0 * af.N_BLADES, prom=prom)
        levels = {}
        for k in ("mic", "acc"):
            vals = [lv[k] for lv in self._levels if k in lv]
            if vals:
                levels[k] = np.mean(vals, 0).tolist()
        self.post("extra", mic=mic.copy(), acc=acc.copy(), psd=psd, levels=levels,
                  source=dict(self._source), engine=self._engine_info())

    def _engine_info(self) -> dict:
        eng = self.eng
        return dict(labels=list(eng.labels), n_confirm=eng.n_confirm, step=eng.step,
                    running={c: s.seconds for c, s in eng.current.items()},
                    ready={c: s.seconds for c, s in eng.ready.items()},
                    scored_at=dict(eng.scored_at), need=eng.obj_s)

    def _verdict(self, e: dict):
        e["collected_min_s"] = min(self.eng._seconds(c) for c in self.eng.bands)
        e["counted"] = e["collected_min_s"] >= COUNT_AFTER_S
        windows: list[ScoredWindow] = self.model.take()
        for i, w in enumerate(windows):
            self.feat_w.writerow([e["t"], i, f"{w.explanation.score:.4f}", len(w.filled),
                                  *[f"{w.features.get(n, np.nan):.6g}" for n in self.model.features]])
        self.feat_csv.flush()
        check = max((abs(w.explanation.score - s) for w, s in zip(windows, e["window_scores"])), default=0.0)
        if check > 1e-6 * max(1.0, e["score"]):
            self.note(f"internal check: explained score differs from model score by {check:.2e}", "error")
        filled = sorted({n for w in windows for n in w.filled})
        lvl = "fault" if e["verdict"] == "FAULT DETECTED" else "safe"
        tag = "COUNTS" if e["counted"] else f"warm-up, not counted (steps have {e['collected_min_s']:.0f} of {COUNT_AFTER_S:.0f} s)"
        self.note(f"t={e['t']:.0f} s  {e['verdict']}  score {e['score']:.2f} (cutoff {e['cutoff']:.2f})  "
                  f"windows {', '.join(f'{s:.1f}' for s in e['window_scores'])}  [{tag}]", lvl if e["counted"] else "info")
        if filled:
            self.note(f"{len(filled)} features not computable, set to training mean: {', '.join(filled[:8])}"
                      + (" ..." if len(filled) > 8 else ""), "warn")
        self.post("verdict", e=e, windows=windows, filled=filled)

    # ------------------------------------------------------------ sources
    def _replay(self):
        speed = self.cfg.speed
        self.post("listening")
        for i, f in enumerate(self.cfg.folders):
            folder = Path(f)
            self.note(f"Loading {folder.name} ({i + 1}/{len(self.cfg.folders)})")
            mic, acc = load_all(folder)
            dur = len(mic) / self.eng.mfs
            self.note(f"{folder.name}: {dur:.1f} s, {len(mic)} mic / {len(acc)} accel samples")
            n = int(np.ceil(len(mic) / self.eng.mfs / POLL_S))
            for k in range(n):
                if self.stop_flag:
                    self.note("Stopped by user")
                    return
                self._controls()
                ms = slice(int(k * POLL_S * self.eng.mfs), int((k + 1) * POLL_S * self.eng.mfs))
                as_ = slice(int(k * POLL_S * self.eng.afs), int((k + 1) * POLL_S * self.eng.afs))
                self._source = dict(kind="replay", file=folder.name, index=f"{i + 1}/{len(self.cfg.folders)}",
                                    pos_s=min(dur, (k + 1) * POLL_S), dur_s=dur,
                                    speed="max" if speed <= 0 else f"{speed:g}x")
                self._feed(mic[ms], acc[as_])
                if speed > 0:
                    time.sleep(POLL_S / speed)
            self.eng.mark_gap()  # the motor stopped between recordings (same as validate_replay)
            self.note(f"End of {folder.name}: segment break")
        self._extra()
        self.note("Replay finished")

    def _live(self):
        from drone_viewer import open_boards
        ports = list(self.cfg.ports) or sensor_ports()
        if not ports:
            raise SystemExit("No USB serial ports found besides the CubePilot. Are the ESP32 boards plugged in?")
        self.note(f"Opening {', '.join(ports)} at {self.cfg.baud} baud")
        boards = open_boards(ports, self.cfg.baud)
        for b, r in boards.items():
            self.note(f"{r.port}: {r.name} board (ID {b})")
        if 1 not in boards or 2 not in boards:
            raise SystemExit("Both the mic board (ID 1) and the accel board (ID 2) are needed.")
        mic_r, acc_r = boards[1], boards[2]
        recording = False
        raw_info = dict(label=f"realtime_{self.cfg.location.upper()}", location=self.cfg.location.upper(),
                        arm=self.arm, model=self.cfg.model, cutoff=self.model.cutoff, bands=self.cfg.bands,
                        note=self.cfg.note, source_window="detect_gui.py")
        try:
            while mic_r.t_offset is None or acc_r.t_offset is None:
                time.sleep(0.05)
            raw_info["started"] = datetime.now().isoformat(timespec="seconds")
            for r in boards.values():
                r.start_rec()  # every sample of every channel until Stop, saved for replay
            recording = True
            start_diff = mic_r.t_offset - acc_r.t_offset
            skip = {1: max(0.0, -start_diff) * mic_r.rate, 2: max(0.0, start_diff) * acc_r.rate}
            seen = {1: int(round(skip[1])), 2: int(round(skip[2]))}
            gaps0 = {b: (r.seq_gaps, r.time_gaps, r.corrupt) for b, r in boards.items()}
            last_new = {b: time.monotonic() for b in boards}
            stale_warned = {b: False for b in boards}
            t_start = time.monotonic()
            self.note(f"Host start offset mic - accel {start_diff * 1e3:+.1f} ms (approximate, from first packets)")
            self.note("Listening. Use Run motor... (C1 60 s, C2 60 s, C3 90 s).")
            self.post("listening")
            while not self.stop_flag:
                time.sleep(POLL_S)
                self._controls()
                for b, r in boards.items():
                    if r.error:
                        raise SystemExit(r.error)
                    g = (r.seq_gaps, r.time_gaps, r.corrupt)
                    if g[:2] != gaps0[b][:2]:
                        self.note(f"{r.name} board lost data: seq gaps +{g[0] - gaps0[b][0]}, "
                                  f"time gaps +{g[1] - gaps0[b][1]}; running segments restarted", "warn")
                        self.eng.mark_gap()
                    if g[2] != gaps0[b][2]:
                        self.note(f"{r.name} board: {g[2] - gaps0[b][2]} corrupt packet(s) rejected", "warn")
                    gaps0[b] = g
                got = {}
                for b, r in boards.items():
                    n_new = r.n_samples - seen[b]
                    got[b] = None
                    if n_new > 0:
                        res = r.latest(n_new)
                        if res is not None:
                            got[b] = res[1].astype(np.float32)
                            seen[b] += len(res[1])
                            last_new[b] = time.monotonic()
                            if stale_warned[b]:
                                self.note(f"{r.name} board data flowing again")
                                stale_warned[b] = False
                    elif time.monotonic() - last_new[b] > STALE_S and not stale_warned[b]:
                        self.note(f"{r.name} board: no new samples for {STALE_S:.0f} s (cable? board reset?)", "warn")
                        stale_warned[b] = True
                self._source = dict(kind="live", uptime_s=time.monotonic() - t_start,
                                    start_diff_ms=start_diff * 1e3,
                                    boards={r.name: dict(port=r.port, id=b, rate=r.rate,
                                                         measured=r.measured_rate(), samples=r.n_samples,
                                                         seq_gaps=r.seq_gaps, time_gaps=r.time_gaps,
                                                         corrupt=r.corrupt,
                                                         age_s=time.monotonic() - last_new[b],
                                                         backlog=r.n_samples - seen[b])
                                            for b, r in boards.items()})
                self._feed(got[1], got[2])
            self.note("Stopped by user")
        finally:
            for r in boards.values():
                r.stop_flag = True
            if recording:
                results = {b: r.stop_rec() for b, r in boards.items()}
                self.note("Saving raw data (mic.csv, accel.csv, meta.json)... keep the window open")
                self.post("saving")
                save_raw(self.folder, boards, results, raw_info)
                self.note(f"Raw data saved: {len(results[1]['data']) / mic_r.rate:.0f} s mic, "
                          f"{len(results[2]['data']) / acc_r.rate:.0f} s accel, gaps mic {results[1]['seq_gaps']} "
                          f"accel {results[2]['seq_gaps']}", "warn" if results[1]['seq_gaps'] or results[2]['seq_gaps'] else "info")
                self.raw_saved = True


def replay_verdicts(folder: Path, arm: int, cfg: SessionConfig) -> list[dict]:
    """Replays a saved live run through a fresh Engine, as `live_detect.py --replay` does, and marks
    each verdict counted / warm-up with the same rule as the live window."""
    eng = Engine(DebugModel(cfg.model), {k: tuple(v) for k, v in cfg.bands.items()}, cfg.min_prominence)
    mic, acc = load_folder(folder, arm)
    sm, sa = int(POLL_S * eng.mfs), int(POLL_S * eng.afs)
    out, collected = [], {}
    for k in range(int(np.ceil(len(mic) / sm))):
        for e in eng.feed(mic[k * sm:(k + 1) * sm], acc[k * sa:(k + 1) * sa]):
            if e["kind"] == "status":
                collected = e["collected"]
            else:
                low = min(collected.values()) if collected else 0.0
                out.append(dict(t=e["t"], verdict=e["verdict"], score=e["score"], cutoff=e["cutoff"],
                                counted=low >= COUNT_AFTER_S))
    return out


def judge(verdicts: list[dict]) -> tuple[str, list[dict]]:
    counted = [v for v in verdicts if v.get("counted")]
    if not counted:
        return "NO COUNTED VERDICT", counted
    n_fault = sum(v["verdict"] == "FAULT DETECTED" for v in counted)
    word = "SAFE TO FLY" if n_fault == 0 else "FAULT DETECTED" if n_fault == len(counted) else "MIXED"
    return word, counted


# ---------------------------------------------------------------------- window
class App:
    def __init__(self, root: tk.Tk, args):
        self.root, self.args = root, args
        self.q: queue.Queue = queue.Queue()
        self.session: Session | None = None
        self.paused = False
        self.dirty = False
        self.status_hist: deque = deque(maxlen=RPM_HISTORY_S)
        self.verdicts: list[dict] = []
        self.last_verdict: dict | None = None
        self.last_extra: dict | None = None
        self.last_status: dict | None = None
        self.groups: dict[str, pd.DataFrame] = {}
        self.motor: MotorController | None = None
        self.motor_running = False
        self.pending_plan: MotorPlan | None = None
        self.motor_marks: list[dict] = []   # commanded steps on the engine time axis, for the RPM plot
        self.run: dict | None = None        # the motor run being summarized
        self.summary_shown = False          # keep the run summary on the banner until the next run
        self.finish_after = True            # after a motor run: stop detector, save raw, replay, summarize
        self.awaiting_replay = False
        root.title("AeroSense detector - debug" + ("  [MOTOR DRY RUN]" if args.motor_dry_run else ""))
        root.geometry("1600x980")
        self._build()
        if args.replay_dir:
            self.rec_var.set(args.replay_dir)
            self._load_groups()
        if args.group:
            self.group_var.set(args.group)
            self._group_changed()
        if args.start:
            root.after(300, self.start)
        root.after(UI_MS, self._tick)
        root.protocol("WM_DELETE_WINDOW", self._close)

    # ------------------------------------------------------------ layout
    def _build(self):
        top = ttk.Frame(self.root, padding=4)
        top.pack(fill="x")
        self.mode_var = tk.StringVar(value="replay" if self.args.replay_dir else "live")
        ttk.Radiobutton(top, text="Live", value="live", variable=self.mode_var).pack(side="left")
        ttk.Radiobutton(top, text="Replay", value="replay", variable=self.mode_var).pack(side="left")
        ttk.Label(top, text="  Location").pack(side="left")
        self.loc_var = tk.StringVar(value=self.args.location)
        ttk.Combobox(top, textvariable=self.loc_var, values=["L1", "L2", "L3", "L4"], width=4,
                     state="readonly").pack(side="left")
        ttk.Label(top, text="  Ports").pack(side="left")
        self.ports_var = tk.StringVar(value=" ".join(self.args.ports or []))
        ttk.Entry(top, textvariable=self.ports_var, width=12).pack(side="left")
        ttk.Label(top, text="  Recordings").pack(side="left")
        self.rec_var = tk.StringVar(value=str(REPO / "recordings"))
        ttk.Entry(top, textvariable=self.rec_var, width=34).pack(side="left")
        ttk.Button(top, text="...", width=3, command=self._browse).pack(side="left")
        ttk.Label(top, text=" Group").pack(side="left")
        self.group_var = tk.StringVar()
        self.group_box = ttk.Combobox(top, textvariable=self.group_var, width=8, state="readonly")
        self.group_box.pack(side="left")
        self.group_box.bind("<<ComboboxSelected>>", lambda _e: self._group_changed())
        ttk.Label(top, text=" Speed").pack(side="left")
        self.speed_var = tk.StringVar(value=self.args.speed)
        ttk.Combobox(top, textvariable=self.speed_var, values=list(SPEEDS), width=8,
                     state="readonly").pack(side="left")
        ttk.Label(top, text=" Min prom.").pack(side="left")
        self.prom_var = tk.StringVar(value=f"{self.args.min_prominence:g}")
        ttk.Entry(top, textvariable=self.prom_var, width=5).pack(side="left")
        ttk.Label(top, text=" Bands").pack(side="left")
        self.bands_var = tk.StringVar(value=json.dumps({k: list(v) for k, v in DEFAULT_BANDS.items()}))
        ttk.Entry(top, textvariable=self.bands_var, width=42).pack(side="left")

        bar = ttk.Frame(self.root, padding=(4, 0))
        bar.pack(fill="x")
        self.start_btn = ttk.Button(bar, text="Start", command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left")
        ttk.Button(bar, text="Reset engine", command=lambda: self._flag("reset_flag")).pack(side="left")
        ttk.Button(bar, text="Mark segment break", command=lambda: self._flag("gap_flag")).pack(side="left")
        self.pause_btn = ttk.Button(bar, text="Pause plots", command=self._toggle_pause)
        self.pause_btn.pack(side="left")
        ttk.Button(bar, text="Save snapshot", command=self.snapshot).pack(side="left")
        ttk.Button(bar, text="Open log folder", command=self._open_folder).pack(side="left")
        self.files_lbl = ttk.Label(bar, text="", foreground="#555")
        self.files_lbl.pack(side="left", padx=8)

        mrow = tk.Frame(self.root, padx=4, pady=2)
        mrow.pack(fill="x")
        tk.Button(mrow, text="Run motor...", font=("Segoe UI", 11, "bold"), command=self._motor_dialog,
                  bg="#fff3e0").pack(side="left")
        tk.Button(mrow, text="STOP MOTORS  (Esc)", font=("Segoe UI", 13, "bold"), bg="#c62828", fg="white",
                  activebackground="#8e0000", command=self.stop_motors).pack(side="left", padx=6)
        self.motor_lbl = tk.Label(mrow, font=("Consolas", 11, "bold"), anchor="w",
                                  text="motor: idle" + ("  (DRY RUN: nothing will spin)" if self.args.motor_dry_run
                                                        else "  (PROPS ON when you press Run)"))
        self.motor_lbl.pack(side="left", padx=6)
        tk.Label(mrow, text="Note (setup + parts):").pack(side="left", padx=(12, 2))
        self.note_var = tk.StringVar(value=self.args.note)
        ttk.Entry(mrow, textvariable=self.note_var, width=28).pack(side="left")
        self.root.bind_all("<Escape>", lambda _e: self.stop_motors())

        self.banner = tk.Label(self.root, text="NOT RUNNING", font=("Segoe UI", 26, "bold"),
                               bg="#9e9e9e", fg="white", pady=6)
        self.banner.pack(fill="x", padx=4, pady=4)

        mid = ttk.PanedWindow(self.root, orient="horizontal")
        mid.pack(fill="both", expand=True, padx=4)
        left = ttk.Frame(mid, width=430)
        mid.add(left, weight=0)
        mono = ("Consolas", 9)
        self.info = {}
        for key, title in (("source", "Data source"), ("engine", "Engine / step detection"),
                           ("levels", "Per-arm levels (which arm is loudest?)"),
                           ("verdict", "Last verdict"), ("contrib", "Score breakdown (median window)")):
            frame = ttk.LabelFrame(left, text=title, padding=3)
            frame.pack(fill="x", pady=2)
            lbl = tk.Label(frame, font=mono, justify="left", anchor="w", text="-")
            lbl.pack(fill="x")
            self.info[key] = lbl
        prog = ttk.LabelFrame(left, text="Settled seconds per step (need 20)", padding=3)
        prog.pack(fill="x", pady=2)
        self.prog = {}
        for c in DEFAULT_BANDS:
            row = ttk.Frame(prog)
            row.pack(fill="x")
            tk.Label(row, text=c, width=3, fg=COND_COLORS[c], font=("Segoe UI", 10, "bold")).pack(side="left")
            pb = ttk.Progressbar(row, maximum=20, length=300)
            pb.pack(side="left", padx=4)
            val = tk.Label(row, text="0", width=10, anchor="w", font=mono)
            val.pack(side="left")
            self.prog[c] = (pb, val)

        right = ttk.Frame(mid)
        mid.add(right, weight=1)
        self.fig = Figure(figsize=(11, 7), dpi=90, constrained_layout=True)
        gs = self.fig.add_gridspec(3, 2)
        self.ax = {
            "mic": self.fig.add_subplot(gs[0, 0]), "acc": self.fig.add_subplot(gs[0, 1]),
            "psd": self.fig.add_subplot(gs[1, 0]), "rpm": self.fig.add_subplot(gs[1, 1]),
            "score": self.fig.add_subplot(gs[2, 0]), "feat": self.fig.add_subplot(gs[2, 1]),
        }
        self.canvas = FigureCanvasTkAgg(self.fig, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

        logf = ttk.LabelFrame(self.root, text="Events", padding=2)
        logf.pack(fill="both", padx=4, pady=4)
        self.log = ScrolledText(logf, height=9, font=mono, wrap="none")
        self.log.pack(fill="both", expand=True)
        for tag, color in (("info", "#222"), ("warn", "#b26a00"), ("error", "#c62828"),
                           ("fault", "#c62828"), ("safe", "#2e7d32")):
            self.log.tag_config(tag, foreground=color)
        self._draw_empty()

    def _draw_empty(self):
        titles = {"mic": "Own-arm mic (last 2 s)", "acc": "Own-arm accel x/y/z (last 2 s)",
                  "psd": "Mic spectrum 100-600 Hz (last 3 s)", "rpm": "RPM and detected step",
                  "score": "Score history (median of 3 windows)", "feat": "Top feature terms (median window)"}
        for k, a in self.ax.items():
            a.clear()
            a.set_title(titles[k], fontsize=9)
            a.tick_params(labelsize=7)
        self.canvas.draw_idle()

    # ------------------------------------------------------------ controls
    def _browse(self):
        d = filedialog.askdirectory(initialdir=self.rec_var.get())
        if d:
            self.rec_var.set(d)
            self._load_groups()

    def _load_groups(self):
        try:
            self.groups = manifest_groups(Path(self.rec_var.get()))
        except Exception as e:
            self._log_line(f"Could not read manifest.csv in {self.rec_var.get()}: {e}", "error")
            return
        self.group_box["values"] = sorted(self.groups)
        self._log_line(f"{len(self.groups)} groups in manifest: {', '.join(sorted(self.groups))}")

    def _group_changed(self):
        g = self.groups.get(self.group_var.get())
        if g is None:
            return
        self.loc_var.set(g.location.iloc[0])
        self.files_lbl.config(text=f"{g['class'].iloc[0]} | {g.motor.iloc[0]}+{g.prop.iloc[0]} | "
                                   + "  ".join(f"{r.condition}:{r.file_id}" for r in g.itertuples()))

    def _config(self) -> SessionConfig:
        bands = {k: tuple(map(float, v)) for k, v in json.loads(self.bands_var.get()).items()}
        if list(bands) != list(DEFAULT_BANDS):
            raise ValueError(f"Bands must name {list(DEFAULT_BANDS)} in that order.")
        common = dict(location=self.loc_var.get(), bands=bands, min_prominence=float(self.prom_var.get()),
                      model=self.args.model, out=self.args.out, note=self.note_var.get())
        if self.mode_var.get() == "live":
            return SessionConfig(mode="live", ports=tuple(self.ports_var.get().split()), baud=self.args.baud,
                                 **common)
        g = self.groups.get(self.group_var.get())
        if g is None:
            raise ValueError("Pick a replay group (folder with manifest.csv, then Group).")
        rec = Path(self.rec_var.get())
        return SessionConfig(mode="replay", folders=tuple(str(rec / f) for f in g.folder),
                             speed=SPEEDS[self.speed_var.get()], **common)

    def start(self):
        if self.session and self.session.is_alive():
            return
        try:
            cfg = self._config()
            self.session = Session(cfg, self.q)
        except Exception as e:
            self._log_line(f"Cannot start: {e}", "error")
            return
        self.status_hist.clear()
        self.verdicts.clear()
        self.last_verdict = self.last_extra = self.last_status = None
        if not self.motor_running:
            self.motor_marks.clear()
        self._set_banner("WAITING FOR DATA", "#616161")
        self._draw_empty()
        self.session.start()
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")

    def stop(self):
        if self.session:
            self.session.stop_flag = True

    def _flag(self, name: str):
        if self.session and self.session.is_alive():
            setattr(self.session, name, True)

    def _toggle_pause(self):
        self.paused = not self.paused
        self.pause_btn.config(text="Resume plots" if self.paused else "Pause plots")
        if not self.paused:
            self.dirty = True

    def _open_folder(self):
        if self.session:
            folder = str(self.session.folder)
            if sys.platform == "win32":
                os.startfile(folder)
            else:
                subprocess.Popen(["xdg-open", folder])

    def _close(self):
        self.pending_plan = None
        self.stop()
        if self.motor is not None:
            self.motor.quit()  # sends stop to all motors before closing the CubePilot link
            self.motor.join(timeout=3.0)
        self.root.after(300, self.root.destroy)

    # ------------------------------------------------------------ motor
    def stop_motors(self):
        self.pending_plan = None
        if self.motor is not None:
            self.motor.stop()
        self._log_line(f"{datetime.now():%H:%M:%S}  STOP MOTORS pressed", "warn")

    def _motor_dialog(self):
        if self.motor_running:
            self._log_line("A motor run is already active. Press STOP first.", "warn")
            return
        MotorDialog(self, self.args.motor_dry_run)

    def request_motor_run(self, plan: MotorPlan, start_live: bool, finish: bool = True):
        plan.validate()
        if self.motor_running or self.pending_plan is not None:
            raise ValueError("A motor run is already active or waiting. Press STOP first.")
        if self.run is not None:
            raise ValueError("The last run's summary is still being made; try again in a few seconds.")
        alive = self.session is not None and self.session.is_alive()
        if not self.args.motor_dry_run:
            if alive and self.session.cfg.mode != "live":
                raise ValueError("A replay is running. Stop it first: real motor runs need the Live detector.")
            if not alive and not start_live:
                raise ValueError("The detector is not running. Tick 'Start the Live detector first' or press Start.")
        if alive and self.session.cfg.location.upper() != f"L{plan.motor}":
            self._log_line(f"warning: detector listens to {self.session.cfg.location}, motor is {plan.motor}: "
                           f"the verdict will not be about this motor", "warn")
        if self.motor is None:
            self.motor = MotorController(lambda kind, **kw: self.q.put((kind, kw)),
                                         dry_run=self.args.motor_dry_run, min_battery_pct=self.args.min_battery)
            self.motor.start()
        self.finish_after = finish
        if alive or not start_live:
            self._dispatch(plan)
            return
        self.mode_var.set("live")
        self.loc_var.set(f"L{plan.motor}")
        self.pending_plan = plan
        self._log_line("Starting the Live detector; the motor starts once both boards are streaming.")
        self.start()
        if not (self.session and self.session.is_alive()):
            self.pending_plan = None
            raise ValueError("Live detector did not start, motor not started (see the event log).")

    def _dispatch(self, plan: MotorPlan):
        self.pending_plan = None
        self.motor_running = True
        if self.session is not None and self.session.is_alive():
            # Fresh collection, so this run's verdicts never mix in steps from an earlier spin.
            self.session.reset_flag = True
        self.run = dict(plan=plan, location=self.loc_var.get(), verdicts=[], completed=None,
                        started=datetime.now(), note=self.note_var.get(), finish=self.finish_after,
                        battery_start=None, battery_end=None, replay=None, replay_error=None,
                        folder=self.session.folder if self.session else None,
                        session_cfg=self.session.cfg if self.session else None)
        self.summary_shown = False
        self.motor.run_plan(plan)

    def _live_done(self):
        """Motor stopped and the last verdict is in: stop the detector (saves raw data), then replay."""
        run = self.run
        if run is None:
            return
        word, counted = judge(run["verdicts"])
        self._set_banner(f"L{run['plan'].motor} live: {word}  ({len(counted)} counted)   saving raw data and replaying...",
                         "#616161")
        self.summary_shown = True
        if run["finish"] and self.session is not None and self.session.is_alive() and self.session.cfg.mode == "live":
            self.awaiting_replay = True
            self.stop()  # the session saves raw data, then posts "done", which starts the replay
        else:
            self._final_summary()

    def _start_replay(self):
        run = self.run
        folder, cfg = run["folder"], run["session_cfg"]

        def work():
            try:
                self.q.put(("replay_result", dict(verdicts=replay_verdicts(folder, arm_of(cfg.location), cfg))))
            except Exception as e:
                self.q.put(("replay_result", dict(error=f"{type(e).__name__}: {e}")))
        self._log_line(f"{datetime.now():%H:%M:%S}  Replaying the saved raw data of this run...")
        threading.Thread(target=work, daemon=True).start()

    def _final_summary(self):
        run, self.run = self.run, None
        if run is None:
            return
        plan = run["plan"]
        cutoff = self.session.model.cutoff if self.session else float("nan")
        live_word, live_c = judge(run["verdicts"])
        rep_word, rep_c = judge(run["replay"]) if run["replay"] is not None else ("not replayed", [])
        n_warm = len(run["verdicts"]) - len(live_c)

        def scores(vs):
            return " ".join(f"{v['score']:.1f}" for v in vs) or "-"
        agree = run["replay"] is None or live_word == rep_word
        color = {"SAFE TO FLY": "#2e7d32", "FAULT DETECTED": "#c62828"}.get(live_word, "#ef6c00")
        if not agree:
            color = "#ef6c00"
        early = "  (stopped early)" if not run["completed"] else ""
        text = (f"L{plan.motor}: {live_word}{early}   live {len(live_c)} counted: {scores(live_c)}   |   "
                f"replay: {rep_word} {scores(rep_c)}" + ("" if agree else "   LIVE AND REPLAY DISAGREE"))
        self._set_banner(text, color)
        self.summary_shown = True
        detail = (f"{n_warm} warm-up verdicts not counted; cutoff {cutoff:.1f}; "
                  f"battery {self._bat(run['battery_start'])} -> {self._bat(run['battery_end'])}")
        if run["replay_error"]:
            detail += f"; replay failed: {run['replay_error']}"
        level = "fault" if color == "#c62828" else "safe" if color == "#2e7d32" else "warn"
        self._log_line(f"{datetime.now():%H:%M:%S}  RUN SUMMARY  {text}  [{detail}]", level)
        self.motor_lbl.config(fg="#222", text="motor: idle   (pick the next location, then Run motor...)")
        row = {
            "started": f"{run['started']:%Y-%m-%d %H:%M:%S}", "location": f"L{plan.motor}", "note": run["note"],
            "steps": " ".join(f"{s.percent:g}%x{s.seconds:g}s" for s in plan.steps), "pause_s": plan.pause_s,
            "completed": int(bool(run["completed"])), "dry_run": int(self.args.motor_dry_run),
            "battery_start": self._bat(run["battery_start"]), "battery_end": self._bat(run["battery_end"]),
            "live_result": live_word, "live_counted_scores": scores(live_c),
            "live_counted_fault": sum(v["verdict"] == "FAULT DETECTED" for v in live_c),
            "live_warmup_scores": scores([v for v in run["verdicts"] if not v.get("counted")]),
            "replay_result": rep_word, "replay_counted_scores": scores(rep_c),
            "live_replay_agree": int(agree), "cutoff": f"{cutoff:.2f}",
            "log_folder": str(run["folder"] or ""),
        }
        paths = [Path(self.args.out) / f"live_runs_{run['started']:%Y-%m-%d}.csv"]
        if run["folder"] is not None:
            paths.append(Path(run["folder"]) / "runs.csv")
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            new = not path.exists()
            with open(path, "a", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(row))
                if new:
                    w.writeheader()
                w.writerow(row)
        self._log_line(f"Results table for today: {paths[0]}")

    @staticmethod
    def _bat(b) -> str:
        return "?" if not b else f"{b['volts']} V {b['pct']}%"

    def _motor_note(self, text: str, level: str):
        if self.session is not None and self.session.is_alive():
            self.session.note(f"[motor] {text}", level)
        else:
            self._log_line(f"{datetime.now():%H:%M:%S}  [motor] {text}", level)

    def _motor_event(self, kw: dict):
        state = kw["state"]
        t_eng = self.last_status["t"] if self.last_status else 0.0
        if state == "running":
            if kw.get("step_start"):
                if self.motor_marks and self.motor_marks[-1]["t1"] is None:
                    self.motor_marks[-1]["t1"] = t_eng
                self.motor_marks.append(dict(t0=t_eng, t1=None, percent=kw["percent"], motor=kw["motor"]))
            b = kw.get("battery")
            if self.run is not None and b and self.run["battery_start"] is None:
                self.run["battery_start"] = b
            bat = "battery ?" if not b else f"battery {b['pct']}% {b['volts']} V"
            self.motor_lbl.config(fg="#c62828", text=(
                f"{'DRY RUN ' if self.args.motor_dry_run else ''}MOTOR {kw['motor']} RUNNING  step {kw['step']}/"
                f"{kw['n_steps']}  {kw['percent']:g}%  {kw['remaining']:4.0f} s left   {bat}"))
        elif state == "stopped":
            if self.motor_marks and self.motor_marks[-1]["t1"] is None:
                self.motor_marks[-1]["t1"] = t_eng
            if self.run is not None:
                self.run["completed"] = kw.get("completed", False)
                self.run["battery_end"] = kw.get("battery")
                self.motor_lbl.config(fg="#b26a00", text="motor stopped: waiting for the last verdict...")
                self.root.after(SUMMARY_DELAY_MS, self._live_done)
        elif state == "paused":
            self.motor_lbl.config(fg="#b26a00", text=(
                f"{'DRY RUN ' if self.args.motor_dry_run else ''}MOTOR {kw['motor']} STOPPED {kw['seconds']:g} s "
                f"between steps ({kw['step']}/{kw['n_steps']} done)"))
        elif state == "idle":
            self.motor_running = False
            if self.run is None:
                self.motor_lbl.config(fg="#222", text="motor: idle")
        elif state == "connecting":
            self.motor_lbl.config(fg="#b26a00", text="motor: connecting to CubePilot...")
        self.dirty = True

    # ------------------------------------------------------------ events
    def _log_line(self, text: str, level: str = "info"):
        self.log.insert("end", text + "\n", level)
        self.log.see("end")

    def _set_banner(self, text: str, color: str):
        self.banner.config(text=text, bg=color)

    def _tick(self):
        try:
            for _ in range(2000):
                kind, kw = self.q.get_nowait()
                self._handle(kind, kw)
        except queue.Empty:
            pass
        if self.dirty and not self.paused:
            self._redraw()
            self.dirty = False
        self.root.after(UI_MS, self._tick)

    def _handle(self, kind: str, kw: dict):
        if kind == "log":
            self._log_line(kw["text"], kw["level"])
        elif kind == "status":
            e = kw["e"]
            self.last_status = e
            self.status_hist.append(e)
            for c, (pb, val) in self.prog.items():
                s = e["collected"].get(c, 0.0)
                pb["value"] = min(s, 20)
                val.config(text=f"{s:.0f} s" + (" ready" if s >= 20 else ""))
            if self.last_verdict is None and not self.summary_shown:
                missing = [c for c, s in e["collected"].items() if s < 20]
                self._set_banner(f"COLLECTING  ({e['state']}{' settled' if e['settled'] else ''})  "
                                 f"still need: {', '.join(missing) or '-'}", "#616161")
            self.dirty = True
        elif kind == "extra":
            self.last_extra = kw
            self.dirty = True
        elif kind == "verdict":
            e = kw["e"]
            self.last_verdict = kw
            self.verdicts.append(e)
            if self.run is not None:
                self.run["verdicts"].append(e)
            fault = e["verdict"] == "FAULT DETECTED"
            margin = e["score"] - e["cutoff"]
            border = abs(margin) < 0.15 * e["cutoff"]
            text = (f"{e['verdict']}   score {e['score']:.1f} / cutoff {e['cutoff']:.1f}   "
                    + ("COUNTS" if e.get("counted") else "warm-up, not counted"))
            if border:
                text += "   (borderline)"
            if kw["filled"]:
                text += f"   ({len(kw['filled'])} features missing: unreliable)"
            self._set_banner(text, ("#c62828" if fault else "#2e7d32") if e.get("counted") else
                             ("#e57373" if fault else "#81c784"))
            self.dirty = True
        elif kind == "reset":
            self.last_verdict = None
            self.verdicts.clear()
            self.dirty = True
        elif kind == "motor":
            self._motor_event(kw)
        elif kind == "motor_log":
            self._motor_note(kw["text"], kw["level"])
        elif kind == "saving":
            self.motor_lbl.config(fg="#b26a00", text="saving raw data... keep the window open")
        elif kind == "replay_result":
            if self.run is not None:
                self.run["replay"] = kw.get("verdicts")
                self.run["replay_error"] = kw.get("error")
                self._final_summary()
        elif kind == "listening":
            if self.pending_plan is not None:
                self._dispatch(self.pending_plan)
        elif kind == "done":
            if self.pending_plan is not None:
                self.pending_plan = None
                self._log_line("Detector ended before the boards streamed: motor NOT started", "error")
            if self.motor_running and not self.args.motor_dry_run:
                self._log_line("Detector stopped while the motor was running: stopping the motor", "warn")
                self.motor.stop()
            self.start_btn.config(state="normal")
            self.stop_btn.config(state="disabled")
            self._log_line(f"Session ended. Logs: {kw['folder']}")
            if self.awaiting_replay and self.run is not None:
                self.awaiting_replay = False
                if self.session is not None and self.session.raw_saved:
                    self._start_replay()
                else:
                    self.run["replay_error"] = "no raw data saved"
                    self._final_summary()
            elif self.last_verdict is None and not self.summary_shown:
                self._set_banner("ENDED WITHOUT A VERDICT (a step never reached 20 s settled)", "#9e9e9e")
            if self.args.screenshot:
                self.root.after(800, self._auto_screenshot)

    # ------------------------------------------------------------ drawing
    def _redraw(self):
        self._update_text()
        self._plot_waves()
        self._plot_rpm()
        self._plot_scores()
        self._plot_features()
        self.canvas.draw_idle()

    def _update_text(self):
        x = self.last_extra or {}
        src = x.get("source") or {}
        if src.get("kind") == "replay":
            txt = (f"REPLAY {src['index']}  {src['file']}\n"
                   f"position {src['pos_s']:6.1f} / {src['dur_s']:.1f} s   speed {src['speed']}")
        elif src.get("kind") == "live":
            lines = [f"LIVE  up {src['uptime_s']:.0f} s   host start offset mic-accel {src['start_diff_ms']:+.1f} ms"]
            for name, b in src["boards"].items():
                meas = "-" if b["measured"] is None else f"{b['measured']:.1f}"
                lines.append(f"{name:5s} {b['port']:6s} {meas:>7s}/{b['rate']} Hz  n={b['samples']}")
                lines.append(f"      gaps seq {b['seq_gaps']} time {b['time_gaps']} corrupt {b['corrupt']}  "
                             f"age {b['age_s']:.2f} s backlog {b['backlog']}")
            txt = "\n".join(lines)
        else:
            txt = "-"
        self.info["source"].config(text=txt)

        s, eng = self.last_status, x.get("engine")
        if s:
            rpm = "-" if np.isnan(s["rpm"]) else f"{s['rpm']:.0f}"
            band = next((f"{c} {lo:.0f}-{hi:.0f}" for c, (lo, hi) in self.session.cfg.bands.items()
                         if s["rpm"] == s["rpm"] and lo <= s["rpm"] < hi), "outside all bands")
            prom_ok = s["prominence"] >= self.session.cfg.min_prominence
            lines = [f"t={s['t']:.0f} s  state {s['state']}  {'SETTLED' if s['settled'] else 'not settled'}",
                     f"RPM {rpm}  ({band})   blade-pass {s['rpm'] / 60 * 3:.1f} Hz" if s["rpm"] == s["rpm"]
                     else "RPM -",
                     f"prominence {s['prominence']:.1f}  (min {self.session.cfg.min_prominence:g}: "
                     f"{'tone OK' if prom_ok else 'NO MOTOR TONE'})"]
            if eng:
                lines.append(f"last {eng['n_confirm']} labels {eng['labels']} (all equal + not OFF = settled)")
                lines.append("running " + "  ".join(f"{c} {v:.0f}" for c, v in eng["running"].items())
                             + "   ready " + ("  ".join(f"{c} {v:.0f}" for c, v in eng["ready"].items()) or "-"))
            self.info["engine"].config(text="\n".join(lines))

        lv = x.get("levels") or {}
        if lv and self.session:
            arm = self.session.arm
            lines = []
            for k, unit in (("mic", "mic RMS"), ("acc", "acc |vib|")):
                if k in lv:
                    vals = lv[k]
                    loud = int(np.argmax(vals)) + 1
                    row = "  ".join(f"{'*' if i + 1 == arm else ' '}{i + 1}:{v:6.1f}" for i, v in enumerate(vals))
                    flag = "" if loud == arm else f"  <- loudest is arm {loud}"
                    lines.append(f"{unit:9s} {row}{flag}")
            lines.append("* = selected arm. A hint only: gains differ, neighbours leak.")
            self.info["levels"].config(text="\n".join(lines))

        v = self.last_verdict
        if v:
            e = v["e"]
            lines = [f"t={e['t']:.0f} s  {e['verdict']}",
                     f"score {e['score']:.2f}  cutoff {e['cutoff']:.2f}  margin {e['score'] - e['cutoff']:+.2f}",
                     "windows " + ", ".join(f"{w:.2f}" for w in e["window_scores"]),
                     "RPM used " + "  ".join(f"{c} {r:.0f}" for c, r in e["rpm"].items()),
                     f"missing features {len(v['filled'])}" + (f": {', '.join(v['filled'][:4])}" if v["filled"] else ""),
                     f"verdicts so far {len(self.verdicts)}, fault "
                     f"{sum(x['verdict'] == 'FAULT DETECTED' for x in self.verdicts)}"]
            self.info["verdict"].config(text="\n".join(lines))
            self.info["contrib"].config(text=self._breakdown(v))

    def _median_window(self, v: dict) -> ScoredWindow:
        scores = v["e"]["window_scores"]
        return v["windows"][int(np.argsort(scores)[len(scores) // 2])]

    def _breakdown(self, v: dict) -> str:
        w = self._median_window(v)
        names = self.session.model.features
        c = w.explanation.contrib
        by_cond = {k: c[[n.startswith(k + "_") for n in names]].sum() for k in DEFAULT_BANDS}
        by_sens = {k: c[[n.split("_")[1] == k for n in names]].sum() for k in SENSORS}
        top_pc = np.argsort(-np.abs(w.explanation.pc_contrib))[:3]
        n_clip = int(w.explanation.clipped.sum())
        return "\n".join([
            f"window score {w.explanation.score:.2f} = sum of terms below",
            "by step   " + "  ".join(f"{k} {val:+6.1f}" for k, val in by_cond.items()),
            "by sensor " + "  ".join(f"{k} {val:+6.1f}" for k, val in by_sens.items()),
            "top PCs   " + "  ".join(f"PC{i + 1} {w.explanation.pc_contrib[i]:+.1f}" for i in top_pc),
            f"|z| max {np.abs(w.explanation.z).max():.1f}   clipped at 50: {n_clip}",
        ])

    def _plot_waves(self):
        x = self.last_extra
        if not x:
            return
        a = self.ax["mic"]
        a.clear()
        a.set_title("Own-arm mic (last 2 s, raw ADC)", fontsize=9)
        m = x["mic"]
        if len(m):
            t = np.arange(len(m)) / af.MIC_FS - len(m) / af.MIC_FS
            a.plot(t, m, lw=0.4, color="#333")
            if m.min() <= 0 or m.max() >= 4095:
                a.text(0.01, 0.9, "CLIPPING", color="red", transform=a.transAxes, fontsize=9, weight="bold")
        a.tick_params(labelsize=7)

        a = self.ax["acc"]
        a.clear()
        a.set_title("Own-arm accel x/y/z (last 2 s, mean removed)", fontsize=9)
        acc = x["acc"]
        if len(acc):
            t = np.arange(len(acc)) / af.ACC_FS - len(acc) / af.ACC_FS
            for j, (lab, col) in enumerate(zip("xyz", ("#1f77b4", "#ff7f0e", "#2ca02c"))):
                a.plot(t, acc[:, j] - acc[:, j].mean(), lw=0.4, color=col, label=lab)
            a.legend(fontsize=7, loc="upper right")
        a.tick_params(labelsize=7)

        a = self.ax["psd"]
        a.clear()
        a.set_title("Mic spectrum 100-600 Hz (last 3 s): blade-pass search 180-450 Hz", fontsize=9)
        p = x.get("psd")
        if p:
            a.semilogy(p["f"], p["p"], lw=0.8, color="#333")
            a.axvspan(180, 450, color="#ffeb3b", alpha=0.15)
            for c, (lo, hi) in self.session.cfg.bands.items():
                a.axvspan(lo / 60 * 3, hi / 60 * 3, ymin=0, ymax=0.04, color=COND_COLORS[c], alpha=0.8)
            a.axvline(p["bp"], color="red", lw=1)
            a.text(0.01, 0.9, f"peak {p['bp']:.1f} Hz = {p['bp'] / 3 * 60:.0f} RPM, prominence {p['prom']:.1f}",
                   transform=a.transAxes, fontsize=8, color="red")
        a.set_xlabel("Hz (coloured strip = C1/C2/C3 blade-pass ranges)", fontsize=7)
        a.tick_params(labelsize=7)

    def _plot_rpm(self):
        a = self.ax["rpm"]
        a.clear()
        a.set_title("RPM and detected step, whole session (filled = settled, kept)", fontsize=9)
        if self.session:
            for c, (lo, hi) in self.session.cfg.bands.items():
                a.axhspan(lo, hi, color=COND_COLORS[c], alpha=0.08)
                a.text(0.995, (lo + hi) / 2, c, transform=a.get_yaxis_transform(), ha="right",
                       va="center", fontsize=7, color=COND_COLORS[c])
        hist = list(self.status_hist)[-RPM_HISTORY_S:]
        if hist:
            t = np.array([h["t"] for h in hist])
            r = np.array([h["rpm"] for h in hist])
            for st in COND_COLORS:
                for settled in (True, False):
                    k = np.array([h["state"] == st and h["settled"] == settled for h in hist])
                    if k.any():
                        a.scatter(t[k], r[k], s=10, color=COND_COLORS[st] if settled else "none",
                                  edgecolors=COND_COLORS[st], linewidths=0.8)
            for v in self.verdicts:
                if v["t"] >= t[0]:
                    a.axvline(v["t"], color="#c62828" if v["verdict"] == "FAULT DETECTED" else "#2e7d32",
                              lw=0.6, ls=":")
            finite = r[np.isfinite(r)]
            if len(finite):
                a.set_ylim(min(3500, finite.min() - 200), max(9500, finite.max() + 200))
        for m in self.motor_marks:
            t1 = m["t1"] if m["t1"] is not None else (self.last_status["t"] if self.last_status else m["t0"])
            a.axvspan(m["t0"], max(t1, m["t0"] + 0.5), ymin=0.94, ymax=1.0, color="#ff9800", alpha=0.6)
            a.text((m["t0"] + t1) / 2, 0.97, f"M{m['motor']} {m['percent']:g}%", transform=a.get_xaxis_transform(),
                   ha="center", va="center", fontsize=6.5)
        a.set_xlabel("engine time s (dotted = verdict, orange strip = commanded throttle)", fontsize=7)
        a.tick_params(labelsize=7)

    def _plot_scores(self):
        a = self.ax["score"]
        a.clear()
        a.set_title("Score history (big filled = counts, hollow = warm-up; small dots = 3 windows)", fontsize=9)
        if self.verdicts:
            t = [v["t"] for v in self.verdicts]
            a.plot(t, [v["score"] for v in self.verdicts], "-", color="#333", lw=1)
            for v in self.verdicts:
                counted = v.get("counted")
                a.scatter([v["t"]], [v["score"]], s=40 if counted else 22, zorder=3,
                          color=("#c62828" if v["score"] > v["cutoff"] else "#2e7d32") if counted else "none",
                          edgecolors="#333")
            for v in self.verdicts:
                a.scatter([v["t"]] * 3, v["window_scores"], s=8, color="#888")
            cut = self.verdicts[-1]["cutoff"]
            a.axhline(cut, color="#c62828", ls="--", lw=1)
            a.text(0.01, cut, f" cutoff {cut:.1f}", color="#c62828", fontsize=7,
                   transform=a.get_yaxis_transform(), va="bottom")
            a.set_ylim(0, max(cut * 1.6, max(max(v["window_scores"]) for v in self.verdicts) * 1.1))
        a.set_xlabel("engine time s", fontsize=7)
        a.tick_params(labelsize=7)

    def _plot_features(self):
        a = self.ax["feat"]
        a.clear()
        a.set_title("Top 12 feature terms of median window (sum of all = score)", fontsize=9)
        if self.last_verdict:
            w = self._median_window(self.last_verdict)
            names = self.session.model.features
            c, z = w.explanation.contrib, w.explanation.z
            idx = np.argsort(-np.abs(c))[:12][::-1]
            labels = [f"{names[i]} (z {z[i]:+.1f}){' MISSING' if names[i] in w.filled else ''}" for i in idx]
            a.barh(range(len(idx)), c[idx], color=["#c62828" if c[i] > 0 else "#1565c0" for i in idx])
            a.set_yticks(range(len(idx)))
            a.set_yticklabels(labels, fontsize=6.5)
            a.axvline(0, color="#333", lw=0.5)
        a.set_xlabel("term (red pushes score up)", fontsize=7)
        a.tick_params(axis="x", labelsize=7)

    # ------------------------------------------------------------ snapshot
    def snapshot(self, path: Path | None = None, grab_window: bool = True) -> Path | None:
        if not self.session:
            return None
        stamp = datetime.now().strftime("%H-%M-%S")
        base = path or (self.session.folder / f"snapshot_{stamp}")
        self._redraw()
        self.canvas.draw()
        self.fig.savefig(f"{base}_plots.png", dpi=110)
        dump = {"config": {k: v for k, v in asdict(self.session.cfg).items()},
                "status_history": list(self.status_hist)[-RPM_HISTORY_S:],
                "verdicts": self.verdicts,
                "motor_steps": self.motor_marks,
                "motor_dry_run": self.args.motor_dry_run}
        if self.last_verdict:
            names = self.session.model.features
            dump["last_verdict_windows"] = [
                {"score": w.explanation.score, "filled": w.filled,
                 "features": {n: dict(value=w.features.get(n), z=float(w.explanation.z[i]),
                                      term=float(w.explanation.contrib[i]))
                              for i, n in enumerate(names)}}
                for w in self.last_verdict["windows"]]
        dump["panels"] = {k: lbl.cget("text") for k, lbl in self.info.items()}
        dump["banner"] = self.banner.cget("text")
        dump["events"] = self.log.get("1.0", "end").splitlines()
        Path(f"{base}.json").write_text(json.dumps(dump, indent=1, default=_json_default))
        if grab_window:
            self._grab_window(f"{base}_window.png")
        self._log_line(f"Snapshot saved: {base}_plots.png, {base}.json")
        return Path(base)

    def _grab_window(self, path: str):
        # Screen capture copies whatever is on top at those pixels, so only grab when the window is in front.
        try:
            from PIL import ImageGrab
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.update()
            if self.root.focus_displayof() is None and self.root.state() != "normal":
                raise RuntimeError("window not visible")
            x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
            ImageGrab.grab((x, y, x + self.root.winfo_width(), y + self.root.winfo_height())).save(path)
        except Exception as e:
            self._log_line(f"window screenshot skipped ({e}); plots PNG + JSON saved", "warn")
        finally:
            self.root.attributes("-topmost", False)

    def _auto_screenshot(self):
        self.snapshot(Path(self.args.screenshot), grab_window=False)
        if self.args.close_after_screenshot:
            self._close()


class MotorDialog:
    """One location, one click: motor, throttle steps and holds (defaults = motor_hold.py). RPM cannot be
    commanded (PX4 motor test is open-loop throttle); the detector measures the real one."""

    def __init__(self, app: App, dry_run: bool):
        self.app = app
        w = self.win = tk.Toplevel(app.root)
        w.title("Run motor" + (" (DRY RUN)" if dry_run else ""))
        w.transient(app.root)
        w.grab_set()
        pad = dict(padx=6, pady=3)
        warn = ("DRY RUN: nothing is sent to the CubePilot." if dry_run else
                "PROPS ON. The motor spins once you type START and press Run. Esc or STOP MOTORS stops it.")
        tk.Label(w, text=warn, fg="white", bg="#2e7d32" if dry_run else "#c62828",
                 font=("Segoe UI", 11, "bold"), padx=8, pady=6).grid(row=0, column=0, columnspan=6, sticky="ew")

        tk.Label(w, text="Location / motor").grid(row=1, column=0, columnspan=2, sticky="w", **pad)
        loc = app.loc_var.get()
        self.motor_var = tk.StringVar(value=loc[1:] if loc[1:] in "1234" else "1")
        box = ttk.Combobox(w, textvariable=self.motor_var, values=["1", "2", "3", "4"], width=4, state="readonly")
        box.grid(row=1, column=2, sticky="w", **pad)
        box.bind("<<ComboboxSelected>>", lambda _e: self._update())
        tk.Label(w, text="Note (setup + parts)").grid(row=1, column=3, sticky="e", **pad)
        ttk.Entry(w, textvariable=app.note_var, width=26).grid(row=1, column=4, columnspan=2, sticky="w", **pad)

        for col, head in enumerate(["Use", "Step", "Throttle %", "Seconds", "Expected RPM (r2 rig)"]):
            tk.Label(w, text=head, font=("Segoe UI", 9, "bold")).grid(row=2, column=col, sticky="w", **pad)
        self.rows = []
        for i, (cond, (pct, rpm, secs)) in enumerate(PRESETS.items()):
            use, p, s = tk.BooleanVar(value=True), tk.StringVar(value=f"{pct:g}"), tk.StringVar(value=f"{secs:g}")
            r = 3 + i
            ttk.Checkbutton(w, variable=use, command=self._update).grid(row=r, column=0, **pad)
            tk.Label(w, text=cond, fg=COND_COLORS[cond], font=("Segoe UI", 10, "bold")).grid(row=r, column=1, **pad)
            ttk.Entry(w, textvariable=p, width=7).grid(row=r, column=2, **pad)
            ttk.Entry(w, textvariable=s, width=7).grid(row=r, column=3, **pad)
            tk.Label(w, text=f"about {rpm} at {pct:g}%").grid(row=r, column=4, sticky="w", **pad)
            for var in (p, s):
                var.trace_add("write", lambda *_: self._update())
            self.rows.append((use, p, s))
        tk.Label(w, text="Motor stopped between steps (s)").grid(row=6, column=0, columnspan=3, sticky="w", **pad)
        self.pause_var = tk.StringVar(value=f"{DEFAULT_PAUSE_S:g}")
        ttk.Entry(w, textvariable=self.pause_var, width=7).grid(row=6, column=3, **pad)
        self.pause_var.trace_add("write", lambda *_: self._update())

        tk.Label(w, justify="left", fg="#555", text=(
            "Defaults = motor_hold.py: C1 60 s, C2 60 s, C3 90 s, 5 s stopped between steps (about 3 min 40 s).\n"
            f"Verdicts start about 23 s into C3. Only verdicts once every step has {COUNT_AFTER_S:.0f} s settled count\n"
            f"(about 53, 63, 73, 83 s into C3); earlier ones are shown as warm-up. Limits: {MAX_PERCENT:g}% throttle, "
            f"{MAX_STEP_S:g} s per step.")
                 ).grid(row=7, column=0, columnspan=6, sticky="w", **pad)

        self.live_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(w, text="Start the Live detector on this location first and wait for both boards",
                        variable=self.live_var).grid(row=8, column=0, columnspan=6, sticky="w", **pad)
        self.finish_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(w, text="When the motor is done: stop the detector, save the raw data, replay it, show the summary",
                        variable=self.finish_var).grid(row=9, column=0, columnspan=6, sticky="w", **pad)
        tk.Label(w, text="Props clear, people away, cutoff in reach. Type START:" if not dry_run else
                 "Dry run. Type START:").grid(row=10, column=0, columnspan=4, sticky="w", **pad)
        self.start_var = tk.StringVar()
        start_entry = ttk.Entry(w, textvariable=self.start_var, width=10)
        start_entry.grid(row=10, column=4, sticky="w", **pad)
        self.start_var.trace_add("write", lambda *_: self._update())
        self.summary = tk.Label(w, font=("Consolas", 10), anchor="w")
        self.summary.grid(row=11, column=0, columnspan=6, sticky="w", **pad)
        btns = tk.Frame(w)
        btns.grid(row=12, column=0, columnspan=6, sticky="e", **pad)
        self.run_btn = tk.Button(btns, text="Run", width=10, font=("Segoe UI", 11, "bold"), bg="#ff9800",
                                 command=self._run)
        self.run_btn.pack(side="left", padx=4)
        tk.Button(btns, text="Cancel", width=10, command=w.destroy).pack(side="left")
        w.bind("<Escape>", lambda _e: (app.stop_motors(), w.destroy()))
        start_entry.focus_set()
        self._update()

    def _plan(self) -> MotorPlan:
        steps = tuple(Step(float(p.get()), float(s.get())) for use, p, s in self.rows if use.get())
        return MotorPlan(motor=int(self.motor_var.get()), steps=steps, pause_s=float(self.pause_var.get()))

    def _update(self):
        try:
            plan = self._plan()
            plan.validate()
            text, ok = f"L{plan.motor}: " + " -> ".join(f"{s.percent:g}% {s.seconds:g}s" for s in plan.steps)                 + f"   total {plan.total_s / 60:.1f} min", True
        except ValueError as e:
            text, ok = f"not valid: {e}", False
        self.summary.config(text=text, fg="#222" if ok else "#c62828")
        typed = self.start_var.get().strip().upper() == "START"
        self.run_btn.config(state="normal" if ok and typed else "disabled")

    def _run(self):
        if self.start_var.get().strip().upper() != "START":
            return
        try:
            self.app.request_motor_run(self._plan(), self.live_var.get(), self.finish_var.get())
        except ValueError as e:
            self.summary.config(text=str(e), fg="#c62828")
            return
        self.win.destroy()


def _json_default(o):
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--location", default="L1")
    ap.add_argument("--ports", nargs="*")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--replay-dir", help="recordings folder with manifest.csv (switches to Replay)")
    ap.add_argument("--group", help="replay group, e.g. S3-L4 (setup + location)")
    ap.add_argument("--speed", default="5x", choices=list(SPEEDS))
    ap.add_argument("--min-prominence", type=float, default=MIN_PROMINENCE)
    ap.add_argument("--model", default=DEFAULT)
    ap.add_argument("--out", default=str(REPO / "recordings" / "realtime"))
    ap.add_argument("--start", action="store_true", help="start immediately")
    ap.add_argument("--screenshot", help="when the session ends, save plots PNG + JSON (panel text, events) "
                                         "to this path prefix")
    ap.add_argument("--close-after-screenshot", action="store_true")
    ap.add_argument("--motor-dry-run", action="store_true",
                    help="Run motor button goes through the whole flow but sends nothing to the CubePilot")
    ap.add_argument("--note", default="", help="setup and parts, stored in meta.json and the results table")
    ap.add_argument("--min-battery", type=float, default=DEFAULT_MIN_BATTERY_PCT,
                    help="refuse / stop a motor run at or below this battery percent")
    args = ap.parse_args()
    root = tk.Tk()
    App(root, args)
    root.mainloop()


if __name__ == "__main__":
    main()
