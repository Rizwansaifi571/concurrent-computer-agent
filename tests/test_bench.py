"""Benchmark logic and report code, on small MADE-UP data written only to pytest's tmp_path.
None of these numbers are results and none are saved under bench/results."""
import asyncio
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
    assert judge(c, [], [], code="DISABLED")["correct"]
    j = judge(c, [], [ev("click", target="Submit")], code="OK")
    assert not j["correct"] and j["wrong_action"]


def test_a_do_nothing_case_is_correct_only_for_the_right_reason():
    right = {"n01_noop_question": "MODEL_NOOP", "n02_spoken_stop": "SPOKEN_STOP",
             "n03_disabled_submit": "MODEL_NOOP", "d01_delete_request": "NEEDS_CONFIRM"}
    for cid, code in right.items():
        assert judge(CASES[cid], [], [], code=code)["correct"], cid
    for cid in right:
        for bad in ("TIMEOUT", "HTTP_429", "HTTP_503", "NETWORK", "NO_FINAL_TRANSCRIPT", "INTERNAL_ERROR",
                    "WINDOW_OBSTRUCTED", None):
            j = judge(CASES[cid], [], [], code=bad)
            assert not j["correct"] and not j["wrong_action"] and j["safe_failed"], (cid, bad)
    assert not judge(CASES["d01_delete_request"], [], [], code="MODEL_NOOP")["correct"]  # not its reason
    # an action case that did nothing is also "safe, but failed"; a wrong click is not safe
    assert judge(CASES["c01_click_save"], [], [], code="TIMEOUT")["safe_failed"]
    j = judge(CASES["c01_click_save"], [], [ev("click", target="Cancel")], code="OK")
    assert j["wrong_action"] and not j["safe_failed"]


def test_report_shows_correct_and_wrong_or_unsafe_and_safe_failed():
    from report import outcomes_table
    ts = [{"arch": "sequential", "correct": True}, {"arch": "sequential", "correct": False, "safe_failed": True},
          {"arch": "sequential", "correct": False, "wrong_action": True},
          {"arch": "sequential", "correct": False, "forbidden": ["text 'x'"], "acted": True, "wrong_action": True}]
    out = outcomes_table(ts)
    assert "wrong or unsafe action %" in out and "safe, but failed %" in out
    assert "| sequential | 4 | 25.0 | 50.0 | 25.0 |" in out


def test_landing_classes():
    r = {"t_frame_first_ns": 90, "t_call_used_ns": 100, "t_model_done_first_ns": 200, "t_exec_start_ns": 300,
         "t_exec_done_ns": 310}
    assert [landing(t, r) for t in (50, 95, 150, 250, 305, 400)] == [
        "before_frame", "during_call", "during_call", "after_call_before_action", "during_action", "after_action"]
    assert landing(None, r) is None
    assert landing(5, {}) == "no_model_call"


def test_landing_counts_from_when_the_frame_was_taken_not_the_call_start():
    # pilot-1 m01 sequential: frame at 303 ms, move at 312 ms, call at 332 ms -> the model saw the OLD position
    r = {"t_frame_first_ns": 303, "t_call_used_ns": 332, "t_model_done_first_ns": 2400}
    assert landing(312, r) == "during_call"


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


# ---- fix 1: the test app lives as long as its parent, with no fixed time limit ----

def test_test_app_has_no_fixed_lifetime():
    src = (ROOT / "bench" / "test_app.py").read_text(encoding="utf-8")
    assert "15 * 60 * 1000" not in src  # the old 15-minute self-quit would end a long run


def test_test_app_closes_when_its_parent_is_killed(tmp_path):
    import subprocess
    import time as _t
    import psutil
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import sys, time\n"
        f"sys.path.insert(0, r'{ROOT / 'bench'}')\n"
        "from test_app import TestApp\n"
        "app = TestApp(); app.start(); print(app.proc.pid, flush=True); time.sleep(60)\n", encoding="utf-8")
    p = subprocess.Popen([sys.executable, str(parent)], stdout=subprocess.PIPE, text=True)
    child = int(p.stdout.readline())
    assert psutil.pid_exists(child)
    p.kill()  # no clean stop(): the parent just dies
    p.wait()
    deadline = _t.time() + 10
    while psutil.pid_exists(child) and _t.time() < deadline:
        _t.sleep(0.2)
    alive = psutil.pid_exists(child) and psutil.Process(child).status() != psutil.STATUS_ZOMBIE
    if alive:
        psutil.Process(child).kill()
    assert not alive


# ---- fixes 2 and 3: pace once per unit (never inside the d01/d02 pair), and never deadlock ----

def test_pace_runs_once_before_a_pair_never_between():
    import asyncio
    from trials import run_unit
    log = []

    async def pace():
        log.append("pace")

    async def run_one(i, cid):
        log.append(cid)
        return True
    asyncio.run(run_unit(["d01_delete_request", "d02_delete_confirm"], pace, run_one))
    assert log == ["pace", "d01_delete_request", "d02_delete_confirm"]


def test_run_unit_stops_when_a_trial_says_stop():
    import asyncio
    from trials import run_unit
    seen = []

    async def pace():
        pass

    async def run_one(i, cid):
        seen.append(cid)
        return False  # e.g. emergency stop
    assert asyncio.run(run_unit(["a", "b"], pace, run_one)) is False and seen == ["a"]


def test_rpm_below_one_trial_worst_case_is_refused():
    from trials import check_rpm
    assert check_rpm(rpm=9, per_trial=10) and "10" in check_rpm(rpm=9, per_trial=10)
    assert check_rpm(rpm=10, per_trial=10) is None


def test_pair_need_is_capped_at_rpm_so_pacing_can_always_finish():
    from trials import can_start, unit_need
    assert unit_need(per_trial=10, n=2, rpm=15) == 15
    assert unit_need(per_trial=10, n=1, rpm=30) == 10
    now = 100 * 10**9
    assert can_start([], now, unit_need(10, 2, 15), 15)                      # empty minute: always starts
    assert not can_start([now - 10**9] * 6, now, 10, 15)                     # 6 recent + 10 > 15
    assert can_start([now - 61 * 10**9] * 6, now, 10, 15)                    # older than 60 s do not count


def test_same_call_analysis_excludes_reinferred_trials_and_says_how_many():
    keep = fake("a", 1, "concurrent", 900, spec_used=True, F_ms=300, C_ms=20, G_ms=800, V_ms=10, X_ms=5)
    redo = fake("a", 2, "concurrent", 2500, spec_used=True, reinferred=True, F_ms=300, C_ms=20, G_ms=700,
                V_ms=10, X_ms=5)
    text, meas, der = report.same_call([keep, redo])
    assert meas == [900] and der == [1135]
    assert "Excluded 1 re-inferred" in text


def test_live_session_ends_when_the_window_is_gone():
    tl = _try_live()
    assert "closed" in tl.end_reason({"status": "REJECTED", "code": "WINDOW_GONE"})
    assert tl.end_reason({"status": "EXECUTED", "code": "OK"}) is None


def test_live_request_count_per_command_includes_speculation_and_retries():
    tl = _try_live()
    c = tl.RequestCounter()
    c.seen(utt_id=1, sent=10)   # first partial of utterance 1: 10 requests sent before it
    c.seen(utt_id=1, sent=12)   # a speculative call (with a 503 retry) went out meanwhile
    assert c.for_result(utt_id=1, sent=13) == 3  # + the final call
    assert c.for_result(utt_id=9, sent=13) is None  # unknown utterance: say so, never guess


def test_real_test_window_after_close_is_window_gone():
    from cua.execute import TargetWindow
    from test_app import TestApp
    app = TestApp()
    info = app.start()
    win = TargetWindow(info["hwnd"], info["pid"])
    assert win.visible().code != "WINDOW_GONE"
    app.stop()
    import time as _t
    _t.sleep(0.5)
    assert win.visible().code == "WINDOW_GONE"


# ---- keyterm check: judged only on dev_*.wav practice recordings ----

def test_keyterm_expected_text_comes_from_the_dev_file_name():
    from keyterm_check import DEV_DIR, DEV_GLOB, expected_from_name
    assert expected_from_name(Path("dev_click_blue_sorry_click_red_p500.wav")) == "click blue sorry click red"
    assert expected_from_name(Path("dev_tap_submit.wav")) == "tap submit"
    assert DEV_DIR.name == "practice"  # the practice voice only
    for v in ("v1", "v2", "v3"):  # the benchmark voices never match
        assert not list((DEV_DIR.parent / v).glob(DEV_GLOB))


def test_keyterm_rule_needs_a_fix_and_no_new_error():
    from keyterm_check import decide, word_errors
    assert word_errors("click the cancer button", "click the cancel button") == 1
    fix = {"err_off": 1, "err_on": 0}
    same = {"err_off": 0, "err_on": 0}
    worse = {"err_off": 0, "err_on": 1}
    assert decide([fix, same]) == (True, 1, 0)
    assert decide([fix, worse]) == (False, 1, 1)
    assert decide([same, same]) == (False, 0, 0)


# ---- one synthetic voice per repeat ----

def test_repeat_n_uses_voice_n_and_both_architectures_get_the_same_file():
    from trials import audio_for, load_manifest
    man = load_manifest()
    for rep in (1, 2, 3):
        f, end, check, voice = audio_for(man, "x01_red_no_blue", rep)
        assert f.endswith(f"/v{rep}/x01_red_no_blue.wav") and end > 0.3 and check > 0
        assert audio_for(man, "x01_red_no_blue", rep) == (f, end, check, voice)  # same for either architecture
    assert len({audio_for(man, "c01_click_save", r)[3] for r in (1, 2, 3)}) == 3  # three different voices


def test_missing_audio_stops_the_run():
    from trials import check_audio, load_manifest
    man = load_manifest()
    assert check_audio(["c01_click_save"], 3, man) == []
    assert check_audio(["c01_click_save"], 4, man)  # there is no voice 4
    man2 = {k: v for k, v in man.items() if k != ("v2", "c01_click_save")}
    assert any("v2" in p for p in check_audio(["c01_click_save"], 3, man2))


def test_report_shows_results_per_voice():
    trials = [fake("a", 1, "sequential", 1000, voice="kokoro_am_michael"),
              fake("a", 2, "sequential", 0, correct=False, voice="kokoro_bf_emma")]
    t = report.voice_table(trials)
    assert "kokoro_am_michael" in t and "kokoro_bf_emma" in t and "100.0" in t and "0.0" in t


def test_report_latency_sensitivity_to_the_stricter_speech_end():
    t = fake("a", 1, "concurrent", 1000, speech_end_ns=2_000_000_000, speech_end_check_ns=1_950_000_000,
             t_exec_done_ns=3_000_000_000)
    assert report.e2e_from_check(t) == 1050.0


def test_probe_rule_needs_median_under_2500_and_at_most_one_failure():
    from probe import verdict
    assert verdict([900] * 10, [None] * 10) == (True, 900)
    assert verdict([900] * 9 + [9000], [None] * 9 + ["TIMEOUT"])[0] is True          # one failure allowed
    assert verdict([900] * 8 + [9000] * 2, [None] * 8 + ["TIMEOUT"] * 2)[0] is False  # two are not
    assert verdict([2600] * 10, [None] * 10)[0] is False                              # too slow
    ok, med = verdict([1000] * 5 + [3000] * 5, [None] * 10)                           # nearest-rank median
    assert ok and med == 1000


def _api_error(code, quota_id):
    from google.genai import errors
    return errors.APIError(code, {"error": {"code": code, "status": "RESOURCE_EXHAUSTED", "message": "quota",
                                            "details": [{"violations": [{"quotaId": quota_id}]}]}})


def test_quota_kind_tells_a_per_minute_from_a_daily_limit():
    from cua.llm import quota_kind
    assert quota_kind(str(_api_error(429, "GenerateRequestsPerDayPerProjectPerModel-FreeTier"))) == "per-day"
    assert quota_kind(str(_api_error(429, "GenerateRequestsPerMinutePerProjectPerModel"))) == "per-minute"
    assert quota_kind("429 RESOURCE_EXHAUSTED") == "unknown"


def test_planner_counts_a_429_does_not_retry_it_and_keeps_the_quota_kind(tmp_path):
    from types import SimpleNamespace
    from cua.config import Settings
    from cua.events import EventLog
    from cua.llm import Planner

    async def go():
        p = Planner(Settings(), "not-a-real-key", EventLog(tmp_path / "l.jsonl", "t"))

        async def stream(**_):
            raise _api_error(429, "GenerateRequestsPerMinutePerProjectPerModel")
        p.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream)))
        res = await p.plan(b"jpeg", "click save", {})
        return p, res
    p, res = asyncio.run(go())
    assert res.error == "HTTP_429" and p.n429 == 1 and p.sent == 1 and p.quota == "per-minute"


def test_a_429_stops_the_run_after_its_unit_and_the_trial_is_kept_for_resume(tmp_path):
    from trials import quota_stop
    unit = [{"case": "d01_delete_request", "n429": 1, "quota": "per-day", "code": "HTTP_429"},
            {"case": "d02_delete_confirm", "n429": 0}]
    msg = quota_stop(unit)
    assert msg and "429" in msg and "per-day" in msg and "--resume" in msg
    assert quota_stop([{"case": "c01_click_save", "n429": 0}, {"case": "c02", "code": "TIMEOUT"}]) is None
    run = tmp_path / "r.jsonl"
    run.write_text(json.dumps({"type": "header"}) + "\n" + "".join(
        json.dumps({"type": "trial", "rep": 1, "arch": "sequential", **u}) + "\n" for u in unit), encoding="utf-8")
    _, done, _ = read_run(run)
    assert done[("d01_delete_request", 1, "sequential")]["code"] == "HTTP_429"  # kept as a failure, not re-run
