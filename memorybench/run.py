"""Phase-separated Whimsync provider for the pinned MemoryBench adapters."""

import argparse
import dataclasses
import hashlib
import html
import importlib.metadata
import json
import os
import platform
import re
import secrets
import subprocess
import time
import tomllib
from pathlib import Path
from typing import Any

import reliability as rel
import requests
from benchmarks.beam.adapter import Beam
from benchmarks.locomo.adapter import LoCoMo
from dotenv import dotenv_values
from protocol import official
from protocol.llm import ChatResult

ROOT = Path(__file__).resolve().parent
WS = Path(os.getenv("WHIMSYNC_ROOT", ROOT.parents[1] / "whimsync")).resolve()
MB = Path(official.__file__).resolve().parents[2]
API = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


def encode(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


def save(p: Path, v: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(encode(v), encoding="utf8")
    tmp.replace(p)


def read(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf8"))


def require(ok: Any, msg: str) -> None:
    if not ok:
        raise RuntimeError(msg)


def cmd(*args: str) -> str:
    return subprocess.check_output(args, text=True).strip()


def pin(path: Path, sha: str) -> None:
    require(
        cmd("git", "-C", str(path), "rev-parse", "HEAD") == sha
        and not cmd("git", "-C", str(path), "status", "--porcelain", "-uno"),
        f"Wrong commit or tracked changes in {path}",
    )


def inputs(bench: Any, u: Any, qs: list) -> dict:
    return dict(
        key=u.key,
        docs=[dict(text=d.content, date=d.date) for d in u.docs],
        queries=[dict(id=q.qid, query=bench.search_query(q)) for q in qs],
    )


def filter_beam_questions(bench: Any, questions: list) -> list:
    """Always drop confirmed faulty BEAM 100K rubrics before running or scoring."""
    if isinstance(bench, Beam):
        return [q for q in questions if q.qid not in rel.EXCLUDED]
    return list(questions)


def prepare(cfg: dict) -> tuple:
    pin(WS, cfg["whimsync"])
    pin(MB, cfg["memorybench"])
    d = cfg["dataset"]
    options = dict(
        reader_prompt=cfg["reader"]["prompt"], judge_model_override=cfg["judge"]["model"]
    )
    require(d["name"] in ("locomo", "beam"), "Unknown dataset")
    bench = (
        LoCoMo(dict(protocol="llm_judge_mem0", **options), official.DATA)
        if d["name"] == "locomo"
        else Beam(dict(tier="100K", max_doc_bytes=20000, **options), official.DATA)
    )
    units, questions = bench.load()
    questions = filter_beam_questions(bench, questions)
    by_key = {u.key: u for u in units}
    keys = d["units"] or list(by_key)
    require(
        len(set(keys)) == len(keys) and set(keys) <= by_key.keys(), "Unknown or duplicate units"
    )
    require(min(d["questions_per_unit"], d["documents_per_unit"]) >= 0, "Negative limit")
    require(1 <= cfg["retrieval"]["limit"] <= 100, "Invalid top K")
    require(
        set(cfg["worker"])
        <= set(tomllib.loads((ROOT / "pilot.toml").read_text(encoding="utf-8-sig"))["worker"]),
        "Unknown worker option",
    )
    payload = []
    chosen = []
    for k in keys:
        qs = [q for q in questions if q.unit == k][: d["questions_per_unit"] or None]
        item = inputs(bench, by_key[k], qs)
        item["docs"] = item["docs"][: d["documents_per_unit"] or None]
        require(qs and item["docs"], "Empty selection")
        payload.append(item)
        chosen.extend(qs)
    require(len({q.qid for q in chosen}) == len(chosen), "Nonunique question ID")
    return bench, payload, chosen


def manifest(cfg: dict, bench: Any, data: list, qs: list) -> dict:
    files = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in ROOT.iterdir()
        if p.suffix in (".py", ".mjs", ".ps1") and not p.name.startswith("test")
    }
    return dict(
        schema=2,
        config=cfg,
        harness=files,
        python=platform.python_version(),
        bun=cmd("bun", "--version"),
        packages={d.name: d.version for d in importlib.metadata.distributions()},
        endpoint=API,
        template_sha256=digest(bench.reader_template),
        retrieval_source_sha256=hashlib.sha256(
            (WS / "packages/retrieval/src/search.ts").read_bytes()
        ).hexdigest(),
        versions=dict(postgres="whimsync-postgres", queue="valkey/valkey:8-alpine"),
        provenance=bench.provenance(),
        deviations=bench.deviations(),
        inputs=digest(data),
        evaluation=digest([dataclasses.asdict(q) for q in qs]),
        units=[
            dict(key=x["key"], docs=len(x["docs"]), questions=len(x["queries"]), sha256=digest(x))
            for x in data
        ],
        partial_documents=bool(cfg["dataset"]["documents_per_unit"]),
        policy=dict(
            concurrency=1,
            cache="run-local exact request",
            text_limit=rel.TEXT_LIMIT,
            truncation=dict(reader_retry=rel.RETRY, judge="record and stop"),
            reader=cfg["reader"],
            judge_defaults=bench.judge_params,
        ),
    )


def prompt(hits: list) -> str:
    lines = []
    expired = False
    for h in hits:
        t = h.get("temporal", {})
        label = ""
        if t.get("forgetAfter") or t.get("status") == "expired":
            expired |= t["status"] == "expired"
            label = f"status={t['status']}, forgetAfter={t.get('forgetAfter')} | "
        date_str = h["occurredAt"] or ""
        if not date_str and h.get("type") == "chunk":
            sess = (h.get("metadata") or {}).get("sessionDateISO")
            if sess:
                date_str = f"sessionDate={sess}"
        lines.append(f"{h['type']} | {date_str} | {label}{h['content']}")
    return (
        "Expired memories may describe past states. Do not assume they still apply.\n"
        if expired
        else ""
    ) + "\n\n".join(lines)


class ReaderLimit(RuntimeError):
    pass


def chat(root: Path, role: str, model: str, messages: list, params: dict, key: str) -> ChatResult:
    body = dict(model=model, messages=messages, **params)
    path = root / "calls" / role / (digest(body) + ".json")
    if not path.exists():
        require(key, "Missing GEMINI_API_KEY")
        start = time.monotonic()
        response = requests.post(
            API, json=body, headers={"Authorization": "Bearer " + key}, timeout=240
        )
        response.raise_for_status()
        raw = response.json()
        c = raw["choices"][0]
        save(
            path,
            dict(
                text=c["message"].get("content"),
                served_model=raw.get("model"),
                system_fingerprint=raw.get("system_fingerprint"),
                finish_reason=c["finish_reason"],
                usage=raw.get("usage"),
                seq=0,
                seqs=[],
                latency_ms=(time.monotonic() - start) * 1000,
                request=body,
                raw=raw,
            ),
        )
    result = ChatResult(**read(path))
    if role == "reader" and result.finish_reason == "length" and result.request == body:
        raise ReaderLimit(digest(body))
    require(
        result.request == body and result.finish_reason == "stop" and result.text,
        f"Incomplete or mismatched {role} response in {path}",
    )
    return result


def evaluate(stage: str, root: Path, cfg: dict, bench: Any, qs: list, key: str) -> None:
    rows = []
    for i, q in enumerate(qs):
        hit = read(root / "hits" / f"{i}.json")
        require(hit["id"] == q.qid and hit["query"] == bench.search_query(q), "Hit mismatch")
        req = bench.answer_request(q, prompt(hit["results"]), None)
        opts = cfg["reader"]
        req["params"].update({k: v for k, v in opts.items() if k not in ("model", "prompt")})
        ap = root / "answers" / f"{i}.json"
        if stage == "answer":
            attempts = []
            try:
                ans = chat(root, "reader", opts["model"], **req, key=key)
            except ReaderLimit as exc:
                if req["params"]["max_tokens"] >= rel.RETRY:
                    raise
                attempts.append(str(exc))
                req["params"]["max_tokens"] = rel.RETRY
                ans = chat(root, "reader", opts["model"], **req, key=key)
            save(ap, dict(id=q.qid, text=ans.text, call=digest(ans.request), truncated=attempts))
            continue
        ans = read(ap)
        if ans.get("truncated"):
            original = digest(dict(model=opts["model"], messages=req["messages"], **req["params"]))
            require(
                ans["truncated"] == [original]
                and read(root / "calls" / "reader" / (original + ".json"))["finish_reason"]
                == "length",
                "Invalid retry provenance",
            )
            req["params"]["max_tokens"] = rel.RETRY
        require(
            ans["id"] == q.qid
            and ans["call"]
            == digest(dict(model=opts["model"], messages=req["messages"], **req["params"])),
            "Reader cache mismatch",
        )
        gp = root / "scores" / f"{i}.json"
        if stage == "judge":
            refs = []

            def judge(model, messages, params, tags=None, refs=refs):
                require(model == cfg["judge"]["model"], "Unexpected judge")
                result = chat(
                    root,
                    "judge",
                    model,
                    messages,
                    {**params, **{k: v for k, v in cfg["judge"].items() if k != "model"}},
                    key,
                )
                refs.append(digest(result.request))
                return result

            outcome = bench.judge(q, bench.hypothesis(q, ans["text"]), judge)
            save(
                gp,
                dict(
                    qid=q.qid,
                    unit=q.unit,
                    qtype=q.qtype,
                    answer=digest(ans),
                    refs=refs,
                    **dataclasses.asdict(outcome),
                ),
            )
        row = read(gp)
        require(row["qid"] == q.qid and row["answer"] == digest(ans), "Stale score")
        rows.append({**row, "question": q.text, "reader": ans, "retrieval": hit})
    if stage == "report":
        summary = bench.aggregate(rows)
        audit = rel.adjusted(bench, rows) if isinstance(bench, Beam) else None
        if audit:
            save(root / "adjusted.json", audit)
        retries = sum(bool(r["reader"].get("truncated")) for r in rows)
        save(
            root / "results.json",
            dict(
                summary=summary,
                audit=audit,
                excluded_faulty_rubrics=(
                    sorted(rel.EXCLUDED) if isinstance(bench, Beam) else []
                ),
                truncated_readers=retries,
                rows=rows,
                manifest=digest(read(root / "manifest.json")),
            ),
        )
        title = (
            "SMOKE ONLY · partial documents"
            if cfg["dataset"]["documents_per_unit"]
            else "Selected units"
        )

        def block(obj):
            return "<pre>" + html.escape(json.dumps(obj, ensure_ascii=False, indent=2)) + "</pre>"

        page = (
            "<!doctype html><meta charset=utf-8><title>Whimsync evaluation</title><style>body{font:16px system-ui;max-width:960px;margin:4% auto;color:#163447}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f1f6f7;padding:16px}summary{cursor:pointer;padding:10px}</style><h1>Whimsync · "
            + title
            + "</h1>"
            + block(cfg)
            + "<h2>Pinned scoring</h2>"
            + block(summary)
            + f"<p>Readers retried after truncation: {retries}</p>"
            + ("<h2>Audit-adjusted BEAM · event coverage only</h2>" + block(audit) if audit else "")
        )
        for r in rows:
            page += (
                "<details><summary>"
                + html.escape(f"{r['score']:.3f} · {r['qtype']} · {r['question']}")
                + "</summary>"
                + block(r)
                + "</details>"
            )
        (root / "report.html").write_text(page, encoding="utf8")


def bridge(root: Path, cfg: dict, stage: str, env: dict) -> None:
    # Never pass an ambient application DATABASE_URL or Redis endpoint to a worker.
    base = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in (
            "PATH",
            "SYSTEMROOT",
            "USERPROFILE",
            "TEMP",
            "TMP",
            "HOME",
            "APPDATA",
            "LOCALAPPDATA",
            "COMSPEC",
            "PATHEXT",
        )
    }
    base.update(cfg["worker"])
    # Inline documents never use the object store. Fail closed on any accidental I/O.
    base.update(
        MINIO_ENDPOINT="127.0.0.1",
        MINIO_PORT="1",
        MINIO_BUCKET="unused",
        MINIO_ACCESS_KEY=secrets.token_hex(8),
        MINIO_SECRET_KEY=secrets.token_hex(16),
    )
    base.update(NODE_ENV="test", WS_ROOT=str(WS), RUN_ROOT=str(root))

    def bun(script: Path, *args: str):
        subprocess.run(["bun", "--no-env-file", str(script), *args], cwd=WS, env=base, check=True)

    if stage == "plan":
        bun(ROOT / "bridge.mjs", "plan")
        return
    if stage == "ingest" and not (root / "db.json").exists():
        name = "wmb_" + secrets.token_hex(8)
        cmd("docker", "exec", "whimsync-postgres", "createdb", "-U", "whimsync", name)
        save(
            root / "db.json",
            dict(
                name=name, container=cmd("docker", "inspect", "-f", "{{.Id}}", "whimsync-postgres")
            ),
        )
    db = read(root / "db.json")
    name = db["name"]
    require(
        re.fullmatch("wmb_[a-f0-9]{16}", name)
        and db["container"] == cmd("docker", "inspect", "-f", "{{.Id}}", "whimsync-postgres"),
        "Unexpected database",
    )
    from urllib.parse import urlsplit

    url = urlsplit(env["DATABASE_URL"])
    require(
        url.hostname in ("localhost", "127.0.0.1") and (url.port or 5432) == 5432 and not url.query,
        "Require local PostgreSQL",
    )
    require(
        "127.0.0.1:5432" in cmd("docker", "port", "whimsync-postgres", "5432/tcp")
        or "0.0.0.0:5432" in cmd("docker", "port", "whimsync-postgres", "5432/tcp"),
        "Unexpected PostgreSQL port",
    )
    base.update(
        DATABASE_URL=url._replace(path="/" + name).geturl(), JWT_SECRET=secrets.token_hex(32)
    )
    for k in ("GEMINI_API_KEY", "TYPESAFE_API_KEY"):
        if env.get(k):
            base[k] = env[k]
    if stage == "ingest":
        require(not (root / "snapshot.dump").exists(), "Frozen ingestion")
        bun(WS / "packages/db/src/migrate.ts")
        queue = cmd(
            "docker", "run", "--rm", "-d", "-p", "127.0.0.1::6379", "valkey/valkey:8-alpine"
        )
        try:
            base["REDIS_URL"] = "redis://" + cmd("docker", "port", queue, "6379/tcp")
            bun(ROOT / "bridge.mjs", stage)
        finally:
            cmd("docker", "stop", queue)
        tmp = root / "pending.dump"
        with tmp.open("wb") as fh:
            subprocess.run(
                ["docker", "exec", "whimsync-postgres", "pg_dump", "-Fc", "-U", "whimsync", name],
                stdout=fh,
                check=True,
            )
        with tmp.open("rb") as fh:
            save(
                root / "snapshot.json",
                dict(sha256=hashlib.file_digest(fh, "sha256").hexdigest(), db=name),
            )
        # Freeze this newly provisioned run database for every subsequent connection.
        cmd(
            "docker",
            "exec",
            "whimsync-postgres",
            "psql",
            "-U",
            "whimsync",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f"ALTER DATABASE {name} SET default_transaction_read_only=on",
        )
        tmp.replace(root / "snapshot.dump")
    else:
        require((root / "snapshot.dump").is_file(), "Run ingest first")
        with (root / "snapshot.dump").open("rb") as fh:
            require(
                read(root / "snapshot.json")
                == dict(db=name, sha256=hashlib.file_digest(fh, "sha256").hexdigest()),
                "Snapshot mismatch",
            )
        bun(ROOT / "bridge.mjs", stage)


def inherit(root: Path, source: Path, expected: dict, mode: str, qs: list) -> None:
    import shutil

    require(mode in ("hits", "answers"), "Invalid replay stage")
    parent = read(source / "manifest.json")
    for k in ("inputs", "evaluation", "endpoint"):
        require(parent[k] == expected[k], f"Replay mismatch: {k}")
    for k in ("whimsync", "memorybench", "dataset", "retrieval", "worker"):
        require(parent["config"][k] == expected["config"][k], f"Replay mismatch: {k}")
    if mode == "answers":
        require(parent["config"]["reader"] == expected["config"]["reader"], "Reader changed")
    paths = [Path("resolved.json")]
    for i, q in enumerate(qs):
        rel = Path("hits") / f"{i}.json"
        require(read(source / rel)["id"] == q.qid, "Wrong question")
        paths.append(rel)
        if mode == "answers":
            ap = Path("answers") / f"{i}.json"
            ans = read(source / ap)
            cp = Path("calls/reader") / (ans["call"] + ".json")
            call = read(source / cp)
            require(
                ans["id"] == q.qid
                and ans["text"] == call["text"]
                and digest(call["request"]) == ans["call"],
                "Answer drift",
            )
            for previous in ans.get("truncated", []):
                require(re.fullmatch("[a-f0-9]{64}", previous), "Invalid original request ID")
                first = Path("calls/reader") / (previous + ".json")
                failed = read(source / first)
                require(
                    failed["finish_reason"] == "length" and digest(failed["request"]) == previous,
                    "Invalid original attempt",
                )
                paths.append(first)
            paths.extend([ap, cp])
    hashes = {}
    for p in paths:
        (root / p).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / p, root / p)
        hashes[p.as_posix()] = digest(read(root / p))
    expected["replay"] = dict(source=source.name, manifest=digest(parent), mode=mode, hashes=hashes)


def validate(cfg: dict) -> None:
    require(
        set(cfg)
        == {"dataset", "whimsync", "memorybench", "worker", "reader", "judge", "retrieval"},
        "Unknown config fields",
    )
    require(cfg["reader"].get("max_tokens") == rel.CAP, "Phase 2 reader budget must be 16384")
    for role in ("reader", "judge"):
        allowed = {"model", "max_tokens", "temperature", "reasoning_effort"}
        if role == "reader":
            allowed.add("prompt")
        opts = cfg[role]
        require(set(opts) <= allowed and bool(opts["model"]), "Unknown model option")
        require(
            type(opts.get("max_tokens", 1)) is int and opts.get("max_tokens", 1) > 0,
            "Invalid token limit",
        )
    require(
        set(cfg["retrieval"]) == {"limit", "include_expired"}
        and type(cfg["retrieval"]["include_expired"]) is bool,
        "Invalid retrieval options",
    )
    require(
        set(cfg["dataset"]) == {"units", "name", "documents_per_unit", "questions_per_unit"},
        "Invalid dataset fields",
    )
    require(all(type(x) is str for x in cfg["worker"].values()), "Worker settings must be strings")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "stage", choices=["plan", "ingest", "search", "probe", "answer", "judge", "report", "all"]
    )
    parser.add_argument("run")
    parser.add_argument("--config", type=Path, default=ROOT / "pilot.toml")
    parser.add_argument("--from-run")
    parser.add_argument("--reuse", choices=["hits", "answers"], default="hits")
    args = parser.parse_args()
    require(re.fullmatch("[a-zA-Z0-9_-]+", args.run), "Invalid run ID")
    root = ROOT / "runs" / args.run
    root.mkdir(parents=True, exist_ok=True)
    cfg = tomllib.loads(args.config.read_text(encoding="utf-8-sig"))
    validate(cfg)
    bench, data, qs = prepare(cfg)
    path = root / "manifest.json"
    expected = manifest(cfg, bench, data, qs)
    if args.from_run:
        require(
            args.stage == "plan"
            and not path.exists()
            and re.fullmatch("[a-zA-Z0-9_-]+", args.from_run),
            "Replay requires a fresh plan",
        )
        inherit(root, ROOT / "runs" / args.from_run, expected, args.reuse, qs)
    if path.exists():
        replay = read(path).get("replay")
        if replay:
            expected["replay"] = replay
            for name, h in replay["hashes"].items():
                require(digest(read(root / name)) == h, "Frozen input changed")
        require(digest(read(path)) == digest(expected), "Run drift detected. Use a new run ID.")
    else:
        require(args.stage in ("plan", "all"), "Plan this run first")
        save(path, expected)
    save(root / "inputs.json", data)
    print(
        args.run, len(qs), "questions", sum(len(u["docs"]) for u in data), "documents", flush=True
    )
    env = dotenv_values(WS / ".env")
    for stage in (
        ["plan", "ingest", "search", "answer", "judge", "report"]
        if args.stage == "all"
        else [args.stage]
    ):
        if "replay" in expected:
            if stage == "plan":
                continue
            require(
                stage not in ("ingest", "search", "probe")
                and not (stage == "answer" and expected["replay"]["mode"] == "answers"),
                "Cannot overwrite replay inputs",
            )
        print(stage, flush=True)
        if stage in ("plan", "ingest", "search", "probe"):
            bridge(root, cfg, stage, env)
        else:
            evaluate(stage, root, cfg, bench, qs, env.get("GEMINI_API_KEY", ""))


if __name__ == "__main__":
    main()
