import copy
import json

import pytest

from projects.incident_summaries.evaluate import (
    Case,
    FixtureCompletion,
    FixturePredictor,
    build_cases,
    evaluate,
    gate_failures,
    judge,
    main,
)
from projects.incident_summaries.evidence import gather_evidence, rule_summary
from projects.telemetry_validation.benchmark import LATE, Packet


def late_case() -> Case:
    packets = (Packet("imu", 1, 100_000_000, 190_000_000),)
    return Case(42, "late", packets, "incident", frozenset({LATE}))


def test_existing_benchmark_labels_gate_the_grounded_fixture():
    report = evaluate(build_cases(42, 1, max_sequences=12), FixturePredictor())
    assert [row["case"] for row in report["cases"]] == [
        "healthy", "sequence_dropout", "late_delivery", "duplicate_packet", "compound", "sparse",
    ]
    assert gate_failures(report) == []
    grounded = report["methods"]["grounded_model"]
    assert grounded["correct_abstentions"] == grounded["abstention_required"] == 1
    assert grounded["citation_count"] == grounded["correct_citation_count"] > 0
    assert grounded["mean_estimated_cost_usd_per_incident"] is None


def test_correct_reading_id_cannot_ground_an_incorrect_value():
    case = late_case()
    evidence = gather_evidence(case.packets)
    raw = rule_summary(evidence).model_dump(mode="json")
    raw["claims"][0]["max_delay_ns"] += 1
    result = judge(raw, evidence, case)
    assert result.schema_valid and result.exact_fault_types
    assert not result.valid_summary
    assert result.unsupported_claim_count == result.claim_count == 1
    assert result.correct_citation_count == 0 < result.citation_count


def test_duplicate_cited_assertion_does_not_increase_precision():
    case = late_case()
    evidence = gather_evidence(case.packets)
    raw = rule_summary(evidence).model_dump(mode="json")
    raw["claims"].append(copy.deepcopy(raw["claims"][0]))
    result = judge(raw, evidence, case)
    assert not result.valid_summary
    assert result.correct_citation_count == result.unsupported_claim_count == 1
    assert result.citation_count == result.claim_count == 2


def test_evaluation_does_not_send_labeled_cases_to_the_model():
    class Spy:
        def __init__(self):
            self.calls = []

        def complete(self, mode, packets, evidence=None):
            self.calls.append((mode, packets, evidence))
            packet_facts = gather_evidence(packets) if evidence is None else evidence
            return FixtureCompletion(rule_summary(packet_facts).model_dump(mode="json"), input_tokens=10)

    client = Spy()
    case = late_case()
    report = evaluate([case], client)
    first, second = client.calls
    assert first == ("plain", case.packets, None)
    assert second == ("grounded", (), gather_evidence(case.packets))
    assert report["methods"]["grounded_model"]["mean_estimated_cost_usd_per_incident"] is None
    assert report["methods"]["grounded_model"]["mean_input_tokens"] == 10


def test_gate_rejects_plausible_fault_labels_with_fabricated_references(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["evaluate", "--seeds", "1", "--max-sequences", "12", "--gate", "--negative-control"])
    assert main() == 1
    report = json.loads(capsys.readouterr().out)
    grounded = report["methods"]["grounded_model"]
    assert grounded["fault_type_accuracy"] == 1.0
    assert grounded["citation_precision"] < 1.0
    assert grounded["unsupported_claim_rate"] > 0.0
    assert grounded["needs_fallback"] == 4
    assert report["quality_gate"]["passed"] is False


def test_estimated_incident_cost_needs_complete_usage_coverage():
    class Meter:
        def complete(self, mode, packets, evidence=None):
            packet_facts = gather_evidence(packets) if evidence is None else evidence
            return FixtureCompletion(
                rule_summary(packet_facts).model_dump(mode="json"),
                input_tokens=100, output_tokens=20,
                estimated_cost_usd=0.00012 if mode == "grounded" else None,
            )

    scores = evaluate([late_case()], Meter())["methods"]
    assert scores["grounded_model"]["mean_estimated_cost_usd_per_incident"] == 0.00012
    assert scores["grounded_model"]["incident_cost_coverage_cases"] == 1
    assert scores["plain_model"]["mean_estimated_cost_usd_per_incident"] is None
    assert scores["plain_model"]["incident_cost_coverage_cases"] == 0


def test_local_evaluation_rejects_an_external_endpoint(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["evaluate", "--mode", "local", "--model", "test", "--endpoint", "https://example.com/v1"])
    with pytest.raises(SystemExit) as raised:
        main()
    assert raised.value.code == 2
    assert "loopback model endpoint" in capsys.readouterr().err
