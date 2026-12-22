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
