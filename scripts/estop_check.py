"""Live check of the emergency stop, with no Gemini call, no speech and no input from us.

Starts our test window and the agent (its hotkey thread and self-test), then waits for YOU to stop it:
    python scripts/estop_check.py --mode hotkey   # press Ctrl+Alt+X (with VS Code or the test window active)
    python scripts/estop_check.py --mode corner   # move the mouse to the top-left corner

It polls every 5 ms the way the executor does right before any input (EStop.check()), and records:
when the keys / the cursor were first seen (polled), when the stop latched (the 'estop' log event),
and the window that was active. Results are appended to logs/estop_check.jsonl.
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import sys
import time
import winsound
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

from cua.winapi import set_dpi_awareness  # noqa: E402

set_dpi_awareness()

from cua import winapi  # noqa: E402
from cua.baseline import Agent  # noqa: E402
from cua.config import Settings  # noqa: E402
from cua.events import EventLog, now_ns  # noqa: E402
from test_app import TestApp  # noqa: E402

user32 = ctypes.windll.user32
VK_CONTROL, VK_MENU, VK_X = 0x11, 0x12, 0x58


def down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def active_window() -> str:
    h = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(h, buf, 256)
    title = buf.value  # never stored: other apps' titles can hold private details
    for name in ("Visual Studio Code", "SCOGO-TEST", "Claude"):
        if name in title:
            return name
    return "other"


async def main(mode: str, wait_s: float, need_active: str = "") -> dict:
    path = ROOT / "logs" / "estop_check.jsonl"
    log = EventLog(path, f"estop-{mode}-{int(time.time())}")
    app = TestApp()
    app.start()
    agent = Agent(Settings(), log)
    latched: dict = {}
    armed = {"on": False}  # True only after start(): the self-test's stop is not the user's
    inner = agent.estop.on_trigger

    def on_trigger(reason: str) -> None:
        t = now_ns()
        inner(reason)
        if armed["on"]:
            latched.update(t_ns=t, reason=reason)
    agent.estop.on_trigger = on_trigger
    out: dict = {"mode": mode}
    try:
        await agent.start()
        armed["on"] = True
        t_end = time.time() + 60
        while need_active and need_active not in active_window() and time.time() < t_end:
            await asyncio.sleep(0.05)  # beep only once the window the test needs is in front
        out["active_at_beep"] = active_window()
        print(f"READY: {mode} test, waiting up to {wait_s:.0f} s", flush=True)
        winsound.Beep(880, 300)  # the cue for the user: act after the beep
        t_seen, t_refused, active, deadline = None, None, None, time.time() + wait_s
        origin = winapi.virtual_rect()[:2]
        t_beep, focus = now_ns(), [(0.0, active_window())]  # every focus change after the beep, ms
        closest = None  # cursor position nearest the top-left corner, to see how close it got
        while time.time() < deadline:
            cx, cy = winapi.cursor_pos()
            if closest is None or cx + cy < sum(closest):
                closest = (cx, cy)
            if active_window() != focus[-1][1]:
                focus.append((round((now_ns() - t_beep) / 1e6, 1), active_window()))
            if t_seen is None:
                x, y = winapi.cursor_pos()
                if (mode == "hotkey" and down(VK_CONTROL) and down(VK_MENU) and down(VK_X)) or \
                        (mode == "corner" and x - origin[0] < 5 and y - origin[1] < 5):
                    t_seen, active = now_ns(), active_window()
            if agent.estop.check():  # what the executor calls right before any input
                t_refused = now_ns()
                break
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.2)
        logged = [json.loads(line) for line in open(path, encoding="utf-8")
                  if f'"run": "{log.run_id}"' in line and '"event": "estop"' in line]
        out.update(focus_changes=focus, closest_cursor=closest,
                   latch_after_beep_ms=round((latched["t_ns"] - t_beep) / 1e6, 1) if latched else None,
                   detected=bool(latched), reason=latched.get("reason"), active_window=active,
                   logged=[r for r in logged if not r.get("selftest")] != [],
                   selftest_logged=any(r.get("selftest") for r in logged),
                   seen_to_latch_ms=round((latched["t_ns"] - t_seen) / 1e6, 1) if latched and t_seen else None,
                   latch_to_refused_ms=round((t_refused - latched["t_ns"]) / 1e6, 1) if latched and t_refused else None)
    finally:
        await agent.close()
        app.stop()
        log.emit("estop_check_result", **out)
        log.close()
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", choices=["hotkey", "corner"], required=True)
    p.add_argument("--wait", type=float, default=25)
    p.add_argument("--need-active", default="", help="beep only once a window with this in its title is active")
    a = p.parse_args()
    print(json.dumps(asyncio.run(main(a.mode, a.wait, a.need_active))))
