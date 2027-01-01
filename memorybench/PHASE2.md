# Phase 2 reliability review

Whimsync 631773c / MemoryBench c43fa5d. The full dataset plans check loading and API validation only. The live smoke workflow and rescored pilot are separate.

## Coverage and processing

- LoCoMo loaded 10 units, 272 documents, 1,540 questions. Largest document 6,602 UTF-16 units.
- BEAM 100K loaded 20 units, 666 documents, 400 questions. The isolated 400,000-unit cap admits documents 8 and 12 of conversations 04 and 05 (348,922 and 53,180). Both exceeded the production cap.
- The live limits run ingested the first 12 documents per affected conversation chronologically. All 24 completed. The largest document produced 503 indexed chunks. JEV rejected all 503 for consolidation. The second oversized document produced 59 indexed chunks, all filtered. The filter was unchanged.
- During conversation 05 document 5, job 17 hit an ambiguous retained prior citation. The normal worker retry completed it. No manual correction, lost ingestion or scoring exclusion. See limits.log. Monitor recurrence during full ingestion.
- Four partial-history questions completed as transport checks. No length finishes. Do not use these answers as accuracy estimates. The simulated length test checks retry and cache behavior.
- 18 baseline and 19 experimental history retrieval tests passed in separate databases. These are overlapping suites. They cover workspace isolation, lifecycle eligibility, keyword fallback, stale chunks and hydration. They do not establish historical reasoning quality.

## Retrieval stability

A separate read-only clone of the earlier ten-unit pilot supplied four saved query vectors per conversation, sampled at quarter intervals. All 80 repeats matched initial candidate lists, returned IDs and order. Top-50 exact reference agreement was 1,980/1,980 claim IDs and 1,999/2,000 chunk IDs. The only changed ID on 100K-06-knowledge_update-1 tied at cosine distance 0.2710691255967964. All eight repeats in the limits run matched and exact reference overlap was 54/54 claims and 200/200 chunks. Small workspaces may use exact plans. These results apply to fixed indexes, vectors and observation times. For reader comparisons reuse saved hits.

## Rescoring previous BEAM pilot

The [published audit](https://supermemory.ai/blog/beam-benchmark-bugs/) maps to nine of the 400 pinned questions. Only 100K-02-abstention-1 was present in the 120-question pilot. The adjusted view removes it and uses average judge rubric credit in place of order for twelve event questions. The original view is preserved. Both use the upstream per-conversation and per-ability aggregation.

| Configuration | Original 120 | Adjusted 119 | Ordering | Event coverage |
|---|---:|---:|---:|---:|
| Baseline | 58.82% | 60.88% | 16.09% | 28.33% |
| Formatting | 61.41% | 63.14% | 19.77% | 28.75% |
| History | 61.92% | 63.87% | 17.20% | 28.33% |

These numbers reuse old answers including the original length-limited attempts. The scoring change alone does not improve retrieval. No model selection or full end-to-end benchmark has been performed in this phase. Local ignored outputs are under runs/ including pilot-A.json, pilot-F.json, pilot-H.json, stability/stability.json and limits/report.html. Use tools/audit.py for existing reports. Harness edits invalidate continuation of earlier manifests by design.
