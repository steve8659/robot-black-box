from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from projects.simulation_queue.worker_queue import LeaseLost, NS_PER_MS, SimulationQueue


def test_atomic_claim_allows_one_worker_per_job(tmp_path):
    queue = SimulationQueue(tmp_path / "jobs.sqlite3")
    queue.submit("job", 42)
    gate = Barrier(8)

    def race():
        gate.wait(timeout=5)
        return queue.claim(10_000)

    with ThreadPoolExecutor(max_workers=8) as workers:
        results = list(workers.map(lambda _: race(), range(8)))
    leases = [lease for lease in results if lease is not None]
    assert len(leases) == 1
    assert (leases[0].job_id, leases[0].attempt) == ("job", 1)


def test_expired_worker_cannot_overwrite_recovered_result(tmp_path):
    database = tmp_path / "jobs.sqlite3"
    now = [1]
    def clock_ns():
        return now[0]

    queue = SimulationQueue(database, clock_ns=clock_ns)
    queue.submit("job", 42, drop_imu=True)
    original = queue.claim(10)
    assert original is not None
    now[0] += 10 * NS_PER_MS
    with pytest.raises(LeaseLost):
        queue.complete(original, {"samples": []}, 0)

    restarted = SimulationQueue(database, clock_ns=clock_ns)
    reclaimed = restarted.claim(10)
    assert reclaimed is not None
    assert reclaimed.attempt == 2
    assert reclaimed.drop_imu
    result = {"samples": [{"channel": "imu", "sequence": 0}]}
    restarted.complete(reclaimed, result, 2.5)
    with pytest.raises(LeaseLost):
        queue.complete(original, {"samples": []}, 0)
    assert queue.recording("job") == result
    assert queue.status("job")["samples"] == 1


def test_duplicate_config_is_idempotent_and_conflicting_config_is_rejected(tmp_path):
    database = tmp_path / "jobs.sqlite3"
    queue = SimulationQueue(database)
    assert queue.submit("job", 1)
    assert not SimulationQueue(database).submit("job", 1)
    with pytest.raises(ValueError, match="different configuration"):
        queue.submit("job", 2)
    lease = queue.claim(30_000)
    assert lease is not None
    queue.complete(lease, {"samples": []}, 1)
    assert not queue.submit("job", 1)
    assert queue.status("job")["state"] == "completed"
    assert queue.claim(30_000) is None


def test_failures_retry_and_stop_at_the_configured_limit(tmp_path):
    queue = SimulationQueue(tmp_path / "jobs.sqlite3")
    queue.submit("job", 1, max_attempts=2)
    original = queue.claim(10_000)
    assert original is not None
    queue.fail(original, "worker error")
    assert queue.status("job")["state"] == "queued"

    retry = queue.claim(10_000)
    assert retry is not None
    assert retry.attempt == 2
    with pytest.raises(LeaseLost):
        queue.fail(original, "stale worker error")
    queue.fail(retry, "final worker error")
    assert queue.status("job")["last_error"] == "final worker error"
    assert queue.status("job")["state"] == "failed"
    assert queue.claim(10_000) is None


def test_final_expired_lease_is_not_retried(tmp_path):
    now = [1]
    queue = SimulationQueue(tmp_path / "jobs.sqlite3", clock_ns=lambda: now[0])
    queue.submit("job", 1, max_attempts=1)
    lease = queue.claim(10)
    assert lease is not None
    now[0] = lease.until_ns
    assert queue.claim(10) is None
    assert queue.status("job")["state"] == "failed"
    assert queue.status("job")["last_error"] == "lease expired"
