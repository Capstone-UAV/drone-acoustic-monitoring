"""
Quick live check of the 4 ADXL335 accelerometers on ESP32 #2 (accel_logger.ino, DEBUG_PLOTTER 0).

One plot per accelerometer, X/Y/Z raw ADC counts (0-4095). Tap or tilt an arm
and its lines should move. Nothing is saved.

Install:  pip install pyserial numpy matplotlib
Run:      python accel_test.py              (finds the board on its own)
          python accel_test.py --port COM5
"""
from __future__ import annotations

import argparse
import threading
import time

import matplotlib.pyplot as plt
import numpy as np
import serial
from matplotlib.animation import FuncAnimation
from serial.tools import list_ports

from packets import OLD_FIRMWARE_MSG, Parser

BOARD_ID = 2
NUM_CH = 12
RATE = 2000  # must match SAMPLE_RATE_HZ in accel_logger.ino
BAUD = 921600


class Reader(threading.Thread):
    def __init__(self, ser: serial.Serial, window_s: float):
        super().__init__(daemon=True)
        self.ser = ser
        self.data = np.zeros((int(window_s * RATE), NUM_CH))
        self.lock = threading.Lock()
        self.packets = 0
        self.error = None
        self.parser = Parser()

    def run(self) -> None:
        try:
            while True:
                for pk in self.parser.feed(self.ser.read(max(4096, self.ser.in_waiting))):
                    if pk.board != BOARD_ID or pk.nch != NUM_CH:
                        continue
                    with self.lock:
                        self.data = np.roll(self.data, -pk.spb, axis=0)
                        self.data[-pk.spb:] = pk.data
                        self.packets += 1
        except serial.SerialException as e:
            self.error = str(e)

    def snapshot(self) -> tuple[np.ndarray, int]:
        with self.lock:
            return self.data.copy(), self.packets


def is_accel_board(ser: serial.Serial, wait_s: float = 3.0) -> bool:
    """True if this port sends accel_logger packets (opening the port resets the ESP32, so wait)."""
    parser = Parser()
    end = time.time() + wait_s
    while time.time() < end:
        if any(pk.board == BOARD_ID and pk.nch == NUM_CH for pk in parser.feed(ser.read(4096))):
            return True
    if parser.old_firmware:
        print(f"  {OLD_FIRMWARE_MSG}")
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
        if is_accel_board(ser):
            print(f"  found accelerometer board on {p}")
            return ser
        ser.close()
        print("  no accelerometer data (wrong board, or DEBUG_PLOTTER is not 0)")
    raise SystemExit("Accelerometer board not found.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", help="serial port, e.g. COM5 (default: find it)")
    ap.add_argument("--window", type=float, default=2.0, help="seconds shown (default 2)")
    args = ap.parse_args()

    reader = Reader(open_board(args.port), args.window)
    reader.start()

    t = np.arange(len(reader.data)) / RATE - args.window
    fig, axes = plt.subplots(4, 1, sharex=True, figsize=(11, 8))
    lines = []
    for a, ax in enumerate(axes):
        for k, (axis, color) in enumerate(zip("XYZ", ("tab:red", "tab:green", "tab:blue"))):
            (ln,) = ax.plot(t, reader.data[:, 3 * a + k], color=color, lw=0.8, label=axis)
            lines.append(ln)
        ax.set_ylabel(f"v{a + 1}")
        ax.legend(loc="upper left", ncol=3, fontsize=8)
        ax.grid(alpha=0.3)
    axes[-1].set_xlabel("time (s)")
    title = fig.suptitle("waiting for data...")
    start = time.time()

    def update(_):
        data, packets = reader.snapshot()
        for c, ln in enumerate(lines):
            ln.set_ydata(data[:, c])
        for a, ax in enumerate(axes):
            seg = data[:, 3 * a:3 * a + 3]
            lo, hi = seg.min(), seg.max()
            pad = max(20.0, (hi - lo) * 0.1)
            ax.set_ylim(lo - pad, hi + pad)
        rate = packets * 64 / max(time.time() - start, 1e-6)
        status = reader.error or f"~{rate:.0f} samples/s per axis (expect {RATE}), bad blocks {reader.parser.corrupt}"
        title.set_text(f"Accelerometers, raw counts   |   {status}")
        return lines

    _anim = FuncAnimation(fig, update, interval=50, cache_frame_data=False)
    plt.tight_layout()
    plt.show()


if __name__ == "__main__":
    main()
