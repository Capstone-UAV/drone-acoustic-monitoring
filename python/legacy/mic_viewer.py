"""
Live viewer for mic_logger.ino (ESP32 #1, 4x MAX4466).

LEGACY: only reads the old packet format (magic A5 5A, no CRC). The current
sketches send A5 5B + CRC, so use drone_viewer.py or mic_test.py instead.

Install:  pip install pyserial numpy matplotlib
Run:      python mic_viewer.py --label bench_test

Controls at the bottom of the window:
  Window (s)   how much time is shown, type a number and press Enter
  Y min/Y max  vertical axis range in ADC counts (0 to 4095), press Enter
  Save image   saves a PNG of what is currently shown
  Export CSV   saves the samples currently shown as CSV

Nothing is saved automatically. Files from the buttons go into
./recordings/<date_time>_<label>/, created on the first save.
"""
import argparse
import os
import struct
import threading
from datetime import datetime

import numpy as np
import serial
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation
from matplotlib.figure import Figure
from matplotlib.widgets import Button, TextBox

MAGIC = b"\xA5\x5A"
HDR = struct.Struct("<2sBBHII")  # magic, boardId, numCh, samplesPerBlock, seq, tStartUs
SAMPLE_RATE = 5000               # must match SAMPLE_RATE_HZ in the .ino
MIC_NAMES = ["mic1_under_angled", "mic2_under_up", "mic3_side_inward", "mic4_above_down"]
DEFAULT_WINDOW_S = 1.0
MAX_WINDOW_S = 60.0
LIVE_MAX_PTS = 4000              # points drawn per line live (keeps it responsive)
IMAGE_MAX_PTS = 20000            # points drawn per line in saved images


def ch_name(i):
    return MIC_NAMES[i] if i < len(MIC_NAMES) else f"ch{i + 1}"


class Reader(threading.Thread):
    """Reads and parses packets in the background so no data is lost while plotting."""

    def __init__(self, port, baud):
        super().__init__(daemon=True)
        self.ser = serial.Serial(port, baud, timeout=0.1)
        self.lock = threading.Lock()
        self.chunks = []
        self.n_samples = 0   # total samples since start (for the time axis)
        self.kept = 0        # samples currently held in memory
        self.num_ch = None
        self.board_id = None
        self.block_us = None
        self.last_seq = None
        self.last_t = None
        self.seq_gaps = 0    # packets lost or corrupted on the USB link
        self.time_gaps = 0   # ESP32 fell behind and skipped time
        self.stop_flag = False

    def run(self):
        buf = bytearray()
        while not self.stop_flag:
            buf += self.ser.read(4096)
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
        self.ser.close()

    def _add(self, board, nch, spb, seq, t, data):
        with self.lock:
            if self.num_ch is None:
                self.num_ch, self.board_id = nch, board
                self.block_us = spb * 1e6 / SAMPLE_RATE
            elif nch != self.num_ch:
                return
            if self.last_seq is not None:
                if seq != (self.last_seq + 1) & 0xFFFFFFFF:
                    self.seq_gaps += 1
                dt = (t - self.last_t) & 0xFFFFFFFF
                if abs(dt - self.block_us) > 2:
                    self.time_gaps += 1
            self.last_seq, self.last_t = seq, t
            self.chunks.append(data)
            self.n_samples += spb
            self.kept += spb
            while self.kept - len(self.chunks[0]) >= MAX_WINDOW_S * SAMPLE_RATE:
                self.kept -= len(self.chunks.pop(0))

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


def save_waveform_png(start_idx, data, path, title, ylim=(0, 4095)):
    nch = data.shape[1]
    fig = Figure(figsize=(13, 2.2 * nch))
    axes = fig.subplots(nch, 1, sharex=True, squeeze=False)[:, 0]
    t = (start_idx + np.arange(len(data))) / SAMPLE_RATE
    for i in range(nch):
        tt, yy = envelope(t, data[:, i], IMAGE_MAX_PTS)
        axes[i].plot(tt, yy, lw=0.5)
        axes[i].set_ylim(*ylim)
        axes[i].set_ylabel(ch_name(i), fontsize=8)
    axes[-1].set_xlabel("Time since start (s)")
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(path, dpi=130)


def save_window_csv(start_idx, data, path):
    t = (start_idx + np.arange(len(data))) / SAMPLE_RATE
    out = np.column_stack([t, data])
    header = "time_s," + ",".join(ch_name(i) for i in range(data.shape[1]))
    fmt = ["%.6f"] + ["%d"] * data.shape[1]
    np.savetxt(path, out, delimiter=",", header=header, comments="", fmt=fmt)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM6")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--label", default="test")
    ap.add_argument("--out", default="recordings")
    args = ap.parse_args()

    folder = os.path.join(args.out, f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{args.label}")

    reader = Reader(args.port, args.baud)
    reader.start()
    state = {"window_s": DEFAULT_WINDOW_S, "ymin": 0.0, "ymax": 4095.0}

    fig, axes = plt.subplots(4, 1, figsize=(13, 9), sharex=True)
    fig.subplots_adjust(left=0.08, right=0.98, top=0.93, bottom=0.14, hspace=0.15)
    lines = []
    for i in range(4):
        (ln,) = axes[i].plot([], [], lw=0.6)
        axes[i].set_ylim(0, 4095)
        axes[i].set_ylabel(ch_name(i), fontsize=8)
        lines.append(ln)
    axes[-1].set_xlabel("Time since start (s)")
    status = fig.suptitle("Waiting for data...")
    msg = fig.text(0.76, 0.035, "", fontsize=9)

    # Controls
    tb = TextBox(fig.add_axes([0.11, 0.02, 0.06, 0.045]), "Window (s) ",
                 initial=str(DEFAULT_WINDOW_S))
    tb_ymin = TextBox(fig.add_axes([0.24, 0.02, 0.06, 0.045]), "Y min ", initial="0")
    tb_ymax = TextBox(fig.add_axes([0.37, 0.02, 0.06, 0.045]), "Y max ", initial="4095")
    btn_img = Button(fig.add_axes([0.47, 0.02, 0.12, 0.045]), "Save image")
    btn_csv = Button(fig.add_axes([0.61, 0.02, 0.12, 0.045]), "Export CSV")

    def set_window(text):
        try:
            v = float(text)
            state["window_s"] = min(max(v, 0.005), MAX_WINDOW_S)
            msg.set_text(f"Window set to {state['window_s']} s")
        except ValueError:
            msg.set_text("Window must be a number (seconds)")

    def set_y(key, text):
        try:
            v = float(text)
        except ValueError:
            msg.set_text("Y limits must be numbers")
            return
        new = dict(state, **{key: v})
        if new["ymin"] >= new["ymax"]:
            msg.set_text("Y min must be below Y max")
            return
        state[key] = v
        for ax in axes:
            ax.set_ylim(state["ymin"], state["ymax"])
        msg.set_text(f"Y range {state['ymin']:g} to {state['ymax']:g}")

    def current_view():
        return reader.latest(int(state["window_s"] * SAMPLE_RATE))

    def on_save_image(_):
        res = current_view()
        if res is None:
            msg.set_text("No data yet")
            return
        os.makedirs(folder, exist_ok=True)
        stamp = datetime.now().strftime("%H%M%S")
        path = os.path.join(folder, f"snapshot_{stamp}.png")
        start, data = res
        save_waveform_png(start, data, path,
                          f"{args.label}  |  {start / SAMPLE_RATE:.2f} to "
                          f"{(start + len(data)) / SAMPLE_RATE:.2f} s",
                          ylim=(state["ymin"], state["ymax"]))
        msg.set_text(f"Saved {os.path.basename(path)}")

    def on_export_csv(_):
        res = current_view()
        if res is None:
            msg.set_text("No data yet")
            return
        os.makedirs(folder, exist_ok=True)
        stamp = datetime.now().strftime("%H%M%S")
        path = os.path.join(folder, f"window_{stamp}.csv")
        save_window_csv(*res, path)
        msg.set_text(f"Saved {os.path.basename(path)}")

    tb.on_submit(set_window)
    tb_ymin.on_submit(lambda text: set_y("ymin", text))
    tb_ymax.on_submit(lambda text: set_y("ymax", text))
    btn_img.on_clicked(on_save_image)
    btn_csv.on_clicked(on_export_csv)

    def update(_):
        res = current_view()
        if res is not None:
            start, x = res
            t = (start + np.arange(len(x))) / SAMPLE_RATE
            for i in range(min(4, x.shape[1])):
                lines[i].set_data(*envelope(t, x[:, i], LIVE_MAX_PTS))
            end = start / SAMPLE_RATE + state["window_s"]
            axes[0].set_xlim(end - state["window_s"], end)
            status.set_text(f"LIVE {args.label}  |  {reader.n_samples / SAMPLE_RATE:.1f} s  |  "
                            f"seq gaps {reader.seq_gaps}, time gaps {reader.time_gaps}")

    ani = FuncAnimation(fig, update, interval=100, cache_frame_data=False)
    try:
        plt.show()
    finally:
        reader.stop_flag = True
        reader.join(timeout=1)


if __name__ == "__main__":
    main()