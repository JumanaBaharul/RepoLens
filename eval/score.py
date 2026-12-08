"""Score provenance and evidence coverage for an explicitly labeled fixture run."""

import argparse
import json
from pathlib import Path
from statistics import mean


def points(path: str, start: int, end: int) -> set[tuple[str, int]]:
    if not 1 <= start <= end <= start + 5000:
        raise ValueError("Invalid evidence range")
    return {(path, line) for line in range(start, end + 1)}


def references(label: dict) -> set[tuple[str, int]]:
    return set().union(
        *(
            points(
                item["path"], item.get("start", item.get("line")), item.get("end", item.get("line"))
            )
            for item in label["evidence"]
        )
    )


def score(labels: list[dict], rows: list[dict], k: int = 5) -> dict:
    if k < 1:
        raise ValueError("K must be positive")
    by_id = {row["id"]: row for row in rows}
    if len(rows) != len(labels) or set(by_id) != {label["id"] for label in labels}:
        raise ValueError("Report must contain exactly one result for each labeled question")
    recall, reciprocal_rank, abstention, cited_coverage = [], [], [], []
    valid, total = 0, 0
    file_recall, top_recall, top_precision, top_rank = [], [], [], []
    validated = []
    latency: dict[str, list[float]] = {}
    usage: dict[str, int] = {}
    for label in labels:
        row = by_id[label["id"]]
        expected = references(label)
        cited = set().union(
            *(points(citation[0], citation[1], citation[-1]) for citation in row["citations"])
        )
        valid += len(expected & cited)
        total += len(cited)
        abstention.append(
            row["status"] != "error"
            and (row["status"] == "insufficient_evidence")
            == (not label.get("answerable", expected))
        )
        if row.get("citation_valid") is not None:
            validated.append(row["citation_valid"])
        for key, value in row.get("timings", {}).items():
            latency.setdefault(key, []).append(value)
        for key, value in row.get("usage", {}).items():
            usage[key] = usage.get(key, 0) + value
        if not expected:
            continue
        cited_coverage.append(len(expected & cited) / len(expected))
        retrieved = set()
        first = 0
        for index, (path, start, end) in enumerate(row["evidence"], 1):
            matches = {
                (name, line) for name, line in expected if path == name and start <= line <= end
            }
            if matches and not first:
                first = index
            retrieved.update(matches)
        recall.append(len(retrieved) / len(expected))
        reciprocal_rank.append(1 / first if first else 0)
        top = row.get("retrieved", row["evidence"])[:k]
        matches = [points(path, start, end) & expected for path, start, end in top]
        covered = set().union(*matches)
        relevant_files = {path for path, _ in expected}
        file_recall.append(len(relevant_files & {item[0] for item in top}) / len(relevant_files))
        top_recall.append(len(covered) / len(expected))
        top_precision.append(sum(bool(item) for item in matches) / k)
        rank = next((i for i, item in enumerate(matches, 1) if item), None)
        top_rank.append(1 / rank if rank else 0)
    return {
        "questions": len(rows),
        "failed_turns": sum(row["status"] == "error" for row in rows),
        "k": k,
        "file_recall_at_k": mean(file_recall) if file_recall else None,
        "line_recall_at_k": mean(top_recall) if top_recall else None,
        "chunk_precision_at_k": mean(top_precision) if top_precision else None,
        "mrr_at_k": mean(top_rank) if top_rank else None,
        "packed_evidence_span_recall": mean(recall) if recall else None,
        "packed_evidence_mrr": mean(reciprocal_rank) if reciprocal_rank else None,
        "labeled_citation_precision": valid / total if total else None,
        "labeled_citation_coverage": mean(cited_coverage) if cited_coverage else None,
        "abstention_accuracy": mean(abstention) if abstention else None,
        "citation_validation_pass_rate": mean(validated) if validated else None,
        "mean_latency_ms": {key: round(mean(values), 2) for key, values in latency.items()},
        "observed_token_totals": usage or None,
    }


def review_summary(labels: list[dict], reviews: list[dict]) -> dict:
    ids = {label["id"] for label in labels}
    seen = set()
    for review in reviews:
        key = review["id"]
        if (
            key not in ids
            or key in seen
            or any(
                type(review.get(metric)) is not int or review[metric] not in (0, 1, 2)
                for metric in ("correctness", "faithfulness")
            )
            or not review.get("notes", "").strip()
        ):
            raise ValueError("Invalid or duplicate human review")
        seen.add(key)
    return {
        "reviewed": len(seen),
        "coverage": len(seen) / len(ids) if ids else None,
        **{
            metric: mean(item[metric] for item in reviews) if reviews else None
            for metric in ("correctness", "faithfulness")
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--labels", type=Path)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--reviews", type=Path, help="Reviewer scores by retrieval mode")
    arguments = parser.parse_args()
    report = json.loads(arguments.report.read_text(encoding="utf-8-sig"))
    default_labels = "questions-v2.json" if "runs" in report else "questions.json"
    label_path = arguments.labels or Path(__file__).with_name(default_labels)
    labels = json.loads(label_path.read_text(encoding="utf-8"))
    entries = report.get("runs", [report])
    reviews = json.loads(arguments.reviews.read_text(encoding="utf-8")) if arguments.reviews else {}
    print(
        json.dumps(
            {
                "kind": report["kind"],
                "runs": [
                    {
                        "mode": run["mode"],
                        **score(labels, run["results"], arguments.k),
                        "semantic_review": review_summary(labels, reviews[run["mode"]])
                        if run["mode"] in reviews
                        else None,
                    }
                    for run in entries
                ],
            },
            indent=2,
        )
    )
