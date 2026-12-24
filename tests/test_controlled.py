"""Controlled-latency stand-in (bench/controlled.py), on MADE-UP data and fake frames only.
No window, mouse, keyboard or Gemini call; nothing is written under bench/results."""
import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
import controlled as ct  # noqa: E402
from cua import pipeline  # noqa: E402
from cua.protocol import norm_to_px  # noqa: E402

BASE = {"Save": (100, 100, 220, 150), "Blue": (340, 170, 460, 220), "Items": (100, 300, 500, 500)}
SHOT_GEOM = dict(w=600, h=600, ox=50, oy=50)


def shot(t_ns=1000, jpeg=b"img"):
    return SimpleNamespace(frame=SimpleNamespace(captured_ns=t_ns), jpeg=jpeg, **SHOT_GEOM)


def centre_px(action, s):
    return norm_to_px(action.x, action.y, s.w, s.h, s.ox, s.oy)


def test_pool_keeps_only_successful_first_calls():
    rows = [{"type": "trial", "G_ms": 900.0, "action": {"action": "click"}, "llm_tries": 1, "code": "OK"},
            {"type": "trial", "G_ms": 800.0, "action": {"action": "noop"}, "llm_tries": 1, "code": "MODEL_NOOP"},
            {"type": "trial", "G_ms": 2000.0, "action": {"action": "click"}, "llm_tries": 2, "code": "OK"},  # 503 retry
            {"type": "trial", "G_ms": 700.0, "action": {"action": "click"}, "llm_tries": 1, "reinferred": True},
            {"type": "trial", "G_ms": 6000.0, "action": None, "llm_tries": 1, "code": "TIMEOUT"},
            {"type": "trial", "G_ms": 300.0, "action": None, "llm_tries": 1, "code": "HTTP_503"},
            {"type": "start", "G_ms": 1.0}]
    assert ct.delay_pool(rows) == [800.0, 900.0]


def test_both_versions_of_a_pair_get_one_delay_and_the_draw_is_reproducible():
    plan = [{"rep": 1, "cases": ["c01"], "order": ["sequential", "concurrent"]},
            {"rep": 2, "cases": ["c01"], "order": ["concurrent", "sequential"]}]
    pool = [500.0, 1000.0, 1500.0, 2000.0]
    d = ct.draw_delays(plan, pool, 7)
    assert set(d) == {("c01", 1), ("c01", 2)}  # one per pair, not per version
    assert d == ct.draw_delays(plan, pool, 7)
    assert all(v in pool for v in d.values())


def test_positions_follow_the_frame_time_not_the_answer_time():
    moves = [{"ev": "moved", "target": "Save", "t_ns": 5000, "new": [400, 100, 520, 150]}]
    assert ct.rects_at(BASE, moves, 4999)["Save"] == BASE["Save"]   # frame before the move: old place
    assert ct.rects_at(BASE, moves, 5000)["Save"] == (400, 100, 520, 150)
    assert ct.rects_at(BASE, moves, 4999) is not BASE and BASE["Save"] == (100, 100, 220, 150)


def test_correct_actions_aim_at_the_control_centre():
    s = shot()
    a = ct.correct_action({"expect": {"click": "Blue"}}, BASE, s)
    assert a.action == "click" and a.target == "Blue"
    x, y = centre_px(a, s)
    assert abs(x - 400) <= 1 and abs(y - 195) <= 1
    t = ct.correct_action({"expect": {"text": "hello world"}}, BASE, s)
    assert (t.action, t.text, t.target) == ("type", "hello world", "Name")
    up = ct.correct_action({"expect": {"scroll": "up"}}, BASE, s)
    down = ct.correct_action({"expect": {"scroll": "down"}}, BASE, s)
    assert (up.scroll, down.scroll) == (-5, 5) and down.target == "Items"
    assert abs(centre_px(down, s)[1] - 400) <= 1
    with pytest.raises(ValueError):
        ct.correct_action({"expect": {"none": True}}, BASE, s)


def test_stand_in_waits_the_delay_and_answers_with_its_own_frames_positions():
    si = ct.StandIn()
    si.base = BASE
    si.moves = lambda: [{"ev": "moved", "target": "Save", "t_ns": 2000, "new": [400, 100, 520, 150]}]
    si.new_trial({"expect": {"click": "Save"}}, 120.0)
    old, new = shot(1500, b"old"), shot(2500, b"new")
    si.shots = {id(old.jpeg): old, id(new.jpeg): new}

    async def go():
        first = asyncio.Event()
        t0 = time.perf_counter()
        r_old = await si.plan(old.jpeg, "click the save button", {}, first)
        took = (time.perf_counter() - t0) * 1000
        r_new = await si.plan(new.jpeg, "click the save button", {})
        return r_old, r_new, took, first.is_set()
    r_old, r_new, took, first = asyncio.run(go())
    assert 115 <= took <= 170 and first
    assert r_old.error is None and r_old.requests == 0 and abs(r_old.total_ms - 120) < 40
    assert abs(centre_px(r_old.action, old)[0] - 160) <= 1   # stale frame: old place
    assert abs(centre_px(r_new.action, new)[0] - 460) <= 1   # frame after the move: new place
    assert si.sent == 0 and si.sent_ns == [] and len(si.calls) == 2


def test_unknown_frame_or_no_case_is_an_instant_noop():
    si = ct.StandIn()
    r = asyncio.run(si.plan(b"warm", "noop: warm-up, return noop", {}))  # warm-up: no case yet
    assert r.action.action == "noop" and r.total_ms < 30
    si.new_trial({"expect": {"click": "Save"}}, 500.0)
    si.base = BASE
    r = asyncio.run(si.plan(b"never-taken", "click save", {}))
    assert r.action.action == "noop" and r.total_ms < 30


def test_stand_in_is_cancellable_like_a_real_call():
    si = ct.StandIn()
    si.base = BASE
    si.new_trial({"expect": {"click": "Save"}}, 2000.0)
    s = shot()
    si.shots = {id(s.jpeg): s}

    async def go():
        t = asyncio.create_task(si.plan(s.jpeg, "click save", {}))
        await asyncio.sleep(0.05)
        t.cancel()
        t0 = time.perf_counter()
        with pytest.raises(asyncio.CancelledError):
            await t
        return (time.perf_counter() - t0) * 1000
    assert asyncio.run(go()) < 50


def test_stand_in_answer_passes_through_the_real_pipeline_unchanged():
    """infer() (shared by both versions) calls the stand-in exactly as it calls Gemini."""
    si = ct.StandIn()
    si.base = BASE
    si.new_trial({"expect": {"click": "Blue"}}, 50.0)
    s = shot()
    si.shots = {id(s.jpeg): s}
    logged = []
    ctx = SimpleNamespace(requests=0, s=SimpleNamespace(hedge_after_ms=None), planner=si,
                          log=SimpleNamespace(emit=lambda *a, **k: logged.append((a, k))))
    res = asyncio.run(pipeline.infer(ctx, s, "click the blue button", {}, "final"))
    assert res.action.target == "Blue" and ctx.requests == 1 and logged[0][0] == ("llm_done",)


def test_stand_in_has_every_planner_attribute_the_harness_reads():
    si = ct.StandIn()
    for name in ("sent", "sent_ns", "n503", "n429", "quota", "tok_in", "tok_out", "plan", "plan_hedged", "aclose"):
        assert hasattr(si, name), name


def test_real_bench_v1_pool_is_usable():
    rows = [__import__("json").loads(x) for x in ct.SOURCE.read_text(encoding="utf-8").splitlines() if x.strip()]
    pool = ct.delay_pool(rows)
    assert len(pool) > 50 and all(0 < g < 6000 for g in pool)
