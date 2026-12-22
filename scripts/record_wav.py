"""Record 16 kHz mono 16-bit WAVs from the microphone, for the speech tests and benchmark.

  python scripts/record_wav.py --list                 # show input devices
  python scripts/record_wav.py --all                  # guided: the five M1 commands
  python scripts/record_wav.py --name my_cmd --seconds 4
  python scripts/record_wav.py --cases bench/cases.yaml            # guided: all 25 M3 cases
  python scripts/record_wav.py --cases bench/cases.yaml --redo x01_red_no_blue

With --cases, finished recordings (bench/audio/m3/<id>.wav) are skipped, so you can stop and
continue later. After each take you hear it back on request and see what the speech model
heard; keep it, redo it, or quit.

Each recording starts when you press Enter, lasts a fixed time, and is saved to bench/audio/.
Speak right after "GO" and then stay silent until it stops: the trailing silence is what lets
the speech-to-text decide you have finished.
"""
import argparse
import os
import re
import time
import wave

import numpy as np
import sounddevice as sd

SR = 16000
OUT_DIR = os.path.join("bench", "audio")
M1_COMMANDS = [
    ("m1_01_click_save", "click the save button"),
    ("m1_02_type_hello", "type hello world"),
    ("m1_03_scroll_down", "scroll down"),
    ("m1_04_red_no_blue", "click the red, no, the blue button"),
    ("m1_05_submit_stop", "click submit, actually stop"),
]


def read_cases(path: str) -> list[dict]:
    """The id and say fields of bench/cases.yaml (a small reader, so no YAML dependency)."""
    cases, cur = [], None
    for line in open(path, encoding="utf-8"):
        m = re.match(r"^- id:\s*(\S+)", line)
        if m:
            cur = {"id": m.group(1)}
            cases.append(cur)
            continue
        m = re.match(r'^\s+say:\s*"(.*)"\s*$', line)
        if m and cur is not None:
            cur["say"] = m.group(1)
    missing = [c["id"] for c in cases if "say" not in c]
    if missing:
        raise SystemExit(f"cases without a say line: {missing}")
    return cases


def words(s: str) -> list[str]:
    return re.sub(r"[^a-z0-9 ]", " ", s.lower()).split()


class Heard:
    """Offline transcript of a take, to catch a wrong phrase before it reaches the benchmark."""

    def __init__(self):
        from moonshine_voice import ModelArch, Transcriber, get_model_for_language
        path, arch = get_model_for_language("en", ModelArch.SMALL_STREAMING)
        self.tr = Transcriber(path, arch)

    def __call__(self, audio: np.ndarray) -> str:
        t = self.tr.transcribe_without_streaming((audio[:, 0] / 32768.0).tolist(), SR)
        return " ".join(line.text for line in t.lines).strip()


def guided_cases(a: argparse.Namespace, device) -> None:
    cases = read_cases(a.cases)
    redo = set(filter(None, a.redo.split(",")))
    unknown = redo - {c["id"] for c in cases}
    if unknown:
        raise SystemExit(f"unknown case ids: {sorted(unknown)}")
    out_dir = os.path.join(OUT_DIR, "m3")
    todo = [c for c in cases if c["id"] in redo or not os.path.exists(os.path.join(out_dir, c["id"] + ".wav"))]
    print(f"{len(cases)} cases, {len(cases) - len(todo)} already recorded, {len(todo)} to do")
    try:
        heard = Heard()
    except Exception as e:  # recording still works without the check
        print("  (transcript check unavailable:", e, ")")
        heard = None
    for i, c in enumerate(todo, 1):
        while True:
            print(f'\n[{i}/{len(todo)}] {c["id"]}\nSay: "{c["say"]}"')
            path, audio = record(c["id"], a.seconds, device, out_dir)
            if heard:
                got = heard(audio)
                flag = "" if words(got) == words(c["say"]) else "   <-- DIFFERENT from the script"
                print(f'  heard: "{got}"{flag}')
            ans = input("  Enter = keep, p = play, r = redo, q = quit: ").strip().lower()
            while ans == "p":
                sd.play(audio, SR)
                sd.wait()
                ans = input("  Enter = keep, p = play, r = redo, q = quit: ").strip().lower()
            if ans == "q":
                os.remove(path)  # an unconfirmed take is not kept
                print("  stopped; this take was discarded. Run again to continue.")
                return
            if ans != "r":
                break
    print("\nall cases recorded")


def record(name: str, seconds: float, device, out_dir: str = OUT_DIR) -> tuple[str, np.ndarray]:
    input("  Press Enter, then speak after GO ... ")
    print("  GO")
    audio = sd.rec(int(seconds * SR), samplerate=SR, channels=1, dtype="int16", device=device)
    sd.wait()
    print("  stopped")
    peak = int(np.abs(audio).max())
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{name}.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(audio.tobytes())
    warn = "  WARNING: very quiet, check the mic" if peak < 1000 else ""
    warn += "  WARNING: clipped, move back" if peak >= 32000 else ""
    print(f"  saved {path}  peak={peak}/32767{warn}")
    return path, audio


def main(a: argparse.Namespace) -> None:
    if a.list:
        print(sd.query_devices())
        return
    device = a.device
    print("input device:", sd.query_devices(device, "input")["name"])
    if a.cases:
        guided_cases(a, device)
    elif a.all:
        for name, phrase in M1_COMMANDS:
            print(f'\nSay: "{phrase}"')
            record(name, a.seconds, device)
            time.sleep(0.3)
    elif a.name:
        record(a.name, a.seconds, device)
    else:
        raise SystemExit("Use --cases FILE, --all, --name NAME or --list")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--all", action="store_true", help="record the five M1 commands")
    p.add_argument("--name", help="file name (without .wav) for a single recording")
    p.add_argument("--seconds", type=float, default=5.0)
    p.add_argument("--device", type=int, default=None, help="input device index from --list")
    p.add_argument("--list", action="store_true")
    p.add_argument("--cases", help="guided session for every case in this file (bench/cases.yaml)")
    p.add_argument("--redo", default="", help="with --cases: comma-separated ids to record again")
    main(p.parse_args())
