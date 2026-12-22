"""M1-d: Moonshine streaming speech-to-text on a WAV fed at real-time speed.

Prints timestamped partial and final transcripts, CPU use, when the text last changed
(stability), and F = speech end -> final transcript. Speech end is estimated two ways:
  energy: end of the last 50 ms chunk whose RMS is above a threshold (single-utterance WAVs)
  vad:    end of the line's audio segment as reported by Moonshine's VAD
Both are ESTIMATES. Hand-marked last-word times come later, in the benchmark.
Word timestamps are not used: on the sample WAV they were inconsistent with line times
(see CHALLENGES.md).

Checked against moonshine-voice 0.1.6 as installed: ModelArch.SMALL_STREAMING,
get_model_for_language(lang, arch), Transcriber(model_path, model_arch, update_interval, options),
Transcriber.create_stream(update_interval), Stream.add_listener/start/add_audio/stop/close,
TranscriptEventListener.on_line_text_changed/on_line_completed, line.start_time/duration.
Events fire synchronously inside add_audio() on the feeding thread.
"""
import argparse
import json
import os
import re
import statistics
import threading
import time

import numpy as np
import psutil
import moonshine_voice as mv
from moonshine_voice import (ModelArch, Transcriber, TranscriptEventListener, get_assets_path,
                             get_model_for_language, load_wav_file)

CHUNK_S = 0.05
ARCHES = {"small": ModelArch.SMALL_STREAMING, "medium": ModelArch.MEDIUM_STREAMING,
          "base": ModelArch.BASE_STREAMING, "tiny": ModelArch.TINY_STREAMING}


def norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s.lower()).split())


class Log(TranscriptEventListener):
    def __init__(self, t0: float):
        self.t0 = t0
        self.lines: dict[int, dict] = {}

    def _now(self) -> float:
        return (time.perf_counter() - self.t0) * 1000

    def on_line_text_changed(self, e):
        t = self._now()
        d = self.lines.setdefault(e.line.line_id, {"changes": []})
        d["changes"].append((round(t, 1), e.line.text))
        print(f"{t:9.1f} ms  PARTIAL  {e.line.text!r}")

    def on_line_completed(self, e):
        t = self._now()
        d = self.lines.setdefault(e.line.line_id, {"changes": []})
        d.update(final_ms=round(t, 1), text=e.line.text,
                 line_end_audio_s=round(e.line.start_time + e.line.duration, 3),
                 decode_ms=e.line.last_transcription_latency_ms)
        print(f"{t:9.1f} ms  FINAL    {e.line.text!r}")


def cpu_sampler(proc: psutil.Process, out: list, stop: threading.Event) -> None:
    proc.cpu_percent(None)
    while not stop.wait(0.1):
        out.append(proc.cpu_percent(None))  # % of one core; can exceed 100


def main(a: argparse.Namespace) -> None:
    options = dict(kv.split("=", 1) for kv in a.options.split(",")) if a.options else {}
    model_path, model_arch = get_model_for_language("en", ARCHES[a.arch])
    print("model", mv.model_arch_to_string(model_arch), model_path, "options", options)
    tr = Transcriber(model_path=model_path, model_arch=model_arch,
                     update_interval=a.update_interval, options=options)

    data, sr = load_wav_file(a.wav)
    audio = np.asarray(data, np.float32)
    print(f"wav {a.wav} sr={sr} seconds={len(audio) / sr:.2f}")
    audio = np.concatenate([audio, np.zeros(int(a.pad * sr), np.float32)])  # let the VAD close

    step = int(CHUNK_S * sr)
    proc, cpu, stop_cpu = psutil.Process(), [], threading.Event()
    threading.Thread(target=cpu_sampler, args=(proc, cpu, stop_cpu), daemon=True).start()
    cpu_t0, wall0 = proc.cpu_times(), time.perf_counter()

    t0 = time.perf_counter()
    log = Log(t0)
    stream = tr.create_stream(update_interval=a.update_interval)
    stream.add_listener(log)
    stream.start()
    energy_end_audio_s, max_lag_ms = None, 0.0
    for i, s in enumerate(range(0, len(audio), step)):
        target = t0 + i * CHUNK_S
        delay = target - time.perf_counter()
        if delay > 0:
            time.sleep(delay)  # real-time pacing on an absolute schedule
        else:
            max_lag_ms = max(max_lag_ms, -delay * 1000)  # a decode pass made us late
        chunk = audio[s:s + step]
        if float(np.sqrt(np.mean(chunk ** 2))) > a.energy:
            energy_end_audio_s = (s + len(chunk)) / sr
        stream.add_audio(chunk.tolist(), sr)
    feed_done_ms = (time.perf_counter() - t0) * 1000
    stream.stop()  # flushes; any line completed here was forced, not VAD-closed
    stop_ms = (time.perf_counter() - t0) * 1000
    stream.close()
    stop_cpu.set()
    cpu_t1, wall = proc.cpu_times(), time.perf_counter() - wall0
    cores = ((cpu_t1.user - cpu_t0.user) + (cpu_t1.system - cpu_t0.system)) / wall

    rows = []
    finals = [d for d in log.lines.values() if "final_ms" in d]
    for d in finals:
        forced = d["final_ms"] >= feed_done_ms
        last_change = d["changes"][-1][0] if d["changes"] else None
        # audio time t is fed at wall time ~ t (absolute schedule), so audio seconds map to ms
        vad_end = d["line_end_audio_s"] * 1000
        row = {
            "wav": os.path.basename(a.wav), "arch": a.arch, "text": d["text"],
            "final_ms": d["final_ms"], "forced_by_stop": forced,
            "last_partial_change_ms": last_change,
            "vad_end_ms": round(vad_end),
            "F_vad_ms_est": round(d["final_ms"] - vad_end),
            "stable_vs_vad_end_ms": round(last_change - vad_end) if last_change else None,
            "decode_ms": d["decode_ms"],
        }
        rows.append(row)
    if len(finals) == 1 and energy_end_audio_s is not None:  # energy estimate only makes sense for one utterance
        rows[0]["energy_end_ms"] = round(energy_end_audio_s * 1000)
        rows[0]["F_energy_ms_est"] = round(rows[0]["final_ms"] - energy_end_audio_s * 1000)
        rows[0]["stable_vs_energy_end_ms"] = (round(rows[0]["last_partial_change_ms"] - energy_end_audio_s * 1000)
                                             if rows[0]["last_partial_change_ms"] else None)
    if a.intent and rows:  # head start: first partial holding every intent word (action + target)
        want = norm(a.intent).split()
        hit = next(((t, txt) for d in log.lines.values() for t, txt in d["changes"]
                    if all(w in norm(txt).split() for w in want)), None)
        ends = {"energy": rows[0].get("energy_end_ms"), "vad": rows[-1]["vad_end_ms"]}
        rows[-1]["intent"] = a.intent
        rows[-1]["intent_first_seen_ms"] = hit[0] if hit else None
        rows[-1]["intent_first_partial"] = hit[1] if hit else None
        for k, end in ends.items():
            rows[-1][f"head_start_vs_{k}_end_ms"] = round(end - hit[0]) if (hit and end is not None) else None
    if a.expect and rows:
        heard = " ".join(r["text"] for r in rows)
        rows[-1]["expected"], rows[-1]["correct"] = a.expect, norm(heard) == norm(a.expect)

    summary = {"wav": os.path.basename(a.wav), "arch": a.arch, "update_interval": a.update_interval,
               "options": options, "lines": len(rows), "feed_max_lag_ms": round(max_lag_ms, 1),
               "stop_flush_ms": round(stop_ms - feed_done_ms, 1),
               "cpu_cores_avg": round(cores, 2), "cpu_pct_peak": max(cpu) if cpu else None,
               "rss_mb": round(proc.memory_info().rss / 2**20)}
    print("\n--- per final line ---")
    for r in rows:
        print(json.dumps(r))
    print("--- run ---")
    print(json.dumps(summary))
    os.makedirs("logs", exist_ok=True)
    with open("logs/m1_asr.jsonl", "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({**r, "run": summary}) + "\n")
    fs = [r["F_vad_ms_est"] for r in rows if not r["forced_by_stop"]]
    if fs:
        print(f"F_vad estimate (VAD-closed lines): n={len(fs)} p50={statistics.median(fs):.0f} ms "
              f"min={min(fs)} max={max(fs)}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--wav", default=str(get_assets_path() / "two_cities.wav"))
    p.add_argument("--arch", choices=list(ARCHES), default="small")
    p.add_argument("--update-interval", type=float, default=0.2, help="seconds between decode passes")
    p.add_argument("--pad", type=float, default=2.0, help="seconds of silence appended")
    p.add_argument("--energy", type=float, default=0.01, help="RMS threshold for the energy estimate")
    p.add_argument("--expect", default="", help="expected transcript, for a correctness check")
    p.add_argument("--options", default="", help="Moonshine C options, e.g. vad_window_duration=0.3")
    p.add_argument("--intent", default="", help="action + target words, e.g. 'click save'; reports when a "
                   "partial first contains all of them (positive head start = before speech end)")
    main(p.parse_args())
