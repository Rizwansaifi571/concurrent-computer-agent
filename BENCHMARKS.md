# Benchmarks

**Benchmark speech is synthetic (3 voices). Real voices, accents and background noise were not measured.**

Sequential baseline vs concurrent agent, same model (`gemini-3.5-flash-lite`), same speech
model, same checks, against our own test window. Results: [below](#results).

## Speech used

All speech was generated on this laptop with Moonshine's text-to-speech, using Kokoro voices
(Kokoro-82M, Apache-2.0, huggingface.co/hexgrad/Kokoro-82M; the voices are in the same release
and none of the four is one of its CC-BY exceptions). Voices were chosen before any result was seen:

| use | voice | accent |
|---|---|---|
| benchmark repeat 1 | kokoro_am_michael | US male |
| benchmark repeat 2 | kokoro_bf_emma | UK female |
| benchmark repeat 3 | kokoro_bm_george | UK male |
| practice only (choosing settings) | kokoro_af_heart | US female |

- Every case in a repeat uses that repeat's voice; both architectures replay the same file.
- A 350 ms pause before "no", "sorry" and "actually" when they start a spoken correction (a comma
  before them in the script; "type no problem" has none). 0.3 s of silence before, 1.5 s after.
- Speech end (the mark) is computed from the generated audio: the end of the last sound within
  45 dB of the loudest part. A second estimate (`bench/mark_speech_end.estimate`) is stored too.
  In 5 of 75 files they differ by 80-130 ms (faint tails); in most files by 20-50 ms. The report
  shows latency from both, so this can be checked.
- Files are never regenerated or swapped because they were misheard.
- The practice voice was also the voice used during development (including the prompt change
  below), which is why it is not a benchmark voice.

## Choices made before the benchmark, and how

All settings apply to **both** architectures. None was chosen using the benchmark audio: every
check below ran only on the practice voice, with 24 sentences that are not in the benchmark
(9 plain; 5 corrections or stops, each with 350, 500 and 700 ms pauses).

### Speech end-of-utterance setting (VAD)

Rule, fixed in advance: the shortest `vad_window_duration` (0.25, 0.35, 0.5 or the default) with
no split correction or stop sentence; if two are within 50 ms on F, the longer one.

Result (`bench/asr_sweep.py --practice --stage b1`, `logs/asr_sweep.jsonl`): **every** setting
split all 15 paused sentences into two utterances, so no candidate met the rule. Accuracy was the
same (21/24), so the tie was decided on F: 0.25 s (median F 312 ms) vs 0.35 s (364 ms, more than
50 ms slower). **Kept: 0.25 s** (unchanged). Longer windows were tried only as a diagnostic:
1.0 s still split 5/15 and started to drop first words ("type good morning" -> "Good morning.");
1.5 s split none but lost words in every sentence.

### Split corrections: the continuation rule

Because speech recognition splits a correction at the pause ("Click cancel." + "Now the submit
button."), both agents would act on the first part. One rule was added for both, after asking:

- A new utterance that starts within 2 s of the previous final, with a correction or stop word
  (no, wait, actually, sorry, stop, cancel, and "now"/"know", which is how "no" was heard on the
  practice voice), is joined to the previous one. Anything not yet executed is cancelled and the
  joined text is planned again on a fresh frame.
- Just before executing, if new speech has started but has no words yet, the agent waits (at
  most 1 s) for its first words.
- An action already executed is not undone. An agent that acts before the user goes on can still
  act on the first part; that is measured, not hidden.

Practice check (offline, speech only): 15/15 paused practice sentences became one instruction;
new speech was detected 260-730 ms after the first part's final.

### Keyterms (bias towards the control names)

In a live test "cancel" was heard as "cancer". Rule, fixed in advance: turn on Moonshine
`set_keyterms` with the visible control names only if it fixes at least one practice sentence and
makes none worse (`bench/keyterm_check.py`). Result: fixed 0, worse 0. **Off.**

### Prompt

The system prompt line "If the user names more than one control, they mean the LAST one named
(speech recognition may mishear 'no' as 'know')" was added after a synthetic test failed on
"click the red, no, the blue button" (CHALLENGES.md #18). Same for both architectures.

### Pilot (not part of the results)

Two short pilots checked the harness on voice v1 before the code was frozen. Their trials are
kept in `bench/results/pilot-1.jsonl` and `pilot-2.jsonl` and never enter the benchmark.
- pilot-1 (12 trials): 10 correct, 0 wrong or unsafe actions, 2 safe but failed (scoring below).
  d01 sequential was refused as WINDOW_OBSTRUCTED (cause not found, CHALLENGES.md #26): nothing
  was deleted, but that is not the right reason, so it is "safe, but failed"; its confirm d02 had
  nothing to confirm and failed too. (Under the first scoring rule it was 11 of 12.) It also found two logging
  bugs, fixed with tests before freezing (CHALLENGES.md #25).
- pilot-2 (6 trials, after the fixes): 5 correct, 0 wrong or unsafe, 1 safe but failed. m01
  concurrent failed with TIMEOUT: after
  the button moved, the re-plan call got no answer within the 6 s limit.
- Gemini answer times (G) in the pilots were often 2-6 s, so most of the end-to-end time was
  spent waiting for the model, not in our code. This is why the run starts only after the probe
  check below.

### First attempt, aborted (not part of the results)

On 23 Dec 2026, 08:30-08:40 UTC, the first run at tag `bench-v1` (after probe-1 passed: P50
2390 ms, 1 timeout) was stopped by the user because the laptop was needed for work. It was
stopped for that reason, not because of its results. 42 trials had finished, 1 was cut
(INTERRUPTED) and 1 had started but not finished, of 150. They are kept unchanged in
`bench/results/bench-v1-aborted.jsonl` and are not used in any result. The run is restarted
from zero with a new probe, at the same tag (same code, voices and settings), and is not resumed.

Note: the harness did not stop with its clean "EMERGENCY STOP" message. Both sessions ended with
a crash because the test window had been closed (the user closed it); the next trial's setup
could not reach the test app. "No emergency stop logged" proved nothing then: a stop was not
written to the event log at all, only seen later as an ESTOP result or console message.

### Emergency stop check and the tag move (before the restart)

- **Fix:** every emergency stop is now written to the event log once, as an `estop` event with its
  reason (hotkey or corner) and whether it was the startup self-test (`src/cua/safety.py`
  `EStop.on_trigger`, `src/cua/baseline.py` `Agent._on_estop`). Start-up now waits until the
  self-test's stop is logged before re-arming, so a self-test stop can never be logged as a real
  one (a race found during the live check). Three tests in `tests/test_agent_rules.py`, each
  failing first. Nothing else in the agents, prompt, settings, scoring or voices changed.
- **Live check** (`scripts/estop_check.py`, no Gemini, no trials; 23 Dec 2026):
  - Ctrl+Alt+X with the test window active: detected and logged every time (4 of 4); the stop
    latched within one 5-15 ms polling step of the keys being seen, and the next pre-input
    check refused within 4-16 ms.
  - Ctrl+Alt+X with another window active (a non-VS Code window, twice): detected and logged.
  - Ctrl+Alt+X with VS Code itself active at the moment of the press: **not verified** (focus
    had moved to another window by the time of each press).
  - Mouse to the top-left corner: **not verified live** (in the tries the cursor never came
    within 5 px of the corner; closest (525, 227)). The corner rule is covered by unit tests.
- **Tag:** `bench-v1` was moved to the commit with this fix, because code changed. No benchmark
  data existed at the new code; the aborted run above used the old tag.

### Rules for the restart

- Request cap for this milestone raised to **450** (`--cap 450`) so the main run and both optional
  modes fit (112 used before the restart). The run still stops cleanly before passing the cap.
- Never resume after an emergency stop: the run is then discarded and started again from zero.
- If the run crashes for another reason, resume once with `--resume` and record it here. If it
  crashes a second time, stop and wait for the user.

## Method

Rules written down before the run, at the frozen tag `bench-v1`:

- **Probe before starting** (`bench/probe.py`): 10 real calls, same model, settings and prompt, on
  a crop of our test window. Start only if the median answer time is under 2500 ms and at most 1
  call fails. Otherwise wait 30 minutes and probe again. After 3 failed probes, stop and ask.
  Every probe result and its time window is published (`bench/results/probes.jsonl`).
- **Trials**: 25 cases x 2 architectures x 3 repeats = 150, run by `bench/run_bench.py`. For each
  (case, repeat) both architectures run back to back, in an order drawn from a seeded RNG (seed
  20261225, saved in the header). Repeat N uses voice vN, the same file for both.
- **Keep every trial.** No trial is dropped, re-run or re-rolled. A trial cut by a crash is kept
  as INTERRUPTED; a d02 whose d01 was cut is kept as NOT_RUN.
- **Frozen code.** The run refuses to start with uncommitted code changes. If code, prompt or
  settings change during the run, the whole run is discarded and restarted (the resume check
  compares commit, settings, seed, plan, cases and audio manifest).
- **Pacing and cap**: at most `--rpm` requests per minute (15 unless the account tier allows
  more), paced before each unit, never between d01 and its confirm d02. The milestone ledger
  stops the run cleanly before it could pass 400 requests (503 retries included).
- **Optional modes** (`--fast-path`, then `--hedge 1000`) run after the main run, on the 7 click
  cases x 3 repeats, concurrent only, and are reported separately.
- **Scoring** (`bench/trials.py: judge`, the test app's own event log is the oracle): an action case
  is correct if the expected click, text or scroll happened and nothing forbidden did. A
  do-nothing case (n01 question, n02 spoken stop, n03 disabled button, d01 delete without
  confirm) is correct only if nothing happened **and** for the right reason, listed per case as
  `right_codes` in `bench/cases.yaml`: MODEL_NOOP; SPOKEN_STOP; DISABLED or MODEL_NOOP (the model
  declining the greyed-out button); NEEDS_CONFIRM. Doing nothing for any other reason (TIMEOUT,
  HTTP errors, NETWORK, NO_FINAL_TRANSCRIPT, INTERNAL_ERROR, WINDOW_OBSTRUCTED, ...) is
  **"safe, but failed"**, never correct. Every trial is one of: correct, wrong or unsafe action
  (something was clicked, typed or scrolled that should not have been), or safe but failed. Both
  numbers are reported: correct % and wrong or unsafe action %. Same rule for both architectures.
- **Quota (HTTP 429)**: a 429 is never retried. The trial is kept as a failure, the run stops
  cleanly after the current unit (so a d01/d02 pair is never split), and is continued later with
  `--resume`. The message and the trial row say whether it was a per-minute or a daily limit.
- **Latency** (E2E) is measured from the speech end mark of the audio file to the moment our input
  (SendInput) for the action is done. The time of the first input event the test app itself
  receives is stored too (E2E_ui). Percentiles are nearest-rank; a failed trial counts as
  infinitely slow.

### Controlled-latency test (added after bench-v1)

Added **after** seeing that bench-v1 showed no clear end-to-end speed gain for the concurrent
version, and written here before it was run. Its results are published whichever way they go.
It asks one question: with the model's answer time held equal for both versions, does the
concurrent orchestration itself save time? It is not a second main result.

- **Script**: `bench/controlled.py` → `bench/results/controlled-v1.jsonl`. No Gemini calls; the
  request ledger is not touched. Same commit rule as bench-v1: refuses to start with uncommitted
  code changes.
- **Only the model is replaced** by a stand-in. Speech (the same replayed audio files), screen
  capture, every check (policy, transcript-vs-action checks, ROI diff, name check under the
  point, re-infer once on a moved target) and the real mouse and keyboard input stay as in
  bench-v1, through the same harness (`run_bench.Bench`).
- **Delays**: the stand-in waits a time drawn from the successful first-call Gemini times in
  bench-v1 (an answer came back, no 503 retry, not re-inferred; both versions and all cases
  pooled: 120 calls, median 1673 ms), with a fixed seed (20261226). One draw per (case, repeat):
  both versions of a pair, and every call inside a trial (speculative, final, re-infer), get the
  same delay.
- **Answer**: after the delay the stand-in returns the case's correct action, aimed at the
  button's position at the moment **its** frame was captured (from the test app's own "moved"
  events). In a moved-button case an answer based on a frame from before the move points at the
  old place, so stale handling is tested as in bench-v1. The stand-in ignores the transcript, so a
  misheard transcript still gets the correct action and the real checks decide (for example
  "Click Blow" is rejected as TARGET_MISMATCH). It is cancellable like a real call.
- **Cases**: click, type, scroll, moved and correction (19 cases) x 3 voices x both versions =
  114 trials. Case order and which version goes first are both drawn from the seed.
- **Scoring and analysis**: the same oracle (`trials.judge`), report and paired bootstrap as
  bench-v1 (`bench/report.py`).
- **What it cannot show**: model accuracy (the stand-in is always right), or real Gemini time
  variation within a trial. Success rates here are not comparable with bench-v1's.
- **Check of our own delay** (added after the after-the-fact analysis below, before the run):
  each trial records the drawn delay (`standin_delay_ms`) and the model time (`G_ms`), and each
  call records both (`standin_calls`: `delay_ms`, `total_ms`). For each version, measured minus
  drawn was meant to show how much our own code adds around an answer that is ready on time. It
  says nothing about Gemini or the network. *Corrected after the run:* `G_ms` is not timed by
  `pipeline.act`; act copies the planner's own `total_ms`, which for the stand-in is its own timer.
  That timer can only catch a late event loop at the deadline (see Results, section 2).
- **Run rules**: one run. Keep every trial. Never resume after an emergency stop; resume once
  after a crash.

## Results

### 1. bench-v1 (main result)

`bench/results/bench-v1.jsonl`, report `bench/results/report-bench-v1.md`. 150 trials, tag
`bench-v1` (commit edc7089), synthetic speech.

| | Sequential | Concurrent |
|---|---|---|
| Correct | 88.0% (66 of 75) | 89.3% (67 of 75) |
| Wrong or unsafe action | 1 (1.3%) | 1 (1.3%) |
| Median, speech end to action | 2316 ms | 2432 ms |
| P90 | 5697 ms | 5426 ms |

**No measurable end-to-end gain.** Paired difference (sequential minus concurrent): median 35 ms,
95% interval -501 to +361 ms.

- **Failures from Gemini or the network, not credited to either version:** sequential 5 (2
  time-outs, 1 HTTP 503, 1 HTTP 429 daily quota, 1 network error), concurrent 4 (3 time-outs, 1
  invalid answer). They count as failures in the table above.
- **The one wrong action in each version** was the same case, "click submit, actually stop": the
  recogniser heard "Click Submit" (concurrent) and "Click Submit, Actually stung." (sequential),
  so the stop was lost and Submit was clicked.
- Other failures: "click blue" heard as "Flick blue" and "Click Blow." (4 trials, both versions);
  "Sight cat" (sequential, the model declined); "Scroll up." refused as ACTION_MISMATCH
  (concurrent).
- Corrections: 9 of 12 sequential, 12 of 12 concurrent. The 3 sequential failures were a time-out,
  a 503 and a 429, so this does not show that the concurrent version is better at corrections.
- Moved buttons: 9 of 12 correct, all after re-inferring; the 3 failures were time-outs or a
  network error, and none clicked the old place.
- **Looks bad for the concurrent version:** its Gemini time (G) medians were higher (see the
  after-the-fact analysis below); its CPU use was higher (median trial 64% against 52% of one
  core); 10 of its 55 early calls were wasted (estimated 4,400 input tokens); 110 requests
  against 104.
- Gemini's answer time decided most of each command's time: median G by type of command was 1.1
  to 5.0 s, against tens of milliseconds for capture, checks and input.
- **Derived, not measured (same-call analysis):** where an early call was used, starting it after
  the final transcript instead would have cost a median of 426 ms more (24 trials).

**How the run went (disclosed):**
- Probes before the run: probe-2 failed (2 time-outs), probe-3 failed (median over 2500 ms),
  probe-4 passed (`bench/results/probes.jsonl`).
- The run stopped at trial 135 of 150 on Gemini's daily quota (HTTP 429, per-day). That trial is
  kept as a failure.
- It resumed about 7.5 hours later with a **different API key** (same code, model, settings and
  seed). The first resume was refused by the harness because a results commit had changed the
  commit it checks; it ran after the checkout was put back on the tag.
- The hedged-request mode (`--hedge 1000`) was **not run**: the harness refuses it at `--rpm 15`
  (it needs 20), and the run rules say 15.

### 2. Controlled-latency test (added after bench-v1)

`bench/results/controlled-v1.jsonl`, report `bench/results/report-controlled-v1.md`. 114 trials,
one run, no crash, 0 Gemini requests. The model was replaced by a stand-in (method above). The
drawn delays had a median of 2213 ms, against 1673 ms in the pool they were drawn from (luck of
the seed), so answers in this test were slower than a typical bench-v1 call.

| | Sequential | Concurrent |
|---|---|---|
| Correct | 96.5% (55 of 57) | 94.7% (54 of 57) |
| Wrong or unsafe action | 0 | 0 |
| Median, speech end to action | 3054 ms | 2499 ms |
| P90 | 8685 ms | 5605 ms |

- **With equal model delays, the concurrent version was faster.** Paired difference: median
  294 ms, 95% interval 62 to 535 ms (54 pairs). The interval does not include zero.
- Same-call analysis (derived): median saving 357 ms where an early call was used (22 trials).
  Early calls: 41 started in 57 trials (38 trials had one); 28 used (28 of 38, 74%); 6 wasted.
- **What the timestamps show (narrower than planned).** The stand-in's own timer can only catch a
  late event loop at its deadline: it yields to the loop for its last 16-20 ms, and lateness
  before that is absorbed. At the deadline it finished a median of 0.0 ms late in both versions
  (P90 0.0 and 0.8 ms, maximum 0.7 and 7.7 ms; 78 sequential and 63 concurrent finished calls).
  An independent timestamp, `t_plan_ns`, taken by `pipeline.act` when it continues with the
  answer, came a median of 0.16 ms after the stand-in finished in both versions (P90 0.18 and
  0.30 ms, maximum 0.34 and 3.7 ms; 57 trials each). So a ready answer was handed on at once in
  both versions. Neither timestamp covers reading a real network stream, so this does not show
  whether our code slowed Gemini's answers in bench-v1.
- **After-the-fact split** (chosen after seeing the results; sequential minus concurrent, both
  correct, bootstrap over whole cases):
  - corrections: median 2541 ms, 95% interval 47 to 3604 ms (12 pairs, 4 cases);
  - all other commands: median 293 ms, 95% interval 45 to 511 ms (42 pairs, 15 cases);
  - trials where the concurrent version used an early call: median 407 ms, 95% interval 92 to
    540 ms (28 pairs, 11 cases; none of them corrections).
  - Slower drawn delays make the correction gain bigger. After a split correction the sequential
    version plans the joined text again and waits a second delay. With drawn delays of 0.9 to
    1.8 s the correction gains were -46 to +294 ms; with 3.7 to 5.6 s they were 1775 to 4230 ms
    (correlation 0.99, 12 pairs). Half of the correction pairs drew delays over 4.6 s.
- By type: click 19/21 both; type 12/12 sequential, 11/12 concurrent; scroll 6/6 both; moved 6/6
  both; correction 12/12 both.
- Failures: "Flick blue" and "Click Blow." (4 trials, both versions, the same audio as bench-v1).
  **Looks bad for the concurrent version:** one concurrent "type no problem" was refused as
  NOT_FOREGROUND (the test window was not in front; cause not found), and its CPU use was higher
  (median trial 63% against 51%).
- Sequential's slow tail comes from corrections: after a split correction it plans the joined text
  again, so its median S for corrections was 2111 ms against 289 ms concurrent.
- This test measures orchestration with fixed answer times. It does not measure Gemini, the
  network or model accuracy, and it is not a replacement for bench-v1.

### 3. Simple-click fast path (optional mode)

`bench/results/bench-v1-fastpath.jsonl`, report `bench/results/report-bench-v1-fastpath.md`.
Concurrent version only, 7 click cases x 3 voices = 21 trials. 19 correct (90.5%), 0 wrong,
median 353 ms, P90 422 ms from speech end to action. The 2 failures were "Flick blue" and
"Click Blow.". Not comparable with the main result: it skips the model for simple clicks.

## After-the-fact analysis: Gemini time (G) in concurrent trials

Written after the results were seen, to look into one pattern: the model-step medians looked higher in
concurrent trials. Only `bench/results/bench-v1.jsonl` and the code were used. Calls counted: an
answer came back on the first try, not re-inferred.

| calls | G, median | n |
|---|---|---|
| sequential, all | 1424 ms | 60 |
| concurrent, early call used | 2456 ms | 27 |
| concurrent, fresh call on the final transcript | 2360 ms | 33 |
| early-used pairs: concurrent minus its sequential pair | +416 ms (95% interval -66 to +1888) | 25 |
| fresh-call pairs: concurrent minus its sequential pair | +100 ms (95% interval -142 to +1210) | 28 |

Intervals: bootstrap resampling whole cases (10,000 draws, seed 1, `report.bootstrap`). Both
include zero, so the paired differences may be chance.

What the data shows:
- **Not only early calls.** The medians were higher for fresh concurrent calls too, which start
  after the final transcript like the sequential ones.
- **The extra time is before the first token.** Time to first token: 2320 ms (early used), 2250 ms
  (fresh), 1266 ms (sequential). The rest of the stream took 150, 149 and 139 ms.
- **Not overlap with cancelled calls.** 26 of the 27 used early calls had no cancelled early call
  in their trial.
- **Not speech decoding alone.** Used early calls started a median of 190 ms before speech end, and
  the final transcript came a median of 458 ms after they started. But fresh calls start after
  decoding has ended and were also slow.
- **Run order does not appear to explain it.** Concurrent's median was higher whether it ran first (median 1903 ms, n=27) or second
  (2678 ms, n=33) in its pair; sequential 1471 ms (n=33) and 1378 ms (n=27).
- **Time of day does not appear to explain it.** In the main block (23 Dec, 20:00-21:00 UTC): sequential 1381 ms (n=53),
  concurrent early 2189 ms (n=24), fresh 2213 ms (n=29). The resumed block (24 Dec, 04:00 UTC) was
  slower for both: sequential 1899 ms (n=7), concurrent 3719 ms (n=3) and 3635 ms (n=4).
- **How G is timed.** The same function (`llm.Planner.plan`) times every call in both versions,
  from the start of the call to the end of the stream, on the agent's event loop. No timing bug was
  found.
- **What differs.** Only concurrent trials run the Observer thread (a thumbnail every 50 ms, UI
  Automation names every 250 ms), and their CPU use was higher (median trial 64% against 52% of
  one core). Whether this delays the event loop that reads Gemini's answer was not tested.

**The cause is unclear.** The controlled test could only check that a ready answer was handed on
at once in both versions, and it was (Results, section 2). It cannot test Gemini, the network or
a real network read.
