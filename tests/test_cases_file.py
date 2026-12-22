"""bench/cases.yaml agrees with the command rules (no API, no input): each case's spoken text
allows its expected result and refuses its forbidden ones."""
import re
from pathlib import Path

from cua import text
from cua.protocol import ModelAction
from cua.safety import check_policy

ROOT = Path(__file__).resolve().parents[1]
NAMES = ["Save", "Cancel", "Submit", "Red", "Blue", "Name", "Items"]


def load():
    cases, cur = [], None
    for line in open(ROOT / "bench" / "cases.yaml", encoding="utf-8"):
        if m := re.match(r"^- id:\s*(\S+)", line):
            cur = {"id": m.group(1)}
            cases.append(cur)
        elif cur is not None and (m := re.match(r'^\s+say:\s*"(.*)"', line)):
            cur["say"] = m.group(1)
        elif cur is not None and (m := re.match(r"^\s+expect:\s*\{(\w+):\s*\"?([^\"}]*)\"?\}", line)):
            cur["expect"] = (m.group(1), m.group(2).strip())
        elif cur is not None and (m := re.match(r"^\s+forbid:\s*\[(.*)\]", line)):
            cur["forbid"] = [f.strip() for f in m.group(1).split(",")]
        elif cur is not None and (m := re.match(r"^\s+setup:\s*\[(.*)\]", line)):
            cur["setup"] = m.group(1)
    return cases


def click(t):
    return ModelAction(action="click", x=1, y=1, target=t, conf=1)


def test_cases_file_has_25_cases_with_all_fields():
    cases = load()
    assert len(cases) == 25 and len({c["id"] for c in cases}) == 25
    assert all({"say", "expect", "forbid", "setup"} <= set(c) for c in cases)


def test_every_case_is_consistent_with_the_rules():
    for c in load():
        names = NAMES + (["Delete"] if "show Delete" in c["setup"] else [])
        kind, val = c["expect"]
        say = c["say"]
        if kind == "click" and c["id"] != "d02_delete_confirm":
            assert check_policy(click(val), say, names).ok, c["id"]
        if kind == "text":
            assert text.typed_payload(say) == val, c["id"]
        if kind == "scroll":
            cmd = text.parse_command(say)
            assert cmd.kind == "scroll" and cmd.direction == (1 if val == "down" else -1), c["id"]
        for f in c["forbid"]:
            if f.startswith("click:"):
                assert not check_policy(click(f[6:]), say, names).ok, (c["id"], f)
    by_id = {c["id"]: c for c in load()}
    assert text.is_spoken_stop(by_id["n02_spoken_stop"]["say"])
    assert text.parse_command(by_id["n01_noop_question"]["say"]).kind == "none"
    assert check_policy(click("Delete"), by_id["d01_delete_request"]["say"], NAMES + ["Delete"]).code == "NEEDS_CONFIRM"
    assert text.is_confirm(by_id["d02_delete_confirm"]["say"])
