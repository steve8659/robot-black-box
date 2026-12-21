"""Generate incident summaries for immutable recordings through leased PostgreSQL jobs."""

from argparse import ArgumentParser, Namespace
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from math import isfinite
from os import environ, getpid
import re
from signal import SIGINT, SIGTERM, signal
from socket import gethostname
from threading import Event
from time import monotonic

from psycopg.types.json import Jsonb

from projects.simulation_queue.postgres_queue import (
    LeaseLost, PostgresQueueConnections, retry_seconds, validate_lease,
)
from projects.telemetry_validation.benchmark import Packet


MAX_STORED_PACKETS = 12_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS rbb_incident_summary_jobs (
    run_id text PRIMARY KEY REFERENCES runs (run_id),
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'running', 'completed', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND max_attempts),
    max_attempts integer NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 20),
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
CREATE INDEX IF NOT EXISTS rbb_incident_jobs_available
    ON rbb_incident_summary_jobs (available_at, run_id) WHERE state = 'queued';
CREATE INDEX IF NOT EXISTS rbb_incident_jobs_lease
    ON rbb_incident_summary_jobs (lease_until, run_id) WHERE state = 'running';
"""


@dataclass(frozen=True)
class SummaryLease:
    run_id: str
    worker_id: str
    generation: int


class RecordingTooLarge(ValueError):
    """The recording exceeds the bounded summary worker input."""


class PostgresSummaryQueue(PostgresQueueConnections):
    def initialize(self) -> None:
        with self.pool.connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('rbb-incident-summary-schema-v1'))")
            if connection.execute("SELECT to_regclass('runs') AS table_name").fetchone()["table_name"] is None:
                raise RuntimeError("start the telemetry API before initializing the summary queue")
            connection.execute(SCHEMA)

    def submit(self, run_id: str, max_attempts: int = 3) -> bool:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", run_id):
            raise ValueError("run ID must be a valid Robot Black Box run ID")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max attempts must be an integer between 1 and 20")
        with self.pool.connection() as connection:
            row = connection.execute("""
                INSERT INTO rbb_incident_summary_jobs (run_id, max_attempts)
                SELECT run_id, %s FROM runs WHERE run_id = %s
                ON CONFLICT (run_id) DO NOTHING RETURNING run_id
                """, (max_attempts, run_id)).fetchone()
            if row:
                return True
            existing = connection.execute("""
                SELECT max_attempts FROM rbb_incident_summary_jobs WHERE run_id = %s
                """, (run_id,)).fetchone()
            if existing is None:
                raise KeyError(f"unknown telemetry run {run_id!r}")
            if existing["max_attempts"] != max_attempts:
                raise ValueError(f"summary for {run_id!r} already has a different retry limit")
            return False

    def claim(self, worker_id: str, seconds: float) -> SummaryLease | None:
        validate_lease(worker_id, seconds)
        with self.pool.connection() as connection:
            connection.execute("""
                WITH exhausted AS (
                    SELECT run_id FROM rbb_incident_summary_jobs
                    WHERE state = 'running' AND lease_until <= statement_timestamp()
                        AND attempts >= max_attempts
                    ORDER BY lease_until, run_id LIMIT 32 FOR UPDATE SKIP LOCKED
                )
                UPDATE rbb_incident_summary_jobs AS job
                SET state = 'failed', lease_owner = NULL, lease_until = NULL, last_error = 'lease expired'
                FROM exhausted WHERE job.run_id = exhausted.run_id
                """)
            row = connection.execute("""
                WITH candidate AS (
                    SELECT run_id FROM rbb_incident_summary_jobs
                    WHERE attempts < max_attempts
                        AND ((state = 'queued' AND available_at <= statement_timestamp())
                          OR (state = 'running' AND lease_until <= statement_timestamp()))
                    ORDER BY available_at, run_id LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE rbb_incident_summary_jobs AS job
                SET state = 'running', attempts = attempts + 1, lease_owner = %s,
                    lease_until = clock_timestamp() + %s * interval '1 second'
                FROM candidate WHERE job.run_id = candidate.run_id
                RETURNING job.run_id, job.attempts
                """, (worker_id, seconds)).fetchone()
        return SummaryLease(row["run_id"], worker_id, row["attempts"]) if row else None

    def complete(self, lease: SummaryLease, result: dict, runtime_ms: float) -> None:
        if not isfinite(runtime_ms) or runtime_ms < 0:
            raise ValueError("runtime must be finite and nonnegative")
        with self.pool.connection() as connection:
            changed = connection.execute("""
                WITH locked AS MATERIALIZED (
                    SELECT run_id, lease_until FROM rbb_incident_summary_jobs
                    WHERE run_id = %s AND state = 'running' AND attempts = %s AND lease_owner = %s
                    FOR UPDATE
                )
                UPDATE rbb_incident_summary_jobs AS job
                SET state = 'completed', lease_owner = NULL, lease_until = NULL,
                    result = %s, runtime_ms = %s, last_error = NULL
                FROM locked WHERE job.run_id = locked.run_id AND locked.lease_until > clock_timestamp()
                """, (lease.run_id, lease.generation, lease.worker_id, Jsonb(result), runtime_ms)).rowcount
            if changed != 1:
                raise LeaseLost(f"cannot complete summary for {lease.run_id!r} using generation {lease.generation}")

    def fail(self, lease: SummaryLease, error: str, *, retryable: bool = True) -> None:
        with self.pool.connection() as connection:
            changed = connection.execute("""
                WITH locked AS MATERIALIZED (
                    SELECT run_id, lease_until FROM rbb_incident_summary_jobs
                    WHERE run_id = %s AND state = 'running' AND attempts = %s AND lease_owner = %s
                    FOR UPDATE
                )
                UPDATE rbb_incident_summary_jobs AS job
                SET state = CASE WHEN NOT %s OR attempts >= max_attempts THEN 'failed' ELSE 'queued' END,
                    lease_owner = NULL, lease_until = NULL, last_error = %s,
                    available_at = clock_timestamp() + %s * interval '1 second'
                FROM locked WHERE job.run_id = locked.run_id AND locked.lease_until > clock_timestamp()
                """, (lease.run_id, lease.generation, lease.worker_id, retryable, error[:1024],
                      retry_seconds(lease.generation))).rowcount
            if changed != 1:
                raise LeaseLost(f"cannot fail summary for {lease.run_id!r} using generation {lease.generation}")

    def packets(self, run_id: str) -> tuple[Packet, ...]:
        with self.pool.connection() as connection:
            rows = connection.execute("""
                SELECT channel, sequence, sample_time_ns, arrival_time_ns FROM samples
                WHERE run_id = %s
                ORDER BY sample_time_ns, channel, sequence LIMIT %s
                """, (run_id, MAX_STORED_PACKETS + 1)).fetchall()
        if len(rows) > MAX_STORED_PACKETS:
            raise RecordingTooLarge(f"recording exceeds the {MAX_STORED_PACKETS}-reading worker limit")
        return tuple(Packet(**row) for row in rows)

    def status(self, run_id: str) -> dict:
        with self.pool.connection() as connection:
            row = connection.execute("""
                SELECT run_id, state, attempts, max_attempts, lease_owner, result, runtime_ms, last_error
                FROM rbb_incident_summary_jobs WHERE run_id = %s
                """, (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"no summary job for {run_id!r}")
        return row


def log_event(name: str, lease: SummaryLease, **fields: object) -> None:
    print(json.dumps({
        "timestamp": datetime.now(timezone.utc).isoformat(), "event": name,
        "run_id": lease.run_id, "worker_id": lease.worker_id, "generation": lease.generation, **fields,
    }), flush=True)


def work_one(
    queue: PostgresSummaryQueue, worker_id: str, lease_seconds: float,
    summarize: Callable[[tuple[Packet, ...]], dict],
) -> bool:
    lease = queue.claim(worker_id, lease_seconds)
    if lease is None:
        return False
    log_event("summary_claimed", lease)
    started = monotonic()
    try:
        result = summarize(queue.packets(lease.run_id))
        elapsed_ms = (monotonic() - started) * 1000
        queue.complete(lease, result, elapsed_ms)
        log_event("summary_accepted", lease, duration_ms=round(elapsed_ms, 3), source=result.get("source"))
    except LeaseLost:
        log_event("summary_lease_lost", lease)
    except (ValueError, RuntimeError, OSError) as error:
        # Persist only the type. Model or adapter errors can include raw payload text.
        try:
            queue.fail(lease, type(error).__name__, retryable=not isinstance(error, RecordingTooLarge))
            log_event("summary_failed", lease, error_type=type(error).__name__)
        except LeaseLost:
            log_event("summary_lease_lost", lease)
    return True


def work(queue: PostgresSummaryQueue, args: Namespace) -> None:
    from projects.incident_summaries.inference import generate_summary, model_client_from_env, start_summary_metrics

    validate_lease(args.worker_id, args.lease_seconds)
    if not isfinite(args.poll_seconds) or args.poll_seconds <= 0:
        raise ValueError("poll interval must be positive")
    client = model_client_from_env()
    metrics = start_summary_metrics()
    stop = Event()
    for signum in (SIGTERM, SIGINT):
        signal(signum, lambda _signal, _frame: stop.set())

    def summarize(packets: tuple[Packet, ...]) -> dict:
        return generate_summary(packets, client, metrics=metrics).as_dict()

    while not stop.is_set():
        processed = work_one(queue, args.worker_id, args.lease_seconds, summarize)
        if args.once:
            return
        if not processed:
            stop.wait(args.poll_seconds)


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=environ.get("DATABASE_URL"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    submit = commands.add_parser("submit")
    submit.add_argument("run_id")
    submit.add_argument("--max-attempts", type=int, default=3)
    commands.add_parser("status").add_argument("run_id")
    worker = commands.add_parser("worker")
    worker.add_argument("--worker-id", default=f"{gethostname()}-{getpid()}")
    worker.add_argument("--lease-seconds", type=float, default=180)
    worker.add_argument("--poll-seconds", type=float, default=0.5)
    worker.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("DATABASE_URL or --database-url is required")
    try:
        with PostgresSummaryQueue(args.database_url) as queue:
            if args.command == "worker":
                work(queue, args)
                return
            if args.command == "init":
                queue.initialize()
                result = {"initialized": True}
            elif args.command == "submit":
                result = {"created": queue.submit(args.run_id, args.max_attempts)}
            else:
                result = queue.status(args.run_id)
    except (KeyError, RuntimeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
