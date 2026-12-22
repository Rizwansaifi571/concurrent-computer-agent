"""Shared Win32 helpers for the Milestone 1 scripts (ctypes only, no extra dependency).

Docs: learn.microsoft.com SetProcessDpiAwarenessContext, GetSystemMetrics.
"""
import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.GetAwarenessFromDpiAwarenessContext.argtypes = (ctypes.c_void_p,)

DPI_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


def set_dpi_awareness() -> str:
    """Call BEFORE importing uiautomation, tkinter or any capture library.

    Last error 5 (ACCESS_DENIED) means awareness was already set, which is fine.
    """
    ok = user32.SetProcessDpiAwarenessContext(DPI_PER_MONITOR_AWARE_V2)
    err = ctypes.get_last_error()
    aw = user32.GetAwarenessFromDpiAwarenessContext(user32.GetThreadDpiAwarenessContext())
    return f"dpi set_ok={bool(ok)} last_error={err} awareness={aw} (2 = per-monitor)"


def primary_size() -> tuple[int, int]:
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)  # SM_CXSCREEN, SM_CYSCREEN


def virtual_rect() -> tuple[int, int, int, int]:
    # SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN
    return tuple(user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))


# ---------- coordinate mapping (pure functions, unit-tested in tests/test_coords.py) ----------

def norm_to_px(nx: int, ny: int, img_w: int, img_h: int, off_x: int = 0, off_y: int = 0) -> tuple[int, int]:
    """Model coordinates (integers 0-999 on the exact image sent) -> screen pixels.

    The +0.5 aims at the centre of the 1/1000 cell. off_x/off_y are the screen position of the
    image's top-left corner (crop offset or virtual-desktop origin).
    """
    if not (0 <= nx <= 999 and 0 <= ny <= 999):
        raise ValueError(f"model coordinates out of range: {nx}, {ny}")
    return off_x + int((nx + 0.5) / 1000 * img_w), off_y + int((ny + 0.5) / 1000 * img_h)


def px_to_sendinput_abs(x: int, y: int, vrect: tuple[int, int, int, int]) -> tuple[int, int]:
    """Screen pixel -> SendInput absolute coordinates (0-65535 across the virtual desktop,
    used with MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK).

    Aims at the centre of the pixel, so mapping back with floor(n * size / 65536) returns the
    same pixel for every pixel. The common round(x * 65535 / (size - 1)) lands one pixel short
    for some small x (caught by tests/test_coords.py).
    """
    vx, vy, vw, vh = vrect
    if not (vx <= x < vx + vw and vy <= y < vy + vh):
        raise ValueError(f"pixel outside the virtual desktop: {x}, {y}")
    return int((x - vx + 0.5) * 65536 / vw), int((y - vy + 0.5) * 65536 / vh)


# ---------- SendInput (learn.microsoft.com: SendInput, MOUSEINPUT, INPUT) ----------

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


INPUT_MOUSE = 0
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000

user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)


def cursor_pos() -> tuple[int, int]:
    p = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(p)):
        raise ctypes.WinError(ctypes.get_last_error())
    return p.x, p.y


def restore_cursor(x: int, y: int) -> None:
    user32.SetCursorPos(x, y)


def estop_corner(margin: int = 5) -> bool:
    """True if the cursor is in the top-left corner of the virtual desktop (emergency stop)."""
    vx, vy, _, _ = virtual_rect()
    x, y = cursor_pos()
    return x - vx < margin and y - vy < margin


def click(x: int, y: int) -> None:
    """Left-click at screen pixel (x, y) with one SendInput call: move, down, up.

    Per Microsoft docs, UIPI blocking (e.g. an elevated target) is NOT reported by the return
    value or GetLastError, so callers must verify the effect separately.
    """
    nx, ny = px_to_sendinput_abs(x, y, virtual_rect())
    arr = (INPUT * 3)()
    flags = (MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
             MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
    for i, f in enumerate(flags):
        arr[i].type = INPUT_MOUSE
        arr[i].mi = MOUSEINPUT(nx if i == 0 else 0, ny if i == 0 else 0, 0, f, 0, 0)
    sent = user32.SendInput(3, arr, ctypes.sizeof(INPUT))
    if sent != 3:
        raise OSError(ctypes.get_last_error(), f"SendInput inserted {sent} of 3 events")
