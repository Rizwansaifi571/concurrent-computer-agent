"""Should speech recognition be biased towards the visible control names (Moonshine set_keyterms)?

Judged ONLY on the practice voice (bench/audio/synth/practice/dev_*.wav, kokoro_af_heart, sentences
that are not in the benchmark), never on the benchmark voices:

    dev_<the words>[_p<pause ms>].wav, e.g. dev_click_blue_sorry_click_red_p500.wav

The expected text is the file name without "dev_", the pause suffix and the underscores.
Each file is replayed in real time through the same streaming path and frozen speech settings
as the agent, once without and once with keyterms = the test window's visible control names.

Rule (decided before looking at any result): keyterms are turned on only if they fix at least
one recording (fewer word errors) and make none worse. The choice applies to both architectures.

    python bench/keyterm_check.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))

DEV_DIR = ROOT / "bench" / "audio" / "synth" / "practice"   # the practice voice only
DEV_GLOB = "dev_*.wav"
# Visible to UI Automation in the test window at reset (bench/test_app.py; Delete is hidden then)
NAMES = ["Save", "Cancel", "Submit", "Red", "Blue", "Name", "Items"]


def expected_from_name(path: Path) -> str:
    stem = re.sub(r"_(p)?\d+$", "", path.stem[len("dev_"):])
    return stem.replace("_", " ")


def words(s: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]", " ", s.lower()).split()


def word_errors(heard: str, expected: str) -> int:
    """Word-level edit distance (substitutions + insertions + deletions)."""
    a, b = words(heard), words(expected)
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x != y))
    return d[len(b)]


def decide(rows: list[dict]) -> tuple[bool, int, int]:
    """(turn on?, recordings fixed, recordings made worse)."""
    fixed = sum(r["err_on"] < r["err_off"] for r in rows)
    worse = sum(r["err_on"] > r["err_off"] for r in rows)
    return fixed > 0 and worse == 0, fixed, worse


def main() -> None:
    from moonshine_voice import ModelArch, Transcriber, get_model_for_language

    from asr_sweep import run_one
    from cua.config import Settings

    files = sorted(DEV_DIR.glob(DEV_GLOB))
    if not files:
        sys.exit(f"no practice files found ({DEV_DIR / DEV_GLOB}); run bench/make_bench_audio.py")
    s = Settings()
    path, arch = get_model_for_language("en", ModelArch.SMALL_STREAMING)
    heard: dict[str, dict[Path, str]] = {}
    for mode in ("off", "on"):
        tr = Transcriber(path, arch, s.asr_update_interval, dict(s.asr_options))
        if mode == "on":
            tr.set_keyterms(NAMES)
        heard[mode] = {f: " ".join(t for _, t in run_one(tr, s.asr_update_interval, f.relative_to(ROOT).as_posix(),
                                                           2.0)["finals"])
                       for f in files}
        tr.close()
    rows = []
    for f in files:
        exp = expected_from_name(f)
        rows.append({"wav": f.name, "expected": exp, "heard_off": heard["off"][f], "heard_on": heard["on"][f],
                     "err_off": word_errors(heard["off"][f], exp), "err_on": word_errors(heard["on"][f], exp)})
    on, fixed, worse = decide(rows)
    with open(ROOT / "logs" / "keyterm_check.jsonl", "a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps({**r, "keyterms": NAMES, "asr_options": dict(s.asr_options)}) + "\n")
    for r in rows:
        mark = "fixed" if r["err_on"] < r["err_off"] else ("WORSE" if r["err_on"] > r["err_off"] else "same")
        print(f"{r['wav']:40} want {r['expected']!r}\n   off ({r['err_off']} err): {r['heard_off']!r}\n"
              f"   on  ({r['err_on']} err): {r['heard_on']!r}   -> {mark}")
    print(f"\n{len(rows)} practice recordings: keyterms fixed {fixed}, made {worse} worse -> "
          f"{'TURN ON' if on else 'leave OFF'} (rule: fixes at least one, worsens none)")


if __name__ == "__main__":
    main()
