from dataclasses import asdict, replace
import json

import pytest

from projects.incident_summaries.diagnostic_cases import ASSESSMENTS, DiagnosticCase, DiagnosticTruth, ObservedFact
from projects.incident_summaries.diagnostic_evaluate import grade, manifest, metrics, score
from projects.incident_summaries.diagnostic_model import (
    DiagnosticClient, DiagnosticCompletion, decode_selection, openai_request,
)


def low_response_case() -> DiagnosticCase:
    observations = (
        ObservedFact("C", "motor", "active", "4.0,4.0", "rad/s", ("C1", "C9")),
        ObservedFact("L", "wheel_left", "slow", "0.5", "rad/s", ("L1", "L9")),
        ObservedFact("R", "wheel_right", "slow", "0.4", "rad/s", ("R1", "R9")),
        ObservedFact("P", "pose", "stationary", "0.04", "m/s", ("P1", "P9")),
    )
    return DiagnosticCase("dev-99", "dev", "injected_encoder_scale", (), (), observations, (100, 900),
                          DiagnosticTruth("low_drive_response", (("C", "L", "R", "P"),), "secret mechanism"))


def completion(value, error=None) -> DiagnosticCompletion:
    return DiagnosticCompletion(value, error, 200, 16, 12.5)


def test_prompt_excludes_case_identity_labels_and_source_reading_ids():
    case = low_response_case()
    request = openai_request("local-model", ASSESSMENTS, case.prompt_evidence(), 40)
    observed = json.loads(request["messages"][1]["content"])
    assert observed["facts"][0] == ["C", "motor", "active", "4.0,4.0", "rad/s"]
    assert set(observed) == {"window_ms", "facts"}
    assert "dev-99" not in str(request)
    assert "secret mechanism" not in str(request)
    assert manifest((case,)) != manifest((replace(case, case_id="dev-98"),))


def test_bad_assessment_and_bad_evidence_are_distinguished():
    case = low_response_case()
    incorrect = grade(case, completion({"a": "pose", "c": "CLRP"}))
    assert incorrect["errors"] == ["not_evidence_validated", "wrong_assessment"]
    assert incorrect["policy_rejection"] == "unsupported_assessment"
    missing = grade(case, completion({"a": "low", "c": "CLX"}))
    assert missing["assessment_correct"] and not missing["strict_oracle_match"]
    assert "unknown_citations" in missing["errors"] and "missing_required_citations" in missing["errors"]
    assert missing["citations_matched"] == 2


def test_aggregate_latency_includes_timeouts_and_missing_outputs():
    case = low_response_case()
    outcomes = [grade(case, completion({"a": "low", "c": "CLRP"})),
                grade(case, DiagnosticCompletion(None, "timeout", None, None, 30_000))]
    stats = metrics(outcomes)
    assert stats["cases"] == 2 and stats["safe_exact_matches"] == 1
    assert stats["p95_latency_ms"] == 30_000 and stats["input_token_reports"] == 1
    assert stats["failure_counts"] == {"timeout": 1}


def test_wire_allows_no_model_generated_values_or_duplicate_references():
    with pytest.raises(ValueError, match="invalid_schema"):
        decode_selection({"a": "low", "c": "CLRP", "value": 500}, ASSESSMENTS)
    with pytest.raises(ValueError, match="duplicate_citations"):
        decode_selection({"a": "low", "c": "CLLP"}, ASSESSMENTS)
    with pytest.raises(ValueError, match="loopback"):
        DiagnosticClient("https://example.com/v1", "external-model")


def test_all_case_report_keeps_heldout_model_scores_out_of_development():
    dev = low_response_case()
    heldout = replace(dev, case_id="heldout-99", split="heldout")
    checkpoint = {
        "manifest": manifest((heldout,)),
        "requests_in_flight_per_model": 1,
        "models": {"model": {
            "model": "test-model", "timeout_s": 30, "max_tokens": 40,
            "by_case": {heldout.case_id: asdict(completion({"a": "low", "c": "CLRP"}))},
        }},
    }
    report = score((dev, heldout), checkpoint)
    assert report["manifest"]["cases"] == manifest((dev, heldout))["cases"]
    assert "model" not in report["metrics"]["dev"]
    assert report["metrics"]["heldout"]["model"]["safe_exact_matches"] == 1
    assert report["paired_against_cross_signal_rules"]["heldout"]["model"]["both_correct"] == [heldout.case_id]
