from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from projects.incident_summaries.summary_queue import PostgresSummaryQueue, work_one
from projects.simulation_queue.postgres_queue import DeliveryError, LeaseLost, PostgresSimulationQueue, dispatch_one
from projects.telemetry_validation.benchmark import Packet
from robot_black_box.api import create_app


@pytest.fixture
def dsn():
    base = os.environ.get("TEST_DATABASE_URL")
    if not base:
        pytest.skip("set TEST_DATABASE_URL to exercise PostgreSQL summary jobs")
    name = f"rbb_summary_test_{uuid4().hex}"
    schema = sql.Identifier(name)
    with psycopg.connect(base, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            yield make_conninfo(base, options=f"-c search_path={name} -c lock_timeout=2000")
        finally:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.fixture
def api(dsn):
    with TestClient(create_app(dsn, enable_ingest=True)) as client:
        yield client


@pytest.fixture
def queue(dsn, api):
    with PostgresSummaryQueue(dsn) as instance:
        instance.initialize()
        yield instance


def recording(run_id: str) -> dict:
    return {
        "run_id": run_id, "schema_version": 1, "scenario": "untrusted description", "seed": 42,
        "duration_ns": 100, "samples": [
            {"channel": "imu", "sequence": 0, "sample_time_ns": 0, "arrival_time_ns": 1,
             "values": {"untrusted sensor label": 1.2}}
        ],
    }


def test_init_waits_for_ingest_schema(dsn):
    with PostgresSummaryQueue(dsn) as queue:
        with pytest.raises(RuntimeError, match="start the telemetry API"):
            queue.initialize()


def test_workers_skip_locked_jobs_and_cannot_claim_the_same_run(queue, api, dsn):
    for run_id in ("older", "later", "contended"):
        assert api.post("/api/runs", json=recording(run_id)).status_code == 201
        assert queue.submit(run_id)
        assert not queue.submit(run_id)
    with pytest.raises(KeyError, match="unknown telemetry run"):
        queue.submit("missing")
    with psycopg.connect(dsn) as connection:
        connection.execute("SELECT run_id FROM rbb_incident_summary_jobs WHERE run_id = 'older' FOR UPDATE")
        assert queue.claim("first-host", 30).run_id == "later"
        gate = Barrier(4)

        def claim(index):
            with PostgresSummaryQueue(dsn) as peer:
                gate.wait(timeout=5)
                return peer.claim(f"worker-{index}", 30)

        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(claim, range(4)))
        assert [lease.run_id for lease in results if lease is not None] == ["contended"]
    assert queue.claim("second-host", 30).run_id == "older"


def test_stale_worker_cannot_commit_after_waiting_past_expiry(queue, api, dsn):
    assert api.post("/api/runs", json=recording("claim")).status_code == 201
    assert queue.submit("claim")
    lease = queue.claim("stale", 1.2)
    app_name = "rbb-summary-completion-waiter"
    with PostgresSummaryQueue(make_conninfo(dsn, application_name=app_name)) as writer:
        with ThreadPoolExecutor(max_workers=1) as worker:
            with psycopg.connect(dsn) as blocker, psycopg.connect(dsn, autocommit=True) as observer:
                blocker.execute("SELECT run_id FROM rbb_incident_summary_jobs WHERE run_id = 'claim' FOR UPDATE")
                completion = worker.submit(writer.complete, lease, {"status": "stale"}, 1.0)
                stop_at = monotonic() + 0.8
                while monotonic() < stop_at:
                    pending = observer.execute(
                        "SELECT 1 FROM pg_stat_activity WHERE application_name = %s AND wait_event_type = 'Lock'",
                        (app_name,),
                    ).fetchone()
                    if pending:
                        break
                    sleep(0.01)
                else:
                    pytest.fail("the competing completion did not wait on the row lock before expiry")
                blocker.execute("""
                    SELECT pg_sleep(greatest(extract(epoch FROM lease_until - clock_timestamp()), 0) + 0.03)
                    FROM rbb_incident_summary_jobs WHERE run_id = 'claim'
                    """)
            with pytest.raises(LeaseLost):
                completion.result(timeout=3)
    winner = queue.claim("replacement", 30)
    assert winner.generation == 2
    queue.complete(winner, {"status": "insufficient_evidence"}, 2.0)
    with pytest.raises(LeaseLost):
        queue.complete(lease, {"status": "stale"}, 1.0)
    assert queue.status("claim")["result"] == {"status": "insufficient_evidence"}


def test_worker_retries_without_storing_prompt_or_model_error_text(queue, api, dsn):
    assert api.post("/api/runs", json=recording("retry")).status_code == 201
    assert queue.submit("retry", max_attempts=2)

    def fail(_packets):
        raise RuntimeError("untrusted text from a provider")

    assert work_one(queue, "worker", 30, fail)
    assert queue.status("retry")["state"] == "queued"
    assert queue.status("retry")["last_error"] == "RuntimeError"
    assert not work_one(queue, "worker", 30, fail)
    with psycopg.connect(dsn) as connection:
        connection.execute("UPDATE rbb_incident_summary_jobs SET available_at = clock_timestamp() - interval '1 second'")

    def summarize(packets):
        assert packets == (Packet("imu", 0, 0, 1),)
        return {"source": "rule", "summary": {"status": "insufficient_evidence", "claims": []}}

    assert work_one(queue, "worker", 30, summarize)
    status = queue.status("retry")
    assert status["attempts"] == 2
    assert status["state"] == "completed"
    assert status["result"]["summary"]["status"] == "insufficient_evidence"


def test_lost_receipt_atomically_enqueues_one_summary_after_retry(queue, api, dsn):
    with PostgresSimulationQueue(dsn) as simulation:
        simulation.initialize()
        simulation.submit("outbox-retry", 42)
        job = simulation.claim("simulator", 30)
        simulation.complete(job, recording("outbox-retry"), 1)
        responses = []

        def post(payload):
            response = api.post("/api/runs", json=payload)
            responses.append(response.status_code)
            if len(responses) == 1:
                raise DeliveryError("ingest committed before receipt was lost")
            return response.status_code

        assert dispatch_one(simulation, "publisher-a", 30, post, enqueue_summary=True)
        with pytest.raises(KeyError):
            queue.status("outbox-retry")
        with psycopg.connect(dsn) as connection:
            connection.execute("UPDATE rbb_simulation_outbox SET available_at = clock_timestamp() - interval '1 second'")
        assert dispatch_one(simulation, "publisher-b", 30, post, enqueue_summary=True)
        assert simulation.status("outbox-retry")["delivery_state"] == "delivered"
        assert responses == [201, 200]
        assert queue.status("outbox-retry")["state"] == "queued"
        assert not queue.submit("outbox-retry")


def test_failed_enqueue_rolls_back_delivery_acknowledgement(api, dsn):
    with PostgresSimulationQueue(dsn) as simulation:
        simulation.initialize()
        simulation.submit("uninitialized-summary", 42)
        job = simulation.claim("simulator", 30)
        simulation.complete(job, recording("uninitialized-summary"), 1)
        delivery = simulation.claim_delivery("publisher", 30)
        assert api.post("/api/runs", json=delivery.recording).status_code == 201
        with pytest.raises(psycopg.errors.UndefinedTable):
            simulation.record_delivery(delivery, enqueue_summary=True)
        assert simulation.status("uninitialized-summary")["delivery_state"] == "publishing"
        with PostgresSummaryQueue(dsn) as queue:
            queue.initialize()
            simulation.record_delivery(delivery, enqueue_summary=True)
            assert queue.status("uninitialized-summary")["state"] == "queued"
