"""Evaluate one local model once on the locked fresh diagnosis cases."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from .diagnostic_archive import ArchivingDiagnosticClient, collect_archive
from .diagnostic_evaluate import grade, metrics, write_json
from .fresh_diagnostic_trial import read_locked_cases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--endpoint", default="http://127.0.0.1:18767/v1")
    parser.add_argument("--parallelism", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--max-tokens", type=int, default=40)
    parser.add_argument("--rule-scores", type=Path)
    parser.add_argument("--max-new-cases", type=int, choices=range(1, 41), default=8)
    parser.add_argument("--resume", action="store_true", help="reuse verified responses from the same frozen run")
    args = parser.parse_args()

    cases = read_locked_cases(args.lock)
    contents = args.lock.read_bytes()
    lock = json.loads(contents)
    lock_sha = sha256(contents).hexdigest()
    rules_path = args.rule_scores or args.lock.with_name("rule-results.json")
    rules = json.loads(rules_path.read_bytes())
    if rules["lock_sha256"] != lock_sha or rules["manifest"] != lock["case_manifest"]:
        parser.error("rule scores refer to a different locked trial")
    rules_by_case = {row["id"]: row["methods"]["cross_signal_rules"] for row in rules["cases"]}
    plan = {"manifest": lock["case_manifest"], "lock_sha256": lock_sha, "model": args.model,
            "parallelism": args.parallelism, "timeout_s": args.timeout, "max_tokens": args.max_tokens}
    plan_path = args.output_dir / "plan.json"
    if args.resume:
        if json.loads(plan_path.read_text()) != plan or (args.output_dir / "scores.json").exists():
            parser.error("resume requires the same unfinalized run plan")
    else:
        args.output_dir.mkdir(parents=True, exist_ok=False)
        with plan_path.open("x", encoding="utf-8") as output:
            json.dump(plan, output, indent=2, allow_nan=False)

    client = ArchivingDiagnosticClient(
        args.endpoint, args.model, archive_dir=args.output_dir / "raw",
        timeout=args.timeout, max_tokens=args.max_tokens,
    )
    complete = tuple(case for case in cases if (client.archive_dir / f"{case.case_id}.json").is_file())
    known_ids = {case.case_id for case in complete}
    responses = {case.case_id: client.complete_case(case) for case in complete}
    remaining = tuple(case for case in cases if case.case_id not in known_ids)
    responses.update(collect_archive(remaining[:args.max_new_cases], client, args.parallelism))
    finalized = set(responses) == {case.case_id for case in cases}
    ledger_path = args.output_dir / ("raw-responses.jsonl" if finalized else "raw-responses.partial.jsonl")
    temporary = ledger_path.with_suffix(ledger_path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as ledger:
        for case in cases:
            if case.case_id not in responses:
                continue
            saved = json.loads((client.archive_dir / f"{case.case_id}.json").read_text(encoding="utf-8"))
            ledger.write(json.dumps(saved, separators=(",", ":"), allow_nan=False) + "\n")
    temporary.replace(ledger_path)
    if not finalized:
        print(f"Captured {len(responses)}/{len(cases)} cases. Resume the same plan to complete the cohort.")
        return

    rows = [{"id": case.case_id, "outcome": grade(case, responses[case.case_id])} for case in cases]
    comparison = {}
    for metric in ("assessment_correct", "strict_oracle_match", "evidence_validated"):
        comparison[metric] = {
            "model_only": [row["id"] for row in rows if row["outcome"][metric] and not rules_by_case[row["id"]][metric]],
            "rules_only": [row["id"] for row in rows if rules_by_case[row["id"]][metric] and not row["outcome"][metric]],
        }
    result = {
        "model": args.model,
        "manifest": lock["case_manifest"],
        "lock_sha256": lock_sha,
        "parallelism": args.parallelism,
        "timeout_s": args.timeout,
        "max_tokens": args.max_tokens,
        "metrics": metrics([row["outcome"] for row in rows]),
        "comparison_to_frozen_rules": comparison,
        "cases": rows,
    }
    write_json(args.output_dir / "scores.json", result)
    print(json.dumps(result["metrics"], indent=2))


if __name__ == "__main__":
    main()
