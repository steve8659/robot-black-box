"""Freeze and score paired operator QA across six simulated recordings."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
from math import ceil
from os import fsync
from pathlib import Path
from typing import TextIO

from robot_black_box.models import Recording

from .operator_qa import Answer, LocalModelRouter, RecordingEvidence, answer_payload, answer_question
from .qa_expanded_cases import QUESTIONS, VARIANTS, oracle, simulate_variant


ROOT = Path(__file__).resolve().parents[2]
DATA = Path(__file__).with_name("qa_expanded")
CANONICAL_ARGS = {"sort_keys": True, "allow_nan": False, "ensure_ascii": True, "separators": (",", ":")}


def canonical(value: dict | list) -> bytes:
    return json.dumps(value, **CANONICAL_ARGS).encode("utf-8")


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def file_hash(path: Path) -> str:
    return digest(path.read_bytes())


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def verify_protocol(protocol: dict) -> None:
    for name, checksum in protocol["frozen_file_sha256"].items():
        if file_hash(ROOT / name) != checksum:
            raise ValueError(f"frozen production file changed: {name}")


def write_new(path: Path, body: bytes) -> None:
    with path.open("xb") as output:
        output.write(body)


def document(value: dict | list) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")


def freeze(manifest_path: Path) -> dict:
    protocol_path = manifest_path.with_name("protocol.json")
    protocol = json.loads(protocol_path.read_bytes())
    verify_protocol(protocol)
    bank_path = manifest_path.with_name("questions.json")
    captures_path = manifest_path.with_name("recordings.json.gz")
    if any(path.exists() for path in (manifest_path, bank_path, captures_path)):
        raise ValueError("the question bank or capture lock already exists")
    variants = {item.id: item for item in VARIANTS}
    captures = {item.id: simulate_variant(item) for item in VARIANTS}
    bank = []
    for ordinal, case in enumerate(QUESTIONS, start=1):
        variant = variants[case.recording]
        row = {"id": f"qa-{ordinal:02}", "split": variant.split, "recording": variant.id,
               "question": case.text, "oracle": oracle(case, variant, captures[variant.id])}
        bank.append({**row, "sha256": digest(canonical(row))})
    manifest = {
        "locked_at_utc": now(), "protocol_sha256": file_hash(protocol_path),
        "authoring_source_sha256": file_hash(Path(__file__).with_name("qa_expanded_cases.py")),
        "scorer_sha256": file_hash(Path(__file__)),
        "simulator": "MuJoCo 3.3.7, original rover asset, new seeded trajectories and injected transport faults",
        "recordings": {name: {"sha256": digest(canonical(capture)), "split": variants[name].split,
                               "samples": len(capture["samples"]), "scenario": asdict(variants[name])}
                       for name, capture in captures.items()},
        "questions": {case["id"]: case["sha256"] for case in bank},
        "split_counts": dict(Counter(case["split"] for case in bank)),
    }
    write_new(bank_path, document(bank))
    write_new(captures_path, gzip.compress(canonical(captures), mtime=0))
    manifest.update({"questions_file_sha256": file_hash(bank_path), "recordings_file_sha256": file_hash(captures_path)})
    write_new(manifest_path, document(manifest))
    return manifest


def load_locked(manifest_path: Path) -> tuple[dict, list[dict], dict[str, dict]]:
    manifest = json.loads(manifest_path.read_bytes())
    protocol_path = manifest_path.with_name("protocol.json")
    protocol = json.loads(protocol_path.read_bytes())
    bank_path = manifest_path.with_name("questions.json")
    captures_path = manifest_path.with_name("recordings.json.gz")
    for path, checksum in ((protocol_path, manifest["protocol_sha256"]),
                           (bank_path, manifest["questions_file_sha256"]),
                           (captures_path, manifest["recordings_file_sha256"]),
                           (Path(__file__), manifest["scorer_sha256"]),
                           (Path(__file__).with_name("qa_expanded_cases.py"), manifest["authoring_source_sha256"])):
        if file_hash(path) != checksum:
            raise ValueError(f"locked evaluation file changed: {path.name}")
    verify_protocol(protocol)
    bank = json.loads(bank_path.read_bytes())
    captures = json.loads(gzip.decompress(captures_path.read_bytes()))
    if {name: digest(canonical(capture)) for name, capture in captures.items()} != {
        name: metadata["sha256"] for name, metadata in manifest["recordings"].items()
    }:
        raise ValueError("recording contents do not match the lock")
    verified = {}
    for row in bank:
        calculated = digest(canonical({name: value for name, value in row.items() if name != "sha256"}))
        if row["sha256"] != calculated or row["id"] in verified:
            raise ValueError("duplicate or changed locked question")
        if manifest["recordings"][row["recording"]]["split"] != row["split"]:
            raise ValueError("question split does not match its recording")
        verified[row["id"]] = calculated
    if verified != manifest["questions"] or dict(Counter(row["split"] for row in bank)) != {
        split: info["questions"] for split, info in protocol["splits"].items()
    }:
        raise ValueError("question counts or individual hashes do not match the lock")
    return manifest, bank, captures


def match(case: dict, answer: Answer, index: RecordingEvidence) -> tuple[bool, str]:
    """Compare intent, exact scope and values, and independently expected source rows."""
    expected = case["oracle"]
    if answer.status != expected["status"]:
        return False, "wrong_answer_status"
    if answer.status == "abstained":
        return (False, "facts_with_abstention") if answer.facts else (True, "correct_abstention")
    if answer.query is None or answer.window is None:
        return False, "missing_intent_or_window"
    if asdict(answer.query) != expected["query"] or asdict(answer.window) != expected["window"]:
        return False, "wrong_intent_or_window"
    if len(answer.facts) != len(expected["facts"]):
        return False, "incomplete_or_extra_facts"
    for fact, truth in zip(answer.facts, expected["facts"], strict=True):
        if fact.kind != truth["kind"] or fact.channel != truth["channel"] or dict(fact.values) != truth["values"]:
            return False, "wrong_fact_values"
        observed = [index.readings.get(citation) for citation in fact.citation_ids]
        if any(item is None for item in observed) or [
            [item.channel, item.sequence] for item in observed
        ] != truth["source_rows"]:
            return False, "wrong_or_incomplete_citations"
    return True, "correct_cited_answer"


def evaluate(case: dict, index: RecordingEvidence, router: LocalModelRouter | None) -> dict:
    baseline, _ = answer_question(index, case["question"])
    baseline_ok, baseline_reason = match(case, baseline, index)
    assisted, attempt = answer_question(index, case["question"], router) if router else (None, None)
    assisted_ok, assisted_reason = match(case, assisted, index) if assisted else (None, None)
    model_attempt = asdict(attempt) if attempt else None
    if model_attempt is not None:
        body = model_attempt["response_utf8"]
        model_attempt["response_sha256"] = digest(body.encode("utf-8")) if body is not None else None
    return {"id": case["id"], "case_sha256": case["sha256"], "split": case["split"],
            "recording": case["recording"], "question": case["question"], "oracle": case["oracle"],
            "rules_only": {"correct": baseline_ok, "score_reason": baseline_reason, "answer": answer_payload(baseline, index)},
            "with_model": {"correct": assisted_ok, "score_reason": assisted_reason,
                           "answer": answer_payload(assisted, index)} if assisted else None,
            "model_attempt": model_attempt}


def _tally(rows: list[dict]) -> dict:
    attempts = [row["model_attempt"] for row in rows if row["model_attempt"] is not None]
    response_outcomes = Counter(attempt["error"] or "returned_valid_route" for attempt in attempts)
    paired_cases = [row for row in rows if row["with_model"] is not None]
    latency = sorted(attempt["latency_ms"] for attempt in attempts)
    model_matches = sum(row["with_model"]["correct"] for row in paired_cases) if paired_cases else None
    return {"questions": len(rows), "rules_correct": sum(row["rules_only"]["correct"] for row in rows),
            "model_pipeline_questions": len(paired_cases), "with_model_correct": model_matches,
            "model_only_wins": [row["id"] for row in paired_cases
                                if row["with_model"]["correct"] and not row["rules_only"]["correct"]],
            "rules_only_wins": [row["id"] for row in paired_cases
                                if row["rules_only"]["correct"] and not row["with_model"]["correct"]],
            "model_calls": len(attempts), "model_http_bodies": sum(a["response_utf8"] is not None for a in attempts),
            "model_request_outcomes": dict(sorted(response_outcomes.items())),
            "model_client_p95_ms": latency[ceil(len(latency) * .95) - 1] if latency else None}


def summarizes(rows: list[dict]) -> dict:
    return {split: {"all": _tally(split_rows),
                    "answerable": _tally([row for row in split_rows if row["oracle"]["status"] == "answered"]),
                    "expected_abstention": _tally([row for row in split_rows if row["oracle"]["status"] == "abstained"])}
            for split in ("heldout", "development", "all")
            if (split_rows := [row for row in rows if row["split"] == split or split == "all"])}


def checkpoint(output: TextIO | None, row: dict) -> None:
    if output is not None:
        output.write(canonical(row).decode("utf-8") + "\n")
        output.flush()
        fsync(output.fileno())


def replay_progress(path: Path, header: dict, selected: list[dict]) -> dict[str, dict]:
    records = [json.loads(line) for line in path.read_bytes().splitlines()]
    if not records or records[0] != header:
        raise ValueError("progress profile does not match the locked run")
    expected = {row["id"]: row["sha256"] for row in selected}
    saved = {}
    for record in records[1:]:
        row, identifier = record["row"], record["row"]["id"]
        if record["record"] != "case" or identifier in saved or expected.get(identifier) != row["case_sha256"]:
            raise ValueError("progress contains a duplicate or mismatched locked question")
        if record["row_sha256"] != digest(canonical(row)):
            raise ValueError("progress row changed since recording")
        saved[identifier] = row
    return saved


def run(manifest_path: Path, output_path: Path, progress_path: Path | None, resume: bool,
        split: str, router: LocalModelRouter | None, parallelism: int) -> dict:
    if output_path.exists() or (progress_path and progress_path.resolve() == output_path.resolve()):
        raise ValueError("output must be a new path distinct from the progress checkpoint")
    if resume and (progress_path is None or router is None):
        raise ValueError("resuming needs both a model and an existing progress checkpoint")
    _, bank, captures = load_locked(manifest_path)
    selected = [case for case in bank if case["split"] == split or split == "all"]
    indices = {name: RecordingEvidence(Recording.model_validate(data)) for name, data in captures.items()}
    profile = {"model": router.model if router else None, "timeout_s": router.timeout if router else None,
               "parallelism": parallelism, "split": split}
    header = {"record": "manifest", "lock_sha256": file_hash(manifest_path), "profile": profile}
    rows = replay_progress(progress_path, header, selected) if resume else {}
    context = progress_path.open("a" if resume else "x", encoding="utf-8") if progress_path else nullcontext()
    with context as progress, ThreadPoolExecutor(max_workers=parallelism) as executor:
        if not resume:
            checkpoint(progress, header)
        jobs = {executor.submit(evaluate, case, indices[case["recording"]], router): case["id"]
                for case in selected if case["id"] not in rows}
        for job in as_completed(jobs):
            row = job.result()
            rows[jobs[job]] = row
            checkpoint(progress, {"record": "case", "row_sha256": digest(canonical(row)), "row": row})
            print(f"{len(rows)}/{len(selected)} {row['id']} {row['with_model']['score_reason'] if router else row['rules_only']['score_reason']}",
                  flush=True)
    outcomes = [rows[case["id"]] for case in selected]
    report = {"lock_sha256": header["lock_sha256"], "profile": profile, "completed_at_utc": now(),
              "totals": summarizes(outcomes), "cases": outcomes}
    write_new(output_path, document(report))
    return report


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run"))
    parser.add_argument("--manifest", type=Path, default=DATA / "manifest.json")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--progress", type=Path)
    parser.add_argument("--endpoint")
    parser.add_argument("--model")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--parallelism", type=int, choices=(1, 2), default=1)
    parser.add_argument("--split", choices=("all", "heldout", "development"), default="all")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.action == "freeze":
        print(json.dumps(freeze(args.manifest)["split_counts"]))
        return
    if args.output is None or bool(args.model) != bool(args.endpoint):
        parser.error("run needs --output; --model and --endpoint must be provided together")
    router = LocalModelRouter(args.endpoint, args.model, timeout=args.timeout) if args.model else None
    report = run(args.manifest, args.output, args.progress, args.resume, args.split, router, args.parallelism)
    print(json.dumps(report["totals"], indent=2))


if __name__ == "__main__":
    main()
