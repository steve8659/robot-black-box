# Simulation Job Queue

A headless MuJoCo worker records rover telemetry through the same simulator used by Robot Black Box. SQLite stores submissions, lease ownership, retry counts, and completed recordings. Multiple workers on one host can process jobs concurrently.

**Portfolio area** · Backend engineering, reliability, and simulation infrastructure

## Skills demonstrated

| Skill | What you can inspect |
| --- | --- |
| SQL transactions and concurrency | An atomic SQLite claim plus an eight-worker contention test |
| Idempotency and retry design | Identical submissions reuse the same job ID. Failed jobs stop at a configurable attempt limit. |
| Fault recovery and data consistency | A replacement worker reclaims an expired lease. The attempt number blocks stale workers from overwriting results. |
| Robotics simulation integration | A headless MuJoCo worker runs the original rover simulation and persists a replayable telemetry recording. |

## See a worker crash and a recovery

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

For a regular submission, pass the desired configuration and run one worker per terminal as needed. `work` exits after processing one job or finding no available work.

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

The simulator runs outside the database transaction, and result publication occurs inside a short transaction guarded by the lease. A job can execute again after a crash, while the database accepts only one completed recording. This design uses a single local SQLite file and a fixed lease duration. Size the lease for the expected job runtime. Multi-host execution would require a shared queue or coordination service.
