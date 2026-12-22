"""Settings and the API key. The key is read from .env only and is never printed or logged."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    # Gemini (same model in every architecture)
    model: str = "gemini-3.5-flash-lite"
    api_version: str = "v1beta"
    media_resolution: str = "low"      # M1: 336 input tokens, 100% hits on the synthetic image
    keepalive_s: float = 120.0         # httpx2 default is 5 s (CHALLENGES.md #1)
    max_output_tokens: int = 256
    call_timeout_s: float = 6.0        # total per inference, including the one 503 retry
    retries_on_503: int = 1
    # Execution checks
    expiry_ms: int = 1500              # frame age at action time, from when INFER took it
    roi_px: int = 96
    roi_max_mean_diff: float = 8.0     # mean abs pixel diff (0-255) allowed in the target patch
    verify_timeout_s: float = 0.7
    # Speech
    asr_arch: str = "small"
    # Frozen in Part B (bench/asr_sweep.py, logs/asr_sweep.jsonl) for BOTH architectures:
    # decode cadence ~554 ms -> ~103 ms, F p50 595 -> 426 ms, same accuracy (estimates, n=8 WAVs).
    asr_update_interval: float = 0.1
    asr_options: tuple = (("transcription_interval", "0.1"), ("vad_window_duration", "0.25"))
    # Optional modes, OFF by default and reported separately from the same-model comparison
    hedge_after_ms: Optional[int] = None   # --hedge N
    fast_path: bool = False                # --fast-path
    # Test window restriction
    window_title_prefix: str = "SCOGO-TEST"
    jpeg_quality: int = 80
    log_dir: Path = ROOT / "logs"


def load_api_key() -> str:
    """Load GEMINI_API_KEY from .env, warning if an environment variable would override it."""
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if os.environ.get(name):
            print(f"WARN: {name} is set in the environment and overrides .env", file=sys.stderr)
    load_dotenv(ROOT / ".env", override=False)
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
    return key
