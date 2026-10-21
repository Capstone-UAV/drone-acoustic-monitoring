"""
Live viewer and recorder for both ESP32s:
  Board 1: mic_logger.ino   (4x MAX4466, 5000 Hz)
  Board 2: accel_logger.ino (4x ADXL335, 2000 Hz)

Install:  pip install pyserial numpy matplotlib
Run:      python drone_viewer.py                      (tries COM9 + COM10, else finds the boards)
          python drone_viewer.py --ports COM3 COM6    (any order, boards identify themselves)
          python drone_viewer.py --label prop_good_50pct

Controls at the bottom of the window:
  Window (s)          how much time is shown (max 60), press Enter
  Auto mic/accel Y    on by default: Y axis fits the data shown. All 4 mics share
                      one scale and all 4 accelerometers share one, so rows stay
                      comparable. Typing a Y min/max turns auto off for that group.
  Mic Y min/max       manual vertical range for the mic plots (ADC counts), press Enter
  Accel Y min/max     manual vertical range for the vibration plots (counts), press Enter
  Label               name used in saved file names, change it between tests, press Enter
  Save image          PNG of what is currently shown
  Export window       CSV of what is currently shown (one file per board)
  Record              starts a recording, click again to stop and save
  CSV / WAV / NPZ     formats written when a recording stops

Accelerometer rows show one vibration line per accelerometer: the size of the
combined X/Y/Z movement after removing each axis's average (so gravity and
sensor offset drop out). 0 means still, bigger means more vibration.
Exported files keep the raw X, Y, Z columns plus an accelN_vib column.

Nothing is saved automatically. Files go into ./recordings/<date_time>/,
created on the first save. Every file uses the same session clock (time_s),
so mic and accelerometer data line up.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import threading
import time
import wave
from collections import deque
from datetime import datetime

import numpy as np
import serial
from serial.tools import list_ports
import matplotlib.pyplot as plt
from matplotlib.figure import Figure
from matplotlib.widgets import Button, CheckButtons, TextBox

MAGIC = b"\xA5\x5A"
HDR = struct.Struct("<2sBBHII")  # magic, boardId, numCh, samplesPerBlock, seq, tStartUs

MIC_CH = [f"mic{m}_arm{m}" for m in range(1, 5)]
ACC_CH = [f"accel{a}_{ax}" for a in range(1, 5) for ax in "xyz"]

# Rates must match SAMPLE_RATE_HZ in each .ino
BOARDS = {
    1: {"name": "mic", "rate": 5000, "channels": MIC_CH},
    2: {"name": "accel", "rate": 2000, "channels": ACC_CH},
}

# Plot rows: (board id, channel indices, row label)
ROWS = [(1, [i], MIC_CH[i]) for i in range(4)] + \
       [(2, [3 * a, 3 * a + 1, 3 * a + 2], f"accel{a + 1}_vib") for a in range(4)]

DEFAULT_WINDOW_S = 5.0
MAX_WINDOW_S = 60.0
LIVE_MAX_PTS = 1500      # points drawn per line live (about one per screen pixel)
IMAGE_MAX_PTS = 20000    # points drawn per line in saved images
MIN_SPAN = {"mic": 40.0, "accel": 20.0}  # smallest auto Y span, so pure noise isn't blown up
AUTO_PAD = 0.10          # 10% headroom above/below the data when auto scaling
T0 = time.perf_counter() # session clock start
DEFAULT_PORTS = ["COM9", "COM10"]  # mic board, accel board on the rig laptop
RX_BUFFER = 1 << 20      # Windows' default serial buffer is a few KB, so a slow frame dropped mic bytes


class Reader(threading.Thread):
    """Reads one serial port in the background and figures out which board it is."""

    def __init__(self, port, baud):
        super().__init__(daemon=True)
        self.port = port
        self.ser = serial.Serial(port, baud, timeout=0.1)
        if hasattr(self.ser, "set_buffer_size"):
            self.ser.set_buffer_size(rx_size=RX_BUFFER)
        self.lock = threading.Lock()
        self.chunks = deque()
        self.kept = 0
        self.n_samples = 0
        self.first_spb = 0
        self.board_id = None
        self.name = None
        self.rate = None
        self.num_ch = None
        self.t_offset = None   # session time (s) of sample 0
        self.last_seq = None
        self.last_t = None
        self.elapsed_us = 0
        self.seq_gaps = 0      # packets lost or corrupted on the USB link
        self.time_gaps = 0     # ESP32 fell behind and skipped time
        self.error = None
        self.rec = None
        self.rec_start = 0
        self.rec_gaps0 = (0, 0)
        self.stop_flag = False

    def run(self):
        buf = bytearray()
        try:
            while not self.stop_flag:
                buf += self.ser.read(max(4096, self.ser.in_waiting))
                while True:
                    i = buf.find(MAGIC)
                    if i < 0:
                        del buf[:-1]
                        break
                    if i > 0:
                        del buf[:i]
                    if len(buf) < HDR.size:
                        break
                    _, board, nch, spb, seq, t = HDR.unpack_from(buf)
                    if not (1 <= nch <= 16 and 1 <= spb <= 1024):
                        del buf[:2]  # false match (boot text etc.), skip it
                        continue
                    size = HDR.size + spb * nch * 2
                    if len(buf) < size:
                        break
                    data = np.frombuffer(bytes(buf[HDR.size:size]), dtype="<u2").reshape(spb, nch)
                    del buf[:size]
                    self._add(board, nch, spb, seq, t, data)
        except serial.SerialException as e:
            self.error = f"{self.port} disconnected: {e}"
        finally:
            self.ser.close()

    def _add(self, board, nch, spb, seq, t, data):
        now = time.perf_counter()
        with self.lock:
            if self.board_id is None:
                cfg = BOARDS.get(board)
                if cfg is None:
                    self.error = f"{self.port}: unknown board ID {board}"
                    return
                if nch != len(cfg["channels"]):
                    self.error = (f"{self.port}: board {board} sends {nch} channels, "
                                  f"expected {len(cfg['channels'])}")
                    return
                self.error = None
                self.board_id, self.name = board, cfg["name"]
                self.rate, self.num_ch = cfg["rate"], nch
                self.first_spb = spb
                self.t_offset = now - T0 - spb / self.rate
            elif board != self.board_id or nch != self.num_ch:
                return
            if self.last_seq is not None:
                if seq != (self.last_seq + 1) & 0xFFFFFFFF:
                    self.seq_gaps += 1
                dt = (t - self.last_t) & 0xFFFFFFFF
                if abs(dt - spb * 1e6 / self.rate) > 2:
                    self.time_gaps += 1
                self.elapsed_us += dt
            self.last_seq, self.last_t = seq, t
            self.chunks.append(data)
            self.n_samples += spb
            self.kept += spb
            while self.kept - len(self.chunks[0]) >= MAX_WINDOW_S * self.rate:
                self.kept -= len(self.chunks.popleft())
            if self.rec is not None:
                self.rec.append(data)

    def measured_rate(self):
        with self.lock:
            if self.elapsed_us <= 0:
                return None
            return (self.n_samples - self.first_spb) / (self.elapsed_us / 1e6)

    def latest(self, n):
        """Returns (index of first sample, samples) for up to the last n samples."""
        with self.lock:
            if not self.chunks:
                return None
            total = self.n_samples
            parts, count = [], 0
            for c in reversed(self.chunks):
                parts.append(c)
                count += len(c)
                if count >= n:
                    break
        x = np.concatenate(parts[::-1])[-n:]
        return total - len(x), x

    def start_rec(self):
        with self.lock:
            self.rec = []
            self.rec_start = self.n_samples
            self.rec_gaps0 = (self.seq_gaps, self.time_gaps)

    def stop_rec(self):
        with self.lock:
            parts = self.rec or []
            self.rec = None
            data = np.concatenate(parts) if parts else np.zeros((0, self.num_ch), dtype="<u2")
            return {
                "start_idx": self.rec_start,
                "data": data,
                "seq_gaps": self.seq_gaps - self.rec_gaps0[0],
                "time_gaps": self.time_gaps - self.rec_gaps0[1],
            }


def open_boards(ports, baud, wait_s=4.0):
    readers = []
    for p in ports:
        try:
            r = Reader(p, baud)
        except serial.SerialException as e:
            print(f"Could not open {p} (close the Arduino Serial Monitor/Plotter if it is open): {e}")
            continue
        r.start()
        readers.append(r)

    deadline = time.time() + wait_s
    while time.time() < deadline and any(r.board_id is None for r in readers):
        time.sleep(0.05)

    boards = {}
    for r in readers:
        if r.board_id is None:
            print(f"{r.port}: {r.error or 'no data from this port, skipping'}")
            r.stop_flag = True
            continue
        if r.board_id in boards:
            raise SystemExit(f"{boards[r.board_id].port} and {r.port} both report board ID "
                             f"{r.board_id}. Check BOARD_ID in the sketches.")
        boards[r.board_id] = r
        print(f"{r.port}: {r.name} board (ID {r.board_id})")
    if not boards:
        raise SystemExit("No ESP32 data found. Check the USB cables, that DEBUG_PLOTTER is 0, "
                         "and that no other program has the port open.")
    for bid, cfg in BOARDS.items():
        if bid not in boards:
            print(f"Warning: {cfg['name']} board (ID {bid}) not found, its plots will stay empty")
    return boards


def envelope(t, y, max_pts):
    """Shrinks a long signal to min/max pairs so peaks stay visible when zoomed out."""
    if len(y) <= max_pts:
        return t, y
    bins = max_pts // 2
    k = len(y) // bins
    m = bins * k
    yr = y[-m:].reshape(bins, k)
    tt = np.repeat(t[-m:].reshape(bins, k)[:, 0], 2)
    yy = np.empty(2 * bins)
    yy[0::2] = yr.min(axis=1)
    yy[1::2] = yr.max(axis=1)
    return tt, yy


def vibration(xyz):
    """Combined X/Y/Z vibration size: each axis minus its average, then vector length."""
    d = xyz.astype(np.float64)
    d -= d.mean(axis=0)
    return np.sqrt((d ** 2).sum(axis=1))


def with_vibration(bid, x):
    """For the accel board, adds one accelN_vib column per accelerometer after the raw axes."""
    names = list(BOARDS[bid]["channels"])
    if BOARDS[bid]["name"] != "accel" or len(x) == 0:
        return x, names, len(names)
    vib = np.column_stack([vibration(x[:, 3 * a:3 * a + 3]) for a in range(4)])
    names += [f"accel{a + 1}_vib" for a in range(4)]
    return np.column_stack([x, vib]), names, len(BOARDS[bid]["channels"])


def safe_name(text):
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", text.strip()).strip("_") or "test"


def save_csv(path, t, data, names, n_int=None):
    out = np.column_stack([t, data])
    n_int = data.shape[1] if n_int is None else n_int
    fmt = ["%.6f"] + ["%d"] * n_int + ["%.2f"] * (data.shape[1] - n_int)
    np.savetxt(path, out, delimiter=",", header="time_s," + ",".join(names),
               comments="", fmt=fmt)


def save_wav(path, x, rate):
    """16-bit WAV, same fixed gain for every mic (not normalized), so levels stay comparable."""
    y = ((x.astype(np.int32) - 2048) * 16).clip(-32768, 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(y.tobytes())


def plot_rows(axes, views, max_pts, lines=None):
    """Draws (or updates) every row. views = {board_id: (t, data)}.
    Returns the data range of each group, e.g. {"mic": (lo, hi), "accel": (lo, hi)}."""
    ranges = {}
    for row, (bid, chans, label) in enumerate(ROWS):
        if bid not in views:
            continue
        t, x = views[bid]
        y = vibration(x[:, chans]) if len(chans) == 3 else x[:, chans[0]]
        tt, yy = envelope(t, y, max_pts)
        if len(yy):
            g = BOARDS[bid]["name"]
            lo, hi = ranges.get(g, (np.inf, -np.inf))
            ranges[g] = (min(lo, float(yy.min())), max(hi, float(yy.max())))
        if lines is None:
            axes[row].plot(tt, yy, lw=0.5, color="C1" if len(chans) == 3 else "C0")
        else:
            lines[row].set_data(tt, yy)
    return ranges


def apply_ylims(axes, lims):
    for row, (bid, _, label) in enumerate(ROWS):
        axes[row].set_ylim(*lims[BOARDS[bid]["name"]])
        axes[row].set_ylabel(label, fontsize=8)


def auto_target(name, lo, hi):
    """Y range that fits lo..hi with padding and a minimum span."""
    span = max(hi - lo, MIN_SPAN[name])
    mid = (hi + lo) / 2
    lo, hi = mid - span / 2 * (1 + 2 * AUTO_PAD), mid + span / 2 * (1 + 2 * AUTO_PAD)
    if name == "accel":  # vibration size is never negative, keep 0 at the bottom
        hi, lo = hi - min(lo, 0), 0.0
    return [lo, hi]


class Viewer:
    def __init__(self, boards, label, out):
        self.boards = boards
        self.out = out
        self.session = None
        self.label = safe_name(label)
        self.state = {"window_s": DEFAULT_WINDOW_S,
                      "ylims": {"mic": [0.0, 4095.0], "accel": [0.0, 500.0]},
                      "auto": {"mic": True, "accel": True}}
        self.cur_lims = {k: list(v) for k, v in self.state["ylims"].items()}
        self._syncing = False
        self.recording = False
        self.rec_t0 = None
        self.rec_label = None
        self.pending_msg = None
        self.save_threads = []

        self.fig, self.axes = plt.subplots(len(ROWS), 1, figsize=(14, 11), sharex=True)
        self.fig.subplots_adjust(left=0.08, right=0.98, top=0.95, bottom=0.17, hspace=0.12)
        self.lines = []
        for row, (bid, chans, label) in enumerate(ROWS):
            ax = self.axes[row]
            lns = ax.plot([], [], lw=0.6, color="C1" if len(chans) == 3 else "C0",
                          animated=True)[0]
            ax.set_ylim(*self.state["ylims"][BOARDS[bid]["name"]])
            ax.set_ylabel(label, fontsize=8)
            ax.tick_params(labelsize=7)
            self.lines.append(lns)
        self.axes[-1].set_xlabel("Seconds ago")
        self.axes[0].set_xlim(-DEFAULT_WINDOW_S, 0)
        self.status = self.fig.suptitle("Waiting for data...", fontsize=10)
        self.msg = self.fig.text(0.39, 0.025, "", fontsize=9)
        self.status.set_animated(True)
        self.msg.set_animated(True)
        self.anim_artists = self.lines + [self.status, self.msg]
        self.bg = None
        self.fig.canvas.mpl_connect("draw_event", self.on_draw)

        f = self.fig
        self.tb_win = TextBox(f.add_axes([0.08, 0.065, 0.05, 0.035]), "Window (s) ",
                              initial=str(DEFAULT_WINDOW_S))
        self.tb_mic_lo = TextBox(f.add_axes([0.21, 0.065, 0.05, 0.035]), "Mic Y min ", initial="0")
        self.tb_mic_hi = TextBox(f.add_axes([0.32, 0.065, 0.05, 0.035]), "Mic Y max ", initial="4095")
        self.tb_acc_lo = TextBox(f.add_axes([0.45, 0.065, 0.05, 0.035]), "Accel Y min ", initial="0")
        self.tb_acc_hi = TextBox(f.add_axes([0.58, 0.065, 0.05, 0.035]), "Accel Y max ", initial="500")
        self.tb_label = TextBox(f.add_axes([0.68, 0.065, 0.14, 0.035]), "Label ", initial=self.label)
        self.btn_img = Button(f.add_axes([0.02, 0.012, 0.10, 0.035]), "Save image")
        self.btn_win = Button(f.add_axes([0.13, 0.012, 0.11, 0.035]), "Export window")
        self.btn_rec = Button(f.add_axes([0.25, 0.012, 0.12, 0.035]), "Record")
        self.chk = CheckButtons(f.add_axes([0.85, 0.005, 0.12, 0.10]),
                                ["CSV", "WAV", "NPZ"], [True, False, False],
                                useblit=False)  # draw ticks into the full redraw, or the live plot hides them
        self.chk_auto = CheckButtons(f.add_axes([0.70, 0.005, 0.13, 0.055]),
                                     ["Auto mic Y", "Auto accel Y"], [True, True],
                                     useblit=False)
        self.chk_auto.on_clicked(self.toggle_auto)

        self.tb_win.on_submit(self.set_window)
        self.tb_mic_lo.on_submit(lambda s: self.set_y("mic", 0, s))
        self.tb_mic_hi.on_submit(lambda s: self.set_y("mic", 1, s))
        self.tb_acc_lo.on_submit(lambda s: self.set_y("accel", 0, s))
        self.tb_acc_hi.on_submit(lambda s: self.set_y("accel", 1, s))
        self.tb_label.on_submit(self.set_label)
        self.btn_img.on_clicked(self.save_image)
        self.btn_win.on_clicked(self.export_window)
        self.btn_rec.on_clicked(self.toggle_record)

    # ---------- controls ----------
    def say(self, text):
        self.pending_msg = text

    def set_window(self, text):
        try:
            v = float(text)
        except ValueError:
            self.say("Window must be a number (seconds)")
            return
        self.state["window_s"] = min(max(v, 0.005), MAX_WINDOW_S)
        self.axes[0].set_xlim(-self.state["window_s"], 0)
        self.fig.canvas.draw_idle()
        self.say(f"Window set to {self.state['window_s']:g} s")

    def set_y(self, name, which, text):
        try:
            v = float(text)
        except ValueError:
            self.say("Y limits must be numbers")
            return
        # start from what is on screen now, so typing one bound keeps the other
        lims = list(self.cur_lims[name]) if self.state["auto"][name] else list(self.state["ylims"][name])
        lims[which] = v
        if lims[0] >= lims[1]:
            self.say("Y min must be below Y max")
            return
        self.state["ylims"][name] = lims
        self.cur_lims[name] = list(lims)
        if self.state["auto"][name]:
            self.state["auto"][name] = False
            self._syncing = True
            self.chk_auto.set_active(0 if name == "mic" else 1)
            self._syncing = False
        apply_ylims(self.axes, self.cur_lims)
        self.fig.canvas.draw_idle()
        self.say(f"{name} Y range {lims[0]:g} to {lims[1]:g} (auto off)")

    def toggle_auto(self, label):
        if self._syncing:
            return
        name = "mic" if "mic" in label else "accel"
        self.state["auto"][name] = not self.state["auto"][name]
        if not self.state["auto"][name]:
            self.cur_lims[name] = list(self.state["ylims"][name])
            apply_ylims(self.axes, self.cur_lims)
            self.fig.canvas.draw_idle()
        self.say(f"Auto {name} Y {'on' if self.state['auto'][name] else 'off'}")

    def update_ylims(self, ranges):
        """Rescales only when data would clip or uses under half the height,
        so the axes stay still most of the time (redrawing them is the slow part)."""
        changed = False
        for name, auto in self.state["auto"].items():
            if not auto or name not in ranges:
                continue
            lo, hi = auto_target(name, *ranges[name])
            cur = self.cur_lims[name]
            clips = lo < cur[0] or hi > cur[1]
            too_loose = (hi - lo) < 0.5 * (cur[1] - cur[0])
            if clips or too_loose:
                extra = 0.15 * (hi - lo)
                self.cur_lims[name] = [0.0 if name == "accel" else lo - extra, hi + extra]
                changed = True
        if changed:
            apply_ylims(self.axes, self.cur_lims)
        return changed

    def set_label(self, text):
        self.label = safe_name(text)
        self.say(f"Label set to {self.label}")

    def session_dir(self):
        if self.session is None:
            self.session = os.path.join(self.out, datetime.now().strftime("%Y%m%d_%H%M%S"))
        os.makedirs(self.session, exist_ok=True)
        return self.session

    def views(self):
        out = {}
        for bid, r in self.boards.items():
            res = r.latest(int(self.state["window_s"] * r.rate))
            if res is None:
                continue
            start, x = res
            out[bid] = (r.t_offset + (start + np.arange(len(x))) / r.rate, x)
        return out

    def save_image(self, _=None):
        v = self.views()
        if not v:
            self.say("No data yet")
            return
        stamp = datetime.now().strftime("%H%M%S")
        path = os.path.join(self.session_dir(), f"snapshot_{stamp}_{self.label}.png")
        fig = Figure(figsize=(14, 2 * len(ROWS)))
        axes = fig.subplots(len(ROWS), 1, sharex=True)
        plot_rows(axes, v, IMAGE_MAX_PTS)
        apply_ylims(axes, self.cur_lims)
        axes[-1].set_xlabel("Session time (s)")
        t_end = max(t[-1] for t, _ in v.values())
        axes[0].set_xlim(t_end - self.state["window_s"], t_end)
        fig.suptitle(f"{self.label}  |  {t_end - self.state['window_s']:.2f} to {t_end:.2f} s")
        fig.tight_layout()
        fig.savefig(path, dpi=130)
        self.say(f"Saved {os.path.basename(path)}")

    def export_window(self, _=None):
        v = self.views()
        if not v:
            self.say("No data yet")
            return
        stamp = datetime.now().strftime("%H%M%S")
        names = []
        for bid, (t, x) in v.items():
            cfg = BOARDS[bid]
            path = os.path.join(self.session_dir(), f"window_{stamp}_{self.label}_{cfg['name']}.csv")
            data, names_, n_int = with_vibration(bid, x)
            save_csv(path, t, data, names_, n_int)
            names.append(os.path.basename(path))
        self.say("Saved " + ", ".join(names))

    def toggle_record(self, _=None):
        if not self.recording:
            for r in self.boards.values():
                r.start_rec()
            self.recording = True
            self.rec_t0 = time.perf_counter()
            self.rec_wall = datetime.now()
            self.rec_label = self.label
            self.btn_rec.label.set_text("Stop recording")
            self.fig.canvas.draw_idle()
            self.say(f"Recording {self.rec_label}...")
        else:
            self.stop_record()

    def stop_record(self):
        results = {bid: r.stop_rec() for bid, r in self.boards.items()}
        self.recording = False
        self.btn_rec.label.set_text("Record")
        self.fig.canvas.draw_idle()
        formats = [lbl for lbl, on in zip(["CSV", "WAV", "NPZ"], self.chk.get_status()) if on]
        folder = os.path.join(self.session_dir(),
                              f"rec_{self.rec_wall.strftime('%H%M%S')}_{self.rec_label}")
        self.say(f"Saving {os.path.basename(folder)}...")
        th = threading.Thread(target=self.write_recording,
                              args=(folder, results, formats, self.rec_label, self.rec_wall))
        th.start()
        self.save_threads.append(th)

    def write_recording(self, folder, results, formats, label, wall):
        try:
            os.makedirs(folder, exist_ok=True)
            meta = {"label": label, "started": wall.isoformat(timespec="seconds"),
                    "formats": formats, "boards": {}}
            npz = {}
            for bid, res in results.items():
                r, cfg = self.boards[bid], BOARDS[bid]
                x = res["data"]
                t0 = r.t_offset + res["start_idx"] / r.rate
                t = t0 + np.arange(len(x)) / r.rate
                if "CSV" in formats:
                    data, names_, n_int = with_vibration(bid, x)
                    save_csv(os.path.join(folder, f"{cfg['name']}.csv"), t, data, names_, n_int)
                if "WAV" in formats and cfg["name"] == "mic":
                    for c, ch in enumerate(cfg["channels"]):
                        save_wav(os.path.join(folder, f"{ch}.wav"), x[:, c], r.rate)
                if "NPZ" in formats:
                    npz[cfg["name"]] = x
                    npz[f"{cfg['name']}_t0"] = t0
                    npz[f"{cfg['name']}_rate"] = r.rate
                mr = r.measured_rate()
                meta["boards"][cfg["name"]] = {
                    "port": r.port, "board_id": bid, "rate_hz": r.rate,
                    "measured_rate_hz": round(mr, 1) if mr else None,
                    "channels": cfg["channels"], "samples": int(len(x)),
                    "duration_s": round(len(x) / r.rate, 3), "start_time_s": round(t0, 6),
                    "seq_gaps": res["seq_gaps"], "time_gaps": res["time_gaps"],
                }
            if npz:
                np.savez(os.path.join(folder, "data.npz"), **npz)
            with open(os.path.join(folder, "meta.json"), "w") as fh:
                json.dump(meta, fh, indent=2)
            self.say(f"Saved {os.path.basename(folder)}")
        except Exception as e:
            self.say(f"Save failed: {e}")

    # ---------- live update ----------
    def on_draw(self, _event):
        """After a full redraw, keep a copy of the still parts (axes, buttons)
        so each frame only has to repaint the moving lines on top."""
        c = self.fig.canvas
        self.bg = c.copy_from_bbox(self.fig.bbox)
        for a in self.anim_artists:
            self.fig.draw_artist(a)

    def update(self, _=None):
        v = self.views()
        t_end = None
        if v:
            t_end = max(t[-1] for t, _ in v.values())
            rel = {bid: (t - t_end, x) for bid, (t, x) in v.items()}  # time as "seconds ago"
            ranges = plot_rows(self.axes, rel, LIVE_MAX_PTS, lines=self.lines)
            if self.update_ylims(ranges):
                self.bg = None
        self.update_status(t_end)
        c = self.fig.canvas
        if self.bg is None:
            c.draw_idle()  # full redraw, on_draw grabs a new background
            return
        c.restore_region(self.bg)
        for a in self.anim_artists:
            self.fig.draw_artist(a)
        c.blit(self.fig.bbox)
        c.flush_events()

    def update_status(self, t_end):
        parts = []
        for bid, cfg in BOARDS.items():
            r = self.boards.get(bid)
            if r is None:
                parts.append(f"{cfg['name']}: not connected")
                continue
            if r.error:
                parts.append(r.error)
                continue
            mr = r.measured_rate()
            rate = f"{mr:.0f} Hz" if mr else "..."
            if mr and abs(mr - r.rate) > 0.02 * r.rate:
                rate += f" (SLOW, expected {r.rate})"
            parts.append(f"{cfg['name']} {r.port} {rate}, gaps {r.seq_gaps}/{r.time_gaps}")
        head = f"REC {time.perf_counter() - self.rec_t0:.1f} s  |  " if self.recording else "LIVE  |  "
        if t_end is not None:
            head += f"t = {t_end:.1f} s  |  "
        self.status.set_text(head + "   ".join(parts))
        if self.pending_msg is not None:
            self.msg.set_text(self.pending_msg)
            self.pending_msg = None

    def close(self):
        if self.recording:
            self.stop_record()
        for th in self.save_threads:
            th.join()
        for r in self.boards.values():
            r.stop_flag = True
        for r in self.boards.values():
            r.join(timeout=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ports", nargs="*", help="serial ports, e.g. COM3 COM6 (default: find them)")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--label", default="test")
    ap.add_argument("--out", default="recordings")
    args = ap.parse_args()

    found = [p.device for p in list_ports.comports() if p.vid is not None]
    if args.ports:
        ports = args.ports
    elif all(p in found for p in DEFAULT_PORTS):
        ports = DEFAULT_PORTS
    else:
        ports = found
    if not ports:
        raise SystemExit("No USB serial ports found. Are the ESP32s plugged in?")
    print("Checking ports:", ", ".join(ports))
    boards = open_boards(ports, args.baud)

    viewer = Viewer(boards, args.label, args.out)
    timer = viewer.fig.canvas.new_timer(interval=50)  # up to 20 frames per second
    timer.add_callback(viewer.update)
    timer.start()
    try:
        plt.show()
    finally:
        viewer.close()  # a recording still running when the window closes gets saved


if __name__ == "__main__":
    main()