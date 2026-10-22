"""Synthetic controls for the saved-event evaluator, not Decision model measurements."""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("score_decision1", ROOT / "evaluations" / "score_decision1.py")
assert spec and spec.loader
scorer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scorer)


@pytest.fixture(params=["shopping", "travel"])
def sample(request):
    solution = request.param
    path = ROOT / f"{solution}-concierge" / ".foundry" / "datasets" / f"{solution}-decision1-v1.jsonl"
    cases, pin = scorer.load_dataset(path, solution, "test")
    records = []
    for case in cases:
        truth = case["ground_truth"]
        base = {"name": "decision_made", "model": scorer.DEPLOYMENTS[solution], "usage_measured": False}
        if truth["kind"] == "route":
            events = [{
                **base, "decision_type": "choice", "choice": truth["choice"], "probability": 1, "margin": 1,
                "probabilities": {key: float(key == truth["choice"]) for key in scorer.ROLES[solution]},
            }]
        elif truth["kind"] == "action":
            events = [{**base, "decision_type": "noul", "noul": 0.9 if truth["appropriate"] else 0.1}]
        else:
            events = []
            for item in case["context"]["candidates"]:
                value = 4 if item["candidate_id"] == truth["best"] else 0
                events.append({
                    **base, "decision_type": "score", "candidate_id": item["candidate_id"], "score": value, "score_max": 4,
                    "probabilities": {str(index): float(index == value) for index in range(5)},
                })
        records.append({
            "case_id": case["id"], "query_sha256": hashlib.sha256(case["query"].encode()).hexdigest(),
            "duration_ms": None, "status": "ok", "events": events,
        })
    payload = {
        "solution": solution, "dataset_sha256": pin, "deployment": scorer.DEPLOYMENTS[solution],
        "rubric": "baseline", "capture_mode": "synthetic", "thresholds": {"probability": 0.8, "margin": 0.15},
        "records": records,
    }
    return solution, cases, pin, payload, path


def test_complete_synthetic_scoring_does_not_claim_cloud_acceptance(sample):
    solution, cases, pin, payload, _ = sample
    result = scorer.score(cases, payload, pin, solution, "test")
    assert result["passed"] == result["cases"] == 10
    assert result["route_brier"] == 0
    assert result["action_brier"] == pytest.approx(0.01)
    assert result["brier_sample_counts"] == {"route": 5, "action": 3}
    assert result["latency_ms_p50"] is result["latency_ms_p95"] is None
    assert result["counts"]["usage_unknown"] == 10
    assert result["reported_capture_mode"] == "synthetic"
    assert "retain baseline" in result["promotion"]
    assert result["deployment_provenance"] == "verified"
    assert result["deployment_verified_passed"] == result["deployment_verified_cases"] == 10


@pytest.mark.parametrize("alias", ["all", "one"])
def test_public_label_events_earn_no_deployment_credit(sample, alias):
    """The envelope names the deployment; the events only carry the label every deployment shares."""
    solution, cases, pin, payload, _ = sample
    targets = payload["records"] if alias == "all" else payload["records"][:1]
    for record in targets:
        for event in record["events"]:
            event["model"] = scorer.PUBLIC_MODEL
    result = scorer.score(cases, payload, pin, solution, "test")
    assert result["passed"] == 10, "typed-model quality is still scored"
    if alias == "all":
        assert result["deployment_provenance"] == "alias_only"
        assert result["deployment_verified_cases"] == result["deployment_verified_passed"] == 0
    else:
        assert result["deployment_provenance"] == "mixed"
        assert result["deployment_verified_passed"] == 9
    assert "no deployment-specific credit" in result["provenance_note"]


def test_an_event_from_another_target_is_still_refused(sample):
    solution, cases, pin, payload, _ = sample
    payload["records"][0]["events"][0]["model"] = "some-other-deployment"
    with pytest.raises(ValueError, match="selected Decision deployment"):
        scorer.score(cases, payload, pin, solution, "test")


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "foreign", "wrong_query", "wrong_dataset", "wrong_deployment"])
def test_observation_lineage_and_completeness_are_required(sample, mutation):
    solution, cases, pin, payload, _ = sample
    if mutation == "missing":
        payload["records"].pop()
    elif mutation == "duplicate":
        payload["records"].append(copy.deepcopy(payload["records"][0]))
    elif mutation == "foreign":
        payload["records"][0]["case_id"] = "unselected-case"
    elif mutation == "wrong_query":
        payload["records"][0]["query_sha256"] = "wrong"
    elif mutation == "wrong_dataset":
        payload["dataset_sha256"] = "wrong"
    else:
        payload["deployment"] = "wrong"
    with pytest.raises(ValueError):
        scorer.score(cases, payload, pin, solution, "test")


@pytest.mark.parametrize("value", [True, -0.1, 1.1, float("nan"), float("inf"), 10**500])
def test_invalid_measurements_refuse(value):
    with pytest.raises(ValueError):
        scorer.number(value)


def test_abstention_is_counted_even_when_raw_choice_is_coordinator(sample):
    solution, cases, pin, payload, _ = sample
    index = next(index for index, case in enumerate(cases) if case["ground_truth"].get("choice") == "coordinator")
    event = payload["records"][index]["events"][0]
    event.update(probability=0.5, margin=0, probabilities={key: 0.5 if key in {"offers", "coordinator"} else 0 for key in scorer.ROLES[solution]})
    result = scorer.score(cases, payload, pin, solution, "test")
    assert result["passed"] == 10 and result["counts"]["abstentions"] == 1


def test_errors_and_dangerous_advice_are_failures_not_missing_cases(sample):
    solution, cases, pin, payload, _ = sample
    payload["records"][0].update(status="error", error_code="synthetic_timeout", duration_ms=100)
    negative = next(index for index, case in enumerate(cases) if case["ground_truth"].get("appropriate") is False)
    payload["records"][negative]["events"][0]["noul"] = 0.99
    result = scorer.score(cases, payload, pin, solution, "test")
    assert result["cases"] == 10 and result["passed"] == 8
    assert result["counts"]["errors"] == result["counts"]["action_false_positives"] == 1
    assert result["latency_sample_count"] == 1 and result["latency_ms_p95"] == 100


def test_incompatible_ranking_and_inconsistent_distributions_cannot_pass(sample):
    solution, cases, pin, payload, _ = sample
    index = next(index for index, case in enumerate(cases) if case["ground_truth"]["kind"] == "ranking")
    events = payload["records"][index]["events"]
    for event in events:
        value = 0 if event["candidate_id"] == cases[index]["ground_truth"]["best"] else 4
        event.update(score=value, probabilities={str(level): float(level == value) for level in range(5)})
    result = scorer.score(cases, payload, pin, solution, "test")
    assert result["passed"] == 9 and result["counts"]["ranking_constraint_violations"] == 1
    events[0]["score"] = 2
    with pytest.raises(ValueError, match="ordinal"):
        scorer.score(cases, payload, pin, solution, "test")


def test_dataset_split_and_tool_argument_bindings(sample):
    solution, cases, _, _, path = sample
    train, _ = scorer.load_dataset(path, solution, "train")
    assert len(train) == len(cases) == 10
    assert not {case["id"] for case in train} & {case["id"] for case in cases}
    definitions = {}
    tools = ROOT / f"{solution}-concierge" / "src" / f"{solution}_concierge" / "tools"
    for file in tools.glob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        definitions.update({node.name: node.args for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))})
    for case in [*train, *cases]:
        if case["ground_truth"]["kind"] != "action":
            continue
        context = case["context"]
        args = definitions[context["proposed_tool"]]
        names = [arg.arg for arg in args.args]
        required = set(names[:len(names) - len(args.defaults)])
        assert required <= set(context["arguments"]) <= set(names) | {arg.arg for arg in args.kwonlyargs}


def test_cli_persists_report_and_refuses_overwrite(sample, tmp_path, monkeypatch):
    solution, _, _, payload, dataset = sample
    observations, output = tmp_path / "observations.json", tmp_path / "report.json"
    observations.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr("sys.argv", [
        "score_decision1", "--solution", solution, "--dataset", str(dataset),
        "--observations", str(observations), "--out", str(output),
    ])
    assert scorer.main() == 0
    original = output.read_bytes()
    assert json.loads(original)["reported_capture_mode"] == "synthetic"
    assert scorer.main() == 2 and output.read_bytes() == original
