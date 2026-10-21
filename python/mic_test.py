"""
Quick live check of the 4 MAX4466 mics on ESP32 #1 (mic_logger.ino, DEBUG_PLOTTER 0).

One plot per mic (one mic per arm), raw ADC counts (0-4095). Clap, talk or tap
near an arm and its line should move. Each plot label shows the peak-to-peak
level: a few counts when quiet, hundreds when loud. Nothing is saved.

Install:  pip install pyserial numpy matplotlib
Run:      python mic_test.py              (finds the board on its own)
          python mic_test.py --port COM7
"""
from __future__ import annotations

import argparse
import struct
import threading
import time

import matplotlib.pyplot as plt
import numpy as np
import serial
from matplotlib.animation import FuncAnimation
from serial.tools import list_ports

MAGIC = b"\xA5\x5A"
HDR = struct.Struct("<2sBBHII")  # magic, boardId, numCh, samplesPerBlock, seq, tStartUs
BOARD_ID = 1
NUM_CH = 4
RATE = 5000  # must match SAMPLE_RATE_HZ in mic_logger.ino
BAUD = 921600
MAX_DRAW_PTS = 4000  # per line, keeps the window responsive


class Reader(threading.Thread):
    def __init__(self, ser: serial.Serial, window_s: float):
        super().__init__(daemon=True)
        self.ser = ser
        self.data = np.zeros((int(window_s * RATE), NUM_CH))
        self.lock = threading.Lock()
        self.packets = 0
        self.error = None

    def run(self) -> None:
        buf = bytearray()
        try:
            while True:
                buf += self.ser.read(4096)
                while True:
                    i = buf.find(MAGIC)
                    if i < 0:
                        del buf[:-1]
                        break
                    del buf[:i]
                    if len(buf) < HDR.size:
                        break
                    _, board, nch, spb, _, _ = HDR.unpack_from(buf)
                    if board != BOARD_ID or nch != NUM_CH or not 1 <= spb <= 1024:
                        del buf[:2]  # boot text or a false match
                        continue
                    size = HDR.size + spb * nch * 2
                    if len(buf) < size:
                        break
                    block = np.frombuffer(bytes(buf[HDR.size:size]), dtype="<u2").reshape(spb, nch)
                    del buf[:size]
                    with self.lock:
                        self.data = np.roll(self.data, -spb, axis=0)
                        self.data[-spb:] = block
                        self.packets += 1
        except serial.SerialException as e:
            self.error = str(e)

    def snapshot(self) -> tuple[np.ndarray, int]:
        with self.lock:
            return self.data.copy(), self.packets


def is_mic_board(ser: serial.Serial, wait_s: float = 3.0) -> bool:
    """True if this port sends mic_logger packets (opening the port resets the ESP32, so wait)."""
    buf = bytearray()
    end = time.time() + wait_s
    while time.time() < end:
        buf += ser.read(4096)
        i = buf.find(MAGIC)
        while 0 <= i <= len(buf) - HDR.size:
            _, board, nch, _, _, _ = HDR.unpack_from(buf, i)
            if board == BOARD_ID and nch == NUM_CH:
                return True
            i = buf.find(MAGIC, i + 2)
    return False


def open_board(port: str | None) -> serial.Serial:
    ports = [port] if port else [p.device for p in list_ports.comports() if p.vid is not None]
    if not ports:
        raise SystemExit("No USB serial ports found. Is the ESP32 plugged in?")
    for p in ports:
        print(f"Checking {p} ...")
        try:
            ser = serial.Serial(p, BAUD, timeout=0.1)
        except serial.SerialException as e:
            print(f"  can't open ({e}). Close the Arduino Serial Monitor/Plotter.")
            continue
        if is_mic_board(ser):
            print(f"  found mic board on {p}")
            return ser
        ser.close()
        print("  no mic data (wrong board, or DEBUG_PLOTTER is not 0)")
    raise SystemExit("Mic board not found.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", help="serial port, e.g. COM7 (default: find it)")
    ap.add_argument("--window", type=float, default=1.0, help="seconds shown (default 1)")
    args = ap.parse_args()

    reader = Reader(open_board(args.port), args.window)
    reader.start()

    step = max(1, len(reader.data) // MAX_DRAW_PTS)
    t = (np.arange(len(reader.data)) / RATE - args.window)[::step]
    fig, axes = plt.subplots(NUM_CH, 1, sharex=True, figsize=(11, 8))
    lines = []
    for m, ax in enumerate(axes):
        (ln,) = ax.plot(t, reader.data[::step, m], color="tab:blue", lw=0.8)
        lines.append(ln)
        ax.set_ylabel(f"M{m + 1}")
        ax.grid(alpha=0.3)
    labels = [ax.text(0.01, 0.95, "", transform=ax.transAxes, va="top", fontsize=9) for ax in axes]
    axes[-1].set_xlabel("time (s)")
    title = fig.suptitle("waiting for data...")
    start = time.time()

    def update(_):
        data, packets = reader.snapshot()
        for m, (ax, ln, lab) in enumerate(zip(axes, lines, labels)):
            y = data[:, m]
            ln.set_ydata(y[::step])
            lo, hi = y.min(), y.max()
            pad = max(20.0, (hi - lo) * 0.1)
            ax.set_ylim(lo - pad, hi + pad)
            lab.set_text(f"peak-to-peak {hi - lo:.0f}   avg {y.mean():.0f}")
        rate = packets * 64 / max(time.time() - start, 1e-6)
        status = reader.error or f"~{rate:.0f} samples/s per mic (expect {RATE})"
        title.set_text(f"Mics, raw counts   |   {status}")
        return lines + labels

    _anim = FuncAnimation(fig, update, interval=50, cache_frame_data=False)
    plt.tight_layout()
    plt.show()


if __name__ == "__main__":
    main()
