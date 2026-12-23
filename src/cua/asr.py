"""Streaming speech-to-text with Moonshine, on its own thread, from a WAV (real-time replay) or
the live microphone. Emits TranscriptEvent(utt_id, rev, text, final, t_ns) through a callback;
callers on asyncio pass `lambda ev: loop.call_soon_threadsafe(queue.put_nowait, ev)`.

Moonshine runs a decode pass inside add_audio() on the calling thread (CHALLENGES.md #7), so all
feeding happens on this module's thread and never blocks capture or inference.
"""
from __future__ import annotations

import collections
import io
import itertools
import queue
import wave
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from moonshine_voice import ModelArch, Transcriber, TranscriptEventListener, get_model_for_language, load_wav_file

ARCHES = {"small": ModelArch.SMALL_STREAMING, "medium": ModelArch.MEDIUM_STREAMING,
          "base": ModelArch.BASE_STREAMING, "tiny": ModelArch.TINY_STREAMING}
CHUNK_S = 0.05


@dataclass(frozen=True)
class TranscriptEvent:
    utt_id: int
    rev: int
    text: str
    final: bool
    t_ns: int


@dataclass
class ReplayInfo:
    """Filled by the replay thread. speech_end_ns is an ESTIMATE from an energy threshold."""
    t0_ns: int = 0
    speech_end_ns: Optional[int] = None
    feed_done_ns: Optional[int] = None
    done: threading.Event = field(default_factory=threading.Event)


_UTT_IDS = itertools.count(1)  # Moonshine line ids restart with every stream; ours never repeat


class _Bridge(TranscriptEventListener):
    def __init__(self, emit: Callable[[TranscriptEvent], None]):
        self.emit = emit
        self.revs: dict[int, int] = {}
        self.ids: dict[int, int] = {}

    def _send(self, line, final: bool) -> None:
        uid = self.ids.setdefault(line.line_id, next(_UTT_IDS))
        rev = self.revs.get(uid, 0) + 1
        self.revs[uid] = rev
        self.emit(TranscriptEvent(uid, rev, line.text, final, time.perf_counter_ns()))

    def on_line_started(self, e):
        """New speech began: an event with no text yet (rev 0), so agents can wait for its words."""
        uid = self.ids.setdefault(e.line.line_id, next(_UTT_IDS))
        self.emit(TranscriptEvent(uid, 0, "", False, time.perf_counter_ns()))

    def on_line_text_changed(self, e):
        if not e.line.is_complete:
            self._send(e.line, False)

    def on_line_completed(self, e):
        self._send(e.line, True)


class SpeechListener:
    def __init__(self, on_event: Callable[[TranscriptEvent], None], arch: str = "small",
                 update_interval: float = 0.2, options: Optional[dict] = None):
        model_path, model_arch = get_model_for_language("en", ARCHES[arch])
        self._tr = Transcriber(model_path=model_path, model_arch=model_arch, update_interval=update_interval,
                               options=options or None)
        self._update_interval = update_interval
        self.on_event = on_event
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._ring: collections.deque = collections.deque(maxlen=400)  # (t_ns at block end, samples, rate)

    def set_keyterms(self, terms: list[str]) -> None:
        """Bias recognition towards these words (applies to streams started after this)."""
        self._tr.set_keyterms(terms)

    def _keep(self, samples: np.ndarray, sr: int) -> None:
        """Remember recent audio (about 20 s) so a command's clip can go to the Skydive planner."""
        self._ring.append((time.perf_counter_ns(), samples, sr))

    def clip_wav(self, t_from_ns: int, t_to_ns: int) -> Optional[bytes]:
        """16-bit mono WAV of the audio heard between two times, or None if there is none."""
        blocks = [(s, sr) for t, s, sr in list(self._ring) if t_from_ns <= t <= t_to_ns]
        if not blocks:
            return None
        sr = blocks[0][1]
        pcm = (np.clip(np.concatenate([s for s, r in blocks if r == sr]), -1, 1) * 32767).astype("<i2")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(pcm.tobytes())
        return buf.getvalue()

    def _new_stream(self):
        stream = self._tr.create_stream(update_interval=self._update_interval)
        stream.add_listener(_Bridge(lambda ev: self.on_event(ev)))
        stream.start()
        return stream

    def replay_wav(self, path: Path, pad_s: float = 2.0, energy: float = 0.01) -> ReplayInfo:
        """Feed a WAV at real-time speed on a background thread, then silence so the VAD closes."""
        data, sr = load_wav_file(str(path))
        audio = np.concatenate([np.asarray(data, np.float32), np.zeros(int(pad_s * sr), np.float32)])
        info = ReplayInfo()

        def run():
            stream = self._new_stream()
            step = int(CHUNK_S * sr)
            t0 = time.perf_counter()
            info.t0_ns = time.perf_counter_ns()
            try:
                for i, s in enumerate(range(0, len(audio), step)):
                    if self._stop.is_set():
                        break
                    delay = t0 + i * CHUNK_S - time.perf_counter()
                    if delay > 0:
                        time.sleep(delay)
                    chunk = audio[s:s + step]
                    if float(np.sqrt(np.mean(chunk ** 2))) > energy:
                        info.speech_end_ns = info.t0_ns + int((s + len(chunk)) / sr * 1e9)
                    stream.add_audio(chunk.tolist(), sr)
                    self._keep(chunk, sr)
                info.feed_done_ns = time.perf_counter_ns()
                stream.stop()
            finally:
                stream.close()
                info.done.set()

        self._stop.clear()
        self._thread = threading.Thread(target=run, daemon=True, name="asr-replay")
        self._thread.start()
        return info

    def start_mic(self, device: Optional[int] = None) -> None:
        """Live microphone, 16 kHz mono. Audio blocks go through a queue to the feeding thread."""
        import sounddevice as sd

        q: queue.Queue = queue.Queue()

        def run():
            stream = self._new_stream()
            with sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=800,
                                device=device, callback=lambda d, n, t, s: q.put(d[:, 0].copy())):
                while not self._stop.is_set():
                    try:
                        block = q.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    if float(np.sqrt(np.mean(block ** 2))) > 0.01:  # speech-end estimate (Skydive timing)
                        self.last_voice_ns = time.perf_counter_ns()
                    stream.add_audio(block.tolist(), 16000)
                    self._keep(block, 16000)
            stream.stop()
            stream.close()

        self._stop.clear()
        self.last_voice_ns = 0
        self._thread = threading.Thread(target=run, daemon=True, name="asr-mic")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
