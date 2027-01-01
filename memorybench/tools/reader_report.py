"""Offline paired audit. Run from memorybench/ once both reader jobs finish."""

import json
from collections import defaultdict
from html import escape
from math import ceil
from pathlib import Path
from statistics import mean, median

import audit

ROOT = Path(__file__).resolve().parents[1] / "runs" / "phase3"
ARMS = [f"{m}-{p}" for m in ["flash", "neon", "helium"] for p in ["tuned", "neutral"]]


def latency(lst):
    ms = sorted(v["latency_ms"] for v in lst)
    return {
        "p50_s": round(median(ms) / 1000, 2),
        "p95_s": round(ms[ceil(len(ms) * 0.95) - 1] / 1000, 2),
        "mean_tokens": round(mean(v["usage"]["total_tokens"] for v in lst)),
    }


def pct(v):
    return f"{100 * v:.2f}%"


def table(cols, rows):
    return (
        "<table><tr>"
        + "".join("<th>" + escape(s) + "</th>" for s in cols)
        + "</tr>"
        + "".join(
            "<tr>" + "".join("<td>" + escape(str(s)) + "</td>" for s in row) + "</tr>"
            for row in rows
        )
        + "</table>"
    )


def main():
    metrics = {}
    allrows = {}
    calls = defaultdict(list)
    for dataset in ["locomo", "beam"]:
        metrics[dataset] = {}
        ref = None
        for arm in ARMS:
            path = ROOT / f"{dataset}-{arm}"
            m, data = audit.audit(path)
            rows = data["rows"]
            assert len(rows) == (152 if dataset == "locomo" else 20)
            ctx = [(r["qid"], audit.digest(r["retrieval"])) for r in rows]
            if ref is None:
                ref = ctx
            assert ctx == ref
            repeats = []
            bytype = defaultdict(list)
            reader = []
            for i, r in enumerate(rows):
                call = audit.read(path / "calls/reader" / (r["reader"]["call"] + ".json"))
                assert call["served_model"] == m["config"]["reader"]["model"]
                assert call["request"]["temperature"] == 0 and call["request"]["max_tokens"] in (
                    16384,
                    32768,
                )
                assert all(
                    audit.read(path / "calls/judge" / (h + ".json"))["served_model"]
                    == "gemini-3.8-flash"
                    for h in r["refs"]
                )
                reader.append(call)
                rep = ROOT / "repeat" / path.name
                if (rep / "scores" / f"{i}.json").exists():
                    repeat = audit.read(rep / "scores" / f"{i}.json")
                    assert (
                        repeat["qid"] == r["qid"]
                        and audit.read(rep / "hits" / f"{i}.json") == r["retrieval"]
                    )
                    repeats.append({"id": r["qid"], "score": repeat["score"], "first": r["score"]})
                bytype[r["qtype"]].append(r["score"])
                z = allrows.setdefault(
                    r["qid"],
                    dict(dataset=dataset, category=r["qtype"], question=r["question"], arms={}),
                )
                z["arms"][arm] = dict(
                    score=r["score"],
                    answer=r["reader"]["text"],
                    coverage=r["detail"].get("official_result", {}).get("llm_judge_score"),
                )
            assert len(repeats) == len(bytype)
            calls[arm].extend(reader)
            metrics[dataset][arm] = dict(
                n=len(rows),
                score=mean(r["score"] for r in rows)
                if dataset == "locomo"
                else data["summary"]["average"],
                adjusted=data["audit"]["summary"]["average"] if dataset == "beam" else None,
                categories={k: mean(v) for k, v in bytype.items()},
                truncated=data["truncated_readers"],
                invalid=sum(bool(r["detail"].get("unparseable_runs")) for r in rows),
                repeat=repeats,
                **latency(reader),
            )
    for dataset, arms in metrics.items():
        for arm, m in arms.items():
            for label, other in (
                ("vs_flash_tuned", "flash-tuned"),
                ("vs_neutral", arm.split("-")[0] + "-neutral"),
            ):
                delta = [
                    v["arms"][arm]["score"] - v["arms"][other]["score"]
                    for v in allrows.values()
                    if v["dataset"] == dataset
                ]
                m[label] = dict(wins=sum(x > 0 for x in delta), losses=sum(x < 0 for x in delta))
    report = dict(
        metrics=metrics, reader_latency={a: latency(c) for a, c in calls.items()}, rows=allrows
    )
    (ROOT / "paired.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    page = """<!doctype html><meta charset=utf-8><title>Whimsync · Reader selection</title>
<style>body{max-width:1150px;margin:4% auto;padding:0 3%;font:16px/1.55 system-ui;color:#163447;background:#f6f9fb}table{width:100%;border-collapse:collapse;background:white}td,th{padding:7px;border-bottom:1px solid #dde5e9;text-align:right;font-variant-numeric:tabular-nums}td:first-child,th:first-child{text-align:left}small,b{color:#126554}details{padding:.6em;background:white;border-bottom:1px solid #dde5e9}summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere}input{padding:12px;width:95%;margin-bottom:14px}.scroll{overflow:auto}</style>
<small>WHIMSYNC / PHASE 3 · READER COMPARISON</small>
<h1>Same retrieval, six reader configurations</h1>
<p>Development conversations conv-26 and 100K-01. The same baseline results were supplied for each question. Temperature 0, provider-default reasoning, 16,384 tokens and a single 32,768-token retry on length. Gemini 3.8 Flash judge. Reader latency is the API duration under concurrent load. The adjusted BEAM score uses rubric coverage in place of event order. No exclusions matched this conversation.</p>"""
    grid = []
    for a in ARMS:
        loc = metrics["locomo"][a]
        beam = metrics["beam"][a]
        rep = loc["repeat"] + beam["repeat"]
        vals = [
            a,
            pct(loc["score"]),
            pct(beam["score"]),
            pct(beam["adjusted"]),
            report["reader_latency"][a]["p50_s"],
            report["reader_latency"][a]["p95_s"],
            sum(x["first"] != x["score"] for x in rep),
            loc["truncated"] + beam["truncated"],
        ]
        print(vals, loc["vs_flash_tuned"], beam["vs_flash_tuned"])
        grid.append(vals)
    page += (
        "<div class=scroll>"
        + table(
            [
                "Reader",
                "LoCoMo",
                "BEAM",
                "Adjusted",
                "p50 s",
                "p95 s",
                "Scores changed /14",
                "Retries",
            ],
            grid,
        )
        + "</div>"
    )
    page += "<p>The repeat uses an independent reader and judge cache for one question per category. Score changes include reader and judge variation. LoCoMo uses one Mem0-style LLM judge run. Each BEAM category has only two questions.</p>"
    for d in ["locomo", "beam"]:
        page += (
            f"<h2>{d} categories</h2><div class=scroll>"
            + table(
                ["Category", *ARMS],
                [
                    [k] + [pct(metrics[d][a]["categories"][k]) for a in ARMS]
                    for k in metrics[d][ARMS[0]]["categories"]
                ],
            )
            + "</div>"
        )
    page += "<h2>Paired answers</h2><input placeholder=\"Filter by question or category\" oninput=\"for(let d of document.querySelectorAll('details'))d.hidden=!d.querySelector('summary').textContent.toLowerCase().includes(this.value.toLowerCase())\">"
    for q, v in sorted(
        allrows.items(), key=lambda pair: -len(set(x["score"] for x in pair[1]["arms"].values()))
    ):
        page += (
            "<details><summary>"
            + escape(q + " · " + v["category"] + " · " + v["question"])
            + "</summary>"
        )
        for a, r in v["arms"].items():
            page += f"<b>{a} · {pct(r['score'])}</b><pre>" + escape(r["answer"]) + "</pre>"
        page += "</details>"
    (ROOT / "report.html").write_text(page, encoding="utf8")


if __name__ == "__main__":
    main()
