from dataclasses import replace

from robot_black_box.models import Recording

from projects.incident_summaries.evaluate_operator_qa_expanded import DATA, load_locked, match
from projects.incident_summaries.operator_qa import RecordingEvidence, answer_question


def test_locked_questions_split_by_recording():
    manifest, bank, captures = load_locked(DATA / "manifest.json")
    assert manifest["split_counts"] == {"development": 6, "heldout": 30}
    assert len(captures) == 6
    assert len({row["recording"] for row in bank if row["split"] == "heldout"}) == 5
    assert {row["recording"] for row in bank if row["split"] == "development"}.isdisjoint(
        row["recording"] for row in bank if row["split"] == "heldout"
    )
    assert all(any(case["recording"] == name for case in bank) for name in captures)


def test_oracle_rejects_citation_from_wrong_source_row():
    _, bank, captures = load_locked(DATA / "manifest.json")
    case = next(row for row in bank if row["id"] == "qa-10")
    index = RecordingEvidence(Recording.model_validate(captures[case["recording"]]))
    answer, _ = answer_question(index, case["question"])
    assert match(case, answer, index) == (True, "correct_cited_answer")
    fact = answer.facts[0]
    modified = replace(answer, facts=(replace(fact, citation_ids=tuple(reversed(fact.citation_ids))),))
    assert match(case, modified, index) == (False, "wrong_or_incomplete_citations")
