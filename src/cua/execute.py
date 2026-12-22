"""Executor: one thread that owns UI Automation and injects input, one action at a time.

Before every input it checks the emergency stop, the policy result passed in, and that the
control under the target point belongs to our test window (or, for typing and keys, that the
test window is in the foreground). UI Automation calls also run here (pre-checks, finding
controls, the obstruction check before a crop leaves the machine).
"""
from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Optional

import uiautomation as auto

from . import winapi
from .protocol import ActionEnvelope
from .safety import EStop, Verdict, check_window, window_visible

_local = threading.local()


def _init_uia() -> None:
    # Keep a reference: the initializer uninitialises COM when garbage-collected.
    _local.uia = auto.UIAutomationInitializerInThread()


@dataclass(frozen=True)
class TargetWindow:
    hwnd: int
    pid: int

    def rect(self) -> tuple[int, int, int, int]:
        return winapi.window_rect(self.hwnd)

    def visible(self) -> Verdict:
        return window_visible(self.rect(), winapi.virtual_rect(), winapi.is_minimized(self.hwnd))


@dataclass
class ExecResult:
    status: str                    # EXECUTED | REJECTED | STOPPED | FAILED
    code: str = "OK"
    reason: str = ""
    precheck_ms: Optional[float] = None
    sendinput_ms: Optional[float] = None
    control: Optional[str] = None


def _ms(a: int, b: int) -> float:
    return round((b - a) / 1e6, 2)


class Executor:
    def __init__(self, estop: EStop):
        self.estop = estop
        self._pool = ThreadPoolExecutor(max_workers=1, initializer=_init_uia, thread_name_prefix="executor")

    async def call(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    # ---- UI Automation helpers (run on the executor thread) ----

    @staticmethod
    def control_at(x: int, y: int) -> tuple[Optional[str], Optional[int], Optional[int], Optional[str]]:
        c = auto.ControlFromPoint(x, y)
        if not c:
            return None, None, None, None
        top = c.GetTopLevelControl()
        return c.ControlTypeName, c.ProcessId, (top.NativeWindowHandle if top else None), c.Name

    def unobstructed(self, win: TargetWindow, inset: int = 12) -> bool:
        """True if the window's centre and four inset corners all belong to the window, so a crop
        of the screen shows only our window and nothing private from other apps."""
        if not win.visible().ok:
            return False
        left, top, right, bottom = win.rect()
        pts = [((left + right) // 2, (top + bottom) // 2), (left + inset, top + inset),
               (right - inset, top + inset), (left + inset, bottom - inset), (right - inset, bottom - inset)]
        for x, y in pts:
            _, pid, hwnd, _ = self.control_at(x, y)
            if pid != win.pid or hwnd != win.hwnd:
                return False
        return True

    @staticmethod
    def find_center(win: TargetWindow, control_type: str) -> Optional[tuple[int, int]]:
        root = auto.ControlFromHandle(win.hwnd)
        ctrl = getattr(root, control_type)(searchDepth=6) if root else None
        if not ctrl or not ctrl.Exists(1, 0.05):
            return None
        r = ctrl.BoundingRectangle
        return (r.left + r.right) // 2, (r.top + r.bottom) // 2

    # ---- action ----

    def run_sync(self, env: ActionEnvelope, win: TargetWindow, policy: Verdict) -> ExecResult:
        if self.estop.check():
            return ExecResult("STOPPED", "ESTOP", self.estop.reason)
        if not policy.ok:
            return ExecResult("REJECTED", policy.code, policy.reason)
        p = env.payload
        t0 = time.perf_counter_ns()
        vis = win.visible()
        if not vis.ok:
            return ExecResult("REJECTED", vis.code, vis.reason, _ms(t0, time.perf_counter_ns()))
        if p.action in ("click", "double_click", "move", "scroll"):
            assert env.px is not None
            ctype, pid, top, _name = self.control_at(*env.px)
            v = check_window(env.px, win.rect(), pid, top, win.pid, win.hwnd)
        else:  # type / key go to the focused control: our window must be in front
            ctype = None
            fg = winapi.foreground_hwnd()
            v = Verdict(True) if fg == win.hwnd else Verdict(False, "NOT_FOREGROUND", "test window is not in front")
        t1 = time.perf_counter_ns()
        if not v.ok:
            return ExecResult("REJECTED", v.code, v.reason, _ms(t0, t1), control=ctype)
        if self.estop.check():  # last check right before input
            return ExecResult("STOPPED", "ESTOP", self.estop.reason, _ms(t0, t1))
        try:
            if p.action == "click":
                winapi.click(*env.px)
            elif p.action == "double_click":
                winapi.double_click(*env.px)
            elif p.action == "move":
                winapi.move(*env.px)
            elif p.action == "scroll":
                winapi.scroll(*env.px, p.scroll or 0)
            elif p.action == "type":
                winapi.type_text(p.text or "")
            elif p.action == "key":
                winapi.press_keys(p.keys or [])
        except (OSError, ValueError) as e:
            return ExecResult("FAILED", "SENDINPUT_FAILED", repr(e)[:200], _ms(t0, t1))
        t2 = time.perf_counter_ns()
        return ExecResult("EXECUTED", precheck_ms=_ms(t0, t1), sendinput_ms=_ms(t1, t2), control=ctype)

    async def run(self, env: ActionEnvelope, win: TargetWindow, policy: Verdict) -> ExecResult:
        return await self.call(self.run_sync, env, win, policy)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True)
