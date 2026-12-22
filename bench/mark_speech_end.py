"""Mark where the last word ends in each benchmark recording, for you to check and correct.

    python bench/mark_speech_end.py            # estimate marks, draw logs/marks/review.png
    (edit bench/audio/m3/marks.csv: fix end_s where the red line is wrong, set checked=yes)
    python bench/mark_speech_end.py            # again: redraws with your marks, rewrites trimmed WAVs

The estimate is an energy threshold on 10 ms frames: louder than both the noise floor + 12 dB
and the loud part of the recording (95th percentile) - 30 dB, in a run of at least 30 ms. The
second rule ignores faint clicks long after the speech. It is a starting point, not a measurement: marks.csv end_s is what the
benchmark uses as "speech end", and only rows with checked=yes may be used (bench/run_bench.py).
Your edits to end_s, checked and note are kept on re-runs.

Trimmed copies (bench/audio/m3_trimmed/) cut long trailing silence but keep at least 1.5 s
after end_s, so the speech model's end-of-speech detection behaves as with the full recording.
The original recordings are never changed.
"""
from __future__ import annotations

import argparse
import csv
import sys
import wave
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
from cases import AUDIO_DIR, load_cases  # noqa: E402

MARKS = AUDIO_DIR / "marks.csv"
TRIM_DIR = ROOT / "bench" / "audio" / "m3_trimmed"
KEEP_AFTER_S = 1.5
FIELDS = ["id", "duration_s", "onset_s", "auto_end_s", "end_s", "checked", "note"]


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise ValueError(f"{path}: expected 16-bit mono")
        return np.frombuffer(w.readframes(w.getnframes()), np.int16), w.getframerate()


def write_wav(path: Path, samples: np.ndarray, sr: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(samples.astype(np.int16).tobytes())


def estimate(x: np.ndarray, sr: int, frame_s: float = 0.01, rise_db: float = 12.0, below_loud_db: float = 30.0,
             min_run: int = 3) -> tuple[float, float]:
    """(onset_s, end_s) of the sound: first and last frame of runs of >= min_run loud frames."""
    n = int(frame_s * sr)
    frames = x[: len(x) // n * n].astype(np.float64).reshape(-1, n) / 32768.0
    db = 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1)) + 1e-9)
    loud = db > max(np.percentile(db, 10) + rise_db, np.percentile(db, 95) - below_loud_db)
    runs, start = [], None
    for i, v in enumerate(np.append(loud, False)):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start >= min_run:
                runs.append((start, i))
            start = None
    if not runs:
        return 0.0, len(x) / sr
    return round(runs[0][0] * frame_s, 3), round(runs[-1][1] * frame_s, 3)


def trim(x: np.ndarray, sr: int, end_s: float) -> np.ndarray:
    return x[: min(len(x), int(round((end_s + KEEP_AFTER_S) * sr)))]


def load_marks(path: Path = MARKS) -> dict[str, dict]:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8", newline="") as f:
        return {r["id"]: r for r in csv.DictReader(f)}


def draw(x: np.ndarray, sr: int, title: str, end_s: float, auto_s: float, w: int = 980, h: int = 170) -> np.ndarray:
    img = np.full((h, w, 3), 255, np.uint8)
    top, bot, mid = 34, h - 22, (34 + h - 22) // 2
    dur = len(x) / sr
    px = lambda t: int(round(t / dur * (w - 1)))  # noqa: E731
    cols = np.array_split(x.astype(np.float32) / 32768.0, w)
    peak = max(float(np.abs(x).max()) / 32768.0, 1e-4)
    amp = (bot - top) / 2 / peak  # scaled to this file's peak, so quiet recordings stay visible
    for i, c in enumerate(cols):
        if len(c):
            cv2.line(img, (i, int(mid - c.max() * amp)), (i, int(mid - c.min() * amp)), (120, 120, 120), 1)
    for k in range(int(dur / 0.5) + 1):  # time axis, 0.5 s ticks
        t = k * 0.5
        cv2.line(img, (px(t), bot), (px(t), bot + 5), (0, 0, 0), 1)
        cv2.putText(img, f"{t:g}", (px(t) + 2, h - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 0, 0), 1, cv2.LINE_AA)
    if abs(auto_s - end_s) > 0.005:  # the automatic estimate, when you moved the mark
        for y in range(top, bot, 8):
            cv2.line(img, (px(auto_s), y), (px(auto_s), y + 4), (200, 120, 0), 1)
    cv2.line(img, (px(end_s), top), (px(end_s), bot), (0, 0, 220), 2)
    keep = min(dur, end_s + KEEP_AFTER_S)
    cv2.line(img, (px(keep), top), (px(keep), bot), (0, 160, 0), 1)
    cv2.putText(img, f"peak {peak:.2f} (scaled to fit)", (w - 190, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.38,
                (60, 60, 60), 1, cv2.LINE_AA)
    cv2.putText(img, title, (6, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 1, cv2.LINE_AA)
    cv2.putText(img, f"red = speech end {end_s:.2f} s   green = trimmed WAV ends {keep:.2f} s"
                     + (f"   blue dashes = estimate {auto_s:.2f} s" if abs(auto_s - end_s) > 0.005 else ""),
                (6, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (60, 60, 60), 1, cv2.LINE_AA)
    return img


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--audio-dir", default=str(AUDIO_DIR))
    p.add_argument("--out", default=str(ROOT / "logs" / "marks"))
    a = p.parse_args()
    cases = load_cases()
    old = load_marks()
    rows, tiles, missing = [], [], []
    for c in cases:
        wav = Path(a.audio_dir) / f"{c['id']}.wav"
        if not wav.exists():
            missing.append(c["id"])
            continue
        x, sr = read_wav(wav)
        onset, auto = estimate(x, sr)
        prev = old.get(c["id"], {})
        end = float(prev["end_s"]) if prev.get("end_s") else auto
        rows.append({"id": c["id"], "duration_s": round(len(x) / sr, 3), "onset_s": onset, "auto_end_s": auto,
                     "end_s": round(end, 3), "checked": prev.get("checked", ""), "note": prev.get("note", "")})
        write_wav(TRIM_DIR / wav.name, trim(x, sr, end), sr)
        checked = " [checked]" if prev.get("checked", "").strip().lower() == "yes" else ""
        tiles.append(draw(x, sr, f"{c['id']}  \"{c['say']}\"{checked}", end, auto))
    with open(MARKS, "w", encoding="utf-8", newline="") as f:
        wr = csv.DictWriter(f, FIELDS)
        wr.writeheader()
        wr.writerows(rows)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if tiles:
        cv2.imwrite(str(out / "review.png"), np.vstack(tiles))
    print(f"{len(rows)} marks -> {MARKS}; image -> {out / 'review.png'}; trimmed WAVs -> {TRIM_DIR}")
    print(f"{'id':28} {'dur':>5} {'onset':>6} {'auto':>6} {'end_s':>6} checked")
    for r in rows:
        print(f"{r['id']:28} {r['duration_s']:5.2f} {r['onset_s']:6.2f} {r['auto_end_s']:6.2f} {r['end_s']:6.2f} {r['checked']}")
    if missing:
        print(f"MISSING recordings ({len(missing)}): {', '.join(missing)}")


if __name__ == "__main__":
    main()
