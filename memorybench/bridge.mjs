import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const root = process.env.RUN_ROOT;
const stage = process.argv[2];
const source = (file) => import(pathToFileURL(path.join(process.env.WS_ROOT, file + ".ts")).href);
const file = (name) => path.join(root, name + ".json");
const read = (name) => JSON.parse(fs.readFileSync(file(name), "utf8"));
function save(name, v) {
  const p = file(name);
  fs.mkdirSync(path.dirname(p), { recursive: true });
  fs.writeFileSync(p + ".tmp", JSON.stringify(v));
  for (let attempt = 0; ; attempt++) {
    try {
      fs.renameSync(p + ".tmp", p);
      break;
    } catch (error) {
      if (attempt >= 12 || !["EPERM", "EBUSY", "EACCES"].includes(error.code)) throw error;
      Bun.sleepSync(100);
    }
  }
}
const cfg = read("manifest").config;
const experiment = read("manifest").phase5;
const fh = experiment?.arm === "FH";
if (fh) {
  const target = path.resolve(process.env.WS_ROOT, "packages/ai/src/embeddingService.ts");
  Bun.plugin({
    name: "phase5-embedding-format",
    setup(build) {
      build.onLoad({ filter: /src[\\/]embeddingService\.ts$/ }, ({ path: filename }) => {
        if (path.resolve(filename) !== target) return;
        let src = fs.readFileSync(filename, "utf8");
        for (const [old, replacement] of [
          [
            "executeEmbedContent([text],",
            'executeEmbedContent(["task: search result | query: "+text],',
          ],
          [
            "executeEmbedContent(batch);",
            'executeEmbedContent(batch.map(text=>"title: none | text: "+text));',
          ],
        ]) {
          if (src.split(old).length !== 2) throw Error("Embedding code changed");
          src = src.replace(old, replacement);
        }
        return { loader: "ts", contents: src };
      });
    },
  });
}
async function parallel(items, width, fn) {
  let cursor = 0;
  const failures = [];
  await Promise.all(
    Array.from({ length: width }, async () => {
      while (cursor < items.length) {
        const item = items[cursor++];
        try {
          await fn(item);
        } catch (err) {
          console.error("Unit error", item.key, err);
          failures.push(item.key);
        }
      }
    }),
  );
  if (failures.length) throw Error("Incomplete: " + failures.join(","));
}
const { resolveDreamingConfig } = await source("packages/core/src/dreaming/config");
const effective = resolveDreamingConfig();
const data = read("inputs");
if (stage === "plan" || stage === "ingest") {
  const schemaFile = path.resolve(process.env.WS_ROOT, "apps/api/src/schemas/memory.ts");
  const cap = read("manifest").policy.text_limit;
  Bun.plugin({
    name: "benchmark-inline-cap",
    setup(build) {
      build.onLoad({ filter: /schemas[\\/]memory\.ts$/ }, (args) => {
        if (path.resolve(args.path) !== schemaFile) return;
        const src = fs.readFileSync(args.path, "utf8");
        if (src.split("50000,").length !== 2) throw Error("Schema changed");
        return {
          loader: "ts",
          contents: src.replace("50000,", cap + ",").replace("50,000 chars", cap + " chars"),
        };
      });
    },
  });
  const { CreateMemorySchema } = await source("apps/api/src/schemas/memory");
  const docs = [];
  for (const unit of data)
    for (const [index, doc] of unit.docs.entries()) {
      CreateMemorySchema.parse({
        text: doc.text,
        customId: unit.key,
        dreaming: "instant",
        metadata: { sessionDateISO: doc.date },
      });
      docs.push({ unit: unit.key, index, chars: doc.text.length });
    }
  if (CreateMemorySchema.safeParse({ text: "x".repeat(cap + 1) }).success)
    throw Error("Upper limit missing");
  save("preflight", {
    cap,
    count: docs.length,
    max: Math.max(...docs.map((d) => d.chars)),
    oversized: docs.filter((d) => d.chars > 50000),
  });
}

if (stage === "plan") {
  save("resolved", effective);
  process.exit(0);
}
if (JSON.stringify(effective) !== JSON.stringify(read("resolved")))
  throw Error("Worker config drift");
if (
  !/^wmb_[a-f0-9]{16}$/.test(read("db").name) ||
  new URL(process.env.DATABASE_URL).pathname !== "/" + read("db").name
)
  throw Error("Unsafe database");
const { db, schema, eq, queryClient } = await source("packages/db/src/index");

const { getAiClient } = await source("packages/ai/src/aiClient");
const models = getAiClient().models;
const send = globalThis.fetch;
globalThis.fetch = async (url, options) => {
  const response = await send(url, options);
  if (new URL(url.url ?? url).hostname === "api.typesafe.ai") {
    const content = await response
      .clone()
      .json()
      .catch(() => null);
    save("worker/jev-" + crypto.randomUUID(), {
      status: response.status,
      model: content?.model,
      usage: content?.usage,
      request: JSON.parse(options.body),
    });
  }
  return response;
};
let n = 0;
for (const method of ["generateContent", "embedContent"]) {
  const original = models[method].bind(models);
  models[method] = async (request) => {
    const id = "worker/" + stage + "-" + crypto.randomUUID();
    if (fh && method === "embedContent") {
      for (const content of request.contents) {
        const text = content.parts[0].text;
        if (
          !text.startsWith("task: search result | query: ") &&
          !text.startsWith("title: none | text: ")
        )
          throw Error("Unformatted embedding");
      }
    }
    const started = Date.now();
    const response = await original(request);
    save(id, {
      request,
      model: response.modelVersion,
      usage: response.usageMetadata,
      finish: response.candidates?.map((x) => x.finishReason),
      ms: Date.now() - started,
    });
    return response;
  };
}
function groupBySession(unit, dataset) {
  const groups = [];
  const byKey = new Map();
  for (const [i, doc] of unit.docs.entries()) {
    const baseKey =
      dataset === "locomo"
        ? `${unit.key}:s${String(i).padStart(2, "0")}`
        : `${unit.key}:${String(doc.date).slice(0, 10)}`;
    let g = byKey.get(baseKey);
    if (!g) {
      g = { customId: baseKey, docs: [] };
      byKey.set(baseKey, g);
      groups.push(g);
    }
    g.docs.push(doc);
  }
  return groups;
}

if (stage === "ingest") {
  const dataset = cfg.dataset.name;
  const { app } = await source("apps/api/src/index");
  const { userService } = await source("apps/api/src/services/userService");
  const { orgService } = await source("apps/api/src/services/orgService");
  const { chunkerWorker } = await source("apps/worker/src/consumers/chunkerConsumer");
  const { consolidationWorker } = await source("apps/worker/src/consumers/consolidationConsumer");
  if (experiment) consolidationWorker.concurrency = experiment.ingest_width;
  async function waitForChunking(ingestionId, orgId, start) {
    for (;;) {
      const [row] = await db
        .select()
        .from(schema.ingestions)
        .where(eq(schema.ingestions.id, ingestionId));
      if (!row || row.orgId !== orgId || row.status === "failed" || Date.now() - start > 3600000)
        throw Error("Chunking failed or timed out: " + ingestionId);
      if (row.status === "completed") return row;
      await Bun.sleep(300);
    }
  }
  async function waitForDreaming(ingestionId, orgId, start) {
    for (;;) {
      const [row] = await db
        .select()
        .from(schema.ingestions)
        .where(eq(schema.ingestions.id, ingestionId));
      if (
        !row ||
        row.orgId !== orgId ||
        row.status === "failed" ||
        row.dreamingStatus === "failed" ||
        Date.now() - start > 3600000
      )
        throw Error("Ingestion failed or timed out: " + ingestionId);
      if (row.status === "completed" && ["completed", "skipped"].includes(row.dreamingStatus))
        return row;
      await Bun.sleep(500);
    }
  }
  await parallel(data, experiment?.ingest_width ?? 1, async (unit) => {
    const id = read("db").name + "-" + unit.key;
    await userService.findOrProvisionUser({
      id,
      email: id + "@whimsync.test",
      name: "MemoryBench",
    });
    const [org] = await orgService.getUserOrgs(id);
    const key = "ingested/" + unit.key;
    const state = fs.existsSync(file(key)) ? read(key) : { org: org.id, docs: [], sessions: [] };
    if (state.org !== org.id) throw Error("Scope mismatch");
    const doneSessions = new Set((state.sessions ?? []).map((s) => s.customId));
    for (const session of groupBySession(unit, dataset)) {
      if (doneSessions.has(session.customId)) continue;
      const sessionEntries = [];
      for (const [j, doc] of session.docs.entries()) {
        const isLastPart = j === session.docs.length - 1;
        const entry = { start: Date.now(), customId: session.customId, date: doc.date };
        state.docs.push(entry);
        sessionEntries.push(entry);
        const response = await app.request("/v1/memories", {
          method: "POST",
          headers: {
            "x-test-clerk-user-id": id,
            "x-org-id": org.id,
            "content-type": "application/json",
          },
          body: JSON.stringify({
            text: doc.text,
            customId: session.customId,
            dreaming: isLastPart ? "instant" : "dynamic",
            metadata: { sessionDateISO: doc.date },
          }),
        });
        if (!response.ok)
          throw Error("Ingestion " + response.status + " " + session.customId + " part " + j);
        Object.assign(entry, (await response.json()).data);
        const row = await waitForChunking(entry.ingestionId, org.id, entry.start);
        if (state.workspaceId && state.workspaceId !== row.workspaceId)
          throw Error("Workspace changed");
        state.workspaceId = row.workspaceId;
      }
      for (const entry of sessionEntries) {
        const row = await waitForDreaming(entry.ingestionId, org.id, entry.start);
        Object.assign(entry, { done: row.dreamingStatus, ms: Date.now() - entry.start });
      }
      state.sessions = [
        ...(state.sessions ?? []),
        { customId: session.customId, parts: session.docs.length },
      ];
      save(key, state);
    }
  });
  await Promise.all([chunkerWorker.close(), consolidationWorker.close()]);
} else if (stage === "search" || stage === "probe") {
  if ((await queryClient`show transaction_read_only`)[0].transaction_read_only !== "on")
    throw Error("Unfrozen search database");
  const { findCandidates, searchQueryText, fuseCandidates, loadRanked } = await source(
    "packages/retrieval/src/index",
  );
  const { generateTextEmbedding } = await source("packages/ai/src/embeddingService");
  const { include_expired: includeExpired, limit } = cfg.retrieval;
  if (
    includeExpired &&
    !fs
      .readFileSync(path.join(process.env.WS_ROOT, "packages/retrieval/src/claimSearch.ts"), "utf8")
      .includes("includeExpired")
  )
    throw Error("History unsupported at this commit");
  const offsets = new Map();
  for (const u of data) {
    offsets.set(u.key, n);
    n += u.queries.length;
  }
  await parallel(data, experiment?.search_width ?? 1, async (unit) => {
    let index = offsets.get(unit.key);
    const { workspaceId, org, docs } = read("ingested/" + unit.key);
    const [scope] = await db
      .select()
      .from(schema.sources)
      .where(eq(schema.sources.id, docs[0].sourceId));
    if (
      scope.workspaceId !== workspaceId ||
      scope.orgId !== org ||
      docs.length !== unit.docs.length ||
      docs.some((d) => !d.done)
    )
      throw Error("Invalid workspace");
    for (const { query, id } of unit.queries) {
      const key = "hits/" + index++;
      if (stage === "probe") {
        const saved = read(key);
        if (saved.workspaceId !== workspaceId || saved.id !== id || saved.query !== query)
          throw Error("Invalid probe scope");
        save("probes/" + (index - 1), await probe(saved, workspaceId, includeExpired, limit));
        continue;
      }
      if (fs.existsSync(file(key))) continue;
      const start = performance.now(),
        bm25Query = searchQueryText(query);
      let embeddingMs;
      const embedding = generateTextEmbedding(query).then((v) => {
        embeddingMs = performance.now() - start;
        return v;
      });
      const candidates = await findCandidates({
        workspaceId,
        bm25Query,
        queryEmbedding: embedding,
        filters: { includeExpired },
      });
      const queryEmbedding = await embedding;
      const candidateMs = performance.now() - start;
      const fusion = fuseCandidates(candidates);
      const knownDistances = new Map();
      for (const kind of ["claim", "chunk"])
        for (const h of candidates[kind + "Vector"])
          knownDistances.set(kind + ":" + h.id, h.distance);
      const results = await loadRanked(fusion, {
        workspaceId,
        queryEmbedding,
        knownDistances,
        limit,
        includeExpired,
      });
      save(key, {
        id,
        query,
        workspaceId,
        queryEmbedding,
        bm25Query,
        candidates,
        fusion: [...fusion],
        results,
        embeddingMs,
        candidateMs,
        totalMs: performance.now() - start,
      });
    }
  });
} else throw Error("Invalid stage");
await queryClient.end();
process.exit(0);

// Compare actual search order against repeat runs and an exact cosine scan.
async function probe(saved, workspaceId, includeExpired, limit) {
  const { findCandidates, loadRanked, fuseCandidates } = await source(
    "packages/retrieval/src/index",
  );
  const { queryEmbedding, bm25Query, results, candidates } = saved;
  const v = JSON.stringify(queryEmbedding);
  const runs = [];
  for (let i = 0; i < 2; i++) {
    const c = await findCandidates({
      workspaceId,
      bm25Query,
      queryEmbedding: Promise.resolve(queryEmbedding),
      filters: { includeExpired },
    });
    const rows = await loadRanked(fuseCandidates(c), {
      workspaceId,
      queryEmbedding,
      limit,
      includeExpired,
    });
    const ids = rows.map((r) => r.id);
    runs.push({
      ids,
      orderMatch: JSON.stringify(ids) === JSON.stringify(results.map((r) => r.id)),
      overlap: results.filter((r) => ids.includes(r.id)).length,
      listsMatch: JSON.stringify(c) === JSON.stringify(candidates),
    });
  }
  // Adding zero prevents the pgvector approximate index ordering path.
  const claims =
    await queryClient`select id,embedding <=> ${v}::vector as d from memory_claims where workspace_id=${workspaceId} and embedding is not null and ((status='active' and (forget_after is null or forget_after>now())) or (${includeExpired} and status in ('active','expired'))) order by (embedding <=> ${v}::vector)+0,id limit 50`;
  const chunks =
    await queryClient`select id,embedding <=> ${v}::vector as d from chunks where workspace_id=${workspaceId} and status='completed' and embedding is not null order by (embedding <=> ${v}::vector)+0,id limit 50`;
  function compare(rows, hits) {
    const ids = rows.map((r) => r.id);
    const matched = hits.filter((h) => ids.includes(h.id)).length;
    return { ids, matched, recall: ids.length ? matched / ids.length : null };
  }
  return {
    id: saved.id,
    runs,
    claims: compare(claims, candidates.claimVector),
    chunks: compare(chunks, candidates.chunkVector),
  };
}
