import hashlib
import json
from typing import cast

from psycopg import Connection
from psycopg.errors import UndefinedTable
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .models import Recording, RunSummary, Sample

RUN_COLUMNS = "schema_version, run_id, scenario, seed, duration_ns, sample_count, channels"
LOOKUP_RUN = f"SELECT {RUN_COLUMNS}, content_hash FROM runs WHERE run_id = %s"
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    schema_version SMALLINT NOT NULL,
    scenario TEXT NOT NULL,
    seed BIGINT NOT NULL,
    duration_ns BIGINT NOT NULL,
    sample_count INTEGER NOT NULL,
    channels TEXT[] NOT NULL,
    content_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS samples (
    run_id TEXT NOT NULL REFERENCES runs (run_id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    sequence BIGINT NOT NULL,
    sample_time_ns BIGINT NOT NULL,
    arrival_time_ns BIGINT NOT NULL CHECK (arrival_time_ns >= sample_time_ns),
    sensor_values JSONB NOT NULL,
    PRIMARY KEY (run_id, channel, sequence)
);
CREATE INDEX IF NOT EXISTS samples_replay_window
    ON samples (run_id, sample_time_ns, channel, sequence);
"""


class RecordingConflictError(Exception):
    pass


def content_hash(recording: Recording) -> str:
    payload = recording.model_dump(mode="json")
    payload["samples"].sort(key=lambda sample: (sample["channel"], sample["sequence"]))
    canonical = json.dumps(payload, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _replayed_summary(row: DictRow, digest: str, run_id: str) -> tuple[RunSummary, bool]:
    if row.pop("content_hash") != digest:
        raise RecordingConflictError(run_id)
    return RunSummary.model_validate(row), False


class TelemetryStore:
    def __init__(self, database_url: str, *, pool_size: int = 4) -> None:
        self.pool: ConnectionPool[Connection[DictRow]] = ConnectionPool(
            database_url,
            min_size=1,
            max_size=pool_size,
            timeout=5,
            kwargs={"row_factory": dict_row},
            open=False,
        )

    def initialize(self) -> None:
        self.pool.open(wait=True)
        with self.pool.connection() as connection:
            # PostgreSQL can race on the catalogs during concurrent CREATE IF NOT EXISTS.
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('robot-black-box-schema'))")
            connection.execute(SCHEMA)

    def close(self) -> None:
        self.pool.close()

    def check_health(self) -> None:
        with self.pool.connection() as connection:
            connection.execute("SELECT 1").fetchone()

    def get_incident_summary(self, run_id: str) -> dict[str, object] | None:
        try:
            with self.pool.connection() as connection:
                row = connection.execute(
                    "SELECT result FROM rbb_incident_summary_jobs WHERE run_id = %s AND state = 'completed'",
                    (run_id,),
                ).fetchone()
        except UndefinedTable:
            # The metrics/explorer container can start before the optional queue initializes.
            return None
        return cast(dict[str, object] | None, row["result"]) if row is not None else None

    def upload(self, recording: Recording) -> tuple[RunSummary, bool]:
        digest = content_hash(recording)

        with self.pool.connection() as connection:
            # An established retry needs only a read and the original content comparison.
            existing = connection.execute(LOOKUP_RUN, (recording.run_id,)).fetchone()
            if existing is not None:
                return _replayed_summary(existing, digest, recording.run_id)

            channels = sorted({sample.channel for sample in recording.samples})
            row = connection.execute(
                f"""
                INSERT INTO runs (
                    schema_version, run_id, scenario, seed, duration_ns,
                    sample_count, channels, content_hash
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id) DO NOTHING
                RETURNING {RUN_COLUMNS}
                """,
                (
                    recording.schema_version,
                    recording.run_id,
                    recording.scenario,
                    recording.seed,
                    recording.duration_ns,
                    len(recording.samples),
                    channels,
                    digest,
                ),
            ).fetchone()

            if row is None:
                # Another upload won the insert. READ COMMITTED sees that committed run.
                existing = connection.execute(LOOKUP_RUN, (recording.run_id,)).fetchone()
                if existing is None:
                    raise RuntimeError("A conflicting recording disappeared before it could be replayed")
                return _replayed_summary(existing, digest, recording.run_id)

            if recording.samples:
                # COPY streams readings together while retaining the run's transaction.
                with connection.cursor().copy("""
                    COPY samples (
                        run_id, channel, sequence, sample_time_ns, arrival_time_ns, sensor_values
                    ) FROM STDIN
                """) as copy:
                    for sample in recording.samples:
                        copy.write_row((
                            recording.run_id,
                            sample.channel,
                            sample.sequence,
                            sample.sample_time_ns,
                            sample.arrival_time_ns,
                            Jsonb(sample.values),
                        ))
            return RunSummary.model_validate(row), True

    def list_runs(self) -> list[RunSummary]:
        with self.pool.connection() as connection:
            rows = connection.execute(f"SELECT {RUN_COLUMNS} FROM runs ORDER BY run_id").fetchall()
        return [RunSummary.model_validate(row) for row in rows]

    def get_run(self, run_id: str) -> RunSummary | None:
        with self.pool.connection() as connection:
            row = connection.execute(
                f"SELECT {RUN_COLUMNS} FROM runs WHERE run_id = %s", (run_id,)
            ).fetchone()
        return RunSummary.model_validate(row) if row is not None else None

    def get_samples(
        self,
        run_id: str,
        start_ns: int | None,
        end_ns: int | None,
        channel: str | None,
    ) -> list[Sample] | None:
        with self.pool.connection() as connection:
            if connection.execute(
                "SELECT 1 FROM runs WHERE run_id = %s", (run_id,)
            ).fetchone() is None:
                return None
            rows = connection.execute(
                """
                SELECT channel, sequence, sample_time_ns, arrival_time_ns, sensor_values AS values
                FROM samples
                WHERE run_id = %s
                    AND (%s::bigint IS NULL OR sample_time_ns >= %s)
                    AND (%s::bigint IS NULL OR sample_time_ns < %s)
                    AND (%s::text IS NULL OR channel = %s)
                ORDER BY sample_time_ns, channel, sequence
                """,
                (run_id, start_ns, start_ns, end_ns, end_ns, channel, channel),
            ).fetchall()
        return [Sample.model_validate(row) for row in rows]
