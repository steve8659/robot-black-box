from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json

from projects.incident_summaries.diagnostic_evaluate import canonical, manifest
from projects.incident_summaries.fresh_diagnostic_cases import PROTOCOL_PATH, iter_fresh_cases
from projects.incident_summaries.fresh_diagnostic_trial import LOCK_PATH, RESULT_PATH, ROOT, read_locked_cases


def test_frozen_inputs_and_corpus_match_the_committed_lock():
    protocol = json.loads(PROTOCOL_PATH.read_text(encoding="utf-8"))
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    assert lock["protocol_sha256"] == sha256(PROTOCOL_PATH.read_bytes()).hexdigest()
    assert lock["generator_sha256"] == sha256((ROOT / "fresh_diagnostic_cases.py").read_bytes()).hexdigest()
    for name, expected in protocol["frozen_file_sha256"].items():
        assert sha256((ROOT / name).read_bytes()).hexdigest() == expected

    cases = read_locked_cases(LOCK_PATH)
    assert len(cases) == len({case.case_id for case in cases}) == 40
    assert Counter(case.expected.assessment for case in cases) == lock["assessment_counts"]
    assert sorted(lock["assessment_counts"].values()) == [5] * 8
    assert manifest(cases) == lock["case_manifest"]
    assert LOCK_PATH.with_name("corpus.jsonl").read_text(encoding="utf-8").splitlines() == [
        canonical(asdict(case)) for case in cases
    ]


def test_citations_and_raw_rule_results_are_traceable_without_rerunning_rules():
    cases = tuple(iter_fresh_cases())
    for case in cases:
        observed_ids = {row.id for row in case.signals}
        evidence_ids = {fact.id for fact in case.evidence}
        assert all(set(fact.source_ids) <= observed_ids for fact in case.evidence)
        assert all(set(ids) <= evidence_ids for ids in case.expected.support_any)
        assert set(case.prompt_evidence()) == {"window_ms", "columns", "facts"}

    report = json.loads(RESULT_PATH.read_text(encoding="utf-8"))
    assert report["lock_sha256"] == sha256(LOCK_PATH.read_bytes()).hexdigest()
    assert [item["id"] for item in report["cases"]] == [case.case_id for case in cases]
    outcomes = [row["methods"]["cross_signal_rules"] for row in report["cases"]]
    assert sum(row["strict_oracle_match"] and row["evidence_validated"] for row in outcomes) == 26
