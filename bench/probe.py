"""Probe before the benchmark run: is the Gemini API fast enough right now to measure our code?

10 real calls, one after another, same model, settings and prompt as the benchmark, on a crop of
our own test window ("click the Save button"). Start rule (BENCHMARKS.md, written before the run):
start only if the median (P50) answer time is under 2500 ms and at most 1 call fails.
Every probe set is appended to bench/results/probes.jsonl, pass or fail, with its time window.

    python bench/probe.py --name probe-1
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
sys.path.insert(0, str(ROOT / "src"))

from cua.winapi import set_dpi_awareness  # noqa: E402

set_dpi_awareness()

from cua.capture import FrameSource, crop_bgr, encode_jpeg  # noqa: E402
from cua.config import Settings, load_api_key  # noqa: E402
from cua.events import EventLog  # noqa: E402
from cua.execute import TargetWindow  # noqa: E402
from cua.llm import Planner  # noqa: E402

import ledger  # noqa: E402
from test_app import TestApp  # noqa: E402

PROBES = ROOT / "bench" / "results" / "probes.jsonl"
N, P50_MAX_MS, MAX_FAILS = 10, 2500, 1


def p50(values: list[float]) -> float:
    """Nearest-rank median; a failed call counts as infinitely slow."""
    s = sorted(values)
    return s[max(0, math.ceil(0.5 * len(s)) - 1)]


def verdict(times_ms: list[float], errors: list) -> tuple[bool, float]:
    vals = [math.inf if e else t for t, e in zip(times_ms, errors)]
    med = p50(vals)
    return med < P50_MAX_MS and sum(1 for e in errors if e) <= MAX_FAILS, med


async def run(name: str, cap: int) -> dict:
    s = Settings()
    worst = N * (1 + s.retries_on_503)
    if ledger.used() + worst > cap:
        sys.exit(f"NOT STARTED: ledger {ledger.used()} + probe worst case {worst} would pass the cap {cap}")
    app, cap_src = TestApp(), FrameSource()
    planner = Planner(s, load_api_key(), EventLog(ROOT / "logs" / "probe.jsonl", name))
    start = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    calls = []
    try:
        info = app.start()
        win = TargetWindow(info["hwnd"], info["pid"])
        cap_src.start()
        await asyncio.sleep(0.5)
        bgr, _ = crop_bgr(cap_src.latest(), win.rect())
        jpeg = encode_jpeg(bgr, s.jpeg_quality)
        for i in range(N):
            res = await planner.plan(jpeg, "click the Save button", {"probe": i})
            calls.append({"i": i, "ms": res.total_ms, "error": res.error,
                          "action": res.action.action if res.action else None})
            print(f"  probe {i + 1}/{N}: {res.total_ms} ms {res.error or ''}")
    finally:
        cap_src.stop()
        app.stop()
        await planner.aclose()
        ledger.add("probe", name, planner.sent)
    ok, med = verdict([c["ms"] for c in calls], [c["error"] for c in calls])
    row = {"name": name, "start": start, "end": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "model": s.model, "calls": calls, "p50_ms": med, "fails": sum(1 for c in calls if c["error"]),
           "http_requests": planner.sent, "n429": planner.n429, "quota": planner.quota,
           "rule": f"P50 < {P50_MAX_MS} ms and fails <= {MAX_FAILS}", "pass": ok}
    PROBES.parent.mkdir(parents=True, exist_ok=True)
    with open(PROBES, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    return row


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True)
    p.add_argument("--cap", type=int, default=ledger.CAP)
    a = p.parse_args()
    t0 = time.time()
    row = asyncio.run(run(a.name, a.cap))
    quota = f", HTTP 429 ({row['quota']} limit)" if row["n429"] else ""
    print(f"P50 {row['p50_ms']} ms, fails {row['fails']}, {row['http_requests']} requests, {time.time() - t0:.0f} s"
          f"{quota} -> {'PASS: start the run' if row['pass'] else 'FAIL: wait 30 min and probe again'}")


if __name__ == "__main__":
    main()
