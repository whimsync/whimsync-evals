# Whimsync MemoryBench runner

This is a local evaluation harness around Supermemory MemoryBench's official Python adapters. It calls Whimsync's Hono ingestion endpoint in process and uses the retrieval package's candidate, fusion and hydration functions. It does not measure HTTP latency or implement the Supermemory cloud provider. No production changes are required.

## Reproduce a smoke run

From the whimsync-evals root in PowerShell, use a new run ID for each independent experiment.

```powershell
./memorybench/run.ps1 plan check-locomo
./memorybench/run.ps1 all check-locomo
./memorybench/run.ps1 all check-beam --config memorybench/beam.toml
```

The example configurations use one document and one question each. They test wiring only. A partial history cannot give a meaningful accuracy estimate. For a complete conversation set both limits to 0. An empty units list selects all units. The benchmark process uses an isolated inline text cap. Do not use the sample smoke results as benchmark baselines.

Requirements

- Bun, uv with Python 3.12, Docker, local whimsync-postgres published on 5432 and the valkey/valkey:8-alpine image. Use Docker Desktop's local context. A new wmb_ database is created per ingestion run and retained. Only the disposable queue container started by the harness is stopped and removed. Do not run stages concurrently in one directory.
- Sibling checkouts whimsync and memorybench-ab at the exact commits in TOML. WHIMSYNC_ROOT and MEMORYBENCH_ROOT can point to other clean checkouts. Install Whimsync packages first. The runner checks tracked working tree changes and records dependency versions. uv resolves Python dependencies from the pinned upstream checkout. The upstream dataset cache must be populated or available for download.
- The local Whimsync .env supplies DATABASE_URL, GEMINI_API_KEY and TYPESAFE_API_KEY. The worker gets an allowlist of settings and a fresh local DB name. No Clerk credentials or active object storage credentials are forwarded. Only inline text is supported. Never put credentials in TOML.
- plan reads the selected dataset and resolves worker settings without creating databases or calling models. all performs the live workflow. Model calls incur usage. Reuse the same --config argument for every stage of a run.

## Stages and records

1. plan writes manifest.json, resolved.json and inputs.json. The manifest includes the adapter provenance, exact Git revisions, harness and sample hashes, Python packages, model parameters and reader template hash. A mismatch blocks continuing a run. Only document bodies, dates, unit IDs and search questions enter the bridge. The evaluator retains gold and category metadata.
2. ingest creates a fresh migrated DB and an ephemeral Valkey instance, provisions a test user and separate workspace per conversation, then awaits instant processing of each document in source order. A PostgreSQL custom-format dump and SHA-256 are saved before search. Search reads the retained database. The dump is a backup, not an automatically restored immutable clone. Use a new ID after an interrupted write. Never restore snapshots over a user database.
3. search writes one hits file per question with query vector, prepared keywords, all four candidate lists, fused scores, final output and elapsed times. Embedding and keyword retrieval overlap. Candidate time includes embedding. The base checkout supports raw Gemini embeddings and active retrieval. The history flag requires a compatible pinned commit. No embedding swaps or production writes occur.
4. answer supplies the selected adapter's reader request with the configured generation overrides. Context is ordered type, occurredAt and content, with expiry guidance when applicable. The reader gets no profile or grading rubric.
5. judge uses the upstream LoCoMo llm_judge_mem0 protocol (one judge run) or BEAM 100K with max_doc_bytes 20000 and its upstream per-ability evaluator. Judge temperature and response format follow the adapter unless overridden. Missing token limits mean provider defaults. Incomplete calls are retained. See the retry policy below. Use a new configuration and run ID to change budgets.
6. report requires all question outputs and calls the upstream aggregate method. results.json binds the run manifest and paired question records. Open report.html locally. Reports contain source excerpts and answers. All files in runs/ are ignored by Git and may contain sensitive data. Keep them local.

Worker calls are recorded in worker/ with generation parameters, requests and available model and usage metadata. A worker max output of 0 omits the explicit cap for Gemini. The resolved JEV version can differ from the requested alias. Reader and judge payloads and provider responses live under calls/ by SHA-256 of the exact request. Same-run identical requests reuse the saved response. This is not repeated stochastic sampling. Network errors stop the run. Re-run the failed stage after transient errors. After the retry budget is exhausted use a fresh run. Use sequential stages instead of all after successful ingestion.

## Controlled replay

Copy the original TOML and edit only reader or judge options. Run plan once with --from-run. Use --reuse hits to test a different reader, or --reuse answers for judge-only changes.

```powershell
./memorybench/run.ps1 plan regrade --from-run check-locomo --reuse answers
./memorybench/run.ps1 judge regrade
./memorybench/run.ps1 report regrade
uv run --no-project --python 3.12 python memorybench/tools/audit.py memorybench/runs/check-locomo memorybench/runs/regrade
```

For hits replay run answer before judge. Parent inputs, frozen artifacts and source configuration are checked. The audit command also accepts a single directory. It checks completeness and hashes, prints observed reader and judge IDs, rejects mismatched question selections and flags differing manifest fields before paired counts. Check those differences manually before attributing effects. Repeated judging and causal failure attribution remain separate experiments.

## Checks

```powershell
$env:PYTHONPATH=(Resolve-Path ../memorybench-ab/src).Path
uv run --no-project --python 3.12 --with ../memorybench-ab python memorybench/test_run.py
uv run --directory extractor ruff check ../memorybench
uv run --directory extractor ruff format --check ../memorybench
bun run biome check memorybench/bridge.mjs
```

## Phase 2 controls

The full configurations include all 10 LoCoMo and 20 BEAM 100K conversations. Plan first. The plan stage validates every document with Whimsync's API schema, including the benchmark-only cap of 400,000 JavaScript UTF-16 units. A Bun loader changes the single literal only inside the plan and ingest processes. The production schema is untouched. limits.toml takes the first twelve documents in each of the two previously oversized BEAM conversations for an integration test. It is not a quality sample.

```powershell
./memorybench/run.ps1 plan check-full-beam --config memorybench/beam-full.toml
./memorybench/run.ps1 plan check-full-locomo --config memorybench/locomo-full.toml
./memorybench/run.ps1 all check-limits --config memorybench/limits.toml
./memorybench/run.ps1 probe check-limits --config memorybench/limits.toml
uv run --no-project --python 3.12 python memorybench/tools/stability.py memorybench/runs/check-limits
./memorybench/tools/lifecycle.ps1
```

An independent database is created per ingestion run. Once all documents reach terminal success, pg_dump captures a backup. The database defaults to read-only for new sessions and search verifies that setting and the dump hash. This does not freeze wall-clock expiration or prevent privileged administrative changes. Use cached hits for strict reader comparisons. The probe stage uses the exact saved query vectors and performs two repeat searches per question. Its exact cosine reference adds zero to the distance expression to avoid an approximate vector index scan. Top-50 membership is compared by ID, so a boundary tie can count as a difference. This is candidate agreement, not evidence recall. The actual PostgreSQL planner may choose an exact scan for a small workspace. No ranking changes are applied to production. Lifecycle tests use separate databases, with optional WHIMSYNC_HISTORY_ROOT to test the experimental worktree too.

The reader starts at 16,384 tokens. Only a length finish triggers one replay with 32,768 tokens, retaining both request hashes. A second truncation or any incomplete judge call halts scoring. Worker model budgets remain unchanged. The adjusted BEAM view is supplemental. It removes nine exact question IDs from the pinned 100K corpus, substitutes mean saved rubric credit for event ordering and uses the pinned aggregate. The original score remains in summary. The events array exposes upstream ordering and alignment metrics separately. These measures are not an independent human check of chronology. Adjusted results are not leaderboard-equivalent.

Verify the mapping from the published CSV using its pinned checksum, conversation, ability and exact trimmed question text. Download it to ignored local storage.

```powershell
Invoke-WebRequest https://supermemory.ai/_astro/beam-bugs-confirmed.D2o4VYyG.csv -OutFile memorybench/runs/bugs.csv
$env:PYTHONPATH=(Resolve-Path ../memorybench-ab/src).Path
uv run --no-project --python 3.12 --with ../memorybench-ab python memorybench/tools/verify_exclusions.py memorybench/runs/bugs.csv
```
## Phase 3 reader comparison

The tools below replay the baseline top-ten results for conv-26 and 100K-01. They expect the sibling whim-tiers directory or WHIMSYNC_FROZEN containing each unit's .A.json and .input.json. The runner verifies document order, questions and non-degraded results, hashes the frozen hits and enforces the Phase 2 output budgets. It does not connect to a live Whimsync database. These are development units, one conversation per dataset. No held-out score is implied.

From the evaluation repository root in PowerShell, run the following in sequence. The first two commands invoking Python make live API requests. Run once per cache directory. An interrupted run resumes using exact-request cache keys. The report command is offline.

```powershell
$env:PYTHONPATH=(Resolve-Path ../memorybench-ab/src).Path
$env:PYTHONUTF8=1
Push-Location memorybench
uv run --no-project --python 3.12 --with ../../memorybench-ab python tools/readers.py
uv run --no-project --python 3.12 --with ../../memorybench-ab python tools/repeat_readers.py
uv run --no-project --python 3.12 python tools/reader_report.py
Pop-Location
```

Each arm supplies a single question and context to the official tuned or neutral reader template, temperature 0 and provider-default reasoning. The reader IDs are gemini-3.5-flash, gemini-4-neon and gemini-helium. The judge is gemini-3.8-flash. Identical judge requests share a cached response across arms. The LoCoMo adapter has a mutable judge binding, so each worker owns its own instance. Event-ordering jobs start first because the evaluator performs many alignment calls. Remaining jobs are shuffled with seed 190. Reader latency excludes grading, queueing before dispatch and time spent on retried attempts. Timings describe concurrent batch traffic.

The repeat job uses its own cache. One question per category is selected by lowest SHA-256 digest of its JSON-encoded ID across that category. Scores can vary because both generation and grading are repeated. Check runs/phase3/report.html for paired answers, paired.json for metrics and per-question deltas, and each arm directory for requests, responses, hits, score details and runner provenance. No original production settings are modified.

## Interactive HTML Viewer

Build an offline (`file://`-safe) editorial viewer with token-scale diagrams, expandable conversation rows, comparison bar charts, a log-scale accuracy-vs-context scatter plot, and a slide-over right sidebar (`Summary` / `Retrieved` / `Answers`):

```powershell
uv run --no-project --python 3.12 python memorybench/tools/viewer.py `
  --out memorybench/runs/full_v4 `
  --run locomo=memorybench/runs/full_v4/locomo `
  --run 100K=memorybench/runs/full_v4/100K `
  --title "Whimsync full_v4" `
  --full26 memorybench/runs/full26 `
  --cross26 memorybench/runs/cross26
```

## Updated Adapter Defaults

- `bridge.mjs` groups ingestions per session (`${unit.key}:s00..sN` for LoCoMo; `${unit.key}:${YYYY-MM-DD}` for BEAM, `dreaming: "dynamic"` on earlier parts and `"instant"` on the final part of each session).
- `run.py` surfaces `sessionDate=<ISO>` on raw `chunk` hits when `occurredAt` is empty.
- Full benchmark configs (`locomo-full.toml`, `beam-full.toml`) and smoke configs (`pilot.toml`, `beam.toml`) pin `whimsync` PR #228 with `limit = 20`, `include_expired = true`, `DREAM_CONTEXT_TARGET_TOKENS = "4000"`, `DREAM_CONSOLIDATION_MAX_OUTPUT_TOKENS = "32768"`, `reader = "gemini-4-neon"`, and `judge = "gemini-3.8-flash"`.
