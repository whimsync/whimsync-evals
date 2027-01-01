"""Reader-only comparison using the original frozen Tier 1 baseline contexts."""

import concurrent.futures as cf
import dataclasses
import os
import random
import sys
import threading
import time
import traceback
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run

MODELS = {"flash": "gemini-3.5-flash", "neon": "gemini-4-neon", "helium": "gemini-helium"}
PROMPTS = ("tuned", "neutral")
N = 24
ROOT = run.ROOT / "runs" / "phase3"
PILOT = Path(os.getenv("WHIMSYNC_FROZEN", run.ROOT.parents[1] / "whim-tiers"))
LOCAL = threading.local()
LOCKS = [threading.Lock() for _ in range(512)]
KEY = run.dotenv_values(run.WS / ".env")["GEMINI_API_KEY"]


def request(root, role, model, messages, params):
    body = dict(model=model, messages=messages, **params)
    token = run.digest(body)
    cache = ROOT / "shared"
    with LOCKS[int(token[:6], 16) % 512]:
        for retry in range(6):
            try:
                result = run.chat(cache, role, model, messages, params, KEY)
                break
            except run.ReaderLimit:
                rel = Path("calls") / role / (token + ".json")
                run.save(root / rel, run.read(cache / rel))
                raise
            except requests.RequestException as exc:
                status = exc.response.status_code if exc.response is not None else None
                if retry == 5 or status not in [None, 408, 429, 500, 502, 503, 504]:
                    raise
                print("retry", model, status, token[:8], flush=True)
                time.sleep(2**retry)
        run.save(root / "calls" / role / (token + ".json"), dataclasses.asdict(result))
        return result


def work(job):
    root, cfg, b, q, i = job
    try:
        gp = root / "scores" / f"{i}.json"
        if gp.exists():
            return True
        h = run.read(root / "hits" / f"{i}.json")
        req = b.answer_request(q, run.prompt(h["results"]), None)
        opts = cfg["reader"]
        req["params"].update(temperature=opts["temperature"], max_tokens=opts["max_tokens"])
        truncated = []
        try:
            a = request(root, "reader", opts["model"], **req)
        except run.ReaderLimit as exc:
            truncated.append(str(exc))
            req["params"]["max_tokens"] = run.rel.RETRY
            a = request(root, "reader", opts["model"], **req)
        ans = dict(id=q.qid, text=a.text, call=run.digest(a.request), truncated=truncated)
        run.save(root / "answers" / f"{i}.json", ans)
        refs = []

        def grade(model, messages, params, tags=None):
            run.require(model == cfg["judge"]["model"], "Unexpected judge")
            c = request(root, "judge", model, messages, params)
            refs.append(run.digest(c.request))
            return c

        if isinstance(b, run.LoCoMo):
            if not hasattr(LOCAL, "judge"):
                LOCAL.judge = run.LoCoMo(
                    dict(protocol="llm_judge_mem0", judge_model_override=cfg["judge"]["model"]),
                    run.official.DATA,
                )
            evaluator = LOCAL.judge
        else:
            evaluator = b
        outcome = evaluator.judge(q, b.hypothesis(q, a.text), grade)
        run.save(
            gp,
            dict(
                qid=q.qid,
                unit=q.unit,
                qtype=q.qtype,
                answer=run.digest(ans),
                refs=refs,
                **dataclasses.asdict(outcome),
            ),
        )
        print(root.name, q.qid, outcome.score, flush=True)
        return True
    except Exception as exc:
        print("FAIL", root.name, q.qid, type(exc).__name__, str(exc)[:180], flush=True)
        traceback.print_exc(limit=2)
        return False


def main():
    jobs = []
    arms = []
    for dataset, unit, count in [("beam", "100K-01", 20), ("pilot", "conv-26", 152)]:
        frozen = run.read(PILOT / (unit + ".A.json"))["hits"]
        original = run.read(PILOT / (unit + ".input.json"))
        for prompt in PROMPTS:
            cfg = run.tomllib.loads(
                (run.ROOT / (dataset + ".toml")).read_text(encoding="utf-8-sig")
            )
            cfg["dataset"].update(questions_per_unit=0, documents_per_unit=0)
            cfg["reader"]["prompt"] = prompt
            run.validate(cfg)
            bench, data, qs = run.prepare(cfg)
            run.require(
                len(qs) == len(frozen) == count and data[0]["docs"] == original["docs"],
                "Dataset drift",
            )
            run.require(
                all(
                    bench.search_query(q) == original["queries"][q.qid]
                    and not frozen[q.qid]["degraded"]
                    for q in qs
                ),
                "Question drift or degraded search",
            )
            for short, model in MODELS.items():
                arm = {**cfg, "reader": {**cfg["reader"], "model": model}}
                root = ROOT / f"{cfg['dataset']['name']}-{short}-{prompt}"
                plan = run.manifest(arm, bench, data, qs)
                plan["policy"].update(
                    concurrency=N, cache="phase3 exact request, shared across arms"
                )
                plan["runner"] = run.hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
                plan["frozen"] = dict(source=unit + ".A.json", sha256=run.digest(frozen))
                plan["replay"] = dict(mode="hits", hashes={})
                for i, q in enumerate(qs):
                    hit = {**frozen[q.qid], "id": q.qid, "query": bench.search_query(q)}
                    plan["replay"]["hashes"][f"hits/{i}.json"] = run.digest(hit)
                manifest = root / "manifest.json"
                if manifest.exists():
                    run.require(run.digest(run.read(manifest)) == run.digest(plan), "run drift")
                run.save(manifest, plan)
                run.save(root / "inputs.json", data)
                for i, q in enumerate(qs):
                    run.save(
                        root / "hits" / f"{i}.json",
                        {**frozen[q.qid], "id": q.qid, "query": bench.search_query(q)},
                    )
                    jobs.append((root, arm, bench, q, i))
                arms.append((root, arm, bench, qs))
    random.Random(190).shuffle(jobs)
    jobs.sort(key=lambda j: j[3].qtype != "event_ordering")
    print("planned", len(jobs), flush=True)
    with cf.ThreadPoolExecutor(N) as pool:
        ok = list(pool.map(work, jobs))
    for root, cfg, b, qs in arms:
        if len(list((root / "scores").glob("*.json"))) == len(qs):
            run.evaluate("report", root, cfg, b, qs, KEY)
    run.require(all(ok), "Incomplete runs")


if __name__ == "__main__":
    main()
