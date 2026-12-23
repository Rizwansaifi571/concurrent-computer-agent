"""Win32 through ctypes: DPI awareness, screen metrics, SendInput (mouse and keyboard),
window geometry and a global hotkey thread. No third-party input library.

Docs: learn.microsoft.com SetProcessDpiAwarenessContext, SendInput, MOUSEINPUT, KEYBDINPUT,
DwmGetWindowAttribute (DWMWA_EXTENDED_FRAME_BOUNDS), RegisterHotKey.
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from typing import Callable

from .protocol import px_to_sendinput_abs

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.GetAwarenessFromDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
user32.GetForegroundWindow.restype = wintypes.HWND

# ---------- DPI and screen ----------


def set_dpi_awareness() -> str:
    """Per-monitor v2. Call BEFORE importing uiautomation, tkinter or a capture library.
    Last error 5 (ACCESS_DENIED) means awareness was already set, which is fine."""
    ok = user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    err = ctypes.get_last_error()
    aw = user32.GetAwarenessFromDpiAwarenessContext(user32.GetThreadDpiAwarenessContext())
    return f"dpi set_ok={bool(ok)} last_error={err} awareness={aw} (2 = per-monitor)"


def primary_size() -> tuple[int, int]:
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def virtual_rect() -> tuple[int, int, int, int]:
    return tuple(user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))


# ---------- windows ----------


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    """Visible bounds (left, top, right, bottom) in physical pixels, without the invisible
    resize border that GetWindowRect includes on Windows 10/11."""
    r = wintypes.RECT()
    hr = dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(r), ctypes.sizeof(r))
    if hr != 0:
        raise OSError(hr, "DwmGetWindowAttribute failed")
    return r.left, r.top, r.right, r.bottom


def is_window(hwnd: int) -> bool:
    """False once the window is closed (the handle is no longer valid)."""
    return bool(user32.IsWindow(wintypes.HWND(hwnd)))


def is_minimized(hwnd: int) -> bool:
    return bool(user32.IsIconic(wintypes.HWND(hwnd)))


def foreground_hwnd() -> int:
    return user32.GetForegroundWindow() or 0


# ---------- cursor ----------

user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)


def cursor_pos() -> tuple[int, int]:
    p = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(p)):
        raise ctypes.WinError(ctypes.get_last_error())
    return p.x, p.y


def restore_cursor(x: int, y: int) -> None:
    user32.SetCursorPos(x, y)


# ---------- SendInput ----------

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_WHEEL, MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x0800, 0x4000, 0x8000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004
WHEEL_DELTA = 120

user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT

VK = {"enter": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B, "backspace": 0x08, "space": 0x20,
      "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
      "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
      "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "f5": 0x74}
EXTENDED = {"delete", "home", "end", "pageup", "pagedown", "left", "up", "right", "down"}


def vk_for(name: str) -> int:
    name = name.lower()
    if name in VK:
        return VK[name]
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    raise ValueError(f"unknown key: {name}")


def _send(inputs: list[INPUT]) -> None:
    """One SendInput call. Per Microsoft docs, UIPI blocking is NOT reported by the return value
    or GetLastError, so callers must verify the effect separately."""
    arr = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise OSError(ctypes.get_last_error(), f"SendInput inserted {sent} of {len(inputs)} events")


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    i = INPUT(type=INPUT_MOUSE)
    i.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return i


def _move(x: int, y: int) -> INPUT:
    nx, ny = px_to_sendinput_abs(x, y, virtual_rect())
    return _mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)


def click(x: int, y: int) -> None:
    _send([_move(x, y), _mouse(MOUSEEVENTF_LEFTDOWN), _mouse(MOUSEEVENTF_LEFTUP)])


def double_click(x: int, y: int) -> None:
    d, u = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    _send([_move(x, y), _mouse(d), _mouse(u), _mouse(d), _mouse(u)])


def move(x: int, y: int) -> None:
    _send([_move(x, y)])


def scroll(x: int, y: int, notches_down: int) -> None:
    """Move to (x, y), then turn the wheel. Positive notches scroll down."""
    _send([_move(x, y), _mouse(MOUSEEVENTF_WHEEL, data=-notches_down * WHEEL_DELTA)])


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    i = INPUT(type=INPUT_KEYBOARD)
    i.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def press_keys(keys: list[str]) -> None:
    """Press a combination, e.g. ['ctrl', 'a']: all down in order, then up in reverse."""
    downs, ups = [], []
    for name in keys:
        ext = KEYEVENTF_EXTENDEDKEY if name.lower() in EXTENDED else 0
        vk = vk_for(name)
        downs.append(_key(vk, flags=ext))
        ups.insert(0, _key(vk, flags=ext | KEYEVENTF_KEYUP))
    _send(downs + ups)


def type_text(text: str) -> None:
    """Type Unicode text with KEYEVENTF_UNICODE (independent of keyboard layout)."""
    events = []
    data = text.encode("utf-16-le")
    for i in range(0, len(data), 2):
        unit = int.from_bytes(data[i:i + 2], "little")
        events += [_key(scan=unit, flags=KEYEVENTF_UNICODE),
                   _key(scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
    if events:
        _send(events)


# ---------- global hotkey (emergency stop) ----------

MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class HotkeyThread(threading.Thread):
    """Runs a message loop with one RegisterHotKey binding; calls on_hotkey on WM_HOTKEY."""

    def __init__(self, on_hotkey: Callable[[], None], mods: int = MOD_CONTROL | MOD_ALT, vk: int = ord("X")):
        super().__init__(daemon=True, name="estop-hotkey")
        self.on_hotkey, self.mods, self.vk = on_hotkey, mods, vk
        self.ready = threading.Event()
        self.registered = False
        self.tid = 0

    def run(self) -> None:
        self.tid = kernel32.GetCurrentThreadId()
        self.registered = bool(user32.RegisterHotKey(None, 1, self.mods | MOD_NOREPEAT, self.vk))
        self.ready.set()
        if not self.registered:
            return
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self.on_hotkey()
        finally:
            user32.UnregisterHotKey(None, 1)

    def post_test_hotkey(self) -> None:
        """Deliver a WM_HOTKEY to this thread without touching the keyboard (for self-tests)."""
        user32.PostThreadMessageW(self.tid, WM_HOTKEY, 1, 0)

    def stop(self) -> None:
        if self.tid:
            user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)
