import json
import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from robot_black_box.api import create_app


@pytest.fixture
def database_url():
    base_url = os.environ.get("TEST_DATABASE_URL")
    if not base_url:
        pytest.skip("TEST_DATABASE_URL must point to a PostgreSQL test database")
    schema_name = f"rbb_test_{uuid4().hex}"
    schema = sql.Identifier(schema_name)
    with psycopg.connect(base_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            yield make_conninfo(base_url, options=f"-c search_path={schema_name}")
        finally:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.fixture
def client(database_url):
    with TestClient(create_app(database_url)) as test_client:
        yield test_client


@pytest.fixture
def recording():
    def make_sample(channel: str, sequence: int, timestamp: int) -> dict:
        return {
            "channel": channel,
            "sequence": sequence,
            "sample_time_ns": timestamp,
            "arrival_time_ns": timestamp + 3,
            "values": {"linear_x": 0.4},
        }

    return {
        "schema_version": 1,
        "run_id": "run-001",
        "scenario": "test-route",
        "seed": 23,
        "duration_ns": 1_000,
        "samples": [
            make_sample("imu", 2, 200),
            make_sample("wheel_left", 1, 100),
            make_sample("imu", 0, 0),
            make_sample("imu", 1, 100),
        ],
    }


def test_repeated_upload_keeps_one_run_and_its_samples(client, recording):
    assert client.get("/api/health").json() == {"status": "ok"}
    first = client.post("/api/runs", json=recording)
    reordered = deepcopy(recording)
    reordered["samples"].reverse()
    repeated = client.post("/api/runs", json=reordered)
    run_id = recording["run_id"]

    assert first.status_code == 201
    assert repeated.status_code == 200
    assert repeated.json() == first.json()
    assert client.get("/api/runs").json() == [first.json()]
    assert client.get(f"/api/runs/{run_id}").json() == first.json()
    assert len(client.get(f"/api/runs/{run_id}/samples").json()) == 4


def test_concurrent_duplicate_upload_is_idempotent(client, recording):
    with ThreadPoolExecutor(max_workers=2) as pool:
        uploads = list(pool.map(lambda _: client.post("/api/runs", json=recording), range(2)))

    assert sorted(response.status_code for response in uploads) == [200, 201]
    assert len(client.get("/api/runs").json()) == 1
    assert len(client.get(f"/api/runs/{recording['run_id']}/samples").json()) == 4


def test_concurrent_conflicting_first_uploads_keep_only_the_winning_samples(client, recording):
    alternate = deepcopy(recording)
    alternate["samples"][0]["values"]["linear_x"] = 0.8
    start = Barrier(2)

    def upload(payload):
        start.wait(timeout=5)
        return client.post("/api/runs", json=payload)

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(upload, (recording, alternate)))

    assert sorted(reply.status_code for reply in replies) == [201, 409]
    winner = recording if replies[0].status_code == 201 else alternate
    samples = client.get(f"/api/runs/{recording['run_id']}/samples").json()
    assert samples == sorted(
        winner["samples"],
        key=lambda sample: (sample["sample_time_ns"], sample["channel"], sample["sequence"]),
    )


def test_failed_copy_rolls_back_the_run_and_all_samples(client, database_url, recording):
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute("ALTER TABLE samples ADD CONSTRAINT reject_one_test_reading CHECK (sequence <> 1)")
        with pytest.raises(psycopg.errors.CheckViolation):
            client.post("/api/runs", json=recording)
        assert connection.execute("SELECT count(*) FROM runs").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM samples").fetchone() == (0,)
        connection.execute("ALTER TABLE samples DROP CONSTRAINT reject_one_test_reading")

    assert client.post("/api/runs", json=recording).status_code == 201


def test_reusing_run_id_with_changed_telemetry_returns_409(client, recording):
    assert client.post("/api/runs", json=recording).status_code == 201
    changed = deepcopy(recording)
    changed["samples"][0]["values"]["linear_x"] = 0.8

    assert client.post("/api/runs", json=changed).status_code == 409
    saved = client.get(f"/api/runs/{recording['run_id']}/samples").json()
    assert len(saved) == 4
    assert saved[-1]["values"] == {"linear_x": 0.4}


def test_samples_time_window_is_half_open_and_uses_capture_time(client, recording):
    assert client.post("/api/runs", json=recording).status_code == 201
    url = f"/api/runs/{recording['run_id']}/samples"

    result = client.get(url, params={"channel": "imu", "start_ns": 100, "end_ns": 200})
    assert result.status_code == 200
    assert [(sample["sequence"], sample["sample_time_ns"]) for sample in result.json()] == [
        (1, 100),
    ]
    assert client.get(url, params={"end_ns": 102}).json()[-1]["arrival_time_ns"] == 103
    assert client.get(url, params={"start_ns": 200, "end_ns": 200}).json() == []
    assert client.get(url, params={"start_ns": 201, "end_ns": 200}).status_code == 422


def test_missing_run_returns_404(client):
    assert client.get("/api/runs/run-401").status_code == 404
    assert client.get("/api/runs/run-401/samples").status_code == 404


def test_rejects_duplicate_sample_keys_and_non_finite_numbers(client, recording):
    duplicate = deepcopy(recording)
    duplicate["samples"].append(duplicate["samples"][0])
    assert client.post("/api/runs", json=duplicate).status_code == 422

    recording["samples"][0]["values"]["linear_x"] = float("nan")
    response = client.post(
        "/api/runs",
        content=json.dumps(recording),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    assert client.get("/api/runs").json() == []


def test_startup_seeds_read_only_demo_and_serves_explorer(database_url, recording, tmp_path: Path):
    recordings_dir = tmp_path / "recordings"
    recordings_dir.mkdir()
    (recordings_dir / "run-001.json").write_text(json.dumps(recording), encoding="utf-8")
    (recordings_dir / "fault-manifest.json").write_text('{"private":"truth"}', encoding="utf-8")
    explorer_dir = tmp_path / "web"
    explorer_dir.mkdir()
    (explorer_dir / "index.html").write_text("<title>Robot Black Box</title>", encoding="utf-8")

    app = create_app(
        database_url,
        demo_recordings_dir=recordings_dir,
        enable_ingest=False,
        explorer_dir=explorer_dir,
    )
    with TestClient(app) as client:
        assert "Robot Black Box" in client.get("/").text
        assert client.get("/api/runs").json()[0]["sample_count"] == 4
        assert client.get("/fault-manifest.json").status_code == 404
        assert client.post("/api/runs", json=recording).status_code == 405
