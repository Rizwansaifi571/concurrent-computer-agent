# Benchmarks

Sequential baseline vs concurrent agent, same model (`gemini-3.5-flash-lite`), same speech
model, same checks, against our own test window. Results: **not measured yet**.

## Choices made before the benchmark, and how they were made

Every setting below applies to **both** architectures. Each rule was written down before its
result was looked at.

### Speech settings (Moonshine)

- The decode cadence (`transcription_interval` 0.1 s, `update_interval` 0.1 s) and the first
  VAD setting were chosen earlier on 5 synthetic recordings and 3 older voice recordings
  (`bench/asr_sweep.py`, `logs/asr_sweep.jsonl`).
- **Disclosure:** the final `vad_window_duration` is chosen in step B1 **using the 25 benchmark
  recordings themselves**. That is a choice made on the test data, so it may suit these
  recordings slightly better than new speech. To limit this, the rule was fixed in advance:
  the shortest setting (0.25, 0.35, 0.5 or the default) with no split correction or stop
  sentence; if two are within 50 ms on F, the longer one. The rule looks only at speech
  recognition (splits, accuracy, F, S), never at benchmark latency or success.

### Keyterms (bias towards the control names)

In a live test the speech model heard "cancer" for "cancel". Moonshine can bias decoding
towards given words (`set_keyterms`). Whether to use it is judged **only on separate practice
recordings** (`bench/audio/dev_*.wav`), never on the 25 benchmark recordings, with
`bench/keyterm_check.py`: keyterms = the visible control names, turned on only if they fix at
least one practice recording and make none worse. Decision: **not made yet**.

### Prompt

The system prompt line "If the user names more than one control, they mean the LAST one named
(speech recognition may mishear 'no' as 'know')" was added after a synthetic test failed on
"click the red, no, the blue button" (CHALLENGES.md #18). It is the same for both
architectures and was frozen before the benchmark.

## Method

To be completed before the run: setup, probe rule, run rules, limitations.

## Results

Not measured.
