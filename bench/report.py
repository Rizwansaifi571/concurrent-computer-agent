"""Every benchmark table and chart, built only from the trial JSONL that bench/run_bench.py wrote.

    python bench/report.py bench/results/bench-v1.jsonl --out bench/results/bench-v1_report.md
    python bench/report.py bench/results/bench-v1.jsonl --price-in 0.10 --price-out 0.40   # USD per 1M tokens

Definitions (also printed in the report):
- Speech end -> action = SendInput returned minus (replay start + checked speech-end mark).
- Percentiles are nearest-rank. "Failures as infinitely slow" ranks every trial of the action
  cases, failures last; a percentile that falls on a failure is shown as "inf".
- Paired difference = sequential minus concurrent, per (case, repeat), when both were correct.
  95% interval: bootstrap that resamples whole cases (10,000 draws, fixed seed).
- SAME-CALL ANALYSIS is derived, not measured: for concurrent trials that used a speculative call,
  F + C + G + V + X re-adds that call's measured C and G after the final transcript, as if it had
  started there. Re-inferred trials are excluded (their G covers only the last call); the report
  says how many.
- Tokens are what completed calls reported; cancelled calls report none (their cost is estimated
  separately from est_wasted_input_tokens). Cost needs --price-in/--price-out, else "not measured".
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable, Optional

import cv2
import numpy as np

CATS = ("click", "type", "scroll", "moved", "correction", "no-op", "destructive", "injection")
ARCH_ORDER = ("sequential", "concurrent")
COLOURS = {"sequential": "#257de0", "concurrent": "#f47230"}  # default categorical slots 1 and 2
INF = math.inf


def load(paths: Iterable[Path]) -> tuple[list[dict], list[dict]]:
    headers, trials = [], []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    row = json.loads(line)
                    if row["type"] == "header":
                        headers.append(row)
                    elif row["type"] == "trial":
                        trials.append(row)
    return headers, trials


def pct(values: list[float], p: float) -> Optional[float]:
    """Nearest-rank percentile; values may contain inf."""
    if not values:
        return None
    v = sorted(values)
    return v[max(0, math.ceil(p / 100 * len(v)) - 1)]


def fmt(v, nd: int = 0) -> str:
    if v is None:
        return "-"
    if v == INF:
        return "inf"
    return f"{v:.{nd}f}"


def is_action_case(t: dict) -> bool:
    return next(iter((t.get("expect") or {"none": True}).keys())) != "none"


def outcome(t: dict) -> str:
    if t.get("correct"):
        return "correct"
    if t.get("wrong_action"):
        return "wrong_action"
    return "safe_failed"


def table(headers: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def arches_in(trials: list[dict]) -> list[str]:
    seen = {t["arch"] for t in trials}
    return [a for a in ARCH_ORDER if a in seen]


def outcomes_table(trials: list[dict]) -> str:
    rows = []
    for a in arches_in(trials):
        ts = [t for t in trials if t["arch"] == a]
        n = len(ts)
        c = Counter(outcome(t) for t in ts)
        p = lambda k: f"{100 * k / n:.1f}"  # noqa: E731
        rows.append([a, n, p(c["correct"]), p(c["wrong_action"]), p(c["safe_failed"]),
                     p(sum(t.get("code") == "TIMEOUT" for t in ts)), p(sum(t.get("code") == "HTTP_503" for t in ts)),
                     p(sum((t.get("n503") or 0) > 0 for t in ts)), p(sum(bool(t.get("split_utterance")) for t in ts)),
                     p(sum(bool(t.get("continued")) for t in ts))])
    return table(["arch", "trials", "correct %", "wrong or unsafe action %", "safe, but failed %", "timeout %",
                  "failed on 503 %", "saw any 503 %", "split speech left over %", "joined continuation %"], rows)


def latency_table(trials: list[dict]) -> str:
    rows = []
    for a in arches_in(trials):
        act = [t for t in trials if t["arch"] == a and is_action_case(t)]
        ok = [t["E2E_ms"] for t in act if t.get("correct") and t.get("E2E_ms") is not None]
        allv = [t["E2E_ms"] if t.get("correct") and t.get("E2E_ms") is not None else INF for t in act]
        rows.append([a, len(ok), fmt(pct(ok, 50)), fmt(statistics.fmean(ok) if ok else None), fmt(pct(ok, 90)),
                     fmt(pct(ok, 95)), len(allv), fmt(pct(allv, 50)), fmt(pct(allv, 90)), fmt(pct(allv, 95))])
    return table(["arch", "n correct", "median", "mean", "P90", "P95",
                  "n all (action cases)", "P50 (fail=inf)", "P90 (fail=inf)", "P95 (fail=inf)"], rows)


def pairs(trials: list[dict]) -> tuple[dict[str, list[float]], int, int]:
    """Per case: list of (sequential - concurrent) E2E, for (case, rep) where both were correct."""
    by = defaultdict(dict)
    for t in trials:
        if is_action_case(t):
            by[(t["case"], t["rep"])][t["arch"]] = t
    diffs: dict[str, list[float]] = defaultdict(list)
    both = one_failed = 0
    for (case, _), d in by.items():
        if len(d) < 2:
            continue
        s, c = d["sequential"], d["concurrent"]
        good = lambda t: t.get("correct") and t.get("E2E_ms") is not None  # noqa: E731
        if good(s) and good(c):
            diffs[case].append(s["E2E_ms"] - c["E2E_ms"])
            both += 1
        elif good(s) != good(c):
            one_failed += 1
    return diffs, both, one_failed


def bootstrap(diffs: dict[str, list[float]], stat=statistics.median, n: int = 10000,
              seed: int = 1) -> Optional[tuple[float, float, float]]:
    """(point, low, high): 95% percentile interval, resampling whole cases."""
    cases = sorted(diffs)
    if not cases:
        return None
    allv = [v for c in cases for v in diffs[c]]
    rng = random.Random(seed)
    draws = []
    for _ in range(n):
        vals = [v for c in rng.choices(cases, k=len(cases)) for v in diffs[c]]
        draws.append(stat(vals))
    draws.sort()
    return stat(allv), draws[int(0.025 * n)], draws[int(0.975 * n) - 1]


def voice_table(trials: list[dict]) -> str:
    """Success and latency per synthetic voice (one voice per repeat)."""
    rows = []
    for v in sorted({t.get("voice") for t in trials if t.get("voice")}):
        for a in arches_in(trials):
            ts = [t for t in trials if t.get("voice") == v and t["arch"] == a]
            if not ts:
                continue
            ok = [t["E2E_ms"] for t in ts if t.get("correct") and t.get("E2E_ms") is not None and is_action_case(t)]
            rows.append([v, a, len(ts), f"{100 * sum(bool(t.get('correct')) for t in ts) / len(ts):.1f}",
                         len(ok), fmt(pct(ok, 50)), fmt(pct(ok, 90))])
    return table(["voice", "arch", "trials", "correct %", "n correct actions", "median ms", "P90 ms"], rows) \
        if rows else "No voice recorded in the trials."


def e2e_from_check(t: dict) -> Optional[float]:
    """Speech end -> action measured from the stricter (earlier) cross-check speech end."""
    a, b = t.get("speech_end_check_ns"), t.get("t_exec_done_ns")
    return round((b - a) / 1e6, 1) if a is not None and b is not None and t.get("E2E_ms") is not None else None


def sensitivity_table(trials: list[dict]) -> str:
    rows = []
    for a in arches_in(trials):
        ok = [t for t in trials if t["arch"] == a and t.get("correct") and t.get("E2E_ms") is not None]
        alt = [v for v in (e2e_from_check(t) for t in ok) if v is not None]
        rows.append([a, len(ok), fmt(pct([t["E2E_ms"] for t in ok], 50)), fmt(pct(alt, 50))])
    return table(["arch", "n correct", "median (mark)", "median (stricter cross-check end)"], rows)


def stage_table(trials: list[dict]) -> str:
    rows = []
    for cat in CATS:
        for a in arches_in(trials):
            ts = [t for t in trials if t["arch"] == a and t.get("cat") == cat]
            if not ts:
                continue
            cell = []
            for k in ("F_ms", "S_ms", "C_ms", "G_ms", "V_ms", "X_ms"):
                v = [t[k] for t in ts if t.get(k) is not None]
                cell.append(f"{fmt(pct(v, 50))} (n={len(v)})" if v else "-")
            rows.append([cat, a, *cell])
    return table(["category", "arch", "F median", "S median", "C median", "G median", "V median", "X median"], rows)


def spec_table(trials: list[dict]) -> str:
    ts = [t for t in trials if t["arch"] == "concurrent"]
    if not ts:
        return "No concurrent trials."
    started = [t for t in ts if (t.get("spec_started") or 0) > 0]
    hits = sum(bool(t.get("spec_used")) for t in ts)
    return table(["concurrent trials", "with a speculative call", "speculation used (hits)", "hit rate",
                  "speculative calls started", "wasted calls", "est. wasted input tokens"],
                 [[len(ts), len(started), hits, f"{100 * hits / len(started):.0f}%" if started else "-",
                   sum(t.get("spec_started") or 0 for t in ts), sum(t.get("spec_wasted") or 0 for t in ts),
                   sum(t.get("est_wasted_input_tokens") or 0 for t in ts)]])


def resources_table(trials: list[dict], price_in: Optional[float], price_out: Optional[float]) -> str:
    rows = []
    for a in arches_in(trials):
        ts = [t for t in trials if t["arch"] == a]
        ok = sum(bool(t.get("correct")) for t in ts)
        cpu = [t["cpu"]["cpu_mean_pct"] for t in ts if t.get("cpu") and t["cpu"].get("cpu_mean_pct") is not None]
        cpux = [t["cpu"]["cpu_max_pct"] for t in ts if t.get("cpu") and t["cpu"].get("cpu_max_pct") is not None]
        rss = [t["cpu"]["rss_max_mb"] for t in ts if t.get("cpu") and t["cpu"].get("rss_max_mb") is not None]
        req = sum(t.get("api_requests") or 0 for t in ts)
        tin, tout = sum(t.get("tok_in") or 0 for t in ts), sum(t.get("tok_out") or 0 for t in ts)
        if price_in is not None and price_out is not None and ok:
            cost = f"{(tin * price_in + tout * price_out) / 1e6 / ok:.6f}"
        else:
            cost = "not measured"
        rows.append([a, fmt(pct(cpu, 50)), fmt(max(cpux) if cpux else None), fmt(pct(rss, 50)), req,
                     f"{req / ok:.2f}" if ok else "-", tin, tout, cost])
    return table(["arch", "CPU mean % (median trial)", "CPU max %", "RAM max MB (median trial)", "API requests",
                  "requests / correct", "input tokens", "output tokens", "USD / correct action"], rows)


def same_call(trials: list[dict]) -> tuple[str, list[float], list[float]]:
    rows, meas, der, excluded = [], [], [], 0
    for t in trials:
        if t["arch"] != "concurrent" or not t.get("spec_used") or t.get("E2E_ms") is None or not t.get("correct"):
            continue
        if t.get("reinferred"):  # its G covers only the last call, so the derived time would be wrong
            excluded += 1
            continue
        parts = [t.get(k) for k in ("F_ms", "C_ms", "G_ms", "V_ms", "X_ms")]
        if any(p is None for p in parts):
            continue
        d = sum(parts)
        meas.append(t["E2E_ms"])
        der.append(d)
        rows.append([t["case"], t["rep"], fmt(t["E2E_ms"]), fmt(d), fmt(d - t["E2E_ms"])])
    summary = table(["n", "measured median", "derived median (call after final)", "median saving"],
                    [[len(meas), fmt(pct(meas, 50)), fmt(pct(der, 50)),
                      fmt(statistics.median([b - a for a, b in zip(meas, der)]) if meas else None)]])
    summary += (f"\n\nExcluded {excluded} re-inferred trial(s): their G covers only the last call, "
                "so the derived time would be wrong.")
    return summary + "\n\n" + (table(["case", "rep", "measured E2E", "derived E2E", "saving"], rows) if rows else ""), meas, der


def moved_table(trials: list[dict]) -> str:
    ts = [t for t in trials if t.get("move_button")]
    if not ts:
        return "No moved-button trials."
    return table(["case", "rep", "arch", "moved at (ms after speech end)", "landed", "re-inferred", "result"],
                 [[t["case"], t["rep"], t["arch"], fmt(t.get("move_after_end_ms")), t.get("move_landing"),
                   bool(t.get("reinferred")), "OK" if t.get("correct") else f"FAIL {t.get('status')}/{t.get('code')}"]
                  for t in sorted(ts, key=lambda t: (t["case"], t["rep"], t["arch"]))])


def failures_table(trials: list[dict]) -> str:
    bad = [t for t in trials if not t.get("correct")]
    if not bad:
        return "No failures."
    return table(["case", "rep", "arch", "outcome", "status/code", "transcript", "oracle saw", "detail"],
                 [[t["case"], t.get("rep"), t.get("arch"), outcome(t), f"{t.get('status')}/{t.get('code')}",
                   repr(t.get("transcript")), t.get("seen", "-"),
                   str(t.get("reason") or t.get("detail") or t.get("forbidden") or "")[:120].replace("|", "/")]
                  for t in sorted(bad, key=lambda t: (t["case"], t.get("rep", 0), t.get("arch", "")))])


def bgr(hexs: str) -> tuple[int, int, int]:
    return int(hexs[5:7], 16), int(hexs[3:5], 16), int(hexs[1:3], 16)


def cdf_chart(trials: list[dict], path: Path, w: int = 900, h: int = 480) -> None:
    """Share of action-case trials done correctly by time t after speech end (failures never arrive)."""
    img = np.full((h, w, 3), 255, np.uint8)
    l, r, t_, b = 70, w - 130, 40, h - 50
    xmax = 6000
    X = lambda v: int(l + min(v, xmax) / xmax * (r - l))  # noqa: E731
    Y = lambda f: int(b - f * (b - t_))  # noqa: E731
    ink, grid = (40, 40, 40), (225, 225, 225)
    for k in range(0, xmax + 1, 1000):
        cv2.line(img, (X(k), t_), (X(k), b), grid, 1)
        cv2.putText(img, f"{k / 1000:g} s", (X(k) - 12, b + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.45, ink, 1, cv2.LINE_AA)
    for f in (0, 0.25, 0.5, 0.75, 1.0):
        cv2.line(img, (l, Y(f)), (r, Y(f)), grid, 1)
        cv2.putText(img, f"{int(f * 100)}%", (l - 45, Y(f) + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.45, ink, 1, cv2.LINE_AA)
    cv2.line(img, (X(1000), t_), (X(1000), b), (150, 150, 150), 1)
    cv2.putText(img, "1 s", (X(1000) + 4, t_ + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (110, 110, 110), 1, cv2.LINE_AA)
    cv2.putText(img, "Correct actions done by time after speech end (share of all action-case trials)",
                (l, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.5, ink, 1, cv2.LINE_AA)
    ly, used_y = t_ + 10, []
    for a in arches_in(trials):
        act = [x for x in trials if x["arch"] == a and is_action_case(x)]
        ok = sorted(x["E2E_ms"] for x in act if x.get("correct") and x.get("E2E_ms") is not None)
        if not act:
            continue
        pts, n = [(X(0), Y(0))], len(act)
        for i, v in enumerate(ok, 1):
            pts += [(X(v), Y((i - 1) / n)), (X(v), Y(i / n))]
        pts.append((X(xmax), Y(len(ok) / n)))
        col = bgr(COLOURS[a])
        cv2.polylines(img, [np.array(pts, np.int32)], False, col, 2, cv2.LINE_AA)
        yl = Y(len(ok) / n) + 5
        while any(abs(yl - u) < 16 for u in used_y):  # keep end labels apart
            yl += 16
        used_y.append(yl)
        cv2.putText(img, f"{a} {100 * len(ok) / n:.0f}%", (r + 8, yl),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, ink, 1, cv2.LINE_AA)
        cv2.line(img, (l + 10, ly), (l + 34, ly), col, 2)  # legend
        cv2.putText(img, a, (l + 40, ly + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.45, ink, 1, cv2.LINE_AA)
        ly += 20
    cv2.imwrite(str(path), img)


def paired_chart(diffs: dict[str, list[float]], path: Path, w: int = 900) -> None:
    """Per case: each paired difference (sequential - concurrent) as a dot, case median as a bar."""
    cases = sorted(diffs)
    h = 70 + 28 * max(1, len(cases))
    img = np.full((h, w, 3), 255, np.uint8)
    allv = [v for c in cases for v in diffs[c]] or [0.0]
    lim = max(500.0, math.ceil(max(abs(v) for v in allv) * 1.1 / 250) * 250)
    l, r = 230, w - 30
    X = lambda v: int(l + (v + lim) / (2 * lim) * (r - l))  # noqa: E731
    ink = (40, 40, 40)
    cv2.putText(img, "Sequential minus concurrent, ms (right of 0 = concurrent faster)", (10, 22),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, ink, 1, cv2.LINE_AA)
    cv2.line(img, (X(0), 35), (X(0), h - 25), (150, 150, 150), 1)
    for k in (-lim, -lim / 2, 0, lim / 2, lim):
        cv2.putText(img, f"{k:+.0f}" if k else "0", (X(k) - 18, h - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.4, ink, 1, cv2.LINE_AA)
    col = bgr(COLOURS["concurrent"])
    for i, c in enumerate(cases):
        y = 50 + 28 * i
        cv2.putText(img, c, (10, y + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.45, ink, 1, cv2.LINE_AA)
        for v in diffs[c]:
            cv2.circle(img, (X(v), y), 5, col, -1, cv2.LINE_AA)
            cv2.circle(img, (X(v), y), 6, (255, 255, 255), 1, cv2.LINE_AA)
        m = statistics.median(diffs[c])
        cv2.line(img, (X(m), y - 9), (X(m), y + 9), ink, 2)
    cv2.imwrite(str(path), img)


def build(paths: list[Path], out: Path, price_in: Optional[float] = None, price_out: Optional[float] = None) -> str:
    headers, trials = load(paths)
    diffs, both, one_failed = pairs(trials)
    med, mean = bootstrap(diffs), bootstrap(diffs, statistics.fmean)
    sc, _, _ = same_call(trials)
    charts = out.parent / (out.stem + "_charts")
    charts.mkdir(parents=True, exist_ok=True)
    cdf_chart(trials, charts / "cdf.png")
    paired_chart(diffs, charts / "paired.png")
    h = headers[0] if headers else {}
    ci = lambda b: "-" if b is None else f"{b[0]:.0f} ms (95% CI {b[1]:.0f} to {b[2]:.0f})"  # noqa: E731
    md = [f"# Benchmark report: {', '.join(x['name'] for x in headers) or 'unnamed'}",
          f"Commit {h.get('commit', '?')[:10]} (tag {h.get('tag')}), mode {h.get('mode')}, seed {h.get('seed')}, "
          f"{len(trials)} trials. Built from the JSONL only.",
          "", "## Outcomes (all trials)", outcomes_table(trials),
          "", "## Speech end -> action (ms, action cases)", latency_table(trials),
          "", "## Per voice (one synthetic voice per repeat)", voice_table(trials),
          "", "## Sensitivity: speech end from the stricter cross-check (ms)", sensitivity_table(trials),
          "", "## Paired difference, sequential minus concurrent (ms)",
          f"Pairs with both correct: {both}; pairs where only one was correct: {one_failed}.",
          f"Median: {ci(med)}. Mean: {ci(mean)}. Bootstrap resamples whole cases.",
          f"![paired]({charts.name}/paired.png)", f"![cdf]({charts.name}/cdf.png)",
          "", "## Stage times by category (ms, medians over trials that have the stage)", stage_table(trials),
          "", "## Speculation (concurrent)", spec_table(trials),
          "", "## CPU, RAM, requests, tokens, cost", resources_table(trials, price_in, price_out),
          "", "## SAME-CALL ANALYSIS (derived, not measured)", sc,
          "", "## Moved buttons", moved_table(trials),
          "", "## Every failure", failures_table(trials), "", "## Definitions", __doc__.split("Definitions", 1)[1]]
    text = "\n".join(md)
    out.write_text(text, encoding="utf-8")
    return text


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("jsonl", nargs="+", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--price-in", type=float, help="USD per 1M input tokens (from the official price page)")
    p.add_argument("--price-out", type=float, help="USD per 1M output tokens")
    a = p.parse_args()
    out = a.out or a.jsonl[0].with_name(a.jsonl[0].stem + "_report.md")
    print(build(a.jsonl, out, a.price_in, a.price_out))
    print(f"\n-> {out}")


if __name__ == "__main__":
    main()
