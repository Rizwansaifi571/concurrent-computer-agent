"""Controlled-latency test: both architectures with the model replaced by a stand-in. No Gemini calls.

    python bench/controlled.py                 # click, type, scroll, moved, correction x 3 voices x 2
    python bench/controlled.py --resume        # continue after a crash; never repeats a trial

Only the model changes. Speech (the same replayed audio), screen capture, every check (policy,
stale and moved-target rules, ROI diff, name check under the point) and the real mouse and
keyboard input stay as in bench-v1, through the same harness (run_bench.Bench) and the same
oracle (trials.judge).

The stand-in:
- waits a delay drawn, with a fixed seed, from the successful first-call Gemini times in
  bench-v1 (both architectures pooled). One delay per (case, repeat) pair: both architectures,
  and every call inside the trial (speculative, final, re-infer), get the same delay;
- then returns the case's correct action, with the button position from the moment ITS frame
  was captured (the test app's own "moved" events say when a button moved). So in a moved case an
  answer based on a frame from before the move points at the old place, as a real model's would;
- is cancellable like a real call, sends no request and reports no tokens.

MOVES THE REAL MOUSE AND TYPES, only into our own topmost test window. Do not touch the mouse or
keyboard while it runs. Emergency stop: Ctrl+Alt+X, or the mouse into the top-left corner.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import datetime as dt
import hashlib
import json
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))

from cua.llm import PlanResult  # noqa: E402
from cua.protocol import ModelAction  # noqa: E402

RESULTS = ROOT / "bench" / "results"
SOURCE = RESULTS / "bench-v1.jsonl"
CATS = ("click", "type", "scroll", "moved", "correction")
SEED = 20261226
SCROLL_NOTCHES = 5  # what Gemini returned for every scroll in bench-v1 (+5 down, -5 up)


# ---- pure parts (tested in tests/test_controlled.py) ----

def delay_pool(rows: list[dict]) -> list[float]:
    """G_ms of every bench-v1 trial whose first model call succeeded: an answer came back, with no
    503 retry and no re-infer (so G_ms is that first call alone). Both architectures, all cases."""
    return sorted(r["G_ms"] for r in rows
                  if r.get("type") == "trial" and r.get("G_ms") is not None and r.get("action")
                  and r.get("llm_tries") == 1 and not r.get("reinferred")
                  and r.get("code") not in ("TIMEOUT", "NETWORK", "SCHEMA_INVALID", "NO_ACTION")
                  and not str(r.get("code", "")).startswith("HTTP_"))


def draw_delays(plan: list[dict], pool: list[float], seed: int) -> dict[tuple[str, int], float]:
    """One delay per (case, repeat), drawn in plan order: both architectures of a pair share it."""
    rng = random.Random(seed)
    return {(cid, u["rep"]): rng.choice(pool) for u in plan for cid in u["cases"]}


def rects_at(base: dict[str, tuple], moves: list[dict], t_ns: int) -> dict[str, tuple]:
    """Control rectangles (screen l, t, r, b) as they were at t_ns: the positions read before the
    replay, updated by every "moved" event the test app logged at or before t_ns."""
    out = dict(base)
    for m in moves:
        if m["t_ns"] <= t_ns:
            out[m["target"]] = tuple(m["new"])
    return out


def _norm(rect: tuple, shot) -> tuple[int, int]:
    """Centre of a screen rectangle in model coordinates (0-999) on the shot (same rule as the fast path)."""
    l, t, r, b = rect
    return (min(999, max(0, int(((l + r) // 2 - shot.ox) * 1000 / shot.w))),
            min(999, max(0, int(((t + b) // 2 - shot.oy) * 1000 / shot.h))))


def correct_action(case: dict, rects: dict[str, tuple], shot) -> ModelAction:
    """The case's correct action, aimed with the given rectangles."""
    kind, val = next(iter(case["expect"].items()))
    if kind == "click":
        x, y = _norm(rects[val], shot)
        return ModelAction(action="click", x=x, y=y, target=str(val), conf=1.0)
    if kind == "text":  # act() types the spoken words in any case
        return ModelAction(action="type", text=str(val), target="Name", conf=1.0)
    if kind == "scroll":
        x, y = _norm(rects["Items"], shot)
        return ModelAction(action="scroll", x=x, y=y, scroll=SCROLL_NOTCHES if val == "down" else -SCROLL_NOTCHES,
                           target="Items", conf=1.0)
    raise ValueError(f"no stand-in answer for expect {case['expect']}")


async def wait_until(deadline_ns: int) -> None:
    """Sleep to a deadline more precisely than asyncio.sleep's ~15 ms timer on Windows: sleep most
    of it, then yield to the loop until the deadline (other tasks keep running)."""
    while (left := deadline_ns - time.perf_counter_ns()) > 20e6:
        await asyncio.sleep((left - 16e6) / 1e9)
    while time.perf_counter_ns() < deadline_ns:
        await asyncio.sleep(0)


class StandIn:
    """Stands in for llm.Planner: same attributes the agent and harness read, no requests."""

    def __init__(self):
        self.sent, self.sent_ns, self.n503, self.n429, self.quota = 0, [], 0, 0, None
        self.tok_in = self.tok_out = 0
        self.case: Optional[dict] = None     # set per trial by the harness
        self.delay_ms = 0.0
        self.base: dict[str, tuple] = {}     # control rectangles read before the replay
        self.moves: Callable[[], list[dict]] = lambda: []
        self.shots: dict[int, object] = {}   # id(jpeg) -> Shot, recorded when the agent takes a frame
        self.calls: list[dict] = []

    def new_trial(self, case: Optional[dict], delay_ms: float) -> None:
        self.case, self.delay_ms, self.shots, self.calls = case, delay_ms, {}, []

    async def plan(self, jpeg: bytes, instruction: str, trace: dict,
                   first: Optional[asyncio.Event] = None) -> PlanResult:
        t0 = time.perf_counter_ns()
        shot = self.shots.get(id(jpeg))
        if shot is None or self.case is None:  # warm-up, or a frame we did not see taken
            action, delay = ModelAction(action="noop", target="", conf=1.0), 0.0
        else:
            rects = rects_at(self.base, self.moves(), shot.frame.captured_ns)
            action, delay = correct_action(self.case, rects, shot), self.delay_ms
        call = {"instruction": instruction, "frame_ns": getattr(getattr(shot, "frame", None), "captured_ns", None),
                "action": action.model_dump(exclude_none=True), "delay_ms": delay, "t_start_ns": t0}
        self.calls.append(call)
        await wait_until(t0 + int(delay * 1e6))  # cancellable here, like a real call
        if first is not None:
            first.set()
        res = PlanResult(action=action, attempts=1, requests=0, detail="stand-in")
        res.t_done_ns = time.perf_counter_ns()
        res.total_ms = res.ttft_ms = round((res.t_done_ns - t0) / 1e6, 1)
        call["total_ms"] = res.total_ms
        return res

    async def plan_hedged(self, jpeg, instruction, trace, after_ms):
        raise RuntimeError("hedge is not part of the controlled test")

    async def aclose(self) -> None:
        pass


# ---- the run (real window, mouse and keyboard) ----

def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", default="controlled-v1")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--seed", type=int, default=SEED)
    p.add_argument("--resume", action="store_true")
    a = p.parse_args()

    import run_bench as rb  # real harness: DPI awareness, UI Automation, the test app
    from cua import baseline, concurrent, pipeline
    from cases import category, load_cases
    from trials import check_audio, load_manifest, make_plan, read_run, resume_mismatch

    cases = load_cases()
    by_id = {c["id"]: c for c in cases}
    ids = [c["id"] for c in cases if category(c["id"]) in CATS]
    problems = check_audio(ids, a.repeats, load_manifest())
    if problems:
        sys.exit("NOT STARTED:\n  " + "\n  ".join(problems))
    if _git("status", "--porcelain", "--untracked-files=no", "--", ".", ":(exclude)bench/results"):
        sys.exit("NOT STARTED: uncommitted changes to tracked files; the test needs a frozen commit")
    rows = [json.loads(line) for line in SOURCE.read_text(encoding="utf-8").splitlines() if line.strip()]
    pool = delay_pool([r for r in rows if r.get("type") == "trial"])
    plan = make_plan(ids, by_id, a.repeats, ("sequential", "concurrent"), a.seed)
    random.Random(a.seed).shuffle(plan)  # random case order too, not only which version goes first
    delays = draw_delays(plan, pool, a.seed)
    s = rb.Settings()
    header = {"type": "header", "name": a.name, "mode": "controlled", "commit": _git("rev-parse", "HEAD"),
              "tag": _git("describe", "--tags", "--exact-match") or None, "dirty": False,
              "settings": {k: str(v) for k, v in dataclasses.asdict(s).items()}, "seed": a.seed, "plan": plan,
              "n_trials": sum(len(u["cases"]) * len(u["order"]) for u in plan),
              "cases_sha": _sha(rb.CASES_FILE), "manifest_sha": _sha(rb.MANIFEST),
              "voices": {f"repeat {r}": load_manifest()[(f"v{r}", ids[0])]["voice"] for r in range(1, a.repeats + 1)},
              "delay_source": {"file": str(SOURCE.relative_to(ROOT)), "sha": _sha(SOURCE), "n": len(pool),
                               "median_ms": statistics.median(pool), "min_ms": pool[0], "max_ms": pool[-1]},
              "delays_ms": [[c, r, d] for (c, r), d in delays.items()],
              "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
              "power": rb.power_state(), "versions": rb.versions(), "cpu_count": rb.psutil.cpu_count(),
              "timing_note": "model replaced by a stand-in with bench-v1 call times; everything else real"}
    out = RESULTS / f"{a.name}.jsonl"
    old, done, interrupted = read_run(out)
    if old and not a.resume:
        sys.exit(f"{out} exists: use --resume to continue it, or a new --name")
    if a.resume:
        if not old:
            sys.exit(f"nothing to resume at {out}")
        bad = resume_mismatch(old, header)
        if bad:
            sys.exit(f"NOT RESUMED: {bad} changed since the run started. Discard this run and start a new one.")
        header = old
        with open(out, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "resume", "done": len(done), "interrupted": len(interrupted),
                                "wall": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}) + "\n")
    else:
        with open(out, "w", encoding="utf-8") as f:
            f.write(json.dumps(header) + "\n")

    si = StandIn()
    baseline.Planner = lambda settings, api_key, log: si  # the only change: no Gemini client
    real_take_shot = pipeline.take_shot

    async def take_shot(ctx, win):  # record which frame each image came from (harness only)
        shot, verdict = await real_take_shot(ctx, win)
        if shot is not None:
            si.shots[id(shot.jpeg)] = shot
        return shot, verdict
    baseline.take_shot = concurrent.take_shot = take_shot

    class Controlled(rb.Bench):
        def sync_ledger(self) -> None:  # no Gemini requests: the request ledger is not touched
            pass

        async def setup(self, case, fresh):
            status, events, mover = await super().setup(case, fresh)
            ex = self.agent.executor
            si.base = {c["name"]: c["rect"] for c in await ex.call(ex.visible_controls, self.win)}
            return status, events, mover

        async def trial(self, cid, rep, arch, order, fresh, orch):
            q = self.app.events

            def moves() -> list[dict]:  # peek, never take: the oracle drains the queue after the trial
                with q.mutex:
                    return [e for e in q.queue if e.get("ev") == "moved"]
            si.moves = moves
            si.new_trial(self.cases[cid], delays[(cid, rep)])
            row = await super().trial(cid, rep, arch, order, fresh, orch)
            row.update(standin_delay_ms=delays[(cid, rep)], standin_calls=si.calls)
            si.new_trial(None, 0.0)
            return row

    print(f"{header['n_trials']} trials, {len(done)} already done; no Gemini calls; results -> {out}\n"
          f"Do not touch the mouse or keyboard. Emergency stop: Ctrl+Alt+X or top-left corner.")
    ns = argparse.Namespace(rpm=10 ** 6, cap=10 ** 9, hedge=0, fast_path=False)
    bench = Controlled(ns, out, header, by_id)
    try:
        why = asyncio.run(bench.run(plan, done, interrupted))
    except KeyboardInterrupt:
        why = "interrupted by Ctrl+C"
    with open(out, "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "stop", "reason": why,
                            "wall": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}) + "\n")
    print(f"STOP: {why}")


if __name__ == "__main__":
    main()
