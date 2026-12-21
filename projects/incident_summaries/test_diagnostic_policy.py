import pytest

from projects.incident_summaries.diagnostic_cases import iter_cases
from projects.incident_summaries.diagnostic_model import Selection
from projects.incident_summaries.diagnostic_policy import render_diagnosis, safe_rule_selection, validate_diagnosis


def test_policy_renders_source_readings_for_a_cross_signal_disagreement():
    case = next(case for case in iter_cases("dev") if case.family == "traction_or_pose_disagreement")
    observations = case.prompt_evidence()
    selection = safe_rule_selection(observations)
    assert selection == Selection("traction_or_pose_disagreement", ("C", "L", "R", "P"))
    result = render_diagnosis(selection, observations)
    assert result["window_ms"] == list(case.window_ms)
    assert {item["signal"] for item in result["evidence"]} == {"motor", "wheel_left", "wheel_right", "pose"}
    assert all(item["source_ids"] for item in result["evidence"])


def test_policy_rejects_an_unsupported_explanation_and_incomplete_or_invented_citations():
    case = next(case for case in iter_cases("dev") if case.family == "normal_motion")
    observations = case.prompt_evidence()
    with pytest.raises(ValueError, match="unsupported_assessment"):
        validate_diagnosis(Selection("low_drive_response", ("C", "L", "R", "P")), observations)
    with pytest.raises(ValueError, match="unknown_or_duplicate_citations"):
        validate_diagnosis(Selection("normal_motion", ("C", "L", "R", "P", "Z")), observations)
    with pytest.raises(ValueError, match="missing_supporting_citations"):
        validate_diagnosis(Selection("normal_motion", ("C", "P")), observations)
