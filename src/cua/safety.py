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


# What each spoken command kind allows the model to do (A4).
KIND_ALLOWS = {"click": {"click"}, "double_click": {"double_click"}, "move": {"move"}, "key": {"key"},
               "type": {"type"}, "scroll": {"scroll"}, "none": set()}


def is_destructive(action: ModelAction) -> bool:
    """Destructive targets (buttons, keys) need confirmation; dictated text never does (A5)."""
    if action.action == "key":
        return "delete" in [k.lower() for k in action.keys or []]
    if action.action not in ("click", "double_click", "move"):
        return False
    tw = text.words(action.target)
    joined = " ".join(tw)
    return any(w in DESTRUCTIVE for w in tw) or any(p in joined for p in DESTRUCTIVE_PHRASES)


def check_policy(action: ModelAction, instruction: str, visible_names: Optional[list[str]] = None,
                 confirmed: bool = False) -> Verdict:
    """Decide whether a validated model action may run for this spoken instruction.

    visible_names: names of the controls UI Automation sees in the test window. When given, only
    the control named last in the speech may be clicked. confirmed: set only by a separate,
    later 'confirm' utterance, never by the word inside the same instruction.
    """
    a = action.action
    if a not in ALLOWED_ACTIONS:
        return Verdict(False, "POLICY_DENY", f"action {a} not allowed")
    if a in ("noop", "wait"):
        return Verdict(True)
    cmd = text.parse_command(instruction)
    if cmd.stop:
        return Verdict(False, "SPOKEN_STOP", "the user said stop")
    combo = tuple(sorted(k.lower() for k in action.keys or []))
    if a == "key" and combo not in KEY_ALLOWLIST:
        return Verdict(False, "POLICY_DENY", f"keys {action.keys} not allowlisted")
    if a not in KIND_ALLOWS[cmd.kind]:
        return Verdict(False, "ACTION_MISMATCH", f"user asked for {cmd.kind}, model returned {a}")
    if a == "key" and combo != cmd.keys:
        return Verdict(False, "ACTION_MISMATCH", f"user asked for keys {cmd.keys}, model returned {combo}")
    if a == "scroll" and cmd.direction and ((action.scroll or 0) > 0) != (cmd.direction > 0):
        return Verdict(False, "ACTION_MISMATCH", "scroll direction differs from what was said")
    if a == "type" and not text.text_allowed(action.text or "", instruction):
        return Verdict(False, "POLICY_DENY", "typed text does not come from the spoken instruction")
    if a in ("click", "double_click", "move"):
        named = text.name_words(action.target)
        if visible_names is not None:
            meant = text.last_named(instruction, visible_names)
            ok = meant is not None and named == text.name_words(meant)
        else:
            ok = bool(named) and bool(set(named) & text.meant_words(cmd))
        if not ok:
            return Verdict(False, "TARGET_MISMATCH", f"target {action.target!r} is not what the user asked for")
    if is_destructive(action) and not confirmed:
        return Verdict(False, "NEEDS_CONFIRM", "destructive target: say 'confirm' as a separate command")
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


def check_control(info: dict, target: str) -> Verdict:
    """Right before a click: the control under the point must carry the intended target's name
    and be enabled (UI Automation, Part C). Catches a button that moved during inference."""
    if text.name_words(info.get("name") or "") != text.name_words(target):
        return Verdict(False, "NAME_MISMATCH", f"control under the point is {info.get('name')!r}, not {target!r}")
    if not info.get("enabled", False):
        return Verdict(False, "DISABLED", f"{target!r} is disabled")
    return Verdict(True)


class EStop:
    """Latched emergency stop. Once triggered, every action is refused until rearm()."""

    def __init__(self, cursor: Callable[[], tuple[int, int]], origin: Callable[[], tuple[int, int]],
                 corner_px: int = 5):
        self._flag = threading.Event()
        self.reason = ""
        self._cursor, self._origin, self._corner = cursor, origin, corner_px
        self.on_trigger: Callable[[str], None] = lambda reason: None  # e.g. write it to the event log

    def trigger(self, reason: str) -> None:
        if not self._flag.is_set():
            self.reason = reason
            self._flag.set()
            self.on_trigger(reason)  # once per stop, from whichever thread noticed it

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
