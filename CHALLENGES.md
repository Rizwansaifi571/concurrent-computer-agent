# Challenges and solutions

Each entry: symptom, cause, fix, evidence. Raw data lives in `logs/` (JSONL).

## 1. "Warm" Gemini calls might not be reusing the connection

- **Symptom:** The latency probe spaces calls 5 s apart and calls everything after
  the first one "warm". If the HTTP client reconnects each time, every "warm" call
  secretly pays TCP + TLS setup again and the cold/warm split means nothing.
- **Cause:** google-genai 3.12.0 sends async requests through `httpx2.AsyncClient`
  (`google/genai/_api_client.py`, class `AsyncHttpx2Client`, default backend
  `'httpx2'`). httpx2's `Limits.keepalive_expiry` defaults to **5.0 s**
  (`httpx2/_config.py:172`), the same as our call spacing.
- **Fix:** Pass a longer expiry through the SDK's supported option, without patching
  the package:
  `HttpOptions(async_client_args={"limits": httpx2.Limits(max_connections=100,
  max_keepalive_connections=20, keepalive_expiry=120)})`. The SDK filters
  `async_client_args` against the `httpx2.AsyncClient` signature, and `limits` is a
  valid parameter. Exposed as `--keepalive` (default 120; 0 = library default).
- **Evidence:** A handler on the `httpcore2.connection` logger counts
  `connect_tcp.started` events per call. It counts only and never prints log text,
  so the API key (sent in the `x-goog-api-key` header) cannot leak.
  - Library default, 1 cold + 4 warm calls at 5 s: **2 of 4** warm calls opened a new TCP connection.
  - keepalive 120 s, same pattern: **0 of 4**.
  - Main runs with 120 s: **0 of 15**, **0 of 17** and **0 of 18** warm calls reconnected.
- **Lesson:** Connection reuse was real but small. Raw TCP connect to
  `generativelanguage.googleapis.com` measured p50 10 ms (n=10). That only reaches Google's
  nearest edge server, so it shows the local network leg is short; it does not show how the
  remaining time splits between Google's internal network, queueing and the model (see 2).

## 2. Gemini server time is high and erratic; 503 "high demand" errors

- **Symptom:** Warm `total_ms` ranged from 723 to 13,663 ms for the same 599- or
  336-token request. 10 of 60 warm calls (17%) failed with
  `503 UNAVAILABLE: This model is currently experiencing high demand`.
  Latency percentiles in this repo are computed over successful calls only, and the
  failure rate is always reported next to them.
- **Cause:** Time spent beyond the network edge, not in our client. The 503 text points to
  load on `gemini-3.5-flash-lite`:
  - TCP connect to the nearest Google edge is p50 10 ms;
  - no warm call reconnected;
  - SDK retries are off by default (`retry_args(None)` means `stop_after_attempt(1)`),
    so no long time hides a retry.
  - Runs were at 23:17–23:28 IST on 22 Dec (17:47–17:58 UTC, 09:47–09:58 US Pacific),
    US working hours, from the timestamps in `logs/m1_gemini.jsonl`. Free-tier
    requests may be served at lower priority than paid traffic under load
    (**unverified**).
- **Fix (so far):** None in code. The probe logs every 503 with its detail rather than
  hiding it. Options for Milestone 2/3: benchmark during US night hours, check the
  quota tier in AI Studio, and keep the "same model" rule. A bounded client-side
  retry would hurt latency and must be reported if used.
- **Evidence:** `logs/m1_gemini.jsonl`, runs `main_medium`, `main_low` and
  `main_low_half`.

## 3. Smaller images do not reduce Gemini input tokens at low media resolution

- **Symptom:** Downscaling the screenshot from 1280x720 to 640x360 cut the JPEG from
  31,815 to 11,116 bytes, but input tokens stayed at 336.
- **Cause:** With `media_resolution=LOW`, the image token count is fixed by the
  setting, not by pixel size.
- **Fix:** Use `media_resolution` (medium 599 tokens, low 336 tokens) to control
  model cost. Downscaling only saves upload bytes, which matter little at 10 ms RTT.
- **Evidence:** runs `main_low` and `main_low_half` in `logs/m1_gemini.jsonl`.

## 4. A screenshot captured the API key from an open editor tab

- **Symptom:** The M1 capture test saved a full-screen PNG. `.env` was open in VS Code,
  so the key was readable in the image.
- **Cause:** The agent's eyes are the whole screen. Anything visible, including secrets,
  ends up in captures, and in Milestone 2 those captures are sent to Gemini.
- **Fix:** Deleted both PNGs (they were git-ignored and never committed). The key must
  be rotated in AI Studio, because the image was viewed during review. Rotated on 23 Dec;
  the old Windows environment variable was removed and `.env` is now the only source. For Milestone 2:
  - keep secret files closed while the agent runs, and say so in the README;
  - consider capturing only the target window (windows-capture supports `window_hwnd`)
    instead of the whole desktop, which also reduces what the model sees;
  - never save captures by default.
- **Evidence:** found by visually checking `captures/m1_frame_moving.png` during M1-c.

## 5. Copying each frame out of native memory costs about 10 ms

- **Symptom:** With windows-capture, `frame.frame_buffer` is a zero-copy view of native
  memory and must be copied inside the callback. The copy of a 1920x1080 BGR frame
  measured p50 10.35 ms (static) and 10.42 ms (moving).
- **Cause:** About 6 MB per copy. At 30 fps that keeps roughly a third of one core busy
  on the capture thread, even when no inference is running.
- **Fix:** Copy the whole BGRA buffer instead of slicing to BGR. The view is C-contiguous,
  so `frame_buffer.copy()` is one block copy, while `[:, :, :3].copy()` is a strided copy.
  Convert BGRA to BGR only when INFER takes a frame. Measured on the same 119 real frames:
  BGR slice copy p50 14.07 ms, BGRA copy p50 1.51 ms, `np.copyto` into a reused buffer p50
  0.55 ms; deferred `cvtColor` p50 1.63 ms (n=20), pixels identical. Kept `.copy()`: the
  reused buffer is faster but a reader could see a half-written frame without double
  buffering.
- **Evidence:** `logs/m1_capture.jsonl`, `logs/m1_frame_copy.jsonl` (`scripts/m1_05_frame_copy.py`).

## 6. Moonshine word timestamps did not line up with line times

- **Symptom:** With `word_timestamps=true` on the bundled `two_cities.wav` (48 kHz), the
  last word of line 1 ended at 0.99 s although the line's audio ran to 4.93 s. Other lines
  were off by varying amounts, so it is not a fixed offset.
- **Cause:** Not found. A sample-rate mismatch (48 kHz input, 16 kHz model) is a guess
  and is **unverified**.
- **Fix:** F is not computed from word timestamps. Speech end is estimated from an energy
  threshold (single-utterance WAVs) and from the VAD line end, both labelled estimates.
  The benchmark will use hand-marked last-word times.
- **Evidence:** `logs/m1_asr.jsonl` (the run with `word_timestamps` in its options).

## 7. A Moonshine decode pass blocks the thread that feeds audio

- **Symptom:** Feeding the WAV in 50 ms chunks on a fixed schedule, some chunks were late
  by up to 172–380 ms.
- **Cause:** `Stream.add_audio()` runs the decode pass and fires listener events on the
  calling thread. The library also stretches the gap between passes to at least the
  duration of the last pass, so on long lines partials arrived about every 0.5 s even
  with `update_interval=0.2`.
- **Fix (M2):** Run ASR on its own thread and hand events to asyncio with
  `loop.call_soon_threadsafe`, so a slow pass never stalls capture or inference.
- **Evidence:** `feed_max_lag_ms` in `logs/m1_asr.jsonl`.

## 8. The usual SendInput coordinate formula lands one pixel short

- **Symptom:** A unit test that maps every pixel to SendInput's 0-65535 range and back
  failed for 7 of 1920 columns and 3 of 1080 rows (e.g. x=1 came back as x=0).
- **Cause:** `round(x * 65535 / (W - 1))` (a widely copied formula, also in our blueprint)
  can produce a value that, mapped back as `floor(n * W / 65536)`, falls in the previous
  pixel.
- **Fix:** Aim at the pixel's centre: `int((x + 0.5) * 65536 / W)`. It round-trips every
  pixel and stays at or below 65535. The test now covers every pixel, all four corners and
  a negative virtual-desktop origin.
- **Evidence:** `tests/test_coords.py` (19 passing). The real landing pixel is checked with
  `GetCursorPos` after each click in `m1_04_click_verify.py` (`landed_exact`).

## 9. SendInput call time varies from under 1 ms to over 70 ms

- **Symptom:** In 10 live clicks, the single `SendInput` call (move + down + up) took
  p50 8.97 ms, p90 71.66 ms, max 73.10 ms, min 0.84 ms. All 10 clicks landed and verified.
- **Cause:** Not proven. SendInput returns only after low-level mouse hooks installed by
  other programs have processed the events; monitoring and overlay software running on
  this laptop may install such hooks. **Unverified.**
- **Fix:** None yet. X is reported with its spread, not just the median.
- **Evidence:** `logs/m1_click.jsonl`.

## 10. Tk widgets are almost invisible to UI Automation

- **Symptom:** In the extended test app, UIA found no `EditControl` and no `ListControl`,
  so the test setup could not locate the text box.
- **Cause:** Tk draws its own widgets. In the UIA tree the Entry and Listbox are unnamed
  `PaneControl`s of class `TkChild`, and the buttons are `ButtonControl`s with an empty
  `Name` (seen with `uiautomation.WalkControl` on the test window).
- **Fix:** Safety does not depend on names: the executor checks that the control under the
  point belongs to the test window's process id and top-level window handle. For test setup
  the test app reports its own text-box centre in its `ready` event. Name-based UIA
  verification ("the control is called Save") is not possible with Tk; the benchmark judges
  results from the app's own event log instead.
- **Evidence:** UIA tree dump of the test window; the pre-check at the reported entry centre
  returned `PaneControl` with the app's pid and handle.

## 11. A misheard correction word ("no" -> "Know") disables the correction rule

- **Symptom:** Synthetic WAV "click the red, no, the blue button" was transcribed as
  "Click the red Know the Blue button." (Moonshine small-streaming).
- **Cause:** Our correction rule looks for the word "no"; a homophone defeats it. The
  target check then sees both "red" and "blue" as spoken, so it would accept a click on Red.
  Only the model's own reading would stop the wrong click.
- **Fix:** Not fixed yet; needs a decision (e.g. treat "know" between two targets as a
  correction, or require one target when two colours are spoken). Must be re-tested on the
  user's own recording, which may not show the error.
- **Evidence:** `logs/m1_asr.jsonl` and `logs/m1_e2e.jsonl`, run `m1e2e-synthetic-5538cc`
  (that case timed out at Gemini, so no click was sent).

## 12. Typed text takes the transcript's capital letters

- **Symptom:** "type hello world" typed "Hello World"; the test oracle expects "hello world".
- **Cause:** Moonshine capitalises words in its transcript ("Type Hello World."); Gemini
  copies that text and `text_allowed` compares case-insensitively, so it passes.
- **Fix:** Not fixed; needs a rule for case (speech carries none). Options: lower-case
  unless the user says "capital", or keep the transcript's casing and relax the oracle.
- **Evidence:** run `m1e2e-synthetic-5538cc`, case `m1_02_type_hello`.

## 13. A minimized test window passed the safety checks, then crashed the crop

- **Symptom:** Full synthetic run `m1e2e-synthetic-6c0756` crashed with
  `ValueError: empty crop for (-31992, -32000, -31809, -31966)`. Case 1's answer took 3.1 s,
  the screen changed under the target, and the retry found the window minimized.
- **Cause:** Windows moves a minimized window to (-32000, -32000). UI Automation's
  `ControlFromPoint` there still returns that window's own caption buttons ("Maximize"),
  which carry our process id and window handle, so the obstruction check and the click
  pre-check both passed. Reproduced by minimizing our own test window from code.
  Who or what minimized it during the user's run is not known.
- **Fix:** `window_visible()` rejects a minimized window or one not fully on the desktop
  (`WINDOW_MINIMIZED`, `WINDOW_OFFSCREEN`). It runs before the crop and again in the
  executor right before any input.
- **Evidence:** reproduction script: before the fix `unobstructed: True` for the minimized
  window, after it `False` with `WINDOW_MINIMIZED`; new test `test_window_must_be_visible`.

## 14. Partials every ~550 ms although update_interval was 0.2 s

- **Symptom:** Partial transcripts arrived about every 550-600 ms, which delayed both the
  final transcript (F) and the moment a partial first held action + target (S).
- **Cause:** The Python `update_interval` only decides when we *ask* for a pass. The
  Moonshine C++ engine has its own `transcription_interval` option (found in the DLL's
  strings; the DLL rejects unknown option names, so acceptance proves it exists). Its
  default behaves like ~0.5 s and overrides our faster requests.
- **Fix:** Freeze `transcription_interval=0.1`, `update_interval=0.1` and
  `vad_window_duration=0.25` in `Settings` for both architectures. Keyterms showed no gain
  and stay off. `vad_window_duration=0.15` gave lower F (p50 298 ms) but was not chosen:
  the test WAVs only contain pauses of 50-220 ms, so they cannot show whether a human pause
  before "no" would split the utterance and let "click the red" run on its own.
- **Evidence:** `bench/asr_sweep.py`, `logs/asr_sweep.jsonl` (8 WAVs: 5 synthetic, 3 voice;
  F and S are estimates from an energy-based end of speech). Pass gap 554 -> 103 ms,
  F p50 595 -> 426 ms, S p50 +412 -> +96 ms, accuracy 7/8 in every setting, CPU
  0.33 -> 0.68 cores.

## 15. Test app rebuilt with Qt so UI Automation sees control names

- **Symptom:** With Tk, UI Automation could not name any control (#10), so the agent could
  not check "the control under the point is called Save" before clicking.
- **Cause:** Tk draws its own widgets; Qt 6 implements UI Automation providers.
- **Fix:** `bench/test_app.py` now uses PySide6 (benchmark-only, `requirements-bench.txt`).
  UI Automation lists `ButtonControl 'Save'`... `'Blue'`, `EditControl 'Name'`,
  `ListControl 'Items'` with `ListItemControl 'Item 01'`..., and reports disabled buttons.
  Before a click the executor now requires the control's name to equal the target and the
  control to be enabled (`NAME_MISMATCH`, `DISABLED`); title-bar buttons are never targets.
  New app commands: `move <Button> <delay_ms>`, `layout <0|1>`, `disable/enable <Button>`.
- **Evidence:** UIA tree dump of the Qt window; synthetic baseline run
  `m1e2e-synthetic-072d6c`: 4/5 correct, Blue clicked for "red know blue" (last-named rule).

## 16. Unexplained Blue click during a cancelled command

- **Symptom:** In `m1e2e-synthetic-072d6c`, case 5 ("click submit, actually stop") was
  cancelled before any request or input, yet the test app reported a click on Blue after
  its reset. The agent's log has no input for that case.
- **Cause:** Not found. Blue had keyboard focus after case 4 clicked it; in Qt a Space key
  press also clicks the focused button, so any key press reaching the window would do this.
  **Unverified.** Not reproduced in `m1e2e-synthetic-0e52b5`.
- **Fix:** None yet. The runner now logs every app event with its timestamp
  (`app_events`), so a repeat can be placed exactly.
- **Evidence:** `logs/m1_e2e.jsonl`.

## 17. Concurrent agent: bugs the fake-planner tests caught

- **Symptom / cause / fix:**
  - "click Cancel" counted as a correction, so speculation on it was cancelled at once:
    `has_correction` now ignores stop/cancel when it is the object of a click (same rule as A1).
  - `Observer` named its stop flag `_stop`, which hides an internal method of
    `threading.Thread` ("'Event' object is not callable" on teardown): renamed `_halt`.
  - The change detector (mean of a 64x36 thumbnail diff > 2) missed a small moving element
    (10 changes in 30 s): it now counts a change when >= 2 thumbnail pixels move by > 16
    grey levels (screen capture has no sensor noise).
  - The result log passed `arch` twice (`TypeError`), which would also have failed with the
    real `EventLog`; any unexpected error in a command is now reported as
    `FAILED / INTERNAL_ERROR` instead of being lost.
- **Evidence:** `tests/test_concurrent.py` (13 tests, stable over three repeats).

## 18. The model picked Red for "click the red know the blue button"

- **Symptom:** In `m1e2e-synthetic-95321c` both architectures were refused with
  `TARGET_MISMATCH`: Gemini returned Red; the last-named rule (A3) blocked it, so Red was
  never clicked. In an earlier run the same input gave Blue: the model is not consistent.
- **Cause:** The speech model heard "no" as "know"; without the correction word the model
  read the sentence literally.
- **Fix:** One sentence in the shared system prompt (same for both architectures): if more
  than one control is named, the user means the last one.
- **Evidence:** `m1e2e-synthetic-e13c61`: Blue clicked in both architectures (one run each).

## 19. One unexplained "window obstructed" in a concurrent run

- **Symptom:** In `m1e2e-synthetic-a66450` the area around Save changed during a 3.5 s model
  call, and the fresh frame for the re-infer was refused as `WINDOW_OBSTRUCTED`.
- **Cause:** Not found; not reproduced in the next four runs. **Unverified.**
- **Fix:** The obstruction check now logs the point, control type and process name of what
  covers the window (never screen content), so a repeat can be identified.

## 20. The slow tail of Gemini: hedging and a local fast path (optional modes)

- **Symptom:** Warm Gemini calls range from about 1 s to over 13 s, with occasional 503s;
  that tail, not orchestration, decides most end-to-end times.
- **Simulation (offline, `bench/sim_hedge.py`, independent response times ASSUMED, 60 warm
  low-media calls, failures count as infinitely slow):** no hedge P50 4353 / P90 13663 ms,
  8.4% no answer; duplicate after 1000 ms P50 2078 / P90 7417 ms, 0.7% no answer, 1.85
  requests per command; after 1500 ms P90 7506 ms at 1.60 requests per command. Slow
  responses are likely correlated under congestion, so this probably overstates the gain.
- **Fix (both OFF by default, reported separately from the same-model comparison):**
  `--hedge MS` sends one duplicate when there is no first token after MS and uses the first
  valid answer; `--fast-path` clicks a simple spoken click on exactly one enabled control
  with that name without the model, through all the same checks, never for destructive
  targets.
- **Evidence (synthetic voice, click commands, one run each):** hedge 1000 ms: 2 duplicates
  sent, the first request won both times (no gain, 2 extra requests) in a fast session.
  Fast path: "click the Save button" 378 ms (sequential) and 349 ms (concurrent) from the
  estimated end of speech to the click; the red/blue correction correctly used the model.

## 21. The cap did not count 503 retries
- **Symptom:** `Agent.requests` went up once per model call, but a call that hit a 503 and
  retried sent two HTTP requests. A hedged call counted its duplicate, a retried one did not.
- **Cause:** the counter sat in `pipeline.infer`, one level above the retry loop in `llm.Planner.plan`.
- **Fix:** `Planner.sent` counts every HTTP request at the moment it is sent (`_once`), with
  timestamps for pacing; `bench/ledger.py` keeps the milestone total across scripts, and every
  script checks "ledger + worst case of the next step <= cap" before the step.
- **Evidence:** smoke runs logged 6 + 3 requests in `bench/results/requests_m3.jsonl`, equal to
  the warm-ups plus the `llm_done` events in `logs/bench.jsonl`.

## 22. The first six Milestone 3 recordings say other phrases
- **Symptom:** in the first benchmark smoke test (`bench/results/smoke-a1.jsonl`) all 4 trials
  ended in MODEL_NOOP. The agent heard "Open youtube" and "Can you open Linkedin?" for
  "click the cancel button" and "click blue".
- **Cause:** not the code. An offline transcription of `bench/audio/m3/c01`-`c06` gives "Hello.",
  "Open the browser and | Open Youtube.", "I want you to open file explorer", "Can you open
  Linkedin?", "Open 'Kereminati' video on youtube." and nothing (c06 starts at 4.9 s of a 5 s take).
- **Fix:** none in code. The model refusing to act was the correct, safe behaviour. All 25
  recordings are needed with the phrases in `bench/cases.yaml`. The six files were not changed.
- **Evidence:** smoke-a1 trial rows (transcript, action noop), and the offline transcripts above.

## 23. A split utterance leaked into the next concurrent trial
- **Symptom:** the c02 smoke trial sent 2 requests in the concurrent run: one for "Open the browser
  and" and one for "Open youtube". The trial closed after the first result.
- **Cause:** `run_concurrent` returns at the first command result, while a second command from the
  same recording can still be running, so its action could land in the next trial's window.
- **Fix:** `run_bench.py` waits (up to 10 s) for the trial's commands still in flight, judges their
  UI events in this trial, and stores them as `extra_results` with `split_utterance: true`.
  Sequential runs record the unused transcript events in `leftover_events`.
- **Evidence:** `bench/results/smoke-a1-split.jsonl`: one trial, `extra_results` holds the
  "Open youtube" command, `split_utterance: true`.

## 24. Spoken corrections after a pause split into two utterances
- **Symptom:** on the practice voice, all 15 sentences with a 350/500/700 ms pause before "no",
  "sorry" or "actually" came out as two final transcripts ("Click cancel." + "Now the submit
  button."). Both agents act on the first final, so they would click the first-named button.
- **Cause:** Moonshine's end-of-utterance detection closes the line at the pause. No tested
  `vad_window_duration` prevented it without losing words (0.25-0.5 s and default: 15/15 split;
  1.0 s: 5/15 split and first words dropped; 1.5 s: words lost everywhere).
- **Fix (user's choice, both architectures):** the continuation rule. `text.is_continuation` /
  `join_continuation`; the speech listener reports new speech as an empty event (`on_line_started`);
  `pipeline.hold_for_words` waits up to 1 s before executing while new speech has no words;
  concurrent: `Orchestrator.feed` joins and cancels with code CONTINUED; sequential: `run_command`
  re-plans the joined text after a STALE_REV caused by a continuation.
- **Evidence:** tests/test_continuation.py (5 tests); offline on the practice voice 15/15 paused
  sentences became one instruction, new speech detected 260-730 ms after the first final.

## 25. Pilot: the sequential re-plan was not marked, and "landing" used the wrong start time
- **Symptom:** in `bench/results/pilot-1.jsonl`, m01 sequential sent 2 requests (the button moved
  while the model was thinking, so it re-planned on a fresh frame) but had no `reinferred` flag,
  so the same-call analysis would have kept it. Its `move_landing` said "before_call", although
  the frame the model saw was taken 9 ms before the move: the model saw the old position.
- **Cause:** only the concurrent path set `reinferred`. `landing()` compared the move with the
  time the request was sent, not with the time the frame it used was captured.
- **Fix:** `baseline.run_command` sets `reinferred` on attempt 2. `pipeline.act` stores
  `t_frame_first_ns` (capture time of the frame behind the first used answer); `landing()` now
  reports `before_frame` only when the move came before that frame.
- **Evidence:** tests `test_sequential_marks_a_replan_after_the_target_moved_as_reinferred` and
  `test_landing_counts_from_when_the_frame_was_taken_not_the_call_start` (both failed before
  the fix).

## 26. Pilot: d01 sequential refused as WINDOW_OBSTRUCTED (repeat of #19, still unexplained)
- **Symptom:** in pilot-1, d01 sequential ("delete...") was refused before any model call. The
  check reported the window centre (1000, 569) covered by a GroupControl of Code.exe (VS Code).
  d01 is judged correct (nothing was deleted), but no delete request was registered, so d02
  ("confirm") answered NOTHING_TO_CONFIRM and was judged wrong.
- **Cause:** not found. A repro of 60 layout changes, checking the centre after each with UI
  Automation and with Win32 WindowFromPoint, found 0 wrong answers from either. A real, brief
  VS Code overlay (for example a notification) is possible but not shown. **Unverified.**
- **Fix:** none. Without a cause, changing the check would only hide it. The benchmark keeps the
  check as is; any repeat is reported as a failure with this cause noted.
- **Evidence:** pilot-1 trial row (`code`, `obstruction`), and the repro result above.

## 27. Skydive mode: real apps (branch skydive-mode)
- **Calculator opened a second window; we acted on the old one.** Each `calc.exe` opens a new
  window and the finder took the first "Calculator" in z-order, so the task paused ("another
  window in front") for 20 s. Fix: windows that existed before the launch are skipped. Also, a
  click landed while a new Calculator was still growing; fix: wait until the size is stable and
  the centre belongs to the window. Evidence: `logs/skydive.jsonl` skydive_paused (target vs
  foreground hwnd), then 7, +, 8 clicked with visible changes.
- **Calculator multi-step still fails (unverified cause).** The model's 4th action had an empty
  target (now refused: UNCLEAR_TARGET, with a test), and the display showed "(0 Minus (" after
  clicks the model labelled 7, +, 8, so some clicks hit other buttons. Not diagnosed; the real
  control name under each click is now logged (`control_at_point`). Stopped after 3 attempts.
- **Google multi-step ("click the search box, type ..., press enter") not achieved.** 4 tries:
  2 Gemini timeouts (6 s), 1 HTTP 503, 1 repeated click (prompt now says never repeat the last
  action). The model side was mostly the API being slow on 23 Dec.

## 28. Skydive round 2: noise, corrections, early start, local controls (23 Dec, synthetic speech)
- **Noise filter works:** chatter ("I really love this song...", "Thanks for watching.") and a
  misheard "Pies" were ignored with 0 requests. Limit: a short line that starts with a command
  verb ("play it again") would still count; long lines (> 12 words) never do.
- **Fused correction word.** "Search YouTube for jazz, no, lo-fi music" was heard as two parts,
  "Search YouTube for Jazz." + "NoloFi Music": the recogniser glued "no" to the next word, so it
  was not seen as a correction and the jazz search ran. Fix: `split_correction_start` (test).
  After it: joined, the jazz search was cancelled before running, only lo-fi was searched.
- **Early start wastes calls (open, 3 runs).** Partials change after being stable for 150 ms
  ("Play the game." -> "Play the first video."), so 1-2 early calls per command were cancelled
  (each still costs a request). Used once (hedged run). The 150 ms stability wait (test) reduced
  but did not remove it. Not solved: stopped after 3 runs.
- **Stale check** (area diff and control name before a click) passed every live click
  (area diff 0.0); a stale case was not produced live, only in tests.

### Skydive round 3: natural speech (23 Dec 2026)

- **Exact phrases only.** Commands that were not exact local phrases went to the click model,
  so natural speech failed. Now: instant local commands stay; anything else goes, with the audio
  clip and the transcript, to the same Gemini model as a planner that returns 1-6 fixed steps
  (or "not a command" / "needs login"). It never sees the screen; only a `click` step uses the
  screenshot model, and only to choose where. Audio accepted (checked with 1 call). With the
  Indian English test voice the recogniser wrote "Kaya Bot High" and "Notepad Android"; with the
  audio the planner still got "Kya Baat Hai" and "write hello world".
- **Crash on a 503 retry.** `EventLog.emit() got multiple values for keyword 'attempt'`: our trace
  key clashed with the retry log line. Renamed (test).
- **A pause splits a command.** "Calculate five ... multiplied by six" arrived as "Calculate 5." +
  "multiplied by 6."; the second half was ignored and 5 was calculated. Fix: a follow-up that is
  not a command by itself, within 2 s and before anything ran, joins the first; step 1 waits for
  it (tests). Cost: the cut first call is wasted (1 request).
- **Short early starts were wrong.** Partials like "Open the door." (for "Open the...") started
  planner calls. Early start now needs 4+ words and a complete-sounding end (tests).
- **Notepad keeps unsaved text.** After the agent closed its Notepad (no save, no discard),
  Windows 11 Notepad reopened that text as a "Modified" tab, so the next "new" Notepad was not
  empty. The agent now types only into one unmodified tab, and otherwise refuses and says why.
  The earlier text stays in Notepad until the user closes that tab.

### Skydive round 4: the 15-item demo checklist (23 Dec 2026)

- **Notepad garbled fast typing.** One SendInput burst into Windows 11 Notepad turned "Hello world"
  into "Hello ddddd" (after a space or comma, every letter became the last one). Found by reading
  the agent's own tab back. 10 ms between letters still failed; 30 ms worked. Now one letter at a
  time, 40 ms apart, every stop checked before each letter (test).
- **Pauses split sentences (Indian voice).** "Open Notepad and type ... Hello Sky Dive",
  "Create a folder. / named SkyDive on desktop.", "Open Calculator and / and calculate / ...".
  Now: a sentence that ends mid-way waits for the rest, and a follow-up starting with "and" joins.
- **Misheard words.** "Pause the song" -> "Post a song" (accepted as pause now); "Kya Baat Hai"
  -> "Kaya bought high buy" ("buy" tripped the refusal; play commands now go to the planner,
  which hears the audio and found the song); "125" -> "105" (not fixed: Calculator showed
  5,040, correct for what was heard, wrong for the checklist). Recorded as results, not hidden.
- **YouTube Music:** plays signed out. A UI Automation COMError when elements vanished mid-read
  crashed item 2 twice; such elements are now skipped. Several Play buttons on a page: the main
  player's button is chosen (test).
- **"You moved the mouse" stops** in two runs: the logged cursor positions differ at each command
  start while the agent had not moved it, so the mouse was really moved; the stop worked.
- **Item 9** needs the GitHub username (`--github-user`); it was not given, so it was not tested.
