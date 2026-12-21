"""Verify operator Q&A evidence and optionally package it for a release."""

from argparse import ArgumentParser
import gzip
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from projects.incident_summaries.evaluate_operator_qa_expanded import DATA, canonical, digest, document
from projects.incident_summaries.qa_expanded_cases import QUESTIONS, VARIANTS, oracle, simulate_variant
from projects.incident_summaries.replay_operator_qa import ARCHIVE_PATH, ARCHIVE_SHA256, load_replay_corpus


FRESH_ARCHIVE = DATA.with_name("qa_fresh") / "results-qwen25-7b.jsonl.gz"
FRESH_GZIP_SHA256 = "06845052d9c808599ce55f090ba4eb066737c45155d319ba8399180dcb8f8ab7"
FRESH_JSONL_SHA256 = "b670fe1a41ddadf09d6f34819cf37a2231d58076ac60c1b220990674d6cd3fcf"
FRESH_LOCK_SHA256 = "435eaa3d5b359a455375dbfae33a1bfdeb104f734051db1e1ada03c819509183"


def require_digest(data: bytes, expected: str, label: str) -> None:
    if digest(data) != expected:
        raise ValueError(f"Checksum mismatch for {label}")


def verify_regeneration() -> None:
    manifest, _, captured = load_replay_corpus()
    variants = {item.id: item for item in VARIANTS}
    if variants.keys() != captured.keys() or variants.keys() != manifest["recordings"].keys():
        raise ValueError("Expanded recording IDs changed")

    regenerated = {name: simulate_variant(variant) for name, variant in variants.items()}
    for name, recording in regenerated.items():
        require_digest(canonical(recording), manifest["recordings"][name]["sha256"], name)
    if canonical(regenerated) != gzip.decompress((DATA / "recordings.json.gz").read_bytes()):
        raise ValueError("Regenerated recording JSON does not match the archived payload")

    questions = []
    for ordinal, case in enumerate(QUESTIONS, start=1):
        variant = variants[case.recording]
        row = {
            "id": f"qa-{ordinal:02}", "split": variant.split, "recording": variant.id,
            "question": case.text, "oracle": oracle(case, variant, regenerated[variant.id]),
        }
        questions.append({**row, "sha256": digest(canonical(row))})
    require_digest(document(questions), manifest["questions_file_sha256"], "regenerated expanded question bank")
    require_digest(ARCHIVE_PATH.read_bytes(), ARCHIVE_SHA256, "expanded response archive")
    print(f"Regenerated {len(regenerated)} exact expanded recordings and {len(questions)} locked questions")


def verify_fresh_archive() -> None:
    packed = FRESH_ARCHIVE.read_bytes()
    require_digest(packed, FRESH_GZIP_SHA256, "fresh gzip response archive")
    unpacked = gzip.decompress(packed)
    require_digest(unpacked, FRESH_JSONL_SHA256, "fresh response checkpoint")
    header, *cases = (json.loads(line) for line in unpacked.splitlines())
    if header["record"] != "manifest" or header["lock_sha256"] != FRESH_LOCK_SHA256:
        raise ValueError("Fresh checkpoint has a different pre-run lock")

    seen = set()
    for item in cases:
        row = item["row"]
        identifier = row["id"]
        if item["record"] != "case" or identifier in seen or row["split"] != "heldout":
            raise ValueError(f"Invalid or duplicate fresh case: {identifier}")
        seen.add(identifier)
        require_digest(canonical(row), item["row_sha256"], f"{identifier} result row")
        locked = {key: row[key] for key in ("id", "split", "recording", "question", "oracle")}
        require_digest(canonical(locked), row["case_sha256"], f"{identifier} locked inputs")
        attempt = row["model_attempt"]
        if attempt is not None:
            response = attempt["response_utf8"]
            response_hash = None if response is None else digest(response.encode("utf-8"))
            if response_hash != attempt["response_sha256"]:
                raise ValueError(f"Response checksum mismatch for {identifier}")
    if seen != {f"fresh-qa-{index:02}" for index in range(1, 31)}:
        raise ValueError("Fresh checkpoint does not contain all 30 locked questions")
    print("Verified all 30 fresh checkpoint cases and their returned response bodies")


def export_release(path: Path) -> None:
    expanded = (
        "manifest.json", "protocol.json", "questions.json", "recordings.json.gz",
        "results-qwen25-7b.json", "forecast-regression.json",
    )
    files = {f"qa_expanded/{name}": (DATA / name).read_bytes() for name in expanded}
    files[f"qa_fresh/{FRESH_ARCHIVE.name}"] = FRESH_ARCHIVE.read_bytes()
    sums = "".join(f"{digest(body)}  {name}\n" for name, body in sorted(files.items()))
    with ZipFile(path, "x") as archive:
        for name, body in sorted(files.items()):
            archive.writestr(ZipInfo(name), body, compress_type=ZIP_DEFLATED)
        archive.writestr(ZipInfo("SHA256SUMS"), sums)
    print(f"Wrote {path} with SHA256SUMS for {len(files)} files")


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, help="write a new verified data ZIP for GitHub Releases")
    args = parser.parse_args()
    verify_regeneration()
    verify_fresh_archive()
    if args.release:
        export_release(args.release)


if __name__ == "__main__":
    main()
