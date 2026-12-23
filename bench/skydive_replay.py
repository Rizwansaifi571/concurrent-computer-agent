"""Replay the user's own Skydive clips offline (.skydive/audio, saved with --save-audio; never committed).

Each clip goes through the agent's speech recogniser (medium + keyterms, real-time streaming path),
the word fixes and the decision rule, then the same route as live: a clear local command, or one
Gemini planner call with the clip's audio (counted in the Skydive request ledger). Nothing is executed.
Prints what was heard, the decision and the planned steps with the --full-access check.

    python bench/skydive_replay.py [--max-requests 16]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "src")]
AUDIO = ROOT / ".skydive" / "audio"


def transcribe(files: list[Path]) -> dict[Path, str]:
    from moonshine_voice import ModelArch, Transcriber, get_model_for_language

    from asr_sweep import run_one
    from cua import skydive
    from cua.config import Settings
    s = Settings()
    path, arch = get_model_for_language("en", ModelArch.MEDIUM_STREAMING)
    tr = Transcriber(path, arch, s.asr_update_interval, dict(s.asr_options))
    tr.set_keyterms(skydive.SPEECH_KEYTERMS)
    out = {}
    for f in files:
        try:
            out[f] = " ".join(t for _, t in run_one(tr, s.asr_update_interval, f.relative_to(ROOT).as_posix(), 2.0)["finals"])
        except IndexError:  # no loud audio at all in the clip
            out[f] = ""
    tr.close()
    return out


async def plan(rows: list[dict], heard: dict[Path, str], max_requests: int) -> int:
    from cua import skydive
    from cua.config import Settings, load_api_key
    from cua.events import EventLog
    from cua.llm import Planner
    from cua.skydive_run import IntentCall
    log = EventLog(ROOT / "logs" / "skydive_replay.jsonl", "replay")
    planner = Planner(Settings(), load_api_key(), log)
    for r in rows:
        f = AUDIO / r["file"]
        said = skydive.fix_words(heard[f])
        kind, said2 = skydive.decide_final(None, 0, False, said, 0)
        line = f"{r['file'][:15]}  live={r['status']:13} asr={heard[f]!r}"
        if kind == "ignore":
            print(f"{line}\n    -> ignored", flush=True)
            continue
        fz = None if skydive.quick(said2) else skydive.fuzzy_command(said2)
        qs = skydive.quick(fz or said2)
        if qs and not skydive.needs_ears(qs):
            steps, how, basis = qs, "local", said2
        elif planner.sent >= max_requests:
            print(f"{line}\n    -> (skipped: request budget)", flush=True)
            continue
        else:
            call = IntentCall(planner, said2, f.read_bytes(), "", log, full=True)
            steps = []
            while (st := await call.q.get()) is not None:
                steps.append(st)
            how, basis = f"gemini heard={call.heard!r} kind={call.kind} say={call.say!r} err={call.error}", call.heard or said2
        out = []
        for st in steps:
            ok, why = skydive.vet(st, basis, full=True)
            out.append(f"{st.model_dump(exclude_none=True)}{'' if ok else ' REFUSED: ' + why}")
        print(f"{line}\n    -> {how}\n       " + "; ".join(out), flush=True)
    return planner.sent


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--max-requests", type=int, default=16)
    args = a.parse_args()
    rows = [json.loads(x) for x in open(AUDIO / "heard.jsonl", encoding="utf-8") if x.strip()]
    rows = [r for r in rows if r.get("status") != "STOPPED" and (AUDIO / r["file"]).exists()]  # fragments replaced live
    heard = transcribe([AUDIO / r["file"] for r in rows])
    sent = asyncio.run(plan(rows, heard, args.max_requests))
    import ledger
    from cua.skydive_run import LEDGER
    ledger.add("skydive", "skydive-replay", sent, path=LEDGER)
    print(f"\n{len(rows)} clips, {sent} Gemini requests")


if __name__ == "__main__":
    main()
