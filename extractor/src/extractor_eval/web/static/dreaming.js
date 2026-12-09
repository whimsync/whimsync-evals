"use strict";

/* Dreaming benchmark (claims/dream.ts): run form generated from the CLI's own
 * option description, grouped run list, and per-run / per-session detail.
 * Uses the shared helpers from app.js and manage.js (h, mount, get, api, ...). */

const DREAM_STEPS = ["4a filter", "4b context", "4c retrieval", "4d consolidation"];
const DREAM_STEP_TITLES = {
  "4a filter": "Step 4a · Noise filter",
  "4b context": "Step 4b · Context prep",
  "4c retrieval": "Step 4c · Prior-claim retrieval",
  "4d consolidation": "Step 4d · Consolidation",
};
const DREAM_HEADLINE = [
  ["claim_f1", "Claim F1"],
  ["mutation_accuracy", "Mutations"],
  ["filter_signal_recall", "Signal kept"],
  ["filter_noise_drop_rate", "Noise dropped"],
  ["chunks_to_llm_rate", "To LLM"],
  ["retrieval_target_recall", "Target recall"],
  ["llm_calls_per_session", "LLM calls"],
  ["cost_usd_per_1k_sessions", "$ / 1k"],
  ["latency_p50_ms", "p50"],
];

const dreamGetPath = (obj, path) => path.split(".").reduce((o, k) => (o == null ? o : o[k]), obj);

/** Formats a dreaming metric by key (catalog units are coarse: ratio/count/ms). */
function fmtDream(key, v) {
  if (v == null || Number.isNaN(v)) return "–";
  if (key.startsWith("cost_")) return "$" + v.toFixed(v < 1 ? 4 : 2);
  if (key.endsWith("_ms")) return Math.round(v) + "ms";
  if (key.endsWith("_per_session")) return v.toFixed(v < 10 ? 2 : 0);
  return pct(v);
}

/** The value the CLI form would send for a field, as text for an input. */
const fieldText = (v) => (v == null ? "" : String(v));

function parseFieldValue(field, raw) {
  if (field.type === "boolean") return raw === true || raw === "true";
  if (field.type === "number" || field.type === "integer") {
    const n = Number(raw);
    return Number.isNaN(n) ? raw : n;
  }
  return raw;
}

// ---------- page ----------

async function viewDreaming(params) {
  const tab = params.get("tab") || "run";
  const head = h(
    "header",
    { class: "page-head" },
    h(
      "div",
      {},
      h("h1", {}, "Dreaming"),
      h(
        "p",
        { class: "lede" },
        "Benchmark whimsync's Stage 4 pipeline (filter → context → retrieval → consolidation) under any mix of settings. Each configuration becomes one run; a run's configurations share a group.",
      ),
    ),
    seg(
      [
        ["run", "New dreaming run"],
        ["runs", "Dreaming runs"],
      ],
      tab,
      (t) => setHashParams("#/dreaming", { tab: t }),
    ),
  );
  if (tab === "runs") return viewDreamRuns(head, params);
  return viewDreamForm(head, params);
}

async function viewDreamForm(head, params) {
  let info;
  try {
    info = await get("/api/dreaming/options");
  } catch (e) {
    mount($app, head, h("div", { class: "notice" }, e.message));
    return;
  }
  const saved = local.get("dream-form", {});
  const defaults = info.defaults;
  const fields = info.fields;
  const state = {
    values: Object.fromEntries(
      fields.map((f) => [f.path, saved.values?.[f.path] ?? dreamGetPath(defaults, f.path)]),
    ),
    sweep: new Set(saved.sweep || []),
    sweepValues: saved.sweepValues || {},
    presets: new Set((saved.presets || []).filter((p) => info.presets.some((x) => x.name === p))),
    cases: new Set((saved.cases || []).filter((c) => info.sessions.some((s) => s.id === c))),
    tags: new Set((saved.tags || []).filter((t) => info.tags.includes(t))),
    runs: saved.runs || 1,
    judge: saved.judge ?? true,
    rpm: saved.rpm ?? 0,
    concurrency: saved.concurrency ?? 2,
    label: params.get("label") || saved.label || "",
    group: saved.group || "",
  };
  const persist = () =>
    local.set("dream-form", {
      ...state,
      sweep: [...state.sweep],
      presets: [...state.presets],
      cases: [...state.cases],
      tags: [...state.tags],
    });

  /** Values that matter for `field.when`: the set value, or every swept value. */
  const liveValues = (path) =>
    state.sweep.has(path) ? state.sweepValues[path] || [] : [state.values[path]];
  const visible = (f) =>
    !f.when || liveValues(f.when.path).some((v) => f.when.in.includes(String(v)));

  const request = () => {
    const sets = {};
    const sweeps = {};
    for (const f of fields) {
      if (!visible(f)) continue;
      if (state.sweep.has(f.path)) {
        const vals = (state.sweepValues[f.path] || []).map((v) => parseFieldValue(f, v));
        if (vals.length) sweeps[f.path] = vals;
      } else if (fieldText(state.values[f.path]) !== fieldText(dreamGetPath(defaults, f.path))) {
        sets[f.path] = parseFieldValue(f, state.values[f.path]);
      }
    }
    return {
      presets: [...state.presets],
      sets,
      sweeps,
      runs: Number(state.runs) || 1,
      cases: [...state.cases],
      tags: [...state.tags],
      label: state.label.trim() || null,
      group: state.group.trim() || null,
      judge: state.judge,
      rpm: Number(state.rpm) || 0,
      concurrency: Number(state.concurrency) || 1,
    };
  };

  const stepsHost = h("div", { class: "stack" });
  const presetsHost = h("div", { class: "option-cards dream-presets" });
  const sessionsHost = h("div", {});
  const preview = h("div", { class: "run-summary" });
  const runBtn = h("button", { class: "primary big" }, "Start dreaming run");

  // ---- option controls ----
  function control(f) {
    const onChange = (v) => {
      state.values[f.path] = v;
      changed();
    };
    const v = state.values[f.path];
    if (f.type === "enum")
      return h(
        "select",
        { onchange: (e) => onChange(e.target.value) },
        f.options.map((o) => h("option", { value: o, selected: o === v }, o)),
      );
    if (f.type === "boolean")
      return h("input", {
        type: "checkbox",
        role: "switch",
        checked: v === true,
        onchange: (e) => onChange(e.target.checked),
      });
    if (f.type === "number" || f.type === "integer")
      return h("input", {
        type: "number",
        value: fieldText(v),
        min: f.min,
        max: f.max,
        step: f.type === "integer" ? 1 : f.stepSize || "any",
        onchange: (e) => onChange(e.target.value === "" ? null : Number(e.target.value)),
      });
    return h("input", {
      type: "text",
      value: fieldText(v),
      onchange: (e) => onChange(e.target.value),
    });
  }

  function sweepControl(f) {
    const cur = new Set((state.sweepValues[f.path] || []).map(String));
    const setVals = (vals) => {
      state.sweepValues[f.path] = vals;
      changed();
    };
    const choices = f.type === "enum" ? f.options : f.type === "boolean" ? ["true", "false"] : null;
    if (choices)
      return h(
        "div",
        { class: "chips" },
        choices.map((o) =>
          h(
            "label",
            { class: "chip" },
            h("input", {
              type: "checkbox",
              checked: cur.has(o),
              onchange: (e) => {
                const next = new Set(cur);
                e.target.checked ? next.add(o) : next.delete(o);
                setVals(choices.filter((c) => next.has(c)));
              },
            }),
            " ",
            o,
          ),
        ),
      );
    return h("input", {
      type: "text",
      value: [...cur].join(", "),
      placeholder: "comma separated, e.g. 0.2, 0.35, 0.5",
      onchange: (e) => setVals(csvList(e.target.value)),
    });
  }

  function fieldRow(f) {
    const swept = state.sweep.has(f.path);
    const def = dreamGetPath(defaults, f.path);
    const isDefault = !swept && fieldText(state.values[f.path]) === fieldText(def);
    return h(
      "div",
      { class: "field dream-field" + (isDefault ? "" : " changed") },
      h(
        "div",
        { class: "dream-field-head" },
        h("span", { class: "field-label", title: f.path }, f.label),
        h("code", { class: "small muted" }, f.path),
        h(
          "label",
          { class: "small", title: "Run every listed value (one configuration each)" },
          h("input", {
            type: "checkbox",
            checked: swept,
            onchange: (e) => {
              if (e.target.checked) {
                state.sweep.add(f.path);
                if (!state.sweepValues[f.path]?.length)
                  state.sweepValues[f.path] = [fieldText(state.values[f.path])];
              } else state.sweep.delete(f.path);
              changed();
            },
          }),
          " sweep",
        ),
        isDefault
          ? null
          : h(
              "button",
              {
                class: "ghost small",
                title: `Default: ${fieldText(def)}`,
                onclick: () => {
                  state.sweep.delete(f.path);
                  state.values[f.path] = def;
                  changed();
                },
              },
              "reset",
            ),
      ),
      swept ? sweepControl(f) : control(f),
      h("small", { class: "muted" }, f.help, swept ? "" : ` Default: ${fieldText(def)}.`),
    );
  }

  function drawSteps() {
    mount(
      stepsHost,
      DREAM_STEPS.map((step) => {
        const rows = fields.filter((f) => f.step === step && visible(f));
        return h(
          "section",
          { class: "card pad" },
          h("h2", {}, DREAM_STEP_TITLES[step] || step),
          rows.map(fieldRow),
        );
      }),
    );
  }

  function drawPresets() {
    mount(
      presetsHost,
      info.presets.map((p) =>
        h(
          "label",
          { class: `option-card${state.presets.has(p.name) ? " on" : ""}` },
          h("input", {
            type: "checkbox",
            checked: state.presets.has(p.name),
            onchange: (e) => {
              e.target.checked ? state.presets.add(p.name) : state.presets.delete(p.name);
              changed();
            },
          }),
          h("span", {}, h("b", {}, p.name), h("small", {}, p.description)),
        ),
      ),
    );
  }

  function drawSessions() {
    const toggle = (set, key) => (e) => {
      e.target.checked ? set.add(key) : set.delete(key);
      changed();
    };
    mount(
      sessionsHost,
      h(
        "div",
        { class: "field" },
        h("span", { class: "field-label" }, "Tags (any match; none = all)"),
        h(
          "div",
          { class: "chips" },
          info.tags.map((t) =>
            h(
              "label",
              { class: "chip" },
              h("input", {
                type: "checkbox",
                checked: state.tags.has(t),
                onchange: toggle(state.tags, t),
              }),
              " ",
              t,
            ),
          ),
        ),
      ),
      h(
        "div",
        { class: "pick-list" },
        info.sessions.map((s) =>
          h(
            "label",
            { class: "pick-item" },
            h("input", {
              type: "checkbox",
              checked: state.cases.has(s.id),
              onchange: toggle(state.cases, s.id),
            }),
            h(
              "span",
              {},
              h("b", {}, s.id),
              h(
                "small",
                {},
                `${s.topic || "(no topic)"} · ${s.signal}/${s.chunks} signal chunks · ${s.tags.join(", ")}`,
              ),
            ),
          ),
        ),
      ),
    );
  }

  let previewSeq = 0;
  let previewTimer = null;
  function schedulePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(drawPreview, 350);
  }
  async function drawPreview() {
    const seq = ++previewSeq;
    mount(preview, h("p", { class: "muted small" }, "Resolving configurations…"));
    try {
      const out = await api("POST", "/api/dreaming/dry-run", request());
      if (seq !== previewSeq) return;
      const stat = (n, text) =>
        h("div", { class: "rs-stat" }, h("b", {}, String(n)), h("span", {}, text));
      mount(
        preview,
        h(
          "div",
          { class: "rs-stats" },
          stat(out.variants.length, out.variants.length === 1 ? "configuration" : "configurations"),
          stat(out.sessions, "sessions"),
          stat(out.runs, out.runs === 1 ? "run" : "runs"),
        ),
        h(
          "p",
          { class: "muted small" },
          `${out.variants.length} configurations × ${out.sessions} sessions × ${out.runs} runs = ${out.jobs} pipeline runs${state.judge ? ", each judged" : ""}.`,
        ),
        h(
          "ul",
          { class: "plain small dream-variants" },
          out.variants.map((v) =>
            h("li", {}, h("b", {}, v.name), " ", h("code", {}, v.description)),
          ),
        ),
        h(
          "details",
          { class: "more" },
          h("summary", {}, "Command"),
          h("pre", { class: "md-raw" }, out.argv.join(" ")),
        ),
      );
      runBtn.disabled = !out.sessions;
    } catch (e) {
      if (seq !== previewSeq) return;
      mount(preview, h("p", { class: "warn-text small" }, e.message));
      runBtn.disabled = true;
    }
  }

  function changed() {
    persist();
    drawSteps();
    drawPresets();
    drawSessions();
    schedulePreview();
  }

  const input = (key, attrs) =>
    h("input", {
      ...attrs,
      value: fieldText(state[key]),
      oninput: (e) => {
        state[key] = attrs.type === "number" ? Number(e.target.value) : e.target.value;
        persist();
        schedulePreview();
      },
    });
  const judge = h("input", {
    type: "checkbox",
    role: "switch",
    checked: state.judge,
    onchange: (e) => {
      state.judge = e.target.checked;
      persist();
      schedulePreview();
    },
  });

  runBtn.addEventListener("click", () =>
    startJob("POST", "/api/dreaming/run", request(), "Dreaming run queued"),
  );

  drawSteps();
  drawPresets();
  drawSessions();
  drawPreview();

  mount(
    $app,
    head,
    h(
      "div",
      { class: "run-form" },
      h(
        "div",
        { class: "stack" },
        h(
          "section",
          { class: "card pad" },
          h(
            "div",
            { class: "section-head" },
            h("h2", {}, "Presets"),
            h(
              "span",
              { class: "muted small" },
              "Each picked preset is one configuration (none = the settings below only). Settings below apply on top of every preset.",
            ),
          ),
          presetsHost,
        ),
        stepsHost,
        h(
          "section",
          { class: "card pad" },
          h(
            "div",
            { class: "section-head" },
            h("h2", {}, "Sessions"),
            h("span", { class: "muted small" }, "None picked = all sessions."),
          ),
          sessionsHost,
        ),
      ),
      h(
        "aside",
        { class: "card pad run-settings" },
        h("h2", {}, "Run"),
        field("Run name", input("label", { type: "text", placeholder: "e.g. jev vs llm filter" })),
        field(
          "Group",
          input("group", { type: "text", placeholder: "default: <name>-<time>" }),
          "All configurations of this run share it.",
        ),
        field(
          "Repeats",
          input("runs", { type: "number", min: 1, max: 20 }),
          "Each session is run this many times (mean ± std).",
        ),
        h(
          "label",
          { class: "switch-row" },
          judge,
          h(
            "span",
            {},
            h("b", {}, "Gemini judge"),
            h("small", {}, "Labels compound, noise and unsupported claims."),
          ),
        ),
        h(
          "details",
          { class: "more" },
          h("summary", {}, "More settings"),
          field(
            "Requests / minute",
            input("rpm", { type: "number", min: 0 }),
            "0 = unlimited. Use 12 on free-tier keys.",
          ),
          field("Concurrency", input("concurrency", { type: "number", min: 1, max: 16 })),
          h(
            "button",
            {
              class: "ghost small",
              onclick: () => {
                local.set("dream-form", {});
                route();
              },
            },
            "Reset everything to defaults",
          ),
          h(
            "button",
            {
              class: "ghost small",
              onclick: async () => {
                await attempt(() => get("/api/dreaming/options?refresh=true"), "Options reloaded");
                route();
              },
            },
            "Reload options from dream.ts",
          ),
        ),
        preview,
        runBtn,
      ),
    ),
  );
}

// ---------- run list ----------

async function viewDreamRuns(head) {
  const runs = await get("/api/dreaming/runs");
  const groups = new Map();
  for (const r of runs) {
    const g = r.dreaming?.group || r.groups[0] || "(ungrouped)";
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(r);
  }
  if (!runs.length) {
    mount(
      $app,
      head,
      h(
        "div",
        { class: "card pad empty-state" },
        h("h2", {}, "No dreaming runs yet"),
        h(
          "p",
          {},
          "Start one from the ",
          h("a", { href: "#/dreaming" }, "New dreaming run"),
          " tab, or run ",
          h("code", {}, "bun run dream"),
          ".",
        ),
      ),
    );
    return;
  }
  mount(
    $app,
    head,
    [...groups].map(([group, items]) =>
      h(
        "section",
        { class: "card pad", style: "margin-top:14px" },
        h(
          "div",
          { class: "section-head" },
          h("h2", {}, group),
          h(
            "div",
            { class: "page-actions" },
            h(
              "span",
              { class: "muted small" },
              `${items.length} configuration${items.length === 1 ? "" : "s"}`,
            ),
            items.length > 1
              ? h(
                  "a",
                  { class: "btn", href: `#/compare?ids=${enc(items.map((r) => r.id).join(","))}` },
                  "Compare group",
                )
              : null,
          ),
        ),
        h(
          "div",
          { class: "table-wrap" },
          h(
            "table",
            {},
            h(
              "thead",
              {},
              h(
                "tr",
                {},
                h("th", {}, ""),
                h("th", {}, "Run"),
                h("th", {}, "Configuration"),
                DREAM_HEADLINE.map(([, label]) => h("th", { class: "num" }, label)),
              ),
            ),
            h(
              "tbody",
              {},
              items.map((r) => {
                const best = (key) => {
                  const vals = items.map((x) => x.headline.all[key]).filter((v) => v != null);
                  return vals.length > 1 ? vals : null;
                };
                return h(
                  "tr",
                  {},
                  h(
                    "td",
                    {},
                    h("input", {
                      type: "checkbox",
                      "aria-label": `Add ${r.name} to compare`,
                      checked: selection.has(r.id),
                      onchange: (e) => selection.toggle(r.id, e.target.checked),
                    }),
                  ),
                  h(
                    "td",
                    {},
                    h("a", { href: runLink(r.id) }, r.name),
                    h("div", { class: "small muted" }, fmtDate(r.created_at)),
                  ),
                  h("td", { class: "small" }, h("code", {}, r.dreaming?.description || "defaults")),
                  DREAM_HEADLINE.map(([key]) => {
                    const v = r.headline.all[key];
                    const vals = best(key);
                    const lowerBetter = /cost|calls|latency|to_llm/.test(key);
                    const top =
                      vals &&
                      v != null &&
                      v === (lowerBetter ? Math.min(...vals) : Math.max(...vals));
                    return h("td", { class: "num" + (top ? " better" : "") }, fmtDream(key, v));
                  }),
                );
              }),
            ),
          ),
        ),
      ),
    ),
  );
}

// ---------- run detail ----------

function dreamSessionStats(data) {
  const stats = {};
  for (const r of data.results || []) {
    const s = (stats[r.episodeId] ||= { f1: [], kept: [], noise: [], calls: [], errors: 0 });
    if (r.error) s.errors++;
    if (r.metrics) s.f1.push(r.metrics.claims.f1);
    const m = r.dream?.metrics;
    if (m) {
      if (m.signalRecall != null) s.kept.push(m.signalRecall);
      if (m.noiseDropRate != null) s.noise.push(m.noiseDropRate);
      s.calls.push(m.llmCalls);
    }
  }
  const mean = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : null);
  return Object.fromEntries(
    Object.entries(stats).map(([k, s]) => [
      k,
      {
        f1: mean(s.f1),
        kept: mean(s.kept),
        noise: mean(s.noise),
        calls: mean(s.calls),
        errors: s.errors,
      },
    ]),
  );
}

async function viewDreamRun(runId, d, params) {
  const data = d.claims;
  let comments = d.comments;
  const session = params.get("session");
  const allGroups = Object.keys(await get("/api/groups"));
  const catalog = Object.fromEntries((data.catalog || []).map((c) => [c.key, c]));
  const cfg = data.dreaming || {};
  const header = h(
    "div",
    {},
    h(
      "div",
      { class: "crumbs" },
      h("a", { href: "#/dreaming?tab=runs" }, "Dreaming runs"),
      " / ",
      session ? h("a", { href: runLink(runId) }, d.record.name) : d.record.name,
      session ? ` / ${session}` : "",
    ),
    h(
      "div",
      { class: "page-head" },
      h(
        "h1",
        {},
        editableName(d.record, () => {}),
      ),
      h(
        "div",
        { class: "page-actions" },
        h(
          "a",
          {
            class: "btn",
            href: `#/dreaming?label=${enc(data.label || "")}`,
            title: "Open the form (your saved form settings are kept)",
          },
          "New run",
        ),
        h(
          "button",
          {
            onclick: () => {
              selection.toggle(runId, !selection.has(runId));
              route();
            },
          },
          selection.has(runId) ? "✓ In compare" : "Add to compare",
        ),
      ),
    ),
    h(
      "div",
      { class: "meta-line" },
      badge("dreaming", "info"),
      h("span", {}, "created ", h("b", {}, fmtDate(d.record.created_at))),
      h("span", {}, "consolidation ", h("b", {}, data.model)),
      h("span", {}, "filter ", h("b", {}, cfg.config?.filter?.strategy || "–")),
      h("span", {}, "retrieval ", h("b", {}, cfg.config?.retrieval?.strategy || "–")),
      h("span", {}, "runs ", h("b", {}, data.runs)),
      h("span", {}, "commit ", h("b", { class: "mono" }, data.gitSha)),
    ),
    h("p", { class: "small" }, "Configuration: ", h("code", {}, cfg.description || "defaults")),
    groupEditor(d.record, null, allGroups),
  );
  if (session) {
    mount($app, header, dreamSession(runId, data, session, comments));
    return;
  }
  const summaryTable = h(
    "table",
    {},
    h(
      "thead",
      {},
      h(
        "tr",
        {},
        ["Metric", "Mean", "Std"].map((x) => h("th", { class: x === "Metric" ? "" : "num" }, x)),
      ),
    ),
    h(
      "tbody",
      {},
      Object.entries(data.summary || {}).map(([k, v]) =>
        h(
          "tr",
          {},
          h("td", { title: catalog[k]?.description || "" }, catalog[k]?.label || k),
          h("td", { class: "num" }, fmtDream(k, v.mean)),
          h("td", { class: "num muted" }, v.std == null ? "–" : fmtDream(k, v.std)),
        ),
      ),
    ),
  );
  const stats = dreamSessionStats(data);
  const sessions = h(
    "table",
    {},
    h(
      "thead",
      {},
      h(
        "tr",
        {},
        ["Session", "Tags", "Claim F1", "Signal kept", "Noise dropped", "LLM calls", ""].map(
          (x, i) => h("th", { class: i > 1 && i < 6 ? "num" : "" }, x),
        ),
      ),
    ),
    h(
      "tbody",
      {},
      Object.entries(data.episodes || {}).map(([id, e]) => {
        const s = stats[id] || {};
        const n = comments.filter((c) => c.target && c.target.case === id).length;
        const href = runLink(runId, `?session=${enc(id)}`);
        return h(
          "tr",
          { class: "clickable", onclick: () => (location.hash = href) },
          h(
            "td",
            {},
            h("a", { href }, id),
            s.errors ? [" ", badge(`${s.errors} error`, "bad")] : null,
          ),
          h("td", { class: "small" }, (e.tags || []).join(", ")),
          h("td", { class: "num" }, fmtDream("x", s.f1)),
          h(
            "td",
            { class: "num" + (s.kept != null && s.kept < 1 ? " worse" : "") },
            fmtDream("x", s.kept),
          ),
          h("td", { class: "num" }, fmtDream("x", s.noise)),
          h("td", { class: "num" }, s.calls == null ? "–" : s.calls.toFixed(1)),
          h("td", {}, n ? badge(`💬 ${n}`, "info") : null),
        );
      }),
    ),
  );
  mount(
    $app,
    header,
    h(
      "div",
      { class: "two-col", style: "margin-top:14px" },
      h("div", { class: "card pad" }, h("h3", {}, "Summary"), summaryTable),
      h(
        "div",
        { class: "stack" },
        h(
          "div",
          { class: "card pad" },
          h("h3", {}, "Pipeline config"),
          jsonBlock(cfg.config || {}),
        ),
        h(
          "div",
          { class: "card pad" },
          h("h3", {}, "Comments"),
          commentsPanel({
            runId,
            comments,
            target: null,
            linkFor: (t) => runLink(runId, `?session=${enc(t.case)}`),
            onChange: (c) => (comments = c),
          }),
        ),
      ),
    ),
    h(
      "div",
      { class: "card pad", style: "margin-top:14px" },
      h("h3", {}, "Sessions"),
      h("div", { class: "table-wrap" }, sessions),
    ),
  );
}

/** One row per chunk: signal label vs the filter's decision. */
function chunkStrip(e, r) {
  const verdicts = r?.dream?.chunks || [];
  const units = r?.dream?.units || [];
  const unitOf = new Map();
  const prevOf = new Set();
  units.forEach((u, i) => {
    for (const idx of u.chunkIndexes) unitOf.set(idx, i);
    if (u.prevContextIndex != null) prevOf.add(u.prevContextIndex);
  });
  return h(
    "div",
    { class: "dream-chunks" },
    e.chunks.map((c, i) => {
      const v = verdicts[i] || { kept: true, score: null };
      const lost = c.signal && !v.kept;
      const leaked = !c.signal && v.kept;
      const cls = lost ? "lost" : leaked ? "leaked" : v.kept ? "kept" : "dropped";
      return h(
        "div",
        { class: `dream-chunk ${cls}` },
        h(
          "div",
          { class: "dream-chunk-head small" },
          h("b", {}, `#${i}`),
          badge(c.signal ? "signal" : "noise", c.signal ? "good" : ""),
          badge(v.kept ? "kept" : "dropped", lost ? "bad" : leaked ? "warn" : v.kept ? "info" : ""),
          h(
            "span",
            { class: "muted" },
            v.score == null ? "score –" : `score ${v.score.toFixed(2)}`,
          ),
          unitOf.has(i) ? badge(`unit ${unitOf.get(i) + 1}`, "info") : null,
          prevOf.has(i) ? badge("read-only context", "warn") : null,
          lost ? h("span", { class: "worse" }, "lost signal") : null,
          leaked ? h("span", { class: "warn-text" }, "noise sent to LLM") : null,
        ),
        h("div", { class: "small" }, c.text),
      );
    }),
  );
}

function dreamRunPane(e, r) {
  if (!r) return h("div", { class: "muted small" }, "No result.");
  const res = r.result || {};
  const targets = new Set((e.expected.mutations || []).map((m) => m.targetClaimId));
  const prior = Object.fromEntries((e.priorClaims || []).map((c) => [c.id, c]));
  const usage = [...(r.dream?.usage?.filter || []), ...(r.dream?.usage?.consolidation || [])];
  const m = r.dream?.metrics || {};
  return h(
    "div",
    {},
    h(
      "div",
      { class: "small muted" },
      `run ${r.run} · ${Math.round(r.latencyMs)} ms · claim F1 ${fmtDream("x", r.metrics?.claims?.f1)} · ${m.chunksToLlm ?? "?"}/${m.totalChunks ?? "?"} chunks to LLM · ${m.llmCalls ?? 0} LLM calls`,
    ),
    r.error ? h("div", { class: "notice" }, r.error) : null,
    h("h3", {}, "Chunks"),
    chunkStrip(e, r),
    h("h3", {}, "Extraction units"),
    claimList(r.dream?.units || [], (u) => [
      `chunks ${u.chunkIndexes.map((x) => "#" + x).join(", ")}`,
      u.prevContextIndex != null
        ? [" ", badge(`+ read-only #${u.prevContextIndex}`, "warn")]
        : null,
      ` · ${Math.round(u.latencyMs)} ms · candidates: `,
      u.candidateIds.length
        ? u.candidateIds.map((id) => [badge(id, targets.has(id) ? "good" : ""), " "])
        : h("span", { class: "muted" }, "none"),
      u.error ? [" ", badge("error", "bad"), " ", u.error] : null,
    ]),
    targets.size
      ? h(
          "p",
          { class: "small" },
          "Expected mutation targets: ",
          [...targets].map((id) => {
            const hit = (r.dream?.units || []).some((u) => u.candidateIds.includes(id));
            return [badge(`${id} ${hit ? "retrieved" : "missed"}`, hit ? "good" : "bad"), " "];
          }),
          h(
            "span",
            { class: "muted" },
            [...targets]
              .map((id) => prior[id]?.content)
              .filter(Boolean)
              .join(" · "),
          ),
        )
      : null,
    h("h3", {}, "Claims"),
    claimList(res.claims, (c) => [
      badge(c.kind || "?"),
      " ",
      c.content,
      c.forgetAfter ? [" ", badge(`forget after ${c.forgetAfter}`, "warn")] : null,
    ]),
    h("h3", {}, "Entities"),
    claimList(res.entityRelationships, (x) => `${x.subject} —${x.predicate}→ ${x.object}`),
    h("h3", {}, "Mutations"),
    claimList(res.mutations, (x) => [
      badge(x.action, x.action === "noop" ? "" : "warn"),
      ` ${x.targetClaimId}${x.replacementContent ? " → " + x.replacementContent : ""}`,
    ]),
    h("h3", {}, "Usage"),
    claimList(
      usage,
      (u) => `${u.model}: ${u.calls} call(s), ${u.inputTokens} in / ${u.outputTokens} out tokens`,
    ),
  );
}

function dreamExpected(e) {
  return h(
    "div",
    {},
    h("div", { class: "small" }, h("b", {}, "Topic: "), e.topic || "(none)"),
    h("h3", {}, "Expected claims"),
    claimList(e.expected.claims, (c) => [
      badge(c.kind || "?"),
      " ",
      c.content,
      c.temporary ? [" ", badge("temporary", "warn")] : null,
    ]),
    h("h3", {}, "Expected entities"),
    claimList(e.expected.entities, (x) => `${x.subject} —${x.predicate}→ ${x.object}`),
    h("h3", {}, "Expected mutations"),
    claimList(e.expected.mutations, (x) => [badge(x.action), " ", x.targetClaimId]),
    h("h3", {}, "Prior claims"),
    claimList(e.priorClaims, (c) => [
      h("code", {}, c.id),
      " ",
      c.content,
      c.sameSource ? [" ", badge("same source", "info")] : null,
      c.forgetAfter ? [" ", badge(`expires ${c.forgetAfter.slice(0, 10)}`, "warn")] : null,
    ]),
  );
}

function dreamSession(runId, data, sessionId, comments) {
  const e = data.episodes[sessionId];
  if (!e) return h("div", { class: "notice" }, `No session ${sessionId} in this run.`);
  const results = (data.results || []).filter((r) => r.episodeId === sessionId);
  return h(
    "div",
    {},
    h("h2", {}, sessionId, " ", h("a", { class: "small", href: runLink(runId) }, "← all sessions")),
    h(
      "div",
      { class: "sbs", style: `--cols:${1 + Math.max(1, results.length)}` },
      h(
        "div",
        { class: "card pane" },
        h("div", { class: "pane-head" }, h("span", { class: "title" }, "Expected")),
        h("div", { class: "pane-body" }, dreamExpected(e)),
      ),
      (results.length ? results : [null]).map((r) =>
        h(
          "div",
          { class: "card pane" },
          h(
            "div",
            { class: "pane-head" },
            h("span", { class: "title" }, r ? `Run ${r.run}` : "Result"),
          ),
          h("div", { class: "pane-body" }, dreamRunPane(e, r)),
        ),
      ),
    ),
    h(
      "div",
      { class: "card pad", style: "margin-top:14px" },
      h("h3", {}, "Comments on this session"),
      commentsPanel({
        runId,
        comments,
        target: { case: sessionId },
        filter: (c) => c.target && c.target.case === sessionId,
      }),
    ),
  );
}
