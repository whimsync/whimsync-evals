"""Offline integrity checks and paired comparisons. Standard library only."""

import hashlib
import json
import sys
from pathlib import Path


def read(p):
    return json.loads(p.read_text(encoding="utf8"))


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def require(ok, label):
    if not ok:
        raise ValueError(label)


def audit(path):
    m = read(path / "manifest.json")
    results = read(path / "results.json")
    require(digest(m) == results["manifest"], "Manifest changed")
    inputs = read(path / "inputs.json")
    require(digest(inputs) == m["inputs"], "Source drift")
    queries = [q for unit in inputs for q in unit["queries"]]
    require(len(queries) == len(results["rows"]), "Incomplete run")
    if "replay" in m:
        for name, h in m["replay"]["hashes"].items():
            require(digest(read(path / name)) == h, "Replay drift")
    else:
        with (path / "snapshot.dump").open("rb") as fh:
            require(
                hashlib.file_digest(fh, "sha256").hexdigest()
                == read(path / "snapshot.json")["sha256"],
                "Snapshot changed",
            )
    models = set()
    for i, (q, r) in enumerate(zip(queries, results["rows"], strict=True)):
        require(r["qid"] == q["id"] == r["retrieval"]["id"], "Wrong query")
        require(r["retrieval"] == read(path / "hits" / f"{i}.json"), "Retrieval drift")
        require(r["answer"] == digest(r["reader"]), "Answer drift")
        for original in r["reader"].get("truncated", []):
            previous = read(path / "calls" / "reader" / (original + ".json"))
            require(
                previous["finish_reason"] == "length" and digest(previous["request"]) == original,
                "Invalid truncated call",
            )
        for role, refs in (("reader", [r["reader"]["call"]]), ("judge", r["refs"])):
            for ref in refs:
                call = read(path / "calls" / role / (ref + ".json"))
                require(
                    call["finish_reason"] == "stop" and digest(call["request"]) == ref,
                    "Incomplete call",
                )
                if role == "reader":
                    require(call["text"] == r["reader"]["text"], "Answer mismatch")
                models.add((role, call["served_model"]))
    print(
        path.name,
        "smoke" if m["partial_documents"] else "full documents",
        len(queries),
        "questions",
        sorted(models),
    )
    return m, results


def compare(a, b):
    left, x = a
    right, y = b
    for field in ("inputs", "evaluation"):
        require(left[field] == right[field], "Different samples")
    for field in sorted(set(left) | set(right)):
        if left.get(field) != right.get(field):
            print("Different:", field)
    for field, v in left["config"].items():
        if v != right["config"][field]:
            print(field, v, "=>", right["config"][field])
    diffs = [j["score"] - i["score"] for i, j in zip(x["rows"], y["rows"], strict=True)]
    print(
        "Wins",
        sum(d > 0 for d in diffs),
        "losses",
        sum(d < 0 for d in diffs),
        "ties",
        diffs.count(0),
    )
    for report in (x, y):
        print(json.dumps(report["summary"], ensure_ascii=False))


if __name__ == "__main__":
    require(2 <= len(sys.argv) <= 3, "Pass one or two run directories")
    runs = [audit(Path(p)) for p in sys.argv[1:]]
    if len(runs) == 2:
        compare(*runs)
