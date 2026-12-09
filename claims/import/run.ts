/**
 * Imports public conversational-memory datasets as dreaming sessions.
 *
 *   bun run dream:import                     # LoCoMo + LongMemEval -> claims/fixtures/sessions/hf-*.json
 *   bun run dream:import -- --locomo 12      # number of LoCoMo windows (default 10)
 *   bun run dream:import -- --refresh        # re-download instead of using claims/.cache
 *
 * Downloads are cached in claims/.cache (gitignored). Output sessions carry a
 * `source` (dataset, licence, reference) and the tag `hf`; the smallest
 * balanced subset is also tagged `hf-min`.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { type DreamSession, validateSession } from "../src/dream/sessions";
import { LOCOMO_URL, locomoCandidates, selectLocomo } from "./locomo";
import { LONGMEMEVAL_URL, longMemEvalSessions } from "./longmemeval";

const SUITE_DIR = join(import.meta.dir, "..");
const CACHE = join(SUITE_DIR, ".cache");
const OUT = join(SUITE_DIR, "fixtures", "sessions");
const HF_MIN_PER_SOURCE = 3;

const log = (m: string) => console.error(`[import] ${m}`);

async function cached(url: string, name: string, refresh: boolean): Promise<unknown> {
  mkdirSync(CACHE, { recursive: true });
  const path = join(CACHE, name);
  if (refresh || !existsSync(path)) {
    log(`downloading ${url}`);
    const res = await fetch(url);
    if (!res.ok) throw new Error(`${url}: HTTP ${res.status}`);
    writeFileSync(path, await res.text());
  }
  return JSON.parse(readFileSync(path, "utf-8"));
}

function write(name: string, sessions: DreamSession[]) {
  const problems = sessions.flatMap((s) => validateSession(s).map((e) => `${s.id}: ${e}`));
  if (problems.length) throw new Error(`Generated invalid sessions:\n  ${problems.join("\n  ")}`);
  const path = join(OUT, name);
  writeFileSync(path, `${JSON.stringify(sessions, null, 2)}\n`);
  const chunks = sessions.reduce((a, s) => a + s.chunks.length, 0);
  const chars = sessions.reduce((a, s) => a + s.chunks.reduce((b, c) => b + c.text.length, 0), 0);
  log(`${path}: ${sessions.length} sessions, ${chunks} chunks, ${chars} chars of chunk text`);
}

const tagMin = (sessions: DreamSession[]) =>
  sessions.map((s, i) => (i < HF_MIN_PER_SOURCE ? { ...s, tags: [...s.tags, "hf-min"] } : s));

async function main() {
  const { values } = parseArgs({
    options: {
      locomo: { type: "string", default: "10" },
      refresh: { type: "boolean", default: false },
    },
  });
  const locomoData = (await cached(LOCOMO_URL, "locomo10.json", values.refresh)) as never[];
  const candidates = locomoCandidates(locomoData);
  log(`LoCoMo: ${candidates.length} windows passed the quality filter`);
  write("hf-locomo.json", tagMin(selectLocomo(candidates, Number(values.locomo))));

  const lme = (await cached(LONGMEMEVAL_URL, "longmemeval_oracle.json", values.refresh)) as never[];
  write("hf-longmemeval.json", tagMin(longMemEvalSessions(lme)));
}

await main();
