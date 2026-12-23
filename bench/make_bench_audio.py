"""Generate all benchmark and practice speech on this laptop with Moonshine's text-to-speech (Kokoro
voices, Apache-2.0: huggingface.co/hexgrad/Kokoro-82M). No API, no microphone.

Voices were chosen before any result was seen:
  v1 kokoro_am_michael (US male)    repeat 1 of the benchmark
  v2 kokoro_bf_emma    (UK female)  repeat 2
  v3 kokoro_bm_george  (UK male)    repeat 3
  practice kokoro_af_heart (US female): only for choosing speech settings (VAD, keyterms), with
  sentences that are not in the benchmark. It is also the voice used during development.

Audio rules: a pause (350 ms in the benchmark) before "no", "sorry" or "actually" when the script
puts a comma before them (a spoken correction; "type no problem" has none, so no pause there);
each spoken part is trimmed to its sound, then 0.3 s of silence before and 1.5 s after.
Speech end (the mark) = 0.3 s + length of the trimmed speech, computed from the generated audio.
It is cross-checked with bench/mark_speech_end.estimate; differences over 80 ms are flagged.

Files are never regenerated or swapped because they were misheard: that is a result. The script
refuses to overwrite existing files unless --force (used only before any benchmark run).

    python bench/make_bench_audio.py
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
from cases import load_cases  # noqa: E402
from mark_speech_end import estimate, write_wav  # noqa: E402

SYNTH = ROOT / "bench" / "audio" / "synth"
MANIFEST = SYNTH / "manifest.csv"
VOICES = {"v1": ("kokoro_am_michael", "en_us"), "v2": ("kokoro_bf_emma", "en_gb"),
          "v3": ("kokoro_bm_george", "en_gb"), "practice": ("kokoro_af_heart", "en_us")}
LEAD_S, TAIL_S, BENCH_PAUSE_MS = 0.3, 1.5, 350
TRIM_BELOW_PEAK_DB = 45.0
FLAG_MS = 80
# Practice sentences: none of them is a benchmark sentence. Corrections and stops at 350/500/700 ms.
PRACTICE_PLAIN = ["please click cancel", "hit the save button", "select the blue button", "press red",
                  "click submit now", "type good morning", "type capital mary", "scroll down a bit",
                  "scroll up please"]
PRACTICE_PAUSED = ["click cancel, no, the submit button", "click blue, sorry, click red",
                   "click save, actually cancel", "click red, no wait, click save", "click blue, actually stop"]
FIELDS = ["set", "voice", "id", "text", "pause_ms", "file", "sr", "duration_s", "end_s", "check_end_s", "flag"]

_SPLIT = re.compile(r",\s*(?=(?:no|sorry|actually)\b)", re.IGNORECASE)


def parts(text: str) -> list[str]:
    """Split before a comma-led correction word; the comma stays with the part before it."""
    out, last = [], 0
    for m in _SPLIT.finditer(text):
        out.append(text[last:m.start() + 1].strip())
        last = m.end()
    out.append(text[last:].strip())
    return [p for p in out if p]


def trim(x: np.ndarray, sr: int, below_peak_db: float = TRIM_BELOW_PEAK_DB) -> np.ndarray:
    """Cut to the first and last 10 ms frame within below_peak_db of the loudest frame."""
    n = int(0.01 * sr)
    f = x[: len(x) // n * n].reshape(-1, n)
    db = 20 * np.log10(np.sqrt((f.astype(np.float64) ** 2).mean(axis=1)) + 1e-12)
    loud = np.nonzero(db > db.max() - below_peak_db)[0]
    return x[loud[0] * n: (loud[-1] + 1) * n]


def assemble(segments: list[np.ndarray], sr: int, pause_ms: int) -> tuple[np.ndarray, float]:
    """(audio, speech end in s): lead silence, trimmed parts joined by pauses, tail silence."""
    gap = np.zeros(int(pause_ms / 1000 * sr), np.float32)
    speech = []
    for i, s in enumerate(segments):
        if i:
            speech.append(gap)
        speech.append(trim(s, sr))
    body = np.concatenate(speech)
    audio = np.concatenate([np.zeros(int(LEAD_S * sr), np.float32), body, np.zeros(int(TAIL_S * sr), np.float32)])
    return audio, round(LEAD_S + len(body) / sr, 3)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def jobs() -> list[tuple[str, str, str, int]]:
    """(set, id, text, pause_ms) for everything to generate."""
    out = [(v, c["id"], c["say"], BENCH_PAUSE_MS) for v in ("v1", "v2", "v3") for c in load_cases()]
    out += [("practice", f"dev_{slug(t)}", t, 0) for t in PRACTICE_PLAIN]
    out += [("practice", f"dev_{slug(t)}_p{p}", t, p) for t in PRACTICE_PAUSED for p in (350, 500, 700)]
    return out


def main() -> None:
    from moonshine_voice.tts import TextToSpeech

    p = argparse.ArgumentParser()
    p.add_argument("--force", action="store_true", help="overwrite (only before any benchmark run)")
    a = p.parse_args()
    todo = jobs()
    if MANIFEST.exists() and not a.force:
        sys.exit(f"{MANIFEST} exists: files are never regenerated (use --force only before any run)")
    rows = []
    for set_name in VOICES:
        voice, lang = VOICES[set_name]
        tts = TextToSpeech().language(lang).voice(voice)
        tts.load()
        for s, cid, text, pause in (j for j in todo if j[0] == set_name):
            segs, sr = [], None
            for part in parts(text):
                samples, sr = tts.synthesize(part)
                segs.append(np.asarray(samples, np.float32))
            audio, end_s = assemble(segs, sr, pause if len(segs) > 1 else 0)
            path = SYNTH / s / f"{cid}.wav"
            write_wav(path, np.clip(audio, -1, 1) * 32767, sr)
            pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
            _, check = estimate(pcm, sr)
            flag = f"mark and estimate differ by {abs(check - end_s) * 1000:.0f} ms" \
                if abs(check - end_s) * 1000 > FLAG_MS else ""
            rows.append({"set": s, "voice": voice, "id": cid, "text": text, "pause_ms": pause if len(segs) > 1 else 0,
                         "file": path.relative_to(ROOT).as_posix(), "sr": sr, "duration_s": round(len(audio) / sr, 3),
                         "end_s": end_s, "check_end_s": check, "flag": flag})
            print(f"{s:8} {cid:42} end {end_s:5.2f}  check {check:5.2f}  {flag}")
        tts.close()
    with open(MANIFEST, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} files -> {SYNTH}; flagged: {sum(bool(r['flag']) for r in rows)}")


if __name__ == "__main__":
    main()
