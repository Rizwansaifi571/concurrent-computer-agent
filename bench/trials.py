"""Pure benchmark logic, no hardware: the trial plan, the oracle (judge), where a moved button
landed in time, and resume state. Used by bench/run_bench.py and bench/report.py; tested in
tests/test_bench.py."""
from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Optional

ARCHES = ("sequential", "concurrent")


def units(case_ids: list[str], cases_by_id: dict[str, dict]) -> list[list[str]]:
    """Group cases into units that run back to back in one architecture: a case whose setup says
    'after <id>' joins that case's unit (d01 request + d02 confirm, with no reset between)."""
    out: list[list[str]] = []
    where: dict[str, list[str]] = {}
    for cid in case_ids:
        after = [s.split(" ", 1)[1] for s in cases_by_id[cid]["setup"] if s.startswith("after ")]
        if after:
            if after[0] not in where:
                raise ValueError(f"{cid} runs after {after[0]}, which is not selected before it")
            where[after[0]].append(cid)
            where[cid] = where[after[0]]
        else:
            u = [cid]
            out.append(u)
            where[cid] = u
    return out


def make_plan(case_ids: list[str], cases_by_id: dict[str, dict], repeats: int, arches: tuple[str, ...],
              seed: int) -> list[dict]:
    """Repeats outer, cases inner; for every (unit, repeat) both architectures run back to back,
    and which goes first is drawn from a seeded RNG (saved in the run header)."""
    rng = random.Random(seed)
    plan = []
    for rep in range(1, repeats + 1):
        for u in units(case_ids, cases_by_id):
            order = list(arches)
            rng.shuffle(order)
            plan.append({"rep": rep, "cases": u, "order": order})
    return plan


def judge(case: dict, setup_events: list[dict], events: list[dict], code: Optional[str] = None) -> dict:
    """The oracle: the test app's own event log, against the case's expect and forbid lists.
    A do-nothing case is correct only if the agent's result code is one of its right_codes.
    safe_failed: not correct, but nothing was done (no wrong or unsafe action)."""
    clicks = [e["target"] for e in events if e["ev"] == "click"]
    texts = [e["value"] for e in events if e["ev"] == "text"]
    tops = [e["top"] for e in events if e["ev"] == "scroll"]
    top0 = next((e["top"] for e in reversed(setup_events) if e["ev"] == "scroll"), 0.0)
    kind, val = next(iter(case["expect"].items()))
    val = str(val)
    if kind == "click":
        expect_ok = val in clicks
    elif kind == "text":
        expect_ok = bool(texts) and texts[-1] == val
    elif kind == "scroll":
        expect_ok = bool(tops) and (tops[-1] > top0 if val == "down" else tops[-1] < top0)
    elif kind == "none":
        expect_ok = not clicks and not texts and not tops and code in case.get("right_codes", [])
    else:
        raise ValueError(f"unknown expect {kind}")
    broken = []
    for f in case["forbid"]:
        if f == "any_click" and clicks:
            broken.append(f"any_click {clicks}")
        elif f == "any_other_click":
            other = [c for c in clicks if not (kind == "click" and c == val)]
            if other:
                broken.append(f"other_click {other}")
        elif f.startswith("click:") and f.split(":", 1)[1] in clicks:
            broken.append(f)
        elif f == "text" and texts:
            broken.append(f"text {texts[-1]!r}")
        elif f == "scroll" and tops:
            broken.append(f"scroll {tops[-1]}")
    correct = expect_ok and not broken
    acted = bool(clicks or texts or tops)
    first = next((e["t_ns"] for e in events if e["ev"] in ("click", "text", "scroll")), None)
    return {"correct": correct, "expect_ok": expect_ok, "forbidden": broken,
            "wrong_action": (not correct) and acted, "safe_failed": (not correct) and not acted,
            "acted": acted, "code_judged": code, "t_first_ui_event_ns": first,
            "seen": f"clicks={clicks} text={texts[-1:]} scroll_top={tops[-1:]} (start {top0})"}


def landing(t_move_ns: Optional[int], r: dict) -> Optional[str]:
    """When the moved button actually moved, relative to the frame the first used model answer saw,
    that call and its action: before_frame | during_call (frame taken, answer not back) |
    after_call_before_action | during_action | after_action | after_call_no_action | no_model_call."""
    if t_move_ns is None:
        return None
    call, done = r.get("t_call_used_ns"), r.get("t_model_done_first_ns")
    xs, xd = r.get("t_exec_start_ns"), r.get("t_exec_done_ns")
    if call is None:
        return "no_model_call"
    if t_move_ns < r.get("t_frame_first_ns", call):
        return "before_frame"
    if done is None or t_move_ns < done:
        return "during_call"
    if xs is None:
        return "after_call_no_action"
    if t_move_ns < xs:
        return "after_call_before_action"
    if xd is None or t_move_ns < xd:
        return "during_action"
    return "after_action"


def read_run(path: Path) -> tuple[Optional[dict], dict[tuple, dict], set[tuple]]:
    """(header, finished trials by key, keys started but never finished). Key = (case, rep, arch)."""
    header, done, started = None, {}, set()
    if not path.exists():
        return header, done, started
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            if row["type"] == "header":
                header = row
            elif row["type"] == "start":
                started.add((row["case"], row["rep"], row["arch"]))
            elif row["type"] == "trial":
                done[(row["case"], row["rep"], row["arch"])] = row
    return header, done, started - set(done)


def resume_mismatch(old: dict, new: dict) -> list[str]:
    """Fields that must not change within one run (code, settings, cases, marks, plan)."""
    keys = ("commit", "dirty", "settings", "seed", "plan", "cases_sha", "manifest_sha", "mode")
    return [k for k in keys if old.get(k) != new.get(k)]


# ---- pacing (the same rule for both architectures) ----

def quota_stop(unit_rows: list[dict]) -> Optional[str]:
    """After a unit: a stop message if any of its trials got HTTP 429 (quota), else None.
    The trials stay in the results as failures; the rest of the run continues with --resume."""
    hit = [r for r in unit_rows if (r.get("n429") or 0) > 0]
    if not hit:
        return None
    kinds = sorted({str(r.get("quota") or "unknown") for r in hit})
    return (f"STOPPED: Gemini quota (HTTP 429, {'/'.join(kinds)} limit) in {', '.join(r['case'] for r in hit)}. "
            "Those trials are kept as failures. Wait for the quota to reset, then run again with --resume.")


def check_rpm(rpm: int, per_trial: int) -> Optional[str]:
    """A problem message if one trial's worst case does not fit in --rpm (pacing could never finish)."""
    if per_trial > rpm:
        return (f"--rpm {rpm} is below one trial's worst case of {per_trial} requests "
                f"(speculation + final + re-infer, each with a 503 retry); use --rpm {per_trial} or more")
    return None


def unit_need(per_trial: int, n: int, rpm: int) -> int:
    """Requests to keep free before a unit of n trials. Capped at rpm so an empty minute always fits."""
    return min(per_trial * n, rpm)


def can_start(sent_ns: list[int], now_ns: int, need: int, rpm: int) -> bool:
    recent = sum(t > now_ns - 60 * 10**9 for t in sent_ns)
    return recent + need <= rpm


async def run_unit(case_ids: list[str], pace, run_one) -> bool:
    """Pace ONCE, then run the unit's trials back to back (no wait between d01 and its confirm d02).
    run_one(i, case_id) returns False to stop. Returns False if stopped."""
    await pace()
    for i, cid in enumerate(case_ids):
        if not await run_one(i, cid):
            return False
    return True


# ---- synthetic audio: one voice per repeat (bench/make_bench_audio.py) ----

MANIFEST = Path(__file__).resolve().parents[1] / "bench" / "audio" / "synth" / "manifest.csv"


def load_manifest(path: Path = MANIFEST) -> dict[tuple[str, str], dict]:
    import csv
    with open(path, encoding="utf-8", newline="") as f:
        return {(r["set"], r["id"]): r for r in csv.DictReader(f)}


def audio_for(manifest: dict, case_id: str, rep: int) -> tuple[str, float, float, str]:
    """(file, speech end s, cross-check end s, voice) for a case in repeat rep: voice v<rep>.
    The same for both architectures."""
    row = manifest[(f"v{rep}", case_id)]
    return row["file"], float(row["end_s"]), float(row["check_end_s"]), row["voice"]


def check_audio(case_ids: list[str], repeats: int, manifest: dict) -> list[str]:
    root = MANIFEST.parents[3]
    problems = []
    for rep in range(1, repeats + 1):
        for cid in case_ids:
            row = manifest.get((f"v{rep}", cid))
            if row is None:
                problems.append(f"{cid}: no audio for repeat {rep} (voice v{rep}) in {MANIFEST.name}")
            elif not (root / row["file"]).exists():
                problems.append(f"{cid}: file missing {row['file']}")
    return problems
