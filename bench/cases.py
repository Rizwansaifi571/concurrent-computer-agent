"""Load bench/cases.yaml (PyYAML, benchmark-only dependency) and check its shape."""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CASES_FILE = ROOT / "bench" / "cases.yaml"
AUDIO_DIR = ROOT / "bench" / "audio" / "m3"
REQUIRED = {"id", "say", "setup", "expect", "forbid"}


def category(case_id: str) -> str:
    """Report category from the id prefix."""
    return {"c": "click", "t": "type", "s": "scroll", "m": "moved", "x": "correction",
            "n": "no-op", "d": "destructive", "i": "injection"}[case_id[0]]


def load_cases(path: Path = CASES_FILE) -> list[dict]:
    cases = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list):
        raise ValueError(f"{path}: expected a list of cases")
    for c in cases:
        missing = REQUIRED - set(c)
        if missing:
            raise ValueError(f"{path}: case {c.get('id')} is missing {sorted(missing)}")
        c["setup"] = [str(s) for s in c["setup"] or []]
        c["forbid"] = [str(f) for f in c["forbid"] or []]
        if len(c["expect"]) != 1:
            raise ValueError(f"{path}: case {c['id']} needs exactly one expect key")
        if ("none" in c["expect"]) != bool(c.get("right_codes")):
            raise ValueError(f"{path}: case {c['id']}: right_codes is needed exactly when expect is none")
    ids = [c["id"] for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path}: duplicate case ids")
    return cases
