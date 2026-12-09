/**
 * Checks Jev credentials with one tiny request (two noul questions, ~100 tokens).
 *
 *   bun run dream:jev-check                       # provider from JEV_PROVIDER (default cloudflare)
 *   bun run dream:jev-check -- --provider typesafe
 *   bun run dream:jev-check -- --model jev-latest # try another model id
 *
 * Prints the provider, model, both scores and token usage, or the API error.
 * Expect a high score for the fact and a low one for the greeting.
 */
import { parseArgs } from "node:util";
import { DEFAULT_DREAMING_CONFIG, JEV_PROVIDERS, type JevProvider } from "@whimsync/core";
import { createJevClient } from "@whimsync/worker/services/jevClient";

const { values } = parseArgs({
  options: {
    provider: { type: "string", default: process.env.JEV_PROVIDER || "cloudflare" },
    model: {
      type: "string",
      default: process.env.JEV_MODEL || DEFAULT_DREAMING_CONFIG.filter.jevModel,
    },
  },
});
const provider = values.provider as JevProvider;
if (!JEV_PROVIDERS.includes(provider)) {
  console.error(`--provider must be one of ${JEV_PROVIDERS.join("|")}`);
  process.exit(1);
}

const question = "Does this chunk contain durable information worth remembering?";
try {
  const res = await createJevClient()({
    provider,
    model: values.model,
    state: { fact: "I'm allergic to peanuts.", greeting: "Hey, good morning!" },
    questions: {
      fact: { type: "noul", instructions: `${question} Judge only the 'fact' text.` },
      greeting: { type: "noul", instructions: `${question} Judge only the 'greeting' text.` },
    },
    timeoutMs: 15_000,
  });
  console.log(`OK  provider=${provider} model=${res.model}`);
  console.log(
    `    fact=${res.answers.fact?.toFixed(2)} greeting=${res.answers.greeting?.toFixed(2)}`,
  );
  console.log(`    tokens in=${res.inputTokens} out=${res.outputTokens}`);
} catch (err) {
  console.error(`FAILED provider=${provider} model=${values.model}`);
  console.error(`    ${err instanceof Error ? err.message : String(err)}`);
  process.exit(1);
}
