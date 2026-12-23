"""Part B: compare Moonshine settings offline on every WAV (no Gemini, no input).

For each setting and WAV, fed at real-time speed in 50 ms chunks:
  correct  - joined final text equals the expected text (case and punctuation ignored)
  lines    - number of final lines (more than 1 = the utterance was split)
  F        - last final transcript minus the end of the last word (ESTIMATE, see below)
  S        - first partial that holds every intent word, minus the end of the last word
             (negative = before speech ended; ESTIMATE)
  gap      - median time between decode passes that updated the line (cadence)
  cpu      - average cores used during the run
End of the last word = end of the last 50 ms chunk whose RMS is above max(3 x noise floor,
10% of peak). It is an estimate, not a hand-marked time.

    python bench/asr_sweep.py --stage interval
    python bench/asr_sweep.py --stage vad --base "transcription_interval=0.1"
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from pathlib import Path

import numpy as np
import psutil
from moonshine_voice import ModelArch, Transcriber, TranscriptEventListener, get_model_for_language, load_wav_file

ROOT = Path(__file__).resolve().parents[1]
CHUNK_S = 0.05
BUTTONS = ["Save", "Cancel", "Submit", "Red", "Blue"]
# (file, expected text, intent words, label)
WAVS = [
    ("bench/audio/synthetic/m1_01_click_save.wav", "click the save button", "click save", "synthetic"),
    ("bench/audio/synthetic/m1_02_type_hello.wav", "type hello world", "type hello world", "synthetic"),
    ("bench/audio/synthetic/m1_03_scroll_down.wav", "scroll down", "scroll down", "synthetic"),
    ("bench/audio/synthetic/m1_04_red_no_blue.wav", "click the red no the blue button", "click blue", "synthetic"),
    ("bench/audio/synthetic/m1_05_submit_stop.wav", "click submit actually stop", "click submit", "synthetic"),
    # The user's recordings say other phrases than their file names; expected text is what the
    # default setting transcribed (not hand-verified).
    ("bench/audio/m1_01_click_save.wav", "print hello world", "print hello world", "voice"),
    ("bench/audio/m1_02_type_hello.wav", "open file explorer", "open file explorer", "voice"),
    ("bench/audio/m1_03_scroll_down.wav", "scroll up", "scroll up", "voice"),
]
STAGES = {
    "interval": [("default", {}), ("ti=0.1", {"transcription_interval": "0.1"}),
                 ("ti=0.2", {"transcription_interval": "0.2"}), ("ti=0.3", {"transcription_interval": "0.3"})],
    "vad": [("base", {}), ("vwd=0.35", {"vad_window_duration": "0.35"}), ("vwd=0.25", {"vad_window_duration": "0.25"}),
            ("vwd=0.15", {"vad_window_duration": "0.15"}), ("vth=0.35", {"vad_threshold": "0.35"}),
            ("vth=0.65", {"vad_threshold": "0.65"}), ("keyterms", {}, BUTTONS)],
    # Milestone 3 step B1, on the practice voice only (--practice), shortest first
    "b1": [("vwd=0.25", {"vad_window_duration": "0.25"}), ("vwd=0.35", {"vad_window_duration": "0.35"}),
           ("vwd=0.5", {"vad_window_duration": "0.5"}), ("vad-default", {})],
    # Diagnostic only (not a B1 candidate): can a longer window keep a paused correction in one line?
    "b1-long": [("vwd=0.75", {"vad_window_duration": "0.75"}), ("vwd=1.0", {"vad_window_duration": "1.0"}),
                ("vwd=1.5", {"vad_window_duration": "1.5"})],
}
MARKS: dict[str, float] = {}   # file -> speech end in s, from the generator (--practice)
PAUSED: set[str] = set()        # practice files that hold a correction or stop after a pause


def practice_wavs() -> list[tuple[str, str, str, str]]:
    """The practice voice's files from bench/audio/synth/manifest.csv; never the benchmark voices."""
    import csv
    import sys
    sys.path.insert(0, str(ROOT / "src"))
    from cua.text import after_last_correction
    out = []
    with open(ROOT / "bench" / "audio" / "synth" / "manifest.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["set"] != "practice":
                continue
            MARKS[r["file"]] = float(r["end_s"])
            if int(r["pause_ms"]):
                PAUSED.add(r["file"])
            out.append((r["file"], r["text"], after_last_correction(r["text"]), f"practice p{r['pause_ms']}"))
    return out


def norm(s: str) -> list[str]:
    return re.sub(r"[^a-z0-9 ]", " ", s.lower()).split()


def speech_end_s(audio: np.ndarray, sr: int) -> float:
    step = int(CHUNK_S * sr)
    rms = np.array([np.sqrt(np.mean(audio[i:i + step] ** 2)) for i in range(0, len(audio) - step + 1, step)])
    thr = max(3 * float(np.percentile(rms, 20)), 0.1 * float(rms.max()))
    return (int(np.nonzero(rms > thr)[0][-1]) + 1) * CHUNK_S


class Rec(TranscriptEventListener):
    def __init__(self, t0: float):
        self.t0, self.changes, self.updates, self.finals = t0, [], [], []

    def _ms(self) -> float:
        return (time.perf_counter() - self.t0) * 1000

    def on_line_text_changed(self, e):
        self.changes.append((self._ms(), e.line.text))

    def on_line_updated(self, e):
        self.updates.append(self._ms())

    def on_line_completed(self, e):
        self.finals.append((self._ms(), e.line.text))


def run_one(tr: Transcriber, update_interval: float, wav: str, pad_s: float) -> dict:
    data, sr = load_wav_file(str(ROOT / wav))
    audio = np.asarray(data, np.float32)
    end_ms = MARKS[wav] * 1000 if wav in MARKS else speech_end_s(audio, sr) * 1000
    audio = np.concatenate([audio, np.zeros(int(pad_s * sr), np.float32)])
    step = int(CHUNK_S * sr)
    t0 = time.perf_counter()
    rec = Rec(t0)
    stream = tr.create_stream(update_interval=update_interval)
    stream.add_listener(rec)
    stream.start()
    for i, s in enumerate(range(0, len(audio), step)):
        delay = t0 + i * CHUNK_S - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        stream.add_audio(audio[s:s + step].tolist(), sr)
    feed_done_ms = (time.perf_counter() - t0) * 1000
    stream.stop()
    stream.close()
    return {"end_ms": end_ms, "feed_done_ms": feed_done_ms, "changes": rec.changes,
            "updates": rec.updates, "finals": rec.finals}


def main(a: argparse.Namespace) -> None:
    base = dict(kv.split("=", 1) for kv in a.base.split(",")) if a.base else {}
    wavs = practice_wavs() if a.practice else WAVS
    path, arch = get_model_for_language("en", ModelArch.SMALL_STREAMING)
    proc = psutil.Process()
    out = []
    for cfg in STAGES[a.stage]:
        if a.only and cfg[0] not in a.only.split(","):
            continue
        name, opts = cfg[0], {**base, **cfg[1]}
        keyterms = cfg[2] if len(cfg) > 2 else None
        tr = Transcriber(path, arch, a.update_interval, opts or None)
        if keyterms:
            tr.set_keyterms(keyterms)
        for wav, expect, intent, label in wavs:
            c0, w0 = proc.cpu_times(), time.perf_counter()
            r = run_one(tr, a.update_interval, wav, a.pad)
            c1, wall = proc.cpu_times(), time.perf_counter() - w0
            heard = " ".join(t for _, t in r["finals"])
            want = norm(intent)
            hit = next((t for t, txt in r["changes"] if all(x in norm(txt) for x in want)), None)
            gaps = [b - a_ for a_, b in zip(r["updates"], r["updates"][1:])]
            last_final = r["finals"][-1][0] if r["finals"] else None
            row = {"stage": a.stage, "setting": name, "options": opts, "keyterms": keyterms,
                   "update_interval": a.update_interval, "wav": wav, "label": label, "heard": heard,
                   "correct": norm(heard) == norm(expect), "lines": len(r["finals"]), "paused": wav in PAUSED,
                   "forced": bool(last_final and last_final >= r["feed_done_ms"]),
                   "F_est_ms": round(last_final - r["end_ms"]) if last_final else None,
                   "S_est_ms": round(hit - r["end_ms"]) if hit else None,
                   "pass_gap_ms": round(statistics.median(gaps)) if gaps else None,
                   "cpu_cores": round(((c1.user - c0.user) + (c1.system - c0.system)) / wall, 2)}
            out.append(row)
            print(json.dumps({k: row[k] for k in ("setting", "label", "heard", "correct", "lines", "forced",
                                                  "F_est_ms", "S_est_ms", "pass_gap_ms", "cpu_cores")}), flush=True)
        tr.close()
    with open(ROOT / "logs" / "asr_sweep.jsonl", "a", encoding="utf-8") as f:
        for row in out:
            f.write(json.dumps(row) + "\n")
    if a.practice:
        print("\nsplit corr/stop = paused practice sentences whose final transcript came in more than one line")
        for name in dict.fromkeys(r["setting"] for r in out):
            rows = [r for r in out if r["setting"] == name]
            print(f"{name:12} split corr/stop {sum(r['lines'] > 1 for r in rows if r['paused'])}")
    print("\nsetting        acc   split  F p50  F max  S p50  S max  gap   cpu")
    for name in dict.fromkeys(r["setting"] for r in out):
        rows = [r for r in out if r["setting"] == name]
        F = [r["F_est_ms"] for r in rows if r["F_est_ms"] is not None] or [float("nan")]
        S = [r["S_est_ms"] for r in rows if r["S_est_ms"] is not None] or [float("nan")]
        g = [r["pass_gap_ms"] for r in rows if r["pass_gap_ms"] is not None] or [float("nan")]
        print(f"{name:12} {sum(r['correct'] for r in rows)}/{len(rows)}  {sum(r['lines'] > 1 for r in rows):5}  "
              f"{statistics.median(F):5.0f}  {max(F):5.0f}  {statistics.median(S):5.0f}  {max(S):5.0f}  "
              f"{statistics.median(g):4.0f}  {statistics.mean(r['cpu_cores'] for r in rows):.2f}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--stage", choices=list(STAGES), default="interval")
    p.add_argument("--base", default="", help="options applied to every setting, k=v,k=v")
    p.add_argument("--update-interval", type=float, default=0.2)
    p.add_argument("--pad", type=float, default=1.5)
    p.add_argument("--only", default="", help="comma-separated setting names")
    p.add_argument("--practice", action="store_true", help="the practice voice's files only (Milestone 3 B1)")
    main(p.parse_args())
