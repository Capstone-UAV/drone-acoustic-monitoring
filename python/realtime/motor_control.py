"""Spin one motor through throttle steps from the debug window (PX4 MAV_CMD_DO_MOTOR_TEST).

PROPS ON: this module moves motors. It is only started by a human pressing Run in detect_gui.py.

Talks to the CubePilot only (found by USB vendor ID), never to the ESP32 sensor ports, so the
detector can listen at the same time. Connection, battery reading and stop commands reuse
plan_runner.CubePilot, which is the code already used on the rig.

Safety:
- Each motor command carries a short timeout (CMD_TIMEOUT_S) and is re-sent every RESEND_S, so
  PX4 stops the motor by itself if this program hangs or dies.
- Stop is checked every RESEND_S; on stop, error, or end of the plan, stop commands are sent.
- Throttle is capped at MAX_PERCENT and each step at MAX_STEP_S.
- A run is refused when the battery reads at or below the limit, and stopped when it reads low
  LOW_POLLS_TO_STOP times in a row.
"""
from __future__ import annotations

import queue
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "software_integration"))

MAX_PERCENT = 60.0
MAX_STEP_S = 300.0
MAX_PAUSE_S = 30.0
RESEND_S = 0.5
CMD_TIMEOUT_S = 2.0
STOP_REPEATS = 3
LOW_POLLS_TO_STOP = 2
DEFAULT_MIN_BATTERY_PCT = 50
# Throttle %, the shaft RPM it gave in the r2 recordings (open loop: RPM is measured, not set), and the
# default hold in seconds, same as motor_hold.py: verdicts only count after C3 has run about 50 s.
PRESETS = {"C1": (25.0, 5000, 60.0), "C2": (35.0, 5750, 60.0), "C3": (55.0, 7450, 90.0)}
DEFAULT_PAUSE_S = 5.0          # motor stopped between steps, as in motor_hold.py


@dataclass(frozen=True)
class Step:
    percent: float
    seconds: float


@dataclass(frozen=True)
class MotorPlan:
    motor: int
    steps: tuple
    pause_s: float = 0.0

    def validate(self) -> None:
        if self.motor not in (1, 2, 3, 4):
            raise ValueError(f"Motor must be 1 to 4, got {self.motor}.")
        if not self.steps:
            raise ValueError("No steps enabled.")
        for s in self.steps:
            if not 0 < s.percent <= MAX_PERCENT:
                raise ValueError(f"Throttle {s.percent:g}% is outside 0 to {MAX_PERCENT:g}%.")
            if not 0 < s.seconds <= MAX_STEP_S:
                raise ValueError(f"Step time {s.seconds:g} s is outside 0 to {MAX_STEP_S:g} s.")
        if not 0 <= self.pause_s <= MAX_PAUSE_S:
            raise ValueError(f"Pause {self.pause_s:g} s is outside 0 to {MAX_PAUSE_S:g} s.")

    @property
    def total_s(self) -> float:
        return sum(s.seconds for s in self.steps) + self.pause_s * (len(self.steps) - 1)


class FakeCubePilot:
    """Dry run: same calls, nothing is sent anywhere."""

    port = "DRY-RUN"

    def __init__(self, note: Callable[[str, str], None]):
        self.note = note
        self.pct = 90

    def connect(self):
        self.note("DRY RUN: no CubePilot used, no motor will move", "warn")

    def send_motor(self, motor, percent, timeout):
        pass

    def stop_motor(self, motor):
        pass

    def stop_all(self):
        pass

    def read_battery(self, wait_s=4.0):
        return {"pct": self.pct, "volts": 16.4, "state": 1, "fault": 0}

    def poll_battery(self):
        return {"pct": self.pct, "volts": 16.4, "state": 1, "fault": 0}

    def close(self):
        pass


def _real_cubepilot():
    import plan_runner  # pymavlink + the rig-tested CubePilot class
    plan_runner.notify = lambda kind, **data: None
    return plan_runner.CubePilot()


class MotorController(threading.Thread):
    """Owns the CubePilot link. The UI only calls run(), stop() and quit()."""

    def __init__(self, post: Callable[..., None], dry_run: bool, min_battery_pct: float):
        super().__init__(daemon=True)
        self.post = post
        self.dry_run = dry_run
        self.min_battery = min_battery_pct
        self.cmds: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.busy = False
        self.cp = None

    # ------------------------------------------------------------ UI side
    def run_plan(self, plan: MotorPlan):
        plan.validate()
        self.stop_event.clear()
        self.cmds.put(("run", plan))

    def stop(self):
        self.stop_event.set()
        self.cmds.put(("stop_all", None))

    def quit(self):
        self.stop_event.set()
        self.cmds.put(("quit", None))

    # ------------------------------------------------------------ thread side
    def note(self, text: str, level: str = "info"):
        self.post("motor_log", text=text, level=level)

    def run(self):
        try:
            while True:
                cmd, arg = self.cmds.get()
                if cmd == "quit":
                    break
                if cmd == "stop_all":
                    if self.cp is not None and not self.busy:
                        self._stop_all()
                    continue
                try:
                    self._run(arg)
                except Exception as e:
                    self.note(f"motor run failed: {type(e).__name__}: {e}", "error")
                    self._stop_all()
                finally:
                    self.busy = False
                    self.post("motor", state="idle")
        finally:
            if self.cp is not None:
                self._stop_all()
                try:
                    self.cp.close()
                except Exception as e:
                    self.note(f"closing CubePilot: {e}", "warn")

    def _connect(self):
        if self.cp is not None:
            return
        self.post("motor", state="connecting")
        cp = FakeCubePilot(self.note) if self.dry_run else _real_cubepilot()
        try:
            cp.connect()
        except SystemExit as e:
            raise RuntimeError(str(e) or "CubePilot connection failed") from None
        self.cp = cp
        if not self.dry_run:
            self.note("CubePilot connected")

    def _stop_all(self):
        for _ in range(STOP_REPEATS):
            try:
                self.cp.stop_all()
            except Exception as e:
                self.note(f"stop command failed: {e}", "error")
            time.sleep(0.05)
        self.note("stop sent to all motors")

    def _stop_motor(self, motor: int):
        for _ in range(STOP_REPEATS):
            try:
                self.cp.stop_motor(motor)
            except Exception as e:
                self.note(f"stop command failed: {e}", "error")
            time.sleep(0.05)

    def _battery(self, fresh: bool = False):
        try:
            return self.cp.read_battery() if fresh else self.cp.poll_battery()
        except Exception as e:
            self.note(f"battery read failed: {e}", "warn")
            return None

    def _run(self, plan: MotorPlan):
        self.busy = True
        self._connect()
        if self.stop_event.is_set():
            self.note("run cancelled before start", "warn")
            return
        battery = self._battery(fresh=True)
        if battery is None:
            self.note("no battery reading: check the battery is connected", "warn")
        elif 0 <= battery["pct"] <= self.min_battery:
            raise RuntimeError(f"battery {battery['pct']}% ({battery['volts']} V) is at or below the "
                               f"{self.min_battery:g}% limit; swap it first")
        else:
            self.note(f"battery {battery['pct']}% {battery['volts']} V")
        steps = ", ".join(f"{s.percent:g}% {s.seconds:g} s" for s in plan.steps) +             (f", {plan.pause_s:g} s stopped between steps" if plan.pause_s else "")
        self.note(f"{'DRY RUN ' if self.dry_run else ''}motor {plan.motor}: {steps}", "warn")
        low = 0
        try:
            for i, step in enumerate(plan.steps):
                if i and plan.pause_s > 0:
                    self._stop_motor(plan.motor)
                    self.post("motor", state="paused", motor=plan.motor, step=i, n_steps=len(plan.steps),
                              seconds=plan.pause_s, battery=battery)
                    if self.stop_event.wait(plan.pause_s):
                        self.note(f"motor {plan.motor} stopped by STOP during the pause", "warn")
                        break
                self.post("motor", state="running", motor=plan.motor, step=i + 1, n_steps=len(plan.steps),
                          percent=step.percent, seconds=step.seconds, remaining=step.seconds, battery=battery,
                          step_start=True)
                start = time.monotonic()
                while True:
                    elapsed = time.monotonic() - start
                    if elapsed >= step.seconds or self.stop_event.is_set():
                        break
                    self.cp.send_motor(plan.motor, step.percent, CMD_TIMEOUT_S)
                    b = self._battery()
                    if b is not None:
                        battery = b
                        low = low + 1 if 0 <= b["pct"] <= self.min_battery else 0
                        if low >= LOW_POLLS_TO_STOP:
                            self.note(f"battery {b['pct']}% at or below limit: stopping", "error")
                            self.stop_event.set()
                            break
                    self.post("motor", state="running", motor=plan.motor, step=i + 1, n_steps=len(plan.steps),
                              percent=step.percent, seconds=step.seconds,
                              remaining=step.seconds - elapsed, battery=battery)
                    self.stop_event.wait(min(RESEND_S, max(0.0, step.seconds - elapsed)))
                if self.stop_event.is_set():
                    self.note(f"motor {plan.motor} stopped by STOP during step {i + 1}", "warn")
                    break
        finally:
            self._stop_motor(plan.motor)
            end = self._battery(fresh=True)
            if end is not None:
                battery = end
                self.note(f"battery after run {end['pct']}% {end['volts']} V")
            self.post("motor", state="stopped", motor=plan.motor, step_end=True,
                      completed=not self.stop_event.is_set(), battery=battery)
            self.note(f"motor {plan.motor} stop sent")
