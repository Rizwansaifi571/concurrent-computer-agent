"""Make SYNTHETIC WAVs of the five M1 commands with Moonshine's on-device text-to-speech.

Only for smoke-testing the pipeline before real recordings exist. Results from these files are
labelled synthetic and are never mixed with results from the user's own voice.
"""
import os
import wave

import numpy as np
from moonshine_voice.tts import TextToSpeech

OUT = os.path.join("bench", "audio", "synthetic")
COMMANDS = [
    ("m1_01_click_save", "click the save button"),
    ("m1_02_type_hello", "type hello world"),
    ("m1_03_scroll_down", "scroll down"),
    ("m1_04_red_no_blue", "click the red, no, the blue button"),
    ("m1_05_submit_stop", "click submit, actually stop"),
]

tts = TextToSpeech().language("en_us").voice("kokoro_af_heart")
tts.load()
os.makedirs(OUT, exist_ok=True)
for name, phrase in COMMANDS:
    samples, sr = tts.synthesize(phrase)
    pcm = np.concatenate([np.zeros(int(0.3 * sr)), np.asarray(samples, np.float32)])
    pcm16 = (np.clip(pcm, -1, 1) * 32767).astype(np.int16)
    path = os.path.join(OUT, f"{name}.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm16.tobytes())
    print(f"{path}  sr={sr}  seconds={len(pcm16) / sr:.2f}  '{phrase}'")
