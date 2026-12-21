"""Durable, single-host queue for headless Robot Black Box simulation jobs."""

from argparse import ArgumentParser
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
from tempfile import mkdtemp
from time import monotonic_ns, sleep, time_ns


DEFAULT_DB = Path("build/simulation-queue.sqlite3")
MAX_SEED = 2**53 - 1
NS_PER_MS = 1_000_000


@dataclass(frozen=True, slots=True)
class Lease:
    job_id: str
    attempt: int
    seed: int
    drop_imu: bool
    until_ns: int


class LeaseLost(RuntimeError):
    """The operation arrived after the worker's lease expired or was replaced."""


class SimulationQueue:
    def __init__(self, database: Path, *, clock_ns: Callable[[], int] = time_ns):
        self.database = database
        self.clock_ns = clock_ns
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    seed INTEGER NOT NULL,
                    drop_imu INTEGER NOT NULL,
                    max_attempts INTEGER NOT NULL,
                    attempt INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL DEFAULT 'queued'
                        CHECK (state IN ('queued', 'leased', 'completed', 'failed')),
                    queued_ns INTEGER NOT NULL,
                    lease_until_ns INTEGER,
                    result_json TEXT,
                    runtime_ms REAL,
                    last_error TEXT
                );
                CREATE INDEX IF NOT EXISTS jobs_claim_order ON jobs (state, queued_ns, id);
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def submit(
        self, job_id: str, seed: int, *, drop_imu: bool = False, max_attempts: int = 3
    ) -> bool:
        """Return True on insertion, False if an identical submission already exists."""
        if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", job_id) is None:
            raise ValueError("job ID must be a valid Robot Black Box run ID")
        if type(seed) is not int or not 0 <= seed <= MAX_SEED:
            raise ValueError(f"seed must be an integer between 0 and {MAX_SEED}")
        if type(drop_imu) is not bool:
            raise ValueError("drop_imu must be a Boolean")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max attempts must be an integer between 1 and 20")

        config = (seed, int(drop_imu), max_attempts)
        with self._write() as db:
            existing = db.execute(
                "SELECT seed, drop_imu, max_attempts FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if existing is not None:
                if tuple(existing) != config:
                    raise ValueError(f"job {job_id!r} already exists with a different configuration")
                return False
            db.execute(
                "INSERT INTO jobs (id, seed, drop_imu, max_attempts, queued_ns) VALUES (?, ?, ?, ?, ?)",
                (job_id, *config, self.clock_ns()),
            )
        return True

    def claim(self, lease_ms: int) -> Lease | None:
        if type(lease_ms) is not int or not 1 <= lease_ms <= 86_400_000:
            raise ValueError("lease duration must be between 1 ms and 24 hours")
        with self._write() as db:
            now = self.clock_ns()
            db.execute("""
                UPDATE jobs
                SET state = 'failed', lease_until_ns = NULL, last_error = 'lease expired'
                WHERE state = 'leased' AND lease_until_ns <= ? AND attempt >= max_attempts
            """, (now,))
            lease = db.execute("""
                UPDATE jobs
                SET state = 'leased', attempt = attempt + 1, lease_until_ns = ?
                WHERE id = (
                    SELECT id FROM jobs
                    WHERE state = 'queued' OR (state = 'leased' AND lease_until_ns <= ?)
                    ORDER BY queued_ns, id
                    LIMIT 1
                )
                RETURNING id, attempt, seed, drop_imu, lease_until_ns
            """, (now + lease_ms * NS_PER_MS, now)).fetchone()
        if lease is None:
            return None
        return Lease(
            job_id=lease["id"],
            attempt=lease["attempt"],
            seed=lease["seed"],
            drop_imu=bool(lease["drop_imu"]),
            until_ns=lease["lease_until_ns"],
        )

    def complete(self, lease: Lease, recording: dict, runtime_ms: float) -> None:
        result = json.dumps(recording, allow_nan=False, separators=(",", ":"))
        with self._write() as db:
            changed = db.execute("""
                UPDATE jobs
                SET state = 'completed', result_json = ?, runtime_ms = ?, lease_until_ns = NULL
                WHERE id = ? AND state = 'leased' AND attempt = ? AND lease_until_ns > ?
            """, (result, runtime_ms, lease.job_id, lease.attempt, self.clock_ns())).rowcount
            if changed != 1:
                raise LeaseLost(f"cannot complete {lease.job_id}: lease {lease.attempt} is no longer active")

    def fail(self, lease: Lease, error: str) -> None:
        with self._write() as db:
            changed = db.execute("""
                UPDATE jobs
                SET state = CASE WHEN attempt >= max_attempts THEN 'failed' ELSE 'queued' END,
                    last_error = ?, lease_until_ns = NULL
                WHERE id = ? AND state = 'leased' AND attempt = ? AND lease_until_ns > ?
            """, (error, lease.job_id, lease.attempt, self.clock_ns())).rowcount
            if changed != 1:
                raise LeaseLost(f"cannot fail {lease.job_id}: lease {lease.attempt} is no longer active")

    def status(self, job_id: str) -> dict:
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT id, state, attempt, max_attempts, runtime_ms, last_error,
                       json_array_length(result_json, '$.samples') AS samples
                FROM jobs WHERE id = ?
            """, (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        return dict(row)

    def recording(self, job_id: str) -> dict:
        with closing(self._connect()) as db:
            row = db.execute("SELECT result_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        if row["result_json"] is None:
            raise ValueError(f"job {job_id!r} has no completed recording")
        return json.loads(row["result_json"])


def work_once(queue: SimulationQueue, lease_ms: int) -> dict | None:
    from robot_black_box.simulator import simulate

    lease = queue.claim(lease_ms)
    if lease is None:
        return None
    started = monotonic_ns()
    try:
        recording = simulate(lease.job_id, lease.seed, drop_imu=lease.drop_imu)
    except Exception as error:
        queue.fail(lease, f"{type(error).__name__}: {error}")
        raise
    queue.complete(lease, recording, (monotonic_ns() - started) / NS_PER_MS)
    return queue.status(lease.job_id)


def run_demo(database: Path | None) -> dict:
    if database is None:
        Path("build").mkdir(exist_ok=True)
        database = Path(mkdtemp(prefix="simulation-queue-", dir="build")) / "jobs.sqlite3"
    # A fresh file keeps other workers and queued jobs out of the controlled run.
    with database.open("xb"):
        pass

    queue = SimulationQueue(database)
    queue.submit("recovery-demo", 42, drop_imu=True)
    duplicate_created = queue.submit("recovery-demo", 42, drop_imu=True)
    abandoned_lease = queue.claim(40)
    if abandoned_lease is None:
        raise RuntimeError("demo job was unavailable")
    remaining_ns = max(0, abandoned_lease.until_ns - time_ns())
    sleep(remaining_ns / 1_000_000_000 + 0.01)

    restarted_queue = SimulationQueue(database)
    completed = work_once(restarted_queue, lease_ms=30_000)
    if completed is None:
        raise RuntimeError("demo worker could not recover the expired lease")
    try:
        queue.complete(abandoned_lease, {}, 0)
    except LeaseLost:
        stale_write_rejected = True
    else:
        raise RuntimeError("demo unexpectedly accepted an expired lease")

    recording = restarted_queue.recording("recovery-demo")
    return {
        "database": str(database),
        "duplicate_created_new_job": duplicate_created,
        "abandoned_attempt": abandoned_lease.attempt,
        "stale_write_rejected": stale_write_rejected,
        "imu_samples": sum(sample["channel"] == "imu" for sample in recording["samples"]),
        "completed_job": completed,
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help=f"SQLite database path, usually {DEFAULT_DB}")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="run a fresh, reproducible lease recovery demonstration")
    submit = commands.add_parser("submit", help="enqueue a simulation by stable job ID")
    submit.add_argument("job_id")
    submit.add_argument("--seed", type=int, default=42)
    submit.add_argument("--drop-imu", action="store_true")
    submit.add_argument("--max-attempts", type=int, default=3)
    worker = commands.add_parser("work", help="claim and run one simulation")
    worker.add_argument("--lease-ms", type=int, default=30_000)
    status = commands.add_parser("status", help="print a job's state and metrics")
    status.add_argument("job_id")
    export = commands.add_parser("export", help="print the full completed recording as JSON")
    export.add_argument("job_id")
    args = parser.parse_args()

    try:
        if args.command == "demo":
            if args.database is not None:
                args.database.parent.mkdir(parents=True, exist_ok=True)
            output = run_demo(args.database)
        else:
            database = args.database or DEFAULT_DB
            if args.command == "submit":
                database.parent.mkdir(parents=True, exist_ok=True)
            elif not database.is_file():
                parser.error(f"database does not exist: {database}")
            queue = SimulationQueue(database)
            if args.command == "submit":
                created = queue.submit(
                    args.job_id, args.seed, drop_imu=args.drop_imu, max_attempts=args.max_attempts
                )
                output = {"created": created}
            elif args.command == "work":
                output = work_once(queue, args.lease_ms)
            elif args.command == "status":
                output = queue.status(args.job_id)
            else:
                output = queue.recording(args.job_id)
    except (FileExistsError, KeyError, LeaseLost, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
