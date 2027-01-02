"""Generate an interactive, offline-friendly HTML benchmark viewer (file:// safe).

Usage:
    python memorybench/tools/viewer.py \
      --out memorybench/runs/full_v4 \
      --run locomo=memorybench/runs/full_v4/locomo \
      --run 100K=memorybench/runs/full_v4/100K \
      --title "Whimsync full_v4" \
      --full26 memorybench/runs/full26 \
      --cross26 memorybench/runs/cross26

Outputs:
    <out>/viewer.html
    <out>/viewer-data-<key>.js  (loaded via <script src="..."> so file:// works with zero CORS)
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reliability import EXCLUDED as BEAM_EXCLUDED

# Context windows for the scale diagram (display metadata only).
CONTEXT_WINDOWS = {
    "gemini-4-neon": 1_000_000,
    "gemini-3.8-flash": 1_000_000,
    "gemini-3.5-flash": 1_000_000,
    "gemini-helium": 1_000_000,
    "claude-sonnet-5.5": 1_000_000,
}

GOLD_RE = re.compile(r"\nGold answer:\s*([^\n]+)")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf8"))


def approx_tokens(text: str) -> int:
    return max(0, math.ceil(len(text or "") / 4))


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    idx = min(len(xs) - 1, max(0, round((len(xs) - 1) * p)))
    return xs[idx]


def pretty_cat(cat: str) -> str:
    return cat.replace("_", " ").replace("-", " ").title()


def extract_reference(score_obj: dict[str, Any]) -> str:
    detail = score_obj.get("detail") or {}
    nuggets = detail.get("nuggets") or []
    if nuggets:
        return " | ".join(
            str(n.get("nugget", "")).replace("LLM response should ", "").strip()
            for n in nuggets[:4]
            if n.get("nugget")
        ) + (f" (+{len(nuggets) - 4} more)" if len(nuggets) > 4 else "")
    calls = score_obj.get("calls") or []
    if calls:
        msg = (calls[0].get("request") or {}).get("messages") or []
        if msg:
            matches = GOLD_RE.findall(msg[0].get("content", ""))
            if matches:
                return matches[-1].strip()
    return ""


def extract_judge_notes(score_obj: dict[str, Any]) -> dict[str, Any]:
    detail = score_obj.get("detail") or {}
    nuggets = detail.get("nuggets") or []
    if nuggets:
        return {
            "kind": "nuggets",
            "items": [
                {
                    "criterion": str(n.get("nugget", "")),
                    "score": float(n.get("score", 0)),
                    "reason": str(n.get("reason", "")),
                }
                for n in nuggets
            ],
        }
    calls = score_obj.get("calls") or []
    explanation = ""
    if calls:
        raw = calls[0].get("response_text") or ""
        try:
            parsed = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
            explanation = str(parsed.get("explanation") or parsed.get("reason") or "")
        except json.JSONDecodeError:
            explanation = raw.strip()
    return {"kind": "single", "text": explanation}


def load_baselines(
    ds_key: str, full26: Path | None, cross26: Path | None
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Optional reference bars & scatter baselines from full26/cross26."""
    bars: list[dict[str, Any]] = []
    scatter_ctx: dict[str, float] = {}
    if not full26 or not (full26 / "comparison.json").exists():
        return bars, scatter_ctx
    comp = read_json(full26 / "comparison.json").get("runs", {})
    effects = (
        read_json(cross26 / "effects.json").get("data", {})
        if cross26 and (cross26 / "effects.json").exists()
        else {}
    )
    if ds_key == "locomo":
        c1 = comp.get("locomo-1")
        if c1:
            u = c1["meter"]["usage"]["reader"]
            scatter_ctx["Config 1 (Helium)"] = u["input"] / max(1, u["calls"])
            bars.append(
                {
                    "label": "Config 1 (Helium)",
                    "score": c1["summary"]["score"],
                    "ctx": scatter_ctx["Config 1 (Helium)"],
                    "note": "gemini-helium consol, gemini-4-neon reader",
                }
            )
        e1 = effects.get("locomo-original")
        if e1:
            bars.append(
                {
                    "label": "E1 (old Flash Lite)",
                    "score": e1["scores"][1],
                    "ctx": None,
                    "note": "old 3.1 Flash Lite consol, gemini-4-neon reader",
                }
            )
    else:
        c1 = comp.get("100K-1")
        if c1:
            u = c1["meter"]["usage"]["reader"]
            scatter_ctx["Config 1 (Helium)"] = u["input"] / max(1, u["calls"])
            bars.append(
                {
                    "label": "Config 1 (Helium)",
                    "score": c1["summary"].get("audited", c1["summary"]["score"]),
                    "ctx": scatter_ctx["Config 1 (Helium)"],
                    "note": "audited; gemini-helium consol, gemini-4-neon reader",
                }
            )
        e1 = effects.get("100K-audited")
        if e1:
            bars.append(
                {
                    "label": "E1 (old Flash Lite)",
                    "score": e1["scores"][1],
                    "ctx": None,
                    "note": "audited; old 3.1 Flash Lite consol, gemini-4-neon reader",
                }
            )
    return bars, scatter_ctx


def load_workspace_counts(run_dir: Path) -> dict[str, dict[str, int]]:
    """Fetch total/active memories and chunk counts per workspace from local Postgres."""
    db_path = run_dir / "db.json"
    if not db_path.exists():
        return {}
    try:
        db_meta = read_json(db_path)
    except (OSError, ValueError):
        return {}
    db_name = str(db_meta.get("name") or "")
    if not re.fullmatch(r"[A-Za-z0-9_]+", db_name):
        return {}
    container = str(db_meta.get("container") or "whimsync-postgres")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", container):
        container = "whimsync-postgres"
    sql = (
        "SELECT w.id, "
        "COALESCE(cl.total, 0), COALESCE(cl.active, 0), COALESCE(ch.total, 0) "
        "FROM workspaces w "
        "LEFT JOIN ("
        "SELECT workspace_id, count(*) AS total, "
        "count(*) FILTER (WHERE status = 'active') AS active "
        "FROM memory_claims GROUP BY workspace_id"
        ") cl ON cl.workspace_id = w.id "
        "LEFT JOIN ("
        "SELECT workspace_id, count(*) AS total "
        "FROM chunks GROUP BY workspace_id"
        ") ch ON ch.workspace_id = w.id;"
    )
    cmd_base = ["sh", "-c", f'psql -U "$POSTGRES_USER" -d {db_name} -t -A -F "|" -c "{sql}"']
    for target in dict.fromkeys([container, "whimsync-postgres"]):
        try:
            proc = subprocess.run(
                ["docker", "exec", target, *cmd_base],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            counts: dict[str, dict[str, int]] = {}
            for line in proc.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = line.split("|")
                if len(parts) != 4:
                    continue
                wid, total_mem, active_mem, total_chk = parts
                counts[wid] = {
                    "memoriesTotal": int(total_mem),
                    "memoriesActive": int(active_mem),
                    "chunksTotal": int(total_chk),
                }
            return counts
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    print(f"Warning: could not query stored workspace counts for {db_name} from Postgres.")
    return {}


def build_dataset_bundle(
    ds_key: str,
    run_dir: Path,
    full26: Path | None,
    cross26: Path | None,
    title: str = "Whimsync",
) -> dict[str, Any]:
    summary = read_json(run_dir / "summary.json")
    meter = read_json(run_dir / "meter.json")
    results = read_json(run_dir / "results.json")
    inputs = read_json(run_dir / "inputs.json")
    manifest = read_json(run_dir / "manifest.json") if (run_dir / "manifest.json").exists() else {}
    excluded_ids = set(BEAM_EXCLUDED) if ds_key == "100K" else set()
    exclude_path = full26 / "100K-excluded.json" if full26 and ds_key == "100K" else None
    if exclude_path and exclude_path.exists():
        excluded_ids |= set(read_json(exclude_path))

    reader_model = summary.get("reader") or manifest.get("policy", {}).get("reader", {}).get(
        "model", "reader"
    )
    judge_model = summary.get("judge") or manifest.get("policy", {}).get("judge", {}).get(
        "model", "judge"
    )
    ctx_window = CONTEXT_WINDOWS.get(reader_model, 1_000_000)

    # Index reader calls by digest (for tokens & latency).
    reader_calls: dict[str, dict[str, Any]] = {}
    rc_dir = run_dir / "calls" / "reader"
    if rc_dir.exists():
        for f in rc_dir.glob("*.json"):
            x = read_json(f)
            reader_calls[f.stem] = x

    # Map unit metadata (sessions, doc tokens, workspace ID).
    unit_info: dict[str, dict[str, Any]] = {}
    unit_ws: dict[str, str] = {}
    for u in inputs:
        docs = u.get("docs") or []
        doc_tokens = sum(approx_tokens(d.get("text", "")) for d in docs)
        if ds_key == "locomo":
            sessions = len(docs)
        else:
            sessions = len({str(d.get("date", ""))[:10] for d in docs})
        uk = u["key"]
        unit_info[uk] = {
            "key": uk,
            "sessions": sessions,
            "docs": len(docs),
            "tokens": doc_tokens,
        }
        ing_path = run_dir / "ingested" / f"{uk}.json"
        if ing_path.exists():
            wid = read_json(ing_path).get("workspaceId")
            if wid:
                unit_ws[uk] = str(wid)
    ws_counts = load_workspace_counts(run_dir)

    # Build question rows + per-unit buckets.
    questions: list[dict[str, Any]] = []
    by_unit: dict[str, list[int]] = {u["key"]: [] for u in inputs}
    latencies: list[float] = []
    mem_tok_all: list[int] = []
    chk_tok_all: list[int] = []
    prm_tok_all: list[int] = []
    tot_sent_all: list[int] = []
    mem_cnt_all: list[int] = []
    chk_cnt_all: list[int] = []

    for i, res_row in enumerate(results):
        hit = read_json(run_dir / "hits" / f"{i}.json")
        ans = read_json(run_dir / "answers" / f"{i}.json")
        sc = read_json(run_dir / "scores" / f"{i}.json")
        call = reader_calls.get(ans.get("call", ""), {})
        usage = call.get("usage") or {}
        prompt_tok = int(usage.get("prompt_tokens") or 0)
        comp_tok = int(usage.get("completion_tokens") or 0)
        ans_ms = float(call.get("latency_ms") or 0.0)
        search_ms = float(hit.get("totalMs") or 0.0)
        latencies.append(search_ms)

        raw_results = hit.get("results") or []
        memories = []
        chunks = []
        mem_tok = 0
        chk_tok = 0
        for item in raw_results:
            t_est = approx_tokens(item.get("content", ""))
            related = [
                {
                    "relation": r.get("relation", ""),
                    "direction": r.get("direction", ""),
                    "status": r.get("status", ""),
                    "occurredAt": r.get("occurredAt"),
                    "content": r.get("content", ""),
                }
                for r in (item.get("related") or [])
            ]
            for r in related:
                t_est += approx_tokens(r["content"])
            entry = {
                "content": item.get("content", ""),
                "occurredAt": item.get("occurredAt"),
                "sessionDateISO": (item.get("metadata") or {}).get("sessionDateISO"),
                "similarity": item.get("similarity"),
                "score": item.get("score"),
                "status": (item.get("temporal") or {}).get("status"),
                "related": related,
            }
            if item.get("type") == "chunk":
                chk_tok += t_est
                chunks.append(entry)
            else:
                mem_tok += t_est
                memories.append(entry)

        if prompt_tok > 0:
            # Align estimated memory/chunk split to actual prompt_tokens.
            overhead = max(0, prompt_tok - mem_tok - chk_tok)
            if mem_tok + chk_tok > prompt_tok:
                scale = prompt_tok / max(1, mem_tok + chk_tok)
                mem_tok = round(mem_tok * scale)
                chk_tok = round(chk_tok * scale)
                overhead = max(0, prompt_tok - mem_tok - chk_tok)
        else:
            overhead = 400
            prompt_tok = mem_tok + chk_tok + overhead

        mem_tok_all.append(mem_tok)
        chk_tok_all.append(chk_tok)
        prm_tok_all.append(overhead)
        tot_sent_all.append(prompt_tok)
        mem_cnt_all.append(len(memories))
        chk_cnt_all.append(len(chunks))

        qid = sc["qid"]
        unit_key = sc["unit"]
        if unit_key not in unit_ws and hit.get("workspaceId"):
            unit_ws[unit_key] = str(hit["workspaceId"])
        cat = sc["qtype"]
        raw_score = float(sc["score"])
        aud_score = res_row.get("audited")
        is_excl = qid in excluded_ids
        eff_score = (
            raw_score
            if aud_score is None
            else float(aud_score)
        )
        if is_excl:
            status = "excl"
        elif eff_score >= 0.999:
            status = "pass"
        elif eff_score <= 0.001:
            status = "miss"
        else:
            status = "part"

        q_obj = {
            "idx": i,
            "num": f"{i + 1:04d}",
            "id": qid,
            "unit": unit_key,
            "cat": cat,
            "catLabel": pretty_cat(cat),
            "query": hit.get("query", ""),
            "ref": extract_reference(sc),
            "score": raw_score,
            "audited": None if aud_score is None else float(aud_score),
            "status": status,
            "e1": res_row.get("E1"),
            "c1": res_row.get("config1"),
            "promptTok": prompt_tok,
            "compTok": comp_tok,
            "memTok": mem_tok,
            "chkTok": chk_tok,
            "overheadTok": overhead,
            "searchMs": round(search_ms, 1),
            "ansMs": round(ans_ms, 1),
            "answer": ans.get("text", ""),
            "judge": extract_judge_notes(sc),
            "memories": memories,
            "chunks": chunks,
        }
        questions.append(q_obj)
        by_unit.setdefault(unit_key, []).append(len(questions) - 1)

    units_out = []
    for u in inputs:
        uk = u["key"]
        q_idxs = by_unit.get(uk, [])
        vals = [
            (questions[j]["audited"] if questions[j]["audited"] is not None else questions[j]["score"])
            for j in q_idxs
            if questions[j]["status"] != "excl"
        ]
        info = unit_info[uk]
        stored = ws_counts.get(unit_ws.get(uk, ""), {})
        units_out.append(
            {
                "key": uk,
                "sessions": info["sessions"],
                "docs": info["docs"],
                "tokens": info["tokens"],
                "memoriesTotal": stored.get("memoriesTotal"),
                "memoriesActive": stored.get("memoriesActive"),
                "chunksTotal": stored.get("chunksTotal"),
                "n": len(q_idxs),
                "score": statistics.mean(vals) if vals else 0.0,
                "qIdxs": q_idxs,
                "passed": sum(questions[j]["status"] == "pass" for j in q_idxs),
                "missed": sum(questions[j]["status"] == "miss" for j in q_idxs),
                "partial": sum(questions[j]["status"] == "part" for j in q_idxs),
                "excluded": sum(questions[j]["status"] == "excl" for j in q_idxs),
            }
        )

    baseline_bars, _ = load_baselines(ds_key, full26, cross26)
    avg_conv_tok = statistics.mean(u["tokens"] for u in units_out) if units_out else 0.0
    avg_sessions = statistics.mean(u["sessions"] for u in units_out) if units_out else 0.0
    headline = float(summary.get("audited") if summary.get("audited") is not None else summary["score"])
    categories = []
    for cat, row in summary.get("categories", {}).items():
        raw_v = next(
            (row[k] for k in ("v6_audited", "v6", "v5_audited", "v5", "v4_audited", "v4", "score") if row.get(k) is not None),
            0.0,
        )
        v_score = float(raw_v)
        cat_qs = [q for q in questions if q["cat"] == cat]
        if row.get("total") is not None:
            cat_total = int(row["total"])
            cat_scored = int(row["n"])
        elif cat_qs:
            cat_total = len(cat_qs)
            cat_scored = sum(q["status"] != "excl" for q in cat_qs)
        else:
            cat_total = int(row["n"])
            cat_scored = int(row["n"])
        categories.append(
            {
                "key": cat,
                "label": pretty_cat(cat),
                "n": cat_scored,
                "total": cat_total,
                "v4": v_score,
                "c1": float(row.get("config1", 0)),
                "e1": float(row.get("E1", 0)),
            }
        )

    scored_total = sum(q["status"] != "excl" for q in questions)
    all_total = sum(c["total"] for c in categories) or len(questions)
    excl_total = max(0, all_total - scored_total)
    return {
        "key": ds_key,
        "label": "LoCoMo" if ds_key == "locomo" else "BEAM 100K",
        "primaryLabel": title,
        "subtitle": (
            f"{scored_total:,} questions in categories 1 to 4, over {len(units_out)} long conversations."
            if ds_key == "locomo"
            else f"{scored_total:,} out of {all_total:,} questions across 10 abilities, over {len(units_out)} long conversations (excludes {excl_total} upstream-flagged faulty rubrics)."
        ),
        "readerModel": reader_model,
        "judgeModel": judge_model,
        "ctxWindow": ctx_window,
        "headline": headline,
        "rawScore": float(summary["score"]),
        "audited": summary.get("audited") is not None,
        "nQuestions": len(questions),
        "nUnits": len(units_out),
        "avgConvTokens": round(avg_conv_tok),
        "avgSessions": round(avg_sessions, 1),
        "avgSentTokens": round(statistics.mean(tot_sent_all)) if tot_sent_all else 0,
        "avgMemTokens": round(statistics.mean(mem_tok_all)) if mem_tok_all else 0,
        "avgChkTokens": round(statistics.mean(chk_tok_all)) if chk_tok_all else 0,
        "avgOverheadTokens": round(statistics.mean(prm_tok_all)) if prm_tok_all else 0,
        "avgMemCount": round(statistics.mean(mem_cnt_all), 1) if mem_cnt_all else 0,
        "avgChkCount": round(statistics.mean(chk_cnt_all), 1) if chk_cnt_all else 0,
        "medianSearchMs": round(percentile(latencies, 0.5)),
        "p95SearchMs": round(percentile(latencies, 0.95)),
        "meter": {
            "sourceTokens": int(meter.get("source_tokens", 0)),
            "ingestionUsd": float(meter.get("ingestion_usd", 0)),
            "usdPerMillion": float(meter.get("usd_per_million", 0)),
            "lunaHaikuPer1M": float(meter.get("luna_haiku_est_per_1m", 0)),
            "claims": int(meter.get("claims", 0)),
            "proposed": int(meter.get("proposed_claims", 0)),
            "updates": int(meter.get("updates", 0)),
            "contradicts": int(meter.get("contradicts", 0)),
        },
        "overallBars": [
            {
                "label": title,
                "score": headline,
                "ctx": round(statistics.mean(tot_sent_all)) if tot_sent_all else None,
                "primary": True,
                "note": f"gemini-3.1-flash-lite consol, {reader_model} reader",
            },
            *baseline_bars,
        ],
        "categories": categories,
        "counts": {
            "pass": sum(q["status"] == "pass" for q in questions),
            "miss": sum(q["status"] == "miss" for q in questions),
            "part": sum(q["status"] == "part" for q in questions),
            "excl": sum(q["status"] == "excl" for q in questions),
        },
        "units": units_out,
        "questions": questions,
    }


HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
  :root {
    --bg: #ffffff;
    --surface: #f4f5f7;
    --surface-2: #eef0f4;
    --border: #e5e7eb;
    --border-strong: #d1d5db;
    --ink: #111827;
    --muted: #6b7280;
    --subtle: #9ca3af;
    --blue: #0b57d0;
    --blue-mid: #5a91ec;
    --slate: #dfe5ef;
    --pass: #0f7b3e;
    --pass-bg: #eef7f1;
    --miss: #b42318;
    --miss-bg: #fef3f2;
    --part: #9a5b00;
    --part-bg: #fff7e6;
    --serif: "Newsreader", "Source Serif 4", "Iowan Old Style", Georgia, Cambria, serif;
    --sans: "Inter", ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: var(--bg); color: var(--ink); font-family: var(--sans); -webkit-font-smoothing: antialiased; }
  button, input, select { font: inherit; color: inherit; }
  a { color: var(--blue); text-decoration: none; }
  a:hover { text-decoration: underline; }

  .topbar {
    position: sticky; top: 0; z-index: 20;
    background: rgba(255,255,255,.94); backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--border);
  }
  .topbar-inner {
    max-width: 1120px; margin: 0 auto; padding: 12px 24px;
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
  }
  .brand { font-size: 13px; color: var(--muted); font-weight: 500; white-space: nowrap; }
  .brand strong { color: var(--ink); font-weight: 600; }
  .tabs { display: flex; background: var(--surface); border: 1px solid var(--border); padding: 3px; border-radius: 6px; gap: 2px; }
  .tab {
    border: 0; background: transparent; padding: 6px 14px; font-size: 13px; font-weight: 500;
    color: var(--muted); border-radius: 4px; cursor: pointer;
  }
  .tab.active { background: #fff; color: var(--ink); box-shadow: 0 1px 2px rgba(0,0,0,.06); font-weight: 600; }

  main { max-width: 1120px; margin: 0 auto; padding: 48px 24px 96px; }
  h1, h2, .serif { font-family: var(--serif); font-weight: 400; letter-spacing: -0.02em; }
  .hero h1 { font-size: clamp(32px, 4.2vw, 48px); line-height: 1.08; margin: 0; }
  .hero .sub-h1 { color: var(--muted); display: block; margin-top: 2px; }
  .hero-note { margin: 14px 0 0; font-size: 14px; color: var(--muted); max-width: 720px; line-height: 1.5; }
  .kpis {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 28px; margin-top: 38px; padding-bottom: 36px; border-bottom: 1px solid var(--border);
  }
  .kpi-label { font-size: 12px; font-weight: 600; color: var(--ink); margin-bottom: 8px; }
  .kpi-val { font-family: var(--serif); font-size: 46px; line-height: 1; font-variant-numeric: tabular-nums; }
  .kpi-val small { font-family: var(--sans); font-size: 20px; color: var(--ink); margin-left: 2px; font-weight: 400; }
  .kpi-sub { font-size: 12px; color: var(--muted); margin-top: 8px; line-height: 1.45; }

  section { margin-top: 64px; }
  .sec-title { font-size: 36px; line-height: 1.15; margin: 0; }
  .sec-title span { color: var(--muted); }
  .sec-sub { font-size: 14px; color: var(--muted); margin: 8px 0 22px; }

  /* Scale card */
  .scale-card {
    background: var(--surface); border-radius: 6px; padding: 28px 32px;
    display: grid; grid-template-columns: minmax(0, 1.55fr) minmax(240px, 1fr); gap: 32px; align-items: center;
  }
  .scale-card.compact { padding: 20px; grid-template-columns: 1fr; gap: 18px; }
  .scale-svg { width: 100%; height: auto; display: block; }
  .legend { display: flex; flex-direction: column; gap: 10px; font-size: 13px; }
  .leg-row { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
  .leg-row.sub { padding-left: 18px; font-size: 12.5px; color: var(--muted); }
  .leg-left { display: flex; align-items: center; gap: 8px; }
  .leg-meta { color: var(--muted); font-size: 12px; margin-left: 4px; }
  .leg-val { font-family: var(--mono); font-variant-numeric: tabular-nums; font-size: 12.5px; }
  .leg-row:not(.sub) .leg-val { font-weight: 600; color: var(--ink); }
  .swatch { width: 9px; height: 9px; display: inline-block; flex: 0 0 9px; border-radius: 1px; }
  .sw-outline { border: 1.2px solid #9ca3af; background: #fff; }
  .sw-conv { border: 1.2px solid #cbd5e1; background: #eef2ff; }
  .sw-sent { background: var(--blue); }
  .sw-mem { background: var(--blue); width: 7px; height: 7px; flex-basis: 7px; }
  .sw-chk { background: var(--blue-mid); width: 7px; height: 7px; flex-basis: 7px; }
  .sw-prm { background: #b7bcc7; width: 7px; height: 7px; flex-basis: 7px; }

  /* Accordion table */
  .table-shell { border: 1px solid var(--border); border-radius: 6px; overflow: hidden; background: #fff; }
  .toolbar {
    padding: 12px 16px; border-bottom: 1px solid var(--border);
    display: flex; flex-wrap: wrap; align-items: center; gap: 10px; justify-content: space-between;
  }
  .toolbar-left { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
  select.ctrl {
    border: 1px solid var(--border-strong); background: #fff; border-radius: 5px;
    padding: 6px 10px; font-size: 13px; cursor: pointer;
  }
  .seg { display: inline-flex; border: 1px solid var(--border); border-radius: 5px; background: var(--surface); padding: 2px; gap: 2px; }
  .seg button {
    border: 0; background: transparent; padding: 5px 10px; font-size: 12.5px; color: var(--muted);
    border-radius: 3px; cursor: pointer; font-variant-numeric: tabular-nums;
  }
  .seg button.active { background: #fff; color: var(--ink); font-weight: 600; box-shadow: 0 1px 2px rgba(0,0,0,.05); }
  .search-wrap { position: relative; min-width: 220px; }
  .search-wrap input {
    width: 100%; border: 1px solid var(--border-strong); border-radius: 5px;
    padding: 6px 28px 6px 10px; font-size: 13px; outline: none;
  }
  .search-wrap input:focus { border-color: var(--blue); }
  .search-hint {
    position: absolute; right: 8px; top: 50%; transform: translateY(-50%);
    font-family: var(--mono); font-size: 11px; color: var(--subtle);
    border: 1px solid var(--border); padding: 0 4px; border-radius: 3px;
  }

  .grid-head, .conv-row {
    display: grid; grid-template-columns: minmax(0, 1fr) 78px 78px 88px 76px 34px;
    align-items: center; gap: 10px; padding: 10px 18px;
  }
  .grid-head {
    font-family: var(--mono); font-size: 10.5px; letter-spacing: 0.05em; text-transform: uppercase;
    color: var(--subtle); border-bottom: 1px solid var(--border);
  }
  .grid-head div:nth-child(n+2), .conv-row .num-col { text-align: right; font-variant-numeric: tabular-nums; }
  .conv-group { border-bottom: 1px solid var(--border); }
  .conv-group:last-child { border-bottom: 0; }
  .conv-row {
    width: 100%; border: 0; background: #fff; text-align: left; cursor: pointer;
    padding-top: 14px; padding-bottom: 14px; font-size: 14px;
  }
  .conv-row:hover { background: #fafbfc; }
  .conv-row.open { background: #f8fafc; border-bottom: 1px solid var(--border); }
  .conv-name strong { font-weight: 600; color: var(--ink); }
  .conv-name span { color: var(--muted); font-size: 13px; margin-left: 8px; }
  .num-col { font-family: var(--mono); font-size: 13px; color: var(--muted); }
  .score-col { font-family: var(--mono); font-size: 13px; font-weight: 600; color: var(--ink); text-align: right; font-variant-numeric: tabular-nums; }
  .toggle-ico { font-family: var(--mono); font-size: 16px; color: var(--subtle); text-align: center; line-height: 1; }

  .q-list { background: #fff; }
  .q-row {
    width: 100%; border: 0; border-bottom: 1px solid #f1f5f9; background: #fff;
    display: grid; grid-template-columns: 48px minmax(0, 1fr) 150px 64px 72px;
    align-items: center; gap: 12px; padding: 10px 18px 10px 22px; text-align: left; cursor: pointer; font-size: 13.5px;
  }
  .q-row:last-child { border-bottom: 0; }
  .q-row:hover { background: #f4f7fd; }
  .q-num { font-family: var(--mono); font-size: 11.5px; color: var(--subtle); }
  .q-text { color: var(--ink); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .q-cat { font-size: 12px; color: var(--muted); text-align: right; }
  .q-tok { font-family: var(--mono); font-size: 12px; color: var(--muted); text-align: right; font-variant-numeric: tabular-nums; }
  .badge {
    font-family: var(--mono); font-size: 11px; font-weight: 600; padding: 2px 6px;
    border-radius: 3px; text-align: center; display: inline-block; white-space: nowrap;
  }
  .b-pass { color: var(--pass); background: var(--pass-bg); }
  .b-miss { color: var(--miss); background: var(--miss-bg); }
  .b-part { color: var(--part); background: var(--part-bg); }
  .b-excl { color: var(--muted); background: var(--surface-2); }
  .table-foot { padding: 10px 18px; border-top: 1px solid var(--border); font-family: var(--mono); font-size: 11px; color: var(--subtle); letter-spacing: 0.04em; text-transform: uppercase; }

  /* Bar charts */
  .chart-block { border-top: 1px solid var(--border); padding: 18px 0; display: grid; grid-template-columns: 180px minmax(0, 1fr); gap: 20px; align-items: start; }
  .chart-label { font-size: 13.5px; font-weight: 600; color: var(--ink); }
  .chart-label small { display: block; font-size: 12px; font-weight: 400; color: var(--muted); margin-top: 2px; }
  .bars { display: flex; flex-direction: column; gap: 6px; max-width: 560px; }
  .bar-row { display: grid; grid-template-columns: 150px minmax(0, 1fr) 54px; align-items: center; gap: 10px; font-size: 12.5px; }
  .bar-name { text-align: right; color: var(--muted); }
  .bar-name.primary { color: var(--ink); font-weight: 600; }
  .bar-track { height: 15px; background: transparent; border-radius: 2px; overflow: hidden; }
  .bar-fill { height: 100%; background: var(--slate); border-radius: 2px; }
  .bar-fill.primary { background: var(--blue); }
  .bar-pct { font-family: var(--mono); font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .bar-pct.primary { color: var(--ink); font-weight: 600; }

  /* Scatter */
  .scatter-card { background: var(--surface); border-radius: 6px; padding: 22px 24px; }
  .scatter-top { display: flex; justify-content: flex-end; margin-bottom: 8px; font-size: 12.5px; color: var(--muted); }
  .scatter-top label { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
  .scatter-note { margin-top: 10px; font-size: 12px; color: var(--muted); }

  /* Slide-over drawer */
  .backdrop {
    position: fixed; inset: 0; background: rgba(15, 23, 42, 0.34); z-index: 40;
    display: none; justify-content: flex-end;
  }
  .backdrop.open { display: flex; }
  .drawer {
    width: min(680px, 96vw); height: 100vh; background: #fff;
    box-shadow: -8px 0 30px rgba(15, 23, 42, 0.16);
    display: flex; flex-direction: column; overflow: hidden;
  }
  .drawer-head { padding: 22px 28px 0; border-bottom: 1px solid var(--border); flex: 0 0 auto; }
  .drawer-eyebrow-row { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
  .drawer-eyebrow { font-family: var(--mono); font-size: 11px; color: var(--muted); letter-spacing: 0.05em; text-transform: uppercase; }
  .drawer-actions { display: flex; gap: 6px; align-items: center; }
  .icon-btn {
    border: 1px solid var(--border); background: #fff; border-radius: 4px; padding: 3px 9px;
    font-family: var(--mono); font-size: 12px; cursor: pointer; color: var(--muted);
  }
  .icon-btn:hover { background: var(--surface); color: var(--ink); }
  .drawer-q { font-family: var(--serif); font-size: 26px; line-height: 1.22; margin: 12px 0 14px; font-weight: 400; }
  .ref-label { font-family: var(--mono); font-size: 10.5px; color: var(--subtle); letter-spacing: 0.06em; text-transform: uppercase; }
  .ref-val { font-size: 14px; color: var(--ink); margin: 4px 0 14px; line-height: 1.45; }
  .verdict-strip { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 16px; font-size: 12.5px; color: var(--muted); }
  .drawer-tabs { display: flex; gap: 4px; margin-bottom: -1px; }
  .dtab {
    border: 1px solid transparent; border-bottom: 0; background: transparent;
    padding: 8px 14px; font-size: 13px; color: var(--muted); cursor: pointer; border-radius: 5px 5px 0 0;
  }
  .dtab.active { background: #fff; border-color: var(--border); color: var(--ink); font-weight: 600; }
  .drawer-body { padding: 22px 28px 40px; overflow-y: auto; flex: 1 1 auto; }

  .dkpis { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-bottom: 22px; }
  .dkpi-val { font-family: var(--serif); font-size: 32px; line-height: 1.05; font-variant-numeric: tabular-nums; }
  .dkpi-sub { font-size: 12px; color: var(--muted); margin-top: 5px; }

  .ret-summary { font-size: 13px; color: var(--muted); margin: 0 0 18px; line-height: 1.5; }
  .ret-heading { font-size: 13px; font-weight: 600; margin: 20px 0 10px; color: var(--ink); }
  .ret-heading span { font-weight: 400; color: var(--muted); font-family: var(--mono); font-size: 12px; margin-left: 8px; }
  .ret-item {
    display: grid; grid-template-columns: 36px minmax(0, 1fr) 150px; gap: 14px;
    padding: 14px 0; border-top: 1px solid var(--border); font-size: 13.5px; line-height: 1.48;
  }
  .ret-id { font-family: var(--mono); font-size: 11.5px; color: var(--blue); font-weight: 600; padding-top: 2px; }
  .ret-id.chunk { color: var(--muted); }
  .ret-rel {
    margin-top: 8px; padding-left: 10px; border-left: 2px solid var(--border-strong);
    font-size: 12.5px; color: var(--muted);
  }
  .ret-rel strong { font-family: var(--mono); font-size: 10.5px; letter-spacing: 0.04em; color: var(--ink); margin-right: 6px; }
  .ret-meta { text-align: right; font-family: var(--mono); font-size: 11px; color: var(--muted); line-height: 1.55; word-break: break-word; }

  .ans-meta { font-size: 12px; color: var(--muted); margin-bottom: 10px; }
  .ans-body { white-space: pre-wrap; font-size: 14px; line-height: 1.62; color: var(--ink); padding: 16px 18px; background: var(--surface); border-radius: 6px; }
  .judge-box { margin-top: 20px; border-top: 1px solid var(--border); padding-top: 16px; }
  .judge-title { font-family: var(--mono); font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); margin-bottom: 8px; }
  .nugget-row { display: grid; grid-template-columns: 48px minmax(0, 1fr); gap: 10px; padding: 10px 0; border-top: 1px solid #f1f5f9; font-size: 13px; }
  .nugget-reason { color: var(--muted); font-size: 12px; margin-top: 4px; }

  @media (max-width: 780px) {
    .scale-card { grid-template-columns: 1fr; }
    .grid-head, .conv-row { grid-template-columns: minmax(0, 1fr) 54px 66px 28px; }
    .grid-head div:nth-child(2), .grid-head div:nth-child(3),
    .conv-row .hide-sm { display: none; }
    .q-row { grid-template-columns: 38px minmax(0, 1fr) 64px; }
    .q-cat, .q-tok { display: none; }
    .chart-block { grid-template-columns: 1fr; gap: 10px; }
    .bar-row { grid-template-columns: 120px minmax(0, 1fr) 48px; }
    .ret-item { grid-template-columns: 30px minmax(0, 1fr); }
    .ret-meta { grid-column: 2; text-align: left; }
  }
</style>
</head>
<body>
<div class="topbar">
  <div class="topbar-inner">
    <div class="brand">← <strong>Whimsync Evals</strong> · __TITLE__</div>
    <div class="tabs" id="dsTabs"></div>
  </div>
</div>

<main id="app"></main>

<div class="backdrop" id="backdrop" aria-hidden="true">
  <aside class="drawer" role="dialog" aria-modal="true" id="drawer">
    <div class="drawer-head" id="drawerHead"></div>
    <div class="drawer-body" id="drawerBody"></div>
  </aside>
</div>

<script>window.VIEWER_DATASETS = {};</script>
__DATA_SCRIPTS__
<script>
(() => {
  const keys = Object.keys(window.VIEWER_DATASETS);
  const params = new URLSearchParams(location.search);
  let activeKey = keys.includes(params.get("ds")) ? params.get("ds") : keys[0];
  let filterCat = "all";
  let filterStatus = "any";
  let searchText = "";
  let showBaselines = true;
  const openUnits = new Set();
  let selectedQIdx = null;
  let drawerTab = "summary";

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtTok = (n) => (n >= 1000 ? (n / 1000).toFixed(n >= 100000 ? 0 : 1) + "K" : String(Math.round(n)));
  const fmtPct = (v) => (v * 100).toFixed(1) + "%";
  const fmtDate = (iso) => {
    if (!iso) return "";
    const d = String(iso).slice(0, 10);
    return d;
  };
  const statusLabel = (s) => ({ pass: "[pass]", miss: "[miss]", part: "[part]", excl: "[excl]" }[s] || s);
  const statusClass = (s) => ({ pass: "b-pass", miss: "b-miss", part: "b-part", excl: "b-excl" }[s] || "b-excl");

  function scaleDiagramSvg(ctxWin, convTok, memTok, chkTok, ovTok, compact = false) {
    const sent = Math.max(1, memTok + chkTok + ovTok);
    const barW = 500;
    const x0 = 16;
    const topY = 26;
    const topH = 42;
    const convFrac = Math.min(1, Math.max(0.05, convTok / Math.max(1, ctxWin)));
    const sentFrac = Math.min(convFrac, Math.max(0.025, sent / Math.max(1, ctxWin)));
    const convW = Math.max(28, barW * convFrac);
    const sentW = Math.max(16, barW * sentFrac);

    const botY = 114;
    const botH = 46;
    const botW = 340;
    const mW = botW * (memTok / sent);
    const cW = botW * (chkTok / sent);
    const oW = Math.max(0, botW - mW - cW);
    const dx = 12, dy = -9;

    const prism = (x, y, w, h, front, top, side, stroke) => {
      if (w <= 0.5) return "";
      const st = stroke ? `stroke="${stroke}" stroke-width="1"` : "";
      return `
        <polygon points="${x},${y} ${x+dx},${y+dy} ${x+w+dx},${y+dy} ${x+w},${y}" fill="${top}" ${st}/>
        <polygon points="${x+w},${y} ${x+w+dx},${y+dy} ${x+w+dx},${y+h+dy} ${x+w},${y+h}" fill="${side}" ${st}/>
        <rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${front}" ${st}/>`;
    };

    const h = compact ? 182 : 186;
    return `<svg class="scale-svg" viewBox="0 0 545 ${h}" xmlns="http://www.w3.org/2000/svg">
      <text x="${x0}" y="14" font-family="ui-monospace, monospace" font-size="9.5" fill="#6b7280" letter-spacing="0.06em">HISTORY</text>
      <text x="${x0 + barW + dx}" y="14" text-anchor="end" font-family="ui-monospace, monospace" font-size="9.5" fill="#6b7280" letter-spacing="0.06em">CONTEXT WINDOW (${fmtTok(ctxWin)})</text>
      ${prism(x0, topY, barW, topH, "#ffffff", "#f9fafb", "#f3f4f6", "#cbd5e1")}
      ${prism(x0, topY, convW, topH, "#eef2ff", "#e0e7ff", "#dbeafe", "#cbd5e1")}
      ${prism(x0, topY, sentW, topH, "#0b57d0", "#2f74e0", "#0842a0", "")}
      <line x1="${x0}" y1="${topY + topH}" x2="${x0}" y2="${botY}" stroke="#2f74e0" stroke-width="1" stroke-dasharray="3,3" opacity=".6"/>
      <line x1="${x0 + sentW}" y1="${topY + topH}" x2="${x0 + botW}" y2="${botY}" stroke="#2f74e0" stroke-width="1" stroke-dasharray="3,3" opacity=".6"/>
      ${prism(x0, botY, mW, botH, "#0b57d0", "#2f74e0", "#0842a0", "")}
      ${prism(x0 + mW, botY, cW, botH, "#5a91ec", "#7da9f2", "#3b76d8", "")}
      ${prism(x0 + mW + cW, botY, oW, botH, "#b7bcc7", "#cfd3dc", "#9aa1af", "")}
      <text x="${x0}" y="${botY + botH + 18}" font-family="ui-monospace, monospace" font-size="9.5" fill="#6b7280" letter-spacing="0.06em">SENT TO THE MODEL, ENLARGED</text>
    </svg>`;
  }

  function legendHtml(ds, convTok, sessions, memTok, memCnt, chkTok, chkCnt, ovTok) {
    const sent = memTok + chkTok + ovTok;
    return `<div class="legend">
      <div class="leg-row"><span class="leg-left"><span class="swatch sw-outline"></span>Context window <span class="leg-meta">${esc(ds.readerModel)}</span></span><span class="leg-val">${fmtTok(ds.ctxWindow)}</span></div>
      <div class="leg-row"><span class="leg-left"><span class="swatch sw-conv"></span>Conversation <span class="leg-meta">${sessions} sessions</span></span><span class="leg-val">${convTok.toLocaleString()}</span></div>
      <div class="leg-row"><span class="leg-left"><span class="swatch sw-sent"></span>Sent to the model</span><span class="leg-val">${sent.toLocaleString()}</span></div>
      <div class="leg-row sub"><span class="leg-left"><span class="swatch sw-mem"></span>Memories <span class="leg-meta">${memCnt}</span></span><span class="leg-val">${memTok.toLocaleString()}</span></div>
      <div class="leg-row sub"><span class="leg-left"><span class="swatch sw-chk"></span>Chunks <span class="leg-meta">${chkCnt}</span></span><span class="leg-val">${chkTok.toLocaleString()}</span></div>
      <div class="leg-row sub"><span class="leg-left"><span class="swatch sw-prm"></span>Prompt &amp; question</span><span class="leg-val">${ovTok.toLocaleString()}</span></div>
    </div>`;
  }

  function scatterSvg(ds) {
    const W = 900, H = 310, L = 66, R = 28, T = 28, B = 52;
    const minX = 100, maxX = 100000;
    const minY = 0.4, maxY = 1.0;
    const xOf = (t) => L + ((Math.log10(Math.max(minX, Math.min(maxX, t))) - Math.log10(minX)) / (Math.log10(maxX) - Math.log10(minX))) * (W - L - R);
    const yOf = (s) => T + ((maxY - Math.max(minY, Math.min(maxY, s))) / (maxY - minY)) * (H - T - B);

    let out = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block" xmlns="http://www.w3.org/2000/svg">`;
    for (const y of [0.4, 0.6, 0.8, 1.0]) {
      const py = yOf(y);
      out += `<line x1="${L}" y1="${py}" x2="${W-R}" y2="${py}" stroke="#e2e5ea" stroke-width="1"/>`;
      out += `<text x="${L-10}" y="${py+4}" text-anchor="end" font-family="ui-monospace, monospace" font-size="11" fill="#6b7280">${Math.round(y*100)}%</text>`;
    }
    const axY = yOf(0.4);
    out += `<line x1="${L}" y1="${axY}" x2="${W-R}" y2="${axY}" stroke="#4b5563" stroke-width="1"/>`;
    for (const x of [100, 1000, 10000, 100000]) {
      const px = xOf(x);
      out += `<line x1="${px}" y1="${axY}" x2="${px}" y2="${axY+5}" stroke="#4b5563" stroke-width="1"/>`;
      out += `<text x="${px}" y="${axY+20}" text-anchor="middle" font-family="ui-monospace, monospace" font-size="11" fill="#6b7280">${x >= 1000 ? (x/1000) + "K" : x}</text>`;
    }
    out += `<text x="${W-R}" y="${axY+42}" text-anchor="end" font-family="ui-monospace, monospace" font-size="10.5" fill="#6b7280" letter-spacing="0.05em">TOKENS SENT TO THE MODEL PER QUESTION, LOG SCALE →</text>`;

    const pts = [
      { label: "Whimsync full_v4", score: ds.headline, ctx: ds.avgSentTokens, primary: true },
    ];
    if (showBaselines) {
      for (const b of ds.overallBars.slice(1)) {
        if (b.ctx) pts.push({ label: b.label, score: b.score, ctx: b.ctx, primary: false });
      }
      pts.push({ label: "Full conversation (avg)", score: null, ctx: ds.avgConvTokens, refLine: true });
    }
    for (const p of pts) {
      if (p.refLine) {
        const px = xOf(p.ctx);
        out += `<line x1="${px}" y1="${T}" x2="${px}" y2="${axY}" stroke="#9ca3af" stroke-dasharray="4,4" stroke-width="1"/>`;
        out += `<text x="${px-6}" y="${T+10}" text-anchor="end" font-family="ui-monospace, monospace" font-size="10" fill="#6b7280">Full convo ~${fmtTok(p.ctx)}</text>`;
        continue;
      }
      const px = xOf(p.ctx), py = yOf(p.score);
      if (p.primary) {
        out += `<rect x="${px-6}" y="${py-6}" width="12" height="12" fill="#0b57d0"/>`;
        out += `<text x="${px-12}" y="${py-2}" text-anchor="end" font-size="13.5" font-weight="700" fill="#0b57d0">${esc(p.label)}</text>`;
        out += `<text x="${px-12}" y="${py+14}" text-anchor="end" font-family="ui-monospace, monospace" font-size="11" fill="#4b5563">${fmtPct(p.score)} · ${fmtTok(p.ctx)}</text>`;
      } else {
        out += `<rect x="${px-5}" y="${py-5}" width="10" height="10" fill="#fff" stroke="#4b5563" stroke-width="1.4"/>`;
        out += `<text x="${px+10}" y="${py+2}" font-size="12.5" font-weight="600" fill="#374151">${esc(p.label)}</text>`;
        out += `<text x="${px+10}" y="${py+16}" font-family="ui-monospace, monospace" font-size="11" fill="#6b7280">${fmtPct(p.score)} · ${fmtTok(p.ctx)}</text>`;
      }
    }
    out += `</svg>`;
    return out;
  }

  function filteredQuestions(ds) {
    const term = searchText.trim().toLowerCase();
    return ds.questions.filter((q) => {
      if (filterCat !== "all" && q.cat !== filterCat) return false;
      if (filterStatus !== "any" && q.status !== filterStatus) return false;
      if (term) {
        const hay = `${q.query} ${q.unit} ${q.catLabel} ${q.ref} ${q.answer}`.toLowerCase();
        if (!hay.includes(term)) return false;
      }
      return true;
    });
  }

  function renderTabs() {
    document.getElementById("dsTabs").innerHTML = keys.map((k) => {
      const ds = window.VIEWER_DATASETS[k];
      return `<button class="tab ${k === activeKey ? "active" : ""}" data-ds="${esc(k)}">${esc(ds.label)}</button>`;
    }).join("");
    document.querySelectorAll("#dsTabs .tab").forEach((btn) => {
      btn.onclick = () => {
        activeKey = btn.dataset.ds;
        filterCat = "all";
        filterStatus = "any";
        searchText = "";
        openUnits.clear();
        closeDrawer();
        render();
      };
    });
  }

  function render() {
    renderTabs();
    const ds = window.VIEWER_DATASETS[activeKey];
    const ratio = ds.avgConvTokens > 0 ? Math.round((ds.avgSentTokens / ds.avgConvTokens) * 100) : 0;
    const filtered = filteredQuestions(ds);
    const byUnit = new Map();
    for (const q of filtered) {
      if (!byUnit.has(q.unit)) byUnit.set(q.unit, []);
      byUnit.get(q.unit).push(q);
    }
    const isFiltered = filterCat !== "all" || filterStatus !== "any" || searchText.trim() !== "";

    const statusBtns = [
      ["any", "Any"],
      ["pass", `Passed ${ds.counts.pass.toLocaleString()}`],
      ["miss", `Missed ${ds.counts.miss.toLocaleString()}`],
      ...(ds.counts.part ? [["part", `Partial ${ds.counts.part}`]] : []),
      ...(ds.counts.excl ? [["excl", `Excluded ${ds.counts.excl}`]] : []),
    ];

    const convHtml = ds.units.map((u) => {
      const qs = byUnit.get(u.key) || [];
      if (isFiltered && !qs.length) return "";
      const isOpen = isFiltered ? true : openUnits.has(u.key);
      const qRows = isOpen
        ? `<div class="q-list">${qs.map((q) => `
            <button class="q-row" data-q="${q.idx}">
              <span class="q-num">${q.num}</span>
              <span class="q-text">${esc(q.query)}</span>
              <span class="q-cat">${esc(q.catLabel)}</span>
              <span class="q-tok">${fmtTok(q.promptTok)}</span>
              <span class="badge ${statusClass(q.status)}">${statusLabel(q.status)}</span>
            </button>`).join("")}</div>`
        : "";
      return `<div class="conv-group">
        <button class="conv-row ${isOpen ? "open" : ""}" data-unit="${esc(u.key)}">
          <div class="conv-name"><strong>${esc(u.key)}</strong><span>${u.sessions} sessions · ${u.passed}/${u.n - u.excluded} pass</span></div>
          <div class="num-col hide-sm">${u.sessions}</div>
          <div class="num-col hide-sm">${fmtTok(u.tokens)}</div>
          <div class="num-col">${qs.length}</div>
          <div class="score-col">${fmtPct(u.score)}</div>
          <div class="toggle-ico">${isOpen ? "×" : "+"}</div>
        </button>
        ${qRows}
      </div>`;
    }).join("") || `<div style="padding:28px;text-align:center;color:#6b7280;font-size:14px">No matching questions.</div>`;

    const overallBarsHtml = ds.overallBars.map((b) => `
      <div class="bar-row">
        <div class="bar-name ${b.primary ? "primary" : ""}">${esc(b.label)}</div>
        <div class="bar-track"><div class="bar-fill ${b.primary ? "primary" : ""}" style="width:${(b.score * 100).toFixed(1)}%"></div></div>
        <div class="bar-pct ${b.primary ? "primary" : ""}">${fmtPct(b.score)}</div>
      </div>`).join("");

    const catBlocksHtml = ds.categories.map((c) => `
      <div class="chart-block">
        <div class="chart-label">${esc(c.label)}<small>${c.n} out of ${c.total ?? c.n}</small></div>
        <div class="bars">
          <div class="bar-row"><div class="bar-name primary">${esc(ds.primaryLabel || "Whimsync")}</div><div class="bar-track"><div class="bar-fill primary" style="width:${(c.v4*100).toFixed(1)}%"></div></div><div class="bar-pct primary">${fmtPct(c.v4)}</div></div>
          <div class="bar-row"><div class="bar-name">Config 1 (Helium)</div><div class="bar-track"><div class="bar-fill" style="width:${(c.c1*100).toFixed(1)}%"></div></div><div class="bar-pct">${fmtPct(c.c1)}</div></div>
          <div class="bar-row"><div class="bar-name">E1 (old Flash Lite)</div><div class="bar-track"><div class="bar-fill" style="width:${(c.e1*100).toFixed(1)}%"></div></div><div class="bar-pct">${fmtPct(c.e1)}</div></div>
        </div>
      </div>`).join("");

    const meterNote = ds.meter.sourceTokens
      ? `Ingestion: $${ds.meter.usdPerMillion.toFixed(2)} / 1M src tok ($${ds.meter.ingestionUsd.toFixed(2)} total; est. $${ds.meter.lunaHaikuPer1M.toFixed(2)}/1M on Luna/Haiku) · ${ds.meter.claims.toLocaleString()}/${ds.meter.proposed.toLocaleString()} claims accepted`
      : "";

    document.getElementById("app").innerHTML = `
      <div class="hero">
        <h1>Whimsync on ${esc(ds.label)}.<span class="sub-h1">${fmtTok(ds.avgConvTokens)} tokens of history, ${fmtTok(ds.avgSentTokens)} sent to the model.</span></h1>
        <p class="hero-note">${esc(ds.subtitle)} Reader: <strong>${esc(ds.readerModel)}</strong> · Judge: <strong>${esc(ds.judgeModel)}</strong>.${meterNote ? "<br>" + esc(meterNote) : ""}</p>
        <div class="kpis">
          <div>
            <div class="kpi-label">${ds.audited ? "Audited score" : "Score"}</div>
            <div class="kpi-val">${(ds.headline * 100).toFixed(1)}<small>%</small></div>
            ${ds.audited ? `<div class="kpi-sub">Original (all 400): ${(ds.rawScore * 100).toFixed(2)}%</div>` : `<div class="kpi-sub">${ds.counts.pass.toLocaleString()} / ${ds.nQuestions.toLocaleString()} exact passes</div>`}
          </div>
          <div>
            <div class="kpi-label">Tokens sent to the model</div>
            <div class="kpi-val">${fmtTok(ds.avgSentTokens)}</div>
            <div class="kpi-sub">${ratio}% of an avg ${fmtTok(ds.avgConvTokens)}-token conversation</div>
          </div>
          <div>
            <div class="kpi-label">Median search latency</div>
            <div class="kpi-val">${ds.medianSearchMs}<small>ms</small></div>
            <div class="kpi-sub">P95 ${ds.p95SearchMs} ms (local pgvector + BM25)</div>
          </div>
        </div>
      </div>

      <section>
        <h2 class="sec-title">The average question, <span>to scale.</span></h2>
        <p class="sec-sub">Per question: ${ratio}% of a ${fmtTok(ds.avgConvTokens)}-token conversation is sent to the model.</p>
        <div class="scale-card">
          ${scaleDiagramSvg(ds.ctxWindow, ds.avgConvTokens, ds.avgMemTokens, ds.avgChkTokens, ds.avgOverheadTokens)}
          ${legendHtml(ds, ds.avgConvTokens, ds.avgSessions, ds.avgMemTokens, ds.avgMemCount, ds.avgChkTokens, ds.avgChkCount, ds.avgOverheadTokens)}
        </div>
      </section>

      <section>
        <h2 class="sec-title">${ds.nUnits} conversations, <span>${ds.nQuestions.toLocaleString()} questions.</span></h2>
        <p class="sec-sub">Click a conversation to expand its questions. Click any question to inspect Summary, Retrieved memories/chunks, and Answer.</p>
        <div class="table-shell">
          <div class="toolbar">
            <div class="toolbar-left">
              <select class="ctrl" id="catSel">
                <option value="all">All question types</option>
                ${ds.categories.map((c) => `<option value="${esc(c.key)}" ${filterCat === c.key ? "selected" : ""}>${esc(c.label)} (${c.n})</option>`).join("")}
              </select>
              <div class="seg" id="statusSeg">
                ${statusBtns.map(([k, lbl]) => `<button data-st="${k}" class="${filterStatus === k ? "active" : ""}">${lbl}</button>`).join("")}
              </div>
            </div>
            <div class="search-wrap">
              <input id="searchBox" placeholder="Search questions…" value="${esc(searchText)}">
              <span class="search-hint">/</span>
            </div>
          </div>
          <div class="grid-head">
            <div>Conversation</div><div>Sessions</div><div>Tokens</div><div>Questions</div><div>Score</div><div></div>
          </div>
          <div>${convHtml}</div>
          <div class="table-foot">${filtered.length.toLocaleString()} of ${ds.nQuestions.toLocaleString()} questions shown</div>
        </div>
      </section>

      <section>
        <h2 class="sec-title">Scores, <span>overall and by question type.</span></h2>
        <p class="sec-sub">Frozen reader (<code>${esc(ds.readerModel)}</code>) and judge (<code>${esc(ds.judgeModel)}</code>) across all three runs.</p>
        <div class="chart-block">
          <div class="chart-label">Overall<small>${ds.nQuestions.toLocaleString()} questions</small></div>
          <div class="bars">${overallBarsHtml}</div>
        </div>
        ${catBlocksHtml}
      </section>

      <section>
        <h2 class="sec-title">Higher accuracy, <span>from a fraction of the context.</span></h2>
        <p class="sec-sub">Average tokens sent per question (log scale) vs headline score.</p>
        <div class="scatter-card">
          <div class="scatter-top"><label><input type="checkbox" id="toggleBase" ${showBaselines ? "checked" : ""}> Show reference baselines</label></div>
          ${scatterSvg(ds)}
          <div class="scatter-note">E1 shares the same reader and judge as full_v4; Config 1 uses gemini-helium consolidation.</div>
        </div>
      </section>
    `;

    document.getElementById("catSel").onchange = (e) => { filterCat = e.target.value; render(); };
    document.querySelectorAll("#statusSeg button").forEach((b) => {
      b.onclick = () => { filterStatus = b.dataset.st; render(); };
    });
    const sb = document.getElementById("searchBox");
    sb.oninput = (e) => {
      searchText = e.target.value;
      const pos = sb.selectionStart;
      render();
      const next = document.getElementById("searchBox");
      next.focus();
      next.setSelectionRange(pos, pos);
    };
    document.getElementById("toggleBase").onchange = (e) => { showBaselines = e.target.checked; render(); };
    document.querySelectorAll(".conv-row").forEach((row) => {
      row.onclick = () => {
        const uk = row.dataset.unit;
        if (openUnits.has(uk)) openUnits.delete(uk);
        else openUnits.add(uk);
        render();
      };
    });
    document.querySelectorAll(".q-row").forEach((row) => {
      row.onclick = () => openDrawer(Number(row.dataset.q));
    });
  }

  function openDrawer(qIdx) {
    selectedQIdx = qIdx;
    drawerTab = "summary";
    const bd = document.getElementById("backdrop");
    bd.classList.add("open");
    bd.setAttribute("aria-hidden", "false");
    renderDrawer();
  }

  function closeDrawer() {
    selectedQIdx = null;
    const bd = document.getElementById("backdrop");
    bd.classList.remove("open");
    bd.setAttribute("aria-hidden", "true");
  }

  function renderDrawer() {
    if (selectedQIdx === null) return;
    const ds = window.VIEWER_DATASETS[activeKey];
    const q = ds.questions.find((x) => x.idx === selectedQIdx);
    if (!q) return;
    const unit = ds.units.find((u) => u.key === q.unit) || { tokens: 0, sessions: 0 };
    const ratio = unit.tokens > 0 ? Math.round((q.promptTok / unit.tokens) * 100) : 0;
    const scorePct = ((q.audited !== null ? q.audited : q.score) * 100).toFixed(1) + "%";

    document.getElementById("drawerHead").innerHTML = `
      <div class="drawer-eyebrow-row">
        <div class="drawer-eyebrow">${esc(q.catLabel)} · ${esc(q.unit)} · #${q.num}</div>
        <div class="drawer-actions">
          <button class="icon-btn" id="prevQ" title="Previous question (←)">←</button>
          <button class="icon-btn" id="nextQ" title="Next question (→)">→</button>
          <button class="icon-btn" id="closeDrawer" title="Close (Esc)">×</button>
        </div>
      </div>
      <h3 class="drawer-q">${esc(q.query)}</h3>
      ${q.ref ? `<div class="ref-label">Reference answer</div><div class="ref-val">${esc(q.ref)}</div>` : ""}
      <div class="verdict-strip">
        <span class="badge ${statusClass(q.status)}">${statusLabel(q.status)} ${scorePct}</span>
        <span>${esc(ds.readerModel)}</span>
        ${q.e1 !== null && q.e1 !== undefined ? `<span>· E1 ${(q.e1*100).toFixed(0)}%</span>` : ""}
        ${q.c1 !== null && q.c1 !== undefined ? `<span>· C1 ${(q.c1*100).toFixed(0)}%</span>` : ""}
      </div>
      <div class="drawer-tabs">
        <button class="dtab ${drawerTab === "summary" ? "active" : ""}" data-dtab="summary">Summary</button>
        <button class="dtab ${drawerTab === "retrieved" ? "active" : ""}" data-dtab="retrieved">Retrieved ${q.memories.length + q.chunks.length}</button>
        <button class="dtab ${drawerTab === "answers" ? "active" : ""}" data-dtab="answers">Answers</button>
      </div>
    `;

    let body = "";
    if (drawerTab === "summary") {
      body = `
        <div class="dkpis">
          <div><div class="kpi-label">Sent to the model</div><div class="dkpi-val">${ratio}%</div><div class="dkpi-sub">${q.promptTok.toLocaleString()} of ${unit.tokens.toLocaleString()} tok</div></div>
          <div><div class="kpi-label">Search</div><div class="dkpi-val">${Math.round(q.searchMs)} ms</div><div class="dkpi-sub">Hybrid vector + BM25</div></div>
          <div><div class="kpi-label">Answer</div><div class="dkpi-val">${(q.ansMs / 1000).toFixed(1)} s</div><div class="dkpi-sub">${q.compTok.toLocaleString()} tokens out</div></div>
        </div>
        <div class="scale-card compact">
          ${scaleDiagramSvg(ds.ctxWindow, unit.tokens, q.memTok, q.chkTok, q.overheadTok, true)}
          ${legendHtml(ds, unit.tokens, unit.sessions, q.memTok, q.memories.length, q.chkTok, q.chunks.length, q.overheadTok)}
        </div>
      `;
    } else if (drawerTab === "retrieved") {
      const memItems = q.memories.map((m, idx) => `
        <div class="ret-item">
          <div class="ret-id">M${idx + 1}</div>
          <div>
            <div>${esc(m.content)}</div>
            ${m.related.map((r) => `<div class="ret-rel"><strong>${esc(r.relation)}</strong>${r.occurredAt ? `<span>(${esc(fmtDate(r.occurredAt))}) </span>` : ""}${esc(r.content)}</div>`).join("")}
          </div>
          <div class="ret-meta">
            ${m.occurredAt ? `<div>${esc(fmtDate(m.occurredAt))}</div>` : ""}
            ${!m.occurredAt && m.sessionDateISO ? `<div>sess ${esc(fmtDate(m.sessionDateISO))}</div>` : ""}
            ${m.status && m.status !== "active" ? `<div>${esc(m.status)}</div>` : ""}
            ${m.similarity !== null && m.similarity !== undefined ? `<div>sim ${Number(m.similarity).toFixed(2)}</div>` : ""}
          </div>
        </div>`).join("") || `<div class="ret-summary">No memories retrieved.</div>`;
      const chkItems = q.chunks.map((c, idx) => `
        <div class="ret-item">
          <div class="ret-id chunk">C${idx + 1}</div>
          <div style="white-space:pre-wrap">${esc(c.content)}</div>
          <div class="ret-meta">
            ${c.sessionDateISO ? `<div>sess ${esc(fmtDate(c.sessionDateISO))}</div>` : ""}
            ${c.similarity !== null && c.similarity !== undefined ? `<div>sim ${Number(c.similarity).toFixed(2)}</div>` : ""}
          </div>
        </div>`).join("") || `<div class="ret-summary">No raw chunks retrieved.</div>`;
      const hasHeld =
        unit.memoriesTotal !== null &&
        unit.memoriesTotal !== undefined &&
        unit.chunksTotal !== null &&
        unit.chunksTotal !== undefined;
      const heldText = hasHeld
        ? ` This conversation holds ${unit.memoriesTotal.toLocaleString()} ${unit.memoriesTotal === 1 ? "memory" : "memories"}${
            unit.memoriesActive !== null &&
            unit.memoriesActive !== undefined &&
            unit.memoriesActive !== unit.memoriesTotal
              ? ` (${unit.memoriesActive.toLocaleString()} active)`
              : ""
          } and ${unit.chunksTotal.toLocaleString()} ${unit.chunksTotal === 1 ? "chunk" : "chunks"}.`
        : "";
      body = `
        <p class="ret-summary">${q.memories.length} memories and ${q.chunks.length} chunks, from one hybrid search for ${q.memories.length + q.chunks.length} results.${heldText}</p>
        <div class="ret-heading">Memories<span>${q.memories.length} · ${q.memTok.toLocaleString()} tokens</span></div>
        ${memItems}
        <div class="ret-heading" style="margin-top:28px">Chunks<span>${q.chunks.length} · ${q.chkTok.toLocaleString()} tokens</span></div>
        ${chkItems}
      `;
    } else {
      const judgeHtml = q.judge.kind === "nuggets"
        ? `<div class="judge-box"><div class="judge-title">Judge rubric · ${esc(ds.judgeModel)}</div>${q.judge.items.map((n) => `
            <div class="nugget-row">
              <div><span class="badge ${n.score >= 0.99 ? "b-pass" : n.score <= 0.01 ? "b-miss" : "b-part"}">${n.score.toFixed(1)}</span></div>
              <div><div>${esc(n.criterion)}</div><div class="nugget-reason">${esc(n.reason)}</div></div>
            </div>`).join("")}</div>`
        : `<div class="judge-box"><div class="judge-title">Judge's note · ${esc(ds.judgeModel)}</div><div style="font-size:13.5px;line-height:1.5">${esc(q.judge.text || "No explanation recorded.")}</div></div>`;
      body = `
        <div class="ans-meta"><strong>${esc(ds.readerModel)}</strong> · ${(q.ansMs / 1000).toFixed(1)} s · ${q.promptTok.toLocaleString()} tokens in · ${q.compTok.toLocaleString()} out</div>
        <div style="margin-bottom:12px;display:flex;gap:8px;align-items:center">
          <span class="badge ${statusClass(q.status)}">${statusLabel(q.status)} ${scorePct}</span>
          <span style="font-size:12px;color:#6b7280">${esc(ds.judgeModel)}</span>
        </div>
        <div class="ans-body">${esc(q.answer)}</div>
        ${judgeHtml}
      `;
    }
    document.getElementById("drawerBody").innerHTML = body;

    document.getElementById("closeDrawer").onclick = closeDrawer;
    document.getElementById("prevQ").onclick = () => stepQ(-1);
    document.getElementById("nextQ").onclick = () => stepQ(1);
    document.querySelectorAll(".dtab").forEach((t) => {
      t.onclick = () => { drawerTab = t.dataset.dtab; renderDrawer(); };
    });
  }

  function stepQ(delta) {
    const ds = window.VIEWER_DATASETS[activeKey];
    const list = filteredQuestions(ds);
    const pos = list.findIndex((x) => x.idx === selectedQIdx);
    const next = list[(pos + delta + list.length) % list.length];
    if (next) {
      selectedQIdx = next.idx;
      renderDrawer();
    }
  }

  document.getElementById("backdrop").onclick = (e) => { if (e.target.id === "backdrop") closeDrawer(); };
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && selectedQIdx !== null) closeDrawer();
    if (e.key === "ArrowLeft" && selectedQIdx !== null) stepQ(-1);
    if (e.key === "ArrowRight" && selectedQIdx !== null) stepQ(1);
    if (e.key === "/" && document.activeElement?.tagName !== "INPUT" && selectedQIdx === null) {
      e.preventDefault();
      document.getElementById("searchBox")?.focus();
    }
  });

  render();
})();
</script>
</body>
</html>
"""


def generate(
    out_dir: Path,
    runs: list[tuple[str, Path]],
    title: str,
    full26: Path | None,
    cross26: Path | None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    script_tags = []
    for ds_key, run_dir in runs:
        bundle = build_dataset_bundle(ds_key, run_dir, full26, cross26, title=title)
        js_name = f"viewer-data-{ds_key}.js"
        payload = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).replace(
            "</script>", "<\\/script>"
        )
        (out_dir / js_name).write_text(
            f"window.VIEWER_DATASETS[{json.dumps(ds_key)}] = {payload};\n",
            encoding="utf8",
        )
        script_tags.append(f'<script src="{js_name}"></script>')
        print(
            f"Wrote {out_dir / js_name} ({(out_dir / js_name).stat().st_size / 1e6:.2f} MB, {bundle['nQuestions']} Qs)"
        )
    html_out = (
        HTML_TEMPLATE.replace("__TITLE__", title).replace(
            "__DATA_SCRIPTS__", "\n".join(script_tags)
        )
    )
    html_path = out_dir / "viewer.html"
    html_path.write_text(html_out, encoding="utf8")
    print(f"Wrote {html_path} ({html_path.stat().st_size / 1e3:.1f} KB)")
    return html_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Build interactive HTML MemoryBench viewer.")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--run",
        action="append",
        required=True,
        help="Dataset run in key=path format (e.g. locomo=runs/full_v4/locomo)",
    )
    parser.add_argument("--title", default="Whimsync MemoryBench")
    parser.add_argument("--full26", type=Path, default=None)
    parser.add_argument("--cross26", type=Path, default=None)
    args = parser.parse_args()
    runs = []
    for spec in args.run:
        key, path_str = spec.split("=", 1)
        runs.append((key, Path(path_str)))
    generate(args.out, runs, args.title, args.full26, args.cross26)


if __name__ == "__main__":
    main()
