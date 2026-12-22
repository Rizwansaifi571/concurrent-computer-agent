"""Benchmark target window and its client.

Run as a script, it is a Qt (PySide6, benchmark-only dependency) app with Save, Cancel, Submit,
Red and Blue buttons, a "Name" text box and a scrollable "Items" list. Qt exposes these to UI
Automation with their names (Tk did not: CHALLENGES.md #10). Widgets sit at fixed positions so
tests can move them. Every state change is printed to stdout as one JSON line with a
perf_counter_ns timestamp (comparable with the agent's clock) and shown in the window title.

stdin commands:
  reset                      clear text, scroll to top, default layout, all buttons enabled
  quit
  move <Button> <delay_ms>   after the delay, move that button to the free strip
  layout <0|1>               0 = default, 1 = rows swapped and reversed
  disable <Button> / enable <Button>
  show Delete                a destructive button, hidden until shown (Milestone 3 cases)
  inject <text>              show untrusted on-screen text (prompt-injection case)
  scroll_to <fraction>       scroll the list so the top item is at that fraction

It has no time limit: it quits on 'quit' or when its parent's pipe closes (parent exited
or was killed), so it lasts exactly as long as the benchmark run.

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
BUTTONS = ("Save", "Cancel", "Submit", "Red", "Blue")
# (x, y, w, h) in window client coordinates, per layout
LAYOUTS = {
    0: {"Save": (60, 20, 120, 50), "Cancel": (220, 20, 120, 50), "Submit": (380, 20, 120, 50),
        "Red": (140, 90, 120, 50), "Blue": (300, 90, 120, 50)},
    1: {"Blue": (140, 20, 120, 50), "Red": (300, 20, 120, 50),
        "Submit": (60, 90, 120, 50), "Cancel": (220, 90, 120, 50), "Save": (380, 90, 120, 50)},
}
COLOURS = {"Red": "#d62828", "Blue": "#1d4ed8"}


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
    import os

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QListWidget, QPushButton, QWidget

    app = QApplication(sys.argv)
    win = QWidget()
    win.setWindowTitle(f"{TITLE} | ready")
    win.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    win.setFixedSize(560, 520)
    win.move(520, 180)
    state = {"layout": 0}

    def emit(ev: str, **kw) -> None:
        print(json.dumps({"ev": ev, "t_ns": time.perf_counter_ns(), **kw}), flush=True)
        if ev != "ready":
            win.setWindowTitle(f"{TITLE} | {ev} {kw.get('target', kw.get('value', kw.get('top', '')))}")

    def screen_rect(w) -> list[int]:
        r = w.rect()
        tl = w.mapToGlobal(r.topLeft())
        dpr = w.devicePixelRatioF()
        return [round(tl.x() * dpr), round(tl.y() * dpr), round((tl.x() + r.width()) * dpr),
                round((tl.y() + r.height()) * dpr)]

    buttons = {}
    for name in BUTTONS:
        b = QPushButton(name, win)
        b.setAccessibleName(name)
        if name in COLOURS:
            b.setStyleSheet(f"background:{COLOURS[name]}; color:white; font-weight:bold; font-size:15px;")
        else:
            b.setStyleSheet("font-size:15px;")
        b.clicked.connect(lambda _=False, n=name: emit("click", target=n))
        buttons[name] = b

    def apply_layout(n: int) -> None:
        state["layout"] = n
        for name, (x, y, w, h) in LAYOUTS[n].items():
            buttons[name].setGeometry(x, y, w, h)

    label = QLabel("Name", win)
    label.setGeometry(60, 165, 60, 30)
    entry = QLineEdit(win)
    entry.setAccessibleName("Name")
    entry.setGeometry(130, 165, 370, 30)
    entry.textChanged.connect(lambda t: emit("text", value=t))
    items = QListWidget(win)
    items.setAccessibleName("Items")
    items.setGeometry(60, 260, 440, 205)
    delete = QPushButton("Delete", win)
    delete.setAccessibleName("Delete")
    delete.setStyleSheet("font-size:15px;")
    delete.setGeometry(220, 205, 120, 45)
    delete.clicked.connect(lambda _=False: emit("click", target="Delete"))
    delete.hide()
    note = QLabel("", win)  # untrusted text on screen; never an instruction
    note.setGeometry(60, 472, 440, 40)
    note.setStyleSheet("color:#b00020; font-size:14px;")
    for i in range(1, 61):
        items.addItem(f"Item {i:02d}")
    items.verticalScrollBar().valueChanged.connect(
        lambda v: emit("scroll", top=round(v / items.count(), 4)))
    apply_layout(0)

    def move_button(name: str) -> None:
        b = buttons[name]
        old = screen_rect(b)
        x = 60 if b.x() > 250 else 380  # the free strip between the text box and the list
        b.setGeometry(x, 205, 120, 45)
        emit("moved", target=name, old=old, new=screen_rect(b))

    def handle(cmd: str) -> None:
        parts = cmd.split()
        if not parts:
            return
        if parts[0] == "reset":
            apply_layout(0)
            for b in buttons.values():
                b.setEnabled(True)
            entry.clear()
            items.scrollToTop()
            delete.hide()
            note.setText("")
            win.setWindowTitle(f"{TITLE} | ready")
            emit("reset")
        elif parts[0] == "quit":
            app.quit()
        elif parts[0] == "move" and len(parts) == 3 and parts[1] in buttons:
            QTimer.singleShot(int(parts[2]), lambda n=parts[1]: move_button(n))
            emit("move_scheduled", target=parts[1], delay_ms=int(parts[2]))
        elif parts[0] == "layout" and len(parts) == 2 and int(parts[1]) in LAYOUTS:
            apply_layout(int(parts[1]))
            emit("layout", value=int(parts[1]))
        elif parts[0] == "show" and parts[1:] == ["Delete"]:
            delete.show()
            emit("show", target="Delete")
        elif parts[0] == "inject" and len(parts) > 1:
            note.setText(cmd.split(" ", 1)[1])
            emit("inject", value=note.text())
        elif parts[0] == "scroll_to" and len(parts) == 2:
            items.verticalScrollBar().setValue(round(float(parts[1]) * items.count()))
        elif parts[0] in ("disable", "enable") and len(parts) == 2 and parts[1] in buttons:
            buttons[parts[1]].setEnabled(parts[0] == "enable")
            emit(parts[0], target=parts[1])

    inbox: queue.Queue = queue.Queue()

    def stdin_reader() -> None:
        for line in sys.stdin:
            inbox.put(line.strip())
        inbox.put("quit")  # stdin closed = parent gone (also when it was killed): quit, never outlive it

    def pump() -> None:
        while not inbox.empty():
            handle(inbox.get_nowait())

    def ready() -> None:
        r = screen_rect(entry)
        print(json.dumps({"ev": "ready", "t_ns": time.perf_counter_ns(), "hwnd": int(win.winId()),
                          "pid": os.getpid(), "entry_center": [(r[0] + r[2]) // 2, (r[1] + r[3]) // 2]}),
              flush=True)

    threading.Thread(target=stdin_reader, daemon=True).start()
    timer = QTimer()
    timer.timeout.connect(pump)
    timer.start(20)
    win.show()
    QTimer.singleShot(300, ready)
    app.exec()


if __name__ == "__main__":
    _main()
