"""Benchmark recording ingestion over loopback with repeatable writes and retries."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
import json
from math import ceil
import os
from pathlib import Path
import platform
from random import Random
from tempfile import NamedTemporaryFile
from threading import Barrier
from time import perf_counter
from uuid import uuid4

from .load_lab import MAX_RESPONSE_BYTES, LocalApi, Recording, Response, prepare_recording


LANES = {201: "fresh_write", 200: "equivalent_retry", 409: "conflict"}
JSON_HEADERS = {"Content-Type": "application/json"}


@dataclass(frozen=True)
class Request:
    recording: Recording
    expected_status: int
    payload: bytes


def request(connection: HTTPConnection, item: Request) -> Response:
    start = perf_counter()
    try:
        connection.request("POST", "/api/runs", body=item.payload, headers=JSON_HEADERS)
        response = connection.getresponse()
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        elapsed_ms = (perf_counter() - start) * 1_000
        if len(raw) > MAX_RESPONSE_BYTES:
            connection.close()
            return Response("oversized_response", elapsed_ms, None)
        try:
            return Response(response.status, elapsed_ms, json.loads(raw))
        except ValueError:
            return Response("invalid_json", elapsed_ms, None)
    except (OSError, HTTPException) as error:
        connection.close()
        return Response(type(error).__name__, (perf_counter() - start) * 1_000, None)


def requests_for(template: dict, prefix: str, count: int, seed: int) -> tuple[list[Recording], list[Request]]:
    rng = Random(seed)
    # Seed retries and conflicts separately so a retry never races the initial creation.
    existing = [prepare_recording(template, f"{prefix}-s{i:02d}") for i in range(min(32, count))]
    fresh_count = count // 2
    conflict_count = count // 20
    requests = [
        Request(recording, 201, recording.payload)
        for recording in (prepare_recording(template, f"{prefix}-n{i:05d}") for i in range(fresh_count))
    ]
    for i in range(count - fresh_count - conflict_count):
        recording = rng.choice(existing)
        payload = recording.reordered_payload if i % 2 else recording.payload
        requests.append(Request(recording, 200, payload))
    requests.extend(
        Request(recording, 409, recording.conflicting_payload)
        for recording in (rng.choice(existing) for _ in range(conflict_count))
    )
    rng.shuffle(requests)
    return existing, requests


def run_requests(port: int, requests: list[Request], workers: int) -> tuple[list[tuple[Request, Response]], float]:
    starts = []
    gate = Barrier(workers + 1, action=lambda: starts.append(perf_counter()), timeout=20)

    def work(offset: int) -> tuple[list[tuple[Request, Response]], float]:
        connection = HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            gate.wait()
            responses = [(item, request(connection, item)) for item in requests[offset::workers]]
            return responses, perf_counter()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=workers) as executor:
        work_items = [executor.submit(work, i) for i in range(workers)]
        gate.wait()
        results = [worker.result() for worker in work_items]
    elapsed_s = max(finished for _, finished in results) - starts[0]
    return [item for responses, _ in results for item in responses], elapsed_s


def percentiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {f"p{p}_ms": round(ordered[ceil(p * len(ordered) / 100) - 1], 3) for p in (50, 95, 99)}


def summarize(results: list[tuple[Request, Response]], elapsed_s: float) -> tuple[dict, list[str]]:
    durations = []
    statuses: Counter[str] = Counter()
    lane_durations: dict[int, list[float]] = {code: [] for code in LANES}
    lane_success: Counter[int] = Counter()
    failures = []
    for item, response in results:
        statuses[str(response.status)] += 1
        durations.append(response.elapsed_ms)
        lane_durations[item.expected_status].append(response.elapsed_ms)
        valid_body = (
            response.body == {"detail": "Run ID already exists with different telemetry"}
            if item.expected_status == 409
            else response.body == item.recording.summary
        )
        if response.status == item.expected_status and valid_body:
            lane_success[item.expected_status] += 1
        else:
            failures.append(f"{item.recording.run_id}: expected {item.expected_status}, got {response.status} or an unexpected body")
    return ({
        "requests": len(results),
        "elapsed_s": round(elapsed_s, 3),
        "requests_per_second": round(len(results) / elapsed_s, 2),
        "statuses": dict(sorted(statuses.items())),
        "latency": percentiles(durations),
        "lanes": {
            LANES[code]: {
                "requests": len(lane_durations[code]),
                "passed": lane_success[code],
                "latency": percentiles(lane_durations[code]),
            }
            for code in LANES
            if lane_durations[code]
        },
        "invalid_responses": len(failures),
    }, failures)


def audit_persisted(api: LocalApi, existing: list[Recording], requests: list[Request], seed: int) -> list[str]:
    fresh = [item.recording for item in requests if item.expected_status == 201]
    audit_sample = existing + Random(seed).sample(fresh, min(16, len(fresh)))
    failures = []
    for recording in audit_sample:
        replay = api.request("GET", f"/api/runs/{recording.run_id}/samples")
        if replay.status != 200 or replay.body != recording.samples:
            failures.append(f"{recording.run_id}: replay differed from the original fixture")
    return failures


def run_trial(
    api: LocalApi, template: dict, prefix: str, workers: int, writes: int, seed: int, warmup: int,
) -> dict:
    existing, requests = requests_for(template, prefix, writes, seed)
    for recording in existing:
        response = api.request("POST", "/api/runs", recording.payload)
        if response.status != 201 or response.body != recording.summary:
            raise RuntimeError(f"could not seed {recording.run_id}: expected 201, got {response.status}")
    if warmup:
        warmup_requests = [Request(existing[i % len(existing)], 200, existing[i % len(existing)].payload)
                           for i in range(warmup)]
        warmup_results, warmup_seconds = run_requests(api.port, warmup_requests, min(workers, warmup))
        _, warmup_failures = summarize(warmup_results, warmup_seconds)
        if warmup_failures:
            raise RuntimeError(f"warm-up failed: {warmup_failures[0]}")
    results, elapsed_s = run_requests(api.port, requests, workers)
    summary, failures = summarize(results, elapsed_s)
    replay_failures = audit_persisted(api, existing, requests, seed)
    return {
        "concurrency": workers,
        "warmup_requests": warmup,
        "audited_recordings": len(existing) + min(16, writes // 2),
        "replay_mismatches": len(replay_failures),
        "error_examples": (failures + replay_failures)[:8],
        **summary,
    }


def save_report(path: Path, report: dict) -> None:
    """Keep the last complete report even if a later trial is interrupted."""
    checkpoint = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
            checkpoint = Path(temporary.name)
            json.dump(report, temporary, indent=2)
            temporary.write("\n")
        checkpoint.replace(path)
    finally:
        if checkpoint is not None:
            checkpoint.unlink(missing_ok=True)


def main() -> int:
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--compare-port", type=int, help="alternate trials with a second loopback API")
    parser.add_argument("--compare-label", help="label for the second API in paired trials")
    parser.add_argument("--concurrency", type=int, nargs="+", default=[10, 50, 200])
    parser.add_argument("--writes", type=int, default=2_000, help="measured requests per trial")
    parser.add_argument("--trials", type=int, default=2)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=250)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--label", default="local", help="name this configuration in the report")
    parser.add_argument("--output", type=Path, help="write the JSON report to this path")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if args.compare_port is None and args.compare_label is not None:
        parser.error("--compare-label requires --compare-port")
    if args.compare_port is not None and (
        not 1 <= args.compare_port <= 65535 or args.compare_port == args.port
        or not args.compare_label or args.compare_label == args.label
    ):
        parser.error("comparison requires a distinct port and label")
    if not (20 <= args.writes <= 10_000 and 1 <= len(args.concurrency) <= 8):
        parser.error("use 20–10,000 writes and up to 8 concurrency levels")
    if any(not 1 <= level <= min(200, args.writes) for level in args.concurrency):
        parser.error("each concurrency level must be 1–200 and fit within the number of writes")
    if not (1 <= args.trials <= 30 and 1 <= args.samples <= 600 and 0 <= args.warmup <= 2_000):
        parser.error("use 1–30 trials, 1–600 samples, and 0–2,000 warm-up requests")
    if not 0 <= args.seed < 2**53:
        parser.error("seed must be a nonnegative integer below 2**53")

    targets = [(args.label, LocalApi(args.port))]
    if args.compare_port is not None:
        targets.append((args.compare_label, LocalApi(args.compare_port)))
    for _, api in targets:
        schema = api.request("GET", "/openapi.json")
        if schema.status != 200 or not isinstance(schema.body, dict):
            parser.error(f"expected Robot Black Box on loopback port {api.port} ({schema.status})")
        if schema.body.get("info", {}).get("title") != "Robot Black Box" or "post" not in schema.body.get(
            "paths", {}
        ).get("/api/runs", {}):
            parser.error(f"expected a local Robot Black Box API with ingestion enabled on port {api.port}")

    from robot_black_box.simulator import simulate

    template = simulate("benchmark-fixture", seed=args.seed)
    template["samples"] = template["samples"][:args.samples]
    run_prefix = f"bench-{uuid4().hex[:10]}"
    results = []
    report = {
        "label": args.label,
        "started_at_utc": started_at,
        "complete": False,
        "environment": {
            "client_python": platform.python_version(),
            "client_platform": platform.platform(),
            "client_cpu_affinity_count": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count(),
        },
        "workload": {
            "concurrency_levels": args.concurrency,
            "trials_per_level": args.trials,
            "writes_per_trial": args.writes,
            "samples_per_recording": args.samples,
            "warmup_requests_per_trial": args.warmup,
            "fixture_seed": args.seed,
            "fresh_writes_per_trial": args.writes // 2,
            "equivalent_retries_per_trial": args.writes - args.writes // 2 - args.writes // 20,
            "conflicting_writes_per_trial": args.writes // 20,
            "id_prefix": run_prefix,
        },
        "results": results,
    }
    paired = len(targets) == 2
    if paired:
        report["configurations"] = [label for label, _ in targets]
    for trial in range(args.trials):
        # Alternate direction so temperature, cache, and row growth don't always favor one tier.
        levels = args.concurrency if trial % 2 == 0 else list(reversed(args.concurrency))
        # Counterbalance which version runs first. Each pair receives the same seed and workload.
        target_order = targets if trial % 2 == 0 else list(reversed(targets))
        for offset, workers in enumerate(levels):
            prefix = f"{run_prefix}-{trial}-{offset}"
            for label, api in target_order:
                result = run_trial(api, template, prefix, workers, args.writes, args.seed + trial, args.warmup)
                if paired:
                    result.update(configuration=label, pair=trial + 1)
                results.append(result)
                if args.output is not None:
                    save_report(args.output, report)
    report["complete"] = True
    if args.output is not None:
        save_report(args.output, report)
    else:
        print(json.dumps(report, indent=2))
    return int(any(trial["invalid_responses"] or trial["replay_mismatches"] for trial in results))


if __name__ == "__main__":
    raise SystemExit(main())
