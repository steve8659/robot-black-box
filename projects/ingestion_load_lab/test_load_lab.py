import json
from threading import Lock

import pytest

from projects.ingestion_load_lab.load_lab import (
    LocalApi,
    Response,
    percentiles,
    prepare_recording,
    verify_contract,
)


@pytest.fixture
def recordings():
    template = {
        "schema_version": 1,
        "scenario": "smoke-test",
        "seed": 42,
        "duration_ns": 100,
        "samples": [
            {
                "channel": "imu",
                "sequence": index,
                "sample_time_ns": index,
                "arrival_time_ns": index + 1,
                "values": {"yaw": float(index)},
            }
            for index in (2, 1)
        ],
    }
    return [prepare_recording(template, name) for name in ("sample-one", "sample-two")]


def test_retry_reorders_samples_and_conflict_changes_a_sample_for_same_run(recordings):
    fixture = recordings[0]
    original = json.loads(fixture.payload)
    reordered = json.loads(fixture.reordered_payload)
    conflict = json.loads(fixture.conflicting_payload)
    assert original["run_id"] == reordered["run_id"] == conflict["run_id"]
    assert original["samples"][::-1] == reordered["samples"] == fixture.samples
    assert conflict["samples"][0]["values"] == {"yaw": 3.0}
    assert conflict["samples"][1] == original["samples"][1]


@pytest.mark.parametrize("partial_replay", [False, True])
def test_contract_detects_a_partial_write_even_with_correct_status_codes(monkeypatch, recordings, partial_replay):
    posted = set()
    lock = Lock()
    by_id = {recording.run_id: recording for recording in recordings}

    def respond(_api, method, path, body=None):
        if method == "POST":
            fixture = by_id[json.loads(body)["run_id"]]
            if body == fixture.conflicting_payload:
                return Response(409, 5.0, {"detail": "conflict"})
            with lock:
                status = 200 if fixture.run_id in posted else 201
                posted.add(fixture.run_id)
            return Response(status, 3.0, fixture.summary)
        if path == "/api/runs":
            return Response(200, 1.0, [recording.summary for recording in recordings])
        fixture = by_id[path.split("/")[3]]
        samples = fixture.samples[:-1] if partial_replay and fixture is recordings[0] else fixture.samples
        return Response(200, 1.0, samples)

    monkeypatch.setattr(LocalApi, "request", respond)
    report = verify_contract(LocalApi(8000), recordings, deliveries=4, workers=3)
    assert report["duplicate_delivery"]["outcomes"] == {"200": 6, "201": 2}
    assert report["conflicting_delivery"]["outcomes"] == {"409": 2}
    assert report["verified_recordings"] == (1 if partial_replay else 2)
    assert report["result"] == ("fail" if partial_replay else "pass")
    if partial_replay:
        assert any("stored telemetry differed" in violation for violation in report["violations"])


def test_nearest_rank_percentiles_are_computed_from_unrounded_observations():
    values = list(range(20, 0, -1))
    assert percentiles(values) == {"p50_ms": 10, "p95_ms": 19}
