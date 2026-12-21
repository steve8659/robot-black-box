"""Repeat only recorded diagnostic timeouts with a longer transport deadline."""

from argparse import ArgumentParser
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from .diagnostic_archive import ArchivingDiagnosticClient, collect_archive
from .diagnostic_cases import ASSESSMENTS, DiagnosticCase
from .diagnostic_evaluate import digest, grade, metrics, write_json
from .diagnostic_model import openai_request
from .fresh_diagnostic_trial import read_locked_cases


def file_digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def read_original(archive_path: Path, score_path: Path, cases: tuple[DiagnosticCase, ...],
                  lock_path: Path) -> tuple[dict, dict]:
    report = json.loads(score_path.read_text(encoding="utf-8"))
    records = [json.loads(row) for row in archive_path.read_text(encoding="utf-8").splitlines()]
    by_id = {row["case_id"]: row for row in records}
    if (len(records) != len(by_id) or len(records) != len(cases)
            or report["raw_response_ledger_sha256"] != file_digest(archive_path)
            or report["lock_sha256"] != file_digest(lock_path)):
        raise ValueError("original report or ledger does not match the locked trial")
    for case in cases:
        row = by_id[case.case_id]
        request = openai_request(report["model"], ASSESSMENTS, case.prompt_evidence(), report["max_tokens"])
        request_bytes = json.dumps(request, separators=(",", ":"), allow_nan=False).encode()
        if (row["model"] != report["model"] or row["case_sha256"] != digest(asdict(case))
                or row["request_sha256"] != sha256(request_bytes).hexdigest()):
            raise ValueError(f"original request or evidence changed for {case.case_id}")
    return report, by_id


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--original-ledger", type=Path, required=True)
    parser.add_argument("--original-scores", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--endpoint", default="http://127.0.0.1:18767/v1")
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--max-new-cases", type=int, default=12)
    parser.add_argument("--parallelism", type=int, choices=range(1, 5), default=4)
    args = parser.parse_args()
    cases = read_locked_cases(args.lock)
    original, by_id = read_original(args.original_ledger, args.original_scores, cases, args.lock)
    old_deadline = original["timeout_s"]
    if not old_deadline < args.timeout <= 300:
        parser.error("retry deadline must exceed the original deadline and be at most 300 seconds")
    if args.max_new_cases < 1:
        parser.error("--max-new-cases must be positive")
    retry_cases = tuple(case for case in cases if by_id[case.case_id]["completion"]["error"] == "timeout")
    plan = {"trial_lock_sha256": file_digest(args.lock),
            "original_ledger_sha256": file_digest(args.original_ledger),
            "original_timeout_s": old_deadline, "followup_timeout_s": args.timeout,
            "max_output_tokens": original["max_tokens"], "parallelism": args.parallelism,
            "model": original["model"], "case_ids": [case.case_id for case in retry_cases]}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    plan_file = args.output_dir / "plan.json"
    if plan_file.exists():
        if json.loads(plan_file.read_text(encoding="utf-8")) != plan:
            parser.error("follow-up plan has changed")
    else:
        write_json(plan_file, plan)

    client = ArchivingDiagnosticClient(args.endpoint, original["model"], archive_dir=args.output_dir / "raw",
                                       max_tokens=original["max_tokens"])
    # Extend the socket deadline for this benchmark only. The production client,
    # frozen cases, model input, evidence rules and grading stay as published.
    client.timeout = args.timeout
    already_recorded = tuple(case for case in retry_cases
                             if (client.archive_dir / f"{case.case_id}.json").is_file())
    known = {case.case_id for case in already_recorded}
    new_cases = tuple(case for case in retry_cases if case.case_id not in known)[:args.max_new_cases]
    started = monotonic()
    responses = {case.case_id: client.complete_case(case) for case in already_recorded}
    responses.update(collect_archive(new_cases, client, args.parallelism))
    rows = [{"id": case.case_id, "outcome": grade(case, responses[case.case_id])}
            for case in retry_cases if case.case_id in responses]
    ledger = args.output_dir / "retry-raw.jsonl"
    temporary = ledger.with_suffix(".jsonl.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        for row in rows:
            captured = json.loads((client.archive_dir / f"{row['id']}.json").read_text(encoding="utf-8"))
            stream.write(json.dumps(captured, separators=(",", ":"), allow_nan=False) + "\n")
    temporary.replace(ledger)
    summary = {"scope": "Follow-up retries of archived timeout cases. Initial scores remain separate.",
               "plan": plan, "completed_case_count": len(rows), "fully_collected": len(rows) == len(retry_cases),
               "last_batch_elapsed_ms": round((monotonic() - started) * 1000, 3),
               "raw_ledger_sha256": file_digest(ledger),
               "metrics": metrics([row["outcome"] for row in rows]), "cases": rows}
    write_json(args.output_dir / "retry-scores.json", summary)
    print(json.dumps(summary["metrics"], indent=2), flush=True)


if __name__ == "__main__":
    main()
