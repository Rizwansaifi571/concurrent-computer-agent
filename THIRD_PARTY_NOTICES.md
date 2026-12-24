# Third-party notices

This project's own code is MIT-licensed (see [LICENSE](LICENSE)). It uses the libraries, models,
voices and services below. None of them is copied into this repository except the synthetic
speech files in `bench/audio/synth/`, which were generated with the Kokoro voices listed below.

Library licences were read from the installed packages' metadata (Python 3.12, this project's
`.venv`). **UNCONFIRMED** marks a licence we could not check from a licence file or package
metadata.

## Libraries (requirements.txt)

| Library | Version | Licence |
|---|---|---|
| google-genai | 3.12.0 | Apache-2.0 |
| httpx2 (used by google-genai) | 2.18.1 | BSD-3-Clause |
| moonshine-voice (code) | 0.1.6 | MIT |
| windows-capture | 2.0.1 | MIT |
| uiautomation | 2.0.29 | Apache-2.0 |
| comtypes (used by uiautomation) | 1.5.0 | MIT |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| opencv-python | 5.1.0.95 | Apache-2.0 |
| pydantic | 2.14.4 | MIT |
| python-dotenv | 1.2.4 | BSD-3-Clause |
| psutil | 7.2.2 | BSD-3-Clause |
| sounddevice | 0.5.6 | MIT |
| pytest (tests only) | 9.2.0 | MIT |

`moonshine-voice` ships `moonshine.dll` and `onnxruntime.dll`. ONNX Runtime is published by
Microsoft under the MIT licence; the licence of the bundled build was **UNCONFIRMED** (no licence
file in the package).

## Benchmark-only libraries (requirements-bench.txt)

| Library | Version | Licence |
|---|---|---|
| PySide6-Essentials (Qt for Python), with shiboken6 | 6.12.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only (used under LGPL-3.0, unmodified, as a separate installed package) |
| PyYAML | 6.0.5 | MIT |

## Models

| Model | Used for | Licence |
|---|---|---|
| Gemini `gemini-3.5-flash-lite` (Google, via the Gemini API) | choosing actions; real-app planner | Not open source. Use is governed by Google's Gemini API terms. Nothing of the model is distributed here. |
| Moonshine streaming English, small and medium (`small-streaming-en`, `medium-streaming-en`), downloaded by moonshine-voice | speech recognition | **UNCONFIRMED.** The package prints a "non-commercial Moonshine Community License" notice only for non-English models (`moonshine_voice/download.py`), which suggests the English models are not under it, but no licence file was found with the downloaded English models. See https://www.moonshine.ai/license. |
| Moonshine spelling model (`spelling-en`) | speech recognition helper | **UNCONFIRMED**, as above. |
| Kokoro-82M (hexgrad), through Moonshine text-to-speech | generating the synthetic benchmark speech | Apache-2.0 (huggingface.co/hexgrad/Kokoro-82M), as recorded in BENCHMARKS.md. |
| ZipVoice, through Moonshine text-to-speech (real-app mode `--speak` only, branch `skydive-mode`) | synthetic Indian-English test speech | **UNCONFIRMED.** |

## Voices

| Voice | Used for | Licence |
|---|---|---|
| kokoro_am_michael, kokoro_bf_emma, kokoro_bm_george | benchmark repeats 1, 2, 3 | Apache-2.0, released with Kokoro-82M; BENCHMARKS.md records that none is one of that release's CC-BY exceptions. |
| kokoro_af_heart | practice and development only | Apache-2.0, as above. |
| zipvoice_indian_male, zipvoice_indian_female | real-app mode `--speak` tests only (branch `skydive-mode`) | **UNCONFIRMED.** |

## Services

- Gemini API (Google): requests send a screenshot crop of the allowed window and the transcript
  (and, in real-app mode, the command's audio clip). Subject to Google's terms.
