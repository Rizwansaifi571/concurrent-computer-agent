"""Record 16 kHz mono 16-bit WAVs from the microphone, for the speech tests and benchmark.

  python scripts/record_wav.py --list                 # show input devices
  python scripts/record_wav.py --all                  # guided: the five M1 commands
  python scripts/record_wav.py --name my_cmd --seconds 4

Each recording starts when you press Enter, lasts a fixed time, and is saved to bench/audio/.
Speak right after "GO" and then stay silent until it stops: the trailing silence is what lets
the speech-to-text decide you have finished.
"""
import argparse
import os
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


def record(name: str, seconds: float, device) -> str:
    input("  Press Enter, then speak after GO ... ")
    print("  GO")
    audio = sd.rec(int(seconds * SR), samplerate=SR, channels=1, dtype="int16", device=device)
    sd.wait()
    print("  stopped")
    peak = int(np.abs(audio).max())
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{name}.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(audio.tobytes())
    warn = "  WARNING: very quiet, check the mic" if peak < 1000 else ""
    warn += "  WARNING: clipped, move back" if peak >= 32000 else ""
    print(f"  saved {path}  peak={peak}/32767{warn}")
    return path


def main(a: argparse.Namespace) -> None:
    if a.list:
        print(sd.query_devices())
        return
    device = a.device
    print("input device:", sd.query_devices(device, "input")["name"])
    if a.all:
        for name, phrase in M1_COMMANDS:
            print(f'\nSay: "{phrase}"')
            record(name, a.seconds, device)
            time.sleep(0.3)
    elif a.name:
        record(a.name, a.seconds, device)
    else:
        raise SystemExit("Use --all, --name NAME or --list")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--all", action="store_true", help="record the five M1 commands")
    p.add_argument("--name", help="file name (without .wav) for a single recording")
    p.add_argument("--seconds", type=float, default=5.0)
    p.add_argument("--device", type=int, default=None, help="input device index from --list")
    p.add_argument("--list", action="store_true")
    main(p.parse_args())
