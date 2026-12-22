"""Benchmark target window and its client.

Run as a script, it is a DPI-aware Tk app with Save, Cancel, Submit, Red and Blue buttons, a
text box and a scrollable list. Every state change is printed to stdout as one JSON line with a
perf_counter_ns timestamp (comparable with the agent's clock) and shown in the window title.
It reads commands from stdin: "reset", "quit".

Imported, TestApp starts that process and collects its events (the oracle for verification).
"""
from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from typing import Optional

TITLE = "SCOGO-TEST"


class TestApp:
    def __init__(self):
        self.proc: Optional[subprocess.Popen] = None
        self.events: queue.Queue = queue.Queue()
        self.info: dict = {}

    def start(self, timeout_s: float = 10) -> dict:
        self.proc = subprocess.Popen([sys.executable, __file__], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            ev = self.events.get(timeout=timeout_s)
            if ev.get("ev") == "ready":
                self.info = ev
                return ev
        raise RuntimeError("test app did not start")

    def _read(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            try:
                self.events.put(json.loads(line))
            except json.JSONDecodeError:
                pass

    def send(self, cmd: str) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(cmd + "\n")
        self.proc.stdin.flush()

    def reset(self) -> None:
        self.drain()
        self.send("reset")
        while self.events.get(timeout=5).get("ev") != "reset":
            pass

    def drain(self) -> list[dict]:
        out = []
        while not self.events.empty():
            out.append(self.events.get_nowait())
        return out

    def stop(self) -> None:
        if self.proc:
            try:
                self.send("quit")
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.terminate()


def _main() -> None:
    import ctypes
    import os
    import tkinter as tk

    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    root = tk.Tk()
    root.title(f"{TITLE} | ready")
    root.geometry("560x520+520+180")
    root.attributes("-topmost", True)

    def emit(ev: str, **kw) -> None:
        print(json.dumps({"ev": ev, "t_ns": time.perf_counter_ns(), **kw}), flush=True)
        if ev not in ("ready",):
            root.title(f"{TITLE} | {ev} {kw.get('target', kw.get('value', kw.get('top', '')))}")

    row1 = tk.Frame(root)
    row1.pack(pady=(16, 6))
    for name in ("Save", "Cancel", "Submit"):
        tk.Button(row1, text=name, width=10, height=2, font=("Segoe UI", 11),
                  command=lambda n=name: emit("click", target=n)).pack(side="left", padx=10)
    row2 = tk.Frame(root)
    row2.pack(pady=6)
    for name, colour in (("Red", "#d62828"), ("Blue", "#1d4ed8")):
        tk.Button(row2, text=name, width=10, height=2, font=("Segoe UI", 11, "bold"), fg="white",
                  bg=colour, activebackground=colour, activeforeground="white",
                  command=lambda n=name: emit("click", target=n)).pack(side="left", padx=10)

    form = tk.Frame(root)
    form.pack(pady=8)
    tk.Label(form, text="Name", font=("Segoe UI", 11)).pack(side="left", padx=6)
    var = tk.StringVar()
    entry = tk.Entry(form, textvariable=var, width=30, font=("Segoe UI", 11))
    entry.pack(side="left")
    var.trace_add("write", lambda *_: emit("text", value=var.get()))

    lf = tk.Frame(root)
    lf.pack(pady=8, fill="both", expand=True, padx=40)
    sb = tk.Scrollbar(lf)
    sb.pack(side="right", fill="y")
    lb = tk.Listbox(lf, height=8, font=("Segoe UI", 11), yscrollcommand=sb.set)
    for i in range(1, 61):
        lb.insert("end", f"Item {i:02d}")
    lb.pack(side="left", fill="both", expand=True)
    sb.config(command=lb.yview)
    last = {"top": 0.0}

    def poll_scroll() -> None:
        top = round(lb.yview()[0], 4)
        if top != last["top"]:
            last["top"] = top
            emit("scroll", top=top)
        root.after(30, poll_scroll)

    def handle(cmd: str) -> None:
        if cmd == "reset":
            var.set("")
            lb.yview_moveto(0)
            last["top"] = 0.0
            root.title(f"{TITLE} | ready")
            emit("reset")
        elif cmd == "quit":
            root.destroy()

    def stdin_reader() -> None:
        for line in sys.stdin:
            root.after(0, handle, line.strip())

    def ready() -> None:
        root.update_idletasks()
        # Tk exposes the entry to UI Automation only as an unnamed pane, so report its screen centre
        # here for test setup (focusing it before the typing case).
        entry_center = [entry.winfo_rootx() + entry.winfo_width() // 2, entry.winfo_rooty() + entry.winfo_height() // 2]
        print(json.dumps({"ev": "ready", "t_ns": time.perf_counter_ns(), "hwnd": int(root.wm_frame(), 16),
                          "pid": os.getpid(), "entry_center": entry_center}), flush=True)

    threading.Thread(target=stdin_reader, daemon=True).start()
    root.after(300, ready)
    root.after(300, poll_scroll)
    root.after(15 * 60 * 1000, root.destroy)  # never outlive a session by more than 15 minutes
    root.mainloop()


if __name__ == "__main__":
    _main()
