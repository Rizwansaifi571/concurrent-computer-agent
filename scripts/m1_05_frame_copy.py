"""M1-c2: which way of getting a frame out of the windows-capture callback is cheapest?

All methods run on the same real frames inside one callback (our animator window keeps the
screen changing), so they see identical data:
  bgr_slice_copy : frame_buffer[:, :, :3].copy()   strided copy to BGR (what M1-c used)
  bgra_copy      : frame_buffer.copy()             contiguous copy of the full BGRA buffer
  bgra_copyto    : np.copyto(preallocated, view)   same, into a reused buffer (no allocation)
Plus the deferred conversion INFER would pay once per request: cv2.cvtColor(BGRA -> BGR).
"""
import json
import os
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from _win import set_dpi_awareness  # noqa: E402

print(set_dpi_awareness())

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from m1_02_capture import ANIMATOR  # noqa: E402
from windows_capture import Frame, InternalCaptureControl, WindowsCapture  # noqa: E402

SECONDS = 4.0
times = {"bgr_slice_copy": [], "bgra_copy": [], "bgra_copyto": []}
state = {"buf": None, "last": None, "contiguous": None}

anim = subprocess.Popen([sys.executable, "-c", ANIMATOR % int((SECONDS + 3) * 1000)])
time.sleep(1.5)
cap = WindowsCapture(cursor_capture=False, draw_border=None, monitor_index=None)


@cap.event
def on_frame_arrived(frame: Frame, capture_control: InternalCaptureControl):
    view = frame.frame_buffer
    state["contiguous"] = view.flags["C_CONTIGUOUS"]
    t0 = time.perf_counter_ns()
    a = view[:, :, :3].copy()
    t1 = time.perf_counter_ns()
    b = view.copy()
    t2 = time.perf_counter_ns()
    if state["buf"] is None or state["buf"].shape != view.shape:
        state["buf"] = np.empty_like(view)
    np.copyto(state["buf"], view)
    t3 = time.perf_counter_ns()
    times["bgr_slice_copy"].append((t1 - t0) / 1e6)
    times["bgra_copy"].append((t2 - t1) / 1e6)
    times["bgra_copyto"].append((t3 - t2) / 1e6)
    state["last"] = b
    del a


@cap.event
def on_closed():
    pass


ctrl = cap.start_free_threaded()
time.sleep(SECONDS)
ctrl.stop()
ctrl.wait()
anim.wait(timeout=10)

cvt = []
for _ in range(20):
    t = time.perf_counter_ns()
    bgr = cv2.cvtColor(state["last"], cv2.COLOR_BGRA2BGR)
    cvt.append((time.perf_counter_ns() - t) / 1e6)
same = bool(np.array_equal(bgr, state["last"][:, :, :3]))


def stats(v):
    s = sorted(v)
    return {"n": len(s), "p50": round(statistics.median(s), 2), "p90": round(s[max(0, -(-9 * len(s) // 10) - 1)], 2)}


result = {k: stats(v) for k, v in times.items()}
result["cvtColor_bgra2bgr_on_demand"] = stats(cvt)
result["view_c_contiguous"] = state["contiguous"]
result["deferred_conversion_identical_pixels"] = same
print(json.dumps(result, indent=1))
os.makedirs("logs", exist_ok=True)
with open("logs/m1_frame_copy.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(result) + "\n")
