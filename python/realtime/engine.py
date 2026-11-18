"""Real-time verdict engine for one drone location (one motor + its own mic and accelerometer).

Feed it the own-arm mic samples (5000 Hz) and accel x/y/z samples (2000 Hz) as they arrive.
It does not care where they come from (live serial or a replayed recording).

Every STEP_S seconds it estimates the shaft RPM from the last EST_S seconds of mic
(blade-pass peak / 3) and names the throttle condition from RPM bands:
  OFF  no clear motor tone, or RPM outside every band
  C1 / C2 / C3  RPM inside that band
A step's audio is kept for a condition only when every estimate covering it agrees
(the motor has settled, so spin-up and throttle changes are left out).

When C1, C2 and C3 each have 20 s of settled data, the model scores three 10 s windows
(0-10, 5-15, 10-20 s of the latest 20 s of each condition) and the verdict is
"FAULT DETECTED" if the median window score is above the cutoff, else "SAFE TO FLY".
After that it re-scores each time any condition gains another 10 s.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

import aerosense_features as af
from aerosense_model import Model

STEP_S = 1.0
EST_S = 3.0
# Shaft RPM bands per condition. r2 recordings measured C1 4816-5267, C2 5440-6100, C3 6885-8136 RPM.
DEFAULT_BANDS = {"C1": (4300.0, 5370.0), "C2": (5370.0, 6500.0), "C3": (6500.0, 9000.0)}
MIN_PROMINENCE = 20.0   # blade-pass peak / median power in 180-450 Hz; below = no motor tone


@dataclass
class Segment:
    """Contiguous settled data of one condition."""
    mic: list = field(default_factory=list)
    acc: list = field(default_factory=list)
    seconds: float = 0.0


class Engine:
    def __init__(self, model: Model | None = None, bands: dict | None = None,
                 min_prominence: float = MIN_PROMINENCE):
        self.model = model or Model()
        self.m = self.model.meta
        self.bands = bands or DEFAULT_BANDS
        self.min_prom = min_prominence
        self.mfs, self.afs = int(self.m["mic_fs"]), int(self.m["acc_fs"])
        self.obj_s, self.win_s = self.m["object_s"], self.m["window_s"]
        self.win_starts = self.m["window_starts_s"]
        self.n_confirm = int(round(EST_S / STEP_S))
        self.mic = np.zeros(0, np.float32)
        self.acc = np.zeros((0, 3), np.float32)
        self.base_step = 0         # step index of mic[0] / acc[0] (old data is trimmed)
        self.step = 0              # next step to process
        self.labels: list[str] = []
        self.current: dict[str, Segment] = {c: Segment() for c in self.bands}
        self.ready: dict[str, Segment] = {}
        self.scored_at: dict[str, float] = {}
        self._scored_seg: dict[str, Segment] = {}
        self.last_state = "OFF"
        self.last_rpm = float("nan")

    # ------------------------------------------------------------------ input
    def feed(self, mic: np.ndarray | None = None, acc: np.ndarray | None = None) -> list[dict]:
        if mic is not None and len(mic):
            self.mic = np.concatenate([self.mic, np.asarray(mic, np.float32)])
        if acc is not None and len(acc):
            self.acc = np.concatenate([self.acc, np.asarray(acc, np.float32).reshape(-1, 3)])
        events = []
        while True:
            t_end = self.step + 1  # this step covers seconds [step, step + 1)
            mi1 = (t_end - self.base_step) * self.mfs
            ai1 = (t_end - self.base_step) * self.afs
            if len(self.mic) < mi1 or len(self.acc) < ai1:
                break
            events += self._process_step(mi1, ai1)
            self.step += 1
            self._trim()
        return events

    def mark_gap(self):
        """Call when data was lost (serial gap): ends every running segment."""
        self._close_segments(keep=None)
        self.labels.clear()

    # ------------------------------------------------------------------ steps
    def _state(self, mic_win: np.ndarray) -> tuple[str, float, float]:
        f0, prom = af.blade_pass_peak(mic_win)
        rpm = f0 * 60.0
        if prom < self.min_prom:
            return "OFF", rpm, prom
        for c, (lo, hi) in self.bands.items():
            if lo <= rpm < hi:
                return c, rpm, prom
        return "OFF", rpm, prom

    def _process_step(self, mi1: int, ai1: int) -> list[dict]:
        events = []
        t = float(self.step + 1)
        if mi1 >= EST_S * self.mfs:
            state, rpm, prom = self._state(self.mic[mi1 - int(EST_S * self.mfs): mi1])
        else:
            state, rpm, prom = "OFF", float("nan"), 0.0
        self.labels.append(state)
        self.labels = self.labels[-self.n_confirm:]
        settled = len(self.labels) == self.n_confirm and len(set(self.labels)) == 1 and state != "OFF"
        self.last_state, self.last_rpm = state, rpm

        if settled:
            self._close_segments(keep=state)
            seg = self.current[state]
            seg.mic.append(self.mic[mi1 - self.mfs: mi1].copy())
            seg.acc.append(self.acc[ai1 - self.afs: ai1].copy())
            seg.seconds += STEP_S
            if seg.seconds >= self.obj_s:
                self.ready[state] = seg
        else:
            self._close_segments(keep=None)

        events.append(dict(kind="status", t=t, state=state, settled=settled, rpm=rpm, prominence=prom,
                           collected={c: self._seconds(c) for c in self.bands}))
        v = self._maybe_verdict(t)
        if v:
            events.append(v)
        return events

    def _close_segments(self, keep: str | None):
        """A condition's running segment ends when another state is seen."""
        for c in self.bands:
            if c != keep and self.current[c].seconds > 0:
                self.current[c] = Segment()

    def _seconds(self, c: str) -> float:
        cur = self.current[c].seconds
        rdy = self.ready[c].seconds if c in self.ready else 0.0
        return max(cur, rdy)

    def _trim(self):
        keep_s = int(EST_S) + 2
        drop = self.step - keep_s - self.base_step
        if drop > 0:
            self.mic = self.mic[drop * self.mfs:]
            self.acc = self.acc[drop * self.afs:]
            self.base_step += drop

    # ------------------------------------------------------------------ verdict
    def _latest(self, c: str) -> tuple[np.ndarray, np.ndarray]:
        seg = self.ready[c]
        n = int(self.obj_s / STEP_S)
        if len(seg.mic) > 4 * n:  # keep memory bounded
            seg.mic, seg.acc = seg.mic[-n:], seg.acc[-n:]
        return np.concatenate(seg.mic[-n:]), np.concatenate(seg.acc[-n:])

    def _maybe_verdict(self, t: float) -> dict | None:
        conds = list(self.bands)
        if not all(c in self.ready for c in conds):
            return None
        stamp = {c: self.ready[c].seconds for c in conds}
        new = [c for c in conds if self.ready[c] is not self._scored_seg.get(c)
               or stamp[c] - self.scored_at[c] >= self.win_s]
        if not new:
            return None
        data = {c: self._latest(c) for c in conds}
        rows, filled = [], 0
        for ws in self.win_starts:
            feats = {}
            for c in conds:
                mic, acc = data[c]
                m0, a0 = int(ws * self.mfs), int(ws * self.afs)
                feats.update(af.segment_features(mic[m0: m0 + int(self.win_s * self.mfs)],
                                                 acc[a0: a0 + int(self.win_s * self.afs)], c))
            x, nf = self.model.vector(feats)
            rows.append(x)
            filled += nf
        scores = self.model.score(np.vstack(rows))
        score = float(np.median(scores))
        rpm = {c: float(af.shaft_hz(data[c][0]) * 60) for c in conds}
        self.scored_at = stamp
        self._scored_seg = {c: self.ready[c] for c in conds}
        return dict(kind="verdict", t=t, verdict="FAULT DETECTED" if score > self.model.cutoff else "SAFE TO FLY",
                    score=score, cutoff=self.model.cutoff, window_scores=[float(s) for s in scores],
                    rpm=rpm, filled_features=filled)
