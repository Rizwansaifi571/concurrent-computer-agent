"""JSONL event log. One line per event, monotonic time from perf_counter_ns (QueryPerformanceCounter
on Windows, so timestamps from other local processes are comparable)."""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
from pathlib import Path


def now_ns() -> int:
    return time.perf_counter_ns()


class EventLog:
    def __init__(self, path: Path, run_id: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._f = open(path, "a", encoding="utf-8")
        self._lock = threading.Lock()
        self.run_id = run_id

    def emit(self, event: str, **fields) -> dict:
        row = {"t_ns": now_ns(), "wall": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
               "run": self.run_id, "event": event, **fields}
        line = json.dumps(row, default=str)
        with self._lock:
            self._f.write(line + "\n")
            self._f.flush()
        return row

    def close(self) -> None:
        with self._lock:
            self._f.close()
