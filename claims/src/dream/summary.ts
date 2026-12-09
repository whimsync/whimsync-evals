/**
 * Dreaming summary: the claims-suite summary (claim/entity/mutation/judge
 * metrics) plus filter, retrieval, TTL and cost metrics per session.
 * Cost is priced from extractor/pricing.toml at summary time; results files
 * store token usage only, like the parser suite.
 */
import { readFileSync } from "node:fs";
import type { ModelUsage } from "@whimsync/core";
import { CATALOG, type MetricSpec } from "../catalog";
import { mean } from "../metrics";
import { type RunSummary, summarizeRun } from "../summary";
import type { DreamMetrics, DreamRun } from "./runner";
import type { DreamSession } from "./sessions";

export type Prices = Record<string, { input_per_million: number; output_per_million: number }>;

/** Reads `[gemini]` and `[jev]` model prices from a pricing.toml. */
export function loadPrices(path: string): Prices {
  try {
    const toml = Bun.TOML.parse(readFileSync(path, "utf-8")) as Record<string, unknown>;
    return { ...(toml.gemini as Prices), ...(toml.jev as Prices) };
  } catch {
    return {};
  }
}

/** USD for usage rows, or null when any model has no price. */
export function priceUsage(rows: ModelUsage[], prices: Prices): number | null {
  let total = 0;
  for (const r of rows) {
    const p = prices[r.model] ?? prices[r.model.replace(/^models\//, "")];
    if (!p) return null;
    total += (r.inputTokens * p.input_per_million + r.outputTokens * p.output_per_million) / 1e6;
  }
  return total;
}

export const DREAM_CATALOG: MetricSpec[] = [
  ...CATALOG,
  ...(
    [
      ["filter_signal_recall", "Signal kept", "higher", "Signal chunks that reached the LLM"],
      ["filter_noise_drop_rate", "Noise dropped", "higher", "Noise chunks dropped before the LLM"],
      ["filter_accuracy", "Filter accuracy", "higher", "Chunks with the right keep/drop decision"],
      [
        "retrieval_target_recall",
        "Retrieval target recall",
        "higher",
        "Expected mutation targets shown to the LLM",
      ],
      [
        "forget_after_accuracy",
        "forgetAfter accuracy",
        "higher",
        "Matched claims with the right TTL presence",
      ],
      ["chunks_to_llm_rate", "Chunks to LLM", "lower", "Share of chunks sent to consolidation"],
      ["filter_error_rate", "Filter errors", "lower", "Filter batches that failed open"],
    ] as const
  ).map(
    ([key, label, better, description]): MetricSpec => ({
      key,
      label,
      better,
      unit: "ratio",
      tolerance: "absolute",
      summary: true,
      description,
    }),
  ),
  ...(
    [
      ["llm_calls_per_session", "LLM calls / session", "Consolidation calls"],
      ["filter_calls_per_session", "Filter calls / session", "Jev or LLM filter requests"],
      ["input_tokens_per_session", "Input tokens / session", "Filter + consolidation input tokens"],
      [
        "output_tokens_per_session",
        "Output tokens / session",
        "Filter + consolidation output tokens",
      ],
    ] as const
  ).map(
    ([key, label, description]): MetricSpec => ({
      key,
      label,
      better: "lower",
      unit: "count",
      tolerance: "relative",
      summary: true,
      description,
    }),
  ),
  {
    key: "cost_usd_per_1k_sessions",
    label: "Cost / 1k sessions (USD)",
    better: "lower",
    unit: "count",
    tolerance: "relative",
    summary: true,
    description:
      "Filter + consolidation cost from extractor/pricing.toml (null when a price is missing)",
  },
];

const nonNull = (v: (number | null)[]) => v.filter((x): x is number => x !== null);

export function summarizeDreamRun(
  rows: DreamRun[],
  sessions: Map<string, DreamSession>,
  prices: Prices,
): RunSummary {
  const base = summarizeRun(
    rows,
    new Map([...sessions].map(([id, s]) => [id, { id, tags: s.tags } as never])),
  );
  const dreams = rows.flatMap((r) => (r.dream ? [r.dream] : []));
  if (!dreams.length) return base;
  const m = dreams.map((d) => d.metrics);
  const usage = dreams.map((d) => [...d.usage.filter, ...d.usage.consolidation]);
  const costs = usage.map((u) => priceUsage(u, prices));
  const sumTokens = (k: "inputTokens" | "outputTokens") =>
    mean(usage.map((u) => u.reduce((a, r) => a + r[k], 0)));
  const pick = (f: (x: DreamMetrics) => number | null) => mean(nonNull(m.map(f)));
  return {
    ...base,
    filter_signal_recall: pick((x) => x.signalRecall),
    filter_noise_drop_rate: pick((x) => x.noiseDropRate),
    filter_accuracy: pick((x) => x.filterAccuracy),
    retrieval_target_recall: pick((x) => x.retrievalTargetRecall),
    forget_after_accuracy: pick((x) => x.forgetAfterAccuracy),
    chunks_to_llm_rate:
      m.reduce((a, x) => a + x.chunksToLlm, 0) /
      Math.max(
        1,
        m.reduce((a, x) => a + x.totalChunks, 0),
      ),
    filter_error_rate: pick((x) => (x.filterCalls ? x.filterErrors / x.filterCalls : null)),
    llm_calls_per_session: pick((x) => x.llmCalls),
    filter_calls_per_session: pick((x) => x.filterCalls),
    input_tokens_per_session: sumTokens("inputTokens"),
    output_tokens_per_session: sumTokens("outputTokens"),
    cost_usd_per_1k_sessions: costs.some((c) => c === null)
      ? null
      : (mean(costs as number[]) ?? 0) * 1000,
  };
}
