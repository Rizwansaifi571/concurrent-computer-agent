"""Fix 4: one rule for both architectures. A newer transcript event makes a pending action stale
only if it is a new command or a stop, never noise like 'Yeah.' or 'Okay.'."""
import asyncio
from types import SimpleNamespace

from cua import text
from cua.asr import TranscriptEvent
from cua.baseline import Agent


def ev(t, utt=2, rev=1, final=False):
    return TranscriptEvent(utt, rev, t, final, 0)


def test_shared_rule():
    assert not text.supersedes("Yeah.") and not text.supersedes("Okay.") and not text.supersedes("")
    assert text.supersedes("click cancel") and text.supersedes("stop") and text.supersedes("type hello")


def test_sequential_ignores_noise_but_not_a_new_command():
    async def run(events):
        q = asyncio.Queue()
        for e in events:
            q.put_nowait(e)
        fake = SimpleNamespace(_q=q)
        return Agent.drain_newer(fake, ev("click save", utt=1, final=True))
    assert asyncio.run(run([ev("Yeah."), ev("Okay.", rev=2)])) == []
    assert [e.text for e in asyncio.run(run([ev("Yeah."), ev("click cancel", rev=2)]))] == ["click cancel"]
    assert [e.text for e in asyncio.run(run([ev("stop")]))] == ["stop"]


def test_concurrent_ignores_noise_and_cancels_on_a_new_command():
    from test_concurrent import ev as cev, results, world

    async def main(second):
        ui, ctx, orch = world(delay=0.6)
        orch.feed(cev(1, 1, "click save", final=True))
        await asyncio.sleep(0.2)
        orch.feed(cev(2, 1, second))
        if second != "Yeah.":
            orch.feed(cev(2, 2, second, final=True))
        await results(orch, 1 if second == "Yeah." else 2)
        ctx.capture.stop()
        return [t for t, _ in ctx.executor.clicks]
    assert asyncio.run(main("Yeah.")) == ["Save"]
    assert asyncio.run(main("click blue")) == ["Blue"]
