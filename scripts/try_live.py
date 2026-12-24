"""Talk to the concurrent agent live: microphone -> speech -> Gemini -> action in our test window.

    python scripts/try_live.py --dry-run        # everything except the input: shows what it would do
    python scripts/try_live.py                  # really clicks and types, in the test window only
    python scripts/try_live.py --fast-path      # optional mode: simple clicks without the model

Shows the live transcript (partials), the action, the result and its times. Acts only inside the
SCOGO-TEST window it opens; everything else is refused by the agent's own checks.

Request limit: at most --limit (default 60) Gemini requests per session, 503 retries included, and
never past the milestone cap (bench/ledger.py). At the limit, further commands get REQUEST_LIMIT.

Emergency stop, any of: Ctrl+Alt+X, the mouse in the top-left corner, or saying "stop"/"cancel".
Each one cancels whatever has not been executed and ends the session. Ctrl+C also ends it cleanly.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
import time
import uuid
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))

from cua.winapi import set_dpi_awareness  # noqa: E402

set_dpi_awareness()

import uiautomation as auto  # noqa: E402

from cua import text, winapi  # noqa: E402
from cua.baseline import Agent  # noqa: E402
from cua.concurrent import Observer, Orchestrator  # noqa: E402
from cua.config import Settings  # noqa: E402
from cua.events import EventLog  # noqa: E402
from cua.execute import ExecResult, Executor, TargetWindow  # noqa: E402
from cua.llm import PlanResult  # noqa: E402
from cua.pipeline import ms  # noqa: E402

import ledger  # noqa: E402
from test_app import TestApp  # noqa: E402


def limit_requests(agent: Agent, limit: int) -> None:
    """Refuse a model call that could pass the limit (a call may send 1 + retries_on_503 requests)."""
    plan, worst = agent.planner.plan, 1 + agent.s.retries_on_503

    async def limited(jpeg, instruction, trace, first=None):
        if agent.planner.sent + worst > limit:
            return PlanResult(error="REQUEST_LIMIT", detail=f"session limit of {limit} requests reached",
                              requests=0, t_done_ns=time.perf_counter_ns())
        return await plan(jpeg, instruction, trace, first)
    agent.planner.plan = limited


def dry_run(agent: Agent) -> None:
    """Every check runs; only the input is not sent."""
    async def run(env, win, policy):
        if agent.estop.check():
            return ExecResult("STOPPED", "ESTOP", agent.estop.reason)
        if not policy.ok:
            return ExecResult("REJECTED", policy.code, policy.reason)
        p = env.payload
        what = p.text if p.action == "type" else (p.keys if p.action == "key" else p.target)
        return ExecResult("DRY_RUN", "NOT_SENT", f"would {p.action} {what!r} at {env.px}", control=p.target)
    agent.executor.run = run


def end_reason(r: dict) -> Optional[str]:
    """A message if this result means the session cannot go on."""
    if r.get("code") == "WINDOW_GONE":
        return "the test window was closed: ending the session"
    return None


class RequestCounter:
    """Real HTTP requests per command: planner.sent when the utterance was first heard, compared
    with planner.sent when its result arrives. Includes speculative calls and 503 retries.
    (If two utterances overlap, requests in the overlap are counted for both.)"""

    def __init__(self):
        self.start: dict[int, int] = {}

    def seen(self, utt_id: int, sent: int) -> None:
        self.start.setdefault(utt_id, sent)

    def for_result(self, utt_id: Optional[int], sent: int) -> Optional[int]:
        return sent - self.start[utt_id] if utt_id in self.start else None


def show(r: dict, http_requests: Optional[int]) -> None:
    act = r.get("action") or {}
    what = act.get("target") or act.get("text") or act.get("keys") or ""
    print(f"\n  heard   : {r.get('transcript')!r}")
    print(f"  action  : {act.get('action', '-')} {what!r}  (speculation used: {bool(r.get('spec_used'))}, "
          f"wasted: {r.get('spec_wasted', 0)})")
    print(f"  result  : {r.get('status')}/{r.get('code')}  {r.get('reason') or r.get('detail') or ''}")
    print(f"  times ms: final->action {ms(r.get('t_final_ns'), r.get('t_exec_done_ns'))}  G {r.get('G_ms')}  "
          f"V {r.get('V_ms')}  X {r.get('X_ms')}  HTTP requests {http_requests if http_requests is not None else 'unknown'}"
          " (speculation and retries included)\n")


async def main(a: argparse.Namespace) -> None:
    if a.skydive:  # real apps; its own request log (bench/results/requests_skydive.jsonl)
        from cua.skydive_run import run as skydive
        await skydive(a, ledger.add)
        return
    room = ledger.CAP - ledger.used()
    limit = min(a.limit, room)
    if limit < 2:
        sys.exit(f"milestone request cap reached ({ledger.used()}/{ledger.CAP})")
    s = dataclasses.replace(Settings(), fast_path=a.fast_path)
    run_id = f"live-{uuid.uuid4().hex[:6]}"
    log = EventLog(ROOT / "logs" / "live.jsonl", run_id)
    app = TestApp()
    info = app.start()
    win = TargetWindow(info["hwnd"], info["pid"])
    agent = Agent(s, log)
    agent.names_fn = lambda: agent.executor.visible_names(win)
    limit_requests(agent, limit)
    if a.dry_run:
        dry_run(agent)
    observer = Observer(agent.capture, lambda: [c["name"] for c in Executor.visible_controls(win)],
                        thread_init=auto.UIAutomationInitializerInThread)
    orch = None
    seen = 0
    counter = RequestCounter()
    try:
        await agent.start()
        observer.start()
        orch = Orchestrator(agent, win, lambda: observer.names, case="live")
        await asyncio.sleep(0.5)
        await agent.warm(win)
        agent.listener.start_mic(a.device)
        print(f"Listening{' (DRY RUN: no input is sent)' if a.dry_run else ''}. Request limit {limit} "
              f"(1 used by warm-up). Say e.g. 'click the save button'.\n"
              "Emergency stop: Ctrl+Alt+X, mouse to the top-left corner, or say 'stop'. Ctrl+C quits.")
        assert agent._q is not None
        while True:
            if agent.estop.check():
                print(f"\nEMERGENCY STOP: {agent.estop.reason}")
                break
            if not winapi.is_window(win.hwnd):
                print("\nThe test window was closed: ending the session.")
                break
            try:
                ev = await asyncio.wait_for(agent._q.get(), timeout=0.1)
            except TimeoutError:
                ev = None
            if ev is not None:
                log.emit("asr_final" if ev.final else "asr_partial", utt=ev.utt_id, rev=ev.rev, text=ev.text,
                         t_event_ns=ev.t_ns, arch="concurrent")
                print(f"\r  {'FINAL  ' if ev.final else 'hearing'}: {ev.text[:90]:90}", end="\n" if ev.final else "",
                      flush=True)
                counter.seen(ev.utt_id, agent.planner.sent)
                if text.is_spoken_stop(ev.text):
                    agent.estop.trigger(f"spoken stop: {ev.text!r}")
                orch.feed(ev)
            gone = None
            while seen < len(orch.results):
                r = orch.results[seen]
                utt = next((u.utt_id for u in orch.utts.values() if u.r is r), None)
                show(r, counter.for_result(utt, agent.planner.sent))
                gone = gone or end_reason(r)
                seen += 1
            if gone:
                print(gone)
                break
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nCtrl+C: stopping.")
    finally:
        agent.listener.stop()
        observer.stop()
        for u in (orch.utts.values() if orch else []):
            if u.final_task and not u.final_task.done() and not u.r.get("exec_started"):
                u.final_task.cancel()
        await agent.close()
        app.stop()
        ledger.add("try_live", run_id, agent.planner.sent, dry_run=a.dry_run)
        log.close()
        print(f"Session {run_id}: {agent.planner.sent} Gemini requests; milestone ledger {ledger.used()}/{ledger.CAP}.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="run every check but send no mouse/keyboard input")
    p.add_argument("--fast-path", action="store_true", help="optional mode: simple clicks without the model")
    p.add_argument("--limit", type=int, default=60, help="max Gemini requests this session (default 60)")
    p.add_argument("--device", type=int, default=None, help="input device index (record_wav.py --list)")
    p.add_argument("--skydive", action="store_true", help="real apps: YouTube, Google, browser, Calculator, Notepad")
    p.add_argument("--say", action="append", default=[], help="skydive: a command instead of the microphone (repeatable)")
    p.add_argument("--speak", action="append", default=[],
                   help="skydive: synthetic speech through the speech recogniser instead of the microphone (repeatable)")
    p.add_argument("--hedge", type=int, default=0, metavar="MS", help="skydive: duplicate a slow model call after MS")
    p.add_argument("--checklist", action="store_true", help="skydive: show the 15-item demo checklist on the panel")
    p.add_argument("--github-user", default=None, help="skydive: your GitHub username (checklist item 9)")
    p.add_argument("--save-audio", action="store_true",
                   help="skydive: keep each command's clip and what was heard in .skydive/audio (local only)")
    p.add_argument("--full-access", action="store_true",
                   help="skydive: any app or site, normal shortcuts, user folders; risky steps need a spoken 'confirm'")
    p.add_argument("--my-browser", action="store_true",
                   help="skydive: websites open in your default (logged-in) browser; acts only in tabs it opened")
    p.add_argument("--record", action="store_true",
                   help="skydive: keep the panel visible to screen recorders (it can then appear in model screenshots)")
    p.add_argument("--voice", choices=("male", "female"), default="male", help="skydive --speak: synthetic Indian voice")
    p.add_argument("--gap", type=float, default=0, help="skydive --say: seconds between commands (0 = wait for each)")
    try:
        asyncio.run(main(p.parse_args()))
    except KeyboardInterrupt:
        pass
