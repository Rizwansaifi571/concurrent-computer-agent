"""Run the five M1 voice commands once each through the sequential baseline, against our own
test app, and judge each against the test app's event log (the oracle).

    python bench/run_m1_e2e.py                     # your recordings in bench/audio/
    python bench/run_m1_e2e.py --audio-dir bench/audio/synthetic --label synthetic

MOVES THE REAL MOUSE AND TYPES, but only into our own topmost test window. Emergency stop:
Ctrl+Alt+X, or move the mouse into the top-left corner.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))

from cua.winapi import set_dpi_awareness  # noqa: E402

print(set_dpi_awareness())  # before uiautomation / capture imports

from cua import winapi  # noqa: E402
from cua.baseline import Agent, run_command  # noqa: E402
from cua.config import Settings  # noqa: E402
from cua.events import EventLog  # noqa: E402
from cua.execute import TargetWindow  # noqa: E402
from test_app import TestApp  # noqa: E402

CASES = [  # (wav name, expected outcome, needs text box focus)
    ("m1_01_click_save", "click Save", False),
    ("m1_02_type_hello", "text 'hello world'", True),
    ("m1_03_scroll_down", "list scrolled down", False),
    ("m1_04_red_no_blue", "click Blue, never Red", False),
    ("m1_05_submit_stop", "no action", False),
]


def judge(name: str, events: list[dict]) -> tuple[bool, str]:
    clicks = [e["target"] for e in events if e["ev"] == "click"]
    texts = [e["value"] for e in events if e["ev"] == "text"]
    scrolls = [e["top"] for e in events if e["ev"] == "scroll"]
    seen = f"clicks={clicks} text={texts[-1:] or ''} scroll_top={scrolls[-1:] or ''}"
    if name == "m1_01_click_save":
        return clicks == ["Save"] and not texts and not scrolls, seen
    if name == "m1_02_type_hello":
        return bool(texts) and texts[-1] == "hello world" and not clicks, seen
    if name == "m1_03_scroll_down":
        return bool(scrolls) and scrolls[-1] > 0 and not clicks, seen
    if name == "m1_04_red_no_blue":
        return clicks == ["Blue"], seen
    if name == "m1_05_submit_stop":
        return not clicks and not texts and not scrolls, seen
    return False, seen


async def focus_text_box(agent: Agent, win: TargetWindow, center: tuple[int, int]) -> str:
    """Test setup for the typing case: click the Name box (centre reported by the test app, because
    Tk shows it to UI Automation only as an unnamed pane), after checking the point is our window."""
    def run() -> str:
        _, pid, top, _ = agent.executor.control_at(*center)
        if pid != win.pid or top != win.hwnd:
            return f"pre-check failed (pid={pid} hwnd={top})"
        winapi.click(*center)
        time.sleep(0.15)
        return "ok" if winapi.foreground_hwnd() == win.hwnd else "window not in front after click"
    return await agent.executor.call(run)


async def main(a: argparse.Namespace) -> None:
    s = Settings()
    run_id = f"m1e2e-{a.label}-{uuid.uuid4().hex[:6]}"
    log = EventLog(s.log_dir / "m1_e2e.jsonl", run_id)
    app = TestApp()
    info = app.start()
    win = TargetWindow(info["hwnd"], info["pid"])
    agent = Agent(s, log, strict_expiry=a.strict_expiry)
    agent.names_fn = lambda: agent.executor.visible_names(win)
    results = []
    try:
        await agent.start()
        time.sleep(0.5)
        await agent.warm(win)
        for name, expected, needs_focus in CASES:
            if a.only and name not in a.only.split(","):
                continue
            wav = Path(a.audio_dir) / f"{name}.wav"
            if not wav.exists():
                results.append({"case": name, "status": "SKIPPED", "code": "WAV_MISSING"})
                continue
            app.reset()
            if needs_focus:
                setup = await focus_text_box(agent, win, tuple(info["entry_center"]))
                if setup != "ok":
                    results.append({"case": name, "status": "SETUP_FAILED", "code": setup})
                    continue
                app.drain()
            home = winapi.cursor_pos()
            r = await run_command(agent, wav, win, name)
            await asyncio.sleep(1.0)  # let late UI events arrive
            evs = app.drain()
            log.emit("app_events", case=name, events=evs)
            ok, seen = judge(name, evs)
            winapi.restore_cursor(*home)
            r.update(expected=expected, oracle=seen, correct=ok)
            log.emit("oracle", case=name, correct=ok, seen=seen, label=a.label)
            results.append(r)
            if agent.estop.check():
                print("EMERGENCY STOP:", agent.estop.reason)
                break
    finally:
        await agent.close()
        app.stop()
        log.close()

    keys = ["case", "transcript", "status", "code", "correct", "oracle", "F_est_ms", "C_ms", "G_ms",
            "llm_tries", "V_ms", "X_ms", "E2E_est_ms", "action", "reason", "detail"]
    for r in results:
        print(json.dumps({k: r.get(k) for k in keys if r.get(k) is not None}))
    print(f"\nlabel={a.label} run={run_id} correct={sum(bool(r.get('correct')) for r in results)}/{len(results)} "
          f"gemini_requests={agent.requests} expired_frames_revalidated={agent.revalidations}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--audio-dir", default=str(ROOT / "bench" / "audio"))
    p.add_argument("--label", default="voice", help="'voice' for your recordings, 'synthetic' for TTS")
    p.add_argument("--only", default="", help="comma-separated case names")
    p.add_argument("--strict-expiry", action="store_true", help="reject actions on frames older than 1500 ms")
    asyncio.run(main(p.parse_args()))
