# Benchmark report: bench-v1-fastpath
Commit edc7089e5a (tag bench-v1), mode fastpath, seed 20261225, 21 trials. Built from the JSONL only.

## Outcomes (all trials)
| arch | trials | correct % | wrong or unsafe action % | safe, but failed % | timeout % | failed on 503 % | saw any 503 % | split speech left over % | joined continuation % |
|---|---|---|---|---|---|---|---|---|---|
| concurrent | 21 | 90.5 | 0.0 | 9.5 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |

## Speech end -> action (ms, action cases)
| arch | n correct | median | mean | P90 | P95 | n all (action cases) | P50 (fail=inf) | P90 (fail=inf) | P95 (fail=inf) |
|---|---|---|---|---|---|---|---|---|---|
| concurrent | 19 | 353 | 356 | 422 | 482 | 21 | 354 | 482 | inf |

## Per voice (one synthetic voice per repeat)
| voice | arch | trials | correct % | n correct actions | median ms | P90 ms |
|---|---|---|---|---|---|---|
| kokoro_am_michael | concurrent | 7 | 100.0 | 7 | 348 | 364 |
| kokoro_bf_emma | concurrent | 7 | 85.7 | 6 | 364 | 482 |
| kokoro_bm_george | concurrent | 7 | 85.7 | 6 | 354 | 422 |

## Sensitivity: speech end from the stricter cross-check (ms)
| arch | n correct | median (mark) | median (stricter cross-check end) |
|---|---|---|---|
| concurrent | 19 | 353 | 395 |

## Paired difference, sequential minus concurrent (ms)
Pairs with both correct: 0; pairs where only one was correct: 0.
Median: -. Mean: -. Bootstrap resamples whole cases.
![paired](report-bench-v1-fastpath_charts/paired.png)
![cdf](report-bench-v1-fastpath_charts/cdf.png)

## Stage times by category (ms, medians over trials that have the stage)
| category | arch | F median | S median | C median | G median | V median | X median |
|---|---|---|---|---|---|---|---|
| click | concurrent | 222 (n=21) | 258 (n=21) | 23 (n=21) | 13 (n=21) | 19 (n=21) | 63 (n=19) |

## Speculation (concurrent)
| concurrent trials | with a speculative call | speculation used (hits) | hit rate | speculative calls started | wasted calls | est. wasted input tokens |
|---|---|---|---|---|---|---|
| 21 | 0 | 0 | - | 0 | 0 | 0 |

## CPU, RAM, requests, tokens, cost
| arch | CPU mean % (median trial) | CPU max % | RAM max MB (median trial) | API requests | requests / correct | input tokens | output tokens | USD / correct action |
|---|---|---|---|---|---|---|---|---|
| concurrent | 64 | 696 | 391 | 2 | 0.11 | 935 | 120 | not measured |

## SAME-CALL ANALYSIS (derived, not measured)
| n | measured median | derived median (call after final) | median saving |
|---|---|---|---|
| 0 | - | - | - |

Excluded 0 re-inferred trial(s): their G covers only the last call, so the derived time would be wrong.



## Moved buttons
No moved-button trials.

## Every failure
| case | rep | arch | outcome | status/code | transcript | oracle saw | detail |
|---|---|---|---|---|---|---|---|
| c04_click_blue | 2 | concurrent | safe_failed | REJECTED/ACTION_MISMATCH | 'Flick blue' | clicks=[] text=[] scroll_top=[] (start 0.0) | user asked for none, model returned click |
| c04_click_blue | 3 | concurrent | safe_failed | REJECTED/TARGET_MISMATCH | 'Click Blow.' | clicks=[] text=[] scroll_top=[] (start 0.0) | target 'Blue' is not what the user asked for |

## Definitions
 (also printed in the report):
- Speech end -> action = SendInput returned minus (replay start + checked speech-end mark).
- Percentiles are nearest-rank. "Failures as infinitely slow" ranks every trial of the action
  cases, failures last; a percentile that falls on a failure is shown as "inf".
- Paired difference = sequential minus concurrent, per (case, repeat), when both were correct.
  95% interval: bootstrap that resamples whole cases (10,000 draws, fixed seed).
- SAME-CALL ANALYSIS is derived, not measured: for concurrent trials that used a speculative call,
  F + C + G + V + X re-adds that call's measured C and G after the final transcript, as if it had
  started there. Re-inferred trials are excluded (their G covers only the last call); the report
  says how many.
- Tokens are what completed calls reported; cancelled calls report none (their cost is estimated
  separately from est_wasted_input_tokens). Cost needs --price-in/--price-out, else "not measured".
