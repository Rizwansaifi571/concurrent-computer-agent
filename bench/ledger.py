"""Milestone 3 request ledger: every Gemini HTTP request sent by any script (benchmark, pilot,
probes, live trial), 503 retries and hedge duplicates included. One JSON line per entry, append only.
Scripts check `used() + worst case of the next step <= cap` before each step, so the cap is never
crossed: they stop cleanly instead."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "bench" / "results" / "requests_m3.jsonl"
CAP = 400


def used(path: Path = LEDGER) -> int:
    if not path.exists():
        return 0
    with open(path, encoding="utf-8") as f:
        return sum(json.loads(line)["sent"] for line in f if line.strip())


def add(source: str, run: str, sent: int, path: Path = LEDGER, **extra) -> None:
    if sent <= 0:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"wall": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "source": source,
           "run": run, "sent": sent, **extra}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
