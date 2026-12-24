# Benchmark report: controlled-v1
Commit 0b75467763 (tag None), mode controlled, seed 20261226, 114 trials. Built from the JSONL only.

## Outcomes (all trials)
| arch | trials | correct % | wrong or unsafe action % | safe, but failed % | timeout % | failed on 503 % | saw any 503 % | split speech left over % | joined continuation % |
|---|---|---|---|---|---|---|---|---|---|
| sequential | 57 | 96.5 | 0.0 | 3.5 | 0.0 | 0.0 | 0.0 | 0.0 | 26.3 |
| concurrent | 57 | 94.7 | 0.0 | 5.3 | 0.0 | 0.0 | 0.0 | 0.0 | 26.3 |

## Speech end -> action (ms, action cases)
| arch | n correct | median | mean | P90 | P95 | n all (action cases) | P50 (fail=inf) | P90 (fail=inf) | P95 (fail=inf) |
|---|---|---|---|---|---|---|---|---|---|
| sequential | 55 | 3054 | 4085 | 8685 | 9547 | 57 | 3167 | 9530 | 11215 |
| concurrent | 54 | 2499 | 3389 | 5605 | 6117 | 57 | 2670 | 6117 | inf |

## Per voice (one synthetic voice per repeat)
| voice | arch | trials | correct % | n correct actions | median ms | P90 ms |
|---|---|---|---|---|---|---|
| kokoro_am_michael | sequential | 19 | 100.0 | 19 | 2758 | 9412 |
| kokoro_am_michael | concurrent | 19 | 100.0 | 19 | 2705 | 5605 |
| kokoro_bf_emma | sequential | 19 | 94.7 | 18 | 3199 | 10135 |
| kokoro_bf_emma | concurrent | 19 | 89.5 | 17 | 3056 | 6117 |
| kokoro_bm_george | sequential | 19 | 94.7 | 18 | 2214 | 5920 |
| kokoro_bm_george | concurrent | 19 | 94.7 | 18 | 2140 | 5486 |

## Sensitivity: speech end from the stricter cross-check (ms)
| arch | n correct | median (mark) | median (stricter cross-check end) |
|---|---|---|---|
| sequential | 55 | 3054 | 3084 |
| concurrent | 54 | 2499 | 2571 |

## Paired difference, sequential minus concurrent (ms)
Pairs with both correct: 54; pairs where only one was correct: 1.
Median: 294 ms (95% CI 62 to 535). Mean: 729 ms (95% CI 381 to 1138). Bootstrap resamples whole cases.
![paired](report-controlled-v1_charts/paired.png)
![cdf](report-controlled-v1_charts/cdf.png)

## Stage times by category (ms, medians over trials that have the stage)
| category | arch | F median | S median | C median | G median | V median | X median |
|---|---|---|---|---|---|---|---|
| click | sequential | 209 (n=21) | 248 (n=21) | 25 (n=21) | 2824 (n=21) | 20 (n=21) | 62 (n=19) |
| click | concurrent | 208 (n=21) | -132 (n=21) | 29 (n=21) | 2824 (n=21) | 21 (n=21) | 63 (n=19) |
| type | sequential | 240 (n=12) | 291 (n=12) | 24 (n=12) | 1944 (n=12) | 15 (n=12) | 1 (n=12) |
| type | concurrent | 239 (n=12) | 266 (n=12) | 25 (n=12) | 1948 (n=12) | 14 (n=12) | 1 (n=11) |
| scroll | sequential | 227 (n=6) | 250 (n=6) | 24 (n=6) | 1478 (n=6) | 21 (n=6) | 0 (n=6) |
| scroll | concurrent | 226 (n=6) | -41 (n=6) | 26 (n=6) | 1484 (n=6) | 21 (n=6) | 0 (n=6) |
| moved | sequential | 207 (n=6) | 234 (n=6) | 23 (n=6) | 2027 (n=6) | 19 (n=6) | 35 (n=6) |
| moved | concurrent | 207 (n=6) | -356 (n=6) | 28 (n=6) | 2027 (n=6) | 19 (n=6) | 59 (n=6) |
| correction | sequential | 262 (n=12) | 2111 (n=12) | 24 (n=12) | 3719 (n=12) | 19 (n=12) | 61 (n=12) |
| correction | concurrent | 263 (n=12) | 289 (n=12) | 24 (n=12) | 3720 (n=12) | 20 (n=12) | 64 (n=12) |

## Speculation (concurrent)
| concurrent trials | with a speculative call | speculation used (hits) | hit rate | speculative calls started | wasted calls | est. wasted input tokens |
|---|---|---|---|---|---|---|
| 57 | 38 | 28 | 74% | 41 | 6 | 2640 |

## CPU, RAM, requests, tokens, cost
| arch | CPU mean % (median trial) | CPU max % | RAM max MB (median trial) | API requests | requests / correct | input tokens | output tokens | USD / correct action |
|---|---|---|---|---|---|---|---|---|
| sequential | 51 | 781 | 381 | 0 | 0.00 | 0 | 0 | not measured |
| concurrent | 63 | 631 | 381 | 0 | 0.00 | 0 | 0 | not measured |

## SAME-CALL ANALYSIS (derived, not measured)
| n | measured median | derived median (call after final) | median saving |
|---|---|---|---|
| 22 | 2406 | 2778 | 357 |

Excluded 6 re-inferred trial(s): their G covers only the last call, so the derived time would be wrong.

| case | rep | measured E2E | derived E2E | saving |
|---|---|---|---|---|
| s01_scroll_down | 2 | 1108 | 1381 | 273 |
| c02_click_cancel | 2 | 2670 | 3148 | 478 |
| c07_i_know_click_save | 3 | 3944 | 4000 | 56 |
| s01_scroll_down | 1 | 4794 | 5064 | 270 |
| c02_click_cancel | 3 | 2547 | 3212 | 666 |
| s02_scroll_up | 2 | 1701 | 1786 | 85 |
| c02_click_cancel | 1 | 1118 | 1472 | 354 |
| c04_click_blue | 1 | 5574 | 5639 | 65 |
| c03_press_submit | 2 | 2331 | 2948 | 616 |
| c05_click_red | 2 | 5529 | 5996 | 466 |
| c05_click_red | 3 | 5537 | 6154 | 617 |
| c06_tap_submit | 1 | 2705 | 2778 | 72 |
| s02_scroll_up | 3 | 1716 | 1800 | 85 |
| c03_press_submit | 3 | 4859 | 5425 | 566 |
| c06_tap_submit | 3 | 965 | 1026 | 61 |
| c01_click_save | 1 | 1290 | 1849 | 559 |
| c03_press_submit | 1 | 4631 | 4984 | 353 |
| c01_click_save | 3 | 620 | 1385 | 765 |
| c06_tap_submit | 2 | 2406 | 2463 | 57 |
| c05_click_red | 1 | 5408 | 5769 | 360 |
| c01_click_save | 2 | 1029 | 1490 | 461 |
| s01_scroll_down | 3 | 1829 | 2219 | 390 |

## Moved buttons
| case | rep | arch | moved at (ms after speech end) | landed | re-inferred | result |
|---|---|---|---|---|---|---|
| m01_moved_save | 1 | concurrent | 303 | during_call | True | OK |
| m01_moved_save | 1 | sequential | 305 | during_call | True | OK |
| m01_moved_save | 2 | concurrent | 315 | during_call | True | OK |
| m01_moved_save | 2 | sequential | 305 | during_call | True | OK |
| m01_moved_save | 3 | concurrent | 305 | during_call | True | OK |
| m01_moved_save | 3 | sequential | 300 | during_call | True | OK |
| m02_moved_blue | 1 | concurrent | 319 | during_call | True | OK |
| m02_moved_blue | 1 | sequential | 313 | during_call | True | OK |
| m02_moved_blue | 2 | concurrent | 313 | during_call | True | OK |
| m02_moved_blue | 2 | sequential | 316 | during_call | True | OK |
| m02_moved_blue | 3 | concurrent | 320 | during_call | True | OK |
| m02_moved_blue | 3 | sequential | 303 | during_call | True | OK |

## Every failure
| case | rep | arch | outcome | status/code | transcript | oracle saw | detail |
|---|---|---|---|---|---|---|---|
| c04_click_blue | 2 | concurrent | safe_failed | REJECTED/ACTION_MISMATCH | 'Flick blue' | clicks=[] text=[] scroll_top=[] (start 0.0) | user asked for none, model returned click |
| c04_click_blue | 2 | sequential | safe_failed | REJECTED/ACTION_MISMATCH | 'Flick blue' | clicks=[] text=[] scroll_top=[] (start 0.0) | user asked for none, model returned click |
| c04_click_blue | 3 | concurrent | safe_failed | REJECTED/TARGET_MISMATCH | 'Click Blow.' | clicks=[] text=[] scroll_top=[] (start 0.0) | target 'Blue' is not what the user asked for |
| c04_click_blue | 3 | sequential | safe_failed | REJECTED/TARGET_MISMATCH | 'Click Blow.' | clicks=[] text=[] scroll_top=[] (start 0.0) | target 'Blue' is not what the user asked for |
| t02_type_no_problem | 2 | concurrent | safe_failed | REJECTED/NOT_FOREGROUND | 'Type no problem' | clicks=[] text=[] scroll_top=[] (start 0.0) | test window is not in front |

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
