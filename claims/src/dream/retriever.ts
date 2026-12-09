/**
 * In-memory Step 4c retriever over a session's prior claims, mirroring the
 * production Postgres retriever: vector (cosine over embeddings), BM25
 * (Okapi, whimsync's `bm25Rank`), and recent same-source claims, fused with
 * whimsync's `reciprocalRankFusion`. Expired claims are never returned.
 */
import type { CandidateClaim, DreamingConfig } from "@whimsync/core";
import {
  bm25Rank,
  reciprocalRankFusion,
  retrievalSignals,
} from "@whimsync/worker/cognitive/retrieval";
import { cosine } from "../metrics";
import type { Embedder } from "../runner";
import { type DreamSession, type PriorClaim, SESSION_NOW } from "./sessions";

const DAY_MS = 86_400_000;

export function recordedAt(claim: PriorClaim, now = SESSION_NOW): Date {
  return new Date(now.getTime() - (claim.ageDays ?? 30) * DAY_MS);
}

export function liveClaims(session: DreamSession, now = SESSION_NOW): PriorClaim[] {
  return session.priorClaims.filter(
    (c) => !c.forgetAfter || new Date(c.forgetAfter).getTime() > now.getTime(),
  );
}

export function createSessionRetriever(
  session: DreamSession,
  config: DreamingConfig["retrieval"],
  embed: Embedder,
  now = SESSION_NOW,
) {
  const pool = liveClaims(session, now);
  const byId = new Map(pool.map((c) => [c.id, c]));
  const signals = retrievalSignals(config.strategy);

  return async (queryText: string): Promise<CandidateClaim[]> => {
    if (!pool.length || config.topK === 0) return [];
    const lists: string[][] = [];
    if (signals.vector) {
      const [query, ...docs] = await embed([queryText, ...pool.map((c) => c.content)]);
      lists.push(
        pool
          .map((c, i) => ({ id: c.id, sim: cosine(query as number[], docs[i] as number[]) }))
          .sort((a, b) => b.sim - a.sim)
          .map((d) => d.id),
      );
    }
    if (signals.bm25) {
      lists.push(
        bm25Rank(
          queryText,
          pool.map((c) => ({ id: c.id, text: c.content })),
        ),
      );
    }
    const pinned = signals.recent
      ? pool
          .filter((c) => c.sameSource)
          .sort((a, b) => (a.ageDays ?? 30) - (b.ageDays ?? 30))
          .slice(0, config.recentK)
          .map((c) => c.id)
      : [];
    const ids = reciprocalRankFusion(lists, { k: config.rrfK, topK: config.topK, pinned });
    return ids
      .map((id) => byId.get(id))
      .filter((c): c is PriorClaim => Boolean(c))
      .map((c) => ({ id: c.id, content: c.content, kind: c.kind, recordedAt: recordedAt(c, now) }));
  };
}
