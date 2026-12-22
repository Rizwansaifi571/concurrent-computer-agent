"""Screen capture with windows-capture (Windows Graphics Capture) into ONE latest-frame slot.

Frames arrive only when the screen changes. Each callback copies the full BGRA buffer (it points
at native memory; the contiguous copy is ~1.5 ms vs ~14 ms for a BGR slice, CHALLENGES.md #5)
and overwrites the slot. Nothing is queued. Cropping, BGR conversion and JPEG encoding happen
only when INFER takes a frame.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np
from windows_capture import Frame as WcFrame
from windows_capture import InternalCaptureControl, WindowsCapture


@dataclass(frozen=True)
class Frame:
    seq: int
    captured_ns: int
    bgra: np.ndarray  # H x W x 4, never mutated after creation


class FrameSource:
    def __init__(self, monitor_index: Optional[int] = None):
        self._lock = threading.Lock()
        self._latest: Optional[Frame] = None
        self._seq = 0
        self._ctrl = None
        self._first = threading.Event()
        self._cap = WindowsCapture(cursor_capture=False, draw_border=None, monitor_index=monitor_index)

        @self._cap.event
        def on_frame_arrived(frame: WcFrame, capture_control: InternalCaptureControl):
            t = time.perf_counter_ns()
            bgra = frame.frame_buffer.copy()
            with self._lock:
                self._seq += 1
                self._latest = Frame(self._seq, t, bgra)
            self._first.set()

        @self._cap.event
        def on_closed():
            pass

    def start(self, timeout_s: float = 3.0) -> None:
        self._ctrl = self._cap.start_free_threaded()
        if not self._first.wait(timeout_s):
            raise RuntimeError("no frame from windows-capture")

    def latest(self) -> Frame:
        with self._lock:
            assert self._latest is not None, "capture not started"
            return self._latest

    def stop(self) -> None:
        if self._ctrl:
            self._ctrl.stop()
            self._ctrl.wait()
            self._ctrl = None


def clamp_rect(rect: tuple[int, int, int, int], w: int, h: int) -> tuple[int, int, int, int]:
    left, top, right, bottom = rect
    return max(0, left), max(0, top), min(w, right), min(h, bottom)


def crop_bgr(frame: Frame, rect: tuple[int, int, int, int]) -> tuple[np.ndarray, tuple[int, int]]:
    """Crop a screen rectangle (left, top, right, bottom) and convert to BGR.
    Returns the image and its top-left offset on screen, for mapping coordinates back."""
    h, w = frame.bgra.shape[:2]
    left, top, right, bottom = clamp_rect(rect, w, h)
    if right <= left or bottom <= top:
        raise ValueError(f"empty crop for {rect}")
    return cv2.cvtColor(frame.bgra[top:bottom, left:right], cv2.COLOR_BGRA2BGR), (left, top)


def encode_jpeg(bgr: np.ndarray, quality: int = 80) -> bytes:
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("JPEG encode failed")
    return buf.tobytes()


def patch_mean_diff(a: Frame, b: Frame, x: int, y: int, size: int = 96) -> float:
    """Mean absolute difference (0-255) of the size x size patch centred on (x, y)."""
    h, w = a.bgra.shape[:2]
    half = size // 2
    l, t, r, btm = clamp_rect((x - half, y - half, x + half, y + half), w, h)
    pa = a.bgra[t:btm, l:r, :3].astype(np.int16)
    pb = b.bgra[t:btm, l:r, :3].astype(np.int16)
    return float(np.abs(pa - pb).mean()) if pa.size else 0.0


def region_mean_diff(a: Frame, b: Frame, rect: tuple[int, int, int, int]) -> float:
    h, w = a.bgra.shape[:2]
    l, t, r, btm = clamp_rect(rect, w, h)
    return float(np.abs(a.bgra[t:btm, l:r, :3].astype(np.int16) - b.bgra[t:btm, l:r, :3].astype(np.int16)).mean())
