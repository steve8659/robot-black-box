"""Re-score the published operator Q&A corpus against the current scope policy, offline."""

from argparse import ArgumentParser
from dataclasses import asdict, dataclass
import gzip
import json
from pathlib import Path

from robot_black_box.models import Recording

from .evaluate_operator_qa_expanded import DATA, ROOT, digest, document, match, write_new
from .operator_qa import (
    MAX_MODEL_BYTES,
    ModelAttempt,
    RecordingEvidence,
    answer_question,
    decode_model_response,
    query_request,
)


LOCK_SHA256 = "f45892024fc62197d4316e64e545a62855b918e709d2141950c08bd9d81fe4f8"
ARCHIVE_SHA256 = "3aa87c4fe4c4dea1baf09074395a16bd38fbd8bf3a56051fb08d8b19944ba5ac"
ARCHIVE_PATH = DATA / "results-qwen25-7b.json"
POLICY_SOURCE = "projects/incident_summaries/operator_qa.py"


def _verified_bytes(path: Path, expected_sha256: str) -> bytes:
    contents = path.read_bytes()
    if digest(contents) != expected_sha256:
        raise ValueError(f"benchmark checksum mismatch: {path.name}")
    return contents


def load_replay_corpus() -> tuple[dict, list[dict], dict[str, dict]]:
    """Load the original corpus while allowing only the production Q&A module to change."""
    manifest = json.loads(_verified_bytes(DATA / "manifest.json", LOCK_SHA256))
    protocol = json.loads(_verified_bytes(DATA / "protocol.json", manifest["protocol_sha256"]))
    for name, checksum in protocol["frozen_file_sha256"].items():
        if name != POLICY_SOURCE:
            _verified_bytes(ROOT / name, checksum)
    _verified_bytes(Path(__file__).with_name("evaluate_operator_qa_expanded.py"), manifest["scorer_sha256"])
    _verified_bytes(Path(__file__).with_name("qa_expanded_cases.py"), manifest["authoring_source_sha256"])
    questions = json.loads(_verified_bytes(DATA / "questions.json", manifest["questions_file_sha256"]))
    captures = json.loads(gzip.decompress(_verified_bytes(DATA / "recordings.json.gz", manifest["recordings_file_sha256"])))
    return manifest, questions, captures


@dataclass(frozen=True)
class _ArchivedRouter:
    model: str
    attempt: dict | None

    def route(self, question: str) -> ModelAttempt:
        attempt = self.attempt
        if attempt is None:
            raise ValueError("current policy requested a model response that was never recorded")
        request = query_request(self.model, question)
        if request != attempt["request"]:
            raise ValueError("the current model request differs from the archived request")
        body = attempt["response_utf8"]
        if body is None:
            raise ValueError("the historical attempt did not archive a response body")
        raw = body.encode("utf-8")
        if len(raw) > MAX_MODEL_BYTES or digest(raw) != attempt["response_sha256"]:
            raise ValueError("the archived model response does not match its checksum or size limit")
        status = attempt["http_status"]
        selection, error = decode_model_response(status, body)
        if (asdict(selection) if selection else None) != attempt["selection"] or error != attempt["error"]:
            raise ValueError("the current response decoder differs from the archived route")
        return ModelAttempt(selection, error, request, status, body, attempt["latency_ms"])


def replay(archive_path: Path = ARCHIVE_PATH) -> dict:
    """Compare current rules and archived model routes with the published case outcomes."""
    _, questions, captures = load_replay_corpus()
    archive = json.loads(_verified_bytes(archive_path, ARCHIVE_SHA256))
    if archive["lock_sha256"] != LOCK_SHA256:
        raise ValueError("the archived evaluation refers to a different lock")
    indices = {name: RecordingEvidence(Recording.model_validate(capture)) for name, capture in captures.items()}
    cases = []
    for question, previous in zip(questions, archive["cases"], strict=True):
        if previous["case_sha256"] != question["sha256"] or previous["id"] != question["id"]:
            raise ValueError("the archived result does not belong to the locked case")
        index = indices[question["recording"]]
        rules, _ = answer_question(index, question["question"])
        router = _ArchivedRouter(archive["profile"]["model"], previous["model_attempt"])
        assisted, attempt = answer_question(index, question["question"], router)
        answers = {"rules_only": rules, "with_model": assisted}
        row = {
            "id": question["id"], "split": question["split"], "recording": question["recording"],
            "question": question["question"], "oracle_status": question["oracle"]["status"],
            "used_archived_response": attempt is not None,
        }
        for name, answer in answers.items():
            correct, reason = match(question, answer, index)
            row[name] = {"original_correct": previous[name]["correct"], "correct": correct, "reason": reason,
                         "status": answer.status, "source": answer.source}
        cases.append(row)

    splits = {}
    for split in ("heldout", "development", "all"):
        selected = [row for row in cases if row["split"] == split or split == "all"]
        splits[split] = {
            "questions": len(selected),
            "archived_responses_used": sum(row["used_archived_response"] for row in selected),
            **{name: {"original_correct": sum(row[name]["original_correct"] for row in selected),
                      "replay_correct": sum(row[name]["correct"] for row in selected)}
               for name in ("rules_only", "with_model")},
        }
    return {
        "evaluation": "retrospective regression on the original inspected corpus",
        "lock_sha256": LOCK_SHA256,
        "archived_report_sha256": ARCHIVE_SHA256,
        "current_policy_sha256": digest((ROOT / POLICY_SOURCE).read_bytes()),
        "archived_model": archive["profile"]["model"],
        "new_inference_requests": 0,
        "totals": splits,
        "cases": cases,
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ARCHIVE_PATH)
    parser.add_argument("--output", required=True, type=Path, help="write a new regression report")
    args = parser.parse_args()
    try:
        report = replay(args.archive)
        write_new(args.output, document(report))
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(report["totals"], indent=2))


if __name__ == "__main__":
    main()
