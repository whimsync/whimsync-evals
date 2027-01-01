"""Fresh stratified replication. Choose questions by ID hash, never by score."""

import concurrent.futures as cf
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import readers as rr
from readers import run


def main():
    orig = rr.ROOT
    rr.ROOT = orig / "repeat"
    jobs = []
    for data in ("pilot", "beam"):
        for prompt in rr.PROMPTS:
            config = run.read(
                orig / f"{'locomo' if data == 'pilot' else 'beam'}-flash-{prompt}" / "manifest.json"
            )["config"]
            bench, _, qs = run.prepare(config)
            chosen = [
                min(
                    (i for i, q in enumerate(qs) if q.qtype == k),
                    key=lambda i: run.digest(qs[i].qid),
                )
                for k in sorted({q.qtype for q in qs})
            ]
            for model in rr.MODELS:
                name = f"{config['dataset']['name']}-{model}-{prompt}"
                root = rr.ROOT / name
                m = run.read(orig / name / "manifest.json")
                run.save(
                    root / "selection.json",
                    dict(parent=run.digest(m), questions=[qs[i].qid for i in chosen]),
                )
                for i in chosen:
                    p = f"hits/{i}.json"
                    hit = run.read(orig / name / p)
                    run.require(
                        hit["id"] == qs[i].qid and run.digest(hit) == m["replay"]["hashes"][p],
                        "Invalid context",
                    )
                    run.save(root / p, hit)
                    jobs.append((root, m["config"], bench, qs[i], i))
    print("replications", len(jobs), flush=True)
    with cf.ThreadPoolExecutor(6) as pool:
        done = list(pool.map(rr.work, jobs))
    run.require(all(done), "Replication failed")


if __name__ == "__main__":
    main()
