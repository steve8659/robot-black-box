# Simulation Job Queue

A PostgreSQL job queue runs MuJoCo simulations with expiring worker leases and durable result delivery.

In the local recovery demo, attempt 2 produced **585 readings** after the first lease expired, and the queue rejected the stale result.

![Local queue recovery. A replacement worker completes attempt 2 with 585 readings, and the database rejects the expired worker's write.](../../docs/demos/01_Simulation_Queue.gif)

[Watch the full queue demo](../../docs/demos/01_Simulation_Queue_Demo.mp4)

**Portfolio area** · Backend engineering, reliability, and simulation infrastructure

## Skills demonstrated

| Skill | What you can inspect |
| --- | --- |
| PostgreSQL locking and concurrency | Each worker opens a lease using `FOR UPDATE SKIP LOCKED`, then releases the SQL transaction before running MuJoCo. |
| Idempotency and retry design | Identical submissions reuse the same job ID. Failed jobs stop at a configurable attempt limit. |
| Fault recovery and data consistency | A replacement worker reclaims an expired lease. The attempt number blocks stale workers from overwriting results. |
| Reliable service integration | A successful result and its outbox entry commit together. The publisher sends it to the same FastAPI ingestion path used by the replay. |
| Observability | Worker logs include job IDs and generations. Prometheus exposes queue depth, retry totals, and API latency. |

## Quickstart

From the repository root with Docker Compose installed, start two independent workers.

```sh
docker compose -f compose.yml -f compose.platform.yml up --build --wait --scale worker=2
```

```sh
docker compose -f compose.yml -f compose.platform.yml exec worker python -m projects.simulation_queue.postgres_queue submit rover-42 --drop-imu
docker compose -f compose.yml -f compose.platform.yml exec worker python -m projects.simulation_queue.postgres_queue status rover-42
```

Look for `state` equal to `completed` and `delivery_state` equal to `delivered`, then open run `rover-42` in the [explorer](http://127.0.0.1:8000/). Worker replicas have distinct identities. For workers on separate hosts, configure the same PostgreSQL DSN and ingestion origin on a private network with `DATABASE_URL` and `QUEUE_INGEST_URL`.

## Architecture

```mermaid
flowchart TB
    A[Submit job] --> B[PostgreSQL lease]
    B --> C[MuJoCo worker]
    C --> D[Guarded result and outbox commit]
    D --> E[Publisher]
    E --> F[Idempotent telemetry API]
```

## Results

| Local check | Observed result |
| --- | --- |
| SQLite recovery demo with MuJoCo | Attempt 2 completed with 585 readings, including 105 IMU readings. The expired attempt's write was rejected. |
| PostgreSQL and FastAPI loopback acceptance | The run completed and delivered 585 readings. The rule-based summary cited both bounds of a 15-reading IMU gap. |
| PostgreSQL 16.2 restart | The same continuously running worker completed one job before shutdown and another after restart, each on attempt 1. |
| Long-running simulation integration test | The worker renewed a 0.6-second lease during a longer simulation. A second connection could not claim the job, and the first attempt published the result. |

[PostgreSQL acceptance details](../../infra/verification.md)

## Design decisions

- The database uses its own clock for lease deadlines. Simulation workers renew the lease during work. Renewal and completion both require a matching worker ID and attempt number on an active lease. A retry may execute the simulation again, while the transaction accepts at most one result for the job.
- Continuously running workers retry temporary PostgreSQL connection failures with bounded backoff. An outage that outlasts the lease allows another worker to retry the job. An expired worker cannot renew that lease or publish its result.
- Delivery uses a separate lease and retries with backoff. If the HTTP response is lost after ingestion committed, posting the same run again is safe. A changed payload for the same run ID is rejected and marked dead for investigation.
- The job and delivery tables keep records for inspection.

Run the PostgreSQL integration tests with a disposable database selected through `TEST_DATABASE_URL`.

```sh
python -m pytest tests/test_postgres_queue.py
```

## SQLite teaching demo

From the repository root, with Python 3.12 or newer:

```sh
python -m pip install '.[simulation,test]'
python -m projects.simulation_queue.worker_queue demo
python -m pytest -q projects/simulation_queue/test_worker_queue.py
```

The demo creates a fresh SQLite database under `build/`. It submits the same configuration twice, claims the job and lets the first lease expire, opens the same database from a replacement worker, and runs the real MuJoCo simulation. It then tries to write a result from the expired lease.

| In the demo output | What to look for |
| --- | --- |
| `duplicate_created_new_job` | `false` |
| `abandoned_attempt` | `1` |
| `stale_write_rejected` | `true` |
| `completed_job.state` and `attempt` | `completed` on attempt `2` |
| `completed_job.samples` and `imu_samples` | `585` total samples and `105` IMU samples |

For a regular SQLite submission, pass the desired configuration and run one worker per terminal as needed. `work` exits after processing one job or finding no available work.

```sh
python -m projects.simulation_queue.worker_queue submit rover-42 --drop-imu
python -m projects.simulation_queue.worker_queue work
python -m projects.simulation_queue.worker_queue status rover-42
python -m projects.simulation_queue.worker_queue export rover-42 > build/rover-42.json
```

## What the tests prove

- An atomic claim transaction lets only one of eight competing workers claim a given job.
- An expired lease can be reclaimed. The attempt number fences the original worker before and after recovery.
- Repeated submissions with the same job ID and configuration return the existing job. Reusing the ID with different work is rejected.
- Failed workers can retry up to the configured limit. The next polling worker marks a final expired attempt as failed.

The simulator runs outside the database transaction. A short, lease-guarded transaction publishes the result. A job can execute again after a crash, and the database accepts at most one completed recording.

## Limitations

The PostgreSQL deployment depends on one shared database, and the SQLite teaching demo coordinates local processes. Choose `--lease-seconds` to leave time for renewals during database latency and to control how quickly another worker can reclaim abandoned work.

## What I'd do next

Rehearse restoring the shared database and reconciling pending work against the ingestion service.
