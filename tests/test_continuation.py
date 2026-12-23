"""Continuation rule (both architectures): speech recognition splits "click cancel, no, the submit
button" into two utterances at the pause. A new utterance that starts within 2 s of the previous
final with a correction or stop word is joined to it; anything not yet executed is cancelled and
the joined text is re-planned. Before executing, if new speech has started but has no words yet,
the agent waits (at most 1 s) for its first words."""
import asyncio
import threading
from types import SimpleNamespace

from cua import text
from cua.asr import TranscriptEvent
from cua.events import now_ns

from test_concurrent import FakeWin, results, world


def ev(utt, rev, said, final=False):
    return TranscriptEvent(utt, rev, said, final, now_ns())


def test_continuation_words_and_join():
    for s in ("no, the submit button", "Now the submit button", "Sorry click red", "Actually stop", "wait, save"):
        assert text.is_continuation(s), s
    for s in ("click save", "Yeah.", "", "the blue one"):
        assert not text.is_continuation(s), s
    assert text.join_continuation("Click cancel.", "Now the submit button.") == "Click cancel, Now the submit button."


def test_concurrent_joins_a_split_correction_and_clicks_only_the_corrected_target():
    async def main():
        ui, ctx, orch = world(delay=0.6)
        orch.feed(ev(1, 1, "click cancel", final=True))
        await asyncio.sleep(0.1)
        orch.feed(ev(2, 0, ""))                       # new speech started
        orch.feed(ev(2, 1, "now the submit"))
        orch.feed(ev(2, 2, "now the submit button", final=True))
        rs = await results(orch, 1)
        await asyncio.sleep(0.8)                      # nothing else may arrive
        ctx.capture.stop()
        return ctx, orch.results
    ctx, rs = asyncio.run(main())
    assert len(rs) == 1 and rs[0]["continued"] is True
    assert rs[0]["transcript"] == "click cancel, now the submit button"
    assert [t for t, _ in ctx.executor.clicks] == ["Submit"]


def test_concurrent_holds_execution_while_new_speech_has_no_words_yet():
    async def main():
        ui, ctx, orch = world(delay=0.1)              # the model answers before the user goes on
        orch.feed(ev(1, 1, "click blue", final=True))
        orch.feed(ev(2, 0, ""))                       # user is speaking again, no words decoded yet
        await asyncio.sleep(0.5)                      # model done; action must be on hold
        assert ctx.executor.clicks == []
        orch.feed(ev(2, 1, "actually stop"))
        orch.feed(ev(2, 2, "actually stop", final=True))
        rs = await results(orch, 1)
        ctx.capture.stop()
        return ctx, rs
    ctx, rs = asyncio.run(main())
    assert ctx.executor.clicks == []
    assert len(rs) == 1 and rs[0]["status"] == "CANCELLED" and rs[0]["code"] == "SPOKEN_STOP"


def test_concurrent_noise_after_a_command_does_not_cancel_it():
    async def main():
        ui, ctx, orch = world(delay=0.3)
        orch.feed(ev(1, 1, "click save", final=True))
        orch.feed(ev(2, 0, ""))
        orch.feed(ev(2, 1, "yeah"))
        rs = await results(orch, 1)
        ctx.capture.stop()
        return ctx, rs
    ctx, rs = asyncio.run(main())
    assert [t for t, _ in ctx.executor.clicks] == ["Save"] and not rs[0].get("continued")


def test_sequential_joins_a_split_correction():
    from cua.baseline import run_command

    async def main():
        ui, ctx, _ = world(delay=0.4)
        loop = asyncio.get_running_loop()
        ctx._q = asyncio.Queue()
        info = SimpleNamespace(done=threading.Event(), speech_end_ns=now_ns())

        def replay(_wav):
            def speak():
                for e, delay in ((ev(1, 1, "click cancel", True), 0.0), (ev(2, 0, ""), 0.1),
                                 (ev(2, 1, "no the submit"), 0.2), (ev(2, 2, "no the submit button", True), 0.6)):
                    threading.Event().wait(delay)
                    loop.call_soon_threadsafe(ctx._q.put_nowait, e)
                info.done.set()
            threading.Thread(target=speak, daemon=True).start()
            return info
        ctx.listener = SimpleNamespace(replay_wav=replay)
        r = await run_command(ctx, "x.wav", FakeWin(), "t")
        ctx.capture.stop()
        return ctx, r
    ctx, r = asyncio.run(main())
    assert r["continued"] is True and r["transcript"] == "click cancel, no the submit button"
    assert [t for t, _ in ctx.executor.clicks] == ["Submit"]


def test_sequential_marks_a_replan_after_the_target_moved_as_reinferred():
    from cua.baseline import run_command

    async def main():
        ui, ctx, _ = world(delay=0.3)
        loop = asyncio.get_running_loop()
        ctx._q = asyncio.Queue()
        info = SimpleNamespace(done=threading.Event(), speech_end_ns=now_ns())

        def replay(_wav):
            loop.call_soon_threadsafe(ctx._q.put_nowait, ev(1, 1, "click save", True))
            loop.call_later(0.15, ui.move, "Save", (440, 260, 560, 310))  # moves while the model is thinking
            info.done.set()
            return info
        ctx.listener = SimpleNamespace(replay_wav=replay)
        r = await run_command(ctx, "x.wav", FakeWin(), "t")
        ctx.capture.stop()
        return ctx, r
    ctx, r = asyncio.run(main())
    assert r.get("reinferred") is True and [t for t, _ in ctx.executor.clicks] == ["Save"]
