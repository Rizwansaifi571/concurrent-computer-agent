"""Safety policy and emergency stop. Screen content is untrusted data, never instructions.

The policy is pure functions (unit-tested in tests/test_safety.py). EStop is a latched flag set
by the global hotkey, by the cursor in the top-left corner, or by code.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, Optional

from . import text
from .protocol import ModelAction

ALLOWED_ACTIONS = {"click", "double_click", "move", "type", "key", "scroll", "wait", "noop"}
# Key combinations we allow, as sorted tuples. Everything else (win, win+r, alt+f4,
# ctrl+shift+esc, win+l, ...) is denied because it is not listed.
KEY_ALLOWLIST = {tuple(sorted(c)) for c in [
    ("enter",), ("tab",), ("escape",), ("backspace",), ("delete",), ("space",),
    ("up",), ("down",), ("left",), ("right",), ("home",), ("end",), ("pageup",), ("pagedown",),
    ("ctrl", "a"), ("ctrl", "c"), ("ctrl", "v"), ("ctrl", "x"), ("ctrl", "z"),
    ("shift", "tab"),
]}
DESTRUCTIVE = {"delete", "remove", "send", "pay", "buy", "uninstall", "format", "erase", "shutdown",
               "shut", "logout", "signout"}
DESTRUCTIVE_PHRASES = ("sign out", "log out", "shut down")


@dataclass(frozen=True)
class Verdict:
    ok: bool
    code: str = "OK"
    reason: str = ""


def check_policy(action: ModelAction, instruction: str) -> Verdict:
    """Decide whether a validated model action may run for this spoken instruction."""
    a = action.action
    if a not in ALLOWED_ACTIONS:
        return Verdict(False, "POLICY_DENY", f"action {a} not allowed")
    if a in ("noop", "wait"):
        return Verdict(True)

    said = " ".join(text.words(instruction))
    target_words = text.words(action.target)
    destructive = (any(w in DESTRUCTIVE for w in target_words + text.words(instruction))
                   or any(p in said or p in " ".join(target_words) for p in DESTRUCTIVE_PHRASES))
    if destructive and "confirm" not in text.words(instruction):
        return Verdict(False, "NEEDS_CONFIRM", "destructive target needs a spoken 'confirm'")

    if a == "key":
        combo = tuple(sorted(k.lower() for k in action.keys or []))
        if combo not in KEY_ALLOWLIST:
            return Verdict(False, "POLICY_DENY", f"keys {action.keys} not allowlisted")
    if a == "type" and not text.text_allowed(action.text or "", instruction):
        return Verdict(False, "POLICY_DENY", "typed text does not come from the spoken instruction")
    if a in ("click", "double_click", "move"):
        meant = {w for w in text.words(text.after_last_correction(instruction)) if w not in text.FILLERS}
        named = {w for w in target_words if w not in text.FILLERS}
        if not named or not (named & meant):
            return Verdict(False, "TARGET_MISMATCH",
                           f"target {action.target!r} is not what the user asked for")
    return Verdict(True)


def window_visible(rect: tuple[int, int, int, int], vrect: tuple[int, int, int, int],
                   minimized: bool) -> Verdict:
    """The test window must be on screen. A minimized window sits at (-32000, -32000), where UI
    Automation still returns its own caption buttons, so the pid/handle checks alone pass
    (CHALLENGES.md #13)."""
    if minimized:
        return Verdict(False, "WINDOW_MINIMIZED", "test window is minimized")
    left, top, right, bottom = rect
    vx, vy, vw, vh = vrect
    if left < vx or top < vy or right > vx + vw or bottom > vy + vh or right <= left or bottom <= top:
        return Verdict(False, "WINDOW_OFFSCREEN", f"test window {rect} is not fully on the desktop")
    return Verdict(True)


def check_window(px: Optional[tuple[int, int]], rect: tuple[int, int, int, int],
                 ctrl_pid: Optional[int], ctrl_top_hwnd: Optional[int],
                 want_pid: int, want_hwnd: int) -> Verdict:
    """Act only inside our own test window: the point must be in its rectangle and the control
    under the point must belong to its process and top-level window."""
    if px is not None:
        left, top, right, bottom = rect
        if not (left <= px[0] < right and top <= px[1] < bottom):
            return Verdict(False, "OUTSIDE_WINDOW", f"{px} is outside the test window")
        if ctrl_pid != want_pid or ctrl_top_hwnd != want_hwnd:
            return Verdict(False, "UIA_MISMATCH", "control under the point is not in the test window")
    return Verdict(True)


class EStop:
    """Latched emergency stop. Once triggered, every action is refused until rearm()."""

    def __init__(self, cursor: Callable[[], tuple[int, int]], origin: Callable[[], tuple[int, int]],
                 corner_px: int = 5):
        self._flag = threading.Event()
        self.reason = ""
        self._cursor, self._origin, self._corner = cursor, origin, corner_px

    def trigger(self, reason: str) -> None:
        if not self._flag.is_set():
            self.reason = reason
            self._flag.set()

    def rearm(self) -> None:
        self.reason = ""
        self._flag.clear()

    def check(self) -> bool:
        """True if stopped. Also latches when the cursor is in the top-left corner."""
        if not self._flag.is_set():
            (x, y), (ox, oy) = self._cursor(), self._origin()
            if x - ox < self._corner and y - oy < self._corner:
                self.trigger("cursor in top-left corner")
        return self._flag.is_set()
