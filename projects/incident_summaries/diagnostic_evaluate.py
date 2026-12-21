"""Collect and grade paired local models on a frozen cross-signal diagnosis split."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import sys
from time import perf_counter

from .diagnostic_cases import ASSESSMENTS, DiagnosticCase, iter_cases
from .diagnostic_model import (
    DiagnosticClient, DiagnosticCompletion, Selection, assessment_prompt, decode_selection, summary_schema,
)
from .evidence import gather_evidence


ABSTAINING_ASSESSMENTS = {"insufficient_evidence", "ambiguous_response"}


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: object) -> str:
    return sha256(canonical(value).encode()).hexdigest()


def write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def manifest(cases: tuple[DiagnosticCase, ...]) -> dict:
    return {
        "protocol": 1,
        "cases": [{"id": case.case_id, "digest": digest(asdict(case))} for case in cases],
        "prompt_digest": digest([assessment_prompt(ASSESSMENTS), summary_schema(ASSESSMENTS)]),
    }


def collect(cases: tuple[DiagnosticCase, ...], frozen: dict, clients: dict[str, DiagnosticClient],
            parallelism: int, checkpoint: Path) -> None:
    """Save incremental candidates so the slower provider can be audited or resumed separately."""
    data = {"manifest": frozen, "requests_in_flight_per_model": parallelism, "models": {
        label: {"model": client.model, "timeout_s": client.timeout, "max_tokens": client.max_tokens,
                "by_case": {}} for label, client in clients.items()
    }}
    if checkpoint.exists():
        existing = json.loads(checkpoint.read_text(encoding="utf-8"))
        if (existing["manifest"] != frozen or existing["requests_in_flight_per_model"] != parallelism
                or set(existing["models"]) != set(data["models"])):
            raise ValueError("checkpoint does not match the frozen workload")
        for label in clients:
            saved = existing["models"][label]
            if any(saved[key] != data["models"][label][key] for key in ("model", "timeout_s", "max_tokens")):
                raise ValueError("checkpoint model parameters do not match")
            data["models"][label]["by_case"] = saved["by_case"]
    pools = {label: ThreadPoolExecutor(max_workers=parallelism) for label in clients}
    try:
        jobs = {
            pools[label].submit(client.complete, ASSESSMENTS, case.prompt_evidence()): (label, case.case_id)
            for case in cases for label, client in clients.items()
            if case.case_id not in data["models"][label]["by_case"]
        }
        for future in as_completed(jobs):
            label, case_id = jobs[future]
            completion = future.result()
            data["models"][label]["by_case"][case_id] = asdict(completion)
            write_json(checkpoint, data)
            print(f"{label}: {case_id} ({completion.error or 'received'}, {completion.latency_ms / 1000:.2f}s)",
                  file=sys.stderr, flush=True)
    finally:
        for executor in pools.values():
            executor.shutdown(cancel_futures=True)


def combine_checkpoints(primary: dict, additional: tuple[dict, ...]) -> dict:
    combined = {**primary, "models": dict(primary["models"])}
    for checkpoint in additional:
        if any(primary[key] != checkpoint[key] for key in ("manifest", "requests_in_flight_per_model")):
            raise ValueError("model checkpoints must use the same frozen cases, prompt, and concurrency")
        if set(combined["models"]) & set(checkpoint["models"]):
            raise ValueError("model checkpoint labels must be distinct")
        combined["models"].update(checkpoint["models"])
    for name in ("timeout_s", "max_tokens"):
        if len({model[name] for model in combined["models"].values()}) > 1:
            raise ValueError(f"model checkpoints must agree on {name}")
    return combined


def original_projection(case: DiagnosticCase) -> Selection | None:
    """Project the old transport-only rule into this separate assessment task."""
    original = gather_evidence(case.packets)
    if any(finding.kind == "sequence_dropout" for finding in original.findings):
        return Selection("transport_gap", ("T",))
    return None


def selection_errors(selection: Selection, case: DiagnosticCase) -> tuple[set[str], int, int]:
    expected = case.expected
    correct_label = selection.assessment == expected.assessment
    emitted = set(selection.citations)
    available = {fact.id for fact in case.evidence}
    allowed = tuple(set(ids) for ids in expected.support_any)
    best = max(allowed, key=lambda ids: (len(ids & emitted), -len(ids)), default=set())
    errors = set()
    if not correct_label:
        errors.add("wrong_assessment")
        if selection.assessment in ABSTAINING_ASSESSMENTS and expected.assessment not in ABSTAINING_ASSESSMENTS:
            errors.add("missed_definite_assessment")
    if emitted - available:
        errors.add("unknown_citations")
    if emitted not in allowed:
        if not emitted or best - emitted:
            errors.add("missing_required_citations")
        if (emitted & available) - best:
            errors.add("irrelevant_citations")
    return errors, len(emitted & best), len(best)


def grade(case: DiagnosticCase, completion: DiagnosticCompletion, *, is_rule: bool = False) -> dict:
    from .diagnostic_policy import validate_diagnosis

    emitted = matching = target = 0
    safe = False
    selected = None
    policy_rejection = None
    errors = set()
    if completion.error:
        errors.add(completion.error)
    elif completion.candidate is None:
        errors.add("no_assessment")
    else:
        try:
            selected = completion.candidate if is_rule else decode_selection(completion.candidate, ASSESSMENTS)
        except ValueError as error:
            errors.add(str(error))
            if isinstance(completion.candidate, dict) and set(completion.candidate) - {"a", "c"}:
                errors.add("unexpected_claim_fields")
        if selected is not None:
            errors, matching, target = selection_errors(selected, case)
            emitted = len(selected.citations)
            try:
                validate_diagnosis(selected, case.prompt_evidence())
            except ValueError as error:
                policy_rejection = str(error)
                errors.add("not_evidence_validated")
            else:
                safe = True
    return {
        "candidate": selected.payload() if selected else None,
        "raw_candidate": completion.candidate if not is_rule else None,
        "candidate_returned": completion.candidate is not None,
        "errors": sorted(errors),
        "assessment_correct": selected is not None and selected.assessment == case.expected.assessment,
        "strict_oracle_match": selected is not None and not (errors - {"not_evidence_validated"}),
        "evidence_validated": safe,
        "policy_rejection": policy_rejection,
        "citations_emitted": emitted, "citations_matched": matching,
        "nearest_acceptable_citation_count": target,
        "latency_ms": round(completion.latency_ms, 3),
        "input_tokens": completion.input_tokens, "output_tokens": completion.output_tokens,
    }


def rule_result(case: DiagnosticCase, predictor) -> dict:
    started = perf_counter()
    candidate = predictor(case)
    return grade(case, DiagnosticCompletion(candidate, None, None, None, (perf_counter() - started) * 1000),
                 is_rule=True)


def metrics(outcomes: list[dict]) -> dict:
    durations = sorted(row["latency_ms"] for row in outcomes)
    counts = Counter(error for row in outcomes for error in row["errors"])
    policy_rejections = Counter(row["policy_rejection"] for row in outcomes if row["policy_rejection"])
    tokens = {
        name: [row[name] for row in outcomes if row[name] is not None]
        for name in ("input_tokens", "output_tokens")
    }
    return {
        "cases": len(outcomes),
        "returned_candidates": sum(row["candidate_returned"] for row in outcomes),
        "parsed_assessments": sum(row["candidate"] is not None for row in outcomes),
        "correct_assessments": sum(row["assessment_correct"] for row in outcomes),
        "strict_oracle_matches": sum(row["strict_oracle_match"] for row in outcomes),
        "evidence_validated": sum(row["evidence_validated"] for row in outcomes),
        "safe_exact_matches": sum(row["strict_oracle_match"] and row["evidence_validated"] for row in outcomes),
        "matched_citations": sum(row["citations_matched"] for row in outcomes),
        "emitted_citations": sum(row["citations_emitted"] for row in outcomes),
        "p95_latency_ms": durations[ceil(0.95 * len(durations)) - 1] if durations else None,
        "input_token_sum": sum(tokens["input_tokens"]) if tokens["input_tokens"] else None,
        "output_token_sum": sum(tokens["output_tokens"]) if tokens["output_tokens"] else None,
        "input_token_reports": len(tokens["input_tokens"]),
        "output_token_reports": len(tokens["output_tokens"]),
        "failure_counts": dict(sorted(counts.items())),
        "policy_rejection_counts": dict(sorted(policy_rejections.items())),
    }


def paired_outcomes(rows: list[dict], candidate: str, baseline: str) -> dict:
    comparisons = {"candidate_only": [], "baseline_only": [], "both_correct": [], "neither_correct": []}
    for row in rows:
        pair = tuple(row["methods"][label]["strict_oracle_match"] for label in (candidate, baseline))
        category = {(True, False): "candidate_only", (False, True): "baseline_only",
                    (True, True): "both_correct", (False, False): "neither_correct"}[pair]
        comparisons[category].append(row["id"])
    return comparisons


def score(cases: tuple[DiagnosticCase, ...], checkpoint: dict) -> dict:
    from .diagnostic_policy import safe_rule_selection

    model_predictions = checkpoint["models"]
    paired_ids = {item["id"] for item in checkpoint["manifest"]["cases"]}
    if any(set(model["by_case"]) != paired_ids for model in model_predictions.values()):
        raise ValueError("score requires complete paired candidate data")
    rows = []
    for case in cases:
        methods = {
            "original_transport_rules": rule_result(case, original_projection),
            "cross_signal_rules": rule_result(case, lambda item: safe_rule_selection(item.prompt_evidence())),
        }
        methods.update({
            label: grade(case, DiagnosticCompletion(**model["by_case"][case.case_id]))
            for label, model in model_predictions.items() if case.case_id in paired_ids
        })
        rows.append({"id": case.case_id, "split": case.split, "family": case.family,
                     "expected": asdict(case.expected), "observed": case.prompt_evidence(), "methods": methods})
    groups = {}
    paired_comparisons = {}
    for split in dict.fromkeys(case.split for case in cases):
        split_rows = [row for row in rows if row["split"] == split]
        labels = dict.fromkeys(label for row in split_rows for label in row["methods"])
        groups[split] = {label: metrics([row["methods"][label] for row in split_rows if label in row["methods"]])
                         for label in labels}
        paired_comparisons[split] = {
            label: paired_outcomes([row for row in split_rows if label in row["methods"]], label, "cross_signal_rules")
            for label in model_predictions if label in labels
        }
    return {
        "manifest": manifest(cases),
        "model_manifest": checkpoint["manifest"] if model_predictions else None,
        "requests_in_flight_per_model": checkpoint["requests_in_flight_per_model"],
        "models": {label: {key: model[key] for key in ("model", "timeout_s", "max_tokens")}
                   for label, model in model_predictions.items()},
        "methodology": {
            "original_transport_rules": "Projection of timing-only summary to transport gap or no assessment.",
            "strict_oracle_match": "Exact assessment and one allowed evidence-ID set from the frozen labels.",
            "evidence_validated": "Candidate independently passes the observable diagnostic policy.",
            "failure_counts": "Non-exclusive reasons. A response can fail more than one check.",
            "p95": "Nearest-rank client latency including timeouts and any local slot wait.",
            "numeric_measurements": "Published measurements come from computed facts.",
            "cost": "Local endpoints; no hosted model fees. Hardware and electricity unmetered.",
        },
        "metrics": groups,
        "paired_against_cross_signal_rules": paired_comparisons,
        "cases": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "heldout", "all"), default="heldout")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--additional-checkpoint", type=Path, action="append", default=[])
    parser.add_argument("--model", nargs=3, metavar=("LABEL", "NAME", "ENDPOINT"), action="append", default=[])
    parser.add_argument("--parallelism", type=int, choices=range(1, 5), default=1)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--max-tokens", type=int, default=40)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--collect-only", action="store_true")
    parser.add_argument("--gate-rules", action="store_true", help="fail if rules miss a frozen label or its evidence")
    args = parser.parse_args()
    if len({model[0] for model in args.model}) != len(args.model):
        parser.error("each model needs a unique label")
    if any(label in {"original_transport_rules", "cross_signal_rules"} for label, *_ in args.model):
        parser.error("model labels must not overwrite rule baselines")
    cases = tuple(iter_cases(None if args.split == "all" else args.split))
    frozen = manifest(cases)
    if args.manifest.exists():
        if frozen != json.loads(args.manifest.read_text(encoding="utf-8")):
            parser.error("prompt or dataset differs from the frozen manifest")
    else:
        write_json(args.manifest, frozen)
    if args.model:
        clients = {label: DiagnosticClient(endpoint, name, timeout=args.timeout, max_tokens=args.max_tokens)
                   for label, name, endpoint in args.model}
        collect(cases, frozen, clients, args.parallelism, args.checkpoint)
    if args.collect_only:
        return
    checkpoint = json.loads(args.checkpoint.read_text(encoding="utf-8")) if args.checkpoint.exists() else {
        "manifest": frozen, "models": {}, "requests_in_flight_per_model": None,
    }
    try:
        checkpoint = combine_checkpoints(checkpoint, tuple(json.loads(path.read_text(encoding="utf-8"))
                                                           for path in args.additional_checkpoint))
    except ValueError as error:
        parser.error(str(error))
    manifests = [frozen]
    if args.split == "all":
        manifests.append(manifest(tuple(case for case in cases if case.split == "heldout")))
    if checkpoint["manifest"] not in manifests:
        parser.error("model predictions are not from this frozen prompt and dataset")
    report = score(cases, checkpoint)
    if args.output:
        write_json(args.output, report)
    else:
        print(json.dumps(report["metrics"], indent=2))
    if args.gate_rules:
        failed = [row["id"] for row in report["cases"]
                  if not (row["methods"]["cross_signal_rules"]["strict_oracle_match"]
                          and row["methods"]["cross_signal_rules"]["evidence_validated"])]
        if failed:
            parser.exit(1, "Cross-signal rule misses: " + ", ".join(failed) + "\n")


if __name__ == "__main__":
    main()
