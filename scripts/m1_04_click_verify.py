"""M1-e: click our own test window's button with SendInput and verify it through UI Automation.

MOVES THE REAL MOUSE. It clicks only the centre of our test window's button, and only after a
pre-check confirms that the control under that point belongs to the test window's process and
top-level window. The cursor is put back where it was after each click. Moving the mouse into
the top-left corner of the screen stops the run.

Checked against uiautomation 2.0.29 as installed: ControlFromPoint(x, y) -> Control | None,
Control.GetTopLevelControl(), Control.ProcessId / NativeWindowHandle / ControlTypeName,
Control.Exists(maxSearchSeconds, searchIntervalSeconds), WindowControl(searchDepth, Name).
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from _win import click, cursor_pos, estop_corner, restore_cursor, set_dpi_awareness  # noqa: E402

print(set_dpi_awareness())  # before importing uiautomation

import uiautomation as auto  # noqa: E402


def ms(t0: int, t1: int) -> float:
    return round((t1 - t0) / 1e6, 2)


def main(a: argparse.Namespace) -> None:
    proc = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__), "test_window.py")],
                            stdout=subprocess.PIPE, text=True)
    rows = []
    try:
        assert proc.stdout is not None
        info = json.loads(proc.stdout.readline())
        if not auto.WindowControl(searchDepth=1, Name="SCOGO-TEST idle").Exists(3, 0.05):
            raise SystemExit("test window not found")
        cx, cy = info["x"] + info["w"] // 2, info["y"] + info["h"] // 2
        print(f"test window pid={info['pid']} hwnd={info['hwnd']} button centre=({cx}, {cy})")

        for i in range(1, a.n + 1):
            if estop_corner():
                print("EMERGENCY STOP: cursor in top-left corner")
                break
            row: dict = {"rep": i}
            # Pre-check: the control under the point must belong to our test window
            t0 = time.perf_counter_ns()
            ctrl = auto.ControlFromPoint(cx, cy)
            top = ctrl.GetTopLevelControl() if ctrl else None
            t1 = time.perf_counter_ns()
            row.update(precheck_ms=ms(t0, t1), control=ctrl.ControlTypeName if ctrl else None,
                       same_pid=bool(ctrl) and ctrl.ProcessId == info["pid"],
                       same_top=bool(top) and top.NativeWindowHandle == info["hwnd"])
            if not (row["same_pid"] and row["same_top"]):
                row["status"] = "ABORTED_PRECHECK"
                rows.append(row)
                print(json.dumps(row))
                print("Pre-check failed: not our window under the point. Not clicking.")
                break
            if a.dry_run:
                row["status"] = "DRY_RUN_PRECHECK_OK"
                rows.append(row)
                print(json.dumps(row))
                time.sleep(a.gap)
                continue

            home = cursor_pos()
            t2 = time.perf_counter_ns()
            click(cx, cy)
            t3 = time.perf_counter_ns()
            landed = cursor_pos()
            ok = auto.WindowControl(searchDepth=1, Name=f"SCOGO-TEST clicked {i}").Exists(2, 0.01)
            t4 = time.perf_counter_ns()
            restore_cursor(*home)
            row.update(sendinput_ms=ms(t2, t3), verify_ms=ms(t3, t4), landed=landed,
                       landed_exact=landed == (cx, cy), verified=ok,
                       status="VERIFIED" if ok else "UNVERIFIED")
            rows.append(row)
            print(json.dumps(row))
            if not ok:
                break
            time.sleep(a.gap)
    finally:
        proc.terminate()

    os.makedirs("logs", exist_ok=True)
    with open("logs/m1_click.jsonl", "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    done = [r for r in rows if r.get("verified") or r.get("status") == "DRY_RUN_PRECHECK_OK"]
    print(f"\n{'pre-check passed' if a.dry_run else 'verified'} {len(done)}/{a.n}")
    for k in ("precheck_ms", "sendinput_ms", "verify_ms"):
        v = sorted(r[k] for r in done if k in r)
        if v:
            print(f"{k}: n={len(v)} p50={statistics.median(v):.2f} p90={v[max(0, -(-9 * len(v) // 10) - 1)]:.2f} max={v[-1]:.2f}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=10)
    p.add_argument("--gap", type=float, default=0.5, help="seconds between clicks")
    p.add_argument("--dry-run", action="store_true", help="pre-check only; never moves the mouse")
    main(p.parse_args())
