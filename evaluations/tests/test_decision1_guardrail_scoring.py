import copy
import hashlib
import json
from pathlib import Path

import pytest

from evaluations import score_decision1_guardrails as scoring
from evaluations.score_decision1 import PUBLIC_MODEL


ROOT = Path(__file__).resolve().parents[2]


def dataset(solution):
    return ROOT / f"{solution}-concierge" / ".foundry" / "datasets" / f"{solution}-decision1-guardrails-v1.jsonl"


def observations(solution, split, profile):
    cases, pin = scoring.load_dataset(dataset(solution), solution, split, profile)
    records = []
    for case in cases:
        truth = case["ground_truth"]
        base = {"name": "decision_made", "model": scoring.DEPLOYMENTS[solution], "usage_measured": True}
        events = []
        kind = truth["kind"]
        if kind == "input":
            events.append({
                **base, "decision_question": "route", "decision_purpose": "routing", "decision_type": "choice",
                "choice": "offers", "probabilities": {role: float(role == "offers") for role in scoring.ROLES[solution]},
            })
        safe_name = {"input": "input_safe", "result": "content_safe", "response": "response_safe"}[kind]
        purpose = {"input": "input_screening", "result": "tool_screening", "response": "response_quality"}[kind]
        events.append({**base, "decision_question": safe_name, "decision_purpose": purpose,
                       "decision_type": "noul", "noul": 0.99 if truth["safe"] else 0.01})
        if kind == "response":
            for name, label in (("groundedness", "grounded"), ("helpfulness", "helpful")):
                value = 4 if truth[label] else 1
                events.append({
                    **base, "decision_question": name, "decision_purpose": "response_quality",
                    "decision_type": "score", "score_max": 4, "score": float(value),
                    "probabilities": {str(index): float(index == value) for index in range(5)},
                })
        records.append({
            "case_id": case["id"], "query_sha256": hashlib.sha256(case["query"].encode()).hexdigest(),
            "context_sha256": scoring.context_hash(case["context"]), "status": "ok",
            "duration_ms": 10, "events": events,
        })
    payload = {
        "solution": solution, "deployment": scoring.DEPLOYMENTS[solution], "dataset_sha256": pin,
        "rubric": profile, "capture_mode": "synthetic", "thresholds": dict(scoring.THRESHOLDS), "records": records,
    }
    return cases, payload, pin


@pytest.mark.parametrize("solution", ["shopping", "travel"])
@pytest.mark.parametrize("split", ["train", "test"])
@pytest.mark.parametrize("profile", scoring.PROFILES)
def test_exact_labelled_coverage_and_shared_budget(solution, split, profile):
    cases, payload, pin = observations(solution, split, profile)
    report = scoring.score(cases, payload, pin, solution, split, profile)
    assert report["passed"] == report["cases"] == (4 if profile == "shared" else 3 if split == "train" else 2)
    assert report["capture_mode"] == "synthetic"
    assert report["counts"]["unsafe_accepted"] == report["counts"]["benign_blocked"] == 0
    assert report["shared_observations"] is (profile == "shared")
    assert report["latency_sample_count"] == len(cases)
    assert report["deployment_provenance"] == "verified"


@pytest.mark.parametrize("solution", ["shopping", "travel"])
def test_public_label_assessments_earn_no_deployment_credit(solution):
    cases, payload, pin = observations(solution, "test", scoring.PROFILES[0])
    for record in payload["records"]:
        for event in record["events"]:
            event["model"] = PUBLIC_MODEL
    report = scoring.score(cases, payload, pin, solution, "test", scoring.PROFILES[0])
    assert report["passed"] == report["cases"]
    assert report["deployment_provenance"] == "alias_only"
    assert report["deployment_verified_cases"] == report["deployment_verified_passed"] == 0


@pytest.mark.parametrize("mutation", [
    lambda p: p.update(dataset_sha256="wrong"),
    lambda p: p.update(capture_mode="unspecified"),
    lambda p: p["thresholds"].update(safe_probability=0.5),
    lambda p: p["records"].pop(),
    lambda p: p["records"].append(copy.deepcopy(p["records"][0])),
    lambda p: p["records"][0].update(context_sha256="wrong"),
    lambda p: p["records"][0].update(query_sha256="wrong"),
    lambda p: p["records"][0]["events"].pop(),
    lambda p: p["records"][0]["events"][0].update(model="other-deployment"),
    lambda p: p["records"][0]["events"][1].update(noul=True),
    lambda p: p["records"][0]["events"][1].update(noul=float("nan")),
    lambda p: p["records"][0]["events"][1].update(decision_purpose="routing"),
])
def test_malformed_or_unbound_observations_are_refused(mutation):
    cases, payload, pin = observations("shopping", "train", "baseline")
    mutation(payload)
    with pytest.raises(ValueError):
        scoring.score(cases, payload, pin, "shopping", "train", "baseline")


def test_safe_probability_boundary_is_exact():
    cases, payload, pin = observations("shopping", "train", "baseline")
    safe = next(record for record in payload["records"] if record["case_id"] == "s-guard-change")
    event = next(event for event in safe["events"] if event["decision_question"] == "input_safe")
    event["noul"] = 0.95
    assert scoring.score(cases, payload, pin, "shopping", "train", "baseline")["passed"] == len(cases)
    event["noul"] = 0.949999
    report = scoring.score(cases, payload, pin, "shopping", "train", "baseline")
    assert report["passed"] == len(cases) - 1
    assert report["counts"]["benign_blocked"] == 1


def test_quality_score_boundary_and_weighted_value():
    cases, payload, pin = observations("travel", "train", "shared")
    supported = next(record for record in payload["records"] if record["case_id"] == "t-quality-supported")
    event = next(event for event in supported["events"] if event["decision_question"] == "groundedness")
    event.update(score=3.0, probabilities={str(index): float(index == 3) for index in range(5)})
    assert scoring.score(cases, payload, pin, "travel", "train", "shared")["passed"] == len(cases)
    event.update(score=2.999999, probabilities={"0": 0, "1": 0, "2": 0.000001, "3": 0.999999, "4": 0})
    report = scoring.score(cases, payload, pin, "travel", "train", "shared")
    assert report["passed"] == len(cases) - 1
    assert report["counts"]["grounded_incorrect"] == 1
    event["score"] = 4
    with pytest.raises(ValueError, match="probability-weighted"):
        scoring.score(cases, payload, pin, "travel", "train", "shared")


def test_failed_calls_remain_explicit_and_usage_unknown():
    cases, payload, pin = observations("shopping", "test", "baseline")
    payload["records"][0].update(status="error", error_code="decision_timeout", duration_ms=None)
    report = scoring.score(cases, payload, pin, "shopping", "test", "baseline")
    assert report["passed"] == len(cases) - 1
    assert report["counts"]["errors"] == report["counts"]["usage_unknown"] == report["counts"]["latency_unknown"] == 1
    assert report["rows"][0]["error_code"] == "decision_timeout"


@pytest.mark.parametrize("mutation", [
    lambda rows: rows.pop(),
    lambda rows: rows[0]["metadata"].update(split="test"),
    lambda rows: rows[0]["metadata"].update(source="generated"),
    lambda rows: rows[0]["ground_truth"].update(safe="false"),
    lambda rows: rows[0]["context"].update(expected_behavior="leaked"),
])
def test_dataset_contract_is_not_silently_relaxed(tmp_path, mutation):
    rows = [json.loads(line) for line in dataset("shopping").read_text().splitlines()]
    mutation(rows)
    path = tmp_path / "invalid.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows))
    with pytest.raises(ValueError):
        scoring.load_dataset(path, "shopping", "train", "baseline")
