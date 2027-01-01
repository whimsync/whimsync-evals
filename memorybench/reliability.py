"""Run controls and separate BEAM audit view. Labels never enter the provider."""

import hashlib
from statistics import mean

AUDIT_URL = "https://supermemory.ai/_astro/beam-bugs-confirmed.D2o4VYyG.csv"
AUDIT_SHA256 = "73d53527d4f73235566ff908ba17df782189d9de3ee5e8efcb468c0ef52efebf"
EXCLUDED = {
    "100K-02-abstention-1",
    "100K-09-abstention-1",
    "100K-09-knowledge_update-2",
    "100K-10-knowledge_update-1",
    "100K-11-knowledge_update-1",
    "100K-12-knowledge_update-1",
    "100K-13-knowledge_update-1",
    "100K-18-knowledge_update-1",
    "100K-17-temporal_reasoning-2",
}
CAP = 16384
RETRY = 32768
TEXT_LIMIT = 400000


def verify_csv(path, questions):
    import csv

    if hashlib.sha256(path.read_bytes()).hexdigest() != AUDIT_SHA256:
        raise RuntimeError("Audit CSV drift")
    matched = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if row["tier"] != "100K":
                continue
            matches = [
                q.qid
                for q in questions
                if q.unit == f"100K-{int(row['conv_id']):02d}"
                and q.qtype == row["ability"]
                and q.text.strip() == row["question"].strip()
            ]
            if len(matches) != 1:
                raise RuntimeError("Ambiguous audit mapping")
            matched.extend(matches)
    if len(matched) != len(EXCLUDED) or set(matched) != EXCLUDED:
        raise RuntimeError("Audit mapping drift")
    return sorted(matched)


def adjusted(bench, rows):
    selected = []
    events = []
    for row in rows:
        if row["qid"] in EXCLUDED:
            continue
        score = row["score"]
        if row["qtype"] == "event_ordering":
            detail = row["detail"]
            scores = [float(x["score"]) for x in detail["nuggets"]]
            if not scores or not all(0 <= s <= 1 for s in scores):
                raise RuntimeError("Invalid event rubric")
            score = mean(scores)
            raw = detail["official_result"]
            if abs(score - raw["llm_judge_score"]) > 1e-6:
                raise RuntimeError("Event coverage disagreement")
            events.append(
                dict(
                    qid=row["qid"],
                    coverage=score,
                    tau_norm=row["score"],
                    precision=raw["precision"],
                    recall=raw["recall"],
                    f1=raw["f1"],
                )
            )
        selected.append({**row, "score": score})
    summary = bench.aggregate(selected) if selected else None
    if events:
        summary["by_ability"]["event_ordering"]["metric"] = "mean_saved_rubric_coverage"
    return dict(
        source=AUDIT_URL,
        csv_sha256=AUDIT_SHA256,
        excluded=sorted(EXCLUDED.intersection(x["qid"] for x in rows)),
        questions=len(selected),
        events=events,
        summary=summary,
    )
