"""Compare incident-summary methods on labeled MuJoCo replay cases."""

from argparse import ArgumentParser
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
import json
from math import ceil, isfinite
from pathlib import Path
from statistics import mean
from time import perf_counter
from typing import Literal, Protocol
from urllib.parse import urlsplit

from projects.incident_summaries.evidence import (
    Claim,
    Evidence,
    Summary,
    claim_supported,
    gather_evidence,
    rule_summary,
    validate_summary,
)
from projects.telemetry_validation.benchmark import CASES, Packet, replay_with_faults
from robot_black_box.models import MAX_SAFE_INTEGER


Mode = Literal["plain", "grounded"]
METHODS = ("rule_template", "plain_model", "grounded_model")
INSUFFICIENT = "insufficient_evidence"


class CompletionResult(Protocol):
    raw: dict | None
    error: str | None
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost_usd: float | None


class Predictor(Protocol):
    def complete(
        self, mode: Mode, packets: Sequence[Packet], evidence: Evidence | None = None
    ) -> CompletionResult: ...


@dataclass(frozen=True, slots=True)
class Case:
    seed: int
    name: str
    packets: tuple[Packet, ...]
    expected_status: str
    expected_kinds: frozenset[str]


def build_cases(first_seed: int, seed_count: int, max_sequences: int | None = None) -> Iterator[Case]:
    from robot_black_box.simulator import simulate

    for seed in range(first_seed, first_seed + seed_count):
        recording = simulate(f"incident-eval-{seed}", seed)
        if max_sequences is not None:
            recording["samples"] = [
                sample for sample in recording["samples"] if sample["sequence"] < max_sequences
            ]
        for name in CASES:
            packets, faults = replay_with_faults(recording, name, seed)
            yield Case(
                seed, name, packets, "incident" if faults else "no_fault_detected",
                frozenset(fault.kind for fault in faults),
            )
        healthy_packets, _ = replay_with_faults(recording, "healthy", seed)
        yield Case(seed, "sparse", healthy_packets[:1], INSUFFICIENT, frozenset())


@dataclass(slots=True)
class FixtureCompletion:
    raw: dict
    error: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_cost_usd: float | None = None


class FixturePredictor:
    """Contract fixture, never evidence about model quality."""

    def __init__(self, *, negative_control: bool = False) -> None:
        self.negative_control = negative_control

    def complete(
        self, mode: Mode, packets: Sequence[Packet], evidence: Evidence | None = None
    ) -> FixtureCompletion:
        if mode == "grounded":
            if evidence is None:
                raise ValueError("grounded fixture requires structured evidence")
            raw = rule_summary(evidence).model_dump(mode="json")
            if self.negative_control and raw["claims"]:
                raw["claims"][0]["citation_ids"][0] = "R999999"
            return FixtureCompletion(raw)
        # The fixture has no LLM reasoning and deliberately makes no raw-packet claims.
        return FixtureCompletion({"status": INSUFFICIENT, "claims": []})


@dataclass(frozen=True, slots=True)
class Judgment:
    valid_summary: bool
    schema_valid: bool
    exact_fault_types: bool
    correct_abstention_decision: bool
    abstained: bool
    claim_count: int
    unsupported_claim_count: int
    citation_count: int
    correct_citation_count: int


def judge(raw: dict | None, evidence: Evidence, case: Case) -> Judgment:
    claim_count = unsupported_count = citation_count = correct_citations = 0
    seen_claims: list[Claim] = []
    raw_claims = raw.get("claims") if isinstance(raw, dict) else None
    for raw_claim in raw_claims if isinstance(raw_claims, list) else []:
        claim_count += 1
        citations = raw_claim.get("citation_ids") if isinstance(raw_claim, dict) else None
        citation_count += len(citations) if isinstance(citations, list) else 0
        try:
            claim = Claim.model_validate_json(json.dumps(raw_claim, allow_nan=False))
        except (ValueError, TypeError):
            unsupported_count += 1
            continue
        if not claim_supported(claim, evidence) or claim in seen_claims:
            unsupported_count += 1
            continue
        seen_claims.append(claim)
        # The same observation can legitimately support separate claims. Count it
        # once for each claim, while disallowing repeats within one claim.
        correct_citations += len(set(claim.citation_ids))

    try:
        summary = Summary.model_validate_json(json.dumps(raw, allow_nan=False))
    except (ValueError, TypeError):
        return Judgment(
            False, False, False, False, False, claim_count, unsupported_count,
            citation_count, correct_citations,
        )
    try:
        validate_summary(summary, evidence)
        valid = True
    except ValueError:
        valid = False
    abstained = summary.status == INSUFFICIENT
    kinds = frozenset(claim.kind for claim in summary.claims)
    return Judgment(
        valid, True, summary.status == case.expected_status and kinds == case.expected_kinds,
        abstained == (case.expected_status == INSUFFICIENT), abstained,
        claim_count, unsupported_count, citation_count, correct_citations,
    )


@dataclass(slots=True)
class Measurements:
    decisions: list[Judgment] = field(default_factory=list)
    latencies_ms: list[float] = field(default_factory=list)
    input_tokens: list[int] = field(default_factory=list)
    output_tokens: list[int] = field(default_factory=list)
    incident_cost_estimates_usd: list[float] = field(default_factory=list)
    reported_cost_usd: list[float] = field(default_factory=list)
    errors: int = 0
    missing_outputs: int = 0
    required_abstentions: int = 0
    labeled_incidents: int = 0
    correct_abstentions: int = 0

    def track(
        self, judgment: Judgment, elapsed_ms: float, case: Case,
        result: CompletionResult, *, is_rule: bool = False,
    ) -> None:
        self.decisions.append(judgment)
        self.latencies_ms.append(elapsed_ms)
        self.errors += result.error is not None
        self.missing_outputs += result.raw is None
        required_abstention = case.expected_status == INSUFFICIENT
        self.required_abstentions += required_abstention
        self.correct_abstentions += required_abstention and judgment.abstained
        self.labeled_incidents += case.expected_status == "incident"
        input_tokens = 0 if is_rule else result.input_tokens
        output_tokens = 0 if is_rule else result.output_tokens
        cost = 0.0 if is_rule else result.estimated_cost_usd
        if input_tokens is not None:
            self.input_tokens.append(input_tokens)
        if output_tokens is not None:
            self.output_tokens.append(output_tokens)
        if cost is not None:
            self.reported_cost_usd.append(cost)
            if case.expected_status == "incident":
                self.incident_cost_estimates_usd.append(cost)

    def as_dict(self) -> dict:
        count = len(self.decisions)
        claims = sum(d.claim_count for d in self.decisions)
        unsupported = sum(d.unsupported_claim_count for d in self.decisions)
        citations = sum(d.citation_count for d in self.decisions)
        correct = sum(d.correct_citation_count for d in self.decisions)
        accepted = sum(d.valid_summary for d in self.decisions)
        # Do not report an incident price from a cherry-picked subset with usage data.
        full_incident_cost_count = len(self.incident_cost_estimates_usd)
        mean_incident_cost = (
            mean(self.incident_cost_estimates_usd)
            if self.labeled_incidents and full_incident_cost_count == self.labeled_incidents else None
        )
        return {
            "cases": count,
            "fault_type_accuracy": sum(d.exact_fault_types for d in self.decisions) / count,
            "citation_precision": correct / citations if citations else None,
            "unsupported_claim_rate": unsupported / claims if claims else None,
            "abstention_correctness": sum(d.correct_abstention_decision for d in self.decisions) / count,
            "abstention_required": self.required_abstentions,
            "correct_abstentions": self.correct_abstentions,
            "abstained": sum(d.abstained for d in self.decisions),
            "citation_count": citations,
            "correct_citation_count": correct,
            "claim_count": claims,
            "unsupported_claims": unsupported,
            "invalid_schema_outputs": count - sum(d.schema_valid for d in self.decisions) - self.missing_outputs,
            "missing_outputs": self.missing_outputs,
            "completion_errors": self.errors,
            "accepted_without_fallback": accepted,
            "needs_fallback": count - accepted,
            "p95_latency_ms": round(sorted(self.latencies_ms)[ceil(0.95 * count) - 1], 3),
            "mean_input_tokens": mean(self.input_tokens) if self.input_tokens else None,
            "mean_output_tokens": mean(self.output_tokens) if self.output_tokens else None,
            "input_usage_cases": len(self.input_tokens),
            "output_usage_cases": len(self.output_tokens),
            "cost_coverage_cases": len(self.reported_cost_usd),
            "labeled_incident_count": self.labeled_incidents,
            "incident_cost_coverage_cases": full_incident_cost_count,
            "mean_estimated_cost_usd_per_incident": mean_incident_cost,
        }


def evaluate(cases: Iterable[Case], client: Predictor) -> dict:
    metrics = {method: Measurements() for method in METHODS}
    results = []
    for case in cases:
        start = perf_counter()
        evidence = gather_evidence(case.packets)
        gathering_ms = (perf_counter() - start) * 1_000

        case_results = {"seed": case.seed, "case": case.name, "methods": {}}
        for method in METHODS:
            start = perf_counter()
            is_rule = method == "rule_template"
            if is_rule:
                completion = FixtureCompletion(rule_summary(evidence).model_dump(mode="json"))
            elif method == "plain_model":
                completion = client.complete("plain", case.packets)
            else:
                completion = client.complete("grounded", (), evidence)
            result = judge(completion.raw, evidence, case)
            elapsed_ms = (perf_counter() - start) * 1_000
            if method != "plain_model":
                elapsed_ms += gathering_ms
            metrics[method].track(result, elapsed_ms, case, completion, is_rule=is_rule)
            case_results["methods"][method] = {
                "schema_valid": result.schema_valid,
                "validator_accepted": result.valid_summary,
                "fault_types_correct": result.exact_fault_types,
                "abstention_correct": result.correct_abstention_decision,
                "unsupported_claims": result.unsupported_claim_count,
            }
        results.append(case_results)
    if not results:
        raise ValueError("at least one evaluation case is required")
    return {"methods": {name: metric.as_dict() for name, metric in metrics.items()}, "cases": results}


def gate_failures(report: dict) -> list[str]:
    """Fail closed on absent evidence, incorrect raw claims, or insufficient coverage."""
    failures = []
    for method in ("rule_template", "grounded_model"):
        scores = report["methods"][method]
        for metric, expected in (
            ("fault_type_accuracy", 1.0), ("citation_precision", 1.0),
            ("unsupported_claim_rate", 0.0), ("abstention_correctness", 1.0),
            ("needs_fallback", 0), ("completion_errors", 0),
        ):
            if scores[metric] != expected:
                failures.append(f"{method} {metric} was {scores[metric]!r}, expected {expected}")
        if scores["abstention_required"] == 0:
            failures.append(f"{method} had no required-abstention cases")
    return failures


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("fixture", "local"), default="fixture")
    parser.add_argument("--endpoint", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model", help="Model ID returned by the local OpenAI-compatible server")
    parser.add_argument("--timeout", type=float, default=45.0)
    parser.add_argument("--max-tokens", type=int, default=1_200)
    parser.add_argument("--first-seed", type=int, default=42)
    parser.add_argument("--seeds", type=int, default=2)
    parser.add_argument("--max-sequences", type=int, help="Keep the first N sequences per channel before inserting faults")
    parser.add_argument("--input-usd-per-million", type=float)
    parser.add_argument("--output-usd-per-million", type=float)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--gate", action="store_true", help="Fail if raw grounded output breaks the quality contract")
    parser.add_argument("--negative-control", action="store_true", help="Tamper with a fixture citation to exercise the gate")
    args = parser.parse_args()
    if not (1 <= args.seeds <= 64 and 0 <= args.first_seed <= MAX_SAFE_INTEGER - args.seeds + 1):
        parser.error("choose 1 through 64 seeds within the simulator's supported integer range")
    if args.max_sequences is not None and args.max_sequences < 12:
        parser.error("--max-sequences must be at least 12 to retain room for the injected dropout")
    if args.negative_control and args.mode != "fixture":
        parser.error("--negative-control is only supported in fixture mode")
    pricing = (args.input_usd_per_million, args.output_usd_per_million)
    if any(price is not None for price in pricing) and not all(
        price is not None and isfinite(price) and price >= 0 for price in pricing
    ):
        parser.error("both prices must be finite and nonnegative if either price is supplied")
    if args.mode == "local":
        if not args.model:
            parser.error("--model is required in local mode")
        try:
            hostname = urlsplit(args.endpoint).hostname
        except ValueError:
            parser.error("invalid local evaluation endpoint")
        if hostname not in {"127.0.0.1", "localhost", "::1"}:
            parser.error("local evaluation must use a loopback model endpoint")
        from projects.incident_summaries.inference import OpenAICompatibleClient

        try:
            client: Predictor = OpenAICompatibleClient(
                args.endpoint, args.model, timeout=args.timeout, max_tokens=args.max_tokens,
                input_usd_per_million=args.input_usd_per_million,
                output_usd_per_million=args.output_usd_per_million,
            )
        except ValueError as error:
            parser.error(str(error))
    else:
        client = FixturePredictor(negative_control=args.negative_control)

    scores = evaluate(build_cases(args.first_seed, args.seeds, args.max_sequences), client)
    failures = gate_failures(scores) if args.gate else None
    report = {
        "mode": args.mode,
        "model": args.model if args.mode == "local" else None,
        "fixture_limitation": (
            "The fixture exercises data flow and the validator. It does not measure a language model."
            if args.mode == "fixture" else None
        ),
        "workload": {"first_seed": args.first_seed, "seed_count": args.seeds, "max_sequences": args.max_sequences},
        "price_usd_per_million_tokens": {"input": pricing[0], "output": pricing[1]},
        "cost_scope": "Configured token prices only. It excludes local hardware and energy.",
        "latency_scope": "Candidate generation and validation, plus evidence extraction where used. No fallback latency.",
        "quality_gate": None if failures is None else {"passed": not failures, "failures": failures},
        **scores,
    }
    formatted = json.dumps(report, indent=2, allow_nan=False)
    if args.output is not None:
        args.output.write_text(formatted + "\n", encoding="utf-8")
    print(formatted)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
