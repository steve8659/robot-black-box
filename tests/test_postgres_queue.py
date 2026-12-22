import os
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from time import monotonic, sleep
from types import ModuleType
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from projects.simulation_queue.postgres_queue import (
    DeliveryError,
    LeaseLost,
    PostgresSimulationQueue,
    dispatch_one,
    simulate_one,
)
from robot_black_box.api import create_app


@pytest.fixture
def dsn():
    base = os.environ.get("TEST_DATABASE_URL")
    if not base:
        pytest.skip("set TEST_DATABASE_URL to exercise PostgreSQL concurrency")
    schema_name = f"rbb_queue_test_{uuid4().hex}"
    schema = sql.Identifier(schema_name)
    with psycopg.connect(base, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            yield make_conninfo(base, options=f"-c search_path={schema_name} -c lock_timeout=2000")
        finally:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.fixture
def queue(dsn):
    with PostgresSimulationQueue(dsn) as instance:
        instance.initialize()
        yield instance


def recording(job_id: str, seed: int) -> dict:
    return {
        "run_id": job_id, "schema_version": 1, "scenario": "queue-test", "seed": seed,
        "duration_ns": 100, "samples": [
            {"channel": "imu", "sequence": 0, "sample_time_ns": 0, "arrival_time_ns": 1, "values": {"z": 1.2}}
        ],
    }


def expire_job(dsn):
    with psycopg.connect(dsn) as connection:
        connection.execute("UPDATE rbb_simulation_jobs SET lease_until = clock_timestamp() - interval '1 second'")


def expire_delivery(dsn):
    with psycopg.connect(dsn) as connection:
        connection.execute("UPDATE rbb_simulation_outbox SET lease_until = clock_timestamp() - interval '1 second'")


def make_delivery_due(dsn):
    with psycopg.connect(dsn) as connection:
        connection.execute("UPDATE rbb_simulation_outbox SET available_at = clock_timestamp() - interval '1 second'")


def test_concurrent_bootstrap_and_submission_are_idempotent(dsn):
    gate = Barrier(4)

    def submit():
        with PostgresSimulationQueue(dsn) as instance:
            gate.wait(timeout=7)
            instance.initialize()
            return instance.submit("same", 42)

    with ThreadPoolExecutor(max_workers=4) as workers:
        responses = list(workers.map(lambda _index: submit(), range(4)))
    assert sorted(responses) == [False, False, False, True]
    with PostgresSimulationQueue(dsn) as instance:
        with pytest.raises(ValueError, match="different configuration"):
            instance.submit("same", 43)


def test_worker_claims_later_job_while_oldest_job_is_locked(queue, dsn):
    queue.submit("older", 1)
    queue.submit("later", 2)
    with psycopg.connect(dsn) as connection:
        connection.execute("SELECT job_id FROM rbb_simulation_jobs WHERE job_id = 'older' FOR UPDATE")
        with PostgresSimulationQueue(dsn) as second_host:
            lease = second_host.claim("remote-b", 30)
            assert lease.job_id == "later"
            assert lease.generation == 1
        assert queue.claim("remote-c", 30) is None
    lease = queue.claim("remote-a", 30)
    assert lease.job_id == "older"
    assert lease.generation == 1


def test_late_result_from_expired_lease_is_rejected(queue, dsn):
    queue.submit("run", 42)
    stale = queue.claim("lost-host", 30)
    expire_job(dsn)
    with pytest.raises(LeaseLost):
        queue.complete(stale, recording("run", 42), 1.0)
    with PostgresSimulationQueue(dsn) as second_host:
        replacement = second_host.claim("new-host", 30)
        assert replacement.generation == 2
        replacement_payload = recording("run", 42)
        with pytest.raises(ValueError, match="job ID and seed"):
            second_host.complete(replacement, recording("run", 7), 2.0)
        second_host.complete(replacement, replacement_payload, 2.0)
    with pytest.raises(LeaseLost):
        queue.complete(stale, recording("run", 42), 1.0)
    with pytest.raises(LeaseLost):
        queue.complete(replacement, replacement_payload, 2.0)
    assert queue.recording("run") == replacement_payload
    assert queue.status("run")["delivery_state"] == "pending"
    assert queue.stats() == {
        "jobs_by_state": {"queued": 0, "running": 0, "completed": 1, "failed": 0},
        "results_by_delivery_state": {"pending": 1, "publishing": 0, "delivered": 0, "dead": 0},
        "simulation_retries": 1, "delivery_retries": 0, "mean_simulation_ms": 2.0,
    }


def test_completion_is_rejected_when_lease_expires_while_waiting_for_lock(queue, dsn):
    queue.submit("contended", 42)
    writer_name = "rbb-waiting-completion"
    with PostgresSimulationQueue(make_conninfo(dsn, application_name=writer_name)) as writer:
        with ThreadPoolExecutor(max_workers=1) as worker:
            lease = queue.claim("remote", 1.2)
            with psycopg.connect(dsn) as blocker, psycopg.connect(dsn, autocommit=True) as observer:
                blocker.execute("SELECT job_id FROM rbb_simulation_jobs WHERE job_id = 'contended' FOR UPDATE")
                completion = worker.submit(writer.complete, lease, recording("contended", 42), 1.0)
                stop_at = monotonic() + 0.8
                while monotonic() < stop_at:
                    locked = observer.execute(
                        "SELECT 1 FROM pg_stat_activity WHERE application_name = %s AND wait_event_type = 'Lock'",
                        (writer_name,),
                    ).fetchone()
                    if locked:
                        break
                    sleep(0.01)
                else:
                    pytest.fail("the competing completion did not wait on the row lock before expiry")
                blocker.execute("""
                    SELECT pg_sleep(greatest(extract(epoch FROM lease_until - clock_timestamp()), 0) + 0.03)
                    FROM rbb_simulation_jobs WHERE job_id = 'contended'
                    """)
            with pytest.raises(LeaseLost):
                completion.result(timeout=3)
    assert queue.status("contended")["delivery_state"] is None


def test_retry_waits_for_backoff_and_fails_after_final_lease_expires(queue, dsn):
    queue.submit("expired", 42, max_attempts=2)
    first = queue.claim("first-host", 30)
    queue.fail(first, "temporary error")
    assert queue.claim("next-host", 30) is None
    with psycopg.connect(dsn) as connection:
        connection.execute("UPDATE rbb_simulation_jobs SET available_at = clock_timestamp() - interval '1 second'")
    final = queue.claim("next-host", 30)
    assert final.generation == 2
    expire_job(dsn)
    assert queue.claim("next-host", 30) is None
    assert queue.status("expired")["state"] == "failed"
    assert queue.status("expired")["delivery_state"] is None


def test_lost_ingestion_response_is_retried_without_duplicate_recordings(queue, dsn):
    queue.submit("replay", 42)
    lease = queue.claim("simulator", 30)
    expected = recording("replay", 42)
    queue.complete(lease, expected, 1)
    with TestClient(create_app(dsn, enable_ingest=True)) as api:
        statuses = []

        def post(payload):
            assert payload == expected
            response = api.post("/api/runs", json=payload)
            statuses.append(response.status_code)
            if len(statuses) == 1:
                raise DeliveryError("connection closed after the server accepted the run")
            return response.status_code

        assert dispatch_one(queue, "publisher-a", 30, post)
        assert queue.status("replay")["delivery_state"] == "pending"
        assert api.get("/api/runs/replay/samples").json() == expected["samples"]
        make_delivery_due(dsn)
        assert dispatch_one(queue, "publisher-b", 30, post)
        assert queue.status("replay")["delivery_state"] == "delivered"
        assert statuses == [201, 200]
        assert [entry["run_id"] for entry in api.get("/api/runs").json()] == ["replay"]
        assert queue.stats()["delivery_retries"] == 1


def test_outbox_fences_an_expired_publisher_and_records_terminal_conflict(queue, dsn):
    queue.submit("same-key", 42)
    job = queue.claim("simulator", 30)
    queue.complete(job, recording("same-key", 42), 1)
    stale = queue.claim_delivery("publisher-a", 30)
    expire_delivery(dsn)
    winning = queue.claim_delivery("publisher-b", 30)
    assert stale.generation == 1
    assert winning.generation == 2
    with pytest.raises(LeaseLost):
        queue.record_delivery(stale)
    queue.record_delivery(winning, DeliveryError("ingestion returned HTTP 409", retryable=False, status=409))
    assert queue.status("same-key")["delivery_state"] == "dead"
    assert queue.status("same-key")["delivery_error"] == "ingestion returned HTTP 409"
    assert queue.claim_delivery("publisher-c", 30) is None


def test_renewal_cannot_resurrect_an_expired_generation(queue, dsn):
    queue.submit("expired", 42)
    lease = queue.claim("first", 10)
    assert lease is not None
    expire_job(dsn)
    with pytest.raises(LeaseLost):
        queue.renew(lease, 10)
    next_lease = queue.claim("second", 10)
    assert next_lease is not None and next_lease.generation == lease.generation + 1


def test_running_worker_renews_job_past_original_deadline(queue, monkeypatch):
    queue.submit("slow", 42)
    started, finish = Event(), Event()

    def slow_simulate(job_id, *, seed, drop_imu):
        started.set()
        assert finish.wait(5)
        return recording(job_id, seed)

    simulator = ModuleType("robot_black_box.simulator")
    simulator.simulate = slow_simulate
    monkeypatch.setitem(sys.modules, simulator.__name__, simulator)
    with ThreadPoolExecutor(max_workers=1) as workers:
        result = workers.submit(simulate_one, queue, "first", 0.6)
        try:
            assert started.wait(5)
            sleep(0.9)
            assert queue.claim("second", 5, job_id="slow") is None
        finally:
            finish.set()
        assert result.result(timeout=5)
    assert queue.status("slow")["state"] == "completed"
