"""Ensure resuming the local evaluation never resends a recorded timeout."""

from hashlib import sha256
import json
import sys

import pytest

from projects.incident_summaries import diagnostic_stronger_eval as runner
from projects.incident_summaries.diagnostic_cases import DiagnosticCase, DiagnosticTruth
from projects.incident_summaries.diagnostic_evaluate import manifest
from projects.incident_summaries.diagnostic_model import DiagnosticCompletion


def test_resume_reuses_timeout_and_rejects_changed_plan(tmp_path, monkeypatch):
    cases = tuple(DiagnosticCase(f"fixture-{i}", "heldout", "fixture", (), (), (), (0, 100),
                                 DiagnosticTruth("insufficient_evidence", ((),), "test fixture"))
                  for i in (1, 2))
    frozen = manifest(cases)
    lock = tmp_path / "case-lock.json"
    output = tmp_path / "model-run"
    lock.write_text(json.dumps({"case_manifest": frozen}))
    (tmp_path / "rule-results.json").write_text(json.dumps({
        "lock_sha256": sha256(lock.read_bytes()).hexdigest(), "manifest": frozen,
        "cases": [{"id": case.case_id, "methods": {"cross_signal_rules": {
            "assessment_correct": True, "strict_oracle_match": True, "evidence_validated": True,
        }}} for case in cases],
    }))
    model_calls = []

    def simulated_timeout(self, assessments, observed, *, capture_response):
        model_calls.append(self.model)
        return DiagnosticCompletion(None, "timeout", None, None, 120_000.0)

    monkeypatch.setattr(runner, "read_locked_cases", lambda _: cases)
    monkeypatch.setattr(runner.ArchivingDiagnosticClient, "complete", simulated_timeout)

    def run(*flags):
        monkeypatch.setattr(sys, "argv", ["evaluate", "--lock", str(lock), "--output-dir", str(output),
                                         "--model", "fixture-model", "--max-new-cases", "1", *flags])
        runner.main()

    run()
    first = (output / "raw" / "fixture-1.json").read_bytes()
    assert len(model_calls) == 1
    assert not (output / "scores.json").exists()

    with pytest.raises(SystemExit):
        run("--resume", "--max-tokens", "41")
    assert len(model_calls) == 1

    run("--resume")
    assert len(model_calls) == 2
    assert (output / "raw" / "fixture-1.json").read_bytes() == first
    final = json.loads((output / "scores.json").read_text())
    assert final["metrics"]["cases"] == 2
    assert final["metrics"]["failure_counts"] == {"timeout": 2}
