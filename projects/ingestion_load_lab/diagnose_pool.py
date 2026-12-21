"""Run a disposable, loopback-only ingestion saturation experiment."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from uuid import uuid4

from .benchmark import Request, audit_persisted, requests_for, run_requests, summarize
from .load_lab import LocalApi


CLIENTS = 200
WRITES = 600
WARMUP = 100
SWEEP = ((1, 4), (2, 2), (1, 8), (1, 8), (2, 2), (1, 4))


def diagnostic_app():
    """Create the normal app with an extra pool-counter sampler."""
    from robot_black_box import api
    from robot_black_box.storage import TelemetryStore

    class DiagnosticStore(TelemetryStore):
        def __init__(self, database_url, *, pool_size):
            super().__init__(database_url, pool_size=pool_size)
            self.stop = Event()
            self.sampler = Thread(target=self.sample, daemon=True)

        def initialize(self):
            super().initialize()
            self.sampler.start()

        def sample(self):
            directory = Path(os.environ["RBB_DIAG_TRIAL"])
            target = directory / f"{os.getpid()}.json"
            while not self.stop.is_set():
                with NamedTemporaryFile(dir=directory, delete=False, mode="w") as stream:
                    json.dump(self.pool.get_stats(), stream)
                Path(stream.name).replace(target)
                self.stop.wait(0.08)

        def close(self):
            self.stop.set()
            if self.sampler.ident is not None:
                self.sampler.join(timeout=1)
            super().close()

    api.TelemetryStore = DiagnosticStore
    return api.create_app(enable_ingest=True)


def launch(stack, command, log_path, env=None):
    log = stack.enter_context(log_path.open("w"))
    process = subprocess.Popen(command, stdout=log, stderr=log, env=env)

    def shutdown():
        process.terminate()
        try:
            process.wait(timeout=18)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    stack.callback(shutdown)
    return process


def wait_until(check, process, label):
    deadline = monotonic() + 20
    while not check():
        if process.poll() is not None or monotonic() >= deadline:
            raise RuntimeError(f"{label} did not initialize")
        sleep(0.15)


def pool_snapshot(directory):
    counts = Counter()
    gauges = []
    for file in directory.glob("[0-9]*.json"):
        values = json.loads(file.read_text())
        fixed = {key: value for key, value in values.items() if key.startswith("pool_") or key == "requests_waiting"}
        counts.update({key: value for key, value in values.items() if key not in fixed})
        gauges.append(fixed)
    return counts, gauges


def process_snapshot(pid):
    import psutil

    root = psutil.Process(pid)
    snapshot = {}
    for process in (root, *root.children(recursive=True)):
        try:
            timing = process.cpu_times()
        except psutil.NoSuchProcess:
            continue
        snapshot[process.pid] = timing.user + timing.system
    return snapshot


def database_snapshot(dsn):
    import psycopg

    with closing(psycopg.connect(dsn, autocommit=True, connect_timeout=1)) as connection:
        row = connection.execute("""
            SELECT blk_read_time, blk_write_time, blks_read, blks_hit
            FROM pg_stat_database WHERE datname = current_database()
        """).fetchone()
    return dict(zip(("block_read_ms", "block_write_ms", "blocks_read", "cache_hits"), row, strict=True))


def delta(before, after):
    return {key: round(value - before.get(key, 0), 3) for key, value in after.items()}


def perform_trial(args, directory, db_process, fixture, index, api_processes, pool_size):
    name = f"diag{index}"
    trial = directory / name
    trial.mkdir()
    dsn = f"postgresql://postgres@127.0.0.1:{args.postgres_port}/{name}"
    subprocess.run([args.postgres_bin / "createdb", "-h", "127.0.0.1", "-p", str(args.postgres_port), "-U", "postgres", name], check=True)
    env = dict(os.environ, DATABASE_URL=dsn, ENABLE_METRICS="false", APP_DB_POOL_SIZE=str(pool_size), RBB_DIAG_TRIAL=str(trial))
    env.pop("DEMO_RECORDINGS_DIR", None)
    api = LocalApi(args.port)
    with ExitStack() as stack:
        server = launch(stack, [
            sys.executable, "-m", "uvicorn", "projects.ingestion_load_lab.diagnose_pool:diagnostic_app",
            "--factory", "--host", "127.0.0.1", "--port", str(args.port), "--workers", str(api_processes),
            "--no-access-log", "--log-level", "warning",
        ], trial / "uvicorn.log", env)
        wait_until(lambda: len(pool_snapshot(trial)[1]) == api_processes, server, "Diagnostic API")
        existing, requests = requests_for(fixture, "diagnostic-" + uuid4().hex[:12], WRITES, seed=42)
        for item in existing:
            response = api.request("POST", "/api/runs", item.payload)
            if response.status != 201 or response.body != item.summary:
                raise RuntimeError(f"Seed recording was rejected: {response.status}")
        warmup = [Request(existing[i % len(existing)], 200, existing[i % len(existing)].payload) for i in range(WARMUP)]
        warmup_rows, warmup_seconds = run_requests(args.port, warmup, WARMUP)
        if summarize(warmup_rows, warmup_seconds)[1]:
            raise RuntimeError("Warm-up replies did not match the ingestion contract")
        sleep(1.1)  # PostgreSQL flushes cumulative stats periodically.
        db_before = database_snapshot(dsn)
        pid_by_label = {"api": server.pid, "postgres": db_process.pid, "benchmark_client": os.getpid()}
        cpu_before = {label: process_snapshot(pid) for label, pid in pid_by_label.items()}
        pool_before, _ = pool_snapshot(trial)
        responses, seconds = run_requests(args.port, requests, CLIENTS)
        cpu = {label: round(sum(delta(cpu_before[label], process_snapshot(pid)).values()) / seconds, 3)
               for label, pid in pid_by_label.items()}
        sleep(1.1)
        pool_after, gauges = pool_snapshot(trial)
        pg_stats = delta(db_before, database_snapshot(dsn))
        report, response_errors = summarize(responses, seconds)
        replay_errors = audit_persisted(api, existing, requests, seed=42)
        return {**report, "api_processes": api_processes, "pool_max_connections_per_process": pool_size,
                "process_cpu_equivalent": cpu, "pool_counter_change": delta(pool_before, pool_after),
                "pool_after": gauges, "postgres_database_stats_change": pg_stats,
                "replay_audits": len(existing) + 16, "replay_mismatches": len(replay_errors),
                "errors": (response_errors + replay_errors)[:6]}


def parse_configuration(value):
    try:
        workers, connections = (int(part) for part in value.split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError("use WORKERSxCONNECTIONS, for example 2x4") from None
    if min(workers, connections) < 1:
        raise argparse.ArgumentTypeError("workers and connections must both be positive")
    return workers, connections


def main():
    import psycopg
    from robot_black_box.simulator import simulate

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-bin", required=True, type=Path, help="directory containing PostgreSQL executables")
    parser.add_argument("--port", type=int, default=18543)
    parser.add_argument("--postgres-port", type=int, default=55543)
    parser.add_argument("--output", type=Path, default=Path("bottleneck-results.json"))
    parser.add_argument("--configuration", type=parse_configuration, action="append",
                        help="WORKERSxCONNECTIONS to test, repeated in mirrored order")
    args = parser.parse_args()
    if args.port == args.postgres_port or not all(1024 <= port <= 65535 for port in (args.port, args.postgres_port)):
        parser.error("choose two distinct unprivileged loopback ports")
    args.postgres_bin = args.postgres_bin.resolve()
    for executable in ("initdb", "postgres", "createdb"):
        if not (args.postgres_bin / executable).is_file():
            parser.error(f"no {executable} executable found in {args.postgres_bin}")

    with TemporaryDirectory(prefix="rbb-pool-diagnostic-") as work, ExitStack() as stack:
        directory = Path(work)
        data = directory / "pgdata"
        subprocess.run([args.postgres_bin / "initdb", "-D", data, "-U", "postgres", "-A", "trust", "--no-locale", "-E", "UTF8"], check=True)
        database = launch(stack, [args.postgres_bin / "postgres", "-D", data, "-h", "127.0.0.1", "-p", str(args.postgres_port),
                                  "-c", "unix_socket_directories=", "-c", "track_io_timing=on"], directory / "postgres.log")

        def postgres_ready():
            try:
                with closing(psycopg.connect(f"postgresql://postgres@127.0.0.1:{args.postgres_port}/postgres", connect_timeout=1)):
                    return True
            except psycopg.OperationalError:
                return False

        wait_until(postgres_ready, database, "Local PostgreSQL")
        fixture = simulate("benchmark-fixture", seed=42)
        rows = []
        configs = args.configuration
        sweep = SWEEP if configs is None else (*configs, *reversed(configs))
        for index, (workers, pool) in enumerate(sweep):
            row = perform_trial(args, directory, database, fixture, index, workers, pool)
            rows.append(row)
            print(f"{workers}×{pool}: {row['requests_per_second']:.2f} req/s; p95 {row['latency']['p95_ms']:.0f} ms", flush=True)

    report = {
        "method": "Balanced loopback ingestion trials with process CPU and built-in pool and PostgreSQL counters.",
        "environment": {"client_cpu_affinity_count": len(os.sched_getaffinity(0)), "python": platform.python_version(),
                        "postgres": subprocess.check_output([args.postgres_bin / "postgres", "--version"], text=True).strip()},
        "workload": {"clients": CLIENTS, "requests_per_trial": WRITES, "samples_per_recording": len(fixture["samples"]),
                     "fresh_writes_per_trial": WRITES // 2, "retry_writes_per_trial": WRITES // 2 - WRITES // 20,
                     "conflict_writes_per_trial": WRITES // 20, "warmup_requests_per_trial": WARMUP},
        "results": rows,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    return int(any(row["invalid_responses"] or row["replay_mismatches"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
