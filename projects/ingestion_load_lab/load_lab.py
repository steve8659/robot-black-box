"""Measure the recording API's duplicate-write contract under bounded local load."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
import json
from math import ceil
from time import perf_counter
from uuid import uuid4


MAX_RESPONSE_BYTES = 2_000_000


@dataclass(frozen=True)
class Response:
    status: int | str
    elapsed_ms: float
    body: object


@dataclass(frozen=True)
class LocalApi:
    port: int

    def request(self, method: str, path: str, body: bytes | None = None) -> Response:
        start = perf_counter()
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"} if body is not None else {}
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            elapsed_ms = (perf_counter() - start) * 1000
            if len(raw) > MAX_RESPONSE_BYTES:
                return Response("oversized_response", elapsed_ms, None)
            try:
                return Response(response.status, elapsed_ms, json.loads(raw))
            except ValueError:
                return Response("invalid_json", elapsed_ms, None)
        except (OSError, HTTPException) as error:
            return Response(type(error).__name__, (perf_counter() - start) * 1000, None)
        finally:
            connection.close()


@dataclass(frozen=True)
class Recording:
    run_id: str
    summary: dict
    samples: list[dict]
    payload: bytes
    reordered_payload: bytes
    conflicting_payload: bytes


def encode(payload: dict) -> bytes:
    return json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()


def prepare_recording(template: dict, run_id: str) -> Recording:
    base = {**template, "run_id": run_id}
    samples = sorted(
        base["samples"], key=lambda sample: (sample["sample_time_ns"], sample["channel"], sample["sequence"])
    )
    summary = {key: value for key, value in base.items() if key != "samples"}
    summary["sample_count"] = len(samples)
    summary["channels"] = sorted({sample["channel"] for sample in samples})
    first, *remaining = base["samples"]
    field = next(iter(first["values"]))
    changed = {**first, "values": {**first["values"], field: first["values"][field] + 1.0}}
    return Recording(
        run_id=run_id,
        summary=summary,
        samples=samples,
        payload=encode(base),
        reordered_payload=encode({**base, "samples": base["samples"][::-1]}),
        conflicting_payload=encode({**base, "samples": [changed, *remaining]}),
    )


def percentiles(durations: list[float]) -> dict[str, float]:
    ordered = sorted(durations)
    return {f"p{p}_ms": round(ordered[ceil(p * len(ordered) / 100) - 1], 3) for p in (50, 95)}


def summarize_responses(responses: list[Response], elapsed_s: float) -> dict:
    return {
        "requests": len(responses),
        "outcomes": dict(sorted(Counter(str(response.status) for response in responses).items())),
        "requests_per_second": round(len(responses) / elapsed_s, 2),
        "latency": percentiles([response.elapsed_ms for response in responses]),
    }


def verify_contract(
    api: LocalApi,
    recordings: list[Recording],
    deliveries: int,
    workers: int,
) -> dict:
    def post(payload: bytes) -> Response:
        return api.request("POST", "/api/runs", payload)

    submitted = [
        recording.reordered_payload if attempt % 2 else recording.payload
        for attempt in range(deliveries)
        for recording in recordings
    ]
    conflicts = [recording.conflicting_payload for recording in recordings]
    with ThreadPoolExecutor(max_workers=workers) as executor:
        start = perf_counter()
        retry_responses = list(executor.map(post, submitted))
        retry_seconds = perf_counter() - start
        start = perf_counter()
        conflict_responses = list(executor.map(post, conflicts))
        conflict_seconds = perf_counter() - start

    violations = []
    listing = api.request("GET", "/api/runs")
    if listing.status != 200 or not isinstance(listing.body, list):
        violations.append(f"List runs returned {listing.status} or an invalid response.")
        listed = []
    else:
        listed = [row for row in listing.body if isinstance(row, dict)]

    verified_recordings = 0
    for index, recording in enumerate(recordings):
        results = retry_responses[index::len(recordings)]
        outcomes = Counter(response.status for response in results)
        problems = []
        if outcomes != {201: 1, 200: deliveries - 1}:
            problems.append(f"duplicate delivery responses were {dict(outcomes)}")
        if any(response.body != recording.summary for response in results):
            problems.append("at least one duplicate delivery summary differed")
        if conflict_responses[index].status != 409:
            problems.append(f"conflicting delivery returned {conflict_responses[index].status}")
        if [row for row in listed if row.get("run_id") == recording.run_id] != [recording.summary]:
            problems.append("runs listing did not contain exactly one matching summary")
        replay = api.request("GET", f"/api/runs/{recording.run_id}/samples")
        if replay.status != 200 or replay.body != recording.samples:
            problems.append("the stored telemetry differed from the original fixture")
        if problems:
            violations.extend(f"{recording.run_id}: {problem}." for problem in problems)
        else:
            verified_recordings += 1

    return {
        "result": "pass" if not violations else "fail",
        "scenario": {
            "unique_recordings": len(recordings),
            "deliveries_per_recording": deliveries,
            "samples_per_recording": len(recordings[0].samples),
            "max_parallel_requests": workers,
        },
        "duplicate_delivery": summarize_responses(retry_responses, retry_seconds),
        "conflicting_delivery": summarize_responses(conflict_responses, conflict_seconds),
        "verified_recordings": verified_recordings,
        "verified_samples": verified_recordings * len(recordings[0].samples),
        "violations": violations,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000, help="local Robot Black Box API port")
    parser.add_argument("--runs", type=int, choices=range(1, 17), metavar="1..16", default=4)
    parser.add_argument("--deliveries", type=int, choices=range(2, 9), metavar="2..8", default=4)
    parser.add_argument("--workers", type=int, choices=range(1, 9), metavar="1..8", default=4)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    api = LocalApi(args.port)
    schema = api.request("GET", "/openapi.json")
    if schema.status != 200 or not isinstance(schema.body, dict):
        parser.error(f"expected Robot Black Box at http://127.0.0.1:{args.port} ({schema.status})")
    if schema.body.get("info", {}).get("title") != "Robot Black Box" or "post" not in schema.body.get(
        "paths", {}
    ).get("/api/runs", {}):
        parser.error("expected a local Robot Black Box API with ingestion enabled")

    from robot_black_box.simulator import simulate

    template = simulate("fixture", seed=42)
    prefix = f"loadlab-{uuid4().hex[:12]}"
    recordings = [prepare_recording(template, f"{prefix}-{index:02d}") for index in range(args.runs)]
    report = verify_contract(api, recordings, args.deliveries, args.workers)
    print(json.dumps({"run_prefix": prefix, "seed": 42, **report}, indent=2))
    return 0 if report["result"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
