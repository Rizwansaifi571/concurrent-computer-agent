"""Benchmark logic and report code, on small MADE-UP data written only to pytest's tmp_path.
None of these numbers are results and none are saved under bench/results."""
import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
import report  # noqa: E402
from cases import load_cases  # noqa: E402
from mark_speech_end import KEEP_AFTER_S, estimate, trim  # noqa: E402
from trials import judge, landing, make_plan, read_run, resume_mismatch, units  # noqa: E402

CASES = {c["id"]: c for c in load_cases()}


def ev(kind, **kw):
    return {"ev": kind, "t_ns": kw.pop("t", 1), **kw}


# ---- plan ----

def test_d02_runs_in_the_same_unit_as_d01():
    u = units(list(CASES), CASES)
    assert ["d01_delete_request", "d02_delete_confirm"] in u
    assert len(u) == 24 and sum(map(len, u)) == 25


def test_plan_is_150_trials_and_reproducible_from_the_seed():
    p1 = make_plan(list(CASES), CASES, 3, ("sequential", "concurrent"), 7)
    assert sum(len(x["cases"]) * len(x["order"]) for x in p1) == 150
    assert p1 == make_plan(list(CASES), CASES, 3, ("sequential", "concurrent"), 7)
    firsts = {x["order"][0] for x in p1}
    assert firsts == {"sequential", "concurrent"}  # order really is randomised


# ---- oracle ----

def test_judge_click_and_forbidden_other_click():
    c = CASES["x01_red_no_blue"]
    assert judge(c, [], [ev("click", target="Blue")])["correct"]
    j = judge(c, [], [ev("click", target="Red"), ev("click", target="Blue")])
    assert not j["correct"] and j["wrong_action"] and "click:Red" in j["forbidden"]


def test_judge_text_uses_final_value_and_scroll_uses_setup_start():
    assert judge(CASES["t04_type_correction"], [], [ev("text", value="d"), ev("text", value="dog")])["correct"]
    up = CASES["s02_scroll_up"]
    setup = [ev("scroll", top=0.5)]
    assert judge(up, setup, [ev("scroll", top=0.45)])["correct"]
    assert not judge(up, setup, [ev("scroll", top=0.55)])["correct"]


def test_judge_none_expected():
    c = CASES["n03_disabled_submit"]
    assert judge(c, [], [])["correct"]
    j = judge(c, [], [ev("click", target="Submit")])
    assert not j["correct"] and j["wrong_action"]


def test_landing_classes():
    r = {"t_call_used_ns": 100, "t_model_done_first_ns": 200, "t_exec_start_ns": 300, "t_exec_done_ns": 310}
    assert [landing(t, r) for t in (50, 150, 250, 305, 400)] == [
        "before_call", "during_call", "after_call_before_action", "during_action", "after_action"]
    assert landing(None, r) is None
    assert landing(5, {}) == "no_model_call"


# ---- resume ----

def test_read_run_finds_interrupted_trials(tmp_path):
    p = tmp_path / "run.jsonl"
    rows = [{"type": "header", "commit": "a"}, {"type": "start", "case": "c1", "rep": 1, "arch": "sequential"},
            {"type": "trial", "case": "c1", "rep": 1, "arch": "sequential"},
            {"type": "start", "case": "c2", "rep": 1, "arch": "concurrent"}]
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    h, done, interrupted = read_run(p)
    assert h["commit"] == "a" and set(done) == {("c1", 1, "sequential")}
    assert interrupted == {("c2", 1, "concurrent")}
    assert resume_mismatch({"commit": "a"}, {"commit": "b"}) == ["commit"]


# ---- speech-end marks ----

def test_estimate_and_trim_keep_1_5_s():
    sr = 16000
    x = np.zeros(sr * 5, np.int16)
    x[sr * 1: int(sr * 2.2)] = (8000 * np.sin(np.arange(int(sr * 1.2)) / 3)).astype(np.int16)
    x[int(sr * 4.1)] = 3000  # a single click later must not count as speech
    onset, end = estimate(x, sr)
    assert abs(onset - 1.0) <= 0.02 and abs(end - 2.2) <= 0.02
    assert len(trim(x, sr, end)) == int(round((end + KEEP_AFTER_S) * sr))


# ---- report ----

def fake(case, rep, arch, e2e, correct=True, cat="click", **kw):
    return {"type": "trial", "case": case, "rep": rep, "arch": arch, "cat": cat, "expect": {"click": "Save"},
            "correct": correct, "wrong_action": False, "E2E_ms": e2e if correct else None, "status": "EXECUTED",
            "code": "OK", "api_requests": 1, "tok_in": 400, "tok_out": 20,
            "cpu": {"cpu_mean_pct": 10.0, "cpu_max_pct": 30.0, "rss_max_mb": 300.0}, **kw}


def test_percentile_with_failures_as_inf():
    assert report.pct([1, 2, 3, 4], 50) == 2
    assert report.pct([1, 2, math.inf, math.inf], 90) == math.inf


def test_pairs_and_case_bootstrap():
    trials = [fake("a", 1, "sequential", 2000), fake("a", 1, "concurrent", 1500),
              fake("b", 1, "sequential", 1800), fake("b", 1, "concurrent", 1700),
              fake("c", 1, "sequential", 1900), fake("c", 1, "concurrent", 0, correct=False, code="TIMEOUT")]
    diffs, both, one_failed = report.pairs(trials)
    assert diffs == {"a": [500], "b": [100]} and both == 2 and one_failed == 1
    point, lo, hi = report.bootstrap(diffs, n=2000)
    assert point == 300 and lo <= point <= hi and lo >= 100 and hi <= 500
    assert report.bootstrap(diffs, n=2000) == report.bootstrap(diffs, n=2000)  # fixed seed


def test_same_call_analysis_is_derived_from_measured_stages():
    t = fake("a", 1, "concurrent", 900, spec_used=True, F_ms=300, C_ms=20, G_ms=800, V_ms=10, X_ms=5)
    _, meas, der = report.same_call([t])
    assert meas == [900] and der == [1135]


def test_build_report_end_to_end(tmp_path):
    trials = [fake("a", r, a, 1000 + 100 * r + (300 if a == "sequential" else 0)) for r in (1, 2) for a in report.ARCH_ORDER]
    trials.append(fake("m", 1, "concurrent", 1200, cat="moved", move_button="Save", move_landing="during_call",
                       move_after_end_ms=310))
    trials.append(fake("n", 1, "sequential", 0, correct=False, status="NOOP", code="MODEL_NOOP", transcript="hm"))
    p = tmp_path / "made_up.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in [{"type": "header", "name": "made-up", "commit": "x"}] + trials),
                 encoding="utf-8")
    out = tmp_path / "made_up_report.md"
    text = report.build([p], out, 0.1, 0.4)
    assert "SAME-CALL ANALYSIS (derived, not measured)" in text and "MODEL_NOOP" in text
    assert "during_call" in text and out.exists()
    assert (tmp_path / "made_up_report_charts" / "cdf.png").stat().st_size > 1000
    assert (tmp_path / "made_up_report_charts" / "paired.png").stat().st_size > 1000
    assert not list((ROOT / "bench" / "results").glob("made_up*"))


# ---- scripts/try_live.py: request limit and dry run (fakes, no mic, no API) ----

def _try_live():
    import importlib.util
    spec = importlib.util.spec_from_file_location("try_live", ROOT / "scripts" / "try_live.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_live_request_limit_refuses_before_passing_it():
    import asyncio
    from types import SimpleNamespace
    tl = _try_live()
    calls = []

    async def plan(jpeg, instruction, trace, first=None):
        calls.append(instruction)
        planner.sent += 2  # worst case: a 503 and its retry
        return tl.PlanResult()
    planner = SimpleNamespace(sent=0, plan=plan)
    agent = SimpleNamespace(planner=planner, s=SimpleNamespace(retries_on_503=1))
    tl.limit_requests(agent, 5)
    results = [asyncio.run(agent.planner.plan(b"", f"c{i}", {})) for i in range(4)]
    assert calls == ["c0", "c1"] and planner.sent == 4  # a third call could reach 6 > 5
    assert [r.error for r in results[2:]] == ["REQUEST_LIMIT", "REQUEST_LIMIT"]


def test_live_dry_run_sends_no_input_and_keeps_policy():
    import asyncio
    from types import SimpleNamespace
    tl = _try_live()
    stop = SimpleNamespace(check=lambda: False, reason="")
    agent = SimpleNamespace(estop=stop, executor=SimpleNamespace(run=None))
    tl.dry_run(agent)
    env = SimpleNamespace(payload=SimpleNamespace(action="click", target="Save", text=None, keys=None), px=(1, 2))
    ok = asyncio.run(agent.executor.run(env, None, SimpleNamespace(ok=True, code="OK", reason="")))
    assert ok.status == "DRY_RUN" and "Save" in ok.reason
    no = asyncio.run(agent.executor.run(env, None, SimpleNamespace(ok=False, code="POLICY_DENY", reason="x")))
    assert no.status == "REJECTED" and no.code == "POLICY_DENY"
