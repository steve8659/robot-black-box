"""Run durable MuJoCo jobs across hosts and deliver their recordings to the replay API."""

from argparse import ArgumentParser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
from math import isfinite
from os import environ, getpid
import re
from signal import SIGINT, SIGTERM, signal
from socket import gethostname
from threading import Event, Thread
from time import monotonic, sleep
from typing import Self
from urllib.parse import urlsplit
from uuid import uuid4

from psycopg import InterfaceError, OperationalError
from psycopg.errors import LockNotAvailable
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from robot_black_box.models import MAX_SAFE_INTEGER, Recording


SCHEMA = """
CREATE TABLE IF NOT EXISTS rbb_simulation_jobs (
    job_id text PRIMARY KEY,
    seed bigint NOT NULL,
    drop_imu boolean NOT NULL,
    max_attempts integer NOT NULL CHECK (max_attempts BETWEEN 1 AND 20),
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'running', 'completed', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND max_attempts),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_owner text,
    lease_until timestamptz,
    result jsonb,
    runtime_ms double precision,
    last_error text,
    CHECK ((lease_owner IS NULL) = (lease_until IS NULL)),
    CHECK ((state = 'running') = (lease_owner IS NOT NULL)),
    CHECK ((state = 'completed') = (result IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS rbb_jobs_available
    ON rbb_simulation_jobs (available_at, job_id) WHERE state = 'queued';
CREATE INDEX IF NOT EXISTS rbb_jobs_lease
    ON rbb_simulation_jobs (lease_until, job_id) WHERE state = 'running';
CREATE TABLE IF NOT EXISTS rbb_simulation_outbox (
    job_id text PRIMARY KEY REFERENCES rbb_simulation_jobs (job_id),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'publishing', 'delivered', 'dead')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 8),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_owner text,
    lease_until timestamptz,
    last_error text,
    CHECK ((lease_owner IS NULL) = (lease_until IS NULL)),
    CHECK ((state = 'publishing') = (lease_owner IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS rbb_outbox_available
    ON rbb_simulation_outbox (available_at, job_id) WHERE state = 'pending';
CREATE INDEX IF NOT EXISTS rbb_outbox_lease
    ON rbb_simulation_outbox (lease_until, job_id) WHERE state = 'publishing';
"""

JOB_STATES = ("queued", "running", "completed", "failed")
OUTBOX_STATES = ("pending", "publishing", "delivered", "dead")
DATABASE_UNAVAILABLE = (OperationalError, InterfaceError)


class LeaseLost(RuntimeError):
    """The worker no longer owns a live lease for this generation."""


class DeliveryError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = True, status: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


@dataclass(frozen=True)
class JobLease:
    job_id: str
    worker_id: str
    generation: int
    seed: int
    drop_imu: bool


@dataclass(frozen=True)
class DeliveryLease:
    job_id: str
    worker_id: str
    generation: int
    recording: dict


def validate_lease(worker_id: str, seconds: float) -> None:
    if not 1 <= len(worker_id) <= 128 or "\x00" in worker_id:
        raise ValueError("worker ID must contain 1 to 128 characters")
    if not isfinite(seconds) or not 0.05 <= seconds <= 86_400:
        raise ValueError("lease length must be between 0.05 seconds and 24 hours")


def retry_seconds(generation: int) -> float:
    return min(60.0, 0.5 * 2 ** (generation - 1))


class PostgresQueueConnections:
    def __init__(self, database_url: str, *, wait_for_database: bool = True):
        self.wait_for_database = wait_for_database
        self.pool = ConnectionPool(
            database_url, min_size=1, max_size=4, timeout=5,
            kwargs={"row_factory": dict_row}, open=False,
        )

    def __enter__(self) -> Self:
        self.pool.open(wait=self.wait_for_database)
        return self

    def __exit__(self, *exc: object) -> None:
        self.pool.close()


class PostgresSimulationQueue(PostgresQueueConnections):
    def initialize(self) -> None:
        with self.pool.connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('rbb-simulation-queue-schema-v1'))")
            connection.execute(SCHEMA)

    def submit(self, job_id: str, seed: int, drop_imu: bool = False, max_attempts: int = 3) -> bool:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", job_id):
            raise ValueError("job ID must be a valid Robot Black Box run ID")
        if type(seed) is not int or not 0 <= seed <= MAX_SAFE_INTEGER:
            raise ValueError(f"seed must be an integer between 0 and {MAX_SAFE_INTEGER}")
        if type(drop_imu) is not bool:
            raise ValueError("drop_imu must be a Boolean")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max attempts must be an integer between 1 and 20")
        args = (job_id, seed, drop_imu, max_attempts)
        with self.pool.connection() as connection:
            inserted = connection.execute("""
                INSERT INTO rbb_simulation_jobs (job_id, seed, drop_imu, max_attempts)
                VALUES (%s, %s, %s, %s) ON CONFLICT (job_id) DO NOTHING RETURNING job_id
                """, args).fetchone()
            if inserted:
                return True
            existing = connection.execute("""
                SELECT seed, drop_imu, max_attempts FROM rbb_simulation_jobs WHERE job_id = %s
                """, (job_id,)).fetchone()
            if (existing["seed"], existing["drop_imu"], existing["max_attempts"]) != args[1:]:
                raise ValueError(f"job {job_id!r} already has a different configuration")
        return False

    def claim(self, worker_id: str, seconds: float, *, job_id: str | None = None) -> JobLease | None:
        validate_lease(worker_id, seconds)
        with self.pool.connection() as connection:
            connection.execute("""
                WITH exhausted AS (
                    SELECT job_id FROM rbb_simulation_jobs
                    WHERE state = 'running' AND lease_until <= statement_timestamp()
                        AND attempts >= max_attempts
                    ORDER BY lease_until, job_id LIMIT 32 FOR UPDATE SKIP LOCKED
                )
                UPDATE rbb_simulation_jobs AS job
                SET state = 'failed', lease_owner = NULL, lease_until = NULL, last_error = 'lease expired'
                FROM exhausted WHERE job.job_id = exhausted.job_id
                """)
            row = connection.execute("""
                WITH candidate AS (
                    SELECT job_id FROM rbb_simulation_jobs
                    WHERE attempts < max_attempts AND (%s::text IS NULL OR job_id = %s)
                        AND ((state = 'queued' AND available_at <= statement_timestamp())
                          OR (state = 'running' AND lease_until <= statement_timestamp()))
                    ORDER BY available_at, job_id LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE rbb_simulation_jobs AS job
                SET state = 'running', attempts = attempts + 1, lease_owner = %s,
                    lease_until = clock_timestamp() + %s * interval '1 second'
                FROM candidate WHERE job.job_id = candidate.job_id
                RETURNING job.job_id, job.attempts, job.seed, job.drop_imu
                """, (job_id, job_id, worker_id, seconds)).fetchone()
        return JobLease(row["job_id"], worker_id, row["attempts"], row["seed"], row["drop_imu"]) if row else None

    def renew(self, lease: JobLease, seconds: float) -> None:
        validate_lease(lease.worker_id, seconds)
        with self.pool.connection(timeout=min(seconds / 3, 5)) as connection:
            changed = connection.execute("""
                WITH locked AS MATERIALIZED (
                    SELECT job_id, lease_until FROM rbb_simulation_jobs
                    WHERE job_id = %s AND state = 'running' AND attempts = %s AND lease_owner = %s
                    FOR UPDATE NOWAIT
                )
                UPDATE rbb_simulation_jobs AS job
                SET lease_until = clock_timestamp() + %s * interval '1 second'
                FROM locked WHERE job.job_id = locked.job_id AND locked.lease_until > clock_timestamp()
                """, (lease.job_id, lease.generation, lease.worker_id, seconds)).rowcount
            if changed != 1:
                raise LeaseLost(f"cannot renew {lease.job_id!r} using generation {lease.generation}")

    def complete(self, lease: JobLease, recording: dict, runtime_ms: float) -> None:
        accepted = Recording.model_validate(recording)
        if accepted.run_id != lease.job_id or accepted.seed != lease.seed:
            raise ValueError("completed recording must match its job ID and seed")
        if not isfinite(runtime_ms) or runtime_ms < 0:
            raise ValueError("runtime must be a finite nonnegative value")
        with self.pool.connection() as connection:
            # Check the database clock after taking the lock. A contended write
            # can enter PostgreSQL before expiry and acquire the row afterward.
            row = connection.execute("""
                WITH locked AS MATERIALIZED (
                    SELECT job_id, lease_until FROM rbb_simulation_jobs
                    WHERE job_id = %s AND state = 'running' AND attempts = %s AND lease_owner = %s
                    FOR UPDATE
                ), completed AS (
                    UPDATE rbb_simulation_jobs AS job
                    SET state = 'completed', lease_owner = NULL, lease_until = NULL,
                        result = %s, runtime_ms = %s, last_error = NULL
                    FROM locked WHERE job.job_id = locked.job_id AND locked.lease_until > clock_timestamp()
                    RETURNING job.job_id
                )
                INSERT INTO rbb_simulation_outbox (job_id)
                SELECT job_id FROM completed RETURNING job_id
                """, (lease.job_id, lease.generation, lease.worker_id,
                      Jsonb(accepted.model_dump(mode="json")), runtime_ms)).fetchone()
            if row is None:
                raise LeaseLost(f"cannot complete {lease.job_id!r} using generation {lease.generation}")

    def fail(self, lease: JobLease, error: str) -> None:
        with self.pool.connection() as connection:
            changed = connection.execute("""
                WITH locked AS MATERIALIZED (
                    SELECT job_id, lease_until FROM rbb_simulation_jobs
                    WHERE job_id = %s AND state = 'running' AND attempts = %s AND lease_owner = %s
                    FOR UPDATE
                )
                UPDATE rbb_simulation_jobs AS job
                SET state = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END,
                    lease_owner = NULL, lease_until = NULL, last_error = %s,
                    available_at = clock_timestamp() + %s * interval '1 second'
                FROM locked WHERE job.job_id = locked.job_id AND locked.lease_until > clock_timestamp()
                """, (lease.job_id, lease.generation, lease.worker_id, error[:1024],
                      retry_seconds(lease.generation))).rowcount
            if changed != 1:
                raise LeaseLost(f"cannot fail {lease.job_id!r} using generation {lease.generation}")

    def claim_delivery(
        self, worker_id: str, seconds: float, *, job_id: str | None = None
    ) -> DeliveryLease | None:
        validate_lease(worker_id, seconds)
        with self.pool.connection() as connection:
            connection.execute("""
                WITH exhausted AS (
                    SELECT job_id FROM rbb_simulation_outbox
                    WHERE state = 'publishing' AND lease_until <= statement_timestamp() AND attempts >= 8
                    ORDER BY lease_until, job_id LIMIT 32 FOR UPDATE SKIP LOCKED
                )
                UPDATE rbb_simulation_outbox AS outbox
                SET state = 'dead', lease_owner = NULL, lease_until = NULL, last_error = 'delivery lease expired'
                FROM exhausted WHERE outbox.job_id = exhausted.job_id
                """)
            row = connection.execute("""
                WITH candidate AS (
                    SELECT job_id FROM rbb_simulation_outbox
                    WHERE attempts < 8 AND (%s::text IS NULL OR job_id = %s)
                        AND ((state = 'pending' AND available_at <= statement_timestamp())
                          OR (state = 'publishing' AND lease_until <= statement_timestamp()))
                    ORDER BY available_at, job_id LIMIT 1 FOR UPDATE SKIP LOCKED
                ), claimed AS (
                    UPDATE rbb_simulation_outbox AS outbox
                    SET state = 'publishing', attempts = attempts + 1, lease_owner = %s,
                        lease_until = clock_timestamp() + %s * interval '1 second'
                    FROM candidate WHERE outbox.job_id = candidate.job_id
                    RETURNING outbox.job_id, outbox.attempts
                )
                SELECT claimed.job_id, claimed.attempts, job.result
                FROM claimed JOIN rbb_simulation_jobs AS job USING (job_id)
                """, (job_id, job_id, worker_id, seconds)).fetchone()
        return DeliveryLease(row["job_id"], worker_id, row["attempts"], row["result"]) if row else None

    def record_delivery(
        self, lease: DeliveryLease, error: DeliveryError | None = None, *, enqueue_summary: bool = False,
    ) -> None:
        with self.pool.connection() as connection:
            changed = connection.execute("""
                WITH locked AS MATERIALIZED (
                    SELECT job_id, lease_until FROM rbb_simulation_outbox
                    WHERE job_id = %s AND state = 'publishing' AND attempts = %s AND lease_owner = %s
                    FOR UPDATE
                )
                UPDATE rbb_simulation_outbox AS outbox
                SET state = CASE WHEN %s THEN 'delivered' WHEN %s OR attempts >= 8 THEN 'dead' ELSE 'pending' END,
                    lease_owner = NULL, lease_until = NULL, last_error = %s,
                    available_at = clock_timestamp() + %s * interval '1 second'
                FROM locked WHERE outbox.job_id = locked.job_id AND locked.lease_until > clock_timestamp()
                """, (lease.job_id, lease.generation, lease.worker_id, error is None,
                      error is not None and not error.retryable, str(error)[:1024] if error else None,
                      retry_seconds(lease.generation))).rowcount
            if changed != 1:
                raise LeaseLost(f"cannot update delivery of {lease.job_id!r} using generation {lease.generation}")
            if error is None and enqueue_summary:
                # A publisher can die after the HTTP receipt. Make the acknowledged
                # delivery and its downstream job visible in one DB transaction.
                connection.execute("""
                    INSERT INTO rbb_incident_summary_jobs (run_id) VALUES (%s)
                    ON CONFLICT (run_id) DO NOTHING
                    """, (lease.job_id,))

    def status(self, job_id: str) -> dict:
        with self.pool.connection() as connection:
            row = connection.execute("""
                SELECT job.job_id, job.state, job.attempts, job.max_attempts, job.lease_owner,
                    job.runtime_ms, job.last_error, jsonb_array_length(job.result->'samples') AS samples,
                    outbox.state AS delivery_state, outbox.attempts AS delivery_attempts,
                    outbox.last_error AS delivery_error
                FROM rbb_simulation_jobs AS job LEFT JOIN rbb_simulation_outbox AS outbox USING (job_id)
                WHERE job.job_id = %s
                """, (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        return row

    def recording(self, job_id: str) -> dict:
        with self.pool.connection() as connection:
            row = connection.execute(
                "SELECT result FROM rbb_simulation_jobs WHERE job_id = %s", (job_id,)
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        if row["result"] is None:
            raise ValueError(f"job {job_id!r} has no accepted recording")
        return row["result"]

    def stats(self) -> dict:
        with self.pool.connection() as connection:
            rows = connection.execute("""
                SELECT 'jobs' AS kind, state, count(*) AS count,
                    sum(greatest(attempts - 1, 0))::bigint AS retries, sum(runtime_ms) AS elapsed_ms
                FROM rbb_simulation_jobs GROUP BY state
                UNION ALL
                SELECT 'outbox', state, count(*), sum(greatest(attempts - 1, 0))::bigint, NULL
                FROM rbb_simulation_outbox GROUP BY state
                """).fetchall()
        jobs = dict.fromkeys(JOB_STATES, 0)
        deliveries = dict.fromkeys(OUTBOX_STATES, 0)
        simulation_retries = delivery_retries = 0
        elapsed_ms = 0.0
        for row in rows:
            if row["kind"] == "jobs":
                jobs[row["state"]] = row["count"]
                simulation_retries += row["retries"]
                elapsed_ms += row["elapsed_ms"] or 0
            else:
                deliveries[row["state"]] = row["count"]
                delivery_retries += row["retries"]
        return {
            "jobs_by_state": jobs,
            "results_by_delivery_state": deliveries,
            "simulation_retries": simulation_retries,
            "delivery_retries": delivery_retries,
            "mean_simulation_ms": elapsed_ms / jobs["completed"] if jobs["completed"] else None,
        }


class IngestionClient:
    def __init__(self, origin: str, timeout: float = 10):
        url = urlsplit(origin)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.path not in {"", "/"}
                or url.query or url.fragment or url.username is not None):
            raise ValueError("ingestion URL must be an HTTP(S) origin without credentials or a path")
        self.origin = url
        self.port = url.port
        self.timeout = timeout

    def post_recording(self, recording: dict) -> int:
        connection_type = HTTPSConnection if self.origin.scheme == "https" else HTTPConnection
        connection = connection_type(self.origin.hostname, self.port, timeout=self.timeout)
        try:
            connection.request("POST", "/api/runs", json.dumps(recording, allow_nan=False).encode(),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status not in {200, 201}:
                raise DeliveryError(f"ingestion returned HTTP {response.status}", status=response.status,
                                    retryable=response.status in {408, 425, 429} or response.status >= 500)
            payload = json.loads(response.read(16_384))
            if not isinstance(payload, dict) or payload.get("run_id") != recording["run_id"]:
                raise DeliveryError("ingestion receipt did not match the submitted run ID")
            return response.status
        except (OSError, HTTPException, ValueError) as error:
            raise DeliveryError(f"ingestion response failed: {type(error).__name__}") from error
        finally:
            connection.close()


def event(name: str, lease: JobLease | DeliveryLease, **fields: object) -> None:
    print(json.dumps({"timestamp": datetime.now(timezone.utc).isoformat(), "event": name,
                      "worker_id": lease.worker_id, "job_id": lease.job_id,
                      "generation": lease.generation, **fields}), flush=True)


def renew_while_running(queue: PostgresSimulationQueue, lease: JobLease, seconds: float, stop: Event) -> None:
    interval = seconds / 3
    delay = interval
    while not stop.wait(delay):
        try:
            queue.renew(lease, seconds)
        except LeaseLost:
            return
        except (OperationalError, InterfaceError, LockNotAvailable):
            delay = min(interval, 0.25)
        else:
            delay = interval


def simulate_one(queue: PostgresSimulationQueue, worker_id: str, seconds: float,
                 *, job_id: str | None = None) -> bool:
    from robot_black_box.simulator import simulate

    lease = queue.claim(worker_id, seconds, job_id=job_id)
    if not lease:
        return False
    event("simulation_claimed", lease)
    started = monotonic()
    done = Event()
    heartbeat = Thread(target=renew_while_running, args=(queue, lease, seconds, done), name="simulation-lease")
    heartbeat.start()
    try:
        recording = simulate(lease.job_id, seed=lease.seed, drop_imu=lease.drop_imu)
        elapsed = (monotonic() - started) * 1000
        queue.complete(lease, recording, elapsed)
        event("simulation_accepted", lease, duration_ms=round(elapsed, 3), outbox="pending")
    except LeaseLost:
        event("simulation_lease_lost", lease)
    except (RuntimeError, ValueError) as error:
        try:
            queue.fail(lease, f"{type(error).__name__}: {error}")
            event("simulation_failed", lease, error_type=type(error).__name__)
        except LeaseLost:
            event("simulation_lease_lost", lease)
    finally:
        done.set()
        heartbeat.join()
    return True


def dispatch_one(queue: PostgresSimulationQueue, worker_id: str, seconds: float,
                 post_recording: Callable[[dict], int], *, job_id: str | None = None,
                 enqueue_summary: bool = False) -> bool:
    lease = queue.claim_delivery(worker_id, seconds, job_id=job_id)
    if not lease:
        return False
    event("delivery_claimed", lease)
    started = monotonic()
    try:
        status = post_recording(lease.recording)
        outcome = None
    except DeliveryError as error:
        status, outcome = error.status, error
    elapsed = round((monotonic() - started) * 1000, 3)
    try:
        queue.record_delivery(lease, outcome, enqueue_summary=enqueue_summary)
        event("delivery_accepted" if outcome is None else "delivery_failed", lease,
              http_status=status, duration_ms=elapsed, error=str(outcome) if outcome else None)
    except LeaseLost:
        event("delivery_lease_lost", lease, http_status=status, duration_ms=elapsed)
    return True


def work(queue: PostgresSimulationQueue, args) -> None:
    validate_lease(args.worker_id, args.lease_seconds)
    validate_lease(args.worker_id, args.delivery_lease_seconds)
    if not isfinite(args.poll_seconds) or args.poll_seconds <= 0:
        raise ValueError("poll interval must be positive")
    client = IngestionClient(args.ingest_url) if args.role in {"all", "publish"} and args.ingest_url else None
    if client is None and args.role != "simulate":
        raise ValueError("publication requires --ingest-url or QUEUE_INGEST_URL")
    if client and args.delivery_lease_seconds <= client.timeout:
        raise ValueError("delivery lease must exceed the HTTP timeout")
    stop = Event()
    for signum in (SIGTERM, SIGINT):
        signal(signum, lambda _signal, _frame: stop.set())
    backoff = 0.25
    while not stop.is_set():
        try:
            simulated = args.role != "publish" and simulate_one(queue, args.worker_id, args.lease_seconds)
            published = not stop.is_set() and client and dispatch_one(
                queue, args.worker_id, args.delivery_lease_seconds, client.post_recording,
                enqueue_summary=args.enqueue_summaries,
            )
        except DATABASE_UNAVAILABLE as error:
            if args.once:
                raise RuntimeError("database unavailable during one-shot worker execution") from error
            print(json.dumps({"event": "worker_database_unavailable", "worker_id": args.worker_id,
                              "error_type": type(error).__name__, "retry_seconds": backoff}), flush=True)
            stop.wait(backoff)
            backoff = min(backoff * 2, 5.0)
            continue
        backoff = 0.25
        if args.once:
            return
        if not simulated and not published:
            stop.wait(args.poll_seconds)


def demo(queue: PostgresSimulationQueue, ingest_url: str | None) -> dict:
    client = IngestionClient(ingest_url) if ingest_url else None
    job_id = "recovery-demo-" + uuid4().hex[:10]
    queue.submit(job_id, 42, drop_imu=True)
    stale = queue.claim("abandoned-demo-worker", 0.05, job_id=job_id)
    if stale is None:
        raise RuntimeError("demo job already claimed; run the demo on an isolated queue")
    sleep(0.10)
    if not simulate_one(queue, "replacement-demo-worker", 30, job_id=job_id):
        raise RuntimeError("demo job already recovered; run the demo on an isolated queue")
    try:
        queue.complete(stale, queue.recording(job_id), 0)
    except LeaseLost:
        pass
    else:
        raise RuntimeError("expired worker unexpectedly completed a job")
    if client:
        dispatch_one(queue, "demo-publisher", 30, client.post_recording, job_id=job_id)
    status = queue.status(job_id)
    if client is not None and status["delivery_state"] != "delivered":
        raise RuntimeError(f"demo ingestion failed: {status['delivery_error']}")
    return {"stale_write_rejected": True, **status}


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=environ.get("DATABASE_URL"))
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "stats"):
        commands.add_parser(command)
    submit = commands.add_parser("submit")
    submit.add_argument("job_id")
    submit.add_argument("--seed", type=int, default=42)
    submit.add_argument("--drop-imu", action="store_true")
    submit.add_argument("--max-attempts", type=int, default=3)
    for command in ("status", "export"):
        commands.add_parser(command).add_argument("job_id")
    worker = commands.add_parser("worker")
    worker.add_argument("--worker-id", default=f"{gethostname()}-{getpid()}")
    worker.add_argument("--role", choices=("all", "simulate", "publish"), default="all")
    worker.add_argument("--lease-seconds", type=float, default=30)
    worker.add_argument("--delivery-lease-seconds", type=float, default=30)
    worker.add_argument("--poll-seconds", type=float, default=0.5)
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--enqueue-summaries", action="store_true",
                        default=environ.get("QUEUE_ENQUEUE_SUMMARIES", "").lower() in {"1", "true"})
    demo_args = commands.add_parser("demo")
    for command in (worker, demo_args):
        command.add_argument("--ingest-url", default=environ.get("QUEUE_INGEST_URL"))
    args = parser.parse_args()
    if not args.database_url:
        parser.error("DATABASE_URL or --database-url is required")
    try:
        with PostgresSimulationQueue(args.database_url, wait_for_database=args.command != "worker") as queue:
            if args.command == "init":
                queue.initialize()
                output = {"initialized": True}
            elif args.command == "submit":
                output = {"created": queue.submit(args.job_id, args.seed, args.drop_imu, args.max_attempts)}
            elif args.command == "worker":
                work(queue, args)
                return
            elif args.command == "status":
                output = queue.status(args.job_id)
            elif args.command == "export":
                output = queue.recording(args.job_id)
            elif args.command == "stats":
                output = queue.stats()
            else:
                output = demo(queue, args.ingest_url)
    except (KeyError, RuntimeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
