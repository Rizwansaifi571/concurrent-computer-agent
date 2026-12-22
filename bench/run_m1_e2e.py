"""Run the five M1 voice commands through the sequential baseline and/or the concurrent agent,
against our own test app, and judge each against the test app's event log (the oracle).

    python bench/run_m1_e2e.py                     # sequential, your recordings in bench/audio/
    python bench/run_m1_e2e.py --arch concurrent --audio-dir bench/audio/synthetic --label synthetic
    python bench/run_m1_e2e.py --compare --audio-dir bench/audio/synthetic --label synthetic

--compare runs every case through both architectures in alternating order (A,B then B,A ...)
and prints one table. It is a smoke test, not a benchmark: one run per case.

MOVES THE REAL MOUSE AND TYPES, but only into our own topmost test window. Emergency stop:
Ctrl+Alt+X, or move the mouse into the top-left corner.
"""
from __future__ import annotations

import argparse
import dataclasses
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
import uiautomation as auto  # noqa: E402

from cua.baseline import Agent, run_command  # noqa: E402
from cua.concurrent import Observer, Orchestrator  # noqa: E402
from cua.execute import Executor  # noqa: E402
from cua.pipeline import ms  # noqa: E402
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
    the app knows its own geometry), after checking the point is our window."""
    def run() -> str:
        _, pid, top, _ = agent.executor.control_at(*center)
        if pid != win.pid or top != win.hwnd:
            return f"pre-check failed (pid={pid} hwnd={top})"
        winapi.click(*center)
        time.sleep(0.15)
        return "ok" if winapi.foreground_hwnd() == win.hwnd else "window not in front after click"
    return await agent.executor.call(run)


async def run_concurrent(agent: Agent, orch: Orchestrator, wav: Path, case: str) -> dict:
    """Replay one WAV into the concurrent agent and wait for the command's result."""
    log = agent.log
    assert agent._q is not None
    while not agent._q.empty():
        agent._q.get_nowait()
    orch.case = case
    n0 = len(orch.results)
    info = agent.listener.replay_wav(wav)
    deadline = time.monotonic() + 25
    while len(orch.results) == n0 and time.monotonic() < deadline:
        try:
            ev = await asyncio.wait_for(agent._q.get(), timeout=0.05)
        except TimeoutError:
            continue
        log.emit("asr_final" if ev.final else "asr_partial", utt=ev.utt_id, rev=ev.rev, text=ev.text,
                 t_event_ns=ev.t_ns, case=case, arch="concurrent")
        orch.feed(ev)
    r = dict(orch.results[-1]) if len(orch.results) > n0 else {"case": case, "status": "FAILED", "code": "NO_RESULT"}
    await asyncio.to_thread(info.done.wait, 30)
    r["speech_end_est_ns"] = se = info.speech_end_ns
    r["F_est_ms"], r["E2E_est_ms"] = ms(se, r.get("t_final_ns")), ms(se, r.get("t_exec_done_ns"))
    return r


async def main(a: argparse.Namespace) -> None:
    s = dataclasses.replace(Settings(), hedge_after_ms=a.hedge or None, fast_path=a.fast_path)
    mode = "main" if not (a.hedge or a.fast_path) else ("hedge" if a.hedge else "") + ("fastpath" if a.fast_path else "")
    run_id = f"m1e2e-{a.label}-{mode}-{uuid.uuid4().hex[:6]}"
    log = EventLog(s.log_dir / "m1_e2e.jsonl", run_id)
    app = TestApp()
    info = app.start()
    win = TargetWindow(info["hwnd"], info["pid"])
    agent = Agent(s, log, strict_expiry=a.strict_expiry)
    agent.names_fn = lambda: agent.executor.visible_names(win)
    observer = Observer(agent.capture, lambda: [c["name"] for c in Executor.visible_controls(win)],
                        thread_init=auto.UIAutomationInitializerInThread)
    arches = ["sequential", "concurrent"] if a.compare else [a.arch]
    results = []
    try:
        await agent.start()
        observer.start()
        orch = Orchestrator(agent, win, lambda: observer.names)
        time.sleep(0.5)
        await agent.warm(win)
        log.emit("run_config", arches=arches, label=a.label, mode=mode, hedge_after_ms=s.hedge_after_ms,
                 fast_path=s.fast_path, asr_options=dict(s.asr_options),
                 asr_update_interval=s.asr_update_interval, model=s.model)
        for i, (name, expected, needs_focus) in enumerate(CASES):
            if a.only and name not in a.only.split(","):
                continue
            wav = Path(a.audio_dir) / f"{name}.wav"
            if not wav.exists():
                results.append({"case": name, "status": "SKIPPED", "code": "WAV_MISSING"})
                continue
            order = arches if i % 2 == 0 else arches[::-1]  # alternate which architecture goes first
            for arch in order:
                app.reset()
                if needs_focus:
                    setup = await focus_text_box(agent, win, tuple(info["entry_center"]))
                    if setup != "ok":
                        results.append({"case": name, "arch": arch, "status": "SETUP_FAILED", "code": setup})
                        continue
                    app.drain()
                home = winapi.cursor_pos()
                req0 = agent.requests
                if arch == "sequential":
                    r = await run_command(agent, wav, win, name)
                else:
                    r = await run_concurrent(agent, orch, wav, name)
                await asyncio.sleep(1.0)  # let late UI events arrive
                evs = app.drain()
                log.emit("app_events", case=name, arch=arch, events=evs)
                ok, seen = judge(name, evs)
                winapi.restore_cursor(*home)
                se = r.get("speech_end_est_ns")
                r.update(arch=arch, expected=expected, oracle=seen, correct=ok, requests=agent.requests - req0,
                         S_call_ms=ms(se, r.get("t_call_used_ns")), S_first_spec_ms=ms(se, r.get("t_spec_first_ns")))
                log.emit("oracle", case=name, arch=arch, correct=ok, seen=seen, label=a.label)
                results.append(r)
                if agent.estop.check():
                    print("EMERGENCY STOP:", agent.estop.reason)
                    break
            if agent.estop.check():
                break
    finally:
        observer.stop()
        await agent.close()
        app.stop()
        log.close()

    keys = ["case", "arch", "transcript", "status", "code", "correct", "oracle", "F_est_ms", "S_call_ms",
            "S_first_spec_ms", "C_ms", "G_ms", "llm_tries", "V_ms", "X_ms", "E2E_est_ms", "requests",
            "spec_started", "spec_wasted", "spec_used", "action", "reason", "detail"]
    for r in results:
        print(json.dumps({k: r.get(k) for k in keys if r.get(k) is not None}))
    if a.compare:
        f = lambda v: "-" if v is None else f"{v:.0f}"  # noqa: E731
        print(f"\nMODE: {mode}" + ("" if mode == "main" else " (optional mode: report separately, never as the "
                                                              "same-model comparison)"))
        print(f"SMOKE TEST ({a.label}, one run per case; F and S are estimates; S = model call start "
              "minus speech end, negative = before speech ended)")
        print(f"{'case':20} {'arch':11} {'F':>5} {'S':>6} {'G':>6} {'end->act':>8}  {'result':28} spec wasted")
        for r in results:
            res = f"{r.get('status')}/{r.get('code')}" + (" OK" if r.get("correct") else " WRONG")
            print(f"{r['case']:20} {r.get('arch', ''):11} {f(r.get('F_est_ms')):>5} {f(r.get('S_call_ms')):>6} "
                  f"{f(r.get('G_ms')):>6} {f(r.get('E2E_est_ms')):>8}  {res:28} {r.get('spec_started', 0):>4} "
                  f"{r.get('spec_wasted', 0):>6}")
    print(f"\nlabel={a.label} run={run_id} correct={sum(bool(r.get('correct')) for r in results)}/{len(results)} "
          f"gemini_requests={agent.requests} expired_frames_revalidated={agent.revalidations}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--audio-dir", default=str(ROOT / "bench" / "audio"))
    p.add_argument("--label", default="voice", help="'voice' for your recordings, 'synthetic' for TTS")
    p.add_argument("--only", default="", help="comma-separated case names")
    p.add_argument("--arch", choices=["sequential", "concurrent"], default="sequential")
    p.add_argument("--compare", action="store_true", help="both architectures, alternating order, one table")
    p.add_argument("--hedge", type=int, default=0, metavar="MS",
                   help="optional mode: duplicate request if no first token after MS (default off)")
    p.add_argument("--fast-path", action="store_true",
                   help="optional mode: simple click on one enabled named control without the model")
    p.add_argument("--strict-expiry", action="store_true", help="reject actions on frames older than 1500 ms")
    asyncio.run(main(p.parse_args()))
