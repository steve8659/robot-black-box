"""Archive byte-exact diagnostic replies from local models and score the original corpus."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from .diagnostic_cases import ASSESSMENTS, DiagnosticCase, iter_cases
from .diagnostic_evaluate import combine_checkpoints, digest, manifest, score, write_json
from .diagnostic_model import DiagnosticClient, DiagnosticCompletion, openai_request
from .inference import MAX_RESPONSE_BYTES


class ArchivingDiagnosticClient(DiagnosticClient):
    """Store HTTP response bodies before candidate decoding, with an explicit size limit."""

    def __init__(self, endpoint: str, model: str, *, archive_dir: Path, **kwargs):
        super().__init__(endpoint, model, **kwargs)
        self.archive_dir = archive_dir
        self.archive_dir.mkdir(parents=True, exist_ok=True)

    def complete_case(self, case: DiagnosticCase) -> DiagnosticCompletion:
        if not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", case.case_id):
            raise ValueError("invalid case ID for archive")
        path = self.archive_dir / f"{case.case_id}.json"
        observed = case.prompt_evidence()
        request = openai_request(self.model, ASSESSMENTS, observed, self.max_tokens)
        request_bytes = json.dumps(request, separators=(",", ":"), allow_nan=False).encode()
        request_digest = sha256(request_bytes).hexdigest()
        case_digest = digest(asdict(case))

        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if (saved["request_sha256"], saved["case_sha256"]) != (request_digest, case_digest):
                raise ValueError(f"archived reply for {case.case_id} belongs to a different request or case")
            http = saved["http"]
            body = base64.b64decode(http["body_base64"], validate=True) if http else b""
            if http and sha256(body).hexdigest() != http["body_sha256"]:
                raise ValueError(f"archived reply for {case.case_id} failed its integrity check")
            return DiagnosticCompletion(**saved["completion"])

        captured = None

        def capture(status: int, body: bytes) -> None:
            nonlocal captured
            captured = {
                "status": status,
                "body_base64": base64.b64encode(body).decode("ascii"),
                "body_sha256": sha256(body).hexdigest(),
                "body_bytes": len(body),
                "body_over_limit": len(body) > MAX_RESPONSE_BYTES,
            }

        completion = self.complete(ASSESSMENTS, observed, capture_response=capture)
        write_json(path, {
            "case_id": case.case_id,
            "case_sha256": case_digest,
            "request_sha256": request_digest,
            "model": self.model,
            "http": captured,
            "completion": asdict(completion),
        })
        return completion


def collect_archive(cases: tuple[DiagnosticCase, ...], client: ArchivingDiagnosticClient,
                    parallelism: int) -> dict[str, DiagnosticCompletion]:
    """Collect in declared order, retaining all completed calls and transport failures."""
    results = {}
    with ThreadPoolExecutor(max_workers=parallelism) as executor:
        pending = {executor.submit(client.complete_case, case): case.case_id for case in cases}
        for future in as_completed(pending):
            case_id = pending[future]
            completion = future.result()
            results[case_id] = completion
            print(f"{client.model} {case_id} {completion.error or 'received'} {completion.latency_ms / 1000:.3f}s",
                  file=sys.stderr, flush=True)
    return {case.case_id: results[case.case_id] for case in cases}


def correct_case_overlaps(report: dict) -> dict:
    """Compare correctly classified case IDs independently of citation acceptance."""
    methods = {method: [] for method in report["cases"][0]["methods"]}
    for case in report["cases"]:
        for method, outcome in case["methods"].items():
            if outcome["assessment_correct"]:
                methods[method].append(case["id"])
    original = set(methods["original_transport_rules"])
    return {
        "correct_case_ids": methods,
        "also_correct_by_timing_rules": {
            method: sorted(original.intersection(case_ids))
            for method, case_ids in methods.items() if method != "original_transport_rules"
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", metavar=("LABEL", "NAME", "ENDPOINT"), nargs=3)
    parser.add_argument("--parallelism", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("--max-tokens", type=int, default=40)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--additional-checkpoint", type=Path, action="append", default=[])
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.model and args.archive is None:
        parser.error("--model requires --archive")

    cases = tuple(iter_cases("heldout"))
    frozen = manifest(cases)
    if args.manifest.exists():
        if json.loads(args.manifest.read_text(encoding="utf-8")) != frozen:
            parser.error("current cases and prompt differ from the required manifest")
    else:
        write_json(args.manifest, frozen)

    if args.model:
        label, model_name, endpoint = args.model
        if label in {"cross_signal_rules", "original_transport_rules"}:
            parser.error("model label cannot overwrite a rule baseline")
        client = ArchivingDiagnosticClient(endpoint, model_name, archive_dir=args.archive,
                                           timeout=args.timeout, max_tokens=args.max_tokens)
        completions = collect_archive(cases, client, args.parallelism)
        write_json(args.checkpoint, {
            "manifest": frozen,
            "requests_in_flight_per_model": args.parallelism,
            "models": {label: {"model": model_name, "timeout_s": args.timeout, "max_tokens": args.max_tokens,
                               "by_case": {case_id: asdict(result) for case_id, result in completions.items()}}},
        })
    if args.report:
        checkpoints = [json.loads(path.read_text(encoding="utf-8"))
                       for path in [args.checkpoint, *args.additional_checkpoint]]
        checkpoint = combine_checkpoints(checkpoints[0], tuple(checkpoints[1:]))
        if checkpoint["manifest"] != frozen:
            parser.error("checkpoint does not match the original held-out cases and prompt")
        report = score(cases, checkpoint)
        report["assessment_overlap"] = correct_case_overlaps(report)
        write_json(args.report, report)


if __name__ == "__main__":
    main()
