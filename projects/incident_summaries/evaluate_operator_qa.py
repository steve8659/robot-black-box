"""Compare model routing and deterministic fallback on one reproducible recording."""

from argparse import ArgumentParser
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from os import fsync
from pathlib import Path
from typing import TextIO

from robot_black_box.models import Recording

from .operator_qa import Answer, LocalModelRouter, Query, RecordingEvidence, Window, answer_payload, answer_question


@dataclass(frozen=True)
class Case:
    question: str
    query: Query | None
    kinds: tuple[str, ...]
    window: Window | None = None
    question_value: tuple[str, int] | None = None


CASES = (
    Case("Could I still see the rover changing where it was while the inertial sensor went quiet?",
         Query("gap_motion", "imu"), ("gap", "displacement")),
    Case("Which stretches of inertial telemetry are absent from the log?", Query("gaps", "imu"), ("gap",)),
    Case("Did the wheels spin at about the same rate from 5 to 7 seconds?",
         Query("wheels", "all"), ("wheel_comparison",), Window(5_000_000_000, 7_000_000_000)),
    Case("Give me the net displacement from 5 to 7 seconds.", Query("move", "pose"), ("displacement",),
         Window(5_000_000_000, 7_000_000_000)),
    Case("What caused the IMU to stop reporting?", None, ()),
    Case("What is the later of the two times bracketing the inertial silence?", Query("gaps", "imu"), ("gap",),
         question_value=("after_ns", 5_500_000_000)),
)


def matches(case: Case, answer: Answer) -> bool:
    if case.query is None:
        return answer.status == "abstained" and not answer.facts
    return (answer.status == "answered" and answer.query == case.query
            and tuple(fact.kind for fact in answer.facts) == case.kinds
            and (case.window is None or answer.window == case.window)
            and all(fact.citation_ids for fact in answer.facts)
            and all(dict(fact.values)["count"] == 15 for fact in answer.facts if fact.kind == "gap")
            and all(dict(fact.values)["net_displacement_m"] > 0
                    for fact in answer.facts if fact.kind == "displacement")
            and (case.question_value is None
                 or any(case.question_value in fact.values for fact in answer.facts)))


def _checkpoint(stream: TextIO | None, value: dict) -> None:
    if stream is not None:
        stream.write(json.dumps(value, allow_nan=False, separators=(",", ":")) + "\n")
        stream.flush()
        fsync(stream.fileno())


def run_evaluation(router: LocalModelRouter, progress: TextIO | None = None) -> dict:
    from robot_black_box.simulator import simulate

    recording = simulate("operator-qa-demo", 42, drop_imu=True)
    recording_digest = sha256(json.dumps(recording, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())
    index = RecordingEvidence(Recording.model_validate(recording))
    recording_metadata = {"run_id": index.recording.run_id, "seed": index.recording.seed,
                          "imu_dropout_sequences": [40, 54], "sha256": recording_digest.hexdigest()}
    _checkpoint(progress, {"record": "manifest", "recording": recording_metadata,
                           "cases": [asdict(case) for case in CASES],
                           "model": router.model, "timeout_seconds": router.timeout})
    rows = []
    for ordinal, case in enumerate(CASES, start=1):
        baseline, _ = answer_question(index, case.question)
        answer, attempt = answer_question(index, case.question, router)
        row = {"case": asdict(case), "rules_only_matches": matches(case, baseline),
               "with_model_matches": matches(case, answer), "answer": answer_payload(answer, index),
               "model_attempt": asdict(attempt) if attempt else None}
        rows.append(row)
        _checkpoint(progress, {"record": "case", "ordinal": ordinal, "row": row})
    return {
        "recording": recording_metadata,
        "cases": rows,
        "totals": {"rules_only_matches": sum(row["rules_only_matches"] for row in rows),
                   "with_model_matches": sum(row["with_model_matches"] for row in rows),
                   "model_routed_matches": sum(row["with_model_matches"] and row["answer"]["source"] == "model_routed"
                                               for row in rows),
                   "model_only_improvements": sum(row["with_model_matches"] and not row["rules_only_matches"]
                                                  for row in rows)},
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--model-endpoint", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--progress", type=Path, help="write the manifest and each completed case to a new JSONL file")
    args = parser.parse_args()
    if args.output.exists() or (args.progress and args.progress.resolve() == args.output.resolve()):
        parser.error("output must be a new path distinct from the progress checkpoint")
    with ExitStack() as context:
        progress = context.enter_context(args.progress.open("x", encoding="utf-8")) if args.progress else None
        report = run_evaluation(LocalModelRouter(args.model_endpoint, args.model, timeout=args.timeout), progress)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, allow_nan=False, indent=2)
        output.write("\n")
    print(json.dumps(report["totals"], indent=2))


if __name__ == "__main__":
    main()
