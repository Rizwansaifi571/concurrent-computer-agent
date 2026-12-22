"""Part E1: SIMULATION (offline, no API calls) of hedged requests from measured Gemini latencies.

Hedge rule: if the first call has no first token after N ms, send one identical duplicate; use
the first valid answer. Each simulated command draws its calls at random, with replacement, from
the measured warm low-media calls in logs/m1_gemini.jsonl (a 503 or other error = no answer).

ASSUMPTION: the two calls' response times are independent. When the service is congested,
slow responses are likely correlated, so this probably overstates the benefit.
Cost: every duplicate is counted as one more request (upper bound: we assume it is billed in
full even when cancelled; the API reports no usage for a cancelled stream).
"""
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = {"main_low", "main_low_half", "retest_low_peak"}
N = 200_000


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p / 100 * len(xs)))]


def main() -> None:
    rows = [json.loads(l) for l in open(ROOT / "logs" / "m1_gemini.jsonl", encoding="utf-8")]
    calls = [(r.get("ttft_ms") if not r.get("error") else None, r.get("total_ms") if not r.get("error") else None)
             for r in rows if r.get("run") in RUNS and r.get("warm")]
    ok = [c for c in calls if c[1] is not None]
    print(f"pool: {len(calls)} warm low-media calls, {len(calls) - len(ok)} failed "
          f"({(len(calls) - len(ok)) / len(calls):.0%})")
    rnd = random.Random(1)
    print("\nSIMULATION, assumes independent response times. Percentiles over ALL commands; a command"
          "\nwith no valid answer counts as infinitely slow ('inf').")
    print(f"{'hedge after':>12} {'P50 ms':>8} {'P90 ms':>8} {'P95 ms':>8} {'no answer':>10} {'requests/cmd':>13}")
    out = []
    for d in (None, 1000, 1500, 2000):
        lat, fails, reqs = [], 0, 0
        for _ in range(N):
            t1, tot1 = rnd.choice(calls)
            reqs += 1
            best = tot1 if tot1 is not None else float("inf")
            if d is not None and (t1 is None or t1 > d):  # no first token by d (a failed call never sends one)
                reqs += 1
                _, tot2 = rnd.choice(calls)
                if tot2 is not None:
                    best = min(best, d + tot2)
            fails += best == float("inf")
            lat.append(best)  # a command with no answer counts as infinitely slow
        r_ = lambda v: "inf" if v == float("inf") else round(v)  # noqa: E731
        row = {"hedge_after_ms": d, "p50": r_(pct(lat, 50)), "p90": r_(pct(lat, 90)), "p95": r_(pct(lat, 95)),
               "no_answer": round(fails / N, 4), "requests_per_cmd": round(reqs / N, 3)}
        out.append(row)
        label = "off" if d is None else f"{d} ms"
        print(f"{label:>12} {row['p50']:>8} {row['p90']:>8} {row['p95']:>8} {row['no_answer']:>10.1%} "
              f"{row['requests_per_cmd']:>13.2f}")
    with open(ROOT / "logs" / "sim_hedge.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"label": "SIMULATION, independent response times assumed", "pool_n": len(calls),
                            "rows": out}) + "\n")


if __name__ == "__main__":
    main()
