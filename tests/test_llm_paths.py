"""A7: Gemini adapter error paths with a fake client (no network, no API calls)."""
import asyncio
import dataclasses
from types import SimpleNamespace

import httpx2
from google.genai import errors

from cua.config import Settings
from cua.llm import Planner

OK_JSON = '{"action":"click","x":10,"y":20,"target":"Save","conf":0.9}'


class FakeLog:
    def __init__(self):
        self.events = []

    def emit(self, event, **kw):
        self.events.append((event, kw))


def err503():
    return errors.ServerError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})


def make(script, timeout_s=6.0):
    """script: list of steps per call; a step is an exception, a delay (float) or a JSON string."""
    s = dataclasses.replace(Settings(), call_timeout_s=timeout_s)
    log = FakeLog()
    p = Planner(s, "fake-key-for-tests", log)
    calls = []

    async def stream(**kw):
        step = script[len(calls)]
        calls.append(step)
        if isinstance(step, BaseException):
            raise step

        async def gen():
            if isinstance(step, float):
                await asyncio.sleep(step)
                yield SimpleNamespace(text=OK_JSON, usage_metadata=None)
            else:
                yield SimpleNamespace(text=step, usage_metadata=None)
        return gen()

    p.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream),
                                                   aclose=lambda: asyncio.sleep(0)))
    return p, log, calls


def run(p):
    return asyncio.run(p.plan(b"jpeg", "click save", {}))


def test_transport_error_exists():
    assert issubclass(httpx2.TransportError, Exception)
    assert issubclass(httpx2.ConnectError, httpx2.TransportError)


def test_503_then_success_retries_once_and_counts_in_latency():
    p, log, calls = make([err503(), OK_JSON])
    r = run(p)
    assert r.error is None and r.action.target == "Save" and r.attempts == 2 and len(calls) == 2
    assert [e for e, _ in log.events] == ["llm_retry"]


def test_503_twice_fails_after_one_retry():
    p, log, calls = make([err503(), err503(), OK_JSON])
    r = run(p)
    assert r.error == "HTTP_503" and r.attempts == 2 and len(calls) == 2


def test_other_http_error_is_not_retried():
    p, _, calls = make([errors.ClientError(429, {"error": {"code": 429, "message": "quota"}}), OK_JSON])
    r = run(p)
    assert r.error == "HTTP_429" and len(calls) == 1


def test_timeout():
    p, _, _ = make([5.0], timeout_s=0.2)
    r = run(p)
    assert r.error == "TIMEOUT" and r.action is None and r.total_ms < 1000


def test_network_error():
    p, _, _ = make([httpx2.ConnectError("connection refused")])
    r = run(p)
    assert r.error == "NETWORK" and r.action is None


def test_invalid_json_is_rejected():
    p, _, _ = make(['{"action":"click","x":10'])
    r = run(p)
    assert r.error == "SCHEMA_INVALID" and r.action is None


# ---- optional hedge mode (--hedge), off by default ----

def make_streams(script):
    """script: one (first_token_delay_s, rest_delay_s) per call, in call order."""
    p = Planner(Settings(), "fake-key-for-tests", FakeLog())
    calls, cancelled = [], []

    async def stream(**kw):
        i = len(calls)
        calls.append(i)
        d1, d2 = script[i]

        async def gen():
            try:
                await asyncio.sleep(d1)
                yield SimpleNamespace(text=OK_JSON[:10], usage_metadata=None)
                await asyncio.sleep(d2)
                yield SimpleNamespace(text=OK_JSON[10:], usage_metadata=None)
            except asyncio.CancelledError:
                cancelled.append(i)
                raise
        return gen()

    p.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream)))
    return p, calls, cancelled


def test_hedge_sends_duplicate_when_no_first_token_and_cancels_the_loser():
    p, calls, cancelled = make_streams([(2.0, 0.0), (0.05, 0.0)])
    r = asyncio.run(p.plan_hedged(b"jpeg", "click save", {}, after_ms=200))
    assert r.action.target == "Save" and r.hedged and r.requests == 2 and r.detail == "winner: duplicate"
    assert calls == [0, 1] and cancelled == [0] and r.total_ms < 1000


def test_no_hedge_when_first_token_arrives_in_time():
    p, calls, _ = make_streams([(0.05, 0.3), (0.05, 0.0)])
    r = asyncio.run(p.plan_hedged(b"jpeg", "click save", {}, after_ms=200))
    assert r.action.target == "Save" and not r.hedged and r.requests == 1 and calls == [0]
