"""Milestone 3 benchmark: every case x both architectures x N repeats, against our own test app.

    python bench/run_bench.py --name bench-v1                      # 25 cases x 2 x 3 = 150 trials
    python bench/run_bench.py --name bench-v1 --resume             # continue; never repeats a trial
    python bench/run_bench.py --name pilot --cases c01_click_save,m01_moved_save,... --repeats 1 --allow-dirty
    python bench/run_bench.py --name opt-fastpath --cats click --arch concurrent --fast-path

Method (the same for both architectures):
- Inputs are the trimmed recordings (bench/audio/m3_trimmed, from bench/mark_speech_end.py). Speech
  end = replay start + your checked mark (marks.csv end_s). The replay feeds 50 ms chunks in real
  time, each at the start of its 50 ms, so audio reaches the agent up to 50 ms earlier than a mic.
- For each (case, repeat) both architectures run back to back; which goes first comes from a
  seeded RNG saved in the header. A case with "after <id>" (d02 confirm) runs straight after that
  case in the same architecture, with no reset.
- Moved buttons ("move <Button> end+300") move at speech end + 300 ms, timed from the replay start.
- The Observer thread runs only during concurrent trials and has a control list before the replay.
- CPU and RAM of this process are sampled at 10 Hz during each trial.
- Pacing, once before each unit (so never between d01 and its confirm d02): wait until (requests
  sent in the last 60 s) + worst case of the unit's trials, capped at --rpm, fits in --rpm. Refuses
  to start if one trial's worst case (10 requests, 20 hedged) is above --rpm.
- Request cap: stop cleanly before a trial if the milestone ledger + its worst case would pass --cap.
- Every trial is written as one JSON line the moment it ends. A trial that started but did not end
  (crash, Ctrl+C) is recorded as INTERRUPTED on resume and is not re-run. Resume refuses if the code,
  settings, cases, marks or plan changed: then the run must be discarded (BENCHMARKS.md rule).

MOVES THE REAL MOUSE AND TYPES, only into our own topmost test window. Do not touch the mouse or
keyboard while it runs. Emergency stop: Ctrl+Alt+X, or the mouse into the top-left corner.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import datetime as dt
import hashlib
import importlib.metadata as md
import json
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))

from cua.winapi import set_dpi_awareness  # noqa: E402

set_dpi_awareness()  # before uiautomation / capture imports

import psutil  # noqa: E402
import uiautomation as auto  # noqa: E402

from cua import winapi  # noqa: E402
from cua.baseline import Agent, run_command  # noqa: E402
from cua.concurrent import MAX_SPEC, Observer, Orchestrator  # noqa: E402
from cua.config import Settings  # noqa: E402
from cua.events import EventLog, now_ns  # noqa: E402
from cua.execute import Executor, TargetWindow  # noqa: E402
from cua.pipeline import ms  # noqa: E402

import ledger  # noqa: E402
from cases import CASES_FILE, category, load_cases  # noqa: E402
from mark_speech_end import KEEP_AFTER_S, MARKS, TRIM_DIR, load_marks, read_wav  # noqa: E402
from run_m1_e2e import focus_text_box, run_concurrent  # noqa: E402
from test_app import TestApp  # noqa: E402
from trials import (can_start, check_rpm, judge, landing, make_plan, read_run, resume_mismatch,  # noqa: E402
                    run_unit, unit_need)

RESULTS = ROOT / "bench" / "results"
SETTLE_S = 0.6        # after setup, before the replay (both architectures)
LATE_EVENTS_S = 1.0   # after the command, for late UI events
MOVE_AFTER_END_S = 0.3
PACKAGES = ("google-genai", "httpx2", "moonshine-voice", "windows-capture", "uiautomation", "pydantic",
            "numpy", "opencv-python", "psutil", "PySide6-Essentials", "PyYAML", "sounddevice")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def power_state() -> dict:
    b = psutil.sensors_battery()
    scheme = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True).stdout.strip()
    return {"plugged": None if b is None else b.power_plugged, "battery_pct": None if b is None else b.percent,
            "power_scheme": scheme.split("(")[-1].rstrip(")") if "(" in scheme else scheme}


def versions() -> dict:
    out = {"python": platform.python_version(), "os": platform.platform()}
    for p in PACKAGES:
        try:
            out[p] = md.version(p)
        except md.PackageNotFoundError:
            out[p] = None
    return out


def per_trial_reserve(s: Settings) -> int:
    """Worst case for one trial: speculation + final + one re-infer, each with one 503 retry (x2 hedged)."""
    return (MAX_SPEC + 2) * (1 + s.retries_on_503) * (2 if s.hedge_after_ms else 1)


class Sampler(threading.Thread):
    """CPU (% of one core) and RSS of this process at 10 Hz."""

    def __init__(self):
        super().__init__(daemon=True, name="sampler")
        self.proc = psutil.Process()
        self.proc.cpu_percent(None)
        self.cpu: list[float] = []
        self.rss: list[float] = []
        self._halt = threading.Event()

    def run(self) -> None:
        while not self._halt.wait(0.1):
            self.cpu.append(self.proc.cpu_percent(None))
            self.rss.append(self.proc.memory_info().rss / 2 ** 20)

    def stop(self) -> dict:
        self._halt.set()
        self.join(1)
        n = len(self.cpu)
        return {"n": n, "cpu_mean_pct": round(sum(self.cpu) / n, 1) if n else None,
                "cpu_max_pct": max(self.cpu) if n else None, "rss_max_mb": round(max(self.rss), 1) if n else None,
                "cpu_pct": [round(c) for c in self.cpu], "rss_mb": [round(r) for r in self.rss]}


def check_inputs(case_ids: list[str], audio_dir: Path, allow_unchecked: bool) -> list[str]:
    """Problems that stop the run before it starts: missing or unchecked marks, stale trims."""
    marks, problems = load_marks(), []
    for cid in case_ids:
        m, wav, orig = marks.get(cid), audio_dir / f"{cid}.wav", MARKS.parent / f"{cid}.wav"
        if not orig.exists():
            problems.append(f"{cid}: recording missing ({orig})")
            continue
        if not m:
            problems.append(f"{cid}: no row in {MARKS} (run bench/mark_speech_end.py)")
            continue
        if not allow_unchecked and m.get("checked", "").strip().lower() != "yes":
            problems.append(f"{cid}: mark not checked (set checked=yes in {MARKS.name} after review)")
        if not wav.exists():
            problems.append(f"{cid}: trimmed WAV missing (run bench/mark_speech_end.py)")
            continue
        x, sr = read_wav(wav)
        full = float(m["duration_s"])
        want = min(full, float(m["end_s"]) + KEEP_AFTER_S)
        if abs(len(x) / sr - want) > 0.002:
            problems.append(f"{cid}: trimmed WAV is {len(x) / sr:.3f} s, marks say {want:.3f} s (re-run marking)")
    return problems


class Bench:
    def __init__(self, a: argparse.Namespace, out: Path, header: dict, cases: dict[str, dict]):
        self.a, self.out, self.header, self.cases = a, out, header, cases
        self.marks = load_marks()
        self.ledgered = 0   # planner.sent already written to the ledger

    def write(self, row: dict) -> None:
        with open(self.out, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")

    def sync_ledger(self) -> None:
        n = self.agent.planner.sent - self.ledgered
        ledger.add("run_bench", self.header["name"], n)
        self.ledgered += n

    async def pace(self, need: int) -> float:
        """Wait (same rule for both architectures) until requests in the last 60 s + need fit --rpm.
        need <= rpm (unit_need), so this always finishes."""
        t0 = time.monotonic()
        while not can_start(self.agent.planner.sent_ns, now_ns(), need, self.a.rpm):
            await asyncio.sleep(0.5)
        return round(time.monotonic() - t0, 2)

    async def setup(self, case: dict, fresh: bool) -> tuple[str, list[dict], str | None]:
        """Reset (unless this case runs after another) and apply the case setup.
        Returns (status 'ok' or a problem, setup events, button to move at speech end + 300 ms)."""
        app, mover = self.app, None
        if fresh:
            app.reset()
            self.agent.pending_confirm = None
        for s in case["setup"]:
            if s == "focus Name":
                r = await focus_text_box(self.agent, self.win, tuple(self.info["entry_center"]))
                if r != "ok":
                    return r, app.drain(), None
            elif s.startswith("move "):
                _, button, when = s.split()
                if when != "end+300":
                    return f"unsupported move timing {when}", app.drain(), None
                mover = button
            elif s.startswith("after "):
                pass
            else:
                app.send(s)
        await asyncio.sleep(SETTLE_S)
        return "ok", app.drain(), mover

    def hook_replay(self, end_s: float, mover: str | None, box: dict) -> None:
        """Wrap replay_wav (harness only, identical for both architectures) to learn the replay start
        and, for moved-button cases, move the button at speech end + 300 ms."""
        orig = self.orig_replay

        def hooked(path, *args, **kw):
            info = orig(path, *args, **kw)
            box["info"] = info
            if mover:
                threading.Thread(target=self._mover, args=(info, end_s, mover, box), daemon=True).start()
            return info
        self.agent.listener.replay_wav = hooked

    def _mover(self, info, end_s: float, button: str, box: dict) -> None:
        while not info.t0_ns:
            time.sleep(0.001)
        target = info.t0_ns + int((end_s + MOVE_AFTER_END_S) * 1e9)
        while (left := target - time.perf_counter_ns()) > 2e6:
            time.sleep(left / 2e9)
        while time.perf_counter_ns() < target:
            pass
        box["t_move_target_ns"] = target
        box["t_move_sent_ns"] = time.perf_counter_ns()
        self.app.send(f"move {button} 0")

    async def trial(self, cid: str, rep: int, arch: str, order: int, fresh: bool, orch) -> dict:
        case, agent, mark = self.cases[cid], self.agent, self.marks[cid]
        end_s = float(mark["end_s"])
        wav = Path(self.a.audio_dir) / f"{cid}.wav"
        status, setup_events, mover = await self.setup(case, fresh)
        base = {"type": "trial", "run": self.header["name"], "case": cid, "cat": category(cid), "rep": rep,
                "arch": arch, "order": order, "say": case["say"], "expect": case["expect"],
                "wall": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
                "mark_end_s": end_s, "plugged": getattr(psutil.sensors_battery(), "power_plugged", None)}
        if status != "ok":
            return {**base, "status": "SETUP_FAILED", "code": status, "correct": False, "setup_events": setup_events}
        names_wait_ms = None
        if orch is not None:  # the Observer must have a control list before the replay starts
            t0 = time.monotonic()
            while not orch.names() and time.monotonic() - t0 < 3:
                await asyncio.sleep(0.02)
            names_wait_ms = round((time.monotonic() - t0) * 1000)
        pend = agent.pending_confirm
        box: dict = {}
        self.hook_replay(end_s, mover, box)
        sent0, n503_0 = agent.planner.sent, agent.planner.n503
        tok0 = (agent.planner.tok_in, agent.planner.tok_out)
        sampler = Sampler()
        sampler.start()
        home = winapi.cursor_pos()
        n0 = len(orch.results) if orch is not None else 0
        extra: list[dict] = []
        try:
            if arch == "sequential":
                r = await run_command(agent, wav, self.win, cid)
            else:
                r = await run_concurrent(agent, orch, wav, cid)
                # A split utterance can leave a second command running: let it finish inside this
                # trial so its action is judged here, and record it.
                busy = [u.final_task for u in orch.utts.values() if u.final_task and not u.final_task.done()]
                if busy:
                    await asyncio.wait(busy, timeout=10)
                extra = [{k: x.get(k) for k in ("transcript", "status", "code", "action")}
                         for x in orch.results[n0 + 1:]]
        finally:
            agent.listener.replay_wav = self.orig_replay
        await asyncio.sleep(LATE_EVENTS_S)
        cpu = sampler.stop()
        events = self.app.drain()
        winapi.restore_cursor(*home)
        leftover = []  # transcript events nobody consumed: a second utterance means the speech was split
        while not agent._q.empty():
            ev = agent._q.get_nowait()
            leftover.append({"text": ev.text, "final": ev.final})
        info = box.get("info")
        t0 = info.t0_ns if info else None
        se = t0 + int(end_s * 1e9) if t0 else None
        moved = next((e for e in events if e["ev"] == "moved"), None)
        j = judge(case, setup_events, events)
        r = {k: v for k, v in r.items() if k not in ("case", "arch")}
        row = {**base, **r, **j, "setup_events": setup_events, "events": events,
               "t_replay_start_ns": t0, "speech_end_ns": se, "speech_end_energy_ns": r.get("speech_end_est_ns"),
               "F_ms": ms(se, r.get("t_final_ns")), "S_ms": ms(se, r.get("t_call_used_ns")),
               "E2E_ms": ms(se, r.get("t_exec_done_ns")) if r.get("status") == "EXECUTED" else None,
               "E2E_ui_ms": ms(se, j["t_first_ui_event_ns"]),
               "api_requests": agent.planner.sent - sent0, "n503": agent.planner.n503 - n503_0,
               "tok_in": agent.planner.tok_in - tok0[0], "tok_out": agent.planner.tok_out - tok0[1],
               "cpu": cpu, "names_wait_ms": names_wait_ms,
               "leftover_events": leftover, "extra_results": extra,
               "split_utterance": any(e["final"] for e in leftover) or bool(extra)}
        if mover:
            row.update(move_button=mover, t_move_target_ns=box.get("t_move_target_ns"),
                       t_move_sent_ns=box.get("t_move_sent_ns"), t_moved_ns=moved["t_ns"] if moved else None,
                       move_after_end_ms=ms(se, moved["t_ns"]) if moved else None,
                       move_landing=landing(moved["t_ns"] if moved else None, r))
        if "after " in " ".join(case["setup"]):
            row["confirm_gap_ms"] = ms(pend[1], r.get("t_final_ns")) if pend else None
            row["confirm_pending_at_start"] = pend is not None
        return row

    async def run(self, plan: list[dict], done: dict, interrupted: set) -> str:
        a = self.a
        s = dataclasses.replace(Settings(), hedge_after_ms=a.hedge or None, fast_path=a.fast_path)
        self.log = EventLog(ROOT / "logs" / "bench.jsonl", self.header["name"])
        self.app = TestApp()
        self.info = self.app.start()
        self.win = TargetWindow(self.info["hwnd"], self.info["pid"])
        self.agent = agent = Agent(s, self.log)
        agent.names_fn = lambda: agent.executor.visible_names(self.win)
        self.orig_replay = agent.listener.replay_wav
        reserve = per_trial_reserve(s)
        for key in sorted(interrupted):
            self.write({"type": "trial", "run": self.header["name"], "case": key[0], "rep": key[1],
                        "arch": key[2], "status": "INTERRUPTED", "code": "HARNESS_INTERRUPTED", "correct": False,
                        "note": "started but did not finish in an earlier session; kept, not re-run"})
            done[key] = {"status": "INTERRUPTED"}
        stop = "finished"
        try:
            await agent.start()
            await asyncio.sleep(0.5)
            if ledger.used() + 1 > a.cap:
                return "request cap reached before warm-up"
            await agent.warm(self.win)
            self.sync_ledger()
            for unit in plan:
                for order, arch in enumerate(unit["order"], 1):
                    todo = [c for c in unit["cases"] if (c, unit["rep"], arch) not in done]
                    if not todo:
                        continue
                    if len(todo) < len(unit["cases"]):  # a pair cut by an interruption: never re-run its first case
                        for c in todo:
                            row = {"type": "trial", "run": self.header["name"], "case": c, "rep": unit["rep"],
                                   "arch": arch, "status": "NOT_RUN", "code": "PAIR_INTERRUPTED", "correct": False}
                            self.write(row)
                            done[(c, unit["rep"], arch)] = row
                        continue
                    worst = reserve * len(todo)
                    if ledger.used() + worst > a.cap:
                        return f"request cap: {ledger.used()} used, next unit may need {worst}, cap {a.cap}"
                    observer = None
                    if arch == "concurrent":
                        observer = Observer(agent.capture, lambda: [c["name"] for c in Executor.visible_controls(self.win)],
                                            thread_init=auto.UIAutomationInitializerInThread)
                    st: dict = {"orch": None, "waited": None, "stop": None}
                    rep, need = unit["rep"], unit_need(reserve, len(todo), a.rpm)

                    async def pace() -> None:  # once per unit: never between d01 and its confirm d02
                        st["waited"] = await self.pace(need)

                    async def run_one(i: int, cid: str, rep=rep, arch=arch, order=order, observer=observer, st=st) -> bool:
                        if agent.estop.check():
                            st["stop"] = f"EMERGENCY STOP: {agent.estop.reason}"
                            return False
                        self.write({"type": "start", "case": cid, "rep": rep, "arch": arch,
                                    "wall": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
                        if observer is not None and st["orch"] is None:  # names refresh during the setup settle
                            observer.start()
                            st["orch"] = Orchestrator(agent, self.win, lambda: observer.names)
                        row = await self.trial(cid, rep, arch, order, i == 0, st["orch"])
                        row["pace_wait_s"] = st["waited"] if i == 0 else 0.0
                        self.write(row)
                        done[(cid, rep, arch)] = row
                        self.sync_ledger()
                        print(f"{len(done):4}/{self.header['n_trials']} {cid:26} r{rep} {arch:10} "
                              f"{row.get('status')}/{row.get('code')} {'OK ' if row.get('correct') else 'BAD'} "
                              f"E2E={row.get('E2E_ms')} req={row.get('api_requests')} "
                              f"ledger={ledger.used()}", flush=True)
                        return True
                    try:
                        if not await run_unit(todo, pace, run_one):
                            return st["stop"]
                    finally:
                        if observer is not None and observer.is_alive():
                            observer.stop()
                            observer.join(1)
        except (KeyboardInterrupt, asyncio.CancelledError):
            stop = "interrupted by Ctrl+C"
        finally:
            self.sync_ledger()
            await agent.close()
            self.app.stop()
            self.log.close()
        return stop


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True, help="run name; results go to bench/results/<name>.jsonl")
    p.add_argument("--cases", default="", help="comma-separated ids (default: all)")
    p.add_argument("--cats", default="", help="comma-separated categories, e.g. click")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--arch", choices=["both", "sequential", "concurrent"], default="both")
    p.add_argument("--seed", type=int, default=20261225)
    p.add_argument("--hedge", type=int, default=0, metavar="MS", help="optional mode (concurrent only)")
    p.add_argument("--fast-path", action="store_true", help="optional mode (concurrent only)")
    p.add_argument("--rpm", type=int, default=30, help="pacing limit, requests per minute")
    p.add_argument("--cap", type=int, default=ledger.CAP, help="milestone request cap (ledger total)")
    p.add_argument("--account-tier", default="not recorded", help="your Gemini API tier, for the header")
    p.add_argument("--audio-dir", default=str(TRIM_DIR))
    p.add_argument("--resume", action="store_true")
    p.add_argument("--allow-dirty", action="store_true", help="pilot only: uncommitted code changes allowed")
    p.add_argument("--allow-unchecked", action="store_true", help="pilot only: marks not yet checked")
    a = p.parse_args()

    all_cases = load_cases()
    by_id = {c["id"]: c for c in all_cases}
    ids = [c["id"] for c in all_cases]
    if a.cases:
        want = set(a.cases.split(","))
        unknown = want - set(ids)
        if unknown:
            sys.exit(f"unknown case ids: {sorted(unknown)}")
        ids = [i for i in ids if i in want]
    if a.cats:
        ids = [i for i in ids if category(i) in a.cats.split(",")]
    arches = ("sequential", "concurrent") if a.arch == "both" else (a.arch,)
    mode = "main" if not (a.hedge or a.fast_path) else ("hedge" if a.hedge else "") + ("fastpath" if a.fast_path else "")
    if mode != "main" and "sequential" in arches:
        sys.exit("optional modes run on the concurrent architecture only (--arch concurrent)")
    rpm_problem = check_rpm(a.rpm, per_trial_reserve(
        dataclasses.replace(Settings(), hedge_after_ms=a.hedge or None, fast_path=a.fast_path)))
    if rpm_problem:
        sys.exit("NOT STARTED: " + rpm_problem)
    problems = check_inputs(ids, Path(a.audio_dir), a.allow_unchecked)
    if problems:
        sys.exit("NOT STARTED:\n  " + "\n  ".join(problems))
    dirty = bool(git("status", "--porcelain", "--untracked-files=no", "--", ".", ":(exclude)bench/results"))
    if dirty and not a.allow_dirty:
        sys.exit("NOT STARTED: uncommitted changes to tracked files; benchmark runs need a frozen commit")
    plan = make_plan(ids, by_id, a.repeats, arches, a.seed)
    s = dataclasses.replace(Settings(), hedge_after_ms=a.hedge or None, fast_path=a.fast_path)
    header = {"type": "header", "name": a.name, "mode": mode, "commit": git("rev-parse", "HEAD"),
              "tag": git("describe", "--tags", "--exact-match") or None, "dirty": dirty,
              "settings": {k: str(v) for k, v in dataclasses.asdict(s).items()}, "seed": a.seed, "plan": plan,
              "n_trials": sum(len(u["cases"]) * len(u["order"]) for u in plan),
              "cases_sha": sha(CASES_FILE), "marks_sha": sha(MARKS), "audio_dir": a.audio_dir,
              "rpm": a.rpm, "cap": a.cap, "account_tier": a.account_tier,
              "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
              "power": power_state(), "versions": versions(), "cpu_count": psutil.cpu_count(),
              "ledger_at_start": ledger.used(), "timing_note": "speech end = replay start + checked mark; "
              "action = SendInput returned; replay chunks reach the agent up to 50 ms earlier than a mic"}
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
        header = {**old, "ledger_at_start": ledger.used()}
        with open(out, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "resume", "wall": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                "done": len(done), "interrupted": len(interrupted), "power": power_state()}) + "\n")
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            f.write(json.dumps(header) + "\n")
    print(f"{header['n_trials']} trials, {len(done)} already done; ledger {ledger.used()}/{a.cap}; "
          f"results -> {out}\nDo not touch the mouse or keyboard. Emergency stop: Ctrl+Alt+X or top-left corner.")
    bench = Bench(a, out, header, by_id)
    try:
        why = asyncio.run(bench.run(plan, done, interrupted))
    except KeyboardInterrupt:
        why = "interrupted by Ctrl+C"
    with open(out, "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "stop", "reason": why, "ledger": ledger.used(),
                            "wall": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}) + "\n")
    print(f"STOP: {why}. ledger {ledger.used()}/{a.cap}")


if __name__ == "__main__":
    main()
