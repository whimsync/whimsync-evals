# Phase 5 paired MemoryBench evaluation

| Metric | A | FH | Change in percentage points | Approximate 95% interval for change |
|---|---:|---:|---:|---:|
| LoCoMo, 1540 | 87.73% | 88.44% | +0.71 | −0.26 to +1.50 |
| BEAM 100K, 400 | 64.19% | 67.00% | +2.81 | +0.02 to +5.52 |
| BEAM adjusted, 391 | 66.19% | 69.44% | +3.25 | +0.50 to +5.98 |

LoCoMo had 48 wins and 37 losses. BEAM had 66 improved and 50 reduced scores, including partial credit. Adjusted BEAM excludes nine faulty questions and uses saved rubric coverage for events, so it does not measure chronology. Keep it separate from the original. Cross-provider leaderboard comparisons are uncontrolled.

The paired bootstrap resamples conversations 3000 times with seed 195. With only 10 and 20 conversations these intervals are exploratory. The reader was tuned during earlier pilots. Outside the 4 and 6 pilot conversations, LoCoMo moved from 87.66% to 88.49% and original BEAM from 64.97% to 66.84%. This is a single fresh run per arm. Fresh extraction and filtering vary. The experiment cannot attribute gains to formatting or history individually.

## Configuration

Whimsync develop 631773c5739866c31caed445249434698b548f79 and MemoryBench c43fa5dcd48541f3f53366a891e1ed2e2ca81db8. Preserve the local whim-history changes and eval harness with the manifests. Git SHAs alone omit those edits.

Both arms used Gemini Embedding 2 at 768 dimensions, 50 candidates per search, RRF 60 and top 10. JEV 1.14.0 used batches of 25 and threshold 0.35. Gemini 3.1 Flash Lite summarized and Helium consolidated with temperature zero and low reasoning. Gemini 4 Neon answered with 16384 output tokens available, retrying at 32768 on truncation. Gemini 3.8 Flash judged. Exact request caching was shared within Phase 5. One LoCoMo judgment per question. The benchmark-only document cap was raised to 400k.

A used raw embeddings and standard current retrieval. FH formatted documents as `title: none | text: ...` and queries as `task: search result | query: ...`, retaining pooled chunk vectors for consolidation candidate lookup. FH used the local history worktree at search time to include overdue active and expired claims. Archived expired claims have vector access only under the partial lexical index. Reader context adds expiry metadata and guidance. Neither arm exposes superseded, retracted or pending claims. Expiry used live time.

Each arm processed all 272 LoCoMo and 666 BEAM documents in separate databases, sequentially within each conversation. Snapshots were preserved before search. Zero failed chunks, pending claims, empty searches or unparseable judgments. Three reader truncations recovered. Two FH launches stopped before documents due to an overly broad embedding hook. Fresh launches used the narrowed hook. Three post-acceptance Windows file rename failures required verified database receipt recovery without reingestion. See recovery sidecars and retained bridge revisions. Only missing searches were retried after rate limits.

## Timing and follow-up

Search median / p95 in ms rose from 465 / 519 to 489 / 608 on LoCoMo and 486 / 549 to 512 / 674 on BEAM. Median embedding alone ranged from 398 to 427 ms. Concurrent API load, pauses and different time windows limit attribution. Recovered receipts lack precise ingestion timing. No provider billing comparison was established.

Inspect the five BEAM preference regressions and the 15 LoCoMo multi-hop losses first. Compare each snapshot with history toggled while keeping embeddings fixed. Check for stale preferences and displaced supporting results before changing ranking. Repeat latency measurements interleaved. Event ordering remains low at 20.67% on the original metric.

## Local artifacts and reproduction

Open runs/phase5/report.html. See summary.json, the two *-paired.json and *-strata.json files and per-arm results, manifests, logs and database snapshots. Treat traces as data.

With Python 3.12, local memorybench-ab/src on PYTHONPATH, MemoryBench dependencies, Docker, Bun and the configured Whimsync environment, the runner sequence in a separate clean output workspace is

1. Run `python tools/five.py DATASET ARM fresh` for locomo and beam crossed with A and FH.
2. Validate each directory using `python tools/check5.py runs/phase5/DATASET-ARM`.
3. Run `python tools/grade5.py` to finish answers, judging and official reports.
4. Run `python tools/strata5.py locomo beam` and `python tools/report5.py` for offline analysis.

The runners resume existing artifacts. Keep the original directories intact.
