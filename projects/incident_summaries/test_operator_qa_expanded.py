from dataclasses import replace

from robot_black_box.models import Recording

from projects.incident_summaries.evaluate_operator_qa_expanded import match
from projects.incident_summaries.operator_qa import RecordingEvidence, answer_question
from projects.incident_summaries.replay_operator_qa import load_replay_corpus, replay


def test_locked_questions_split_by_recording():
    manifest, bank, captures = load_replay_corpus()
    assert manifest["split_counts"] == {"development": 6, "heldout": 30}
    assert len(captures) == 6
    assert len({row["recording"] for row in bank if row["split"] == "heldout"}) == 5
    assert {row["recording"] for row in bank if row["split"] == "development"}.isdisjoint(
        row["recording"] for row in bank if row["split"] == "heldout"
    )
    assert all(any(case["recording"] == name for case in bank) for name in captures)


def test_oracle_rejects_citation_from_wrong_source_row():
    _, bank, captures = load_replay_corpus()
    case = next(row for row in bank if row["id"] == "qa-10")
    index = RecordingEvidence(Recording.model_validate(captures[case["recording"]]))
    answer, _ = answer_question(index, case["question"])
    assert match(case, answer, index) == (True, "correct_cited_answer")
    fact = answer.facts[0]
    modified = replace(answer, facts=(replace(fact, citation_ids=tuple(reversed(fact.citation_ids))),))
    assert match(case, modified, index) == (False, "wrong_or_incomplete_citations")


def test_replay_corrects_only_the_forecast_miss_without_new_inference():
    report = replay()
    changed_scores = {
        (row["id"], mode) for row in report["cases"] for mode in ("rules_only", "with_model")
        if row[mode]["correct"] != row[mode]["original_correct"]
    }
    assert changed_scores == {("qa-24", "rules_only"), ("qa-24", "with_model")}
    forecast = next(row for row in report["cases"] if row["id"] == "qa-24")
    assert not forecast["used_archived_response"]
    assert report["new_inference_requests"] == 0
    assert report["totals"]["heldout"] == {
        "questions": 30,
        "archived_responses_used": 27,
        "rules_only": {"original_correct": 19, "replay_correct": 20},
        "with_model": {"original_correct": 28, "replay_correct": 29},
    }
