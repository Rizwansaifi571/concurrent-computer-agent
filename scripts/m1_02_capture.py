"""M1-c: screen capture check with windows-capture (Windows Graphics Capture).

Prints first-frame time, frames received, frame size vs the physical screen size, the cost of
copying a frame out of native memory, and the cost of resize + JPEG encode (what INFER would pay).
--animate opens our own small window that moves a box, to test a changing screen. It does not
touch the mouse or keyboard.

Checked against windows-capture 2.0.1 as installed: WindowsCapture(cursor_capture, draw_border,
minimum_update_interval, monitor_index, ...), @event on_frame_arrived(frame, control) / on_closed(),
start_free_threaded() -> CaptureControl.stop()/wait(). Frame.frame_buffer is a zero-copy BGRA view.
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))
from _win import primary_size, set_dpi_awareness  # noqa: E402

print(set_dpi_awareness())  # before importing any capture or UI library

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from windows_capture import Frame, InternalCaptureControl, WindowsCapture  # noqa: E402

ANIMATOR = r"""
import ctypes, tkinter as tk
ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
r = tk.Tk(); r.title("SCOGO-ANIMATOR"); r.geometry("400x200+60+60"); r.attributes("-topmost", True)
c = tk.Canvas(r, width=400, height=200, bg="white"); c.pack()
b = c.create_rectangle(0, 70, 60, 130, fill="red"); s = {"dx": 8}
def tick():
    x1, _, x2, _ = c.coords(b)
    if x2 >= 400 or x1 < 0: s["dx"] = -s["dx"]
    c.move(b, s["dx"], 0); r.after(16, tick)
r.after(16, tick); r.after(%d, r.destroy); r.mainloop()
"""


def main(a: argparse.Namespace) -> None:
    slot = {"img": None, "seq": 0, "wh": None}
    arrivals, copy_ms = [], []
    lock = threading.Lock()
    closed = threading.Event()

    animator = None
    if a.animate:
        animator = subprocess.Popen([sys.executable, "-c", ANIMATOR % int((a.seconds + 3) * 1000)])
        time.sleep(1.5)  # let the window appear before capture starts

    cap = WindowsCapture(cursor_capture=False, draw_border=None, monitor_index=a.monitor_index)

    @cap.event
    def on_frame_arrived(frame: Frame, capture_control: InternalCaptureControl):
        t = time.perf_counter_ns()
        img = frame.frame_buffer.copy()  # MUST copy (native memory); full BGRA is contiguous, so fast
        copy_ms.append((time.perf_counter_ns() - t) / 1e6)
        with lock:  # single latest-frame slot, overwritten, never queued
            slot["img"], slot["wh"] = img, (frame.width, frame.height)
            slot["seq"] += 1
        arrivals.append(t)

    @cap.event
    def on_closed():
        closed.set()

    t_start = time.perf_counter_ns()
    ctrl = cap.start_free_threaded()
    time.sleep(a.seconds)
    ctrl.stop()
    ctrl.wait()
    if animator:
        animator.wait(timeout=10)

    if not arrivals:
        raise SystemExit("No frames arrived. Try --monitor-index 1, or the dxcam fallback.")

    with lock:
        bgra, wh, n = slot["img"], slot["wh"], slot["seq"]
    img = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)  # convert once, only when a frame is used

    # INFER-side cost: resize to 1280x720 and JPEG-encode, median of 20
    enc_ms, jpeg_len = [], 0
    for _ in range(20):
        t = time.perf_counter_ns()
        small = cv2.resize(img, (1280, 720), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])
        assert ok, "JPEG encode failed"
        enc_ms.append((time.perf_counter_ns() - t) / 1e6)
        jpeg_len = len(buf)

    os.makedirs("captures", exist_ok=True)
    png = f"captures/m1_frame_{'moving' if a.animate else 'static'}.png"
    cv2.imwrite(png, img)
    mean, std = float(img.mean()), float(img.std())

    gaps = np.diff(arrivals) / 1e6 if len(arrivals) > 1 else np.array([])
    result = {
        "mode": "moving" if a.animate else "static",
        "monitor_index": a.monitor_index,
        "first_frame_ms": round((arrivals[0] - t_start) / 1e6, 1),
        "frames": n, "seconds": a.seconds, "fps": round(n / a.seconds, 1),
        "max_gap_ms": round(float(gaps.max()), 1) if gaps.size else None,
        "frame_wh": wh, "primary_wh": primary_size(), "match": tuple(wh) == primary_size(),
        "copy_ms_p50": round(statistics.median(copy_ms), 2),
        "resize_jpeg_ms_p50": round(statistics.median(enc_ms), 2),
        "resize_jpeg_ms_p90": round(sorted(enc_ms)[17], 2),
        "jpeg_bytes": jpeg_len, "png": png,
        "pixel_mean": round(mean, 1), "pixel_std": round(std, 1),
        "not_black": mean > 5 and std > 2,
    }
    print(json.dumps(result))
    os.makedirs("logs", exist_ok=True)
    with open("logs/m1_capture.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(result) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--seconds", type=float, default=3.0)
    p.add_argument("--animate", action="store_true", help="open our own moving window")
    p.add_argument("--monitor-index", type=int, default=None, help="None = primary")
    main(p.parse_args())
