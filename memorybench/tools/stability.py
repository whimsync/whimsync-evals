"""Summarize frozen retrieval diagnostics without updating scored results."""

import json
import sys
from pathlib import Path


def summarize(root: Path) -> dict:
    files = sorted((root / "hits").glob("*.json"))
    if not files:
        raise ValueError("No retrieval results")
    probes = []
    runs = []
    for f in files:
        hit = json.loads(f.read_text(encoding="utf8"))
        p = json.loads((root / "probes" / f.name).read_text(encoding="utf8"))
        if p["id"] != hit["id"] or len(p["runs"]) != 2:
            raise ValueError("Invalid probe")
        probes.append(p)
        for row in p["runs"]:
            runs.append({**row, "setMatch": set(row["ids"]) == {r["id"] for r in hit["results"]}})
    out = dict(
        queries=len(probes),
        repeats=len(runs),
        identical_sets=sum(r["setMatch"] for r in runs),
        identical_order=sum(r["orderMatch"] for r in runs),
        identical_candidates=sum(r["listsMatch"] for r in runs),
    )
    for kind in ("claims", "chunks"):
        total = sum(len(p[kind]["ids"]) for p in probes)
        matches = sum(p[kind]["matched"] for p in probes)
        out[kind] = dict(
            exact=total,
            matched=matches,
            recall=matches / total if total else None,
            differences=[p["id"] for p in probes if p[kind]["matched"] != len(p[kind]["ids"])],
        )
    return out


if __name__ == "__main__":
    root = Path(sys.argv[1])
    result = json.dumps(summarize(root), indent=2)
    (root / "stability.json").write_text(result, encoding="utf8")
    print(result)
