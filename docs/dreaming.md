# Dreaming benchmark (`bun run dream`)

Measures whimsync's Stage 4 consolidation ("dreaming") pipeline end to end and lets you compare any configuration of its four steps on the same fixtures:

| Step | What it does | Options |
|---|---|---|
| **4a filter** | Drops noisy chunks before the LLM | `none` (send everything straight through), `jev` (Jev `noul` score), `llm` (Gemini scores chunks); threshold, window (`curr`, `prev_curr`, `prev_curr_next`), batch size, timeout, fail-open, Jev provider/model, filter LLM |
| **4b context** | Builds extraction units | topic on/off, read-only previous chunk on/off, max unit tokens |
| **4c retrieval** | Picks prior claims shown to the LLM | `none`, `vector`, `bm25`, `hybrid`, `hybrid_recent`; top K, recent K, RRF k |
| **4d consolidation** | One structured LLM call per unit | model, grouping (`batch` or `per_chunk`), prompt (`default` or `strict`), temperature, max output tokens |

The code under test is whimsync's own `runDreamPipeline` (`apps/worker/src/cognitive/consolidator.ts`) with its real filter, context prep and consolidation call. Only the database is replaced: prior-claim retrieval runs in memory over each session's claim pool, using the same strategies and fusion as the Postgres retriever (vector cosine, BM25, recent same-source claims, reciprocal-rank fusion, expired claims excluded).

## Setup

Same as the claims suite (`GEMINI_API_KEY`, `EMBEDDING_MODEL` in `.env`, and `../whimsync` checked out on a branch that has the dreaming pipeline). For the Jev filter, also set one of:

```bash
JEV_PROVIDER=cloudflare   CLOUDFLARE_ACCOUNT_ID=...  CLOUDFLARE_API_TOKEN=...
JEV_PROVIDER=aiml         AIML_API_KEY=...
```

Runs that use `filter.strategy=none` or `llm` need no Jev credentials.

## Cheapest useful run: the `min` set

Six tiny sessions (14 chunks, ~450 characters of text) tagged `min`. Each tests one behaviour:

| Session | Tests |
|---|---|
| `min-noise` | All noise: a filter should drop everything, so 0 LLM calls |
| `min-reference` | Filtered setup + "the first one" (read-only prev chunk), recent same-source mutation |
| `min-lookahead` | Question whose answer is in the next chunk (window) |
| `min-vector` | Update found only by meaning (Puma trainers vs Adidas shoes), 8 near-miss priors |
| `min-bm25` | Update found by the exact name `pymupdf4llm`, 8 near-miss priors |
| `min-ttl` | Temporary event (needs `forgetAfter`) next to a durable goal |

```bash
bun run dream:min -- --preset baseline-no-filter,jev-default,llm-filter
bun run dream:min -- --preset retrieval-vector,retrieval-bm25,retrieval-hybrid --set retrieval.topK=3
```

`dream:min` turns the judge off (the judge is the most expensive call per session). With the default config that is at most 5 consolidation calls and 6 Jev calls per configuration. Use `--set retrieval.topK=3` when comparing retrieval: with the default top 15, every strategy retrieves the whole small pool.

## Real conversations: the `hf` sets

`bun run dream:import` downloads two public conversational-memory datasets, filters them for windows that can be labelled confidently, and writes `claims/fixtures/sessions/hf-*.json` (already committed; re-run only to change the selection, e.g. `-- --locomo 20`):

| Set | Sessions | Tests |
|---|---|---|
| `locomo` | 10 windows of 6 real chat turns | Filter on real small talk vs facts; claim extraction from casual chat; recent same-source priors |
| `longmemeval` | 8 knowledge updates (one real user message each) | Retrieval of the outdated claim among 7 similar ones, and the `update` mutation |

```bash
bun run dream -- --tags hf-min --no-judge --preset baseline-no-filter,jev-default,llm-filter   # 6 sessions
bun run dream -- --tags hf --no-judge --preset jev-default                                    # all 18
bun run dream -- --tags longmemeval --no-judge --preset retrieval-vector,retrieval-bm25,retrieval-hybrid --set retrieval.topK=3
```

Sources, licences and how labels are derived: [claims/fixtures/sessions/README.md](../claims/fixtures/sessions/README.md). LoCoMo is CC BY-NC 4.0 (non-commercial use only).

## Running

```bash
bun run dream:list                                   # presets, every option, sessions
bun run dream -- --preset jev-default                # one configuration
bun run dream -- --preset baseline-no-filter,jev-default,llm-filter --runs 3 --rpm 12
bun run dream -- --set filter.strategy=llm --set filter.threshold=0.5
bun run dream -- --sweep filter.strategy=none,jev,llm --sweep retrieval.strategy=vector,hybrid_recent
bun run dream -- --preset jev-default --sweep filter.threshold=0.2,0.35,0.5 --tags filter
bun run dream -- --dry-run --preset llm-filter --set retrieval.topK=5   # print the resolved config only
```

How configurations are built: each `--preset` (or the defaults when none is given) × every combination of `--sweep` values, with `--set` applied last. Defaults come from whimsync core (`DEFAULT_DREAMING_CONFIG`), then `DREAM_*` variables in `.env`.

| Flag | Meaning |
|---|---|
| `--preset a,b` | Named configurations from `claims/presets/*.json` |
| `--set path=value` | Override one option (repeatable) |
| `--sweep path=a,b,c` | Run every value (repeatable; combinations multiply) |
| `--cases id,id` / `--tags t,t` | Choose sessions |
| `--runs N` | Repeat each session (mean ± std across runs) |
| `--rpm N`, `--concurrency N`, `--retries N` | Pacing for consolidation calls |
| `--no-judge`, `--judge-model`, `--judge-rpm` | LLM judge controls (as in the claims suite) |
| `--label`, `--group` | Run name prefix and the group the configurations share in the UI |

Each configuration writes `claims/results/<timestamp>-<label>-<variant>.json` (`kind: "dreaming"`), plus a `.meta.json` that names it and puts it in the group. Compare them in the web UI (`bun run ui`, **Dreaming** page) or with `bun run eval -- compare claims:<A> claims:<B>`.

## Presets

| Preset | Configuration |
|---|---|
| `baseline-no-filter` | No filter: every chunk goes to consolidation |
| `jev-default` | The plan's default: Jev, prev+curr+next, 0.35, hybrid+recent |
| `jev-prev-curr`, `jev-curr-only` | Narrower Jev windows |
| `jev-threshold-0.5` | Stricter keep threshold |
| `llm-filter` | Gemini Flash Lite filter instead of Jev |
| `no-context-prep` | No topic, no read-only previous chunk |
| `retrieval-none`, `retrieval-vector`, `retrieval-bm25`, `retrieval-hybrid` | Single retrieval signals |
| `per-chunk-consolidation` | One LLM call per kept chunk |
| `strict-prompt` | Strict consolidation prompt |
| `flash-consolidation` | `gemini-3.5-flash` for consolidation |

To add one, drop a JSON file in `claims/presets/`: `{ "name", "description", "overrides": { "filter": { ... } } }`. Invalid values fail when presets load.

## Metrics

On top of the claims suite metrics (claim P/R/F1, kind, entities, mutations, evidence, referential integrity, noise, judge):

| Metric | Meaning |
|---|---|
| `filter_signal_recall` | Signal chunks that reached the LLM. A lost signal chunk loses memories. |
| `filter_noise_drop_rate` | Noise chunks dropped before the LLM |
| `filter_accuracy` | Chunks with the right keep/drop decision |
| `chunks_to_llm_rate` | Share of chunks sent to consolidation |
| `filter_error_rate` | Filter batches that failed open |
| `retrieval_target_recall` | Expected mutation targets that were among the retrieved candidates (a missed target means the update can't happen) |
| `forget_after_accuracy` | Matched claims with the right `forgetAfter` presence (temporary vs durable) |
| `llm_calls_per_session`, `filter_calls_per_session` | Model calls |
| `input_tokens_per_session`, `output_tokens_per_session` | Filter + consolidation tokens |
| `cost_usd_per_1k_sessions` | Priced from `extractor/pricing.toml` (`[gemini]` and `[jev]`); shown as missing when a model has no price |

Fill in the Gemini prices in `extractor/pricing.toml` to get costs. Results store token usage only, so editing prices updates every run.

## Session fixtures

`claims/fixtures/sessions/*.json` holds arrays of sessions. A session is one source's pending chunks at consolidation time:

```json
{
  "id": "filter-db-choice-reference",
  "tags": ["filter", "reference"],
  "topic": "Choosing DB for billing ledger",
  "chunks": [
    { "text": "Hey everyone, mic check...", "signal": false },
    { "text": "Should the billing ledger use Postgres or Mongo?", "signal": true },
    { "text": "Definitely the first one, strict ACID matters.", "signal": true }
  ],
  "priorClaims": [
    { "id": "mem-b01", "content": "The billing ledger was prototyped on MongoDB.", "kind": "fact",
      "sameSource": true, "ageDays": 2 }
  ],
  "expected": {
    "claims": [{ "content": "The billing ledger will use PostgreSQL.", "kind": "decision" }],
    "mutations": [{ "targetClaimId": "mem-b01", "action": "update" }]
  }
}
```

- `signal`: ground truth for the filter. Mark setup questions whose answer is in a neighbouring chunk as signal.
- `priorClaims`: the retrieval pool. Add distractors so retrieval is a real choice. `sameSource` + `ageDays` drive "recent source claims"; a past `forgetAfter` marks an expired claim that must never be retrieved.
- `expected.claims[].temporary: true`: the claim should get a `forgetAfter`.
- The session clock is fixed at `2026-06-01T12:00:00Z`.

Sessions are validated on load. A bad kind, a mutation target that isn't a prior claim, or a duplicate id fails with the file and session id.
