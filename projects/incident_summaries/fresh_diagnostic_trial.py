"""Lock and score a fresh benchmark against the frozen diagnostic rules."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

from .diagnostic_cases import DiagnosticCase
from .diagnostic_evaluate import canonical, manifest, score
from .fresh_diagnostic_cases import PROTOCOL_PATH, iter_fresh_cases


ROOT = PROTOCOL_PATH.parent.parent
LOCK_PATH = PROTOCOL_PATH.with_name("case-lock.json")
RESULT_PATH = PROTOCOL_PATH.with_name("rule-results.json")


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _hash(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _verify_policy(protocol: dict) -> None:
    for name, checksum in protocol["frozen_file_sha256"].items():
        if _hash(ROOT / name) != checksum:
            raise ValueError(f"Frozen baseline file changed: {name}")


def _write_new(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2, allow_nan=False)
        output.write("\n")


def freeze_cases(lock_path: Path) -> None:
    protocol = _read(PROTOCOL_PATH)
    _verify_policy(protocol)
    if lock_path.exists():
        raise FileExistsError(lock_path)
    cases = tuple(iter_fresh_cases())
    if len(cases) != protocol["case_count"]:
        raise ValueError("Unexpected case count")
    _write_new(lock_path, {
        "recorded_at_utc": _timestamp(),
        "protocol_sha256": _hash(PROTOCOL_PATH),
        "generator_sha256": _hash(ROOT / "fresh_diagnostic_cases.py"),
        "case_manifest": manifest(cases),
        "assessment_counts": dict(sorted(Counter(case.expected.assessment for case in cases).items())),
    })


def read_locked_cases(lock_path: Path) -> tuple[DiagnosticCase, ...]:
    """Read the exact cases and check that the frozen rules remain unchanged."""
    protocol = _read(PROTOCOL_PATH)
    _verify_policy(protocol)
    lock = _read(lock_path)
    if lock["protocol_sha256"] != _hash(PROTOCOL_PATH) or lock["generator_sha256"] != _hash(ROOT / "fresh_diagnostic_cases.py"):
        raise ValueError("Protocol or generator differs from the locked inputs")
    cases = tuple(iter_fresh_cases())
    if lock["case_manifest"] != manifest(cases):
        raise ValueError("Rebuilt cases or assessment prompt differ from the lock")
    return cases


def score_once(lock_path: Path, results_path: Path) -> None:
    if results_path.exists():
        raise FileExistsError(f"Preserve the first scoring run: {results_path}")
    cases = read_locked_cases(lock_path)
    cases_manifest = _read(lock_path)["case_manifest"]
    report = score(cases, {"manifest": cases_manifest, "models": {}, "requests_in_flight_per_model": None})
    report.update({"protocol": _read(PROTOCOL_PATH)["protocol"], "lock_sha256": _hash(lock_path), "scored_at_utc": _timestamp()})
    _write_new(results_path, report)


def write_corpus(lock_path: Path, corpus_path: Path) -> None:
    """Save exact observed rows and intervention labels for independent auditing."""
    cases = read_locked_cases(lock_path)
    with corpus_path.open("x", encoding="utf-8") as output:
        for case in cases:
            output.write(canonical(asdict(case)) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("lock", "score", "export"))
    parser.add_argument("--lock", type=Path, default=LOCK_PATH)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.action == "lock":
        freeze_cases(args.lock)
    elif args.action == "export":
        if args.output is None:
            parser.error("export requires --output")
        write_corpus(args.lock, args.output)
    else:
        score_once(args.lock, args.output or RESULT_PATH)


if __name__ == "__main__":
    main()
