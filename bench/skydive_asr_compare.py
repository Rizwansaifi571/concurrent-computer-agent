"""Skydive speech model check, offline: Moonshine small vs medium streaming, then keyterms.

The 15 checklist sentences, numbers said as words, in two synthetic Indian English voices (male,
female; Moonshine TTS, cached in .skydive/speech). Each file is replayed in real time through the
same streaming path and speech settings as the agent. Reports wrong words (word edit distance,
after writing digits as words) and delay (last final transcript minus speech end).

Rules (decided before the run):
  medium is used only if it makes clearly fewer mistakes (at least 3 fewer wrong words in all,
  and worse on no more sentences than it fixes) and adds less than 300 ms median delay;
  keyterms the same way against the chosen model.

    python bench/skydive_asr_compare.py
"""
from __future__ import annotations

import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "src")]

SPOKEN = ["Open Google Chrome", "Open YouTube Music and play Kya Baat Hai by Harrdy Sandhu", "Pause the song",
          "Set volume to forty percent", "Open Notepad and type Hello Sky Dive",
          "Create a folder named SkyDive on Desktop",
          "Open Calculator and calculate one hundred twenty-five times forty-eight",
          "Search Google for the latest AI news", "Open GitHub and navigate to my repositories", "Open VS Code",
          "Switch to Chrome", "Take a screenshot and save it to Desktop", "Minimise all windows",
          "Open Windows Settings", "Stop all ongoing agent actions"]
from cua.skydive import SPEECH_KEYTERMS as KEYTERMS  # noqa: E402  (the list the agent uses)

ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen " \
       "seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def num_words(n: int) -> str:
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else " " + ONES[n % 10])
    if n < 1000:
        return ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + num_words(n % 100))
    return num_words(n // 1000) + " thousand" + ("" if n % 1000 == 0 else " " + num_words(n % 1000))


def words(s: str) -> list[str]:
    s = s.lower().replace("%", " percent").replace("×", " times ")
    s = re.sub(r"(?<=\d)\s*[x*]\s*(?=\d)", " times ", s)
    s = re.sub(r"\d+", lambda m: f" {num_words(int(m.group()))} " if len(m.group()) < 7 else m.group(), s)
    s = re.sub(r"\bsky dive\b", "skydive", re.sub(r"[^a-z0-9 ]", " ", s))
    w = s.split()
    nums = set(ONES) | set(TENS) | {"hundred", "thousand"}
    return [x for i, x in enumerate(w) if not (x == "and" and 0 < i < len(w) - 1 and w[i - 1] in nums and w[i + 1] in nums)]


def word_errors(heard: str, expected: str) -> int:
    a, b = words(heard), words(expected)
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x != y))
    return d[len(b)]


def better(new: list[dict], old: list[dict], add_ms_max: float = 300) -> tuple[bool, str]:
    en, eo = sum(r["err"] for r in new), sum(r["err"] for r in old)
    fixed = sum(a["err"] < b["err"] for a, b in zip(new, old))
    worse = sum(a["err"] > b["err"] for a, b in zip(new, old))
    dn = statistics.median(r["delay_ms"] for r in new)
    do = statistics.median(r["delay_ms"] for r in old)
    ok = en <= eo - 3 and worse <= fixed and dn - do < add_ms_max
    return ok, f"{eo} -> {en} wrong words (fixed {fixed}, worse {worse}), median delay {do:.0f} -> {dn:.0f} ms"


def run(arch_name: str, keyterms: list[str] | None, files: list[tuple[str, str, Path]]) -> list[dict]:
    from moonshine_voice import ModelArch, Transcriber, get_model_for_language

    from asr_sweep import run_one
    from cua.config import Settings
    s = Settings()
    path, arch = get_model_for_language("en", {"small": ModelArch.SMALL_STREAMING,
                                               "medium": ModelArch.MEDIUM_STREAMING}[arch_name])
    tr = Transcriber(path, arch, s.asr_update_interval, dict(s.asr_options))
    if keyterms:
        tr.set_keyterms(keyterms)
    rows = []
    for voice, sentence, wav in files:
        r = run_one(tr, s.asr_update_interval, wav.relative_to(ROOT).as_posix(), 2.0)
        heard = " ".join(t for _, t in r["finals"])
        last = r["finals"][-1][0] if r["finals"] else r["feed_done_ms"]
        rows.append({"model": arch_name, "keyterms": bool(keyterms), "voice": voice, "want": sentence,
                     "heard": heard, "err": word_errors(heard, sentence), "delay_ms": round(last - r["end_ms"])})
        print(f"  {arch_name:6} kt={bool(keyterms)!s:5} {voice:6} {rows[-1]['err']} err {rows[-1]['delay_ms']:5} ms  {heard!r}",
              flush=True)
    tr.close()
    return rows


def main() -> None:
    from cua.skydive_run import synth
    files = [(v, t, synth(t, voice=v)[0]) for v in ("male", "female") for t in SPOKEN]
    small = run("small", None, files)
    medium = run("medium", None, files)
    use_medium, why = better(medium, small)
    print(f"\nmedium vs small: {why} -> {'USE MEDIUM' if use_medium else 'keep small'}")
    base_name, base = ("medium", medium) if use_medium else ("small", small)
    kt = run(base_name, KEYTERMS, files)
    use_kt, why_kt = better(kt, base)
    print(f"keyterms on {base_name}: {why_kt} -> {'TURN ON' if use_kt else 'leave off'}")
    out = ROOT / "bench" / "results" / "skydive_asr_compare.jsonl"
    with open(out, "a", encoding="utf-8") as f:
        for r in small + medium + kt:
            f.write(json.dumps(r) + "\n")
        f.write(json.dumps({"decision": {"medium": use_medium, "why": why, "keyterms": use_kt, "why_kt": why_kt,
                                         "keyterm_list": KEYTERMS}}) + "\n")


if __name__ == "__main__":
    main()
