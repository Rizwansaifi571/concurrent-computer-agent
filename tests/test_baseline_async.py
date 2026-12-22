"""A6: finishing a command must not block the asyncio loop while the WAV replay ends."""
import asyncio
import threading
from types import SimpleNamespace

from cua.baseline import _finish


def test_finish_does_not_block_the_event_loop():
    async def main():
        info = SimpleNamespace(done=threading.Event(), speech_end_ns=1_000_000_000)
        agent = SimpleNamespace(log=SimpleNamespace(emit=lambda *a, **k: None))
        threading.Timer(0.3, info.done.set).start()
        ticks = 0

        async def ticker():
            nonlocal ticks
            while not info.done.is_set():
                ticks += 1
                await asyncio.sleep(0.01)

        t = asyncio.create_task(ticker())
        r = await _finish(agent, {"case": "x", "t_final_ns": 1_500_000_000}, info, {})
        await t
        return ticks, r

    ticks, r = asyncio.run(main())
    assert ticks >= 10          # the loop kept running during the 0.3 s wait
    assert r["F_est_ms"] == 500.0
