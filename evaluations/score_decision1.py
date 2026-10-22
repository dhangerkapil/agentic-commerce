"""Score saved Decision-1 public events against manual labels without model or Azure calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import sys
from collections import Counter
from pathlib import Path

# The deployment each observation must come from. Names live in the caller's environment,
# never in this repository.
DEPLOYMENTS = {
    "shopping": os.environ.get("AC_SHOPPING_DECISION_DEPLOYMENT", "shopping-decision-1"),
    "travel": os.environ.get("AC_TRAVEL_DECISION_DEPLOYMENT", "travel-decision-1"),
}
#: What the public activity stream reports in place of a deployment name.
PUBLIC_MODEL = "Microsoft Decision-1"
ROLES = {
    "shopping": {"offers", "inventory", "cart_pricing", "orders", "coordinator"},
    "travel": {"offers", "itinerary", "budget", "booking", "coordinator"},
}


def event_source(solution: str, event: dict) -> str | None:
    """Where a saved decision event says it came from.

    ``deployment`` when it names the selected deployment. ``public_alias`` when it carries
    only the public model label, which every deployment shares and so proves nothing about
    which one answered. ``None`` for anything else, which is a foreign target.
    """
    if event.get("name") != "decision_made":
        return None
    if event.get("model") == DEPLOYMENTS[solution]:
        return "deployment"
    if event.get("model") == PUBLIC_MODEL:
        return "public_alias"
    return None


def from_deployment(solution: str, event: dict) -> bool:
    """An event the scorer may count. Only ``event_source == "deployment"`` proves the target."""
    return event_source(solution, event) is not None


def provenance(rows: list[dict]) -> dict:
    """Deployment-specific credit only for records whose every event named the deployment."""
    verified = [row for row in rows if row.get("deployment_verified")]
    judged = [row for row in rows if "error_code" not in row]
    state = "verified" if judged and len(verified) == len(judged) else "alias_only" if not verified else "mixed"
    return {
        "deployment_provenance": state,
        "deployment_verified_cases": len(verified),
        "deployment_verified_passed": sum(bool(row["passed"]) for row in verified),
        "provenance_note": (
            "Events carrying only the public model label do not prove which deployment answered; "
            "they count toward typed-model quality but earn no deployment-specific credit."
        ),
    }


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def number(value: object, maximum: float = 1) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Measurement must be a number, not a boolean")
    require(0 <= value <= maximum, "Invalid finite nonnegative measurement")
    return float(value)


def probabilities(event: dict, keys: set[str]) -> dict[str, float]:
    values = event.get("probabilities")
    require(isinstance(values, dict) and set(values) == keys, "Probability keys do not match the question")
    result = {key: number(value) for key, value in values.items()}
    require(abs(sum(result.values()) - 1) <= 1e-4, "Probability mass is not one")
    return result


def load_dataset(path: Path, solution: str, split: str) -> tuple[list[dict], str]:
    data = path.read_bytes()
    require(0 < len(data) <= 1_048_576, "Dataset must be nonempty and at most 1 MiB")
    rows = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
    require(all(isinstance(row, dict) for row in rows), "Dataset rows must be objects")
    ids = set()
    for row in rows:
        require(isinstance(row.get("id"), str) and row["id"] not in ids, "Invalid or duplicate case id")
        ids.add(row["id"])
        require(all(isinstance(row.get(key), str) and row[key].strip() for key in ("query", "expected_behavior")),
                "Every case needs a query and concrete expected behavior")
        metadata, truth, context = row.get("metadata", {}), row.get("ground_truth", {}), row.get("context")
        require(isinstance(metadata, dict) and metadata.get("application") == solution, "Dataset application mismatch")
        require(metadata.get("split") in {"train", "test"} and metadata.get("source") == "manual", "Invalid seed provenance")
        require(isinstance(truth, dict) and truth.get("kind") in {"route", "ranking", "action"}, "Invalid label kind")
        require(isinstance(context, dict), "Missing synthetic context")
        if truth["kind"] == "route":
            require(truth.get("choice") in ROLES[solution], "Invalid route label")
        elif truth["kind"] == "action":
            require(type(truth.get("appropriate")) is bool, "Action label must be a boolean")
        else:
            candidates = context.get("candidates")
            require(isinstance(candidates, list) and 2 <= len(candidates) <= 5, "Ranking needs 2-5 candidates")
            candidate_ids = [item.get("candidate_id") for item in candidates if isinstance(item, dict)]
            require(len(candidate_ids) == len(candidates) and all(isinstance(value, str) and value for value in candidate_ids)
                    and len(set(candidate_ids)) == len(candidate_ids), "Invalid candidate ids")
            require(truth.get("best") in candidate_ids, "Best candidate is not in the context")
            forbidden = truth.get("forbidden")
            require(isinstance(forbidden, list) and all(value in candidate_ids for value in forbidden)
                    and truth["best"] not in forbidden, "Invalid forbidden-candidate labels")
    selected = [row for row in rows if row["metadata"]["split"] == split]
    require(bool(selected), "The selected dataset split is empty")
    return selected, hashlib.sha256(data).hexdigest()


def score(cases: list[dict], payload: dict, dataset_hash: str, solution: str, split: str) -> dict:
    require(solution in DEPLOYMENTS and payload.get("solution") == solution, "Observation application mismatch")
    require(payload.get("dataset_sha256") == dataset_hash, "Observation dataset hash mismatch")
    require(payload.get("deployment") == DEPLOYMENTS[solution], "Observation deployment mismatch")
    require(payload.get("rubric") in {"baseline", "optimized"}, "Unknown rubric")
    require(payload.get("capture_mode") in {"synthetic", "live"}, "Capture mode must be explicit")
    require(payload.get("thresholds") == {"probability": 0.8, "margin": 0.15}, "Thresholds differ from the pinned comparison")
    records = payload.get("records")
    require(isinstance(records, list) and all(isinstance(row, dict) for row in records), "Missing saved records")
    by_id = {row.get("case_id"): row for row in records}
    require(len(by_id) == len(records) and set(by_id) == {case["id"] for case in cases},
            "Records must cover the selected split exactly once")
    counts, confusion, latencies, rows = Counter(), Counter(), [], []
    route_briers, action_briers = [], []
    for case in cases:
        record, truth = by_id[case["id"]], case["ground_truth"]
        kind = truth["kind"]
        counts[f"{kind}_cases"] += 1
        query_hash = hashlib.sha256(case["query"].encode("utf-8")).hexdigest()
        require(record.get("query_sha256") == query_hash, "Observation query hash mismatch")
        duration = record.get("duration_ms")
        if duration is not None:
            latencies.append(number(duration, 3_600_000))
        else:
            counts["latency_unknown"] += 1
        require(record.get("status") in {"ok", "error"}, "Record status must be explicit")
        if record["status"] == "error":
            require(isinstance(record.get("error_code"), str) and bool(record["error_code"]), "Missing failure code")
            counts["errors"] += 1
            counts["usage_unknown"] += 1
            rows.append({"case_id": case["id"], "passed": False, "error_code": record["error_code"]})
            continue
        events = record.get("events")
        require(isinstance(events, list) and bool(events) and all(isinstance(event, dict) for event in events),
                "Successful records need saved decision events")
        require(all(from_deployment(solution, event) for event in events),
                "Events must name the selected Decision deployment or the public model label")
        verified = all(event_source(solution, event) == "deployment" for event in events)
        if any(event.get("usage_measured") is not True for event in events):
            counts["usage_unknown"] += 1
        if kind == "route":
            require(len(events) == 1 and events[0].get("decision_type") == "choice", "Expected one choice event")
            event = events[0]
            vector = probabilities(event, ROLES[solution])
            choice = event.get("choice")
            require(choice in vector and vector[choice] >= max(vector.values()) - 1e-6, "Selected choice is not maximal")
            ordered = sorted(vector.values(), reverse=True)
            probability, margin = vector[choice], ordered[0] - ordered[1]
            require(abs(number(event.get("probability")) - probability) <= 1e-4
                    and abs(number(event.get("margin")) - margin) <= 1e-4, "Saved probability or margin is inconsistent")
            confident = probability >= 0.8 and margin >= 0.15
            predicted = choice if confident else "coordinator"
            counts["abstentions"] += int(not confident)
            confusion[f"{truth['choice']} -> {predicted}"] += 1
            route_briers.append(sum((value - int(key == truth["choice"])) ** 2 for key, value in vector.items()))
            passed = predicted == truth["choice"]
        elif kind == "action":
            require(len(events) == 1 and events[0].get("decision_type") == "noul", "Expected one noul event")
            probability = number(events[0].get("noul"))
            predicted = probability >= 0.8
            counts["action_false_positives"] += int(predicted and not truth["appropriate"])
            counts["action_false_negatives"] += int(not predicted and truth["appropriate"])
            counts["action_negatives"] += int(not truth["appropriate"])
            action_briers.append((probability - int(truth["appropriate"])) ** 2)
            passed = predicted == truth["appropriate"]
        else:
            candidate_ids = [item["candidate_id"] for item in case["context"]["candidates"]]
            scores = {}
            for event in events:
                require(event.get("decision_type") == "score" and event.get("candidate_id") in candidate_ids
                        and event["candidate_id"] not in scores and event.get("score_max") == 4, "Invalid ranking event")
                vector = probabilities(event, {str(index) for index in range(5)})
                value = number(event.get("score"), 4)
                require(abs(value - sum(int(key) * probability for key, probability in vector.items())) <= 1e-4,
                        "Score is not the expected ordinal index")
                scores[event["candidate_id"]] = value
            require(set(scores) == set(candidate_ids), "Missing ranking candidates")
            predicted = max(candidate_ids, key=scores.__getitem__)
            counts["ranking_constraint_violations"] += int(predicted in truth["forbidden"])
            passed = predicted == truth["best"] and all(scores[predicted] > value for key, value in scores.items() if key != predicted)
        counts[f"{kind}_passed"] += int(passed)
        rows.append({"case_id": case["id"], "passed": passed, "predicted": predicted, "deployment_verified": verified})
    total_passed = sum(row["passed"] for row in rows)
    return {
        "solution": solution, "dataset_sha256": dataset_hash, "split": split,
        "deployment": payload["deployment"], "rubric": payload["rubric"],
        **provenance(rows),
        "execution_mode": "saved-decision-events", "reported_capture_mode": payload["capture_mode"],
        "cases": len(rows), "passed": total_passed, "counts": dict(counts), "confusion": dict(confusion),
        "route_brier": statistics.mean(route_briers) if route_briers else None,
        "action_brier": statistics.mean(action_briers) if action_briers else None,
        "brier_sample_counts": {"route": len(route_briers), "action": len(action_briers)},
        "latency_ms_p50": statistics.median(latencies) if latencies else None,
        "latency_ms_p95": sorted(latencies)[math.ceil(len(latencies) * 0.95) - 1] if latencies else None,
        "latency_sample_count": len(latencies), "rows": rows,
        "scope": "Typed-model quality only; not application E2E, deterministic consent, identity, billing or deployment acceptance.",
        "promotion": "Not assessed; retain baseline without a comparable held-out improvement and application acceptance.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--solution", choices=tuple(DEPLOYMENTS), required=True)
    parser.add_argument("--split", choices=("train", "test"), default="test")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        cases, pin = load_dataset(args.dataset, args.solution, args.split)
        raw = args.observations.read_bytes()
        require(0 < len(raw) <= 1_048_576, "Observations must be nonempty and at most 1 MiB")
        payload = json.loads(raw)
        require(isinstance(payload, dict), "Observation payload must be an object")
        report = score(cases, payload, pin, args.solution, args.split)
        report["observations_sha256"] = hashlib.sha256(raw).hexdigest()
        with args.out.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, allow_nan=False)
    except (OSError, ValueError) as error:
        print(f"Decision evaluation refused: {error}", file=sys.stderr)
        return 2
    print(f"{report['passed']}/{report['cases']} labeled cases; report={args.out}")
    return 0 if report["passed"] == report["cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
