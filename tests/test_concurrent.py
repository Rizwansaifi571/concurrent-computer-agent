"""Concurrent orchestration with fakes (no API, no real input). Fakes are for tests only and are
never used for benchmark numbers. The q1-q4 tests answer the CTO's four questions:
  q1 30 FPS screen vs a slow model     q2 UI changes while coordinates are generated
  q3 instruction changes mid-sentence  q4 continuous awareness without burning credits
"""
import asyncio
import dataclasses
import threading
import time
from types import SimpleNamespace

import numpy as np

from cua import text
from cua.asr import TranscriptEvent
from cua.capture import Frame
from cua.concurrent import Observer, Orchestrator
from cua.config import Settings
from cua.events import now_ns
from cua.execute import ExecResult
from cua.llm import PlanResult
from cua.protocol import ModelAction
from cua.safety import EStop, Verdict, check_control

W, H = 640, 360
START = {"Save": (40, 40, 160, 90), "Cancel": (200, 40, 320, 90), "Submit": (360, 40, 480, 90),
         "Red": (120, 140, 240, 190), "Blue": (280, 140, 400, 190)}


class FakeUI:
    def __init__(self, animate=False):
        self.buttons = dict(START)
        self.animate = animate
        self.lock = threading.Lock()
        self.on_change = lambda: None

    def move(self, name, rect):
        with self.lock:
            self.buttons[name] = rect
        self.on_change()  # the screen shows the change at once, as a real repaint would

    def at(self, x, y):
        with self.lock:
            return next((n for n, (l, t, r, b) in self.buttons.items() if l <= x < r and t <= y < b), None)

    def draw(self, seq):
        img = np.zeros((H, W, 4), np.uint8)
        with self.lock:
            for i, (l, t, r, b) in enumerate(self.buttons.values()):
                img[t:b, l:r, :3] = 120 + 25 * i
        if self.animate:  # something on screen keeps changing (e.g. a clock or a video)
            x = (seq * 7) % (W - 60)
            img[300:350, x:x + 60, :3] = 255
        return img


class FakeCapture:
    """Same interface as FrameSource: one slot holding the newest frame, overwritten at 30 FPS."""

    def __init__(self, ui, fps=30):
        self.ui, self.fps = ui, fps
        self.seq, self.slot, self.produced = 0, None, 0
        self.lock, self.stop_ev = threading.Lock(), threading.Event()
        self.push_lock = threading.Lock()
        ui.on_change = self._push
        self._push()
        threading.Thread(target=self._run, daemon=True).start()

    def _push(self):
        with self.push_lock:
            self.seq += 1
            f = Frame(self.seq, now_ns(), self.ui.draw(self.seq))
            with self.lock:
                self.slot = f
            self.produced += 1

    def _run(self):
        t, step = time.perf_counter(), 1 / self.fps
        while not self.stop_ev.is_set():  # absolute schedule; time.sleep is high-resolution on 3.12
            t += step
            time.sleep(max(0.0, t - time.perf_counter()))
            self._push()

    def latest(self):
        with self.lock:
            return self.slot

    def stop(self):
        self.stop_ev.set()


class FakeWin:
    hwnd, pid = 1, 1

    def rect(self):
        return (0, 0, W, H)

    def visible(self):
        return Verdict(True)


class FakeExecutor:
    def __init__(self, ui, estop):
        self.ui, self.estop = ui, estop
        self.attempts, self.clicks = [], []

    async def call(self, fn, *a):
        return fn(*a)

    def unobstructed(self, win):
        return True

    async def run(self, env, win, policy):
        self.attempts.append((env.payload.target, env.px))
        if self.estop.check():
            return ExecResult("STOPPED", "ESTOP", self.estop.reason)
        if not policy.ok:
            return ExecResult("REJECTED", policy.code, policy.reason)
        v = check_control({"name": self.ui.at(*env.px) or "", "enabled": True}, env.payload.target)
        if not v.ok:
            return ExecResult("REJECTED", v.code, v.reason)
        self.clicks.append((env.payload.target, env.px))
        return ExecResult("EXECUTED", precheck_ms=0.1, sendinput_ms=0.1)


class FakePlanner:
    """Answers from the button positions at the moment the call starts (what its frame showed)."""

    def __init__(self, ui, delay=0.5):
        self.ui, self.delay = ui, delay
        self.calls, self.cancelled = [], 0

    async def plan(self, jpeg, instruction, trace):
        with self.ui.lock:
            seen = dict(self.ui.buttons)
        self.calls.append(instruction)
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        name = text.last_named(instruction, list(seen))
        if text.parse_command(instruction).stop or name is None:
            return PlanResult(ModelAction(action="noop", target="", conf=0.5), attempts=1, total_ms=self.delay * 1000)
        l, t, r, b = seen[name]
        a = ModelAction(action="click", x=int((l + r) / 2 * 1000 / W), y=int((t + b) / 2 * 1000 / H),
                        target=name, conf=0.9)
        return PlanResult(a, attempts=1, total_ms=self.delay * 1000)


class FakeLog:
    def __init__(self):
        self.events = []

    def emit(self, event, **kw):
        self.events.append((event, kw))

    def names(self):
        return [e for e, _ in self.events]


def world(delay=0.5, animate=False):
    ui = FakeUI(animate)
    estop = EStop(lambda: (500, 500), lambda: (0, 0))
    cap = FakeCapture(ui)
    ctx = SimpleNamespace(s=dataclasses.replace(Settings(), verify_timeout_s=0.05), log=FakeLog(), capture=cap,
                          executor=FakeExecutor(ui, estop), planner=FakePlanner(ui, delay), estop=estop,
                          requests=0, revalidations=0, strict_expiry=False, pending_confirm=None, executing=False,
                          visible_names=lambda: list(ui.buttons))
    orch = Orchestrator(ctx, FakeWin(), lambda: list(ui.buttons), case="test")
    return ui, ctx, orch


def ev(utt, rev, said, final=False):
    return TranscriptEvent(utt, rev, said, final, now_ns())


async def results(orch, n, timeout=8.0):
    t0 = time.monotonic()
    while len(orch.results) < n:
        assert time.monotonic() - t0 < timeout, f"only {len(orch.results)} results"
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)
    return orch.results


def run(coro):
    return asyncio.run(coro)


# ---- Q1: 30 FPS screen vs a slow model ----

def test_q1_30fps_screen_slow_model_uses_newest_frame_without_queueing():
    async def main():
        ui, ctx, orch = world(delay=2.0)
        obs = Observer(ctx.capture, lambda: list(ui.buttons))
        obs.start()
        orch.feed(ev(1, 1, "click the save button", final=True))
        (r,) = await results(orch, 1)
        obs.stop()
        ctx.capture.stop()
        return ctx, r, obs

    ctx, r, obs = run(main())
    assert r["status"] == "EXECUTED" and ctx.executor.clicks[0][0] == "Save"
    assert ctx.capture.produced >= 55                 # ~2 s of frames arrived while the model worked ...
    assert len(ctx.planner.calls) == 1                # ... but frames never trigger model calls
    assert r["check_frame_seq"] - r["frame_seq"] >= 50  # the pre-action check used the newest frame
    assert obs.frames_seen >= 30                      # OBSERVE kept up: one slot, no backlog


# ---- Q2: UI changes while coordinates are generated ----

def test_q2_button_moves_during_inference_old_position_never_clicked():
    async def main():
        ui, ctx, orch = world(delay=0.6)
        orch.feed(ev(1, 1, "click the save button", final=True))
        await asyncio.sleep(0.3)
        ui.move("Save", (440, 260, 560, 310))          # moves while the model is still thinking
        (r,) = await results(orch, 1)
        ctx.capture.stop()
        return ctx, r

    ctx, r = run(main())
    old = START["Save"]
    assert r["status"] == "EXECUTED" and r.get("reinferred")
    assert len(ctx.planner.calls) == 2                 # one re-infer on a fresh frame
    for _, (x, y) in ctx.executor.attempts:            # the old position was never even attempted
        assert not (old[0] <= x < old[2] and old[1] <= y < old[3])
    assert ctx.executor.clicks == [("Save", ctx.executor.clicks[0][1])]
    x, y = ctx.executor.clicks[0][1]
    assert 440 <= x < 560 and 260 <= y < 310


def test_q2_button_moves_after_check_is_caught_by_name_check():
    """The patch check passed, but the control under the point is not the target any more."""
    async def main():
        ui, ctx, orch = world(delay=0.3)
        real_run = ctx.executor.run

        async def run_after_swap(env, win, policy):
            if not ctx.executor.attempts:              # first attempt: Save and Cancel swap just in time
                ui.move("Save", START["Cancel"])
                ui.move("Cancel", START["Save"])
            return await real_run(env, win, policy)
        ctx.executor.run = run_after_swap
        orch.feed(ev(1, 1, "click save", final=True))
        (r,) = await results(orch, 1)
        ctx.capture.stop()
        return ctx, r

    ctx, r = run(main())
    assert ctx.executor.clicks and all(t == "Save" for t, _ in ctx.executor.clicks)
    x, y = ctx.executor.clicks[0][1]
    assert START["Cancel"][0] <= x < START["Cancel"][2]  # clicked where Save is now
    assert r["status"] == "EXECUTED"


# ---- Q3: instruction changes mid-sentence ----

def test_q3_partial_changes_meaning_old_call_cancelled_new_target_clicked():
    async def main():
        ui, ctx, orch = world(delay=0.5)
        orch.feed(ev(1, 1, "Click Save"))
        await asyncio.sleep(0.15)
        orch.feed(ev(1, 2, "Click Submit"))
        await asyncio.sleep(0.15)
        orch.feed(ev(1, 3, "Click Submit.", final=True))
        (r,) = await results(orch, 1)
        ctx.capture.stop()
        return ctx, r

    ctx, r = run(main())
    assert ctx.planner.cancelled == 1 and ctx.planner.calls == ["Click Save", "Click Submit"]
    assert ("spec_cancel" in ctx.log.names()) and r["spec_used"] and r["spec_wasted"] == 1
    assert [t for t, _ in ctx.executor.clicks] == ["Submit"]


def test_q3_correction_cancels_speculation_and_waits_for_final():
    async def main():
        ui, ctx, orch = world(delay=0.4)
        orch.feed(ev(1, 1, "click the red"))
        await asyncio.sleep(0.1)
        orch.feed(ev(1, 2, "click the red no"))
        await asyncio.sleep(0.1)
        orch.feed(ev(1, 3, "click the red, no, the blue button", final=True))
        (r,) = await results(orch, 1)
        ctx.capture.stop()
        return ctx, r

    ctx, r = run(main())
    assert ctx.planner.cancelled == 1 and not r.get("spec_used")
    assert [t for t, _ in ctx.executor.clicks] == ["Blue"]


def test_q3_new_instruction_cancels_command_not_yet_executed():
    async def main():
        ui, ctx, orch = world(delay=0.8)
        orch.feed(ev(1, 1, "click save", final=True))
        await asyncio.sleep(0.3)
        orch.feed(ev(2, 1, "click blue"))
        await asyncio.sleep(0.1)
        orch.feed(ev(2, 2, "click blue", final=True))
        rs = await results(orch, 2)
        ctx.capture.stop()
        return ctx, rs

    ctx, rs = run(main())
    by_text = {r["transcript"]: r for r in rs}
    assert by_text["click save"]["status"] == "CANCELLED" and by_text["click save"]["code"] == "NEW_INSTRUCTION"
    assert [t for t, _ in ctx.executor.clicks] == ["Blue"]


# ---- Q4: continuous awareness without burning credits ----

def test_q4_idle_30s_with_changing_screen_makes_zero_model_calls():
    async def main():
        ui, ctx, orch = world(animate=True)
        obs = Observer(ctx.capture, lambda: list(ui.buttons))
        obs.start()
        await asyncio.sleep(30)
        obs.stop()
        ctx.capture.stop()
        return ctx, obs

    ctx, obs = run(main())
    assert ctx.capture.produced >= 800               # ~30 s at 30 FPS, the screen kept changing
    assert obs.changes >= 100 and obs.last_change_ns > 0  # OBSERVE noticed the changes ...
    assert ctx.planner.calls == [] and ctx.requests == 0  # ... and no model call was made


# ---- emergency stop ----

def test_estop_during_inference_means_no_action():
    async def main():
        ui, ctx, orch = world(delay=0.6)
        orch.feed(ev(1, 1, "click save", final=True))
        await asyncio.sleep(0.2)
        ctx.estop.trigger("hotkey Ctrl+Alt+X")
        (r,) = await results(orch, 1)
        ctx.capture.stop()
        return ctx, r

    ctx, r = run(main())
    assert ctx.executor.clicks == [] and r["status"] == "STOPPED"


def test_estop_before_final_blocks_speculation_and_action():
    async def main():
        ui, ctx, orch = world(delay=0.3)
        ctx.estop.trigger("cursor in top-left corner")
        orch.feed(ev(1, 1, "click save"))
        orch.feed(ev(1, 2, "click save", final=True))
        (r,) = await results(orch, 1)
        ctx.capture.stop()
        return ctx, r

    ctx, r = run(main())
    assert ctx.planner.calls == [] and ctx.executor.clicks == [] and r["code"] == "ESTOP"


# ---- speculation: match, mismatch, result arriving after the final transcript ----

def test_speculation_match_uses_speculative_result():
    async def main():
        ui, ctx, orch = world(delay=0.2)
        orch.feed(ev(1, 1, "click the save"))
        await asyncio.sleep(0.4)                       # speculation finishes before the final
        orch.feed(ev(1, 2, "click the save button", final=True))
        (r,) = await results(orch, 1)
        ctx.capture.stop()
        return ctx, r

    ctx, r = run(main())
    assert len(ctx.planner.calls) == 1 and r["spec_used"] and not r["spec_waited"] and r["spec_wasted"] == 0
    assert [t for t, _ in ctx.executor.clicks] == ["Save"]


def test_speculation_mismatch_at_final_starts_fresh_call():
    async def main():
        ui, ctx, orch = world(delay=0.2)
        orch.feed(ev(1, 1, "Click Save"))
        await asyncio.sleep(0.05)
        orch.feed(ev(1, 2, "Click Save now", final=True))  # same target, different words
        (r,) = await results(orch, 1)
        ctx.capture.stop()
        return ctx, r

    ctx, r = run(main())
    assert ctx.planner.calls == ["Click Save", "Click Save now"] and ctx.planner.cancelled == 1
    assert not r.get("spec_used") and r["spec_wasted"] == 1 and r["est_wasted_input_tokens"] > 0
    assert [t for t, _ in ctx.executor.clicks] == ["Save"]


def test_speculation_result_arriving_after_final_is_awaited():
    async def main():
        ui, ctx, orch = world(delay=0.6)
        orch.feed(ev(1, 1, "click save"))
        await asyncio.sleep(0.1)
        orch.feed(ev(1, 2, "Click save.", final=True))
        (r,) = await results(orch, 1)
        ctx.capture.stop()
        return ctx, r

    ctx, r = run(main())
    assert len(ctx.planner.calls) == 1 and r["spec_used"] and r["spec_waited"]
    assert [t for t, _ in ctx.executor.clicks] == ["Save"]


def test_at_most_three_speculative_calls_per_utterance():
    async def main():
        ui, ctx, orch = world(delay=0.5)
        for i, name in enumerate(["Save", "Cancel", "Submit", "Red", "Blue"]):
            orch.feed(ev(1, i + 1, f"click {name}"))
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.6)
        ctx.capture.stop()
        return ctx

    ctx = run(main())
    # Save, Cancel, Submit start calls; each later meaning cancels the one in flight; Red and Blue
    # find the limit reached
    assert ctx.planner.calls == ["click Save", "click Cancel", "click Submit"] and ctx.planner.cancelled == 3
