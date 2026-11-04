"""
Window for plan_runner.py: same plan and options, with the log, live battery,
current run, START/APPROVE buttons, a Stop button, and a full red SWITCH
BATTERY screen that waits for Approve.

Run:  python plan_runner_gui.py --auto-setup 2
"""
from __future__ import annotations

import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont

import plan_runner as runner

BG = "#11151c"
CARD = "#1b222d"
TEXT = "#e6ebf2"
MUTED = "#8b97a8"
GREEN = "#2fbf71"
AMBER = "#f0a92e"
RED = "#d92b2b"
BLUE = "#3b82f6"
WARN_MARGIN_PCT = 10


class QueueWriter:
    def __init__(self, events: queue.Queue):
        self.events = events

    def write(self, text: str) -> None:
        if text:
            self.events.put(("log", text))

    def flush(self) -> None:
        pass


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.answer: queue.Queue = queue.Queue()
        self.swap_answer: queue.Queue = queue.Queue()
        self.prompting = False
        self.swapping = False
        self.closing = False
        self.run_started = None
        self.run_duration = 0
        self.done_runs = []
        self.worker = threading.Thread(target=self.work, daemon=True)

        root.title("UAV Data Collection")
        root.geometry("1040x720")
        root.minsize(860, 600)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.big = tkfont.Font(family="Segoe UI", size=44, weight="bold")
        self.title_font = tkfont.Font(family="Segoe UI", size=19, weight="bold")
        self.label = tkfont.Font(family="Segoe UI", size=10)
        self.value = tkfont.Font(family="Segoe UI", size=17, weight="bold")
        self.button = tkfont.Font(family="Segoe UI", size=12, weight="bold")
        self.build()

        runner.ask = self.ask
        runner.notify = lambda kind, **data: self.events.put((kind, data))
        runner.swap_battery = self.swap
        sys.stdout = QueueWriter(self.events)
        self.worker.start()
        self.tick()

    def build(self) -> None:
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=20, pady=(16, 10))
        tk.Label(header, text="UAV Data Collection", bg=BG, fg=TEXT, font=self.title_font).pack(side="left")
        self.status = tk.Label(header, text="Starting...", bg=BG, fg=MUTED, font=self.label)
        self.status.pack(side="right")

        cards = tk.Frame(self.root, bg=BG)
        cards.pack(fill="x", padx=20)
        cards.columnconfigure((0, 1, 2), weight=1, uniform="card")

        battery = self.card(cards, 0, "BATTERY")
        self.battery_pct = tk.Label(battery, text="--%", bg=CARD, fg=TEXT, font=self.big)
        self.battery_pct.pack(anchor="w")
        self.battery_bar = tk.Canvas(battery, height=12, bg="#2a3340", highlightthickness=0)
        self.battery_bar.pack(fill="x", pady=(2, 6))
        self.battery_info = tk.Label(battery, text="Waiting for reading", bg=CARD, fg=MUTED, font=self.label)
        self.battery_info.pack(anchor="w")

        current = self.card(cards, 1, "CURRENT RUN")
        self.run_id = tk.Label(current, text="--", bg=CARD, fg=TEXT, font=self.value)
        self.run_id.pack(anchor="w", pady=(10, 2))
        self.run_detail = tk.Label(current, text="Not running", bg=CARD, fg=MUTED, font=self.label)
        self.run_detail.pack(anchor="w")
        self.run_time = tk.Label(current, text="", bg=CARD, fg=TEXT, font=self.label)
        self.run_time.pack(anchor="w", pady=(4, 6))
        self.run_bar = tk.Canvas(current, height=12, bg="#2a3340", highlightthickness=0)
        self.run_bar.pack(fill="x")

        plan = self.card(cards, 2, "PLAN PROGRESS")
        self.plan_count = tk.Label(plan, text="--", bg=CARD, fg=TEXT, font=self.big)
        self.plan_count.pack(anchor="w")
        self.plan_bar = tk.Canvas(plan, height=12, bg="#2a3340", highlightthickness=0)
        self.plan_bar.pack(fill="x", pady=(2, 6))
        tk.Label(plan, text="Runs finished", bg=CARD, fg=MUTED, font=self.label).pack(anchor="w")

        controls = tk.Frame(self.root, bg=BG)
        controls.pack(side="bottom", fill="x", padx=20, pady=(10, 16))
        self.prompt = tk.Label(controls, text="", bg=BG, fg=TEXT, font=self.label, anchor="w", justify="left")
        self.prompt.pack(side="left", fill="x", expand=True)
        self.stop_button = self.make_button(controls, "STOP MOTORS", RED, self.stop)
        self.stop_button.pack(side="right", padx=(8, 0))
        self.buttons = tk.Frame(controls, bg=BG)
        self.buttons.pack(side="right")

        log_frame = tk.Frame(self.root, bg=CARD)
        log_frame.pack(fill="both", expand=True, padx=20, pady=(12, 0))
        scroll = tk.Scrollbar(log_frame)
        scroll.pack(side="right", fill="y")
        self.log = tk.Text(log_frame, bg=CARD, fg=TEXT, font=("Consolas", 10), bd=0, padx=12, pady=10,
                           state="disabled", wrap="word", yscrollcommand=scroll.set)
        self.log.pack(fill="both", expand=True)
        scroll.config(command=self.log.yview)

        self.overlay = tk.Frame(self.root, bg=RED)
        inner = tk.Frame(self.overlay, bg=RED)
        inner.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(inner, text="SWITCH BATTERY", bg=RED, fg="white",
                 font=tkfont.Font(family="Segoe UI", size=54, weight="bold")).pack()
        self.overlay_reason = tk.Label(inner, text="", bg=RED, fg="white", wraplength=760,
                                       font=tkfont.Font(family="Segoe UI", size=15))
        self.overlay_reason.pack(pady=(8, 24))
        tk.Label(inner, text="1.  Unplug the battery\n2.  Plug in a new battery\n3.  Click Approve",
                 bg=RED, fg="white", justify="left", font=tkfont.Font(family="Segoe UI", size=20)).pack(pady=(0, 30))
        self.make_button(inner, "APPROVE: NEW BATTERY IS IN", "white", self.approve_swap, fg=RED).pack()

    def card(self, parent: tk.Frame, column: int, title: str) -> tk.Frame:
        frame = tk.Frame(parent, bg=CARD, padx=16, pady=12)
        frame.grid(row=0, column=column, sticky="nsew", padx=(0 if column == 0 else 6, 0 if column == 2 else 6))
        tk.Label(frame, text=title, bg=CARD, fg=MUTED, font=self.label).pack(anchor="w")
        return frame

    def make_button(self, parent, text, color, command, fg="white") -> tk.Button:
        return tk.Button(parent, text=text, command=command, bg=color, fg=fg, activebackground=color,
                         activeforeground=fg, font=self.button, bd=0, padx=18, pady=9, cursor="hand2")

    def work(self) -> None:
        try:
            runner.main()
            self.events.put(("finished", "Finished"))
        except SystemExit as exc:
            self.events.put(("finished", str(exc) if exc.code else "Finished"))
        except Exception as exc:
            self.events.put(("finished", f"Stopped by an error: {exc}"))

    def ask(self, text: str) -> str:
        self.events.put(("prompt", text))
        return self.answer.get()

    def swap(self, reason: str) -> bool:
        self.events.put(("swap", reason))
        return self.swap_answer.get()

    def tick(self) -> None:
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            getattr(self, f"on_{kind}")(data)
        if self.run_started is not None:
            elapsed = min(time.monotonic() - self.run_started, self.run_duration)
            left = int(self.run_duration - elapsed)
            self.run_time.config(text=f"{left // 60}:{left % 60:02d} left")
            self.fill(self.run_bar, elapsed / self.run_duration, BLUE)
        if self.closing and not self.worker.is_alive():
            self.root.destroy()
            return
        self.root.after(100, self.tick)

    def fill(self, bar: tk.Canvas, fraction: float, color: str) -> None:
        bar.delete("all")
        bar.create_rectangle(0, 0, bar.winfo_width() * max(0.0, min(fraction, 1.0)), 12, fill=color, width=0)

    def on_log(self, text: str) -> None:
        self.log.config(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.config(state="disabled")

    def on_battery(self, data: dict) -> None:
        pct = data["pct"]
        limit = runner.MIN_BATTERY_PCT
        color = RED if pct <= limit else AMBER if pct < limit + WARN_MARGIN_PCT else GREEN
        self.battery_pct.config(text=f"{pct}%", fg=color)
        self.battery_info.config(text=f"{data['volts']:.2f} V   |   stops at {limit}%")
        self.fill(self.battery_bar, pct / 100, color)

    def on_run(self, data: dict) -> None:
        self.run_id.config(text=f"{data['file_id']}  ({data['run_id']})")
        self.run_detail.config(text=f"Arm {data['motor']}   |   {data['hardware']}   |   {data['percent']}% throttle")
        self.run_started, self.run_duration = time.monotonic(), data["duration"]
        self.status.config(text="Running", fg=GREEN)
        self.show_count(data)

    def on_saved(self, data: dict) -> None:
        self.run_started = None
        self.run_time.config(text="Saved")
        self.fill(self.run_bar, 1, GREEN)
        self.status.config(text="Between runs", fg=MUTED)
        self.show_count(data)

    def show_count(self, data: dict) -> None:
        self.plan_count.config(text=f"{data['done']}/{data['total']}")
        self.fill(self.plan_bar, data["done"] / data["total"], GREEN)

    def on_prompt(self, text: str) -> None:
        self.prompting = True
        self.status.config(text="Waiting for you", fg=AMBER)
        if "START" in text:
            self.prompt.config(text="Stand secured, area clear, cutoff in reach?")
            options = [("START", "START", GREEN), ("Cancel", "no", "#475569")]
            if self.done_runs:
                self.make_button(self.buttons, "Redo runs...", BLUE, self.pick_redo).pack(side="left", padx=4)
        else:
            self.prompt.config(text="Install this mount's hardware, then approve.")
            options = [("APPROVE", "APPROVE", GREEN), ("Skip", "S", "#475569"), ("Quit", "Q", "#475569")]
        for label, value, color in options:
            self.make_button(self.buttons, label, color, lambda v=value: self.reply(v)).pack(side="left", padx=4)

    def on_done_runs(self, data: dict) -> None:
        self.done_runs = data["items"]

    def pick_redo(self) -> None:
        dialog = tk.Toplevel(self.root, bg=BG, padx=18, pady=14)
        dialog.title("Redo runs")
        dialog.transient(self.root)
        dialog.grab_set()
        tk.Label(dialog, text="Tick the runs to record again.", bg=BG, fg=TEXT, font=self.button).pack(anchor="w")
        tk.Label(dialog, text="The old recording is deleted only after its new run saves.",
                 bg=BG, fg=MUTED, font=self.label).pack(anchor="w", pady=(0, 8))
        holder = tk.Frame(dialog, bg=CARD)
        holder.pack(fill="both", expand=True)
        canvas = tk.Canvas(holder, bg=CARD, highlightthickness=0, width=400, height=320)
        scroll = tk.Scrollbar(holder, command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        rows = tk.Frame(canvas, bg=CARD)
        canvas.create_window((0, 0), window=rows, anchor="nw")
        rows.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        checks = {}
        for file_id, run_id, hardware in self.done_runs:
            checks[file_id] = tk.BooleanVar(value=file_id in runner.REDO_IDS)
            tk.Checkbutton(rows, text=f"{file_id}   {run_id}   {hardware}", variable=checks[file_id], bg=CARD, fg=TEXT,
                           selectcolor=BG, activebackground=CARD, activeforeground=TEXT, font=self.label,
                           anchor="w").pack(fill="x", padx=8, pady=1)

        def save() -> None:
            runner.REDO_IDS.clear()
            runner.REDO_IDS.update(k for k, v in checks.items() if v.get())
            chosen = ", ".join(sorted(runner.REDO_IDS))
            self.prompt.config(text=f"Will redo: {chosen}" if chosen else "Stand secured, area clear, cutoff in reach?")
            dialog.destroy()

        self.make_button(dialog, "Done", GREEN, save).pack(anchor="e", pady=(10, 0))

    def reply(self, value: str) -> None:
        self.prompting = False
        self.prompt.config(text="")
        for child in self.buttons.winfo_children():
            child.destroy()
        self.answer.put(value)

    def on_swap(self, reason: str) -> None:
        self.swapping = True
        self.run_started = None
        self.status.config(text="Switch battery", fg=RED)
        self.overlay_reason.config(text=reason)
        self.overlay.place(x=0, y=0, relwidth=1, relheight=1)
        self.overlay.lift()

    def approve_swap(self) -> None:
        self.swapping = False
        self.overlay.place_forget()
        self.swap_answer.put(True)

    def on_finished(self, text: str) -> None:
        self.run_started = None
        self.status.config(text=text, fg=MUTED)
        self.on_log(f"\n{text}\n")
        self.stop_button.config(state="disabled")

    def stop(self) -> None:
        self.status.config(text="Stopping motors...", fg=RED)
        runner.STOP.set()
        if self.prompting:
            self.reply("Q")
        if self.swapping:
            self.swapping = False
            self.overlay.place_forget()
            self.swap_answer.put(False)

    def on_close(self) -> None:
        self.closing = True
        self.stop()


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
